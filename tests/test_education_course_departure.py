"""Prove Course endings at the real membership transition and recovery boundary."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.test import TransactionTestCase

from core import models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import circle_commands, organism_recovery
from src.intevia.services import education_personal_dates as actions
from src.intevia.services import education_taking_dates as dates
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_application_service import OrganismApplicationService
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_membership_service import OrganismMembershipService
from tests import s015_0021_support as support
from tests import test_c1_rejoin as rejoin
from tests import test_c1b_departure as departures
from tests import test_circle_operations as circles
from tests import test_education_date_measures as measures
from tests import test_education_date_taking as taking
from tests.test_law_acts import add_member


class CourseDepartureTests(taking.TakingFixture, TransactionTestCase):
    schedule_class = measures.MeasureTests.schedule_class
    another_offer = measures.MeasureTests.another_offer

    def setUp(self):
        super().setUp()
        self.authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
        self.leave = OrganismMembershipService(authority=self.authority, clock=database_now).leave_organism

    def departure(self, row):
        return departures.DepartureTests().command(row.membership)

    def join(self, learner):
        flow = rejoin.RejoinTests()
        flow.lo, flow.coordinator, flow.applicant = self.lo, self.actor, learner
        flow.service = OrganismApplicationService(authority=self.authority, clock=database_now)
        flow._accept(flow._submit(flow._submission()))
        return self.membership(learner)

    def check_exit(self, row):
        row.membership.refresh_from_db()
        self.assertEqual(row.membership.state, "ENDED")
        event = models.CourseWithdrawal.objects.get(taking=row)
        key = uuid5(row.membership.head_transition.event_uuid, f"course-withdrawal:{row.pk}")
        self.assertEqual((event.cause, event.actor, event.membership, event.request),
                         ("DEPARTURE", row.learner, row.membership, key))
        end = models.CourseDateObservation.objects.get(taking=row, endpoint="END")
        self.assertEqual((end.effective_at, end.cause, end.withdrawn), (event.occurred_at, "DEPARTURE", True))
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()).status, "WITHDRAWN")
        return event

    def test_past_place(self):
        """X01. A backdated leave observes a past class without replacing its natural end."""
        learner = add_member(self.lo)
        rev = self.schedule_class(self.day, self.day + timedelta(days=1))
        old = self.accept(rev, learner)
        other = self.accept(rev)
        command = self.departure(old)
        before = models.CourseEnrolment.objects.values().get(pk=old.pk)
        advance_to(rev.delivery.ends_at + timedelta(days=1))
        self.leave(command)
        self.assertEqual(models.CourseEnrolment.objects.values().get(pk=old.pk), before)
        self.assertFalse(models.CourseWithdrawal.objects.exists())
        end = models.CourseDateObservation.objects.get(taking=old, endpoint="END")
        self.assertEqual((end.effective_at, end.cause, end.withdrawn), (rev.delivery.ends_at, "SCHEDULED", False))
        self.assertGreater(end.recorded_at, end.effective_at)
        self.assertFalse(models.CourseDateObservation.objects.filter(taking=other, endpoint="END").exists())

    def test_advance_and_replay(self):
        """X02. Two live places end together, freeing the advance seat. A replay creates no exits."""
        learner = add_member(self.lo)
        rev = self.schedule_class(self.day + timedelta(days=2), self.day + timedelta(days=3), cap=1)
        early = self.accept(rev, learner)
        with self.assertRaisesRegex(CourseRefused, r"^This class is full\.$"):
            self.accept(rev)
        original = self.release, self.placement
        personal = self.accept(self.another_offer(), learner)
        command = self.departure(early)
        advance_to(command.effective_at + timedelta(minutes=5))
        result = self.leave(command)
        first = self.check_exit(early)
        self.assertGreaterEqual(first.occurred_at, command.effective_at + timedelta(minutes=5))
        second = self.check_exit(personal)
        self.assertNotEqual(first.request, second.request)
        self.assertIsNone(dates.sc_taking_state(early.pk, database_now()).actual_start)
        self.release, self.placement = original
        successor = self.accept(rev)
        self.assertEqual(self.leave(command), result)
        self.assertEqual(models.CourseWithdrawal.objects.count(), 2)
        self.assertEqual(dates.sc_taking_state(successor.pk, database_now()).status, "LIVE")

    def test_recovery_failure(self):
        """X03. Interrupt after recovery starts and prove the entire departure can be retried."""
        add_member(self.lo)
        row = self.launch()
        command = self.departure(row)
        start = organism_recovery.start
        history = models.LivingOrganismEvent.objects.filter(living_organism=self.lo, action="WITHOUT_COORDINATOR")

        def interrupt(*args):
            start(*args)
            self.assertTrue(history.exists())
            self.check_exit(row)
            raise ValueError("Interrupted after opening recovery.")

        with patch.object(organism_recovery, "start", interrupt), self.assertRaisesRegex(ValueError, "Interrupted"):
            self.leave(command)
        row.membership.refresh_from_db()
        self.assertEqual(row.membership.state, "ACTIVE")
        self.assertFalse(history.exists())
        self.assertFalse(models.CourseWithdrawal.objects.exists())
        self.assertFalse(models.CourseDateObservation.objects.filter(endpoint="END").exists())
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()).status, "LIVE")
        self.leave(command)
        self.check_exit(row)
        self.assertEqual(history.count(), 1)

    def test_rejoin(self):
        """X04. A new membership period allows a fresh taking and preserves the old owner record."""
        person = support.register_test_learner(username="returning-" + uuid4().hex)
        first = self.join(person)
        self.launch()
        row = self.accept(self.offer_row, person)
        before = models.CourseEnrolment.objects.values().get(pk=row.pk)
        command = self.departure(row)
        result = self.leave(command)
        self.check_exit(row)
        reopened = self.join(person)
        self.assertEqual((reopened.pk, reopened.state), (first.pk, "ACTIVE"))
        fresh = self.accept(self.offer_row, person)
        self.assertNotEqual(fresh.reading_revision_id, row.reading_revision_id)
        self.assertEqual(self.leave(command), result)
        scope = LearnerScope(person.credential, person.identity_id, person.access_epoch, self.lo.organism_id)
        host, actor, _ = actions._scope(scope, "default", writing=False)
        self.assertEqual(actions._own(host, actor, "default").values().get(pk=row.pk), before)
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()).status, "WITHDRAWN")
        self.assertEqual(dates.sc_taking_state(fresh.pk, database_now()).status, "LIVE")
        self.assertEqual(models.CourseWithdrawal.objects.count(), 1)

    def test_conflicting_observation(self):
        """A conflicting start requires review but cannot trap the departing learner or reserve the seat."""
        learner = add_member(self.lo)
        rev = self.schedule_class(self.day, self.day + timedelta(days=1), cap=1)
        row = self.admit(rev, observe=False, person=learner)
        fields = dates.measurements(dates.sc_taking_state(row.pk, database_now()))["START"]
        fields["definition_reference"] = "conflicting evidence"
        observations = models.CourseDateObservation.objects.filter(taking=row)
        observations.create(taking=row, endpoint="START", recorded_at=database_now(), **fields)
        stored = observations.values().get()

        scope = LearnerScope(learner.credential, learner.identity_id, learner.access_epoch, self.lo.organism_id)
        with self.assertRaisesRegex(CourseRefused, "observation differs"):
            actions.withdraw(scope=scope, taking=row.pk, request=uuid4(), confirmed=True, csrf_checked=True)
        self.assertFalse(models.CourseWithdrawal.objects.filter(taking=row).exists())

        with self.assertLogs(actions.__name__, "WARNING") as log:
            self.leave(self.departure(row))
        self.assertTrue(any(str(row.pk) in line and "Governor review" in line and "observation differs" in line
                            for line in log.output), log.output)
        row.membership.refresh_from_db()
        self.assertEqual(row.membership.state, "ENDED")
        self.assertEqual(observations.values().get(), stored)
        self.assertEqual(models.CourseWithdrawal.objects.get(taking=row).cause, "DEPARTURE")
        self.assertEqual(dates.sc_taking_state(row.pk, database_now()).status, "WITHDRAWN")
        self.assertEqual(self.accept(rev).learner, self.actor)

    def test_unclear_history(self):
        """A bad record needs review without guessing its end or preventing the other exit."""
        learner = add_member(self.lo)
        rev = self.schedule_class(self.day, self.day + timedelta(days=1))
        bad = self.accept(rev, learner)
        good = self.accept(self.another_offer(), learner)
        with taking.historical(bad), self.assertLogs(actions.__name__, "WARNING") as log:
            self.leave(self.departure(good))
        self.assertIn(str(bad.pk), " ".join(log.output))
        self.assertIn("Governor review", " ".join(log.output))
        self.assertFalse(models.CourseWithdrawal.objects.filter(taking=bad).exists())
        self.assertFalse(models.CourseDateObservation.objects.filter(taking=bad, endpoint="END").exists())
        self.check_exit(good)

    def test_other_organisation_and_circle(self):
        """Leaving a Circle alone keeps the place. Leaving one organisation cannot end another's place."""
        other = type(self)()
        other.setUp()
        abroad = other.launch()
        member = self.join(other.actor)
        self.launch()
        local = self.accept(self.offer_row, other.actor)
        fixture = circles.CircleOperationsTests()
        fixture.lo = self.lo
        fixture.args = dict(credential=self.actor.credential, organism_uuid=self.lo.organism_id)
        participant = fixture.seat(self.owner, member)
        circle_commands.leave(credential=other.actor.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=participant.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.assertEqual(dates.sc_taking_state(local.pk, database_now()).status, "LIVE")
        self.leave(self.departure(local))
        self.check_exit(local)
        self.assertEqual(dates.sc_taking_state(abroad.pk, database_now()).status, "LIVE")
        self.assertEqual(models.CourseWithdrawal.objects.count(), 1)

    def test_a_course_somebody_took_stays_on_record_and_the_page_says_so(self):
        """Direction 357, point 2 (ruling ABZ1). Their place on the Course is still there after a removal, without their name."""
        from core import removal, removal_pages, removal_press, support as requests
        from tests import test_removal_press as press
        self.asker, self.organisation = add_member(self.lo), self.lo
        self.privacy = models.LivingOrganism.objects.get(pk=self.lo.pk).founder_identity
        self.accept(self.schedule_class(self.day + timedelta(days=1), self.day + timedelta(days=2)), self.asker)
        # The class is tomorrow. A place on it and a name on it are on record, and nobody took or taught it yet (finding 117).
        self.assertTrue([line for line in removal_pages.stays(self.privacy, boards=False) if line.startswith("Courses you were named to teach")])
        self.asker.credential.set_password(press.PASSWORD)
        self.asker.credential.save(update_fields=["password"])
        with patch.object(requests, "tell_team", lambda *a, **k: None), patch.object(
                requests, "is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk):
            self.request = requests.ask_removal(self.asker, key=uuid4())
            self.assertIn("Courses you enrolled on stay on record, without your name.",
                          removal_pages.stays(self.asker, boards=False, request=self.request))
            checks = press.RemovalPressTests.ready(self)
            press.RemovalPressTests.leave(self)
            removal.decide(self.privacy, self.request, removal.GRANTED)
            press.read_it(self.request)
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertIn("Courses you enrolled on were kept on record, without your name.",
                      removal_pages.stays(self.asker, boards=False, done=True, request=self.request))
        self.asker.refresh_from_db()
        self.assertEqual((models.CourseEnrolment.objects.filter(learner=self.asker).count(), self.asker.display_name), (1, ""))
