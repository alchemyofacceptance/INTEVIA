"""The proposal basis and origin use the same exact predicates as the later writer."""
from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import discussion
from tests.test_policy_revision_pages import board_result


class BasisTests(TransactionTestCase):
    def test_local_binding_head_and_text_must_agree(self):
        owner, _, first, binding, _, _, _ = board_result(self)

        def accepted(kind, head, text):
            row, = discussion._rows(
                "SELECT public.c500_revision_current(%s, ROW(%s,%s,%s,%s)::public.c500_basis,"
                " public.intevia_clock_statement()) AS ok", [owner.pk, kind, binding, head, text])
            return row["ok"]

        self.assertTrue(accepted("REVISION", first.pk, first.pk))
        self.assertFalse(accepted("NEW_POLICY", first.pk, first.pk))
        self.assertFalse(accepted("REVISION", first.pk, first.pk + 1))
        self.assertFalse(accepted("REVISION", first.pk + 1, first.pk))

    def test_result_origin_is_the_exact_board_topic_and_decided_act(self):
        owner, _, _, _, _, _, result = board_result(self)
        act, = discussion._rows("SELECT board_uuid,thread_uuid FROM public.core_cqact WHERE act_uuid=%s", [result])

        def accepted(kind, thread, result_id):
            row, = discussion._rows("SELECT public.c500_origin_ok(%s,%s,"
                                    "ROW(%s,%s,%s)::public.c500_origin) AS ok",
                                    [owner.pk, act["board_uuid"], kind, thread, result_id])
            return row["ok"]

        self.assertTrue(accepted("RESULT", act["thread_uuid"], result))
        self.assertFalse(accepted("RESULT", uuid4(), result))
        self.assertFalse(accepted("POLICY", None, result))
        self.assertTrue(accepted("POLICY", None, None))
        self.assertFalse(accepted("LIVE_PAYMENT", act["thread_uuid"], None))
