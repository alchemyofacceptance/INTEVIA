"""Exercise database boundaries for scheduled Courses, delivery readings and retained takings."""

from uuid import uuid4

from core import models
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_sessions import record_session
from tests import s015_0021_support as support
from tests import test_education_releases as releases
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads

TABLES = (
    models.ScheduledCourse,
    models.DeliveryEducator,
    models.DeliveryZone,
    models.DeliveryReading,
    models.DeliveryReadingItem,
    models.CourseEnrolment,
)
HEAD = "0163_scheduled_course_enrolment"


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

    def accept(self, rev, person=None, **changes):
        learner = person or self.actor
        return models.CourseEnrolment.objects.create(
            **self.act(
                learner,
                id=uuid4(),
                delivery=rev.delivery,
                learner=learner,
                membership=self.membership(learner),
                accepted_release=self.release,
                reading_revision=rev,
                consent_text="No evaluations apply.",
                outcome_circle=self.owner,
                evaluation_purpose="Feedback",
            )
            | changes
        )

    def start(self, menu, **changes):
        with transaction.atomic():
            rev = self.revision_for(menu, personal=True)
            return self.accept(rev, **changes)

    def test_current_seal(self):
        """U8-DB-01. Only the Coordinator can schedule against the latest committed seal."""
        peer = fixtures.add_member(self.lo)
        with self.refused("sc_d_guard"):
            self.schedule(actor=peer, enterer=peer)
        with transaction.atomic():
            pending = self.issue(self.empty.reference, self.release.reference)
            with self.refused("sc_d_guard"):
                self.schedule(starting_release=pending)
            transaction.set_rollback(True)
        with self.refused("sc_policy"):
            self.schedule("EDUCATOR_LED", release_policy="CURRENT_APPROVED")
        led, _, shared = self.led()
        held = self.schedule(release_policy="PINNED")
        newer = self.issue(self.empty.reference, self.release.reference)
        with self.refused("sc_e_guard"):
            self.accept(shared, accepted_release=newer)
        self.assertEqual(
            self.accept(shared).accepted_release,
            led.starting_release,
            msg="A later learner must join the Release scheduled for the whole class.",
        )
        with self.refused("sc_e_guard"):
            self.start(held, accepted_release=newer)
        self.assertEqual(
            self.start(held).accepted_release,
            self.release,
            msg="A pinned delivery lost the Release it offered.",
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
            models.ScheduledCourse.objects.exclude(pk__in=(held.pk, led.pk)).get().starting_release,
            newer,
            msg="Scheduling failed to preserve the latest committed Release.",
        )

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
        delivery, _, root = self.led(peer)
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
            return self.revision_for(delivery, peer, predecessor=root, size=1)

        with self.refused("sc_r_guard"):
            self.revision_for(delivery, predecessor=root)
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
            self.accept(root)
        self.assertEqual(
            self.accept(rev).reading_revision,
            self.accept(rev, peer).reading_revision,
            msg="Both learners must accept the same current teaching list.",
        )

    def test_shared_session_pin(self):
        """U8-DB-08. Only the personal snapshot can use the later release’s new Session."""
        delivery, _, root = self.led()
        menu = self.schedule()
        later = uuid4()
        saved = record_session(**self.command(session_uuid=later))
        doc = reads._publish(publishing._args(self.lo, self.actor))
        collection = revise_collection(
            **self.common(self.empty.reference), readings=(Reading(doc.document_key, "REQUIRED", later),)
        )
        issued = seal_release(
            **self.seal(
                previous=self.release.reference,
                collection=collection.reference,
                versions=(self.save.reference, saved.reference),
            )
        )
        newer = models.CourseRelease.objects.get(reference=issued.reference)
        added = newer.items.get(session__session_uuid=later).session
        self.assertFalse(
            self.release.items.filter(session=added).exists(),
            "The extra Session must be absent from the starting release.",
        )

        def insert(session, *, personal=False):
            rev = (
                self.revision_for(menu, personal=True)
                if personal
                else self.revision_for(delivery, predecessor=root, size=1)
            )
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
        with transaction.atomic():
            personal = insert(added, personal=True)
            taking = self.accept(personal.revision)
        self.assertEqual(
            (taking.accepted_release_id, taking.reading_revision_id, personal.session_id),
            (newer.pk, personal.revision_id, added.pk),
            "The personal list must use the Session from the release actually accepted.",
        )

    def test_personal_snapshot(self):
        """U8-DB-05. A personal reading root belongs to exactly its learner, delivery and start seal."""
        menu = self.schedule()
        sibling = self.schedule()
        peer = fixtures.add_member(self.lo)
        with self.refused("sc_read_complete"):
            self.revision_for(menu, personal=True)
        with self.refused("sc_e_guard"):
            self.start(menu, person=peer)
        with self.refused("sc_e_guard"):
            self.start(menu, delivery=sibling)
        first = self.start(menu)
        with self.refused("sc_live"):
            self.start(menu)
        with self.refused("sc_e_guard"):
            self.accept(first.reading_revision, peer, id=uuid4())
        with transaction.atomic():
            rev = self.revision_for(sibling, personal=True)
            taken = self.accept(rev)
            models.CourseEnrolment.objects.filter(pk=taken.pk).update(
                ended_at=support.database_now(),
                end_kind="WITHDRAWN",
                end_actor=self.actor,
                end_authority="learner",
                end_request=uuid4(),
                end_fingerprint="c" * 64,
            )
            with self.refused("sc_e_guard"):
                self.accept(rev)
            transaction.set_rollback(True)
        document = reads._publish(publishing._args(self.lo, self.actor)).document_key
        changed = revise_collection(
            **self.common(self.empty.reference), readings=(Reading(document, "REQUIRED"),)
        )
        old = self.release
        self.release = self.issue(changed.reference, old.reference)
        with self.refused("sc_r_guard"):
            self.revision_for(sibling, size=0, personal=True)
        with transaction.atomic():
            rev = self.revision_for(sibling, source_revision=old.collection, size=0, personal=True)
            with self.refused("sc_e_guard"):
                self.accept(rev)
            transaction.set_rollback(True)
        with transaction.atomic():
            rev = self.revision_for(menu, peer, personal=True)
            models.DeliveryReadingItem.objects.create(
                revision=rev, position=1, document_id=document, publication_number=1, level="REQUIRED"
            )
            second = self.accept(rev, peer)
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
        """U8-DB-06. Only the learner can end a taking once by withdrawal or completion while retaining accepted facts."""
        menu = self.schedule()
        peer = fixtures.add_member(self.lo)
        with self.refused("sc_e_guard"):
            self.start(menu, membership=self.membership(peer))
        with self.refused("sc_self"):
            self.start(menu, enterer=peer)
        with self.refused("sc_e_guard"):
            self.start(menu, consent_text=" ")
        with self.refused("sc_e_guard"):
            self.start(menu, explanation_document_id=uuid4(), explanation_publication=1)
        document = reads._publish(publishing._args(self.lo, self.actor)).document_key
        with self.refused("sc_e_guard"):
            self.start(menu, explanation_document_id=document, explanation_publication=2)
        with self.refused("sc_explanation_positive"):
            self.start(menu, explanation_publication=1)
        first = self.start(menu, explanation_document_id=document, explanation_publication=1)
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
        with self.refused("sc_e_guard"):
            row.update(**(end | {"end_kind": "COMPLETED", "end_actor": peer}))
        with self.refused("sc_end_complete"):
            row.update(**(end | {"end_request": None}))
        with self.refused("sc_e_guard"):
            row.update(**end, consent_text="Replacement")
        self.assertEqual(row.update(**end), 1, msg="Withdrawal must end exactly one taking.")
        with self.refused("sc_e_guard"):
            row.update(**end)
        with self.refused("sc_e_guard"):
            row._raw_delete(row.db)
        again = self.start(menu)
        self.assertNotEqual(
            again.reading_revision_id,
            first.reading_revision_id,
            msg="A retake reused a prior learner snapshot.",
        )
        next_row = models.CourseEnrolment.objects.filter(pk=again.pk)
        with self.refused("sc_end_retry"):
            next_row.update(**(end | {"ended_at": support.database_now()}))
        next_row.update(
            **(end | {"ended_at": support.database_now(), "end_request": uuid4(), "end_kind": "COMPLETED"})
        )
        with self.refused("sc_e_guard"):
            next_row.update(ended_at=None)
        self.assertEqual(
            (row.get().consent_text, row.get().reading_revision_id),
            (first.consent_text, first.reading_revision_id),
            msg="Withdrawal changed the original terms or reading reference.",
        )
