"""Prove the direct office history addresses against their original lineage records."""
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import models
from src.intevia.services import circle_commands, discussion, discussion_posts, ilc_sources
from src.intevia.services.organism_authority import authority_target_fingerprint
from tests import test_c1b_departure as departure
from tests import test_c500_film_record as film
from tests import test_discussion_office_links as office_links
from tests.office_record_support import a1_adopt_policy, approved_office
from tests.test_c500_joint_settlement import approvals
from tests.test_office_record_services import set_choice
from tests.test_uc2_pages import FIXTURE_HASHERS


def read_source(owner, reader, office, kind, key):
    address = ilc_sources.OfficeSourceAddress(owner.organism_id, office, kind, key)
    return ilc_sources.resolve_office_source(credential=reader.credential, address=address)


def adoption_event(owner, binding):
    return models.LivingOrganismEvent.objects.get(
        pk=discussion._rows(
            "SELECT adoption_event_id FROM public.core_organismlawbinding WHERE organism_id=%s AND binding_uuid=%s",
            [owner.pk, binding],
        )[0]["adoption_event_id"]
    )


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class OfficeSourceTests(TransactionTestCase):
    def test_original_adoption(self):
        """I01. A successor leaves the cited binding's original adoption resolvable."""
        owner, reader, office, _, first, binding = approved_office(board_seats=0)
        original = adoption_event(owner, binding)
        _, _, later = a1_adopt_policy(owner, reader, first.resource.resource_id, "[#approval] A new rule.",
                                      prior_version=first, prior_binding=binding)
        self.assertEqual(later.status, "ADOPT",
                         f"Installing the successor for I01 should adopt it; got {later.status!r}.")
        row = read_source(owner, reader, office, "law_adoption", original.event_uuid)
        actual = row and (row["event_uuid"], row["lineage_reference"])
        expected = (original.event_uuid, original.lineage_reference)
        self.assertEqual(actual, expected, f"Reopening v1 after v2 should resolve {expected!r}; got {actual!r}.")

    def test_vote_not_implementation(self):
        """I02/F12. A joint vote's decision address resolves its SETTLE even when its binding shares the key."""
        fixture = film.FilmRecordTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        child, = approvals(fixture.journey)
        result = child["result"]
        implementation = child["implementation"]
        self.assertEqual((child["binding_id"], result != implementation), (result, True),
                         f"The joint fixture needs a shared binding/result and distinct implementation; got "
                         f"{child['binding_id']}, {result}, {implementation}.")
        owner = models.LivingOrganism.objects.get(organism_id=fixture.org)
        resolved = read_source(owner, fixture.rowan, fixture.office, "decision", result)
        adoption = read_source(owner, fixture.rowan, fixture.office, "law_adoption", implementation)
        actual = (resolved and resolved["event_uuid"], adoption and adoption["event_uuid"])
        expected = (result, implementation)
        self.assertEqual(actual, expected, f"Opening the joint decision and adoption should give SETTLE "
                         f"and IMPLEMENT respectively, {expected!r}; got {actual!r}.")

    def test_topic_opening(self):
        """I03. Editing an office-linked Topic leaves the original opening as its history source."""
        owner, reader, office, _, _, _ = approved_office(board_seats=0)
        circle = circle_commands.form(credential=reader.credential, organism_uuid=owner.organism_id,
                                      circle_uuid=uuid4(), kind="GENERIC", purpose="Office history", request_uuid=uuid4())
        category = office_links.discussion_category(owner, reader, circle.circle_uuid)
        request = office_links.public_start_args(owner, reader, circle, category)
        opening = discussion_posts.start_topic(**request, office_definition_uuid=office)
        scope = {name: request[name] for name in ("credential", "organism_uuid", "circle_uuid", "category_uuid",
                                                  "thread_uuid", "post_uuid")}
        edit = discussion_posts.edit_post(**scope, request_uuid=uuid4(), predecessor=opening["version"],
                                          markdown="Revised question about this office.")
        row = read_source(owner, reader, office, "topic", opening["act"])
        actual = row and row["event_uuid"]
        self.assertEqual(actual, opening["act"], f"Opening history after edit {edit['act']} should resolve "
                         f"the original opening {opening['act']}; got {actual}.")

    def test_setting_version(self):
        """I04. Opening an older setting change reads the value recorded by that change."""
        owner, reader, office, _, _, _ = approved_office(board_seats=0)
        first, second = uuid4(), uuid4()
        set_choice(owner, reader, False, key=first)
        set_choice(owner, reader, True, prior=first, key=second)
        row = read_source(owner, reader, office, "setting_change", first)
        actual = row and (row["event_uuid"], row["enabled"])
        expected = (first, False)
        self.assertEqual(actual, expected, f"Opening the Off act after On should give {expected}; got {actual}.")

    def test_two_producer_routes(self):
        """I05. Owner-qualified event reads preserve the two landed reference recipes."""
        setup = departure.DepartureTests()
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        fx = setup.fx
        assignment = models.ContextualRoleAssignment.objects.get(membership=fx.founder_member,
                                                                  role_definition__code="COORDINATOR")
        fx._run(lambda: fx.roles.transition_assignment(fx._transition_command(assignment, "END", fx.actor)),
                "End the sole Coordinator appointment to trigger the continuity window")
        fx._run(lambda: setup.service.leave_organism(setup.command(fx.founder_member)),
                "End the final membership to append the dissolution by the Python command")
        events = models.LivingOrganismEvent.objects.filter(living_organism=fx.organism)
        triggered = events.get(action="WITHOUT_COORDINATOR")
        commanded = events.get(action="DISSOLVE")
        expected = [
            "s015l1:" + sha256(f"{triggered.event_uuid}:{triggered.payload_fingerprint}".encode()).hexdigest(),
            "s015l1:" + authority_target_fingerprint({"event": str(commanded.event_uuid),
                                                     "request": commanded.payload_fingerprint}),
        ]
        actual = [ilc_sources._stored_reference(fx.organism.pk, e.event_uuid) for e in (triggered, commanded)]
        self.assertEqual(actual, expected, f"Reading both C1-16 producers on one chain should preserve "
                         f"{expected!r}; got {actual!r}.")

    def test_owner_is_part_of_lookup(self):
        """I06. A genuine adoption address from another office cannot release an entry here."""
        owner, reader, office, _, _, first = approved_office(board_seats=0)
        second_basis = office_links.office_basis(owner, reader)
        other = office_links.record_office(owner, reader, replace(second_basis, code="SECRETARY"))
        event = adoption_event(owner, first)
        admitted = read_source(owner, reader, office, "law_adoption", event.event_uuid)
        self.assertIsNotNone(admitted, f"Opening the Treasurer's own adopted basis should resolve; got {admitted!r}.")
        actual = read_source(owner, reader, other, "law_adoption", event.event_uuid)
        self.assertIsNone(actual, f"Opening the Treasurer's record under the Secretary's different basis "
                          f"should release nothing; got {actual!r}.")
