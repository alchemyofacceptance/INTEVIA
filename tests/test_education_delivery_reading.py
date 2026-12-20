"""Exercise the Educator's scoped teaching-list command on committed led deliveries."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from core import models
from django.test import TransactionTestCase
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, seal_release
from src.intevia.services.education_scheduling import TeachingReading
from src.intevia.services.education_session_commands import Heads, save_reading_list
from src.intevia.services.education_sessions import record_session
from tests import s015_0021_support as support
from tests import test_education_scheduling as base
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads


class TeachingListFixture:
    command = base.SchedulingTests.command

    common = base.SchedulingTests.common

    seal = base.SchedulingTests.seal

    contended_commands = base.SchedulingTests.contended_commands

    offer = base.SchedulingTests.offer

    confirm = base.SchedulingTests.confirm

    def setUp(self):
        base.SchedulingTests.setUp(self)
        self.args = publishing._args(self.lo, self.actor)

    def schedule(self, plan=None):
        delivery = self.confirm(self.offer(plan)).delivery
        return models.DeliveryReading.objects.get(delivery_id=delivery)

    def edit(self, tip, readings, **changes):
        kwargs = {
            "scope": self.scope,
            "delivery": tip.delivery_id,
            "request": uuid4(),
            "session": self.identity,
            "previous": tip.pk,
            "readings": readings,
        }
        return scheduling.revise_delivery_reading(**(kwargs | changes))

    def contents(self, key):
        return list(
            models.DeliveryReadingItem.objects.filter(revision_id=key)
            .order_by("position")
            .values_list(
                "position",
                "document_id",
                "publication_number",
                "level",
                "session__session_uuid",
                "declarations",
            )
        )


class TeachingListTests(TeachingListFixture, TransactionTestCase):
    def test_educator_only(self):
        """U8-LIST-01. Appointment and authenticated host standing govern both edit and replay."""
        peer, educator, offer = base.peer_offer(self)
        led = self.confirm(offer)
        tip = models.DeliveryReading.objects.get(delivery_id=led.delivery)
        menu = self.confirm(base.menu_offer(self, led.release))
        item = TeachingReading(reads._publish(self.args).document_key, "REQUIRED", 1)
        with self.assertRaisesRegex(CourseRefused, "Only the appointed", msg="Office displaced appointment."):
            self.edit(tip, (item,))
        with self.assertRaisesRegex(
            CourseRefused, "Course unavailable", msg="The self menu admitted an edit."
        ):
            self.edit(tip, (item,), delivery=menu.delivery, scope=educator)
        key = uuid4()
        with patch.object(scheduling, "database_now", wraps=support.database_now) as clock:
            receipt = self.edit(tip, (item,), scope=educator, request=key)
            self.assertEqual(clock.call_count, 1, "The edit must share one Clock instant.")
        for bad in (
            replace(educator, epoch=educator.epoch + 1),
            replace(educator, identity=self.actor.identity_id),
            replace(educator, organisation=uuid4()),
        ):
            with self.assertRaises(CourseRefused, msg="A changed security context replayed a receipt."):
                self.edit(tip, (item,), scope=bad, request=key)
        with patch.object(scheduling, "standing", side_effect=CourseRefused("No standing.")):
            with self.assertRaisesRegex(CourseRefused, "No standing", msg="A replay skipped host standing."):
                self.edit(tip, (item,), scope=educator, request=key)
        with patch.object(scheduling, "standing", return_value=SimpleNamespace(pk=-1)):
            with self.assertRaises(CourseRefused, msg="A replay ignored the appointment's membership."):
                self.edit(tip, (item,), scope=educator, request=key)
        row = models.DeliveryReading.objects.get(pk=receipt.reference)
        self.assertEqual(
            (row.actor, row.enterer, row.composer, row.occurred_at, row.predecessor),
            (peer, peer, None, receipt.occurred_at, tip),
            "Wrong Educator or previous revision.",
        )

    def test_session_scope(self):
        """U8-LIST-02. Only one pinned Session changes and retained readings keep their editions and credit."""
        second = uuid4()
        other = record_session(**self.command(session_uuid=second))
        wide, assigned, extra = [reads._publish(self.args) for _ in range(3)]
        saved = save_reading_list(
            scope=self.scope,
            heads=Heads(self.plan.course, None, self.empty.reference),
            request=uuid4(),
            reason="Two Sessions",
            readings=(
                Reading(wide.document_key, "REQUIRED"),
                Reading(assigned.document_key, "REQUIRED", self.identity, "AUTHOR"),
                Reading(extra.document_key, "RECOMMENDED", second),
            ),
        )
        issued = seal_release(
            **self.seal(collection=saved.reference, versions=(self.save.reference, other.reference))
        )
        first, sibling = self.schedule(), self.schedule()
        before = self.contents(first.pk)
        for doc in (wide, assigned, extra):
            reads._publish(self.args, doc)
        later = uuid4()
        new = record_session(**self.command(session_uuid=later))
        seal_release(
            **self.seal(
                collection=saved.reference,
                previous=issued.reference,
                versions=(self.save.reference, other.reference, new.reference),
            )
        )
        with self.assertRaisesRegex(
            CourseRefused, "Session from this class", msg="A later Session leaked in."
        ):
            self.edit(first, (), session=later)
        with self.assertRaisesRegex(
            CourseRefused, "different reading", msg="Course-wide work moved to a Session."
        ):
            self.edit(first, (TeachingReading(wide.document_key, "REQUIRED", 2),))
        edited = self.edit(first, (TeachingReading(assigned.document_key, "RECOMMENDED"),))
        expected = [
            before[0],
            (
                2,
                assigned.document_key,
                1,
                "RECOMMENDED",
                self.identity,
                {str(self.actor.identity_id): {"kind": "AUTHOR", "revision": str(saved.reference)}},
            ),
            before[2],
        ]
        self.assertEqual(
            self.contents(edited.reference), expected, "A pin, declaration or another assignment drifted."
        )
        self.assertEqual(
            (self.contents(first.pk), self.contents(sibling.pk)),
            (before, before),
            "The edit affected the prior revision or another class.",
        )
        current = models.DeliveryReading.objects.get(pk=edited.reference)
        self.assertEqual(
            (
                current.source_revision.reference,
                current.delivery.starting_release.reference,
                current.source_revision.items.get(position=2).level,
            ),
            (saved.reference, issued.reference, "REQUIRED"),
            "The template or class seal changed.",
        )
        cleared = self.edit(current, ())
        self.assertEqual(
            self.contents(cleared.reference),
            [before[0], (2, *before[2][1:])],
            "Clearing one Session disturbed another or broke numbering.",
        )

    def test_edition_and_replay(self):
        """U8-LIST-03. Only complete exact editions enter a revision and replay never advances it."""
        seal_release(**self.seal())
        tip = self.schedule()
        initial = reads._publish(self.args)
        reads._publish(self.args, initial)
        valid = TeachingReading(initial.document_key, "REQUIRED", 1)
        outsider, author = fixtures.ordinary_birth(offering_choice="FREE")
        foreign = reads._publish(publishing._args(outsider, author))
        for bad in (
            replace(valid, publication_number=3),
            replace(valid, document=foreign.document_key),
            replace(valid, document=publishing._add(self.args).document_key),
        ):
            with self.assertRaisesRegex(
                CourseRefused,
                r"\AReading 1 is unavailable\. Check this item\.\Z",
                msg="The wrong cause refused an edition.",
            ):
                self.edit(tip, (bad,))
        with self.assertRaisesRegex(CourseRefused, "once", msg="Duplicate entries reached the copy."):
            self.edit(tip, (valid, valid))
        self.assertEqual(
            models.DeliveryReading.objects.count(), 1, "An invalid submission advanced the chain."
        )
        request = uuid4()
        result = self.edit(tip, (valid,), request=request)
        self.assertEqual(
            result.warning,
            "Updating a class reading list is a subscriber feature. "
            "During Beta you can make this change; after Beta it will need a subscription.",
            "A free host must receive the Beta notice with its successful edit.",
        )
        next_tip = models.DeliveryReading.objects.get(pk=result.reference)
        newer = replace(valid, publication_number=2)
        latest = self.edit(next_tip, (newer,))
        self.assertEqual(
            self.edit(tip, (valid,), request=request), result, "Replay returned a later receipt."
        )
        with self.assertRaisesRegex(CourseRefused, "different change", msg="The request changed edition."):
            self.edit(tip, (newer,), request=request)
        self.assertEqual(
            (
                self.contents(result.reference)[0][2],
                self.contents(latest.reference)[0][2],
                models.DeliveryReading.objects.count(),
            ),
            (1, 2, 3),
            "An explicit pin or replay drifted.",
        )

    def test_revision_race(self):
        """U8-LIST-04. Two edits of one list head produce one successor and one stale refusal."""
        seal_release(**self.seal())
        tip = self.schedule()
        item = TeachingReading(reads._publish(self.args).document_key, "REQUIRED", 1)
        won, waiting = self.contended_commands(
            lambda: self.edit(tip, (item,)), lambda: self.edit(tip, (replace(item, level="RECOMMENDED"),))
        )
        with self.assertRaisesRegex(CourseRefused, "list changed", msg="The waiting edit used a spent head."):
            waiting.result()
        self.assertEqual(
            (
                models.DeliveryReading.objects.get(predecessor=tip).pk,
                self.contents(won.reference)[0][3],
                models.DeliveryReading.objects.count(),
            ),
            (won.reference, "REQUIRED", 2),
            "The second writer replaced or forked the list.",
        )
