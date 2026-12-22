"""Test competing delivery grants and how plan limits apply to Course places."""
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import cq
from tests import cq_settings_support as motions
from src.intevia.services import education_authority as authority
from src.intevia.services import education_curriculum_commands as courses
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_session_commands as sessions
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from tests import test_cq_clarity as clarity
from src.intevia.services.education_draft_reads import read_drafts
from src.intevia.services.education_releases import revise_collection, seal_release
from src.intevia.services.education_sessions import record_session
from tests import test_education_curriculum as curriculum
from tests import test_education_session_commands as lesson
from tests.test_education_scheduling import dated, release_plan
from tests import test_law_acts as law


class AllocationFixture:
    topic = clarity.CQClarityTests.topic
    contended_commands = clarity.CQClarityTests.contended_commands
    collection = lesson.SessionCommandTests.collection
    args = lesson.SessionCommandTests.args
    proposal = lesson.SessionCommandTests.proposal
    confirm = lesson.SessionCommandTests.confirm

    def organisation(self, offering):
        self.lo, self.actor = law.ordinary_birth(offering_choice=offering)
        self.owner = curriculum.circle(self.lo, self.actor)
        self.scope = Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                           self.lo.organism_id, self.owner.circle_uuid)
        self.grant = authority.Proposal(self.actor.identity_id, "Teach reading")
        self.other = replace(self.scope, circle=curriculum.circle(self.lo, self.actor).circle_uuid)

    def decide(self, scope, ready, source=None):
        return authority.decide(scope, self.grant, preview=ready, request=uuid4(), source=source)

    def carry(self, board, voters, ready, title):
        journey, _, topic = self.topic(board, title=title, markdown=ready.words)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], voters)
        return UUID(str(motions.settle(journey, ballot, voters)["post_uuid"]))

    def draft(self):
        self.first = courses.save_course(
            scope=self.scope, course=uuid4(), request=uuid4(), reason="Prepare a lesson",
            source=courses.Definition("First", "Read", "Check a decision", "Adults", self.actor.identity_id, "EDUCATOR_LED"))
        self.placement = models.CoursePlacement.objects.get(course__course_id=self.first.course)
        self.heads = sessions.Heads(self.first.course, None, None)
        return self.first

    def compose(self):
        self.draft()
        self.collection()
        act = sessions.save_session(**self.args())
        return self.proposal(sessions.Selection(act.reference, act.reference))

    def run_offer(self, course):
        plan = scheduling.Schedule(course, "EDUCATOR_LED", "PINNED", self.actor.identity_id,
                                   calendar=dated(self.placement), cohort_ref=uuid4().hex)
        return scheduling.prepare_schedule(scope=self.scope, plan=plan)

    def schedule(self, offer, request):
        return scheduling.schedule_course(scope=self.scope, offer=offer, request=request,
                                          confirmed=True, csrf_checked=True)

    def two_heads(self, original, original_offer, original_key, second_decision):
        # The Beta grant on main has no end date. Exercise the two projections
        # at the package boundary without amending an entitlement or its guard.
        before = self.scope
        self.scope = self.other
        args = self.compose()
        kept = self.first
        pending = sessions.prepare_release(**args)
        heads = models.Curriculum.objects.filter(organisation=self.lo)

        def flags():
            return dict(heads.values_list("curriculum_uuid", "free_slot"))

        expected = {original.curriculum: True, kept.curriculum: False}
        self.assertEqual(flags(), expected, "Both physical heads must exist before expiry.")
        read = authority._read
        selected = False

        def projection(*values, **kwargs):
            state = read(*values, **kwargs)
            state["package"] = dict(tier="FREE", entitlement=None)
            if selected:
                target = str(self.other.circle)
                state["grants"] = {target: dict(state["grants"][target], tier="FREE")}
            return state

        change = replace(self.grant, prior_delivery=second_decision)
        with patch.object(authority, "_read", side_effect=projection):
            preview = authority.prepare_decision(self.other, change)
            self.assertIn(str(kept.curriculum) + " at " + kept.revision, preview.words,
                          "The retention proposal did not name the additional head.")
            self.assertNotIn(str(original.curriculum), preview.words, "The physical anchor entered the proposal.")
            for scope in (before, self.other):
                self.assertIsNone(read_drafts(scope=scope).grant, "Expiry left a writer before confirmation.")
                with self.assertRaises(CourseRefused, msg="A new save passed before selection."):
                    courses.save_course(scope=scope, request=uuid4(), course=uuid4(), reason="New",
                                        source=courses.Definition("New", "Read", "Compare"))
            with self.assertRaises(CourseRefused, msg="A pre-lapse offer made a release."):
                self.confirm(args, pending)
            detail = self.placement.course.current_version
            direct = dict(placement_id=self.placement.pk, actor_id=self.actor.pk, enterer_id=self.actor.pk,
                          authority="fixture", reason="Review", request=uuid4(), clock=authority.database_now)
            with self.assertRaises(CourseRefused, msg="A direct Session write survived expiry."):
                record_session(**direct, session_uuid=uuid4(), previous=None, kind="SAVE",
                               source=self.args()["source"], authors=(self.actor.pk,))
            with self.assertRaises(CourseRefused, msg="A direct Collection write survived expiry."):
                revise_collection(**direct, previous=self.heads.collection, readings=())
            with self.assertRaises(CourseRefused, msg="A direct release survived expiry."):
                seal_release(**direct, previous=None, definition_id=detail.pk, collection=self.heads.collection,
                             versions=(args["versions"][0].version,))
            self.assertEqual(read_drafts(scope=self.other, course=kept.course, version=kept.version).selected.title,
                             "First", "Expiry removed access to admitted history.")
            # Simulate only the post-confirmation read. The real decision and
            # its trigger are separate, mandatory PC evidence.
            selected = True
            self.assertFalse(read_drafts(scope=before).grant, "The historical free flag gave permission.")
            self.assertEqual(read_drafts(scope=self.other).grant, second_decision,
                             "The retained Circle did not resolve its own permission.")
            with self.assertRaises(CourseRefused, msg="A displaced Circle replayed a schedule."):
                scheduling.schedule_course(scope=before, offer=original_offer, request=original_key,
                                           confirmed=True, csrf_checked=True)
            with self.assertRaises(CourseRefused, msg="The foreign free anchor took an explicit save."):
                courses.save_course(scope=self.other, curriculum=original.curriculum, expected=original.revision,
                                    request=uuid4(), course=uuid4(), reason="Wrong list",
                                    source=courses.Definition("Wrong", "Read", "Compare"))
            fresh = sessions.prepare_release(**args)
            self.assertEqual((fresh.places.used, fresh.places.proposed), (0, 1),
                             "The retained head inherited another list’s count.")
            with self.assertRaises(CourseRefused, msg="A stale confirmation survived selection."):
                self.confirm(args, pending)
            sealed = self.confirm(args, fresh)
            self.assertEqual(self.confirm(args, fresh), sealed, "An exact release retry wrote twice.")
            save = dict(scope=self.other, course=uuid4(), request=uuid4(), reason="Another lesson",
                        source=courses.Definition("Second", "Read", "Review"))
            appended = courses.save_course(**save)
            self.assertEqual(appended.curriculum, kept.curriculum, "Implicit save chose the physical free flag.")
            self.assertEqual(courses.save_course(**save), appended, "A retry duplicated the placement.")
            explicit = courses.save_course(**dict(save, request=uuid4(), course=uuid4(),
                                                   curriculum=kept.curriculum, expected=appended.revision))
            self.assertEqual(explicit.curriculum, kept.curriculum, "Explicit selection changed the owner.")
            self.assertEqual(flags(), expected, "Selection changed a storage flag or created a third anchor.")

    def mixed_count(self, offering):
        self.organisation(offering)
        self.decide(self.scope, authority.prepare_decision(self.scope, self.grant))
        second = authority.prepare_decision(self.other, self.grant)
        beta = offering == "COMPLIMENTARY_BETA"
        self.assertEqual((bool(second.warning), bool(second.refusal)), (beta, not beta),
                         "A second faculty must expose its tier consequence before a decision.")
        if beta:
            self.decide(self.other, second)
        args = self.compose()
        first = self.first
        prepared = sessions.prepare_release(**args)
        self.assertEqual((prepared.places.used, prepared.places.proposed), (0, 1),
                         "A draft must not consume a release place.")
        saved = self.confirm(args, prepared)
        self.assertEqual(self.confirm(args, prepared), saved, "The first release was charged twice.")
        with self.assertRaises(CourseRefused, msg="A foreign owner could project another head."):
            authority.preview_places(self.other, curriculum=first.curriculum,
                                     course=first.course, action="EDUCATOR_LED")
        offer = self.run_offer(first.course)
        self.assertEqual(offer.places.proposed, 1, "The first led run shares the release place.")
        key = uuid4()
        receipt = self.schedule(offer, key)
        self.assertEqual(self.schedule(offer, key), receipt, "A retry took another place.")
        stale = self.run_offer(first.course)
        self.schedule(stale, uuid4())
        with self.assertRaises(CourseRefused, msg="A stale preview admitted a different count."):
            self.schedule(stale, uuid4())
        self.schedule(self.run_offer(first.course), uuid4())
        counted = authority.preview_places(self.scope, curriculum=first.curriculum,
                                           course=first.course, action="RELEASE")
        self.assertEqual((counted.used, counted.proposed), (3, 3),
                         "A new version must not consume a place or reset the count.")
        menu = scheduling.Schedule(first.course, "SELF_DELIVERED", "CURRENT_APPROVED")
        content = (self.heads.collection, args["versions"][0].version)
        self_led = release_plan(self, menu, *content, previous=saved.reference)
        self.assertIsNotNone(scheduling.current_availability(self.placement, self_led.reference),
                             "Publishing a self-led version did not supply its menu.")
        with self.assertRaises(CourseRefused, msg="Self-led launch offered an extra run."):
            scheduling.prepare_schedule(scope=self.scope, plan=menu)
        release_plan(self, offer.plan, *content, previous=self_led.reference)
        self.assertIsNone(scheduling.current_availability(self.placement, self_led.reference),
                          "A later release left the old self menu open.")
        fourth = self.run_offer(first.course)
        self.assertEqual((fourth.places.used, fourth.places.proposed, bool(fourth.places.warning),
                          bool(fourth.places.refusal)), (3, 4, beta, not beta),
                         "The fourth occurrence must cross the free limit.")
        if not beta:
            with self.assertRaisesRegex(CourseRefused, "three Course places",
                                        msg="A fourth free run was written."):
                self.schedule(fourth, uuid4())
        next_args = self.compose()
        mixed = sessions.prepare_release(**next_args)
        self.assertEqual((mixed.places.used, mixed.places.proposed, bool(mixed.places.warning)),
                         (3, 4, beta), "A different Course must also count the earlier runs.")
        if beta:
            self.confirm(next_args, mixed)
            for number in (3, 4):
                later = self.compose()
                view = sessions.prepare_release(**later)
                self.assertEqual(view.places.proposed, number + 2,
                                 "Distinct Courses must count alongside the extra runs.")
                self.assertTrue(view.places.warning, "A later Beta addition lost its warning.")
                self.confirm(later, view)
        else:
            with self.assertRaises(CourseRefused, msg="A mixed fourth place was admitted for free."):
                self.confirm(next_args, mixed)
            with transaction.atomic(), self.assertRaises(CourseRefused, msg="The old head was accepted."):
                authority.confirm_places(self.scope, curriculum=first.curriculum, course=first.course,
                                         action="EDUCATOR_LED", preview=fourth.places)


