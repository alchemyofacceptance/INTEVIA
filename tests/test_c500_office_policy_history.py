"""Follow admitted adoption records across an office Policy's succession."""
from uuid import uuid4

from django.test import TransactionTestCase
from django.urls import resolve
from unittest.mock import patch

from core.models import Identity
from src.intevia.services import cq, cq_reads, discussion, library_laws, office_policy_history, policy_proposals
from tests.test_c500_joint_settlement import joint_ready, settlement_trial
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import ready, settle
from tests import test_uc2_law_pages as law_pages


def citation(law):
    return dict(relationship="OFFICE_BASIS", class_name="POLICY", binding=law["binding"],
                adoption_record=law["act"], library_reference=law["library_reference"], locator="approval")


def successor(case, signed, basis):
    revision = signed | dict(request_uuid=uuid4(), binding=basis["binding"], head=basis["version"],
                             text_basis=basis["version"], wording="[#approval] Record a third version.")
    topic = policy_proposals.start_revision(title="Review revised duties", **revision)
    scope = {key: signed[key] for key in ("credential", "organism_uuid", "circle_uuid")}
    scope["thread_uuid"] = topic
    opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [topic])
    cq.put_forward(**scope, version_uuid=opening["version_uuid"], request_uuid=uuid4(), attachment=read_mandate(scope))
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**scope)["ballot"]
    for person in discussion._rows("SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement())", [ballot]):
        cq.answer(**(scope | dict(credential=Identity.objects.get(pk=person["person"]).credential)),
                  choice="QUALIFIED", request_uuid=uuid4(), ballot_uuid=ballot)
    result, = settle(scope)
    return result["act_uuid"]


class OfficePolicyHistoryTests(TransactionTestCase):
    def test_later_successor_retains_each_vote_and_its_exact_law(self):
        signed, scope, last = ready(self)
        org, reader = scope["organism_uuid"], scope["credential"]
        read = dict(credential=reader, organism_uuid=org)
        first, _ = library_laws.our_law_version(**read, binding=signed["binding"], version_number=1)
        with settlement_trial():
            cq.answer(**last)
            second_result, = settle(scope)
            second, _ = library_laws.our_law_version(**read, binding=second_result["act_uuid"], version_number=2)
            third = successor(self, signed, second)
        rows = office_policy_history.cited_policy_records(reader, org, citation(first), board_name_allowed=True)
        actual = [(r["binding"], r["version_number"], r["adoption"].get("result_address", (None,))[-1]) for r in rows]
        self.assertEqual(actual, [(third, 3, third), (second["binding"], 2, second["binding"]), (first["binding"], 1, None)],
                         f"Reading the office after v3 must preserve each vote and the Coordinator's v1; got {actual!r}.")
        wrong = citation(first) | {"adoption_record": second["act"]}
        mismatched = office_policy_history.cited_policy_records(reader, org, wrong, board_name_allowed=True)
        self.assertEqual(mismatched, [], f"Pairing v1 with v2's adoption act must yield no record; got {mismatched!r}.")
        facts = rows[1]["adoption"]
        self.assertTrue(facts["body"].startswith("Board of Trustees") and len(facts.get("contributors", [])) == 1,
                        f"Reading v2 should give its Board and one credited writer; got {facts!r}.")
        self.assertNotIn("enterer", facts, f"Reading as the author must withhold the other member who entered v2; got {facts!r}.")
        self.assertEqual(rows[-1]["adoption"]["route"], "Organisation Coordinator decision",
                         f"Reading v1 after both Board votes must keep its original Coordinator route; got {rows[-1]!r}.")

    def test_joint_vote_has_one_historical_binding_and_recognises_own_entry(self):
        signed, scope, last, _, _ = joint_ready(self)
        org = scope["organism_uuid"]
        with settlement_trial():
            cq.answer(**last)
        result, = settle(scope)
        reader = last["credential"]
        law, _ = library_laws.our_law_version(credential=reader, organism_uuid=org, binding=result["act_uuid"], version_number=2)
        row, = office_policy_history.cited_policy_records(reader, org, citation(law), board_name_allowed=True)
        actual = (row["adoption"].get("result_address"), row["adoption"].get("enterer"))
        expected = ((org, scope["circle_uuid"], scope["thread_uuid"], result["act_uuid"]), "You")
        with patch("src.intevia.services.library_policy.policy_act_record", side_effect=discussion.DiscussionUnavailable):
            withheld, = office_policy_history.cited_policy_records(reader, org, citation(law), board_name_allowed=True)
        names = set(withheld["adoption"]) & {"contributors", "enterer"}
        self.assertEqual(names, set(), f"Reading a joint adoption without its publication grant must withhold names; got {names!r}.")
        self.assertEqual(actual, expected, f"Opening the joint adoption as its enterer should release {expected!r}; got {actual!r}.")

    def test_pin_only_reader_keeps_legacy_board_route_without_private_people(self):
        fixture = law_pages.AdoptionBodyPageTests()
        owner, reader, _, url, name = fixture.board_adoption(exact_pin=True)
        scope = resolve(url).kwargs
        law, _ = library_laws.our_law_version(credential=reader.credential, organism_uuid=owner.organism_id,
                                              binding=scope["binding"], version_number=2)
        row, = office_policy_history.cited_policy_records(reader.credential, owner.organism_id, citation(law),
                                                          board_name_allowed=False)
        facts = row["adoption"]
        actual = (facts["body"], facts["route"], set(facts) & {"contributors", "enterer", "result_address"})
        self.assertEqual(actual, (name, "Board vote", set()),
                         f"Reading a legacy vote with only the office pin must give the organisation and route; got {actual!r}.")

    def test_inherited_attribution_does_not_supply_a_vote(self):
        """An inherited provision supplies the issuer and local force dates. Passing that actual restricted shape to the Policy-history projection must never produce a vote or issuer details."""
        from src.intevia.services import office_record
        from tests.ilc_entry_support import inherited_office

        owner, reader, office, _, law = inherited_office()
        actual = office_record.office_record(credential=reader.credential, organism_uuid=owner.organism_id,
                                             office_definition_uuid=office, include_adoption=True)
        provision, = [p for p in actual["provisions"] if p["binding"] == law["binding"]]
        facts = provision["adoption"]
        self.assertEqual(facts, {"body": "Inherited from INTEVIA", "in_force_from": law["in_force_from"],
                                 "end_at": None})
        self.assertEqual(office_policy_history.cited_policy_records(reader.credential, owner.organism_id,
                         provision, board_name_allowed=True), [])
        origin = dict(provision, class_name="POLICY", status="cited_and_in_force")
        page = dict(office={"board_full_name": "Board"}, provisions=[origin], decisions=[], history=[])
        record = dict(binding=law["binding"], version_number=law["version_number"], act=law["act"],
                      at=law["in_force_from"], adoption=facts, publication=None)
        with patch.object(office_policy_history, "cited_policy_records", return_value=[record]):
            office_policy_history.attach_to_office(reader.credential, owner.organism_id, page, owner_id=owner.pk)
        row, = page["history"]
        self.assertEqual((row["kind"], row["attribution"], row["result_address"], page["decisions"]),
                         ("law_adoption", facts, None, []))
