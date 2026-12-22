"""Check the estimate on a released version and current authority to schedule it."""

import json
from dataclasses import replace
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands
from src.intevia.services import education_curriculum_commands as courses
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_draft_deletion import (
    Deletion,
    confirm_deletion,
    prepare_deletion,
)
from src.intevia.services.education_releases import seal_release
from tests import test_education_curriculum as curriculum
from tests.test_education_scheduling import SchedulingFixture, peer_offer


class AvailabilityFixture(SchedulingFixture):
    def draft(self, days):
        current = models.Course.objects.get(pk=self.placement.course_id).current_version
        return {"scope": self.scope, "request": uuid4(), "course": self.plan.course,
                    "expected": current.lineage_reference, "reason": "Set delivery",
                    "source": courses.Definition("Independent study", "Read", "Compare",
                                              delivery_mode="SELF_DELIVERED", estimated_duration_days=days)}

    def version(self, args):
        saved = courses.append_definition(**args)
        return models.CourseVersion.objects.get(course=self.placement.course, lineage_reference=saved.version)


class CourseDateTests(AvailabilityFixture, TransactionTestCase):
    def test_d01(self):
        """U8-DATES-D01. A self-led release preserves the exact version's positive estimate."""
        self.assertIsNone(self.definition.detail.estimated_duration_days,
                          "An older definition acquired an estimate without author input.")
        args = self.draft(14)
        for days in (False, 0, -1, 2.5, 2**31):
            with (
                self.assertLogs("src.intevia.services.education_delivery_mode", "WARNING") as refused,
                self.assertRaises(CourseRefused, msg="An invalid estimate reached a Course version."),
            ):
                self.version(dict(args, source=replace(args["source"], estimated_duration_days=days)))
            self.assertIn("Course append refused", refused.output[0], "The cause lost the append operation.")
        original = self.version(args)
        self.assertEqual(self.version(args), original, "Exact replay changed the Course version.")
        with self.assertRaisesRegex(CourseRefused, r"^This request already records a different Course change\.$"):
            courses.save_course(scope=self.scope, request=args["request"], course=uuid4(),
                                source=args["source"], reason="A new draft")
        with self.assertRaisesRegex(CourseRefused, r"^This request already records a different Course change\.$"):
            self.version(dict(args, source=replace(args["source"], estimated_duration_days=15)))
        # Change just one field of the retrieved receipt. The request digest
        # still matches, so neither comparison can hide behind the digest check.
        load = models.CourseVersion.from_db
        for field in ("course_id", "actor_access_epoch"):
            def different(*values):
                record = load(*values)
                if record.pk == original.pk and "idempotency_key" in record.__dict__:
                    setattr(record, field, getattr(record, field) + 1)
                return record

            with self.subTest(field=field), patch.object(models.CourseVersion, "from_db", different):
                with self.assertRaisesRegex(CourseRefused, r"^This request already records a different Course change\.$"):
                    self.version(args)
        opening = date(2027, 2, 1)
        receipt = seal_release(**self.seal(definition_id=original.pk, opens_on=opening))
        draft = self.draft(35)
        saved = courses.append_definition(**draft)
        later = models.CourseVersion.objects.get(course=self.placement.course, lineage_reference=saved.version)
        released = models.CourseRelease.objects.get(reference=receipt.reference)
        expected_pin = courses._digest({
            "version": original.lineage_reference, "audience": "", "educator": None, "delivery_mode": "SELF_DELIVERED",
            "grammar": "simple Markdown 1", "evaluation": "Feedback", "estimated_duration_days": 14,
        })
        self.assertEqual((released.definition.detail.payload_fingerprint, released.retention.detail_fingerprint),
                         (expected_pin, expected_pin), "The retained proof did not cover the fourteen days.")
        self.assertEqual((released.definition_id, released.definition.detail.estimated_duration_days,
                          later.detail.estimated_duration_days), (original.pk, 14, 35),
                         "A newer draft displaced the sealed estimate.")

        target = Deletion(saved.curriculum, saved.revision, saved.course, saved.version, saved.version,
                          uuid4(), "Discard the later draft")
        token = prepare_deletion(scope=self.scope, target=target)
        confirm_deletion(scope=self.scope, target=target, confirmation=token, confirmed=True, csrf_checked=True)
        detail = models.CourseVersionDetail.objects.filter(version=later)
        self.assertFalse(detail.exists(), "The draft still had detail before replay.")
        self.assertEqual(courses.append_definition(**draft), saved, "Erasure changed the append receipt.")
        for days in (14, None):
            changed = replace(draft["source"], estimated_duration_days=days)
            with self.assertRaisesRegex(CourseRefused, "different Course change",
                                        msg="Replay replaced or dropped the erased estimate."):
                courses.append_definition(**(draft | {"source": changed}))
        self.assertFalse(detail.exists(), "Replay restored erased detail.")

    def test_d05(self):
        """U8-DATES-D05. An erased first save still identifies its original unestimated request."""
        source = courses.Definition("First study", "Read", "Compare")
        args = {"scope": self.scope, "course": uuid4(), "request": uuid4(), "source": source, "reason": "Initial study"}
        with (
            self.assertLogs("src.intevia.services.education_delivery_mode", "WARNING") as refused,
            self.assertRaises(CourseRefused, msg="The first save accepted a zero duration."),
        ):
            courses.save_course(**(args | {"source": replace(source, estimated_duration_days=0)}))
        self.assertIn("Course save refused", refused.output[0], "The cause lost the save operation.")
        saved = courses.save_course(**args)
        rows = models.CourseVersionDetail.objects.filter(version__lineage_reference=saved.version)
        self.assertEqual(rows.get().payload_fingerprint, courses._digest({
            "version": saved.version, "audience": "", "educator": None, "delivery_mode": "",
            "grammar": "simple Markdown 1", "evaluation": "Feedback",
        }), "An absent estimate changed the legacy detail digest.")
        changed = args | {"source": replace(source, estimated_duration_days=7)}
        with self.assertRaisesRegex(CourseRefused, "different change", msg="A live retry added an estimate."):
            courses.save_course(**changed)
        target = Deletion(saved.curriculum, saved.revision, saved.course, saved.version, saved.version,
                          uuid4(), "Discard the first version")
        token = prepare_deletion(scope=self.scope, target=target)
        confirm_deletion(scope=self.scope, target=target, confirmation=token, confirmed=True, csrf_checked=True)
        self.assertFalse(rows.exists(), "The first version was not erased.")
        self.assertEqual(courses.save_course(**args), saved, "Erasure lost the original first-save receipt.")
        with self.assertRaisesRegex(CourseRefused, "different change", msg="An erased retry added an estimate."):
            courses.save_course(**changed)
        self.assertFalse(rows.exists(), "A first-save retry restored erased detail.")

    def test_d02(self):
        """U8-DATES-D02. Scheduling authority comes from current nomination or the owning Coordinator."""
        peer, educator, offer = peer_offer(self)
        plan = offer.plan
        for scheduler in (self.scope, educator):
            for cap in (0, -1, True, 1.5, 2147483648):
                with self.subTest(scheduler=scheduler.identity, cap=cap), self.assertRaisesRegex(
                    CourseRefused, "Enter a whole number of places above zero or leave it blank"
                ):
                    scheduling.prepare_schedule(scope=scheduler, plan=replace(plan, seat_cap=cap))
        self.assertFalse(models.ScheduledCourse.objects.exists())
        with self.assertRaises(CourseRefused, msg="Nomination conferred power to appoint another person."):
            scheduling.prepare_schedule(scope=educator, plan=replace(self.plan, calendar=plan.calendar))
        own = scheduling.prepare_schedule(scope=educator, plan=plan)
        first = self.confirm(own, scope=educator)
        app = models.DeliveryEducator.objects.get(delivery_id=first.delivery)
        self.assertEqual((app.actor, app.educator, app.delivery.starting_release.reference),
                         (peer, peer, offer.release), "The named Educator could not schedule this release alone.")
        fresh = scheduling.prepare_schedule(scope=educator, plan=plan)
        circle_commands.leave(credential=peer.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=fresh.reviewed[3],
                              confirmed=True, request_uuid=uuid4())
        with self.assertRaises(CourseRefused, msg="Lost Circle participation still allowed confirmation."):
            self.confirm(fresh, scope=educator)
        replacement = self.offer()
        second = self.confirm(replacement)
        self.assertEqual(models.DeliveryEducator.objects.get(delivery_id=second.delivery).educator, self.actor,
                         "The Coordinator could not appoint a current member after the nominee left.")
        self.assertEqual(list(models.ScheduledCourse.objects.filter(pk__in=[first.delivery, second.delivery])
                              .values_list("seat_cap", flat=True)), [None, None])
        pending = self.offer()
        other = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other, prior=self.teaching)
        with self.assertRaises(CourseRefused, msg="A withdrawn grant allowed scheduling."):
            self.confirm(pending)
        self.assertEqual(self.counts(), (2, 2, 2, 0), "A refused schedule left a child or removed a prior run.")

    def test_named_review(self):
        """U8-DB10. Only a legacy office act may rely on a digest without structured review."""
        peer, educator, offer = peer_offer(self)
        own = scheduling.prepare_schedule(scope=educator, plan=offer.plan)
        first = self.confirm(own, scope=educator)
        saved = models.ScheduledCourse.objects.get(pk=first.delivery)
        self.assertEqual(saved.actor, peer, "The control must use the non-office named Educator.")
        proof = saved.reviewed_input
        self.assertIsInstance(proof, dict, "The named writer must retain a structured review.")
        sql = """
            INSERT INTO core_scheduledcourse
                (id, actor_id, enterer_id, authority, occurred_at, request, fingerprint,
                 starting_release_id, delivery_mode, release_setting, release_policy,
                 audience, evaluation_purpose, reviewed_input)
            SELECT %s, %s, %s, authority, occurred_at, %s, %s, starting_release_id,
                   delivery_mode, release_setting, release_policy, audience,
                   evaluation_purpose, %s::jsonb FROM core_scheduledcourse WHERE id=%s
            RETURNING id
        """

        def insert(who, review, digest):
            with connection.cursor() as cursor:
                cursor.execute(sql, [uuid4(), who.pk, who.pk, uuid4(), digest, review, saved.pk])
                return cursor.fetchone()[0]

        digest = "f" * 64
        wrong_mode = proof | {"plan": proof["plan"] | {"delivery_mode": "SELF_DELIVERED"}}
        malformed = {
            "SQL null": None, "JSON null": "null", "scalar": "false", "array": "[]", "object": "{}",
            "wrong mode": json.dumps(wrong_mode), "empty review": json.dumps(proof | {"reviewed": []}),
            "other release": json.dumps(proof | {"release": str(uuid4())}),
        }
        for label, review in malformed.items():
            with self.subTest(review=label), self.refused("sc_d_guard"):
                insert(peer, review, digest)
        for label in ("SQL null", "JSON null", "array", "wrong mode"):
            with self.subTest(unsigned=label), self.refused("sc_d_proof"):
                insert(peer, malformed[label], None)
        # Test the immediate insert boundary only. No incomplete run is committed.
        with transaction.atomic():
            self.assertTrue(insert(peer, json.dumps(proof), digest), "Valid named review was refused.")
            self.assertTrue(insert(self.actor, None, digest), "Legacy office proof was refused.")
            transaction.set_rollback(True)
