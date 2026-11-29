"""The planned successor retains the two distinct acts of signing and entering."""
from hashlib import sha256
import json
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase

from core.models import LibraryResourceVersion
from src.intevia.services import bundled_ballots, cq, discussion, independent_suggestions, policy_proposals
from tests.test_c500_independent import detail, parts
from tests.test_c500_mandates import read_mandate
from tests.test_c500_pair_clarity import initiated
from tests.test_c500_signature import reviewed


def plan(thread, mandate):
    row, = discussion._rows("SELECT public.c500_claim_plan(%s,%s::jsonb) AS plan", [thread, json.dumps(mandate)])
    return row["plan"]


class MaterialiserTests(TransactionTestCase):
    def test_held_and_carried_sources_are_distinct_and_result_only(self):
        fields = reviewed(self)
        thread = policy_proposals.start_revision(**fields, title="Repair policy")
        scope = {k: fields[k] for k in ("credential","organism_uuid","circle_uuid")} | {"thread_uuid":thread}
        mandate = read_mandate(scope)
        proof = plan(thread, mandate)
        self.assertEqual([c["kind"] for c in proof["claims"]], ["CARRIED", "HELD"])
        held = proof["claims"][1]
        self.assertEqual(held["signature"], str(fields["request_uuid"]))
        self.assertEqual((held["author"], held["roster"]), (fields["author_ids"][0], fields["author_ids"]))
        self.assertEqual(held["hash"], sha256(fields["wording"].encode()).hexdigest())
        self.assertIsNone(plan(thread, mandate | {"policy_hash":"0"*64}))
        self.assertIsNone(plan(uuid4(), mandate))
        proposed = uuid4()
        args = [proposed, thread, json.dumps(mandate)]
        def identity():
            row, = discussion._rows("SELECT public.c500_successor_identity(%s,%s,%s::jsonb) AS identity", args)
            return row["identity"]
        expected = identity()
        self.assertEqual(identity(), expected)
        self.assertEqual((expected["successor"], expected["predecessor"], expected["ordinal"]),
                         (str(proposed), fields["head"], 2))
        predecessor = LibraryResourceVersion.objects.get(pk=fields["head"])
        count = LibraryResourceVersion.objects.filter(resource=predecessor.resource).count()
        with self.assertRaisesMessage(IntegrityError, "CQ_ATTACHMENT"), transaction.atomic():
            discussion._rows("SELECT public.c500_materialise_claims(%s)", [fields["head"]])
        with self.assertRaisesMessage(IntegrityError, "CQ_ATTACHMENT"), transaction.atomic():
            discussion._rows("""INSERT INTO public.core_libauthorclaim
                (claim_uuid,version_id,author_id,actor_id,actor_epoch,declaration,received_at,held_proof)
                SELECT %s,m.version_id,%s,m.actor_id,m.actor_epoch,%s,m.received_at,%s::jsonb
                FROM public.core_libpolicyversion m WHERE m.version_id=%s""",
                [uuid4(),held["author"],held["declaration"],json.dumps(held),fields["head"]])
        now, = discussion._rows("SELECT public.intevia_clock_statement() AS cut")
        wrong, = discussion._rows("SELECT public.c500_result_source(%s,%s,%s,%s,%s,%s) AS source",
                                  [proof["organism"], held["author"], fields["head"], proposed, now["cut"], now["cut"]])
        self.assertIsNone(wrong["source"])
        self.assertEqual(LibraryResourceVersion.objects.filter(resource=predecessor.resource).count(), count)

    def test_ballot_binds_the_edited_policy_signature(self):
        fields, scope = initiated(self, clarity=False)
        first = read_mandate(scope)
        wording = "[#approval] The Board decides repairs at its meeting."
        edited = bundled_ballots.edit(**scope, purpose="POLICY", predecessor=fields["request_uuid"],
                                      request_uuid=uuid4(), wording=wording, affirm=True)
        cq.mark_prepared(**scope, request_uuid=uuid4())
        row, = discussion._rows("""SELECT public.c500_ballot_instrument(act_uuid) AS instrument
                                 FROM public.core_cqact WHERE thread_uuid=%s AND operation='OPEN_VOTE'""",
                                [scope["thread_uuid"]])
        proof = plan(scope["thread_uuid"], row["instrument"])
        self.assertEqual(proof["wording"], wording)
        self.assertEqual(proof["claims"][-1]["signature"], str(edited))
        self.assertNotEqual(proof["hash"], plan(scope["thread_uuid"], first)["hash"])

    def test_changed_divided_copy_retains_the_actual_signers(self):
        writer, proposer, scope, split = parts(self, put_parent_forward=True)
        child = scope | {"thread_uuid":split["policy_child"], "credential":proposer.credential}
        original = detail(child)
        copied = independent_suggestions.suggest(**child, version=original["version"], request_uuid=uuid4(),
            changed_words="[#approval] The Board approves a revised repair.", affirm=True)
        proof = plan(copied, read_mandate(child | {"thread_uuid":copied}))
        signed = {c["author"]:c for c in proof["claims"] if c["kind"]=="HELD"}
        self.assertEqual(set(signed), {writer.pk, proposer.pk})
        self.assertEqual(signed[writer.pk]["signature"], str(original["version"]))
        self.assertEqual(signed[proposer.pk]["hash"], proof["hash"])
        self.assertNotEqual(signed[writer.pk]["hash"], signed[proposer.pk]["hash"])
