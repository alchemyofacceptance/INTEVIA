"""Witness Course visibility decisions by the owning Circle Coordinator and the below-three boundary."""

import json
from contextlib import contextmanager
from importlib import import_module
from uuid import UUID, uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from src.intevia.services import cq, discussion
from src.intevia.services import education_release_reads as reader
from src.intevia.services.education_releases import revise_collection, seal_release
from src.intevia.services.education_sessions import SessionSource, record_session
from tests import cq_settings_support as motions
from tests import discussion_support
from tests import test_education_curriculum as curriculum
from tests import test_education_releases as releases
from tests import test_education_sessions as sessions
from tests import test_law_acts as fixtures


@contextmanager
def without_visibility():
    # DISC1-04 pattern. Project only this key as unavailable, preserving every grant.
    header = import_module("core.migrations.0072_discussion_boards").SE_HEADER
    with connection.cursor() as cursor:
        cursor.execute("SELECT prosrc FROM pg_proc WHERE oid="
                       "'public.s015_entitlement_effective(uuid,text,timestamptz)'::regprocedure")
        original = cursor.fetchone()[0]
        limited = "SELECT p_capability<>'COURSE_MEMBER_VISIBILITY' AND (" + original.strip() + ")"
        cursor.execute(header + limited + "$$;", params=None)
        try:
            yield
        finally:
            cursor.execute(header + original + "$$;", params=None)


