"""Exercise database boundaries for scheduled Courses, delivery readings and retained takings."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

from core import models
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase
from src.intevia.services import education_curriculum_commands as courses
from src.intevia.services import education_personal_dates as actions
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_taking_dates as dates
from src.intevia.services.education_admission import CONSENT, Proposal, Taken, take_place
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope, Scope
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_sessions import record_session
from tests import s015_0021_support as support
from tests import test_education_releases as releases
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_education_scheduling import dated

TABLES = (
    models.ScheduledCourse,
    models.DeliveryEducator,
    models.DeliveryZone,
    models.DeliveryReading,
    models.DeliveryReadingItem,
    models.CourseEnrolment,
)
HEAD = "0163_scheduled_course_enrolment"


def coordinator(case):
    return Scope(case.actor.credential, case.actor.identity_id, case.actor.access_epoch,
                 case.lo.organism_id, case.owner.circle_uuid)


def open_class(case):
    day = support.database_now().astimezone(UTC).date()
    calendar = replace(dated(case.placement, day), opens_on=day, ends_on=day + timedelta(days=1))
    plan = scheduling.Schedule(case.placement.course.course_id, "EDUCATOR_LED", "PINNED",
                               case.actor.identity_id, calendar=calendar)
    scope = coordinator(case)
    offer = scheduling.prepare_schedule(scope=scope, plan=plan)
    run = scheduling.schedule_course(scope=scope, offer=offer, request=uuid4(), confirmed=True, csrf_checked=True)
    return models.DeliveryReading.objects.get(delivery_id=run.delivery)


def self_menu(case, *, collection=None, versions=None):
    course = models.Course.objects.get(pk=case.placement.course_id)
    version = course.current_version
    if version.detail.delivery_mode != "SELF_DELIVERED":
        saved = courses.append_definition(
            scope=coordinator(case), request=uuid4(), course=course.course_id,
            expected=version.lineage_reference, reason="Allow independent study",
            source=courses.Definition("Independent study", "Read", "Compare",
                                      delivery_mode="SELF_DELIVERED", estimated_duration_days=14),
        )
        version = models.CourseVersion.objects.get(course=course, lineage_reference=saved.version)
    sealed = seal_release(**case.seal(
        definition_id=version.pk, previous=case.release.reference,
        collection=collection or case.release.collection.reference,
        versions=versions or (case.save.reference,), opens_on=support.database_now().astimezone(UTC).date(),
    ))
    case.release = models.CourseRelease.objects.get(reference=sealed.reference)
    return models.ScheduledCourse.objects.get(starting_release=case.release)


def withdraw(taking):
    learner = taking.learner
    scope = LearnerScope(learner.credential, learner.identity_id, learner.access_epoch,
                         taking.membership.living_organism.organism_id)
    result = actions.withdraw(scope=scope, taking=taking.pk, request=uuid4(), confirmed=True, csrf_checked=True)
    return models.CourseWithdrawal.objects.get(pk=result.event)


def direct_withdraw(taking, **changes):
    led = taking.delivery.delivery_mode == "EDUCATOR_LED"
    values = dict(taking=taking, actor=taking.learner, membership=taking.membership,
                  cause="LEARNER", request=uuid4(), decision_on=support.database_now().astimezone(UTC).date(),
                  prior_phase="CLASS" if led else "EXPECTED",
                  prior_day=taking.scheduled_last if led else taking.original_expected)
    return models.CourseWithdrawal.objects.create(**(values | changes))


class DeliveryDataTests(TransactionTestCase):
    command = releases.ReleaseTests.command
    common = releases.ReleaseTests.common
    seal = releases.ReleaseTests.seal
    refused = releases.ReleaseTests.refused

    def setUp(self):
        releases.ReleaseTests.setUp(self)
        self.member = self.membership(self.actor)
        self.release = self.issue(self.empty.reference)

    def membership(self, person):
        return models.OrganismMembership.objects.get(identity=person, living_organism=self.lo)

    def issue(self, collection, previous=None):
        result = seal_release(**self.seal(collection=collection, previous=previous))
        return models.CourseRelease.objects.get(reference=result.reference)

    def act(self, person=None, **changes):
        actor = person or self.actor
        return {
            "actor": actor,
            "enterer": actor,
            "request": uuid4(),
            "authority": "fixture",
            "fingerprint": "a" * 64,
            "occurred_at": support.database_now(),
        } | changes

    def schedule(self, mode="SELF_DELIVERED", **changes):
        return models.ScheduledCourse.objects.create(
            **self.act(
                starting_release=self.release,
                delivery_mode=mode,
                release_setting="ALL_AT_ENROLMENT",
                release_policy="PINNED" if mode == "EDUCATOR_LED" else "CURRENT_APPROVED",
                audience="ORGANISATION_MEMBERS",
                evaluation_purpose="Feedback",
            )
            | changes
        )

    def appoint(self, delivery, person=None, **changes):
        educator = person or self.actor
        return models.DeliveryEducator.objects.create(
            **self.act(delivery=delivery, educator=educator, membership=self.membership(educator)) | changes
        )

    def revision_for(self, delivery, person=None, **changes):
        return models.DeliveryReading.objects.create(
            **self.act(
                person,
                delivery=delivery,
                source_revision=self.release.collection,
                personal=False,
                size=self.release.collection.size,
            )
            | changes
        )

    def led(self, educator=None):
        with transaction.atomic():
            delivery = self.schedule("EDUCATOR_LED")
            appointment = self.appoint(delivery, educator)
            root = self.revision_for(delivery)
        return delivery, appointment, root

    def accept(self, offered, person=None):
        learner = person or self.actor
        scope = LearnerScope(learner.credential, learner.identity_id, learner.access_epoch, self.lo.organism_id)
        personal = isinstance(offered, models.ScheduledCourse)
        run = offered if personal else offered.delivery
        reading = self.release.collection.reference if personal else offered.pk
        proposal = Proposal(self.placement.course.course_id, self.release.reference, run.pk,
                            self.owner.circle_uuid, reading, CONSENT, uuid4())
        result = take_place(scope=scope, proposal=proposal, method="POST", confirmed=True, csrf_checked=True)
        self.assertIsInstance(result, Taken)
        row = models.CourseEnrolment.objects.get(pk=result.taking)
        self.assertEqual((row.learner, row.delivery, row.request), (learner, run, proposal.request))
        self.assertEqual((row.occurred_at, row.recorded_at), (result.occurred_at, result.occurred_at))
        if personal:
            self.assertTrue(row.reading_revision.personal)
            self.assertEqual(row.reading_revision.source_revision, self.release.collection)
        else:
            self.assertEqual(row.reading_revision, offered)
        return row

    def direct(self, rev, person=None, **changes):
        learner = person or self.actor
        terms = dates.acceptance_dates(rev.delivery, self.release, support.database_now(),
                                       policy=dates.DEFAULT_POLICY if rev.personal else None)
        del terms["recorded_at"]
        values = dict(actor=learner, enterer=learner, learner=learner, request=uuid4(), authority="fixture",
                      delivery=rev.delivery, membership=self.membership(learner), accepted_release=self.release,
                      reading_revision=rev, consent_text=CONSENT, outcome_circle=self.owner,
                      evaluation_purpose="Feedback", **terms)
        return models.CourseEnrolment.objects.create(**(values | changes))

    def direct_start(self, menu, **changes):
        with transaction.atomic():
            rev = self.revision_for(menu, personal=True)
            return self.direct(rev, **changes)

    def booking_facts(self):
        return [list(model.objects.order_by("pk").values()) for model in (
            models.ScheduledCourse, models.ScheduledClass, models.CourseEnrolment, models.DeliveryReading,
            models.DeliveryReadingItem, models.CourseDateObservation, models.CourseWithdrawal)]

    def test_current_seal(self):
        """U8-DB-01. A legacy schedule cannot bypass the Coordinator or committed-seal checks."""
        peer = fixtures.add_member(self.lo)
        empty = {"plan": {"delivery_mode": "EDUCATOR_LED"}, "reviewed": []}
        for review in (None, {}, empty):
            with self.subTest(review=review), self.refused("sc_d_proof"):
                self.schedule("EDUCATOR_LED", fingerprint=None, reviewed_input=review)
        with self.refused("sc_d_guard"):
            self.schedule("EDUCATOR_LED", fingerprint=None,
                          reviewed_input=empty | {"reviewed": [empty["plan"]], "release": str(uuid4())})
        with self.refused("sc_d_guard"):
            self.schedule(fingerprint=None, opens_on=support.database_now().date(), calendar_zone="UTC")
        with self.refused("sc_d_guard"):
            self.schedule("EDUCATOR_LED", actor=peer, enterer=peer, reviewed_input={})
        with self.refused("sc_d_guard"):
            self.schedule(actor=peer, enterer=peer)
        with transaction.atomic():
            pending = self.issue(self.empty.reference, self.release.reference)
            with self.refused("sc_d_guard"):
                self.schedule(starting_release=pending)
            transaction.set_rollback(True)
        with self.refused("sc_policy"):
            self.schedule("EDUCATOR_LED", release_policy="CURRENT_APPROVED")
        shared = open_class(self)
        led = shared.delivery
        newer = self.issue(self.empty.reference, self.release.reference)
        before = self.booking_facts()
        with self.refused("sc_e_guard"):
            self.direct(shared, accepted_release=newer)
        stamp = support.database_now()
        for change, cause in (
            (dict(occurred_at=stamp), "sc_date_clock"),
            (dict(recorded_at=stamp), "sc_date_clock"),
            (dict(accepted_on=None), "sc_date_plan"),
            (dict(accepted_on=led.opens_on - timedelta(days=1)), "sc_date_midnight"),
            (dict(planned_start=None), "sc_date_class"),
            (dict(scheduled_last=led.ends_on + timedelta(days=1)), "sc_date_class"),
            (dict(end_kind="COMPLETED"), "sc_e_guard"),
        ):
            with self.subTest(change=change), self.refused(cause):
                self.direct(shared, **change)
        self.assertEqual(self.booking_facts(), before)
        seat = self.accept(shared)
        before = self.booking_facts()
        with self.refused("sc_d_guard"):
            models.ScheduledCourse.objects.filter(pk=led.pk).update(opens_on=led.opens_on + timedelta(days=1))
        with self.refused("sc_d_guard"):
            led.classes.update(starts_at=led.starts_at)
        with self.refused("sc_d_guard"):
            led.classes.all()._raw_delete(led.classes.db)
        self.assertEqual(self.booking_facts(), before)
        self.assertEqual(
            seat.accepted_release,
            led.starting_release,
            msg="A later learner must join the Release scheduled for the whole class.",
        )
        with self.refused("sc_d_guard"):
            self.schedule()
        with self.refused("sc_bounds"):
            at = support.database_now()
            self.schedule(starting_release=newer, starts_at=at, ends_at=at)
        current = self.schedule(starting_release=newer)
        with self.refused("sc_d_guard"):
            models.ScheduledCourse.objects.filter(pk=current.pk).update(starting_release=self.release)
        with self.refused("sc_d_proof"):
            self.schedule(starting_release=newer, authority="   ")
        with self.refused("sc_d_retry"):
            self.schedule(starting_release=newer, request=current.request)
        self.assertEqual(
            models.ScheduledCourse.objects.exclude(pk=led.pk).get().starting_release,
            newer,
            msg="Scheduling failed to preserve the latest committed Release.",
        )

        withdraw(seat)
        self.release = newer
        held = self_menu(self)
        pinned = self.release
        enrolment = self.accept(held, peer)
        later = self_menu(self)
        self.release = pinned
        with self.refused("sc_e_guard"):
            self.direct_start(held, accepted_release=later.starting_release)
        enrolment.refresh_from_db()
        self.assertEqual(enrolment.accepted_release, pinned,
                         "A pinned delivery lost the Release it offered.")

    def test_delivery_shape(self):
        """U8-DB-02. Exactly led deliveries require one complete appointment and shared root."""
        peer = fixtures.add_member(self.lo)
        with self.refused("sc_delivery_complete"):
            self.appoint(self.schedule("EDUCATOR_LED"))
        with self.refused("sc_delivery_complete"):
            self.revision_for(self.schedule("EDUCATOR_LED"))
        with self.refused("sc_a_guard"):
            self.appoint(self.schedule("EDUCATOR_LED"), peer, membership=self.member)
        menu = self.schedule()
        self.assertIsNone(menu.opens_on, "A legacy row was assigned an invented opening.")
        self.assertIsNone(menu.calendar_zone, "A legacy row was assigned an invented calendar.")
        with self.refused("sc_a_guard"):
            self.appoint(menu)
        with self.refused("sc_read_shape"):
            self.revision_for(menu)
        delivery, app, root = self.led(peer)
        with self.refused("sc_one_educator"):
            self.appoint(delivery)
        with self.refused("sc_read_root"):
            self.revision_for(delivery)
        with self.refused("sc_a_guard"):
            models.DeliveryEducator.objects.filter(pk=app.pk).update(educator=self.actor)
        with self.refused("sc_r_guard"):
            models.DeliveryReading.objects.filter(pk=root.pk).update(size=1)
        self.assertEqual(
            (app.educator, root.size),
            (peer, 0),
            msg="The named Educator and the empty shared list must survive together.",
        )

    def test_legacy_calendar(self):
        """U8-DB-09. Undated appointments need a real choice, legacy dates and self offers stay fixed."""
        scope = Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                      self.lo.organism_id, self.owner.circle_uuid)
        undated, appointment, _ = self.led()
        request = uuid4()
        for missing in ({}, {"zone": None}):
            with self.subTest(choice=missing), self.assertRaisesRegex(
                CourseRefused, r"^Choose a valid named time zone or UTC\.$", msg="Missing choice reached storage."
            ):
                scheduling.set_class_zone(scope=scope, delivery=undated.pk, request=request, **missing)
        self.assertFalse(models.DeliveryZone.objects.exists(), "A missing choice consumed the request.")
        choice = scheduling.set_class_zone(scope=scope, delivery=undated.pk, request=request, zone="UTC")
        self.assertEqual(models.DeliveryZone.objects.get(appointment=appointment).pk, choice.reference,
                         "A valid retry lost its one choice.")
        day = support.database_now().astimezone(UTC).date() + timedelta(days=10)
        left = datetime.combine(day, time.min, UTC)
        right = left + timedelta(days=1)
        with transaction.atomic():
            legacy = self.schedule("EDUCATOR_LED", starts_at=left, ends_at=right)
            self.appoint(legacy)
            self.revision_for(legacy)
        with self.assertRaisesRegex(CourseRefused, "class times are already fixed", msg="Legacy dates shifted."):
            scheduling.set_class_zone(scope=scope, delivery=legacy.pk, request=uuid4(), zone="Europe/London")
        self.assertEqual(models.DeliveryZone.objects.count(), 1, "A fixed class gained a zone.")
        menu = self.schedule(opens_on=day, starts_on=day, ends_on=day, starts_at=left,
                             ends_at=right, class_zone="UTC", calendar_zone="UTC", reviewed_input={})
        for run in (undated, menu):
            with self.subTest(mode=run.delivery_mode), self.refused("sc_d_guard"), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE core_scheduledcourse SET opens_on=%s, starts_on=%s, ends_on=%s, "
                    "starts_at=%s, ends_at=%s WHERE id=%s",
                    [day - timedelta(days=1), day, day, left, right, run.pk],
                )

    def test_zone(self):
        """U8-DB-03. Only the appointed Educator may replace implicit UTC once with a named zone."""
        peer = fixtures.add_member(self.lo)
        _, app, _ = self.led(peer)
        zones = models.DeliveryZone.objects
        self.assertFalse(zones.exists(), msg="An appointment alone must leave UTC implicit.")
        with self.refused("sc_z_guard"):
            zones.create(**self.act(appointment=app, zone="UTC"))
        for name in ("Not/AZone", "posix/Europe/London", "right/Europe/London"):
            with self.subTest(zone=name), self.refused("sc_zone_name"):
                zones.create(**self.act(peer, appointment=app, zone=name))
        with self.assertRaises(IntegrityError, msg="The database admitted the alias GMT.") as gmt:
            with transaction.atomic():
                zones.create(**self.act(peer, appointment=app, zone="GMT"))
        self.assertEqual(gmt.exception.__cause__.diag.constraint_name, "sc_zone_name", "An unrelated error masked sc_zone_name.")
        self.assertEqual(gmt.exception.__cause__.diag.message_primary, "That is UTC. Choose UTC.",
                         "A shape-failing alias must still get the UTC cause.")
        zones.create(**self.act(peer, appointment=app, zone="Europe/London"))
        with self.refused("sc_zone_once"):
            zones.create(**self.act(peer, appointment=app, zone="UTC"))
        with self.refused("sc_z_guard"):
            zones.update(zone="UTC")
        self.assertEqual(
            zones.get().zone, "Europe/London", msg="A later write displaced the Educator’s chosen zone."
        )

        _, other, _ = self.led(peer)
        with self.assertRaises(IntegrityError, msg="The database admitted the alias Etc/UTC.") as alias:
            with transaction.atomic():
                zones.create(**self.act(peer, appointment=other, zone="Etc/UTC"))
        cause = alias.exception.__cause__.diag
        self.assertEqual(cause.constraint_name, "sc_zone_name", "An unrelated error masked sc_zone_name.")
        self.assertEqual(cause.message_primary, "That is UTC. Choose UTC.", "The database gave the wrong cause for a UTC alias.")
        self.assertFalse(zones.filter(appointment=other).exists(), "An alias consumed the stored choice.")
        zones.create(**self.act(peer, appointment=other, zone="UTC"))
        self.assertEqual(
            zones.get(appointment=other).zone, "UTC", msg="The Educator must be able to choose UTC explicitly."
        )

    def test_reading_integrity(self):
        """U8-DB-04. A shared list advances only through a complete, edition-bound Educator revision."""
        peer = fixtures.add_member(self.lo)
        root = open_class(self)
        delivery = root.delivery
        document = reads._publish(publishing._args(self.lo, self.actor)).document_key
        values = {
            "document_id": document,
            "position": 1,
            "level": "REQUIRED",
            "publication_number": 1,
            "session": self.save.session,
        }
        items = models.DeliveryReadingItem.objects

        def append():
            return self.revision_for(delivery, predecessor=root, size=1)

        with self.refused("sc_r_guard"):
            self.revision_for(delivery, peer, predecessor=root)
        with self.refused("sc_read_complete"):
            append()
        for change, cause in (
            ({"publication_number": 999}, "sc_i_guard"),
            ({"position": 2}, "sc_i_guard"),
            ({"declarations": {"unknown": {}}}, "sc_read_declarations"),
            ({"level": "OTHER"}, "sc_read_level"),
        ):
            with self.subTest(change=change), self.refused(cause):
                items.create(revision=append(), **(values | change))
        with transaction.atomic():
            rev = append()
            item = items.create(revision=rev, **values)
        with self.refused("sc_i_guard"):
            items.create(revision=rev, **values)
        with self.refused("sc_i_guard"):
            items.filter(pk=item.pk).update(position=2)
        with self.refused("sc_r_guard"):
            append()
        with self.refused("sc_e_guard"):
            self.direct(root)
        self.assertEqual(
            self.accept(rev).reading_revision,
            self.accept(rev, peer).reading_revision,
            msg="Both learners must accept the same current teaching list.",
        )

    def test_shared_session_pin(self):
        """U8-DB-08. Only the personal snapshot can use the later release’s new Session."""
        root = open_class(self)
        delivery = root.delivery
        later = uuid4()
        saved = record_session(**self.command(session_uuid=later))
        doc = reads._publish(publishing._args(self.lo, self.actor))
        collection = revise_collection(
            **self.common(self.empty.reference), readings=(Reading(doc.document_key, "REQUIRED", later),)
        )
        original = self.release
        menu = self_menu(self, collection=collection.reference, versions=(self.save.reference, saved.reference))
        newer = self.release
        self.release = original
        added = newer.items.get(session__session_uuid=later).session
        self.assertFalse(
            self.release.items.filter(session=added).exists(),
            "The extra Session must be absent from the starting release.",
        )

        def insert(session):
            rev = self.revision_for(delivery, predecessor=root, size=1)
            return models.DeliveryReadingItem.objects.create(
                revision=rev,
                document_id=doc.document_key,
                position=1,
                level="REQUIRED",
                publication_number=1,
                session=session,
            )

        with self.refused("sc_i_guard"):
            insert(added)
        with transaction.atomic():
            accepted = insert(self.save.session)
        self.assertEqual(
            accepted.revision.predecessor_id, root.pk, "The original Session must still permit a successor."
        )

        self.release = newer
        taking = self.accept(menu)
        personal = models.DeliveryReadingItem.objects.get(revision=taking.reading_revision)
        self.assertEqual(
            (taking.accepted_release_id, taking.reading_revision_id, personal.session_id),
            (newer.pk, personal.revision_id, added.pk),
            "The personal list must use the Session from the release actually accepted.",
        )

    def test_personal_snapshot(self):
        """U8-DB-05. A personal reading root belongs to exactly its learner, delivery and start seal."""
        menu = self_menu(self)
        peer = fixtures.add_member(self.lo)
        before = self.booking_facts()
        for change, cause in (
            (dict(outer_day=None), "sc_date_personal"),
            (dict(original_expected=menu.opens_on), "sc_date_personal"),
            (dict(multiplier=4), "sc_date_plan"),
        ):
            with self.subTest(change=change), self.refused(cause):
                self.direct_start(menu, **change)
        with self.refused("sc_read_complete"):
            self.revision_for(menu, personal=True)
        with self.refused("sc_e_guard"):
            self.direct_start(menu, person=peer)
        with transaction.atomic():
            sibling = self.schedule(release_policy="PINNED", opens_on=menu.opens_on, calendar_zone=menu.calendar_zone)
            with self.refused("sc_e_guard"):
                self.direct_start(menu, delivery=sibling)
            transaction.set_rollback(True)
        self.assertEqual(self.booking_facts(), before)
        with transaction.atomic():
            first = self.accept(menu)
            # Still our transaction's root, but it already belongs to an acceptance.
            with self.refused("sc_e_guard"):
                self.direct(first.reading_revision)
        before = self.booking_facts()
        with self.refused("sc_live"):
            self.direct_start(menu)
        with self.refused("sc_e_guard"):
            self.direct(first.reading_revision, peer)
        self.assertEqual(self.booking_facts(), before)
        withdraw(first)
        with self.refused("sc_e_guard"):
            self.direct(first.reading_revision)
        document = reads._publish(publishing._args(self.lo, self.actor)).document_key
        changed = revise_collection(
            **self.common(self.empty.reference), readings=(Reading(document, "REQUIRED"),)
        )
        old = self.release
        menu = self_menu(self, collection=changed.reference)
        with self.refused("sc_r_guard"):
            self.revision_for(menu, size=0, personal=True)
        with transaction.atomic():
            rev = self.revision_for(menu, source_revision=old.collection, size=0, personal=True)
            with self.refused("sc_e_guard"):
                self.direct(rev)
            transaction.set_rollback(True)
        second = self.accept(menu, peer)
        item = models.DeliveryReadingItem.objects.get(revision=second.reading_revision)
        self.assertEqual((item.document_id, item.publication_number, item.level), (document, 1, "REQUIRED"))
        first.refresh_from_db()
        self.assertEqual(
            (
                first.accepted_release,
                first.reading_revision.size,
                second.accepted_release,
                second.reading_revision.size,
            ),
            (old, 0, self.release, 1),
            msg="A later Release changed the first learner’s record or failed to reach the next learner.",
        )

    def test_terminal_receipt(self):
        """U8-DB-06. Only the learner can withdraw once. Accepted facts and earlier receipts are retained."""
        menu = self_menu(self)
        peer = fixtures.add_member(self.lo)
        with self.refused("sc_e_guard"):
            self.direct_start(menu, membership=self.membership(peer))
        with self.refused("sc_self"):
            self.direct_start(menu, enterer=peer)
        with self.refused("sc_e_guard"):
            self.direct_start(menu, consent_text=" ")
        with self.refused("sc_e_guard"):
            self.direct_start(menu, explanation_document_id=uuid4(), explanation_publication=1)
        document = reads._publish(publishing._args(self.lo, self.actor)).document_key
        with self.refused("sc_e_guard"):
            self.direct_start(menu, explanation_document_id=document, explanation_publication=2)
        with self.refused("sc_e_guard"):
            self.direct_start(menu, explanation_publication=1)
        with self.refused("sc_e_guard"):
            self.direct_start(menu, explanation_document_id=document)
        # Even a real publication cannot be attached to a v1.0 acceptance.
        with self.refused("sc_e_guard"):
            self.direct_start(menu, explanation_document_id=document, explanation_publication=1)
        first = self.accept(menu)
        self.assertEqual((first.explanation_document_id, first.explanation_publication), (None, None))
        # Feedback changes independently of the accepted enrolment facts.
        answers = models.CourseFeedback.objects.filter(enrolment=first)
        self.assertFalse(answers.exists(), "An optional answer was created at enrolment.")
        feedback = models.CourseFeedback.objects.create(
            enrolment=first, answer="The first example helped.", saved_at=support.database_now()
        )
        with self.assertRaises(IntegrityError, msg="An enrolment held two answers.") as duplicate, transaction.atomic():
            models.CourseFeedback.objects.create(enrolment=first, answer="Another", saved_at=support.database_now())
        self.assertEqual(duplicate.exception.__cause__.sqlstate, "23505", "The unique link must refuse the duplicate.")
        feedback.answer = "More examples would help."
        feedback.saved_at = support.database_now()
        feedback.save(update_fields=["answer", "saved_at"])
        self.assertEqual(list(answers.values_list("answer", "saved_at")), [(feedback.answer, feedback.saved_at)],
                         "A revision must replace the one answer and retain its save time.")
        row = models.CourseEnrolment.objects.filter(pk=first.pk)
        original = row.values().get()
        before = self.booking_facts()
        end = {
            "ended_at": support.database_now(),
            "end_kind": "WITHDRAWN",
            "end_actor": self.actor,
            "end_authority": "learner",
            "end_request": uuid4(),
            "end_fingerprint": "b" * 64,
        }
        with self.refused("sc_e_guard"):
            row.update(**(end | {"end_actor": peer}))
        with self.refused("sc_keep_history"):
            row.update(**(end | {"end_request": None}))
        with self.refused("sc_e_guard"):
            row.update(**end, consent_text="Replacement")
        with self.refused("sc_keep_history"):
            row.update(**end)
        with self.refused("sc_e_guard"):
            row._raw_delete(row.db)
        with self.refused("sc_date_actor"):
            direct_withdraw(first, actor=peer, membership=self.membership(peer))
        with self.refused("sc_date_actor"):
            models.PersonalFinish.objects.create(
                taking=first, actor=peer, membership=self.membership(peer), request=uuid4(),
                prior_phase="EXPECTED", prior_day=first.original_expected, decision_on=first.accepted_on,
            )
        with self.refused("sc_date_request"):
            direct_withdraw(first, request=first.request)
        self.assertEqual(self.booking_facts(), before)
        receipt = withdraw(first)
        before = self.booking_facts()
        with self.refused("sc_e_retry"):
            self.direct_start(menu, request=receipt.request)
        with self.refused("sc_e_retry"):
            self.direct_start(menu, request=first.request)
        with self.refused("sc_date_stale"):
            direct_withdraw(first)
        with self.refused("sc_keep_history"):
            models.CourseWithdrawal.objects.filter(pk=receipt.pk).delete()
        self.assertEqual(dates.sc_taking_state(first.pk, support.database_now()).status, "WITHDRAWN")
        self.assertEqual(self.booking_facts(), before)
        self.assertEqual(row.values().get(), original)
        again = self.accept(self_menu(self))
        self.assertNotEqual(again.reading_revision_id, first.reading_revision_id,
                            "A retake reused a prior learner snapshot.")
        with self.refused("sc_date_request"):
            direct_withdraw(again, request=receipt.request)
        withdraw(again)
        with self.refused("sc_e_guard"):
            row.update(ended_at=None)
        with self.refused("sc_keep_history"):
            row.update(**end)

        # The pinned guard stops even a well-formed old end before the legacy constraints.
        # Exercise the installed checks and partial index on isolated receipt copies.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                CREATE TEMP TABLE old_receipts (LIKE public.core_courseenrolment INCLUDING CONSTRAINTS)
                ON COMMIT DROP
            """)
            cursor.execute("SELECT pg_get_indexdef('public.sc_end_retry'::regclass)")
            index = cursor.fetchone()[0]
            self.assertIn(" ON public.core_courseenrolment ", index)
            cursor.execute(index.replace(" ON public.core_courseenrolment ", " ON pg_temp.old_receipts "))
            cursor.execute("""
                INSERT INTO pg_temp.old_receipts
                SELECT * FROM public.core_courseenrolment WHERE id IN (%s, %s)
            """, [first.pk, again.pk])
            self.assertEqual(cursor.rowcount, 2)
            statement = """
                UPDATE pg_temp.old_receipts SET ended_at=%s, end_kind='WITHDRAWN',
                    end_actor_id=%s, end_authority='learner', end_request=%s, end_fingerprint=%s WHERE id=%s
            """
            at = support.database_now()
            with self.refused("sc_end_complete"):
                cursor.execute(statement, [at, self.actor.pk, None, "b" * 64, first.pk])
            values = [at, self.actor.pk, uuid4(), "b" * 64]
            cursor.execute(statement, [*values, first.pk])
            self.assertEqual(cursor.rowcount, 1)
            with self.refused("sc_end_retry"):
                cursor.execute(statement, [*values, again.pk])
        self.assertEqual(
            (row.get().consent_text, row.get().reading_revision_id),
            (first.consent_text, first.reading_revision_id),
            msg="Withdrawal changed the original terms or reading reference.",
        )
