"""Read an actual 0142 result, including the evidence required for a carried adoption."""
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from tests.s015_0021_support import register_test_learner
from tests.test_uc1_office_page import signed_in

from core.models import Identity
from src.intevia.services import cq, discussion, library_laws
from tests.test_c500_decision_pages import address, read_pages
from tests.test_c500_joint_settlement import joint_ready
from tests.test_c500_policy_settlement import ready
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ReleasedResultWordsTests(TransactionTestCase):
    def test_adopted_words_require_the_exact_law_grant(self):
        """The Policy body and destination require result access and both exact law grants."""
        _, scope, last = ready(self)
        cq.answer(**last)
        client, _, released, result = read_pages(scope)
        words = "The Board approves repairs."
        link = reverse("organisation_law_version", args=(scope["organism_uuid"], result, 2))
        self.assertContains(released, words, msg_prefix="The admitted result must first show the adopted clause.")
        self.assertContains(released, link, msg_prefix="The admitted result must first link to its exact version.")
        outsider = register_test_learner(username="visitor-" + uuid4().hex)
        refused = signed_in(outsider).get(released.request["PATH_INFO"])
        self.assertNotContains(refused, words, status_code=404,
                               msg_prefix="A non-member must not receive the Policy text through the result.")
        self.assertNotContains(refused, link, status_code=404,
                               msg_prefix="A non-member must not receive the adopted version link.")
        read_version = library_laws.our_law_version
        for deny_at in (1, 2):
            calls = []

            def release(**kwargs):
                if kwargs["binding"] == result:
                    calls.append(kwargs["version_number"])
                    if len(calls) == deny_at:
                        raise library_laws.LawReadUnavailable()
                return read_version(**kwargs)

            with self.subTest(denied_read=deny_at), patch.object(library_laws, "our_law_version", side_effect=release):
                response = client.get(released.request["PATH_INFO"])
                self.assertEqual(calls, [2] * deny_at,
                                 "The exact law must be checked for this reader and a refusal must stop the read.")
                self.assertNotContains(response, words, msg_prefix="The result alone cannot release the Policy body.")
                self.assertNotContains(response, link, msg_prefix="A withheld Policy must have no destination.")
                self.assertNotContains(response, "Policy wording adopted",
                                       msg_prefix="There must be no wording block for a withheld Policy.")

    def test_missing_exact_publication_evidence_makes_a_carried_result_unavailable(self):
        """Missing publication evidence withholds both parts of an otherwise readable joint result."""
        _, scope, last, _, _ = joint_ready(self, edited=True)
        cq.answer(**last)
        client, _, original, result = read_pages(scope)
        self.assertContains(original, "Keep both quotations.",
                            msg_prefix="Reading the intact adoption must show the exact approved payment.")
        self.assertNotContains(original, 'id="result-wording"',
                               msg_prefix="An applied joint vote should retain its existing settlement card alone.")
        self.assertContains(original, "The Board reviews repair quotations.",
                            msg_prefix="The intact joint result must first release its adopted Policy clause.")
        query = discussion._rows
        join = "JOIN public.core_libpublicationfact f ON f.operation_uuid=r.act_uuid"
        omitted = []

        def without_this_publication(sql, args=()):
            if join in sql:
                omitted.append(result)
                sql = sql.replace(join, "JOIN (SELECT * FROM public.core_libpublicationfact "
                                  "WHERE operation_uuid<>%s) f ON f.operation_uuid=r.act_uuid")
                args = [result, *args]
            return query(sql, args)

        url = reverse("discussion_result", args=(*address(scope), result))
        with patch.object(discussion, "_rows", side_effect=without_this_publication):
            unavailable = client.get(url)
        self.assertEqual(omitted, [result], f"Reading result {result} should omit only its publication fact; omitted {omitted}.")
        self.assertEqual(unavailable.status_code, 404,
                         f"Reading a carried vote without its publication fact should be unavailable; got HTTP {unavailable.status_code}.")
        self.assertContains(unavailable, "Discussion unavailable", status_code=404,
                            msg_prefix="A missing publication fact must return the ordinary unavailable page.")
        self.assertNotContains(unavailable, "Keep both quotations.", status_code=404,
                               msg_prefix="The unavailable result should disclose no approved payment wording.")
        self.assertNotContains(unavailable, "The Board reviews repair quotations.", status_code=404,
                               msg_prefix="An unavailable result cannot disclose the adopted Policy clause.")

    def test_defeated_bundle_reads_both_frozen_editions_and_keeps_the_policy_grant(self):
        """A defeated bundle releases its frozen editions only within the reader's existing grants."""
        _, scope, last, _, _ = joint_ready(self, edited=True, choice="NOT_QUALIFIED")
        voter = self.second_voter(scope, last["ballot_uuid"])
        live = signed_in(voter).get(reverse("discussion_topic", args=address(scope)))
        self.assertContains(live, "The Board reviews repair quotations.",
                            msg_prefix="The second trustee must be able to read these Policy words while voting on the bundle.")
        cq.answer(**last)
        _, _, result, _ = read_pages(scope)
        policy_edition = "Policy wording proposed (not adopted) · Version 2"
        public = "Approve £94 for the repair."
        private = "The Board reviews repair quotations."
        heading = "Wording voted on · Version 3"
        self.assertContains(result, heading, msg_prefix="Reading the defeated edited pair should identify frozen bundle version 3.")
        html = result.content.decode()
        self.assertLess(html.index('data-settlement='), html.index(heading),
                        "On the defeated joint result the wording should follow the settlement notice; the order was reversed.")
        self.assertContains(result, "Payment · Version 2", msg_prefix="The voted payment should identify its second edition.")
        self.assertContains(result, public, msg_prefix="The payment must be the edited £94 wording bound to the ballot.")
        self.assertContains(result, "Keep both quotations.", msg_prefix="The frozen payment should retain its second line.")
        self.assertNotContains(result, "Approve the £84 door repair.", msg_prefix="The Topic opening must not supply the payment voted on.")
        self.assertContains(result, "Policy wording proposed (not adopted) · Version 2", msg_prefix="The Policy should identify its second signed edition.")
        self.assertContains(result, private, msg_prefix="The admitted writer should read the exact Policy edition voted on.")
        self.assertNotContains(result, "[#approval]", msg_prefix="The wording card should use the shared clause renderer.")
        _, _, voter_result, _ = read_pages(scope, voter)
        self.assertContains(voter_result, private, msg_prefix="A second trustee who voted must see the frozen Policy words on this result.")
        self.assertContains(voter_result, policy_edition, msg_prefix="The second trustee must see the edition voted on.")
        member = self.member_result(scope, result)
        self.assertContains(member, public, msg_prefix="An off-Board reader of this result should receive the frozen payment.")
        self.assertContains(member, "Payment · Version 2", msg_prefix="The payment edition should be visible off the Board.")
        self.assertNotContains(member, private, msg_prefix="An off-Board result reader must retain the unpublished Policy boundary.")
        self.assertContains(member, "The Policy wording voted on is not shown to you.",
                            msg_prefix="The withheld Policy section must explain why the reader sees no clause.")

    def test_defeated_policy_only_reads_its_signed_words_without_a_payment(self):
        """Only admitted readers see the signed Policy edition after a Policy-only defeat."""
        _, scope, last = ready(self, "NOT_QUALIFIED")
        voter = self.second_voter(scope, last["ballot_uuid"])
        live = signed_in(voter).get(reverse("discussion_topic", args=address(scope)))
        self.assertContains(live, "The Board approves repairs.",
                            msg_prefix="The second trustee must be able to read these Policy words while voting on the Policy-only ballot.")
        cq.answer(**last)
        _, _, result, _ = read_pages(scope)
        private = "The Board approves repairs."
        policy_edition = "Policy wording proposed (not adopted) · Version 1"
        self.assertContains(result, "Wording voted on · Version 1",
                            msg_prefix="The defeated Policy-only result should identify its first signed version.")
        self.assertContains(result, "The Board approves repairs.", msg_prefix="The admitted writer should see the held Policy text.")
        self.assertNotContains(result, "Payment · Version", msg_prefix="The Policy-only result must have no payment part.")
        _, _, voter_result, _ = read_pages(scope, voter)
        self.assertContains(voter_result, private, msg_prefix="A second trustee who voted must see the frozen Policy words on this result.")
        self.assertContains(voter_result, policy_edition, msg_prefix="The second trustee must see the edition voted on.")
        member = self.member_result(scope, result)
        self.assertContains(member, "The Policy wording voted on is not shown to you.",
                            msg_prefix="A Policy-only result should explain its withheld wording to the off-Board reader.")
        self.assertNotContains(member, "The Board approves repairs.", msg_prefix="The unpublished Policy is private on a direct result request.")

    def second_voter(self, scope, ballot):
        rows = discussion._rows("""SELECT DISTINCT a.actor_id FROM public.core_cqact a
            JOIN public.core_identity i ON i.id=a.actor_id
            WHERE a.thread_uuid=%s AND a.operation='ANSWER' AND i.credential_id<>%s
            AND a.request->>'ballot'=%s
            ORDER BY a.actor_id""", [scope["thread_uuid"], scope["credential"].pk, str(ballot)])
        self.assertTrue(rows, "Reading the defeated ballot as a second voter requires a recorded answer by a non-writer.")
        return Identity.objects.get(pk=rows[0]["actor_id"])

    def member_result(self, scope, response):
        from core.models import LivingOrganism
        from tests import cq_authority_support as boards

        owner = LivingOrganism.objects.get(organism_id=scope["organism_uuid"])
        member = boards.law.add_member(owner)
        return signed_in(member).get(response.request["PATH_INFO"])


class SettlementNoticeTests(SimpleTestCase):
    def test_settlement_notice_kind_tracks_the_recorded_effect(self):
        from django.template.loader import render_to_string
        from tests.test_f0_ui import Markup

        for effect, expected in (
            ({"kind": "BUNDLED_BALLOT", "applied": False}, "refusal"),
            ({"kind": "BUNDLED_BALLOT", "applied": False, "late_nomination": True}, "refusal"),
            ({"kind": "PUBLISH_AND_ADOPT_POLICY", "applied": False}, "refusal"),
            ({"kind": "PUBLISH_AND_ADOPT_POLICY", "applied": True}, "info"),
            ({"kind": "BUNDLED_BALLOT", "applied": True}, "info"),
            ({"kind": "INDEPENDENT_PAYMENT"}, "info"),
        ):
            with self.subTest(effect=effect):
                page = Markup(render_to_string("core/components/settled_policy.html", {"effect": effect}))
                card, = page.select("div", **{"data-settlement": effect["kind"]})
                classes = set(card["attrs"]["class"].split())
                self.assertEqual(classes, {"notice", expected},
                                 f"Reading the settlement {effect} should show {expected}, got {classes}.")
