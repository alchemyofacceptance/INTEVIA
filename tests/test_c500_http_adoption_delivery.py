"""The signed last answer delivers a factual CARE reply to the decision that prompted the revision."""
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import care_discussion, cq, discussion, policy_proposals
from tests import cq_settings_support as ballots
from tests.test_c500_followups import case_at_result, receipts
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import settle
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


ADOPTED = "The Policy revision suggested following this decision has been adopted."


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class HttpAdoptionDeliveryTests(TransactionTestCase):
    def open_last_answer(self, prior_choice="QUALIFIED"):
        scope, signature = case_at_result(self)
        thread = policy_proposals.start_revision(title="Consider the repair Policy", **signature)
        scope = scope | {"thread_uuid": thread}
        opening, = discussion._rows(
            "SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [thread])
        cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(scope))
        voters = ballots.voters(scope)
        ballot = ballots.open_motion(scope, opening["version_uuid"], voters)
        for voter in voters[:-1]:
            cq.answer(**(scope | {"credential": voter.credential}), request_uuid=uuid4(), ballot_uuid=ballot, choice=prior_choice)
        client = signed_in(voters[-1])
        args = (scope["organism_uuid"], scope["circle_uuid"])
        page = client.get(reverse("discussion_topic", args=(*args, thread)), {"ballot": "answer"})
        form = page.context["vote"]["ballot_form"]
        self.assertContains(page, form["token"], msg_prefix="The last trustee must receive the signed ballot in the Topic.")
        origin = signature["origin_thread"]
        before = receipts()
        self.assertEqual([(r["kind"], r["cause"], r["thread_uuid"]) for r in before],
                         [("POLICY_SUGGESTED", signature["request_uuid"], origin)],
                         f"Before the last answer only this revision's suggestion should be on its earlier Topic. Got {before}.")
        return scope, origin, client, form, before

    def test_signed_last_answer_delivers_adoption_after_commit_once(self):
        scope, origin, client, form, _ = self.open_last_answer()
        post = {"vote_command": form["token"], "choice": "QUALIFIED"}
        response = client.post(form["url"], post)
        topic = reverse("discussion_topic", args=(scope["organism_uuid"], scope["circle_uuid"], scope["thread_uuid"]))
        self.assertRedirects(response, topic + "#vote", status_code=303, fetch_redirect_response=False)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED", "The final signed For answer must apply this revision.")
        # Inspect storage before any redirect, GET, explicit retry or engine wake can run.
        actual = [(r["cause"], r["thread_uuid"], r["markdown"]) for r in receipts() if r["kind"] == "POLICY_IN_FORCE"]
        self.assertEqual(actual, [(result["act_uuid"], origin, ADOPTED)],
                         f"Returning from the signed POST should leave one adoption reply on its earlier payment Topic. Got {actual}.")
        facts = discussion._rows("""SELECT g.execution_xid<>v.execution_xid AS separate_commit,
                   g.execution_xid=p.execution_xid AS post_with_receipt, b.version_id AS version
            FROM public.core_c500guidance g JOIN public.core_cqact v ON v.act_uuid=g.cause
            JOIN public.core_discpostact p ON p.act_uuid=g.receipt
            JOIN public.core_organismlawbinding b ON b.binding_uuid=v.act_uuid
            WHERE g.kind='POLICY_IN_FORCE' AND v.act_uuid=%s""", [result["act_uuid"]])
        self.assertEqual(facts, [dict(separate_commit=True, post_with_receipt=True, version=result["facts"]["domain_plan"]["version"])],
                         f"The Policy binding must belong to this result and the native post to its later receipt transaction. Got {facts}.")
        saved = receipts()
        client.post(form["url"], post)
        self.assertEqual(settle(scope), [result], "Replaying the signed answer must preserve the one recorded result.")
        self.assertEqual(receipts(), saved, "Replaying the signed answer must preserve both original CARE receipts.")
        origin_url = reverse("discussion_topic", args=(scope["organism_uuid"], scope["circle_uuid"], origin))
        self.assertContains(client.get(origin_url), ADOPTED, count=1, msg_prefix="The earlier payment Topic must show one adopted reply.")

    def test_refused_answer_and_defeated_vote_never_announce_adoption(self):
        scope, _, client, form, before = self.open_last_answer(prior_choice="NOT_QUALIFIED")
        denied = client.post(form["url"], {"vote_command": form["token"], "choice": "unavailable choice"})
        self.assertContains(denied, "This request recorded no answer.", status_code=409)
        self.assertEqual(settle(scope), [], "Refusing the invalid signed answer must leave the ballot open.")
        self.assertEqual(receipts(), before, "Refusing the answer must leave only the original CARE suggestion.")
        counted = client.post(form["url"], {"vote_command": form["token"], "choice": "NOT_QUALIFIED"})
        self.assertEqual(counted.status_code, 303, "The legitimate last Against answer must return to the Topic.")
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "NO_AUTHORITY", "Counting the defeated revision must record its refusal.")
        self.assertEqual(receipts(), before, "A recorded defeat must leave the original suggestion without an adoption reply.")

    def test_rollback_at_request_commit_discards_the_pending_adoption(self):
        scope, _, client, form, before = self.open_last_answer()
        # A deferred refusal reaches the real outer commit after SETTLE was staged.
        # The sequence survives rollback and proves this exact failure point was reached.
        with connection.cursor() as cursor:
            cursor.execute("CREATE TEMP SEQUENCE b26gd_reached_commit")
            cursor.execute("""CREATE FUNCTION pg_temp.b26gd_cancel_settlement() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  PERFORM nextval('pg_temp.b26gd_reached_commit');
                  RAISE EXCEPTION 'CQ_CHOICE' USING ERRCODE='23514';
                END $$""")
            cursor.execute("""CREATE CONSTRAINT TRIGGER b26gd_cancel_settlement AFTER INSERT ON public.core_cqact
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.operation='SETTLE')
                EXECUTE FUNCTION pg_temp.b26gd_cancel_settlement()""")
        try:
            with patch.object(care_discussion, "_deliver_settled_in_write",
                              wraps=care_discussion._deliver_settled_in_write) as delivery:
                response = client.post(form["url"], {"vote_command": form["token"], "choice": "QUALIFIED"})
            with connection.cursor() as cursor:
                cursor.execute("SELECT is_called FROM pg_temp.b26gd_reached_commit")
                reached, = cursor.fetchone()
            self.assertTrue(reached, "The real signed last answer should reach the deferred settlement refusal at commit.")
            self.assertContains(response, "This request recorded no answer.", status_code=409)
            self.assertEqual(delivery.call_count, 0,
                             "A rollback at the outer request commit must discard the scheduled delivery before it runs.")
            self.assertEqual(settle(scope), [], "Rolling back the HTTP transaction must discard the staged result.")
            self.assertEqual(receipts(), before, "Rolling back that result must leave only the earlier suggestion receipt.")
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER b26gd_cancel_settlement ON public.core_cqact")
                cursor.execute("DROP FUNCTION pg_temp.b26gd_cancel_settlement()")
                cursor.execute("DROP SEQUENCE pg_temp.b26gd_reached_commit")
