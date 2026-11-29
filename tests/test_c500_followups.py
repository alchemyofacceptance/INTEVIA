"""A real proposal or adoption posts once to the decision that led to it."""
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core.models import Circle
from src.intevia.services import bundled_ballots, care_discussion, cq, discussion, policy_proposals
from tests import cq_settings_support as ballots, test_cq_clarity as clarity
from tests.test_c500_bundle import payment
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import policy_trial, settle
from tests.test_policy_revision_pages import board_result


def case_at_result(case, *, board_size=3):
    owner, author, version, binding, _, _, decision = board_result(case, board_size=board_size)
    board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    origin, = discussion._rows("SELECT thread_uuid FROM public.core_cqact WHERE act_uuid=%s", [decision])
    scope = dict(credential=author.credential, organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid)
    signature = dict(**scope, binding=binding, head=version.pk, text_basis=version.pk, origin_kind="RESULT",
                     origin_result=decision, origin_thread=origin["thread_uuid"], request_uuid=uuid4(),
                     wording="[#approval] Obtain two quotations.", author_ids=[author.pk], affirm=True)
    return scope, signature


def receipts():
    return discussion._rows("""
        SELECT g.kind,g.cause,g.thread_uuid,g.receipt,g.cause_at,g.recorded_at,d.markdown
        FROM public.core_c500guidance g JOIN public.core_discbody d ON d.version_uuid=g.receipt
        WHERE g.kind IN ('POLICY_SUGGESTED','POLICY_IN_FORCE')
    """, [])


class FollowupTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_only_the_committed_start_posts_and_replay_keeps_the_same_receipt(self):
        _, signature = case_at_result(self)
        start = dict(title="Review the payment Policy", **signature)
        with transaction.atomic():
            policy_proposals.start_revision(**start)
            self.assertEqual(receipts(), [])
            transaction.set_rollback(True)
        self.assertEqual(receipts(), [])
        thread = policy_proposals.start_revision(**start)
        row, = receipts()
        event, = discussion._rows("""SELECT a.recorded_at,h.origin_result FROM public.core_policyproposalstart s
            JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id
            JOIN public.core_discthread t USING(thread_uuid)
            JOIN public.core_discpostact a ON a.act_uuid=t.creation_act WHERE s.thread_uuid=%s""", [thread])
        self.assertEqual((row["kind"], row["cause"], row["thread_uuid"], row["cause_at"], event["origin_result"]),
                         ("POLICY_SUGGESTED", signature["request_uuid"], signature["origin_thread"],
                          event["recorded_at"], signature["origin_result"]))
        self.assertLessEqual(row["cause_at"], row["recorded_at"])
        self.assertEqual(policy_proposals.start_revision(**start), thread)
        self.assertEqual(care_discussion.deliver_followup(row["kind"], row["cause"]), row["receipt"])
        self.assertEqual(receipts(), [row])

    def test_equal_words_keep_distinct_causes_and_destinations(self):
        scope, first = case_at_result(self)
        title = "Review the same payment wording"
        one = policy_proposals.start_revision(title=title, **first)
        duplicate_words = first | {"request_uuid": uuid4()}
        two = policy_proposals.start_revision(title=title, **duplicate_words)

        other, _, opening = clarity.CQClarityTests.topic(self, scope, markdown="Approve the second repair.")
        people = ballots.voters(other)
        cq.put_forward(**other, request_uuid=uuid4(), version_uuid=opening["version"])
        ballot = ballots.open_motion(other, opening["version"], people)
        result = ballots.settle(other, ballot, people)
        third = first | {"origin_thread": other["thread_uuid"], "origin_result": result["post_uuid"],
                         "request_uuid": uuid4()}
        three = policy_proposals.start_revision(title=title, **third)
        self.assertEqual(len({one, two, three}), 3)
        rows = receipts()
        self.assertCountEqual([(r["cause"], r["thread_uuid"]) for r in rows],
                              [(s["request_uuid"], s["origin_thread"]) for s in (first, duplicate_words, third)])
        expected = next(r["receipt"] for r in rows if r["cause"] == duplicate_words["request_uuid"])
        self.assertEqual(care_discussion.deliver_followup("POLICY_SUGGESTED", duplicate_words["request_uuid"]), expected)
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", uuid4()),
                          "Matching words and a genuine earlier receipt cannot substitute for this cause.")
        self.assertCountEqual(receipts(), rows)

    def test_only_the_exact_committed_result_posts_adopted(self):
        scope, first = case_at_result(self)
        other = first | {"request_uuid": uuid4()}
        policy_proposals.start_revision(title="Other proposal with identical words", **other)
        thread = policy_proposals.start_revision(title="The revision going to vote", **first)
        journey = scope | {"thread_uuid": thread}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [thread])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(journey))
        people = ballots.voters(journey)
        ballot = ballots.open_motion(journey, opening["version_uuid"], people)
        last = None
        with policy_trial():
            for person in people:
                last = journey | dict(credential=person.credential, ballot_uuid=ballot, request_uuid=uuid4(), choice="QUALIFIED")
                cq.answer(**last)
            decision, = settle(journey)
            self.assertEqual(decision["facts"]["disposition"], "APPLIED")
            adopted, = [r for r in receipts() if r["kind"] == "POLICY_IN_FORCE"]
            self.assertEqual(cq.answer(**last), last["request_uuid"])
        body = "The Policy revision suggested following this decision has been adopted."
        basis, = discussion._rows("""SELECT event.effective_at, b.version_id, e.proposal_id
            FROM public.c500_guidance_causes e JOIN public.core_organismlawbinding b ON b.binding_uuid=e.applied_binding
            JOIN public.core_livingorganismevent event ON event.id=b.adoption_event_id
            WHERE e.kind='POLICY_IN_FORCE' AND e.cause=%s""", [decision["act_uuid"]])
        self.assertEqual((adopted["cause"], adopted["thread_uuid"], adopted["markdown"], adopted["cause_at"]),
                         (decision["act_uuid"], first["origin_thread"], body, basis["effective_at"]))
        self.assertEqual((basis["version_id"], basis["proposal_id"]),
                         (decision["facts"]["domain_plan"]["version"], first["request_uuid"]))
        self.assertLessEqual(adopted["cause_at"], adopted["recorded_at"])
        self.assertIsNone(care_discussion.deliver_followup("POLICY_IN_FORCE", first["origin_result"]))
        self.assertIsNone(care_discussion.deliver_followup("POLICY_IN_FORCE", other["request_uuid"]))
        self.assertCountEqual([r["kind"] for r in receipts()], ["POLICY_SUGGESTED", "POLICY_SUGGESTED", "POLICY_IN_FORCE"])

    def test_a_bundle_formed_on_its_own_payment_does_not_announce_itself(self):
        signature, journey, opening = payment(self)
        thread = bundled_ballots.form(payment_opening=opening, **signature)
        self.assertEqual(thread, journey["thread_uuid"])
        self.assertEqual(bundled_ballots.form(payment_opening=opening, **signature), thread)
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", signature["request_uuid"]))
        self.assertEqual(receipts(), [])

    def test_a_law_page_suggestion_has_no_origin_topic_for_a_followup(self):
        _, signature = case_at_result(self)
        law = signature | dict(origin_kind="POLICY", origin_thread=None, origin_result=None, request_uuid=uuid4())
        policy_proposals.start_revision(title="Review directly from the law", **law)
        self.assertIsNone(care_discussion.deliver_followup("POLICY_SUGGESTED", law["request_uuid"]))
        self.assertEqual(receipts(), [])

    def test_applied_joint_result_does_not_post_a_separate_update_in_its_own_topic(self):
        from tests.test_c500_joint_settlement import joint_ready, settlement_trial

        _, scope, last, _, _ = joint_ready(self)
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertIsNone(care_discussion.deliver_followup("POLICY_IN_FORCE", result["act_uuid"]))
        self.assertEqual(receipts(), [])

    def check_late_roster_change(self, change):
        from core.models import LivingOrganism
        from tests.test_cq_decisions import CQDecisionTests

        scope, signature = case_at_result(self, board_size=4)
        source = policy_proposals.start_revision(title="Vote on this revision", **signature)
        journey = scope | {"thread_uuid": source}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [source])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(journey))
        people = ballots.voters(journey)
        # Keep the author and incumbent officers in place. The most recently registered trustee
        # in this four-member fixture holds neither office and can actually leave.
        last = max(people, key=lambda person: person.pk)
        ballot = ballots.open_motion(journey, opening["version_uuid"], people)
        for voter in people:
            if voter.pk != last.pk:
                cq.answer(**(journey | {"credential": voter.credential}), ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
        self.assertEqual(settle(journey), [])
        with policy_trial():
            if change == "membership":
                owner = LivingOrganism.objects.get(organism_id=scope["organism_uuid"])
                CQDecisionTests.leave(self, owner, last)
            elif change == "board_place":
                from src.intevia.services import circle_commands

                place, = discussion._rows("""SELECT p.participation_uuid FROM public.core_circleparticipation p
                    JOIN public.core_circle c ON c.id=p.circle_id
                    JOIN public.core_organismmembership m ON m.id=p.membership_id
                    WHERE c.circle_uuid=%s AND m.identity_id=%s AND NOT EXISTS(
                      SELECT FROM public.core_circleparticipationend ended WHERE ended.participation_id=p.id)
                """, [scope["circle_uuid"], last.pk])
                circle_commands.leave(**(scope | {"credential": last.credential}), **place,
                                      confirmed=True, request_uuid=uuid4())
            else:
                cq.declare_conflict(**(journey | {"credential": last.credential}), basis="I supply the quotations.", request_uuid=uuid4())
        result, = settle(journey)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertEqual([(r["cause"], r["thread_uuid"]) for r in receipts() if r["kind"]=="POLICY_IN_FORCE"],
                         [(result["act_uuid"], signature["origin_thread"])])

    def test_final_conflict_delivers_from_its_own_result(self):
        self.check_late_roster_change("conflict")

    def test_deferred_departure_delivers_only_after_its_result_commits(self):
        self.check_late_roster_change("membership")

    def test_rejected_revision_leaves_only_its_suggested_update(self):
        scope, signature = case_at_result(self)
        source = policy_proposals.start_revision(title="Consider this repair rule", **signature)
        journey = scope | {"thread_uuid": source}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [source])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(journey))
        people = ballots.voters(journey)
        ballot = ballots.open_motion(journey, opening["version_uuid"], people)
        with policy_trial():
            ballots.settle(journey, ballot, people, choices=["NOT_QUALIFIED"] * len(people))
        result, = settle(journey)
        self.assertEqual(result["facts"]["disposition"], "NO_AUTHORITY")
        self.assertIsNone(care_discussion.deliver_followup("POLICY_IN_FORCE", result["act_uuid"]))
        self.assertEqual([(r["kind"], r["cause"]) for r in receipts()], [("POLICY_SUGGESTED", signature["request_uuid"])])

    def test_delivery_error_leaves_the_committed_proposal_available_for_exact_retry(self):
        from unittest.mock import patch

        _, signature = case_at_result(self)
        with self.assertLogs("django.db.backends.base", level="ERROR") as logged:
            with patch.object(care_discussion, "deliver_followup", side_effect=RuntimeError("Delivery interrupted.")):
                source = policy_proposals.start_revision(title="Review this payment rule", **signature)
        self.assertTrue(any("Delivery interrupted" in message for message in logged.output))
        self.assertEqual(receipts(), [])
        held, = discussion._rows("SELECT proposal_id FROM public.core_policyproposalstart WHERE thread_uuid=%s", [source])
        self.assertEqual(held["proposal_id"], signature["request_uuid"])
        receipt = care_discussion.deliver_followup("POLICY_SUGGESTED", held["proposal_id"])
        self.assertEqual([r["receipt"] for r in receipts()], [receipt])

    def test_board_place_ending_delivers_after_the_deferred_result(self):
        self.check_late_roster_change("board_place")
