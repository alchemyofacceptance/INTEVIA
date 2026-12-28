"""The admitted Board confirms the current pair. Every opening preserves the voted versions."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from core.models import Identity
from src.intevia.services import bundled_ballots as bundles, cq, discussion
from tests.test_c500_bundle import payment
from tests.test_c500_mandates import read_mandate
from tests.test_uc2_pages import activate_trustees
from tests import cq_authority_support as boards
from tests.test_cq_clarity import elapsed_clarity


def initiated(case, *, clarity, prepared_board=None):
    with patch(
        "tests.test_policy_revision_pages.activate_trustees",
        side_effect=lambda scope, board: activate_trustees(scope, board, clarity=clarity),
    ):
        if prepared_board is None:
            signature, scope, opening = payment(case)
        else:
            signature, scope, opening = payment(case, prepared_board=prepared_board)
    bundles.form(payment_opening=opening,**signature)
    cq.put_forward(**scope,request_uuid=uuid4(),version_uuid=opening,attachment=read_mandate(scope))
    return signature,scope


def freeze(scope):
    return discussion._rows("""SELECT operation,facts->'frozen_instrument'->>'pair' AS pair
        FROM public.core_cqact WHERE thread_uuid=%s AND operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')""",
        [scope["thread_uuid"]])


class PairClarityTests(TransactionTestCase):
    def test_prepared_direct_to_vote_freezes_edited_pair(self):
        signed,scope=initiated(self,clarity=False)
        changed=bundles.edit(**scope,purpose="PAYMENT",request_uuid=uuid4(),predecessor=signed["request_uuid"],
                             wording="Pay £83 for the repair.",affirm=False)
        cq.mark_prepared(**scope,request_uuid=uuid4())
        self.assertEqual(freeze(scope),[{"operation":"OPEN_VOTE","pair":str(changed)}])

    def test_author_confirms_again_and_last_clear_freezes_both(self):
        signed,scope=initiated(self,clarity=True)
        cq.mark_prepared(**scope,request_uuid=uuid4())
        cq.confirm_clarity(**scope,request_uuid=uuid4(),version_uuid=signed["request_uuid"])
        changed=bundles.edit(**scope,purpose="POLICY",request_uuid=uuid4(),predecessor=signed["request_uuid"],
                             wording="[#approval] The Board considers repairs.",affirm=True)
        with self.assertRaises(cq.CQRefused):
            cq.confirm_clarity(**scope,request_uuid=uuid4(),version_uuid=signed["request_uuid"])
        panel=cq.board_topic_vote(**scope)
        self.assertEqual(panel["count"]["confirmed"],0)
        rows=discussion._rows("""SELECT (m->>'person')::bigint AS person FROM public.cq_phases phase
            CROSS JOIN LATERAL jsonb_array_elements(public.cq_roster(phase.board_uuid,phase.thread_uuid,
            public.intevia_clock_statement())) m WHERE phase.thread_uuid=%s""",[scope["thread_uuid"]])
        for row in rows:
            person=Identity.objects.get(pk=row["person"])
            cq.confirm_clarity(**(scope|dict(credential=person.credential)),request_uuid=uuid4(),version_uuid=changed)
        self.assertEqual(freeze(scope)[0]["pair"],str(changed))

    def three_of_four(self):
        owner, founding_scope, trustees, board = boards.ordinary(4, board=True)
        founder = founding_scope["credential"].intevia_identity
        chair = trustees[2]
        boards.appoint_board_chairs(owner, founder, chair)
        with patch.object(boards, "ordinary", return_value=(owner, founding_scope, trustees, board)):
            signed, scope = initiated(self, clarity=True)
        window = cq.mark_prepared(**scope, request_uuid=uuid4())
        rows=discussion._rows("""SELECT (m->>'person')::bigint AS person FROM public.cq_phases phase
            CROSS JOIN LATERAL jsonb_array_elements(public.cq_roster(phase.board_uuid,phase.thread_uuid,
            public.intevia_clock_statement())) m WHERE phase.thread_uuid=%s ORDER BY person""",[scope["thread_uuid"]])
        self.assertEqual(len(rows),4)
        people=[Identity.objects.get(pk=r["person"]).credential for r in rows]
        for who in people[:3]:
            cq.confirm_clarity(**(scope|dict(credential=who)),request_uuid=uuid4(),version_uuid=signed["request_uuid"])
        chair_scope = scope | {"credential": chair.credential}
        return chair_scope, signed["request_uuid"], window, people[-1]

    def test_last_conflict_freezes_pair(self):
        scope,pair,_,last=self.three_of_four()
        cq.declare_conflict(**(scope|dict(credential=last)),request_uuid=uuid4(),basis="Family connection")
        self.assertEqual(freeze(scope),[{"operation":"OPEN_VOTE","pair":str(pair)}])

    def test_chair_proceed_freezes_pair(self):
        scope,pair,window,_=self.three_of_four()
        with elapsed_clarity(window,response_due=False):
            cq.finish_clarity(**scope,request_uuid=uuid4())
        self.assertEqual(freeze(scope),[{"operation":"PROCEED","pair":str(pair)}])

    def test_due_rule_freezes_pair(self):
        scope,pair,window,_=self.three_of_four()
        with elapsed_clarity(window,response_due=True):
            cq.catch_up(credential=scope["credential"])
        self.assertEqual(freeze(scope)[0],{"operation":"OPEN_VOTE","pair":str(pair)})

    def test_a_joint_suggestion_question_holds_the_pair_until_extension(self):
        """The new Board hold applies to the exact pair and cannot be bypassed by its joint ballot."""
        scope, pair, window, last = self.three_of_four()
        question = cq.raise_clarity_question(**(scope | {"credential": last}), request_uuid=uuid4(), version_uuid=pair)
        with elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**scope, request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_OPEN_QUESTION")
            extension = cq.extend_clarity(**scope, request_uuid=uuid4())
        self.assertEqual(freeze(scope), [])
        with elapsed_clarity(extension, response_due=False):
            ballot = cq.finish_clarity(**scope, request_uuid=uuid4())
        self.assertEqual(freeze(scope), [{"operation": "PROCEED", "pair": str(pair)}])
        row, = discussion._rows("SELECT facts FROM public.core_cqact WHERE act_uuid=%s", [ballot])
        self.assertEqual(row["facts"]["open_questions"][0]["question"], str(question))
        self.assertEqual(row["facts"]["clarity_board_total"], 4)
