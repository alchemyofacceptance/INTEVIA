"""The prospective text gets the same law and nomination decision as an actual version."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from core.models import LibraryResourceVersion, OrganismRoleDefinition
from src.intevia.services import bundled_ballots, cq, discussion, policy_proposals
from tests.office_record_support import a1_adopt_policy, a1_definition, record_office
from tests.test_c500_bundle import payment
from tests.test_c500_library_plan import opened
from tests.test_c500_mandates import read_mandate
from tests.test_law_acts import nominate_for_office


def assess(ballot, actor):
    row, = discussion._rows("""SELECT public.c500_law_plan(%s,%s,%s,%s,99000000,
        public.intevia_clock_statement(),public.intevia_clock_statement()) AS plan""",
        [ballot, uuid4(), actor.pk, actor.access_epoch])
    return row["plan"]


def office_payment(case):
    office = {}
    def with_office(owner, founder, ref, words):
        version, binding, act = a1_adopt_policy(owner, founder, ref, words)
        role = record_office(owner, founder, a1_definition(ref, 1))
        office["definition"] = OrganismRoleDefinition.objects.get(role_uuid=role)
        office["fixture"] = SimpleNamespace(actor=founder, ids={
            "lo":owner.pk, "basis":owner.founding_authority_basis_id,
            "membership":owner.memberships.get(identity=founder).pk})
        return version, binding, act
    with patch("tests.test_policy_revision_pages.a1_adopt_policy", side_effect=with_office):
        fields, scope, opening = payment(case)
    return fields, scope, opening, office


class ProspectiveLawTests(TransactionTestCase):
    def test_unpublished_successor_is_assessed_without_writing_it(self):
        fields, ballot, actor = opened(self)
        before = LibraryResourceVersion.objects.count()
        result = assess(ballot, actor)
        self.assertNotIn("reason", result)
        law = result["law"]
        self.assertEqual((law["kind"], law["route"], law["affected_count"]), ("ADOPT", "CQ_GOVERNANCE_CIRCLE", 0))
        self.assertEqual(law["effect"]["version_id"], 99000000)
        self.assertEqual(law["effect"]["predecessor_id"], str(fields["binding"]))
        self.assertEqual(LibraryResourceVersion.objects.count(), before)

    def test_duplicate_markers_refused_by_the_shared_rule(self):
        from tests.test_c500_pair_clarity import initiated
        fields, scope = initiated(self, clarity=False)
        bundled_ballots.edit(**scope, purpose="POLICY", predecessor=fields["request_uuid"],
                             request_uuid=uuid4(), affirm=True, wording="[#a] One\n[#a] Two")
        cq.mark_prepared(**scope, request_uuid=uuid4())
        row, = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation='OPEN_VOTE'",
                                 [scope["thread_uuid"]])
        from core.models import Identity
        actor = Identity.objects.get(credential=fields["credential"])
        self.assertIn("unique clause", assess(row["act_uuid"], actor)["reason"])

    def test_nomination_at_formation_and_later_at_put_forward(self):
        fields, scope, opening, office = office_payment(self)
        nominate_for_office(office["fixture"], office["definition"])
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "Someone is being considered"):
            bundled_ballots.form(payment_opening=opening, **fields)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500bundle WHERE thread_uuid=%s",
                                         [scope["thread_uuid"]]))
        first = LibraryResourceVersion.objects.get(pk=fields["head"])
        unchanged = fields | {"wording": first.content + "\n[#other] A separate matter.", "request_uuid": uuid4()}
        bundled_ballots.form(payment_opening=opening, **unchanged)
        # Same nominee, first a change elsewhere, then a change to the clause actually cited.
        edited = bundled_ballots.edit(**scope, purpose="POLICY", predecessor=unchanged["request_uuid"],
            request_uuid=uuid4(), affirm=True, wording=fields["wording"])
        mandate = read_mandate(scope)
        self.assertEqual(mandate["policy"], str(edited))
        with self.assertRaisesMessage(cq.CQRefused, "Someone is being considered"):
            cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening, attachment=mandate)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'",
                                         [scope["thread_uuid"]]))

    def test_future_and_stored_version_have_the_same_affected_citations(self):
        from src.intevia.services import library_policy
        fields, _, _, office = office_payment(self)
        nominated = nominate_for_office(office["fixture"], office["definition"])
        first = LibraryResourceVersion.objects.select_related("resource").get(pk=fields["head"])
        actor = office["fixture"].actor
        stored = library_policy.draft_policy(credential=actor.credential, organism_uuid=fields["organism_uuid"],
            resource_reference=first.resource.resource_id, content=fields["wording"],
            authors=[actor.identity_id], request_uuid=uuid4(), predecessor_version_id=first.pk)
        row, = discussion._rows("""SELECT public.c500_pending_words(b.binding_uuid,%s,t.cut,t.cut) AS preview,
            public.l_pending(b.organism_id,false,b.version_id,%s,b.law_class,b.law_class,
               b.consequence_class,b.consequence_class,t.cut,t.cut,b.binding_uuid) AS stored
            FROM public.core_organismlawbinding b CROSS JOIN LATERAL
               (SELECT public.intevia_clock_statement() AS cut) t WHERE b.binding_uuid=%s""",
            [stored.content, stored.pk, fields["binding"]])
        self.assertEqual(row["preview"], row["stored"])
        self.assertEqual(row["preview"]["nominations"], [str(nominated)])
        self.assertEqual(row["preview"]["citations"][0]["effect"], "CHANGED")
        self.assertEqual(row["preview"]["citations"][0]["new_version"], stored.version_number)
