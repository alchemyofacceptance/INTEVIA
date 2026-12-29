"""An independent vote is the proposer's own act. Division and copying are never ballots."""
from uuid import uuid4

from django.db import transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.template.loader import render_to_string
from django.urls import reverse

from core.models import Identity
from src.intevia.services import bundled_ballots as bundles, cq, discussion, independent_suggestions as independent
from src.intevia.services import policy_proposals as proposals
from tests.test_c500_bundle import payment
from tests.test_c500_mandates import read_mandate
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def parts(case, *, put_parent_forward, prepared_board=None):
    signed,scope,opening = payment(case, prepared_board=prepared_board)
    bundles.form(payment_opening=opening,**signed)
    if put_parent_forward:
        cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=opening,attachment=read_mandate(scope))
    actor = Identity.objects.get(credential=scope["credential"])
    other, = discussion._rows("""SELECT (m->>'person')::bigint AS person FROM public.core_heldpolicyproposal h
       CROSS JOIN LATERAL jsonb_array_elements(public.cq_roster(h.board_uuid,%s,public.intevia_clock_statement())) m
       WHERE h.request_uuid=%s AND (m->>'person')::bigint<>%s ORDER BY person LIMIT 1""",
       [scope["thread_uuid"],signed["request_uuid"],actor.pk])
    divider = Identity.objects.get(pk=other["person"])
    split = bundles.divide(**(scope|dict(credential=divider.credential)),pair=signed["request_uuid"],request_uuid=uuid4())
    return actor,divider,scope,split


@transaction.atomic
def detail(scope):
    actor,board=proposals._admit(scope["credential"],scope["organism_uuid"],scope["circle_uuid"],scope["thread_uuid"],None)
    return independent.read(actor,board,scope["thread_uuid"])


