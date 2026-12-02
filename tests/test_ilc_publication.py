"""Exercise the exact publication, adoption and vote behind an office history entry."""
from dataclasses import replace
from datetime import timezone
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import cq, discussion, ilc_sources, library_laws, library_policy, policy_provenance
from core.models import Circle
from tests.ilc_entry_support import joint_office
from tests.office_record_support import a1_adopt_policy, approved_office
from tests.test_c500_office_policy_history import successor
from tests.test_c500_policy_settlement import ready, settle
from tests.test_discussion_office_links import record_office
from tests.test_f0_ui import Markup
from tests.test_ilc_entry import entry_url
from tests.test_ilc_sources import read_source
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def native(version):
    fact, = discussion._rows("""
        SELECT f.fact_uuid, f.transition_id, f.effective_at, f.recorded_at
          FROM public.core_libpublicationfact f
         WHERE f.version_id=%s AND f.kind='PUBLICATION'
    """, [version])
    return fact


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class PublicationEntryTests(TransactionTestCase):
    def test_policy_only_publication(self):
        """P1. The real Policy-only result exposes its exact publication and authority, independently of a payment."""
        _, scope, last = ready(self)
        cq.answer(**last)
        receipt, = settle(scope)
        org, reader = scope["organism_uuid"], scope["credential"]
        law, _ = library_laws.our_law_version(credential=reader, organism_uuid=org, binding=receipt["act_uuid"], version_number=2)
        publication = policy_provenance.board_publication(reader, org, law)
        actual = publication and (publication["fact"], publication["transition"], publication["result_address"][-1], publication["authority"])
        fact = native(law["version"])
        expected = (fact["fact_uuid"], fact["transition_id"], receipt["act_uuid"], "Board vote")
        self.assertEqual(actual, expected, f"Reading the carried Policy-only publication should release {expected}; got {actual}.")

    def test_historical_fact_and_transition(self):
        """I13. A later publication leaves the original entry bound to its own version, fact and transition."""
        org, person, office, _, first, binding = approved_office(board_seats=0)
        a1_adopt_policy(org, person, first.resource.resource_id, "[#approval] Replacement.",
                        prior_version=first, prior_binding=binding)
        original = native(first.pk)
        evidence = read_source(org, person, office, "publication", original["fact_uuid"])
        record = evidence and evidence.get("publication")
        actual = record and (record["version"], record["fact"], record["transition"])
        expected = (1, original["fact_uuid"], original["transition_id"])
        self.assertEqual(actual, expected, f"Reading the original after succession should return {expected}; got {actual}.")

    def test_result_permission_refused_as_publication(self):
        """F1. Only the publication fact releases PUBLICATION; the genuine same-version RELEASE key gets the private 404."""
        owner, reader, office, child = joint_office(self)
        result = child["result"]
        fact = native(child["adopted_version"])["fact_uuid"]
        grant = library_policy.policy_act_record(credential=reader.credential, organism_uuid=owner.organism_id,
                                                 act_uuid=result)
        client = signed_in(reader)
        good = client.get(entry_url(owner, office, "publication", fact))
        alias = client.get(entry_url(owner, office, "publication", result))
        unknown = client.get(entry_url(owner, office, "publication", uuid4()))
        actual = (grant["operation"], grant["version_id"], good.status_code, (good.context["entry"] if good.status_code == 200 else {}).get("operation"),
                  alias.status_code, alias.content == unknown.content)
        expected = ("RELEASE", child["adopted_version"], 200, "PUBLICATION", 404, True)
        self.assertEqual(actual, expected, f"Opening a publication with its own or its release key should give {expected}; got {actual}.")

    def test_two_act_addresses_share_one_vote(self):
        """I15. The signed provision link resolves to its publication fact. Distinct publication and adoption entries link to one vote."""
        owner, reader, office, child = joint_office(self)
        page = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        fact = native(child["adopted_version"])["fact_uuid"]
        addresses = [(address.kind, address.key, row["result_address"][-1])
                     for row in page.context["record"]["history"]
                     if row["kind"] in ("law_adoption", "publication") and row.get("result_address")
                     if (address := ilc_sources.address_for_row(owner.organism_id, office, row))]
        expected_url = entry_url(owner, office, "publication", fact)
        links = [urlsplit(link["attrs"]["href"]).path for link in Markup(page.content.decode()).select("a")
                 if link["text"].strip() == "View publication act"]
        self.assertIn(expected_url, links, f"Opening the joint office should link to its publication fact at {expected_url}; got {links}.")
        expected = [("publication", fact, child["result"]), ("law_adoption", child["implementation"], child["result"])]
        self.assertCountEqual(addresses, expected, f"Following the two acts of the joint vote should give {expected}; got {addresses}.")

    def test_coordinator_has_no_vote(self):
        """I16. The direct Coordinator publication shows its authority and both native times, without a vote or implementation."""
        owner, reader, office, _, version, _ = approved_office(board_seats=0)
        fact = native(version.pk)
        page = signed_in(reader).get(entry_url(owner, office, "publication", fact["fact_uuid"]))
        entry = page.context["entry"] if page.status_code == 200 else {}
        actual = (page.status_code, entry.get("authority"), entry.get("effective_at"), entry.get("recorded_at"),
                  b"View vote result" in page.content, b"Implementation details" in page.content)
        expected = (200, "Organisation Coordinator decision", fact["effective_at"], fact["recorded_at"], False, False)
        self.assertEqual(actual, expected, f"Reading a legacy publication without a chain event should give {expected}; got {actual}.")

    def test_coordinator_subject_on_timeline_and_provision(self):
        """F6. The office timeline and publication line name the organisation for a direct Coordinator publication."""
        owner, reader, office, _, _, _ = approved_office(board_seats=0)
        page = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        actual = tuple(words in page.content for words in (
            b"The organisation published version 1 of the Policy.", b"The organisation published version 1 on",
            b"The Board published version 1"))
        self.assertEqual(actual, (True, True, False), f"Opening both legacy publication summaries should name the organisation in each; got {actual}.")

    def test_open_real_publication(self):
        """P7. The typed HTTP address opens a real joint publication with its separately admitted vote and implementation."""
        owner, reader, office, child = joint_office(self)
        fact = native(child["adopted_version"])["fact_uuid"]
        response = signed_in(reader).get(entry_url(owner, office, "publication", fact))
        entry = response.context["entry"] if response.status_code == 200 else {}
        actual = (response.status_code, entry.get("kind"), entry.get("sentence"),
                  (entry.get("result_address") or (None,))[-1], b"Implementation details" in response.content)
        expected = (200, "Policy publication recorded", "The Board published version 2 of the Policy cited for this office.",
                    child["result"], True)
        self.assertEqual(actual, expected, f"Opening the native joint publication through its route should give {expected}; got {actual}.")

    def test_only_the_kind_when_both_destinations_are_withheld(self):
        """P7. Withholding the current version destination of an admitted direct publication releases only its kind."""
        owner, reader, office, _, version, _ = approved_office(board_seats=0)
        fact = native(version.pk)["fact_uuid"]
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            page = signed_in(reader).get(entry_url(owner, office, "publication", fact))
        actual = (page.status_code, page.context["entry"] if page.status_code == 200 else None, b"<time" in page.content)
        expected = (200, {"state": "known", "kind": "Policy publication"}, False)
        self.assertEqual(actual, expected, f"Opening a known publication with both onward grants withheld should give {expected}; got {actual}.")

    def test_publication_timeline_keeps_exact_law(self):
        """P8. The joint publication fact has one exact version link, both when current and when a third version supersedes it."""
        owner, reader, office, child = joint_office(self)
        page = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        fact = native(child["adopted_version"])["fact_uuid"]
        actual = [row.get("law_address") for row in page.context["record"]["history"]
                  if row["kind"] == "publication" and row["ilc_link"] == fact]
        expected = [(owner.organism_id, child["binding_id"], 2)]
        self.assertEqual(actual, expected, f"Following the joint publication timeline row should yield one exact law {expected}; got {actual}.")

        board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        signed = dict(credential=reader.credential, organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid,
                      origin_kind="POLICY", author_ids=[reader.pk], affirm=True)
        successor(self, signed, {"binding": child["binding_id"], "version": child["adopted_version"]})
        later = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        history = later.context["record"]["history"]
        provisions = later.context["record"]["provisions"]
        visible = {p["version"] for p in provisions if p["relationship"] == "OFFICE_BASIS"}
        intermediate = [row.get("law_address") for row in history
                        if row["kind"] == "publication" and row["ilc_link"] == fact]
        self.assertEqual((visible, intermediate), ({1, 3}, expected),
                         f"After v3, the v1/v3 provisions and v2 fact must retain the intermediate address; got {visible}, {intermediate}.")

    def test_appointing_authority_publication_version(self):
        """F2. An appointing-authority publication links its fact to the exact admitted version and withholds a refused destination."""
        owner, reader, _, definition, _, _ = approved_office(board_seats=0)
        resource = "appointing-" + uuid4().hex
        version, binding, _ = a1_adopt_policy(owner, reader, resource, "[#appoint] The Treasurer appoints the Archivist.")
        authority = replace(definition.provisions[0], relationship="APPOINTING_AUTHORITY",
                            provision_reference=f"law-ref:{resource}#appoint")
        charter = replace(definition, code="ARCHIVIST", appointing_authority="NAMED_BODY",
                          appointing_body_reference="office:TREASURER", provisions=(*definition.provisions, authority))
        office = record_office(owner, reader, charter)
        fact = native(version.pk)["fact_uuid"]
        client = signed_in(reader)
        url = reverse("office_page", args=(owner.organism_id, office))
        for admitted in (True, False):
            with self.subTest(admitted=admitted):
                if admitted:
                    response = client.get(url)
                else:
                    with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
                        response = client.get(url)
                record = response.context["record"]
                destinations = [row.get("law_address") for row in record["history"]
                                if row["kind"] == "publication" and row["ilc_link"] == fact]
                expected = [(owner.organism_id, binding, version.version_number)] if admitted else [None]
                markup = Markup(response.content.decode())
                history, = markup.select("section", **{"aria-labelledby": "office-history"})
                links = [urlsplit(a["attrs"]["href"]).path for a in markup.select("a", within=history)
                         if a["text"].strip() == f"version {version.version_number} of the Policy"]
                target = reverse("organisation_law_version", args=(owner.organism_id, binding, version.version_number))
                # HG captures H and I of 2 Dec 2026: a law with one version takes no version link in the path
                # where a provision card on the same page already shows that version's words.
                shown = any(p.get("binding") == binding and p.get("version") == version.version_number
                            for p in record["provisions"])
                linked = admitted and not (version.version_number == 1 and shown)
                self.assertEqual((destinations, target in links), (expected, linked),
                                 f"The appointing-authority fact should expose {expected} and its admitted history link.")

    def test_fact_operation_is_required(self):
        """F4. A native grant with the correct fact and version but a different operation cannot admit the publication."""
        owner, reader, _, _, version, binding = approved_office(board_seats=0)
        org = owner.organism_id
        law, _ = library_laws.our_law_version(credential=reader.credential, organism_uuid=org,
                                              binding=binding, version_number=version.version_number)
        real_read = library_policy.policy_act_record
        with patch.object(library_policy, "policy_act_record",
                          side_effect=lambda **args: {**real_read(**args), "operation": "RELEASE"}):
            actual = policy_provenance.admitted_publication(reader.credential, org, law)
        self.assertIsNone(actual, "A RELEASE operation must withhold the publication even when both identifiers match.")

    def test_coordinator_sentence_on_policy_version(self):
        """F7. The Policy version page names the organisation and dates its Coordinator publication from the exact fact."""
        owner, reader, _, _, version, binding = approved_office(board_seats=0)
        url = reverse("organisation_law_version", args=(owner.organism_id, binding, version.version_number))
        response = signed_in(reader).get(url)
        at = native(version.pk)["effective_at"].astimezone(timezone.utc)
        expected = f"The organisation published version {version.version_number} on {at.day} {at:%B %Y, %H:%M} UTC."
        paragraphs = [p["text"].strip() for p in Markup(response.content.decode()).select("p")]
        self.assertIn(expected, paragraphs, f"The Policy page must show its Coordinator publication sentence: {expected}")
