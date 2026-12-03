"""Follow the Board's actual decisions and the separate human restart after a late nomination."""
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import discussion_forms
from core.models import Identity, LivingOrganism
from src.intevia.services import cq, discussion
from tests import cq_authority_support as boards
from tests import test_c500_independent as divided
from tests.test_c500_joint_settlement import joint_ready, settlement_trial
from tests.test_c500_law_plan import office_payment
from tests.test_c500_policy_settlement import ready, settle
from tests.test_f0_ui import Markup
from tests.test_law_acts import nominate_for_office
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import BoardClarityFixture, FIXTURE_HASHERS


def address(scope):
    return tuple(scope[key] for key in ("organism_uuid", "circle_uuid", "thread_uuid"))


def read_pages(scope, viewer=None):
    result, = settle(scope)
    args = address(scope)
    client = signed_in(viewer or Identity.objects.get(credential=scope["credential"]))
    return client, client.get(reverse("discussion_topic", args=args)), client.get(
        reverse("discussion_result", args=(*args, result["act_uuid"]))), result["act_uuid"]


def late_result(case):
    office = {}

    def with_office(test):
        signed, scope, opening, captured = office_payment(test)
        office.update(captured)
        return signed, scope, opening

    with patch("tests.test_c500_pair_clarity.payment", side_effect=with_office):
        _, scope, last, _, _ = joint_ready(case)
    nominate_for_office(office["fixture"], office["definition"])
    with settlement_trial():
        cq.answer(**last)
    return scope


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class DecisionPagesTests(BoardClarityFixture, TransactionTestCase):
    def test_replayed_joint_decision_names_its_law_and_approved_words_on_both_pages(self):
        _, scope, last, _, _ = joint_ready(self, edited=True)
        with settlement_trial():
            cq.answer(**last)
            cq.answer(**last)
        _, topic, result, rid = read_pages(scope)
        url = reverse("organisation_law_version", args=(scope["organism_uuid"], rid, 2))
        for response in (topic, result):
            with self.subTest(page=response.request["PATH_INFO"]):
                html = response.content.decode()
                page = Markup(html)
                cards = page.select("div", **{"data-settlement": "BUNDLED_BALLOT"})
                self.assertEqual(len(cards), 1, f"Reopening the joint vote should show one joint decision on this page; got {len(cards)}.")
                self.assertIn("Approve £94", cards[0]["text"], f"Reading the joint decision should give its approved words; got {cards[0]['text']}.")
                self.assertEqual([a["attrs"]["href"] for a in page.select("a", within=cards[0])], [url],
                                 f"Following the joint decision should offer only its exact Policy destination; expected {url} on this page.")

    def test_policy_only_uses_one_law_link_and_no_payment(self):
        _, scope, last = ready(self)
        with settlement_trial():
            cq.answer(**last)
        _, topic, result, rid = read_pages(scope)
        for response in (topic, result):
            html = Markup(response.content.decode())
            card, = html.select("div", **{"data-settlement": "PUBLISH_AND_ADOPT_POLICY"})
            self.assertNotIn("payment", card["text"].lower(), f"Opening a Policy-only decision should show only the adoption; got {card['text']}.")
            links = [a["attrs"]["href"] for a in html.select("a", within=card)]
            self.assertEqual(links, [reverse("organisation_law_version", args=(scope["organism_uuid"], rid, 2))],
                             f"Opening a Policy-only result should link to its law alone; got {links}.")

    def test_divided_child_and_result_release_the_contemporary_authority(self):
        author, _, scope, parts = divided.parts(self, put_parent_forward=False)
        thread = parts["payment_child"]
        divided.IndependentPaymentResultTests().check_payment_result(scope, parts, thread, author, author)
        _, topic, result, _ = read_pages(scope | {"thread_uuid": thread, "credential": author.credential})
        for response in (topic, result):
            page = Markup(response.content.decode())
            card, = page.select("div", **{"data-settlement": "INDEPENDENT_PAYMENT"})
            self.assertIn("under the rules in force at the time", card["text"], f"Reading a split payment should explain its own authority; got {card['text']}.")
            links = page.select("a", within=card)
            self.assertEqual([a["text"].split()[-1] for a in links], ["1"], f"Reading the split result should offer only contemporary version 1; got {links}.")

    def test_late_nomination_starts_one_fresh_personal_payment_from_the_result(self):
        scope = late_result(self)
        voter, = discussion._rows("""SELECT v.person FROM public.core_cqact r
            CROSS JOIN LATERAL public.cq_ballot_entries((r.facts->>'ballot')::uuid,r.effective_at) v
            WHERE r.thread_uuid=%s AND r.operation='SETTLE' AND v.person<>%s ORDER BY v.person LIMIT 1""",
            [scope["thread_uuid"], scope["credential"].intevia_identity.pk])
        proposer = Identity.objects.get(pk=voter["person"])
        client, topic, result, rid = read_pages(scope, proposer)
        url = reverse("restart_payment", args=(*address(scope), rid))
        for response in (topic, result):
            page = Markup(response.content.decode())
            forms = page.select("form", action=url)
            self.assertEqual(len(forms), 1, f"Reading row 08 as a trustee should offer one separate-payment action; got {len(forms)}.")
            token, = page.select("input", within=forms[0], name="command")
        data = {"command": token["attrs"]["value"]}
        first = client.post(url, data)
        self.assertEqual(first.status_code, 303, f"Taking the row 08 action should open a fresh Suggestion; got {first.status_code}.")
        replay = client.post(url, data)
        self.assertEqual(replay.get("Location"), first["Location"], f"Resubmitting the same form should return the first child; got {replay.status_code}.")
        rows = discussion._rows("""SELECT i.child,i.wording,i.source_version,i.credits,r.origin_result,phase.phase
              FROM public.core_c500alternative r JOIN public.c500_independent_words i ON i.child=r.child
              LEFT JOIN public.cq_phases phase ON phase.thread_uuid=i.child WHERE r.origin_result=%s""", [rid])
        self.assertEqual([(r["wording"],r["phase"],r["origin_result"]) for r in rows],
                         [("Approve the £84 door repair.", None, rid)],
                         f"Replaying the restart should retain one exact uninitiated payment from row 08; got {rows!r}.")
        child_page = client.get(first["Location"])
        self.assertContains(child_page, "Put the payment to a Board vote", msg_prefix="Opening the fresh payment should give the proposer its ordinary forward action.")
        item = divided.detail(scope | {"thread_uuid": rows[0]["child"], "credential": proposer.credential})
        self.assertEqual((item["proposer"], item["credits"]), (proposer.pk, [scope["credential"].intevia_identity.pk]), f"Restarting the payment must preserve the original wording credit; got {item['credits']}.")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500division WHERE parent=%s", [scope["thread_uuid"]]),
                         "Reading the settled parent after restart should show no division; a division was recorded.")

    def test_direct_restart_by_an_unseated_member_cannot_create_a_child(self):
        scope = late_result(self)
        owner = LivingOrganism.objects.get(organism_id=scope["organism_uuid"])
        reader = boards.law.add_member(owner)
        client = signed_in(reader)
        rid = settle(scope)[0]["act_uuid"]
        args = address(scope)
        page = client.get(reverse("discussion_result", args=(*args, rid)))
        self.assertNotContains(page, "Suggest the payment on its own", msg_prefix="Reading row 08 off the Board should withhold the restart.")
        cmd = discussion_forms.issue_form(page.wsgi_request, "restart_payment", *args[:2], thread=args[2], confirmation=str(rid))
        direct = client.post(reverse("restart_payment", args=(*args, rid)), {"command": cmd})
        self.assertEqual(direct.status_code, 404, f"Submitting row 08 directly as a member off the Board should be unavailable; got {direct.status_code}.")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500alternative WHERE origin_result=%s", [rid]),
                         "Refusing the off-Board request should leave no child receipt; a receipt was found.")

    def test_ordinary_clarity_question_names_the_topic_readers(self):
        self.journey()
        client = signed_in(self.people[0])
        request = self.open_vote_form(client.get(self.url), "Ask a question")
        self.assertContains(request, "Organisation members who can read the Topic can read it.",
                            msg_prefix="Opening the ordinary Clarity question form should state its actual audience.")