@override_settings(ALLOWED_HOSTS=["testserver"],PASSWORD_HASHERS=FIXTURE_HASHERS,INTEVIA_TIMED_EVENTS_WAKE=False)
class IndependentTests(TransactionTestCase):
    def test_outside_rule_on_a_divided_policy(self):
        """A divided Policy has its own press. It must show the advice and honour a later correction."""
        from core import models, outside_meeting
        writer, _, scope, split = parts(self, put_parent_forward=True)
        org = scope["organism_uuid"]
        args = (org, scope["circle_uuid"], split["policy_child"])
        client = signed_in(writer)
        url = reverse("discussion_topic", args=args)
        page = client.get(url)
        for sentence in outside_meeting.ADVICE:
            self.assertContains(page, sentence, count=1)
        old = page.context["independent"]["forward"]
        lo = models.LivingOrganism.objects.get(organism_id=org)
        models.VotingRuleCheck.objects.create(living_organism=lo, body="BOARD", line="outside",
                                              checked_by=lo.founder_identity, rule={"answer": "NO"}, clause_number="18")
        page = client.get(url)
        self.assertNotContains(page, "Put the Policy change to a Board vote")
        self.assertContains(page, "Your organisation recorded that clause 18 says trustees decide at a meeting.")
        action = reverse("independent_action", args=(*args, "forward"))
        self.assertContains(client.post(action, {"review": old}), "The trustees can decide only at a meeting.",
                            status_code=409)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s", [args[-1]]))

    def test_real_author_puts_policy_forward_in_one_click(self):
        writer,divider,scope,split=parts(self,put_parent_forward=True)
        thread=split["policy_child"]
        child=scope|dict(thread_uuid=thread)
        item=detail(child)
        ordinary=dict(request_uuid=uuid4(),version_uuid=item["opening"])
        with self.assertRaises(cq.CQRefused):
            cq.put_forward(**(child|dict(credential=divider.credential)),**ordinary,attachment=read_mandate(child))
        url=reverse("discussion_topic",args=(scope["organism_uuid"],scope["circle_uuid"],thread))
        action=reverse("independent_action",args=(scope["organism_uuid"],scope["circle_uuid"],thread,"forward"))
        client=signed_in(writer)
        page=client.get(url)
        self.assertContains(page,"Put the Policy change to a Board vote")
        parsed=Markup(page.content.decode())
        form,=parsed.select("form",action=action)
        token,=parsed.select("input",within=form,name="review")
        reply=client.post(action,{"review":token["attrs"]["value"]})
        self.assertEqual(reply.status_code,303)
        row,=discussion._rows("""SELECT actor_id,facts->>'phase' AS phase,facts->'mandate' AS mandate,
            facts->>'author' AS author FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'""",[thread])
        self.assertEqual((row["actor_id"],row["author"],row["phase"]),(writer.pk,str(writer.pk),"PREPARATION"))
        self.assertEqual(row["mandate"]["division"]["source"],str(thread))
        self.assertEqual(row["mandate"]["kind"],"PUBLISH_AND_ADOPT_POLICY")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s",[split["payment_child"]]))

    def test_absent_writer_copy_and_own_payment_vote(self):
        writer,divider,scope,split=parts(self,put_parent_forward=False)
        child=scope|dict(thread_uuid=split["payment_child"],credential=divider.credential)
        original=detail(child)
        writer.credential.is_active=False
        writer.credential.save(update_fields=["is_active"])
        client=signed_in(divider)
        address=(scope["organism_uuid"],scope["circle_uuid"],split["payment_child"])
        action=reverse("independent_action",args=(*address,"copy"))
        page=client.get(reverse("discussion_topic",args=address))
        self.assertContains(page,"Suggest this in my name")
        parsed=Markup(page.content.decode())
        form,=parsed.select("form",action=action)
        field,=parsed.select("input",within=form,name="review")
        data={"review":field["attrs"]["value"]}
        first=client.post(action,data)
        self.assertEqual(first.status_code,303)
        self.assertEqual(client.post(action,data)["Location"],first["Location"])
        receipt,=discussion._rows("SELECT child FROM public.core_c500alternative WHERE source_child=%s",[split["payment_child"]])
        copy=receipt["child"]
        own=child|dict(thread_uuid=copy)
        item=detail(own)
        self.assertEqual(item["proposer"],divider.pk)
        self.assertEqual(item["credits"],[writer.pk])
        self.assertIsNone(item["phase"])
        independent.put_forward(**own,version=item["version"],request_uuid=uuid4())
        row,=discussion._rows("""SELECT actor_id,facts->'independent_payment' AS lineage,request ? 'attachment' AS action
            FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'""",[copy])
        self.assertEqual(row["lineage"]["intent"],str(scope["thread_uuid"]))
        self.assertEqual((row["actor_id"],row["action"]),(divider.pk,False))
        self.assertEqual(cq.board_topic_vote(**own)["markdown"],original["wording"])

    def test_signed_changes_and_private_preparation(self):
        writer,divider,scope,split=parts(self,put_parent_forward=False)
        child=scope|dict(thread_uuid=split["policy_child"],credential=divider.credential)
        item=detail(child)
        self.assertIsNone(item["wording"])
        with self.assertRaises(discussion.DiscussionUnavailable):
            independent.suggest(**child,version=item["version"],request_uuid=uuid4())
        changed=dict(version=item["version"],request_uuid=uuid4(),from_law=True,
                     changed_words="[#approval] The Board decides the repair.")
        with self.assertRaisesMessage(proposals.ProposalRefused,"declaration"):
            independent.suggest(**child,**changed)
        copy=independent.suggest(**child,**changed,affirm=True)
        own=detail(child|dict(thread_uuid=copy))
        self.assertEqual(own["wording"],changed["changed_words"])
        self.assertEqual(set(own["credits"]),set(item["adopted_credits"])|{divider.pk})
        self.assertIsNone(own["phase"])

    def test_copied_policy_retains_source_credit_when_writer_is_absent(self):
        writer,divider,scope,split=parts(self,put_parent_forward=True)
        child=scope|dict(credential=divider.credential,thread_uuid=split["policy_child"])
        item=detail(child)
        writer.credential.is_active=False
        writer.credential.save(update_fields=["is_active"])
        copy=independent.suggest(**child,version=item["version"],request_uuid=uuid4())
        own=child|dict(thread_uuid=copy)
        independent.put_forward(**own,version=item["version"],request_uuid=uuid4())
        att=read_mandate(own)
        self.assertEqual(att["division"]["credits"],[writer.pk])
        self.assertEqual(att["division"]["proposer"],divider.pk)
        self.assertEqual(att["policy"],str(item["version"]))


