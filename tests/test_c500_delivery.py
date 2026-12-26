"""Unsolicited updates belong to a committed fact and an admitted delivery cut."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import care_assistance, care_discussion, cq, cq_reads, discussion, discussion_posts
from tests import cq_settings_support as ballots
from tests.test_c500_care_guidance import footprint, start_before_delivery
from tests.test_c500_followups import case_at_result, receipts
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import policy_trial
from tests import test_cq_clarity as clarity_tests
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import activate_trustees


class DeliveryTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_phase_hold_does_not_starve_another_cause_and_close_rechecks_the_fact(self):
        with patch("tests.test_policy_revision_pages.activate_trustees",
                   side_effect=lambda scope, board: activate_trustees(scope, board, clarity=True)):
            scope, signature = case_at_result(self)
        first = start_before_delivery(title="Consider this revision", **signature)
        second = signature | {"request_uuid": uuid4()}
        start_before_delivery(title="Consider the alternative", **second)
        journey = scope | {"thread_uuid": first}
        opening = discussion_posts.read_thread(**journey)["posts"][0]["version_uuid"]
        cq.put_forward(**journey, version_uuid=opening, request_uuid=uuid4(), attachment=read_mandate(journey))
        cq.mark_prepared(**journey, request_uuid=uuid4())
        self.assertEqual(cq.phase(**journey)["phase"], "CLARITY")
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"]))
        cq.catch_up(credential=scope["credential"])
        self.assertEqual([r["cause"] for r in receipts()], [second["request_uuid"]])
        people = ballots.voters(journey)
        for voter in ballots.response_members(first, people):
            cq.confirm_clarity(**(journey | {"credential": voter.credential}),
                               request_uuid=uuid4(), version_uuid=opening)
        self.assertEqual(cq.phase(**journey)["phase"], "VOTING")
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"]))
        ballot = cq_reads.vote_status(**journey)["ballot"]
        with policy_trial():
            result = ballots.settle(journey, ballot, people)
        self.assertEqual(result["disposition"], "APPLIED")
        cq.catch_up(credential=scope["credential"])
        self.assertCountEqual([(r["kind"], r["cause"]) for r in receipts()],
                              [("POLICY_SUGGESTED", second["request_uuid"]), ("POLICY_IN_FORCE", result["post_uuid"])])
        self.assertFalse(discussion_posts.read_thread(**journey)["topic"]["closed"])

    def test_off_at_delivery_and_reenable_start_a_new_period(self):
        scope, signature = case_at_result(self)
        start_before_delivery(title="A proposal while assistance is on", **signature)
        setting = {k: scope[k] for k in ("credential", "organism_uuid")}
        off = uuid4()
        care_assistance.set_assistance(**setting, enabled=False, predecessor=None, request_uuid=off)
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"]))
        during = signature | {"request_uuid": uuid4()}
        start_before_delivery(title="Another proposal while off", **during)
        care_assistance.set_assistance(**setting, enabled=True, predecessor=off, request_uuid=uuid4())
        cq.catch_up(credential=scope["credential"])
        self.assertEqual(receipts(), [])
        fresh = signature | {"request_uuid": uuid4()}
        start_before_delivery(title="A proposal after enabling assistance", **fresh)
        for _ in range(2):
            cq.catch_up(credential=scope["credential"])
        self.assertEqual([r["cause"] for r in receipts()], [fresh["request_uuid"]])

    def test_reopen_and_restore_never_release_a_missed_update(self):
        """TAR-1: an update that a closed Topic or a hidden opening held back is not sent when the Topic is reopened
        or the opening shown again."""
        scope, signature = case_at_result(self)
        target = signature["origin_thread"]
        topic = discussion_posts.read_thread(**scope, thread_uuid=target)
        first = topic["posts"][0]
        # The Board has no Chair, so the Organisation Coordinator acts for it, not the person seated (ruling XC3).
        moderator = scope | dict(category_uuid=topic["topic"]["category_uuid"], thread_uuid=target)
        start_before_delivery(title="Before closing the Topic", **signature)
        for operation in ("CLOSE", "REOPEN"):
            discussion_posts.moderate_thread(**moderator, operation=operation, request_uuid=uuid4())
            cq.catch_up(credential=scope["credential"])
            self.assertEqual(receipts(), [])
        fresh = signature | {"request_uuid": uuid4()}
        start_before_delivery(title="Before hiding the opening", **fresh)
        for hidden in (True, False):
            discussion_posts.set_post_hidden(**moderator, post_uuid=first["post_uuid"], hidden=hidden,
                                             as_coordinator=True, request_uuid=uuid4())
            cq.catch_up(credential=scope["credential"])
            self.assertEqual(receipts(), [])

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=True)
    def test_page_reads_leave_a_deliverable_cause_pending(self):
        scope, signature = case_at_result(self)
        start_before_delivery(title="First revision", **signature)
        receipt = care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"])
        pending = signature | {"request_uuid": uuid4()}
        source = start_before_delivery(title="Second revision", **pending)
        org, circle, target = scope["organism_uuid"], scope["circle_uuid"], signature["origin_thread"]
        client = signed_in(scope["credential"].intevia_identity)
        urls = (("discussion_topic", (org, circle, target)), ("discussion_topic", (org, circle, source)),
                ("organisation_law_version", (org, signature["binding"], 1)),
                ("discussion_care_version", (org, circle, target, receipt, 1)), ("f0-history", ()),
                ("discussion_result", (org, circle, target, signature["origin_result"])))
        before = footprint()
        for name, args in urls:
            with self.subTest(page=name):
                self.assertEqual(client.get(reverse(name, args=args)).status_code, 200)
                self.assertEqual(footprint(), before)
        cq.catch_up(credential=scope["credential"])
        once = footprint()
        self.assertEqual(once["posts"], before["posts"] + 1)
        cq.catch_up(credential=scope["credential"])
        self.assertEqual(footprint(), once)

    def test_result_keeps_the_admitted_editions_at_close(self):
        """A result's contributions are the reply editions admitted at close.

        Later edits, replies or unhiding add none, and a later hide removes one for every reader.
        """
        scope, _ = case_at_result(self)
        journey, category, opening = clarity_tests.CQClarityTests.topic(self, scope)
        command = journey | {"category_uuid": category}
        def reply(words):
            return discussion_posts.reply(**command, post_uuid=uuid4(), request_uuid=uuid4(), markdown=words)
        early = reply("Two quotes are available.")
        hidden = reply("Withdraw this detail.")
        def moderate(post, value):
            discussion_posts.set_post_hidden(**command, post_uuid=post["post"], hidden=value, request_uuid=uuid4())
        moderate(hidden, True)
        cq.put_forward(**journey, version_uuid=opening["version"], request_uuid=uuid4())
        people = ballots.voters(journey)
        ballot = ballots.open_motion(journey, opening["version"], people)
        result = ballots.settle(journey, ballot, people)
        def contribution_versions(reader=journey):
            record = cq_reads.result_post(**reader, result_uuid=result["post_uuid"], detail=True)
            return [row["version_uuid"] for row in record["contributions"]]
        self.assertEqual(contribution_versions(), [early["version"]])
        # The result and the Topic grant can admit an organisation member without a Board seat.
        from core.models import LivingOrganism
        from tests.test_law_acts import add_member
        from tests.s015_0021_support import register_test_learner

        owner = LivingOrganism.objects.get(organism_id=journey["organism_uuid"])
        member = journey | {"credential": add_member(owner).credential}
        self.assertEqual(contribution_versions(member), [early["version"]])
        outsider = register_test_learner(username="result-outsider-" + uuid4().hex)
        with self.assertRaises(discussion.DiscussionUnavailable):
            contribution_versions(journey | {"credential": outsider.credential})
        discussion_posts.edit_post(**command, post_uuid=early["post"], predecessor=early["version"],
                                   markdown="Three quotes are available.", request_uuid=uuid4())
        reply("After the vote.")
        moderate(hidden, False)
        self.assertEqual(contribution_versions(), [early["version"]])
        moderate(early, True)
        self.assertEqual(contribution_versions(), [])
        self.assertEqual(contribution_versions(member), [])

    def test_an_interrupted_older_cause_does_not_starve_the_next_one(self):
        from django.db import OperationalError

        scope, first = case_at_result(self)
        second = first | {"request_uuid": uuid4()}
        for signature in (first, second):
            start_before_delivery(title="Consider the payment Policy", **signature)
        real_delivery = care_discussion.deliver_followup
        def one_failure(kind, cause, **kwargs):
            if cause == first["request_uuid"]:
                raise OperationalError("Interrupted delivery")
            return real_delivery(kind, cause, **kwargs)
        with patch.object(care_discussion, "deliver_followup", side_effect=one_failure):
            with self.assertLogs(care_discussion.__name__, level="WARNING"):
                cq.catch_up(credential=scope["credential"])
        self.assertEqual([r["cause"] for r in receipts()], [second["request_uuid"]])
        cq.catch_up(credential=scope["credential"])
        delivered = footprint()
        self.assertCountEqual([r["cause"] for r in receipts()], [first["request_uuid"], second["request_uuid"]])
        cq.catch_up(credential=scope["credential"])
        self.assertEqual(footprint(), delivered)

    def test_switch_off_wins_even_when_its_stamp_is_later_than_the_waiting_delivery_statement(self):
        from concurrent.futures import Future, ThreadPoolExecutor, wait
        from time import monotonic

        from django.db import connections

        scope, signature = case_at_result(self)
        start_before_delivery(title="A delivery racing assistance Off", **signature)
        backend = Future()
        def sender():
            try:
                backend.set_result(discussion._rows("SELECT pg_backend_pid() AS pid", [])[0]["pid"])
                return care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"])
            finally:
                connections.close_all()

        real_write = care_assistance._write_pair
        with ThreadPoolExecutor(max_workers=1) as pool:
            def off_after_delivery_has_started(*args):
                self.sender = pool.submit(sender)
                pid = backend.result(timeout=5)
                limit = monotonic() + 8
                while monotonic() < limit:
                    row, = discussion._rows("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s)) AS waiting", [pid])
                    if row["waiting"]:
                        return real_write(*args)
                    if self.sender.done():
                        self.fail("The delivery did not wait for the organisation's lock.")
                    wait([self.sender], timeout=0.02)
                self.fail("PostgreSQL did not see the delivery waiting.")
            with patch.object(care_assistance, "_write_pair", side_effect=off_after_delivery_has_started):
                care_assistance.set_assistance(credential=scope["credential"], organism_uuid=scope["organism_uuid"],
                                               enabled=False, predecessor=None, request_uuid=uuid4())
        self.assertIsNone(self.sender.result())
        self.assertEqual(receipts(), [])

    def test_reply_between_deadline_and_late_settlement_is_outside_the_cut(self):
        """A reply posted after the vote deadline, before the late settlement, is outside the contributions."""
        from datetime import datetime, timedelta
        from intevia.test_postgresql_backend import clock

        scope, _ = case_at_result(self)
        journey, category, opening = clarity_tests.CQClarityTests.topic(self, scope)
        command = journey | {"category_uuid": category}
        before = discussion_posts.reply(**command, post_uuid=uuid4(), request_uuid=uuid4(), markdown="Before closing.")
        cq.put_forward(**journey, version_uuid=opening["version"], request_uuid=uuid4())
        ballot = ballots.open_motion(journey, opening["version"], ballots.voters(journey))
        status = cq_reads.vote_status(**journey)
        clock.advance_to(status["deadline"] + timedelta(seconds=1))
        late = discussion_posts.reply(**command, post_uuid=uuid4(), request_uuid=uuid4(), markdown="After closing.")
        self.assertEqual(cq.catch_up(credential=scope["credential"]), "Due work recorded.")
        result = cq_reads.vote_status(**journey, ballot_uuid=ballot)["result"]
        record = cq_reads.result_post(**journey, result_uuid=result["post_uuid"], detail=True)
        self.assertLess(datetime.fromisoformat(record["closed_at"]), record["recorded_at"])
        self.assertNotEqual(before["version"], late["version"])
        self.assertEqual([r["version_uuid"] for r in record["contributions"]], [before["version"]])

    def test_post_commit_ballot_close_retries_one_still_valid_cause(self):
        scope, signature = case_at_result(self)
        thread = start_before_delivery(title="A rule for handling repairs", **signature)
        journey = scope | {"thread_uuid": thread}
        opening = discussion_posts.read_thread(**journey)["posts"][0]["version_uuid"]
        cq.put_forward(**journey, version_uuid=opening, request_uuid=uuid4(), attachment=read_mandate(journey))
        people = ballots.voters(journey)
        ballot = ballots.open_motion(journey, opening, people)
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"]))
        other = signature | {"request_uuid": uuid4()}
        start_before_delivery(title="An independent alternative", **other)
        self.assertEqual(receipts(), [])
        with policy_trial():
            result = ballots.settle(journey, ballot, people, choices=["NOT_QUALIFIED"] * len(people))
        self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_VOTE")
        row, = receipts()
        self.assertEqual((row["kind"], row["cause"]), ("POLICY_SUGGESTED", other["request_uuid"]))
        self.assertLessEqual(row["cause_at"], row["recorded_at"])
        cq.catch_up(credential=scope["credential"])
        self.assertEqual(receipts(), [row])