class CoordinatorTests(TransactionTestCase):
    command = sessions.SessionTests.command
    common = releases.ReleaseTests.common
    configure = motions.configure

    def start(self, offering="COMPLIMENTARY_BETA"):
        self.lo, self.actor = fixtures.ordinary_birth(offering_choice=offering)
        self.general = dict(credential=self.actor.credential, organism_uuid=self.lo.organism_id)
        self.owner = curriculum.circle(self.lo, self.actor)
        self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
        self.local = self.general | {"circle_uuid": self.owner.circle_uuid}

    def decide(self, choice, previous, **changes):
        args = dict(self.local, request_uuid=uuid4(), choice=choice, predecessor=previous,
                    reason="Set the audience for this term")
        return cq.decide_course_visibility(**(args | changes))

    def test_single(self):
        """U7-VIS-03. A sole Coordinator decides both ways without a vote and a subsequent member sees the changes."""
        self.start()
        self.assertFalse(cq.settings(**self.local)["settings"]["enabled"], "Voting must start off.")
        key = uuid4()
        first = self.decide("ON", None, request_uuid=key)
        self.assertEqual(first, key, "The receipt lost its request key.")
        replay = self.decide("ON", None, request_uuid=str(key))
        self.assertIsInstance(first, UUID, "The decision must return a UUID.")
        self.assertIsInstance(replay, UUID, "Replay changed the receipt type.")
        self.assertEqual(replay, first, "Replay created a second version.")
        with self.assertRaises(cq.CQRefused, msg="An unchanged setting was accepted.") as same:
            self.decide("ON", first)
        self.assertEqual(same.exception.code, "CQ_COURSE_UNCHANGED", "Use the Course refusal.")
        self.assertEqual(str(same.exception), "This Circle already has that Course visibility setting.",
                         "The message must identify Course visibility.")
        second = self.decide("OFF", first)
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": second, "choice": "OFF"},
                         "The sole Coordinator could not close the Circle's Courses.")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT a.actor_id,a.authority_source->>'route',a.facts#>>'{authority,basis}',
                       a.facts#>>'{domain_plan,reason}',a.facts#>>'{domain_plan,predecessor}',e.enterer_identity_id
                FROM public.core_cqact a JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
                WHERE a.act_uuid=%s
            """, [second])
            self.assertEqual(cursor.fetchone(), (self.actor.pk, "CIRCLE_COORDINATOR", "VOTING_OFF",
                             "Set the audience for this term", str(first), self.actor.pk),
                             "The decision or its paired event lost authority, enterer, predecessor or reason.")
        self.placement, definition = curriculum.placed_course(self.lo, self.actor, self.owner)
        self.identity = uuid4()
        self.words = SessionSource("Title", "Aim", "Words", "First", "Notes", "Sources", "none")
        saved = record_session(**self.command())
        revision = revise_collection(**self.common(), readings=())
        release = seal_release(**self.common(), definition_id=definition.pk,
                               collection=revision.reference, versions=(saved.reference,))
        who = fixtures.add_member(self.lo)
        lookup = dict(course=self.placement.course.course_id, release=release.reference, credential=who.credential)
        self.assertIsNone(reader.read_release(**lookup), "Off leaked a Course.")
        third = self.decide("ON", second)
        self.assertIsNotNone(reader.read_release(**lookup), "On did not reach a member outside the Circle.")
        self.decide("OFF", third)
        self.assertIsNone(reader.read_release(**lookup), "Off left the Course visible.")
        self.assertIsNotNone(reader.read_release(**(lookup | {"credential": self.actor.credential})),
                             "The owning Circle lost access.")

    def test_small_circle(self):
        """U7-VIS-04. With voting on, one eligible Circle voter can decide despite three organisation members."""
        lo, founder = fixtures.ordinary_birth(offering_choice="COMPLIMENTARY_BETA")
        general = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        circle, coordinator = discussion_support.independent_circle(lo, founder)
        fixtures.add_member(lo)
        self.topic_category_ids = {}
        self.configure(general, {"enabled": True, "clarity_stage": False})
        self.local = general | {"credential": coordinator.credential, "circle_uuid": circle.circle_uuid}
        with self.assertRaises(discussion.DiscussionUnavailable, msg="Organisation office conferred Circle power."):
            self.decide("ON", None, credential=founder.credential)
        current = self.decide("ON", None)
        self.assertEqual(cq.circle_course_visibility(**self.local)["version"], current,
                         "The Circle Coordinator could not decide below three.")
        with connection.cursor() as cursor:
            cursor.execute("SELECT facts#>>'{authority,basis}',facts#>>'{authority,eligible_count}' "
                           "FROM public.core_cqact WHERE act_uuid=%s", [current])
            self.assertEqual(cursor.fetchone(), ("BELOW_THREE", "1"), "The wrong electorate was counted.")

    def test_precedence(self):
        """U7-VIS-11. Hidden Circles, bad choices, reasons, result pairs and stale predecessors follow storage order."""
        self.start()
        with self.assertRaises(cq.CQRefused, msg="Invalid choice and reason were accepted.") as bad:
            self.decide("MAYBE", None, reason="")
        self.assertEqual(bad.exception.code, "CQ_INPUT", "A blank reason masked the invalid choice.")
        with self.assertRaises(discussion.DiscussionUnavailable, msg="Input errors exposed a hidden Circle."):
            self.decide("MAYBE", None, circle_uuid=uuid4(), reason="")

        def storage_refuses(payload, code):
            with self.assertRaises(IntegrityError, msg="Storage accepted an invalid decision.") as bad_sql:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT public.edu_visibility_direct(%s,%s,%s::jsonb,stamp,stamp)
                        FROM (SELECT public.intevia_clock_statement() AS stamp) clock_read
                    """, [self.lo.pk, self.actor.pk, json.dumps(payload, default=str)])
            self.assertEqual(bad_sql.exception.__cause__.diag.message_primary, code,
                             "Storage and the command disagreed on refusal order.")

        with self.assertRaises(discussion.DiscussionUnavailable, msg="Missing Circle exposed input validation."):
            cq.decide_course_visibility(**self.general, request_uuid=uuid4(), predecessor=None,
                                        choice="MAYBE", reason="")
        for invalid in (None, "bad-circle"):
            with self.assertRaises(discussion.DiscussionUnavailable, msg="Bad Circle exposed input validation."):
                self.decide("MAYBE", None, circle_uuid=invalid, reason="")
            storage_refuses({} if invalid is None else {"circle": invalid}, "DISC_UNAVAILABLE")
        for changes, expected in (
            ({"reason": "", "first_result": uuid4()}, "CQ_COURSE_REASON"),
            ({"first_result": uuid4()}, "CQ_COURSE_RESULTS"),
            ({"repeat_result": uuid4()}, "CQ_COURSE_RESULTS"),
            ({"first_result": "bad-result", "repeat_result": uuid4()}, "CQ_COURSE_RESULTS"),
            ({}, "CQ_COURSE_STALE"),
        ):
            with self.assertRaises(cq.CQRefused, msg="A malformed decision was accepted.") as refused:
                self.decide("ON", "bad-previous", **changes)
            self.assertEqual(refused.exception.code, expected, "The predecessor masked an earlier refusal.")
            decision = dict(circle=self.owner.circle_uuid, choice="ON", predecessor="bad-previous", reason="Share")
            storage_refuses(decision | changes, expected)
        for payload in ([], {"circle": str(self.owner.circle_uuid), "choice": "MAYBE",
                             "reason": "", "predecessor": None}):
            with self.assertRaises(IntegrityError, msg="Storage accepted malformed input.") as bad_sql:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT public.edu_visibility_basis(%s,%s,%s::jsonb,public.intevia_clock_statement())
                    """, [self.lo.pk, self.actor.pk, json.dumps(payload)])
            self.assertEqual(bad_sql.exception.__cause__.diag.message_primary, "CQ_INPUT",
                             "Storage did not check shape and choice in the agreed order.")

    def test_lapse(self):
        """U7-VIS-05. Without the derived entitlement a Coordinator may turn Off but cannot turn On."""
        self.start()
        for reason in ("   ", "\u00a0", "\u2007\u202f", "é" * 1000):
            with self.assertRaises(cq.CQRefused, msg="The command accepted an invalid reason.") as invalid:
                self.decide("ON", None, reason=reason)
            self.assertEqual(invalid.exception.code, "CQ_COURSE_REASON", "Wrong reason refusal.")
            self.assertIsNone(invalid.exception.__cause__, "The command passed validation to storage.")
            with self.assertRaises(IntegrityError, msg="Storage accepted an invalid reason.") as error:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT public.edu_visibility_basis(%s,%s,
                            jsonb_build_object('circle',%s::text,'choice','ON','reason',%s::text,'predecessor',NULL),
                            public.intevia_clock_statement())
                    """, [self.lo.pk, self.actor.pk, self.owner.circle_uuid, reason])
            self.assertEqual(error.exception.__cause__.diag.message_primary, "CQ_COURSE_REASON",
                             "A different database refusal masked reason validation.")
        current = self.decide("ON", None, reason="é" * 999)
        with without_visibility():
            closed = self.decide("OFF", current)
            with self.assertRaises(cq.CQRefused, msg="A lapsed organisation reopened its Courses.") as error:
                self.decide("ON", closed)
            self.assertEqual(error.exception.code, "CQ_COURSE_SUBSCRIBER", "Another rule masked lapse.")
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": closed, "choice": "OFF"},
                         "Restoring access overrode the recorded Off.")

    test_precedence.ISOLATION_FULL_CAPTURE = True
    test_lapse.ISOLATION_FULL_CAPTURE = True
    test_single.ISOLATION_FULL_CAPTURE = True
    test_small_circle.ISOLATION_FULL_CAPTURE = True