class IndependentCardTests(SimpleTestCase):
    def test_personal_route_is_a_post_and_credits_the_writer(self):
        org,circle,thread=uuid4(),uuid4(),uuid4()
        html=render_to_string("core/components/independent_suggestion.html",{
            "board_org":org,"board_circle":circle,"topic":{"thread_uuid":thread},
            "independent":{"purpose":"PAYMENT","wording":"Pay £84.","writers":[{"name":"Mira Alder"}],"copy_review":"sample"}
        })
        self.assertIn("Wording by Mira Alder.",html)
        page=Markup(html)
        form,=page.select("form")
        self.assertEqual(form["attrs"]["method"],"post")
        self.assertIn("Suggest this in my name",html)
        self.assertNotIn("Put the payment to a Board vote",html)

    def test_proposer_sees_only_their_own_forward_form(self):
        org,circle,thread=uuid4(),uuid4(),uuid4()
        html=render_to_string("core/components/independent_suggestion.html",{
            "board_org":org,"board_circle":circle,"topic":{"thread_uuid":thread},
            "independent":{"purpose":"PAYMENT","own":True,"forward":"signed-forward"}
        })
        self.assertNotIn("Suggest this in my name",html)
        self.assertEqual(len(Markup(html).select("form")),1)
        self.assertIn("Put the payment to a Board vote",html)

    def test_actions_follow_the_current_person_and_wording_grant(self):
        from unittest.mock import patch
        from core.independent_pages import commands

        org,circle,thread=uuid4(),uuid4(),uuid4()
        common=dict(eligible=True,is_current=True,phase=None,alternative=None,version=uuid4())
        with patch("core.independent_pages.issue_form",return_value="signed"):
            for own,release,expected in (
                    (True,True,{"forward","change_url"}),
                    (False,True,{"copy_review","change_url"}),
                    (False,False,{"change_url"})):
                item=dict(common,own=own,show_words=release)
                before=set(item)
                commands(None,item,org,circle,thread)
                self.assertEqual(set(item)-before,expected)


