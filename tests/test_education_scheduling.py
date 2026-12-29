"""Witness authenticated scheduling, exact Release choice and atomic teaching copies."""

from dataclasses import replace
from datetime import UTC, date, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from core import models
from django.db import connection, transaction
from django.test import TransactionTestCase
from src.intevia.services import education_curriculum_commands as courses
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services import education_admission as admission
from src.intevia.services.education_calendar import Calendar, ClassTime
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope, Scope
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_session_commands import Heads, save_reading_list
from tests import s015_0021_support as support
from tests import test_education_reading_list as lists
from tests import test_education_releases as releases
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads


def dated(placement, day=None, zone=None):
    """Use every item of the selected Release, including multi-Session fixtures."""
    release = models.CourseRelease.objects.filter(placement=placement).order_by("-number").first()
    if release is None:
        return None
    day = day or support.database_now().astimezone(UTC).date() + timedelta(days=30)
    rows = tuple(ClassTime(item.pk, day, time(10), day, time(11))
                 for item in release.items.order_by("position"))
    return Calendar(day - timedelta(days=1), day, day, rows, zone)


def edit_dates(*, previous, **rest):
    """New dates for a class. Its name and its number of places stay as they were read."""
    return scheduling.edit_class(previous=previous, seat_cap=previous.seat_cap, cohort_ref=previous.cohort_ref, **rest)


def release_plan(case, plan, collection, session, previous=None):
    # Each delivery choice belongs to its own real, immutable Course version.
    course = models.Course.objects.get(pk=case.placement.course_id)
    source = courses.Definition("Learning", "Read", "Compare", "Members", plan.educator, plan.delivery_mode)
    availability = {}
    if plan.delivery_mode == "SELF_DELIVERED":
        source = replace(source, estimated_duration_days=14)
        availability = {"opens_on": date(2027, 1, 5)}
    draft = courses.append_definition(
        scope=case.scope, request=uuid4(), course=plan.course, source=source,
        expected=course.current_version.lineage_reference, reason="Change delivery",
    )
    version = models.CourseVersion.objects.get(course=course, lineage_reference=draft.version)
    return seal_release(
        placement_id=case.placement.pk, definition_id=version.pk, previous=previous,
        collection=collection, versions=(session,), actor_id=case.actor.pk, enterer_id=case.actor.pk,
        authority="fixture", reason="Confirm delivery", request=uuid4(), clock=support.database_now, **availability,
    )


def peer_offer(case):
    educator = lists.ReadingListTests.colleague(case)
    peer = models.Identity.objects.get(identity_id=educator.identity)
    plan = replace(case.plan, educator=educator.identity)
    seal = release_plan(case, plan, case.empty.reference, case.save.reference)
    offer = case.offer(plan)
    case.assertEqual(offer.release, seal.reference, "The class offer lost its selected Release.")
    return peer, educator, offer


def menu_offer(case, previous):
    seal = release_plan(case, case.menu, case.empty.reference, case.save.reference, previous)
    menu = scheduling.current_availability(case.placement, seal.reference)
    case.assertIsNotNone(menu, "The release did not create its availability.")
    case.assertEqual(menu.starting_release.reference, seal.reference, "The menu lost its selected Release.")
    return scheduling.Scheduled(menu.pk, seal.reference, menu.occurred_at)


class SchedulingFixture:
    command = releases.ReleaseTests.command

    common = releases.ReleaseTests.common

    seal = releases.ReleaseTests.seal

    refused = releases.ReleaseTests.refused

    contended_commands = releases.ReleaseTests.contended_commands

    def setUp(self):
        releases.ReleaseTests.setUp(self)
        self.scope = Scope(
            self.actor.credential,
            self.actor.identity_id,
            self.actor.access_epoch,
            self.lo.organism_id,
            self.owner.circle_uuid,
        )
        self.plan = scheduling.Schedule(
            self.placement.course.course_id,
            "EDUCATOR_LED",
            "PINNED",
            self.actor.identity_id,
            cohort_ref="Winter",
        )
        self.menu = replace(
            self.plan,
            delivery_mode="SELF_DELIVERED",
            release_policy="CURRENT_APPROVED",
            educator=None,
            cohort_ref=None,
        )

    def offer(self, plan=None):
        plan = plan or self.plan
        if plan.delivery_mode == "EDUCATOR_LED" and plan.calendar is None:
            plan = replace(plan, calendar=dated(self.placement))
        return scheduling.prepare_schedule(scope=self.scope, plan=plan)

    def confirm(self, offer, **changes):
        values = {
            "scope": self.scope,
            "offer": offer,
            "request": uuid4(),
            "confirmed": True,
            "csrf_checked": True,
        }
        return scheduling.schedule_course(**(values | changes))

    def counts(self):
        return tuple(
            model.objects.count()
            for model in (
                models.ScheduledCourse,
                models.DeliveryEducator,
                models.DeliveryReading,
                models.DeliveryReadingItem,
            )
        )


