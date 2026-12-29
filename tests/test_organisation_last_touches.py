"""Direction 283: a Circle's name only where the reader may see that Circle, You after a membership ends, an organisation that is
not born, and a suspended person's office and seat."""

from html import unescape
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, organisation_people as pages
from src.intevia.services import member_navigation
from src.intevia.services import organism_formation_service as formation
from tests import s015_0021_support as support
from tests.cq_authority_support import appoint_board_chairs, seat_trustee
from tests.test_circle_people import rename
from tests.test_law_acts import ordinary_birth
from tests.test_organisation_people import PeopleFixture
from tests.test_uc1_office_page import signed_in

# The list says a Circle's full name, the tab "Circles" its short label.
NAMED = "Quiet[ -]Matters"


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhoIsNamedTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()
        self.ada, self.pru = self.newcomer("Ada Vale"), self.newcomer("Pru Dale")
        self.join(self.ada)
        self.join(self.pru)
        self.circle(self.ada, "Quiet Matters")

    def reads(self, client, route, *more):
        page = client.get(self.at(route, *more))
        self.assertEqual(page.status_code, 200, route)
        return unescape(page.content.decode())

    def test_a_reader_who_is_not_active_reads_the_organisation_coordinator_alone(self):
        for state, person in (("PROBATIONARY", self.pru), ("RESTRICTED", self.newcomer("Rae Holt")), ("SUSPENDED", self.newcomer("Sol Finch"))):
            if person != self.pru:
                self.join(person)
            self.state(person, state)
            with self.subTest(state=state):
                page = signed_in(person).get(self.at("organisation_people"))
                self.assertNotRegex(page.content.decode(), NAMED)
                self.assertNotContains(page, "Circle Coordinator")
                self.assertNotContains(page, "Ada Vale")
                self.assertFalse(page.context["present"]["rows"])
                self.assertTrue(page.context["coordinators"])
                self.assertEqual({office for row in page.context["coordinators"] for office in row["offices"]},
                                 {"Organisation Coordinator"})

    def test_a_coordinator_of_both_is_named_to_probation_with_the_one_office(self):
        self.circle_of(self.founder, "Inner Table")
        self.assertIn("Circle Coordinator, Inner Table", self.reads(self.office, "organisation_people"))
        self.state(self.pru, "PROBATIONARY")
        self.assertNotIn("Inner Table", self.reads(signed_in(self.pru), "organisation_people"))

    def test_an_active_member_reads_a_circle_on_the_list_as_on_the_tab(self):
        client = signed_in(self.pru)
        for route in ("organisation_circles", "organisation_people"):
            self.assertRegex(self.reads(client, route), NAMED)

    def test_a_circle_hidden_from_a_reader_leaves_the_list_and_every_path_with_it(self):
        """INTEVIA has no private Circle yet. When the one answer leaves a Circle out, the list and the paths follow."""
        real, hidden = member_navigation._visible_births, models.Circle.objects.get(parent_organism=self.lo, kind="GENERIC").pk

        def without(*args):
            births, reachable = real(*args)
            return births.exclude(circle_id=hidden), reachable

        membership = self.membership(self.ada).membership_uuid
        self.assertIn("Quiet Matters", self.reads(self.office, "organisation_member", membership))
        with patch.object(member_navigation, "_visible_births", side_effect=without):
            for client in (signed_in(self.pru), self.office):
                for route in ("organisation_circles", "organisation_people"):
                    self.assertNotRegex(self.reads(client, route), NAMED, route)
            self.assertNotIn("Quiet Matters", self.reads(self.office, "organisation_member", membership))
            # Their own record stays whole for themself.
            own = signed_in(self.ada).get(reverse("my_membership", args=[self.lo.organism_id]))
            self.assertContains(own, "Quiet Matters")

    def test_you_opens_when_the_membership_ends_while_the_page_is_read(self):
        client, real, read = signed_in(self.pru), pages.organisation_chips.read, []

        def then_leaves(*args, **kwargs):
            found = real(*args, **kwargs)
            if not read:
                # Leaving opens a page too, and that page reads the chips.
                read.append(True)
                self.leave(self.pru)
            return found

        address = reverse("f0-you") + "?tab=organisation"
        with patch.object(pages.organisation_chips, "read", side_effect=then_leaves):
            page = client.get(address)
        self.assertEqual(page.status_code, 200)
        after = client.get(address)
        main = [text.content.decode().split("<main", 1)[1].split("</main>", 1)[0] for text in (page, after)]
        self.assertEqual(main[0], main[1])

    def test_you_goes_on_with_the_next_organisation(self):
        from tests.test_law_acts import add_member
        from tests import test_sr_office_guards as offices
        other, _ = ordinary_birth()
        with patch.object(offices, "seed_identity", side_effect=lambda cur, tag: self.pru.pk):
            add_member(other)
        real = pages.organisation_chips.read
        gone = []

        def then_leaves(*args, **kwargs):
            chips, unread = real(*args, **kwargs)
            chips.sort(key=lambda chip: chip["organism_uuid"] != self.lo.organism_id)
            for place, chip in enumerate(chips):
                chip["short_label"] = f"{place} {chip['short_label']}"
            if not gone:
                gone.append(True)
                self.leave(self.pru)
            return chips, unread

        with patch.object(pages.organisation_chips, "read", side_effect=then_leaves):
            page = signed_in(self.pru).get(reverse("f0-you") + "?tab=organisation")
        self.assertEqual(page.status_code, 200)
        # Read from the page itself: the test client mixes in the contexts of the pages that leaving opened.
        chosen = page.content.decode().split("<main", 1)[1]
        self.assertIn(reverse("my_membership", args=[other.organism_id]), chosen)
        self.assertNotIn(reverse("my_membership", args=[self.lo.organism_id]), chosen)


