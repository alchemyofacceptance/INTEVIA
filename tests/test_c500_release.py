"""Exercise the release migration and the ordinary signed last-answer route without overriding the gate."""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import bundled_ballots, cq, discussion, policy_proposals
from tests.s015_0021_support import current_applied_core_head
from tests.test_c500_bundle import payment
from tests.test_c500_decision_pages import address
from tests.test_c500_joint_settlement import joint_ready
from tests.test_c500_policy_settlement import ready, settle
from tests.test_c500_signature import reviewed
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


POLICY = "PUBLISH_AND_ADOPT_POLICY"
JOINT = "BUNDLED_BALLOT"


def releases():
    kinds = [POLICY, JOINT, "PROPOSAL_ONLY", "future_kind", "", None]
    with connection.cursor() as cursor:
        cursor.execute("""SELECT kind, public.c500_settlement_released(kind)
                          FROM unnest(%s::text[]) AS kinds(kind)""", [kinds])
        return dict(cursor.fetchall())


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class ReleaseTests(TransactionTestCase):
    def test_only_both_issued_kinds_are_enabled(self):
        observed = releases()
        expected = {POLICY: True, JOINT: True, "PROPOSAL_ONLY": False, "future_kind": False, "": False, None: False}
        self.assertEqual(observed, expected,
                         f"At the release head only the two issued kinds should settle. The database returned {observed}.")

    def test_reverse_then_forward_restores_the_installed_definition(self):
        def definition():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_get_functiondef('public.c500_settlement_released(text)'::regprocedure)")
                return cursor.fetchone()[0]

        executor = MigrationExecutor(connection)
        heads = current_applied_core_head(connection)
        original = definition()
        try:
            executor.migrate([("core", "0141_vote_result_incident")])
            closed = releases()
            self.assertTrue(all(value is False for value in closed.values()),
                            f"Reversing the release should close every checked kind at 0141. The predecessor returned {closed}.")
        finally:
            MigrationExecutor(connection).migrate(heads)
        self.assertEqual(definition(), original,
                         "Reapplying the release should restore its exact installed SQL definition. The definitions differ.")

    def submit_last(self, scope, last, kind):
        actor_scope = scope | {"credential": last["credential"]}
        vote = cq.board_topic_vote(**actor_scope)
        self.assertEqual((vote["typed_kind"], vote["ballot_uuid"]), (kind, last["ballot_uuid"]),
                         f"Reading the last trustee's command should identify their {kind} ballot. "
                         f"Got {vote.get('typed_kind')} and {vote.get('ballot_uuid')}.")
        client = signed_in(last["credential"].intevia_identity)
        topic = reverse("discussion_topic", args=address(scope))
        page = client.get(topic + "?ballot=answer")
        form = page.context["vote"].get("ballot_form")
        self.assertTrue(form, f"Opening the {kind} ballot as the final trustee should give a signed answer form. Got {form}.")
        self.assertContains(page, form["token"], msg_prefix=f"The {kind} answer form should render its signed command.")
        response = client.post(form["url"], {"vote_command": form["token"], "choice": last["choice"]})
        self.assertEqual((response.status_code, response.get("Location")), (303, topic + "#vote"),
                         f"Submitting the signed {kind} answer should return to this vote. "
                         f"Got {response.status_code} at {response.get('Location')}.")
        results = settle(scope)
        self.assertEqual(len(results), 1, f"Saving the final {kind} answer should settle exactly once. Found {len(results)} results.")
        result = results[0]
        disposition = result["facts"]["disposition"]
        self.assertEqual(disposition, "APPLIED", f"Counting the final {kind} answer should apply its effects. Got {disposition}.")
        recorded = (result["facts"]["ballot"], result["facts"]["domain_plan"]["domain"])
        self.assertEqual(recorded, (str(last["ballot_uuid"]), kind),
                         f"Settling the signed {kind} ballot should bind its result to that same vote. Got {recorded}.")
        return result

    def check_policy(self, result, wording, prior):
        version = result["facts"]["domain_plan"]["version"]
        facts = discussion._rows("""SELECT b.version_id AS version, v.content, v.predecessor_id
            FROM public.core_organismlawbinding b
            JOIN public.core_libpublicationfact p ON p.version_id=b.version_id
            JOIN public.core_libraryresourceversion v ON v.id=b.version_id
            WHERE b.binding_uuid=%s AND NOT EXISTS
                (SELECT FROM public.core_organismlawending e WHERE e.binding_id=b.binding_uuid)""", [result["act_uuid"]])
        self.assertEqual(facts, [{"version": version, "content": wording, "predecessor_id": prior}],
                         f"Settling the signed ballot should publish and put its approved successor in force. Got {facts}.")

    def test_policy_signed_last_answer_applies_without_a_payment(self):
        signed, scope, last = ready(self)
        result = self.submit_last(scope, last, POLICY)
        self.check_policy(result, signed["wording"], signed["head"])
        rows = discussion._rows("SELECT result FROM public.core_c500paymentapproval WHERE result=%s", [result["act_uuid"]])
        self.assertEqual(rows, [], f"Applying a Policy-only ballot should record zero payment approvals. Found {rows}.")

    def test_joint_signed_last_answer_applies_the_exact_payment_under_the_new_policy(self):
        signed, scope, last, payment, pair = joint_ready(self, edited=True)
        result = self.submit_last(scope, last, JOINT)
        self.check_policy(result, "[#approval] The Board reviews repair quotations.", signed["head"])
        rows = discussion._rows("""SELECT binding_id, pair_version, payment_version, wording
            FROM public.core_c500paymentapproval WHERE result=%s""", [result["act_uuid"]])
        expected = {"binding_id": result["act_uuid"], "pair_version": pair, "payment_version": payment,
                    "wording": "Approve £94 for the repair.\nKeep both quotations."}
        self.assertEqual(rows, [expected], f"Applying the joint ballot should create exactly its one approved payment. Got {rows}.")

    def check_signed_initiation(self, scope, kind):
        panel = cq.board_topic_vote(**scope)
        mandate = panel.get("typed_mandate") or {}
        self.assertEqual(mandate.get("kind"), kind,
                         f"Reading the Board command should return a {kind} mandate. Got {mandate.get('kind')}.")
        client = signed_in(scope["credential"].intevia_identity)
        args = address(scope)
        page = client.get(reverse("discussion_topic", args=args))
        token = page.context["vote"]["command"]
        self.assertContains(page, token, msg_prefix=f"The {kind} initiation form should render its signed command.")
        response = client.post(reverse("discussion_put_forward", args=args), {"vote_command": token})
        self.assertEqual(response.status_code, 303,
                         f"Submitting a signed {kind} initiation should redirect to the Topic. Got {response.status_code}.")
        recorded = discussion._rows("""SELECT request->'attachment' AS mandate FROM public.core_cqact
            WHERE thread_uuid=%s AND operation='INITIATE'""", [scope["thread_uuid"]])
        self.assertEqual(recorded, [{"mandate": mandate}],
                         f"Initiating a signed {kind} vote should store that exact mandate once. Got {recorded}.")

    def test_policy_signed_initiation_stores_its_command_mandate(self):
        signed = reviewed(self)
        scope = {key: signed[key] for key in ("credential", "organism_uuid", "circle_uuid")}
        scope["thread_uuid"] = policy_proposals.start_revision(title="Consider the revision", **signed)
        self.check_signed_initiation(scope, POLICY)

    def test_joint_signed_initiation_stores_its_command_mandate(self):
        signed, scope, opening = payment(self)
        bundled_ballots.form(payment_opening=opening, **signed)
        self.check_signed_initiation(scope, JOINT)