class DecisionCardTests(SimpleTestCase):
    def test_an_unreleased_law_and_an_unapplied_result_offer_no_approval_destination(self):
        """A failed effect without a released target exposes neither a Policy nor an approval link."""
        for effect in ({"kind": "BUNDLED_BALLOT", "applied": True, "payment": "Approve the repair."},
                       {"kind": "BUNDLED_BALLOT", "applied": False},
                       {"kind": "PUBLISH_AND_ADOPT_POLICY", "applied": False}):
            with self.subTest(effect=effect):
                html = render_to_string("core/components/settled_policy.html", {"effect": effect})
                page = Markup(html)
                expected = [] if effect["applied"] else [("Your organisations in INTEVIA", reverse("f0-organisation"))]
                self.assertEqual([(a["text"], a["attrs"]["href"]) for a in page.select("a")], expected,
                                 "Without a released Policy or Topic, no approval or private link may be disclosed.")
                self.assertEqual("Payment wording approved" in html, "payment" in effect,
                                 f"Opening a result should show an approval only with released payment words; got {html}.")


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class RestartCauseTests(TransactionTestCase):
    def test_genuine_applied_joint_result_cannot_start_a_row_08_payment(self):
        _, scope, last, _, _ = joint_ready(self)
        with settlement_trial():
            cq.answer(**last)
        rid = settle(scope)[0]["act_uuid"]
        args = address(scope)
        client = signed_in(Identity.objects.get(credential=scope["credential"]))
        result = client.get(reverse("discussion_result", args=(*args, rid)))
        cmd = discussion_forms.issue_form(result.wsgi_request, "restart_payment", *args[:2], thread=args[2], confirmation=str(rid))
        reply = client.post(reverse("restart_payment", args=(*args, rid)), {"command": cmd})
        self.assertEqual(reply.status_code, 404, f"Submitting an applied result as a restart should be unavailable to its own trustee; got {reply.status_code}.")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500alternative WHERE origin_result=%s", [rid]),
                         "An applied vote should still have no restart receipt after the direct request; a receipt was found.")
