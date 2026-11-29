"""One eligible creator, two real derivative starts and an irreversible ending."""
from functools import partial
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import bundled_ballots as bundles, cq, discussion, discussion_posts, policy_proposals
from tests import test_cq_clarity as clarity
from tests.test_c500_pair_clarity import initiated, freeze


class DivisionTests(TransactionTestCase):
    def test_two_children_preserve_authors_and_no_vote(self):
        signed,scope=initiated(self,clarity=True)
        key=uuid4()
        args=dict(**scope,pair=signed["request_uuid"],request_uuid=key)
        result=bundles.divide(**args)
        self.assertEqual(bundles.divide(**args),result)
        rows=discussion._rows("""SELECT part.purpose,v.policy_author,v.payment_author FROM public.c500_divided_parts part
            JOIN public.c500_version_words v ON v.thread_uuid=part.parent AND v.pair=part.pair
            WHERE part.request_uuid=%s ORDER BY part.purpose""",[key])
        self.assertEqual([r["purpose"] for r in rows],["PAYMENT","POLICY"])
        self.assertEqual(cq.phase(**scope)["phase"],"DIVIDED")
        for child in (result["payment_child"],result["policy_child"]):
            child_scope=scope | dict(thread_uuid=child)
            self.assertTrue(discussion_posts.read_thread(**child_scope)["posts"])
            self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s",[child]))
        self.assertFalse(freeze(scope))

    def test_second_start_failure_rolls_back_the_first(self):
        signed,scope=initiated(self,clarity=True)
        start=discussion_posts.start_topic
        def interrupted(**kw):
            if kw["title"]=="Payment decision":
                raise RuntimeError("Stop between derivative starts")
            return start(**kw)
        key=uuid4()
        with patch.object(discussion_posts,"start_topic",side_effect=interrupted), self.assertRaises(RuntimeError):
            bundles.divide(**scope,pair=signed["request_uuid"],request_uuid=key)
        from uuid import uuid5
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_discthread WHERE thread_uuid=%s",[uuid5(key,"policy")]))
        self.assertIsNone(bundles.division(scope["thread_uuid"]))

    def test_split_and_direct_open_both_lock_orders(self):
        for split_wins in (True,False):
            signed,scope=initiated(self,clarity=False)
            split=partial(bundles.divide,**scope,pair=signed["request_uuid"],request_uuid=uuid4())
            opening=partial(cq.mark_prepared,**scope,request_uuid=uuid4())
            first,second=(split,opening) if split_wins else (opening,split)
            _,loser=clarity.CQClarityTests.contended_commands(self,first,second)
            with self.assertRaises((cq.CQRefused,policy_proposals.ProposalRefused)):
                loser.result()
            self.assertEqual(bool(bundles.division(scope["thread_uuid"])),split_wins)
            self.assertEqual(bool(freeze(scope)),not split_wins)

    test_split_and_direct_open_both_lock_orders.ISOLATION_FULL_CAPTURE=True
