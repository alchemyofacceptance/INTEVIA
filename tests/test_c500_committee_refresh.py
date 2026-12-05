"""The C1-500 planner predicts refusal; the existing committee ledger records the actual refresh."""
import json
from uuid import UUID, uuid4
from datetime import timedelta
from functools import partial

from django.db import DatabaseError, connection
from core import models
from intevia.test_postgresql_backend import clock
from tests import s015_0021_support as support

from django.test import TransactionTestCase

from src.intevia.services import cq, cq_reads, discussion, policy_proposals
from tests import committee_support as committees, test_committees as suite
from tests.office_record_support import a1_adopt_policy
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import policy_trial, settle


def targets(binding, words):
    return [r["item"] for r in discussion._rows("""SELECT item FROM public.c500_committee_targets(
        %s,%s,public.intevia_clock_statement(),public.intevia_clock_statement()) item ORDER BY item""", [binding,words])]


def prepare(case, board, voters, binding, version, words, expected_impact):
    writer = voters[0]
    scope = board | {"credential":writer.credential}
    fields = dict(binding=binding, head=version.pk, text_basis=version.pk, origin_kind="POLICY",
                  request_uuid=uuid4(), wording=words, author_ids=[writer.pk], affirm=True)
    thread = policy_proposals.start_revision(title="Review the committee rule", **scope, **fields)
    scope = scope | {"thread_uuid":thread}
    opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",[thread])
    cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(scope))
    panel = cq.board_topic_vote(**scope)
    case.assertEqual(panel["committee_impact"], expected_impact)
    from django.template.loader import render_to_string
    card = render_to_string("core/components/board_vote.html", {"vote":panel})
    case.assertEqual("which committees need a trustee as Chair" in card, expected_impact["chair"])
    case.assertEqual("Open committee work may return" in card, expected_impact["work"])
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**scope)["ballot"]
    for voter in voters[:-1]:
        cq.answer(**(scope | {"credential":voter.credential}), request_uuid=uuid4(), choice="QUALIFIED", ballot_uuid=ballot)
    return scope, partial(cq.answer, **(scope | {"credential":voters[-1].credential}), request_uuid=uuid4(), choice="QUALIFIED", ballot_uuid=ballot)


def adjudicate(case, *args):
    scope, final = prepare(case, *args)
    with policy_trial():
        final()
    row, = settle(scope)
    case.assertEqual(row["facts"]["disposition"], "APPLIED", row["facts"])
    return row["act_uuid"]