@override_settings(ALLOWED_HOSTS=["testserver"])
class NotBornTests(TransactionTestCase):
    def test_conceived_alone_does_not_say_born(self):
        lo, founder = ordinary_birth()
        tag, at = uuid4().hex, support.database_now()
        terms = support.registration_terms_version_in_force(effective_at=at, received_at=at)
        made = formation.OrganismFormationService(clock=support.database_now).found_living_organism(
            formation.FoundLivingOrganismCommand(
                credential=founder.credential, name="Unborn " + tag, purpose="A rehearsal", request_reference="found:" + tag,
                idempotency_key=tag, accepted_terms_version_uuid=terms.terms_version_uuid))
        client = signed_in(founder)
        page = client.get(reverse("organisation_setting_up", args=[made.living_organism_uuid]))
        self.assertEqual(page.status_code, 200)
        card = page.context["birthing"]
        self.assertEqual([(tick["label"], tick["done"]) for tick in card["ticks"]],
                         [("Conceived", True), ("Germinate", False), ("Birth", False)])
        for words in ("Birthed", "Germinated", "Copy Apply link", "Open applications"):
            self.assertNotContains(page, words)
        self.assertContains(page, "Continue birthing")
        self.assertContains(page, reverse("founding-continue", args=[made.living_organism_uuid]))
        home = client.get(reverse("organisation_home", args=[made.living_organism_uuid]))
        self.assertContains(home, "1 of 3 steps done · next: germinate")
        # One that is born says so.
        born = client.get(reverse("organisation_setting_up", args=[lo.organism_id])).context["birthing"]
        self.assertEqual([(tick["label"], tick["done"]) for tick in born["ticks"]],
                         [("Conceived", True), ("Germinated", True), ("Birthed", True)])


@override_settings(ALLOWED_HOSTS=["testserver"])
class SuspendedOfficeTests(PeopleFixture, TransactionTestCase):
    def test_a_suspended_chair_keeps_the_seat_and_the_office_rests(self):
        self.lo, self.founder = ordinary_birth(board_seats=3)
        self.office = signed_in(self.founder)
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        chair, reader = seat_trustee(self.lo, self.founder, board, 1), seat_trustee(self.lo, self.founder, board, 2)
        appoint_board_chairs(self.lo, self.founder, chair)
        rename(chair, "Cam Hale")
        rename(reader, "Rae Holt")
        self.state(chair, "SUSPENDED")
        where = self.at("organisation_member", self.membership(chair).membership_uuid)

        def paths():
            return self.office.get(where), signed_in(chair).get(reverse("my_membership", args=[self.lo.organism_id]))

        for page in paths():
            self.assertContains(page, "On hold while this membership is suspended.")
            self.assertContains(page, "On hold from then: Chair")
            self.assertContains(page, "The seat on the Board stays.")
            self.assertContains(page, "Trustee, ")
        listed = self.office.get(self.at("organisation_people"))
        self.assertContains(listed, ", on hold")
        # Another member reads the seat, not the office, and is given no reason.
        other = signed_in(reader).get(self.at("organisation_people"))
        row = next(row for row in other.context["present"]["rows"] if row["name"] == "Cam Hale")
        self.assertEqual([office.split(",")[0] for office in row["offices"]], ["Trustee"])
        for words in ("on hold", "On hold", "uspended"):
            self.assertNotContains(other, words)
        self.state(chair, "ACTIVE")
        for page in paths():
            self.assertContains(page, "No longer on hold: Chair")
            self.assertNotContains(page, "On hold while")

    def test_a_refused_chair_is_not_described_as_on_hold(self):
        """A refused Chair does not appear in the historical suspension's on-hold words."""
        from src.intevia.services.organism_coverage import office_scope
        from tests.root_genesis_support import external_instrument

        self.lo, self.founder = ordinary_birth(board_seats=3)
        self.office = signed_in(self.founder)
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        chair = seat_trustee(self.lo, self.founder, board, 1)
        appoint_board_chairs(self.lo, self.founder, chair)
        assignment = models.ContextualRoleAssignment.objects.get(membership=self.membership(chair), role_definition__code="CHAIR")
        event = models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=assignment, action="ASSIGN").latest("sequence")
        external_instrument(office_scope(self.lo, assignment, event.authority_basis)).record(result="REFUSED")
        self.state(chair, "SUSPENDED")
        page, _ = self.path(self.office, chair)
        self.assertContains(page, "Membership was suspended")
        self.assertContains(page, "The seat on the Board stays.")
        self.assertNotContains(page, "On hold from then: Chair")