@override_settings(PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class IndependentPaymentResultTests(TransactionTestCase):
    def test_divided_payment_reaches_one_recorded_result(self):
        writer, _, scope, split = parts(self, put_parent_forward=False)
        self.check_payment_result(scope, split, split["payment_child"], writer, writer)

    def test_personal_copy_of_divided_payment_reaches_one_recorded_result(self):
        writer, proposer, scope, split = parts(self, put_parent_forward=False)
        source = scope | {"credential": proposer.credential, "thread_uuid": split["payment_child"]}
        copy = independent.suggest(**source, version=detail(source)["version"], request_uuid=uuid4())
        self.assertNotEqual(copy, split["payment_child"])
        self.check_payment_result(scope, split, copy, proposer, writer)

    def check_payment_result(self, parent, split, thread, proposer, writer, *, changed=False):
        """The last eligible answer settles the payment once and preserves its source words."""
        from hashlib import sha256
        from src.intevia.services import cq_reads

        scope = parent | {"thread_uuid": thread, "credential": proposer.credential}
        item = detail(scope)
        independent.put_forward(**scope, version=item["version"], request_uuid=uuid4())
        cq.mark_prepared(**scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        rows = discussion._rows(
            "SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement()) ORDER BY person",
            [ballot],
        )
        self.assertEqual(len(rows), 3)
        people = [Identity.objects.get(pk=row["person"]) for row in rows]
        for person in people[:-1]:
            cq.answer(**(scope | {"credential": person.credential}), ballot_uuid=ballot,
                      request_uuid=uuid4(), choice="QUALIFIED")
        before = cq_reads.vote_status(**scope, ballot_uuid=ballot)
        self.assertEqual((before["participated"], before["result_uuid"]), (2, None))
        last = scope | {"credential": people[-1].credential, "ballot_uuid": ballot,
                        "request_uuid": uuid4(), "choice": "QUALIFIED"}
        receipt = cq.answer(**last)
        self.assertEqual(cq.answer(**last), receipt)
        closed = cq_reads.vote_status(**scope, ballot_uuid=ballot)
        self.assertEqual(closed["phase"], "RESULT")
        result = cq_reads.result_post(**scope, result_uuid=closed["result_uuid"], detail=True)
        self.assertEqual((result["count"]["kind"], result["count"]["participated"]), ("QUALIFIED", 3))
        self.assertTrue(result["carried_no_attached_act"])
        settled, = discussion._rows(
            """SELECT act_uuid, facts->'independent_payment' AS lineage FROM public.core_cqact
               WHERE thread_uuid=%s AND operation='SETTLE'""", [thread])
        self.assertEqual(settled["act_uuid"], closed["result_uuid"])
        lineage = settled["lineage"]
        self.assertEqual(lineage["source"], str(split["payment_child"]))
        self.assertEqual(lineage["intent"], str(parent["thread_uuid"]))
        self.assertEqual(lineage["version"], str(item["version"]))
        self.assertEqual(lineage["words_sha256"], sha256(item["wording"].encode("utf-8")).hexdigest())
        credits = sorted([writer.pk, proposer.pk]) if changed else [writer.pk]
        self.assertEqual((lineage["proposer"], lineage["credits"]), (proposer.pk, credits))
        self.assertEqual(result["wording"], item["wording"])
        self.assertIsNone(result["wording_version_number"])
        self.assertFalse(discussion._rows(
            """SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s
               OR (thread_uuid=%s AND operation='IMPLEMENT')""", [split["policy_child"], thread]))
        return result

    def test_split_payment_refuses_an_attachment_referral_or_previous_thread(self):
        _, _, parent, split = parts(self, put_parent_forward=False)
        child = parent | {"thread_uuid": split["payment_child"]}
        opening = detail(child)["opening"]
        policy = read_mandate(parent | {"thread_uuid": split["policy_child"]})
        for arguments, refusal in (
            ({"attachment": policy}, cq.CQRefused),
            ({"referral_result": uuid4()}, discussion.DiscussionUnavailable),
            ({"previous_thread": parent["thread_uuid"]}, discussion.DiscussionUnavailable),
        ):
            with self.subTest(field=next(iter(arguments))), self.assertRaises(refusal):
                cq.put_forward(**child, request_uuid=uuid4(), version_uuid=opening, **arguments)
        self.assertFalse(discussion._rows(
            "SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s", [split["payment_child"]]))

    def test_changed_copy_releases_its_own_words_only_on_verified_receipts(self):
        from unittest.mock import patch

        from core.models import LivingOrganism
        from src.intevia.services import cq_reads
        from tests.s015_0021_support import register_test_learner
        from tests.test_law_acts import add_member

        writer, proposer, parent, split = parts(self, put_parent_forward=False)
        child = parent | {"thread_uuid": split["payment_child"], "credential": proposer.credential}
        words = "Approve £79 for the community room door repair."
        source = detail(child)
        self.assertNotEqual(source["wording"], words)
        copied = independent.suggest(**child, version=source["version"], changed_words=words, request_uuid=uuid4())
        result = self.check_payment_result(parent, split, copied, proposer, writer, changed=True)
        self.assertEqual(result["wording"], words)
        addressed = child | {"thread_uuid": copied, "result_uuid": result["post_uuid"]}
        with self.assertRaises(discussion.DiscussionUnavailable):
            cq_reads.result_post(**(addressed | {"thread_uuid": split["payment_child"]}), detail=True)

        unseated = add_member(LivingOrganism.objects.get(organism_id=parent["organism_uuid"]))
        unseated_result = cq_reads.result_post(**(addressed | {"credential": unseated.credential}), detail=True)
        self.assertEqual(unseated_result["wording"], words)
        outsider = register_test_learner(username="d6-external-" + uuid4().hex)
        with self.assertRaises(discussion.DiscussionUnavailable):
            cq_reads.result_post(**(addressed | {"credential": outsider.credential}), detail=True)

        # Substitute only the read projection: no historical evidence is altered.
        read_rows = discussion._rows

        def project_fault(sql, args):
            rows = read_rows(sql, args)
            if sql == cq_reads._RESULT_DETAIL:
                for row in rows:
                    for column in columns:
                        original = row[column]
                        row[column] = None if update is None else original | update
            return rows

        for columns, update in (
            (("payment_receipt", "voted_payment"), {"words_sha256": "0" * 64}),
            (("payment_receipt", "voted_payment"), {"source": str(copied)}),
            (("payment_receipt", "voted_payment"), {"version": str(source["version"])}),
            (("voted_payment",), {"credits": []}),
            (("payment_receipt", "voted_payment"), None),
        ):
            with self.subTest(columns=columns, update=update), patch.object(discussion, "_rows", project_fault):
                withheld = cq_reads.result_post(**addressed, detail=True)
                self.assertIsNone(withheld["wording"])
                self.assertIsNone(withheld["wording_version_number"])
                self.assertEqual(withheld["count"], result["count"])