class CommitteeRefreshTests(TransactionTestCase):
    def test_local_rule_and_its_ending_select_the_parent_and_delegated_child(self):
        """A local Chair rule and its ending reach the same parent and delegated child."""
        harness = suite.CommitteeTests()
        basis = []
        def prepare_law(owner, founder, article, article_version):
            basis.extend(a1_adopt_policy(owner,founder,"committee-rules-"+uuid4().hex,"Review the committee rules."))
        lo, general, board, voters = committees.formation_board(harness,offering="COMPLIMENTARY_BETA",after_article=prepare_law)
        prior, binding, _ = basis
        founder = voters[0]
        parent = harness.committee(general)
        child = harness.committee(general, short_label="Nominations-2")
        for voter in voters[1:]:
            committees.join(general,parent,voter)
        form, _ = committees.mandate(lo, founder, parent, "2", terms={"form_children":True},
                                    publisher=committees.first_version)
        committees.decide_instrument(harness, board, form, voters)
        sub, _ = committees.mandate(lo, founder, child, "3", kind="SUB_COMMITTEE", parent=str(parent.circle_uuid),
                                    terms={"chair_board_member":False}, publisher=committees.first_version)
        committees.decide_instrument(harness, general | {"circle_uuid":parent.circle_uuid}, sub, voters)
        expected = sorted(UUID(row["spec"]["proposal"]) for row in (form,sub))
        words = json.dumps({"committees":{"chair_board_member":True,"sub_board_member":True}})
        self.assertEqual(targets(binding, "An unrelated change."), [],
            msg="Unrelated changes must select no committee.")
        self.assertEqual(targets(binding, words), expected,
            msg="The local rule must reach both parent and child.")
        self.assertEqual(targets(binding, '{"committee_work":{"return_to":"CHAIR"}}'), [],
            msg="A work-only change must leave these Chair requirements alone.")
        def history():
            return discussion._rows("""SELECT mandate,requirement,unmet,basis FROM public.core_cmtcomposition
                WHERE mandate IN (%s,%s) ORDER BY effective_at,recorded_at,requirement""", expected)
        before = history()
        decision = adjudicate(self,board,voters,binding,prior,words, {"chair":True,"work":False})
        self.assertEqual(history(), before,
            msg="The trial must leave the earlier composition history intact.")
        self.assertEqual(targets(decision, "The rule now uses ordinary wording."), expected,
            msg="Ending the rule must select the same two mandates.")
        self.assertEqual(discussion._rows("SELECT * FROM public.cmt_refresh_batch", []), [],
            msg="No pending refresh batch may remain.")

    def exercise_custody(self, seated):
        from tests.test_cq_clarity import CQClarityTests

        harness = suite.CommitteeTests()
        given = []
        def prepare_law(owner, founder, article, article_version):
            given.extend(a1_adopt_policy(owner,founder,"committee-work-"+uuid4().hex,"How work is held."))
        activate = harness.activate_board
        harness.activate_board = lambda *args, **kwargs: activate(*args, **kwargs, appoint_chair=seated)
        lo, general, board, voters = committees.formation_board(harness,offering="COMPLIMENTARY_BETA",after_article=prepare_law)
        prior, binding, _ = given
        founder = voters[0]
        circle = harness.committee(general)
        local = general | {"circle_uuid":circle.circle_uuid}
        for voter in voters[1:]:
            committees.join(general, circle, voter)
        expiry = support.database_now() + timedelta(hours=2)
        form, spec = committees.mandate(lo, founder, circle, "1", kind="AD_HOC", ends_at=expiry.isoformat(),
            terms={"committee_work":{"return_to":"CHAIR"}}, publisher=committees.first_version)
        formation = committees.decide_instrument(harness, board, form, voters)
        mandate = form["spec"]["proposal"]
        work = committees.assigned_activity(founder,circle,mandate)
        held = committees.decide_instrument(harness,local,committees.step(local,mandate,"BIND_WORK",activity=str(work)),voters)
        row = models.ServiceActivity.objects.get(activity_id=work)
        words = '{"committee_work":{"return_to":"CHAIR"}}'
        self.assertEqual(targets(binding, words), [UUID(mandate)])
        scope, final = prepare(self,board,voters,binding,prior,words,{"chair":False,"work":True})
        clock.advance_to(expiry + timedelta(seconds=2))
        def receipts():
            return discussion._rows("""SELECT receipt,predecessor,holder,office,clause,cause FROM public.core_cmtcustody
                WHERE activity=%s ORDER BY effective_at,recorded_at""",[row.pk])
        first, = receipts()
        self.assertEqual(first["receipt"],held["implementation"])
        if not seated:
            with connection.cursor() as cur:
                cur.execute("""CREATE FUNCTION pg_temp.wrong_previous() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN NEW.predecessor:=gen_random_uuid(); RETURN NEW; END $$""")
                cur.execute("CREATE TRIGGER aa_wrong_previous BEFORE INSERT ON public.core_cmtcustody FOR EACH ROW EXECUTE FUNCTION pg_temp.wrong_previous()")
            try:
                with policy_trial(), self.assertRaises((DatabaseError,cq.CQRefused)) as refused:
                    final()
                error = refused.exception
                diagnostic = getattr(getattr(error, "__cause__", None), "diag", None)
                self.assertEqual(getattr(error, "code", None) or getattr(diagnostic, "message_primary", None), "CMT_WORK")
            finally:
                with connection.cursor() as cur:
                    cur.execute("DROP TRIGGER aa_wrong_previous ON public.core_cmtcustody")
            self.assertEqual((settle(scope),receipts()), ([],[first]))
        def lock_activity():
            return discussion._rows("SELECT id FROM public.core_serviceactivity WHERE id=%s FOR UPDATE",[row.pk])
        with policy_trial():
            first_cmd, second_cmd = (final,lock_activity) if seated else (lock_activity,final)
            _, delayed = CQClarityTests.contended_commands(self,first_cmd,second_cmd)
            delayed.result()
        opening, successor = receipts()
        self.assertEqual(opening, first)
        self.assertEqual(successor["predecessor"], first["receipt"])
        self.assertEqual(successor["holder"], voters[1].pk if seated else None)
        self.assertEqual(successor["cause"], {"ending_office":formation["plan"]["committee"]["chair_id"]})
        self.assertEqual(successor["clause"]["binding"], spec["terms"]["binding"])
        gap, = discussion._rows("""SELECT unmet,basis FROM public.core_cmtcomposition
             WHERE mandate=%s AND requirement='MANDATE' ORDER BY recorded_at DESC LIMIT 1""",[mandate])
        self.assertEqual(gap,{"unmet":True,"basis":{"forming":str(formation["implementation"]),"terms":spec["terms"]["binding"]}})
        self.assertEqual(settle(scope)[0]["facts"]["disposition"],"APPLIED")
        self.assertEqual(discussion._rows("SELECT * FROM public.cmt_refresh_batch",[]),[])

    def test_work_returns_to_the_seated_chair(self):
        self.exercise_custody(seated=True)

    def test_vacant_chair_leaves_work_unheld(self):
        self.exercise_custody(seated=False)