class SchedulingTests(SchedulingFixture, TransactionTestCase):
    def test_schedule(self):
        """U8-SC-01. A led schedule and a self-led release each use their own trusted act instant."""
        peer, _, led = peer_offer(self)

        def confirm_with_clock(offer):
            readings = []

            def read_clock():
                readings.append(support.database_now())
                return readings[-1]

            with (
                patch.object(scheduling, "database_now", side_effect=read_clock) as clock,
                patch.object(scheduling, "_authority", wraps=scheduling._authority) as authority,
            ):
                receipt = self.confirm(offer)
            self.assertEqual(clock.call_count, 2, "Confirmation needs one act time and one authority recheck.")
            self.assertEqual(
                [check.args[-1] for check in authority.call_args_list],
                readings,
                "Authority must be checked at the first reading and verified again at the second.",
            )
            self.assertEqual(receipt.occurred_at, readings[0], "The receipt must keep the first clock reading.")
            return receipt, readings[0]

        result, led_at = confirm_with_clock(led)
        other = menu_offer(self, result.release)
        menu_at = models.CourseRelease.objects.get(reference=other.release).occurred_at
        with self.assertRaises(CourseRefused, msg="Self publication still allowed a second schedule."):
            self.offer(self.menu)
        delivery = models.ScheduledCourse.objects.get(pk=result.delivery)
        app = models.DeliveryEducator.objects.get(delivery=delivery)
        root = models.DeliveryReading.objects.get(delivery=delivery)
        self.assertEqual(
            (
                result.release,
                delivery.release_policy,
                delivery.cohort_ref,
                app.educator,
                app.membership.identity,
                root.size,
                root.personal,
            ),
            (led.release, "PINNED", "Winter", peer, peer, 0, False),
            "Empty class lost the selected Educator or Release.",
        )
        for row in (delivery, app, root):
            self.assertEqual(
                (row.actor, row.enterer, row.composer, row.occurred_at, row.request),
                (self.actor, self.actor, None, result.occurred_at, delivery.request),
                "The scheduling records disagree about the act.",
            )
        menu_delivery = models.ScheduledCourse.objects.get(pk=other.delivery)
        self.assertEqual(delivery.occurred_at, led_at, "The class must record the first clock reading.")
        self.assertEqual(menu_delivery.occurred_at, menu_at, "The self menu must record its first clock reading.")
        self.assertEqual(
            menu_delivery.release_policy,
            "PINNED",
            "New self availability must bind the exact release.",
        )
        self.assertFalse(
            models.DeliveryZone.objects.exists() or models.CourseEnrolment.objects.exists(),
            "Scheduling chose a zone or enrolled somebody.",
        )
        self.assertEqual(self.counts(), (2, 1, 1, 0), "The self menu acquired a teaching copy.")

    def test_authority(self):
        """U8-SC-02. A Coordinator may appoint another current member without giving a peer scheduling power."""
        seal_release(**self.seal())
        offer = self.offer()
        peer = fixtures.add_member(self.lo)
        stranger = replace(
            self.scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch
        )
        participant = lists.ReadingListTests.colleague(self)
        with self.assertRaisesRegex(CourseRefused, "Ask the Circle Coordinator", msg="A participant who is not the Circle's Coordinator prepared a schedule."):
            scheduling.prepare_schedule(scope=participant, plan=offer.plan)
        with self.assertRaisesRegex(CourseRefused, "delivery type on the released Course",
                                    msg="A led Release was offered as a self-delivered menu."):
            self.offer(self.menu)
        appointed = self.offer(replace(self.plan, educator=participant.identity))
        self.assertEqual(appointed.plan.educator, participant.identity,
                         "A Coordinator could not select a different current member.")
        _, foreign = fixtures.ordinary_birth(offering_choice="FREE")
        for changes in (
            {"scope": stranger},
            {"scope": replace(self.scope, identity=peer.identity_id)},
            {"scope": replace(self.scope, epoch=self.scope.epoch + 1)},
            {"scope": replace(self.scope, organisation=uuid4())},
            {"confirmed": False},
            {"csrf_checked": False},
        ):
            with self.assertRaises(CourseRefused, msg="Confirmation escaped its authority."):
                self.confirm(offer, **changes)
        for plan in (
            replace(self.plan, educator=foreign.identity_id),
            replace(self.plan, educator=None),
            replace(self.menu, educator=self.actor.identity_id),
            replace(self.plan, release_policy="CURRENT_APPROVED"),
        ):
            with self.assertRaises(CourseRefused, msg="An invalid appointment reached confirmation."):
                self.offer(plan)
        with self.assertRaisesRegex(CourseRefused, "Course changed", msg="An offer altered by the caller was confirmed."):
            self.confirm(replace(offer, plan=replace(offer.plan, educator=peer.identity_id)))
        with self.assertRaisesRegex(CourseRefused, "Course changed", msg="A changed cohort bypassed review."):
            self.confirm(replace(offer, plan=replace(offer.plan, cohort_ref="Spring")))
        self.assertEqual(self.counts(), (0, 0, 0, 0), "Refusal recorded a schedule.")
        result = self.confirm(appointed)
        self.assertEqual(models.DeliveryEducator.objects.get(delivery_id=result.delivery).educator.identity_id,
                         participant.identity, "The appointment reverted to the release nominee.")

    def test_stale_offer(self):
        """U8-SC-03. A changed or pending newest seal cannot switch or silently revive an offer."""
        with self.assertRaisesRegex(CourseRefused, "Release the Course", msg="An offer was prepared with no committed Release."):
            self.offer()
        first = seal_release(**self.seal())
        offer = self.offer()
        with transaction.atomic():
            seal_release(**self.seal(previous=first.reference))
            with self.assertRaisesRegex(CourseRefused, "Course changed", msg="An offer was confirmed while a newer Release was pending."):
                self.confirm(offer)
            with self.assertRaisesRegex(CourseRefused, "Course changed", msg="An offer was prepared while the newest Release was pending."):
                self.offer()
            transaction.set_rollback(True)
        new = seal_release(**self.seal(previous=first.reference))
        with self.assertRaisesRegex(CourseRefused, "Course changed", msg="An offer was confirmed after a newer Release was sealed."):
            self.confirm(offer)
        self.assertEqual(self.counts(), (0, 0, 0, 0), "The old offer created a class.")
        self.assertEqual(
            self.confirm(self.offer()).release, new.reference, "Fresh confirmation lost the new seal."
        )

    def test_copy_equality(self):
        """U8-SC-04. The teaching copy fixes every source field and current public edition together."""
        args = publishing._args(self.lo, self.actor)
        first, second = reads._publish(args), reads._publish(args)
        readings = (
            Reading(first.document_key, "REQUIRED", interest="AUTHOR"),
            Reading(second.document_key, "RECOMMENDED", self.identity),
        )
        saved = save_reading_list(
            scope=self.scope,
            heads=Heads(self.plan.course, None, self.empty.reference),
            readings=readings,
            request=uuid4(),
            reason="Assign two readings",
        )
        seal_release(**self.seal(collection=saved.reference))
        old = self.offer()

        def unavailable(execute, sql, params, many, context):
            check = "public.lib_document_publication_complete(t)"
            if check in sql:
                sql = sql.replace(check, f"({check} AND t.version_id <> {int(second.version_id)})")
            return execute(sql, params, many, context)

        with (
            connection.execute_wrapper(unavailable),
            self.assertRaisesRegex(CourseRefused, r"^Reading 2 is unavailable\. Check this item\.$", msg="A class was scheduled with an unavailable reading."),
        ):
            self.confirm(old)
        reads._publish(args, first)
        with self.assertRaisesRegex(CourseRefused, "Course changed", msg="A stale offer was confirmed after its reading changed."):
            self.confirm(old)
        result = self.confirm(self.offer())
        source = models.CourseCollectionRevision.objects.get(reference=saved.reference)
        root = models.DeliveryReading.objects.get(delivery_id=result.delivery)
        revise_collection(**self.common(source.reference), readings=())
        columns = ("position", "document_id", "level", "session_id", "declarations")
        expected = list(source.items.order_by("position").values_list(*columns))
        self.assertEqual(
            (root.source_revision, root.size, expected[0][-1], expected[1][3]),
            (
                source,
                2,
                {str(self.actor.identity_id): {"kind": "AUTHOR", "revision": str(saved.reference)}},
                self.save.session_id,
            ),
            "The fixture must include authorship and Session scope.",
        )
        actual = models.DeliveryReadingItem.objects.filter(revision=root).order_by("position")
        self.assertEqual(
            list(actual.values_list(*columns, "publication_number")),
            [expected[0] + (2,), expected[1] + (1,)],
            "Copy changed scope, credit, order or edition.",
        )
        learner = LearnerScope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                               self.lo.organism_id)
        check = admission.Proposal(self.plan.course, root.delivery.starting_release.reference, root.delivery_id,
                                   self.owner.circle_uuid, root.pk, admission.CONSENT, uuid4())
        with transaction.atomic(), patch.object(admission, "database_now", return_value=root.delivery.starts_at):
            held = admission.check_place(scope=learner, proposal=check)
            self.assertEqual(held.editions, ((first.document_key, 2), (second.document_key, 1)))
            with connection.execute_wrapper(unavailable), self.assertLogs(admission.__name__, "WARNING"), (
                self.assertRaisesRegex(CourseRefused, "reading is unavailable")
            ):
                admission.check_place(scope=learner, proposal=check)
        self.assertEqual(self.counts(), (1, 1, 1, 2), "A stale submission left a partial delivery.")

    def test_atomic_retry(self):
        """U8-SC-05. A failed copy can retry and competing confirmations share one immutable receipt."""
        first = seal_release(**self.seal())
        offer, request = self.offer(), uuid4()

        def submit():
            return self.confirm(offer, request=request)

        with (
            patch.object(scheduling, "_copy_collection", side_effect=CourseRefused("Copy unavailable.")),
            self.assertRaisesRegex(CourseRefused, "Copy unavailable", msg="A failed copy was not reported as a refusal."),
        ):
            submit()
        self.assertEqual(self.counts(), (0, 0, 0, 0), "Appointment survived a failed copy.")
        self.assertFalse(models.ScheduledClass.objects.exists(), "A class survived a failed copy.")
        receipt, waiting = self.contended_commands(submit, submit)
        self.assertEqual(waiting.result(), receipt, "Waiter did not replay the committed delivery.")
        seal_release(**self.seal(previous=first.reference))
        self.assertEqual(submit(), receipt, "A new Release displaced a prior success.")
        with self.assertRaisesRegex(CourseRefused, "different schedule", msg="A changed request under the same identifier was accepted."):
            self.confirm(self.offer(), request=request)
        self.assertEqual(self.counts(), (1, 1, 1, 0), "A retry duplicated an atomic record.")

    def test_child_order(self):
        """U8-SC-06. Appointment, zone and reading root cannot predate their Scheduled Course."""
        seal_release(**self.seal())
        result = self.confirm(self.offer())
        delivery = models.ScheduledCourse.objects.get(pk=result.delivery)
        app = models.DeliveryEducator.objects.get(delivery=delivery)
        root = models.DeliveryReading.objects.get(delivery=delivery, personal=False)
        at = delivery.occurred_at
        earlier = at - timedelta(seconds=1)

        def facts(moment):
            return {
                "actor": self.actor,
                "enterer": self.actor,
                "authority": "fixture",
                "request": uuid4(),
                "fingerprint": "a" * 64,
                "occurred_at": moment,
            }

        with transaction.atomic():
            fresh = models.ScheduledCourse.objects.create(
                **facts(at),
                starting_release=delivery.starting_release,
                delivery_mode="EDUCATOR_LED",
                release_setting="ALL_AT_ENROLMENT",
                release_policy="PINNED",
                audience="ORGANISATION_MEMBERS",
                evaluation_purpose="Feedback",
            )
            with self.refused("sc_a_guard"):
                models.DeliveryEducator.objects.create(
                    **facts(earlier), delivery=fresh, educator=self.actor, membership=app.membership
                )
            with self.refused("sc_r_guard"):
                models.DeliveryReading.objects.create(
                    **facts(earlier), delivery=fresh, source_revision=root.source_revision, personal=False, size=root.size
                )
            transaction.set_rollback(True)
        with self.refused("sc_z_guard"):
            models.DeliveryZone.objects.create(**facts(earlier), appointment=app, zone="UTC")
        zone = models.DeliveryZone.objects.create(**facts(at), appointment=app, zone="UTC")
        self.assertEqual(zone.occurred_at, at, "Equal instants must be permitted.")