class EducationAuthorityTests(AllocationFixture, TransactionTestCase):
    def test_p04(self):
        """U8-AUTH-P04. Only one free delivery grant can win before the first Course exists."""
        self.organisation("FREE")
        voters = [self.actor, law.add_member(self.lo), law.add_member(self.lo)]
        board = dict(credential=self.actor.credential, organism_uuid=self.lo.organism_id)
        motions.configure(self, board, {"enabled": True})
        presenter = voters[1]
        self.other = replace(self.other, credential=presenter.credential, identity=presenter.identity_id,
                             epoch=presenter.access_epoch)
        left = authority.prepare_decision(self.scope, self.grant)
        right = authority.prepare_decision(self.other, self.grant)
        first_result = self.carry(board, voters, left, "Teach reading in the first Circle")
        other_result = self.carry(board, voters, right, "Teach reading in the second Circle")
        first, waiting = self.contended_commands(lambda: self.decide(self.scope, left, first_result),
                                                  lambda: self.decide(self.other, right, other_result))
        with self.assertRaises(CourseRefused, msg="The waiter used its stale view of free places."):
            waiting.result()
        state = authority.current(self.scope)
        self.assertEqual((state["version"], list(state["grants"])), (1, [str(self.scope.circle)]),
                         "The loser must leave no decision or grant.")
        self.assertFalse(models.Curriculum.objects.filter(organisation=self.lo).exists(),
                         "A grant must not create an empty curriculum.")
        with self.assertRaisesRegex(CourseRefused, "one delivering Circle",
                                    msg="A second free grant was admitted before first save."):
            self.decide(self.other, authority.prepare_decision(self.other, self.grant), other_result)
        head = self.draft()
        stored = models.CurriculumVersion.objects.get(lineage_reference=head.revision)
        self.assertEqual((stored.owner_id, stored.number, stored.course_count, first.version),
                         (self.owner.pk, 1, 1, 1), "The first real revision must belong to the winner.")

    def test_p05(self):
        """U8-AUTH-P05. The free tier counts a mixed list and refuses the fourth place."""
        self.mixed_count("FREE")
        self.assertEqual(authority._consequence("FREE", "RELEASE", 4, 4), ("", ""),
                         "A revision that adds no place must remain available above the free limit.")
        self.assertEqual(authority._consequence("SUBSCRIBER", "RELEASE", 3, 4), ("", ""),
                         "A continuing subscription must not receive a free-plan block.")

