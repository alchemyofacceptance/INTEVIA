"""Exercise the Educator's scoped teaching-list command on committed led deliveries."""

from dataclasses import replace
from datetime import UTC, timedelta
from unittest.mock import patch
from uuid import uuid4

from core import models
from django.test import TransactionTestCase
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_scheduling import TeachingReading
from src.intevia.services.education_session_commands import Heads, save_reading_list
from src.intevia.services.education_sessions import record_session
from tests import s015_0021_support as support
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_education_delivery_reading import TeachingListFixture
from tests.test_education_scheduling import dated


class TeachingListTests(TeachingListFixture, TransactionTestCase):
    def test_archive_boundary(self):
        """U8-LIST-05. Only unchanged assignments can carry an unavailable edition across a revision."""
        other = uuid4()
        second = record_session(**self.command(session_uuid=other))
        removed, retained, fresh = [reads._publish(self.args) for _ in range(3)]
        saved = save_reading_list(
            scope=self.scope,
            heads=Heads(self.plan.course, None, self.empty.reference),
            request=uuid4(),
            reason="Two assigned readings",
            readings=(
                Reading(removed.document_key, "REQUIRED", self.identity),
                Reading(retained.document_key, "REQUIRED", other, "AUTHOR"),
            ),
        )
        versions = (self.save.reference, second.reference)
        first = seal_release(**self.seal(collection=saved.reference, versions=versions))
        # HS2 permits retiring an ended class's readings once the Course moves on.
        past = support.database_now().astimezone(UTC).date() - timedelta(days=2)
        tip = self.schedule(replace(self.plan, calendar=dated(self.placement, past)))
        empty = revise_collection(**self.common(saved.reference), readings=())
        seal_release(**self.seal(collection=empty.reference, versions=versions, previous=first.reference))
        before = self.contents(tip.pk)
        service = publishing._generic(self.actor)

        def retire(document):
            resource = models.LibraryDocument.objects.get(document_key=document.document_key).resource
            for command in ("deprecate_library_resource", "archive_library_resource"):
                service.transition_resource(
                    identity=self.actor.credential,
                    resource_id=resource.resource_id,
                    command=command,
                    evidence_reference="fixture:reading:" + uuid4().hex,
                )
            resource.refresh_from_db()
            self.assertEqual(resource.state, "archived", "The unused reading must actually be archived.")

        retire(retained)
        result = self.edit(tip, ())
        current = models.DeliveryReading.objects.get(pk=result.reference)
        self.assertEqual(
            self.contents(current.pk),
            [(1, *before[1][1:])],
            "An unrelated removal must preserve the archived assignment and its credit at its new position.",
        )
        for document in (fresh, removed):
            retire(document)
            with self.assertRaisesRegex(
                CourseRefused,
                r"\AReading 2 is unavailable\. Check this item\.\Z",
                msg="A new or restored document must qualify at its proposed position.",
            ):
                self.edit(current, (TeachingReading(document.document_key, "REQUIRED", 1),))
        changed = (TeachingReading(retained.document_key, "RECOMMENDED"),)
        with self.assertRaisesRegex(
            CourseRefused,
            r"\AReading 1 is unavailable\. Check this item\.\Z",
            msg="A changed level must requalify the archived document.",
        ):
            self.edit(current, changed, session=other)
        with (
            patch.object(scheduling, "_check_editions", return_value=None),
            self.assertRaises(scheduling.SchedulingUnavailable, msg="Storage accepted the changed item.") as bad,
        ):
            self.edit(current, changed, session=other)
        self.assertEqual(
            bad.exception.__context__.__cause__.diag.constraint_name,
            "sc_i_guard",
            "The item guard itself must refuse the changed archived assignment.",
        )
        self.assertEqual(models.DeliveryReading.objects.count(), 2, "A refusal advanced the class list.")

    def test_course_wide(self):
        """U8-LIST-06. Course-wide additions, changes and removals preserve the Session assignment."""
        seal_release(**self.seal())
        tip = self.schedule()
        assigned, wide = [reads._publish(self.args) for _ in range(2)]
        first = self.edit(tip, (TeachingReading(assigned.document_key, "REQUIRED", 1),))
        current = models.DeliveryReading.objects.get(pk=first.reference)
        kept = self.contents(current.pk)
        item = TeachingReading(wide.document_key, "REQUIRED", 1)
        key = uuid4()
        added = self.edit(current, (item,), session=None, request=key)
        self.assertEqual(
            self.contents(added.reference),
            [*kept, (2, wide.document_key, 1, "REQUIRED", None, {})],
            "The new reading must apply to the whole class.",
        )
        with self.assertRaisesRegex(
            CourseRefused, "different change", msg="A Session edit replayed a course-wide request."
        ):
            self.edit(current, (item,), request=key)
        reads._publish(self.args, wide)
        current = models.DeliveryReading.objects.get(pk=added.reference)
        updated = self.edit(current, (TeachingReading(wide.document_key, "RECOMMENDED", 2),), session=None)
        self.assertEqual(
            self.contents(updated.reference),
            [*kept, (2, wide.document_key, 2, "RECOMMENDED", None, {})],
            "Changing the class reading must preserve its scope and pin the chosen edition.",
        )
        current = models.DeliveryReading.objects.get(pk=updated.reference)
        cleared = self.edit(current, (), session=None)
        self.assertEqual(self.contents(cleared.reference), kept, "Clearing class readings affected a Session.")

        # Once the last class-only use ends, a real archive prevents restoration.
        resource = models.LibraryDocument.objects.get(document_key=wide.document_key).resource
        service = publishing._generic(self.actor)
        for command in ("deprecate_library_resource", "archive_library_resource"):
            service.transition_resource(
                identity=self.actor.credential,
                resource_id=resource.resource_id,
                command=command,
                evidence_reference="fixture:restore:" + uuid4().hex,
            )
        current = models.DeliveryReading.objects.get(pk=cleared.reference)
        with self.assertRaisesRegex(
            CourseRefused,
            r"\AReading 2 is unavailable\. Check this item\.\Z",
            msg="Reinstating a removed reading must check whether the document has since been archived.",
        ):
            self.edit(current, (TeachingReading(wide.document_key, "RECOMMENDED", 2),), session=None)

    def test_session_content(self):
        """U8-LIST-07. Class edits cannot supply or replace the Course's sealed Session content."""
        seal_release(**self.seal())
        tip = self.schedule()

        def snapshot():
            pin = models.CourseReleaseItem.objects.get(release=tip.delivery.starting_release)
            return (
                pin.version_id,
                list(models.SessionAct.objects.filter(session=pin.session).order_by("pk").values()),
                models.SessionBody.objects.filter(version=pin.version).values().get(),
            )

        before = snapshot()
        with self.assertRaisesRegex(
            CourseRefused, r"\ACheck the reading\.\Z", msg="A Session source was accepted as a reading."
        ):
            self.edit(tip, (replace(self.words, title="Replacement"),))
        self.assertEqual(models.DeliveryReading.objects.count(), 1, "A content change created a revision.")
        item = TeachingReading(reads._publish(self.args).document_key, "REQUIRED", 1)
        self.edit(tip, (item,))
        self.assertEqual(snapshot(), before, "Editing readings changed the release pin, Session acts or words.")

    def test_head_time(self):
        """U8-LIST-08. A revision can match its head's time but cannot precede it."""
        seal_release(**self.seal())
        root = self.schedule()
        later = root.occurred_at + timedelta(microseconds=1)
        with patch.object(scheduling, "database_now", return_value=later):
            first = self.edit(root, ())
        tip = models.DeliveryReading.objects.get(pk=first.reference)
        with (
            patch.object(scheduling, "database_now", return_value=root.occurred_at),
            self.assertRaises(CourseRefused, msg="The earlier act reached the database.") as caught,
        ):
            self.edit(tip, ())
        self.assertEqual(
            str(caught.exception),
            "The class reading list changed. Check the current list and try again.",
            "The refusal must identify the list head rather than the appointment.",
        )
        with patch.object(scheduling, "database_now", return_value=later):
            equal = self.edit(tip, ())
        self.assertEqual(
            (equal.predecessor, equal.occurred_at, models.DeliveryReading.objects.count()),
            (tip.pk, later, 3),
            "Exactly one equal-time successor must be retained.",
        )
