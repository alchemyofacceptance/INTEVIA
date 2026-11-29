"""Row 08 under the installed release: a different trustee carries the payment independently."""
from types import SimpleNamespace
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core.models import LibraryResourceVersion, OrganismRoleDefinition, VoteResultIncident
from src.intevia.services import bundled_ballots, cq, cq_reads, discussion, independent_suggestions, policy_proposals
from tests import cq_authority_support as boards, cq_settings_support as voting, test_cq_clarity as clarity
from tests import test_c500_independent as divided
from tests.test_c500_decision_pages import address
from tests.test_c500_joint_settlement import approvals
from tests.office_record_support import a1_adopt_policy, a1_definition, record_office
from tests.test_policy_revision_pages import FIRST_TEXT
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import settle
from tests.test_c500_release_migrations import HEADS, migrate
from tests.s015_0021_support import current_applied_core_head, restore_migration_targets
from tests.test_f0_ui import Markup
from tests.test_law_acts import nominate_for_office
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS, activate_trustees


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ReleasedRestartTests(TransactionTestCase):
    def adopt_other_clause(self, scope, signed, people):
        """Change a different clause after restart, so the original binding is a false answer."""
        current = LibraryResourceVersion.objects.get(pk=signed["head"])
        change = signed | dict(origin_kind="POLICY", origin_thread=None, origin_result=None,
                               request_uuid=uuid4(), wording=current.content + "\n[#review] Review the accounts annually.")
        topic = policy_proposals.start_revision(title="Annual accounts review", **change)
        revision = scope | {"thread_uuid": topic}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [topic])
        cq.put_forward(**revision, version_uuid=opening["version_uuid"], request_uuid=uuid4(), attachment=read_mandate(revision))
        cq.mark_prepared(**revision, request_uuid=uuid4())
        result = voting.settle(revision, cq_reads.vote_status(**revision)["ballot"], people)
        self.assertEqual(result["disposition"], "APPLIED", f"The independent change of clause should take effect, got {result['disposition']}.")
        return result["post_uuid"]

    def restart_after_nomination(self):
        owner, organisation, people, board = boards.ordinary(3, board=True)
        founder = people[0]
        reference = "repair-" + uuid4().hex
        law, binding, _ = a1_adopt_policy(owner, founder, reference, FIRST_TEXT)
        role = record_office(owner, founder, a1_definition(reference, 1))
        office = OrganismRoleDefinition.objects.get(role_uuid=role)
        nomination = SimpleNamespace(actor=founder, ids={
            "lo": owner.pk, "basis": owner.founding_authority_basis_id,
            "membership": owner.memberships.get(identity=founder).pk})
        activate_trustees(organisation, board)
        board_scope = organisation | {"circle_uuid": board.circle_uuid}
        scope, _, post = clarity.CQClarityTests.topic(self, board_scope, markdown="Approve the £84 door repair.")
        opening = post["version"]
        signed = board_scope | dict(binding=binding, head=law.pk, text_basis=law.pk, origin_kind="LIVE_PAYMENT",
                                    origin_thread=scope["thread_uuid"], request_uuid=uuid4(), affirm=True,
                                    author_ids=[founder.pk], wording="[#approval] The Board approves repairs.")
        bundled_ballots.form(payment_opening=opening, **signed)
        cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening, attachment=read_mandate(scope))
        cq.mark_prepared(**scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        for voter in people[:-1]:
            cq.answer(**(scope | {"credential": voter.credential}), request_uuid=uuid4(),
                      ballot_uuid=ballot, choice="QUALIFIED")
        nominate_for_office(nomination, office)
        cq.answer(**(scope | {"credential": people[-1].credential}), request_uuid=uuid4(),
                  ballot_uuid=ballot, choice="QUALIFIED")
        parent, = settle(scope)
        self.assertEqual((parent["facts"]["disposition"], parent["facts"].get("settlement_row")),
                         ("NO_EFFECT", "08"), f"Settling after the nomination should stop at row 08, got {parent['facts'].get('settlement_row')}.")
        self.assertFalse(approvals(scope) or discussion._rows(
            "SELECT 1 FROM public.core_organismlawbinding WHERE binding_uuid=%s", [parent["act_uuid"]]),
                         "Settling the blocked pair should create neither an approval nor a Policy binding.")
        second = next(person for person in people if person.credential_id != scope["credential"].pk)
        client = signed_in(second)
        rid = parent["act_uuid"]
        page = client.get(reverse("discussion_result", args=(*address(scope), rid)))
        self.assertContains(page, "<dt>Decided</dt>", html=True,
                            msg_prefix="Row 08 carried without applying; its result time must read Decided.")
        topic_page = client.get(reverse("discussion_topic", args=address(scope)))
        self.assertContains(topic_page, 'class="meta">Decided ',
                            msg_prefix="Reading the same row 08 result on the Topic must label its time Decided.")
        action = reverse("restart_payment", args=(*address(scope), rid))
        parsed = Markup(page.content.decode())
        forms = parsed.select("form", action=action)
        self.assertEqual(len(forms), 1, f"The second trustee should see one signed restart on the row 08 result, got {len(forms)}.")
        form, = forms
        token, = parsed.select("input", within=form, name="command")
        reply = client.post(action, {"command": token["attrs"]["value"]})
        self.assertEqual(reply.status_code, 303, f"The second trustee's signed restart should open the child, got {reply.status_code}.")
        thread = resolve(reply["Location"]).kwargs["thread"]
        child = scope | {"credential": second.credential, "thread_uuid": thread}
        item = divided.detail(child)
        self.assertEqual((item["proposer"], item["wording"]), (second.pk, "Approve the £84 door repair."),
                         f"Restarting should give the second trustee the original payment, got proposer {item['proposer']} and {item['wording']!r}.")
        return scope, signed, people, child, item, client

    def test_late_nomination_then_another_trustee_carries_payment_under_existing_policy(self):
        scope, signed, people, child, item, client = self.restart_after_nomination()
        binding_at_payment = self.adopt_other_clause(scope, signed, people)
        independent_suggestions.put_forward(**child, version=item["version"], request_uuid=uuid4())
        cq.mark_prepared(**child, request_uuid=uuid4())
        result = voting.settle(child, cq_reads.vote_status(**child)["ballot"], people)
        self.assertEqual(result["count"]["kind"], "QUALIFIED", f"The independent payment should carry, got {result['count']['kind']}.")
        receipt, = settle(child)
        self.assertEqual(receipt["facts"]["independent_payment"]["source"], str(scope["thread_uuid"]),
                         "Carrying the restarted payment should retain the blocked parent as its source.")
        view = client.get(reverse("discussion_result", args=(*address(child), receipt["act_uuid"])))
        html = Markup(view.content.decode())
        cards = html.select("div", **{"data-settlement": "INDEPENDENT_PAYMENT"})
        self.assertEqual(len(cards), 1, f"The carried child should display one independent settlement, got {len(cards)}.")
        card, = cards
        self.assertIn("The Board approved this payment on its own, under the rules in force at the time.",
                      card["text"], f"The restart result should describe approval on its own, got {card['text']!r}.")
        self.assertIn(item["wording"], [p["text"].strip() for p in html.select("p", within=card)],
                      f"The independent result should display the £84 words, got {card['text']!r}.")
        expected = reverse("organisation_law_version", args=(scope["organism_uuid"], binding_at_payment, 2))
        self.assertEqual([a["attrs"]["href"] for a in html.select("a", within=card)], [expected],
                         f"The child should link to the Policy already in force at payment approval, expected {expected}.")
        self.assertEqual(client.get(expected).status_code, 200, "Following the contemporary Policy link should open the admitted version.")


    def test_downgrade_preserves_both_the_late_restart_and_the_incident(self):
        scope, _, _, child, _, _ = self.restart_after_nomination()
        parent, = settle(scope)
        child_uuid = child["thread_uuid"]
        incident = VoteResultIncident.objects.create(reference=uuid4(), operation="ANSWER",
                                                     version=uuid4(), guard_class="database")
        self.addCleanup(restore_migration_targets, connection, current_applied_core_head(connection))
        migrate(HEADS[-2])
        with self.assertRaisesMessage(RuntimeError, "Operator incidents still exist"):
            migrate(HEADS[-3])
        with transaction.atomic():
            # Isolate 0140's own refusal without permanently removing the incident.
            VoteResultIncident.objects.filter(pk=incident.pk).delete()
            migrate(HEADS[-3])
            with self.assertRaisesMessage(RuntimeError, "A separate payment still cites its recorded result"):
                migrate(HEADS[-4])
            rows = discussion._rows("SELECT origin_result FROM public.core_c500alternative WHERE child=%s", [child_uuid])
            self.assertEqual(rows, [{"origin_result": parent["act_uuid"]}],
                             f"Refusing the populated 0140 reversal should retain the restart's result, got {rows}.")
            transaction.set_rollback(True)
        migrate(HEADS[-1])
        self.assertTrue(VoteResultIncident.objects.filter(pk=incident.pk, version=incident.version).exists(),
                        "Returning to the released schema should preserve the original incident.")
