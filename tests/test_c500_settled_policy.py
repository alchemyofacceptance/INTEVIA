"""Recorded outcomes and the independently granted historical Policy destination."""
from datetime import datetime, timezone
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings

from src.intevia.services import cq, library_laws, settled_policy
from tests import test_c500_independent as divided
from tests.test_c500_joint_settlement import joint_ready, settlement_trial
from tests.test_c500_policy_settlement import ready, settle
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class SettledPolicyTests(TransactionTestCase):
    def test_joint_approval_replays_the_edited_words_and_exact_adoption(self):
        _, scope, last, _, _ = joint_ready(self, edited=True)
        with settlement_trial():
            cq.answer(**last)
            cq.answer(**last)
        result, = settle(scope)
        record = settled_policy.read(**scope, result_uuid=result["act_uuid"])
        self.assertEqual((record["kind"], record["law"]["binding"], record["law"]["number"]),
                         ("BUNDLED_BALLOT", result["act_uuid"], 2),
                         f"Opening the replayed joint result must release its exact adopted version 2; got {record!r}.")
        self.assertEqual(record.get("payment"), "Approve £94 for the repair.\nKeep both quotations.",
                         f"Reading the joint result should give the edited words on its approval; got {record!r}.")
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            withheld = settled_policy.read(**scope, result_uuid=result["act_uuid"])
        self.assertIsNone(withheld["law"], f"Withholding the law grant must remove its entire link; got {withheld!r}.")

    def test_policy_only_has_no_payment_or_approval_destination(self):
        _, scope, last = ready(self)
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        record = settled_policy.read(**scope, result_uuid=result["act_uuid"])
        self.assertEqual(set(record), {"applied", "kind", "law"},
                         f"Reading a Policy-only adoption must release law facts without a payment or approval link; got {record!r}.")
        self.assertEqual((record["kind"], record["law"]["binding"]), ("PUBLISH_AND_ADOPT_POLICY", result["act_uuid"]),
                         f"Reading the Policy-only result should identify the binding it adopted; got {record!r}.")

    def test_divided_payment_reads_the_qualified_words_and_law_at_its_own_cut(self):
        author, _, scope, parts = divided.parts(self, put_parent_forward=False)
        thread = parts["payment_child"]
        case = divided.IndependentPaymentResultTests()
        case.check_payment_result(scope, parts, thread, author, author)
        child = scope | {"thread_uuid": thread, "credential": author.credential}
        result, = settle(child)
        record = settled_policy.read(**child, result_uuid=result["act_uuid"])
        words = divided.detail(child)["wording"]
        self.assertEqual((record["kind"], record["payment"], record["law"]["number"]),
                         ("INDEPENDENT_PAYMENT", words, 1),
                         f"Opening the separate payment must give its own words and then-effective version 1; got {record!r}.")
        before = datetime(1900, 1, 1, tzinfo=timezone.utc)
        evidence = settled_policy._split_basis(thread, before, before)
        self.assertIsNone(evidence, f"Reading before the first adoption must yield no historical authority; got {evidence!r}.")
