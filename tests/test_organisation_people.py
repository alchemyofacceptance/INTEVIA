"""The people of an organisation: who reads the list, and who reads a person's path (direction 249). Every name is made up."""
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import circle_commands
from tests import test_application_notice_delivery as applying
from tests.circle_reason_support import REASON
from tests.test_circle_people import rename
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import assert_private, signed_in
from tests.test_uc1_record_names import form_generic


class PeopleFixture:
    """An organisation with a Coordinator, Tamsin, and people who applied, joined, left and came back by the real commands."""

    def begin(self):
        self.case = applying.ApplicationNoticeTests()
        self.case._start(pause=False)
        self.lo, self.founder = self.case.owner, self.case.founder
        rename(self.founder, "Tamsin Ford")
        self.office = signed_in(self.founder)

    def apply(self, person):
        return self.case.service.submit_application(self.case._submission(person)).application_uuid

    def join(self, person):
        key = self.apply(person)
        self.case._claim(key)
        self.case._decide(key, "ACCEPT")
        return key

    def newcomer(self, name):
        person = self.case._new_person()
        rename(person, name)
        return person

    def leave(self, person):
        page = reverse("organisation_leave", args=[self.lo.organism_id])
        client = signed_in(person)
        shown = client.get(page)
        self.assertRedirects(client.post(page, {"word": "LEAVE", "command": shown.context["command"]}), reverse("shell"),
                             fetch_redirect_response=False)

    def state(self, person, state):
        fixture_membership_state(self.lo, self.founder, person, state)

    def circle(self, person, name):
        circle = form_generic(self.lo, self.founder, name, short_label=name.replace(" ", "-"))
        circle = models.Circle.objects.get(circle_uuid=getattr(circle, "circle_uuid", circle))
        key, member = uuid4(), self.membership(person)
        circle_commands.request_place(credential=person.credential, organism_uuid=self.lo.organism_id, circle_uuid=circle.circle_uuid,
                                      membership_uuid=member.membership_uuid, request_uuid=key, consent="test", join_message=REASON)
        circle_commands.admit(credential=self.founder.credential, organism_uuid=self.lo.organism_id, circle_uuid=circle.circle_uuid, request_uuid=key)
        return circle

    def circle_of(self, person, name):
        """A Circle that this person, who may, has begun."""
        circle = form_generic(self.lo, person, name, short_label=name.replace(" ", "-"))
        return models.Circle.objects.get(circle_uuid=getattr(circle, "circle_uuid", circle))

    def membership(self, person):
        return models.OrganismMembership.objects.get(living_organism=self.lo, identity=person)

    def at(self, name, *more):
        return reverse(name, args=[self.lo.organism_id, *more])

    def path(self, client, person):
        page = client.get(self.at("organisation_member", self.membership(person).membership_uuid))
        self.assertEqual(page.status_code, 200)
        return page, [row["title"] for row in page.context["rows"]]


@override_settings(ALLOWED_HOSTS=["testserver"])
class PeopleTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()

    def test_the_coordinators_stand_first(self):
        """ "I can't see who the coordinator is." The tab People begins with them. Leaving is not on the organisation's page."""
        self.join(self.newcomer("Ada Vale"))
        page = self.office.get(self.at("organisation_people"))
        self.assertEqual([row["name"] for row in page.context["coordinators"]], ["Tamsin Ford"])
        self.assertEqual([row["name"] for row in page.context["present"]["rows"]], ["Ada Vale"])
        self.assertNotContains(self.office.get(self.at("organisation_home")), "Leave this organisation")

    def test_no_coordinator_is_said(self):
        """The only Coordinator leaves. The tab says that nobody holds the office."""
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        self.leave(self.founder)
        page = signed_in(oren).get(self.at("organisation_people"))
        self.assertEqual(page.context["coordinators"], [])
        self.assertContains(page, "Nobody holds the office of Organisation Coordinator now.")

    def test_a_person_who_left_and_came_back_has_one_path(self):
        """Applied, accepted, joined a Circle, left, applied again and came back: one lineage, newest first."""
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        self.circle(oren, "River Watch")
        self.leave(oren)
        self.join(oren)
        page, titles = self.path(self.office, oren)
        self.assertEqual(titles, ["Accepted, and came back as a member", "Applied to join again", "Left the organisation", "Joined River Watch",
                                  "Accepted as a member", "Applied to join"])
        self.assertContains(page, "Decided by Tamsin Ford.", count=2)
        self.assertContains(page, "Ended with it: River Watch.")
        self.assertContains(page, "Entry 6 of 6")
        assert_private(self, page)
        for private in (self.case._submission(oren).answer, oren.credential.email or oren.credential.username, oren.credential.username):
            self.assertNotContains(page, private)
        own = signed_in(oren).get(reverse("my_membership", args=[self.lo.organism_id]))
        self.assertEqual([row["title"] for row in own.context["rows"]], titles, "The person reads the same path, whole.")
        self.assertContains(own, "Leave this organisation")

    def test_a_suspension_and_each_change_is_told(self):
        """Restricted, active, suspended. The person can still open their own page. Main's command does not let them leave yet."""
        ila = self.newcomer("Ila Marsh")
        self.join(ila)
        for state in ("RESTRICTED", "ACTIVE", "SUSPENDED"):
            self.state(ila, state)
        page, titles = self.path(self.office, ila)
        self.assertEqual(titles[:3], ["Membership was suspended", "The restriction was lifted", "Membership was restricted"])
        self.assertContains(page, "By Tamsin Ford.")
        self.assertEqual(page.context["standing"], "Suspended")
        client = signed_in(ila)
        own = client.get(reverse("my_membership", args=[self.lo.organism_id]))
        self.assertContains(own, "INTEVIA cannot yet record that you leave while your membership is suspended.")
        self.assertNotContains(own, "Leave this organisation")
        people = client.get(self.at("organisation_people"))
        self.assertEqual((people.context["present"]["rows"], [row["name"] for row in people.context["coordinators"]]), ([], ["Tamsin Ford"]))
        self.assertContains(people, "An active member can read the list.")

    def test_an_ordinary_member_reads_names_and_offices_and_no_path(self):
        """No standing, no way to a path, nobody who left, and no address that opens one."""
        oren, ila, jo = (self.newcomer(name) for name in ("Oren Vale", "Ila Marsh", "Jo Penn"))
        for person in (oren, ila, jo):
            self.join(person)
        self.state(ila, "SUSPENDED")
        self.leave(jo)
        client = signed_in(oren)
        page = client.get(self.at("organisation_people"))
        self.assertEqual([(row["name"], row["offices"], row["standing"], row["membership"]) for row in page.context["present"]["rows"]],
                         [("Ila Marsh", [], "", None), ("Oren Vale", [], "", None)])
        self.assertEqual([(row["name"], row["offices"], row["membership"]) for row in page.context["coordinators"]],
                         [("Tamsin Ford", ["Organisation Coordinator"], None)])
        for hidden in ("Suspended", "People who left", "Jo Penn", str(self.membership(ila).membership_uuid)):
            self.assertNotContains(page, hidden)
        for person in (ila, jo, self.founder):
            self.assertEqual(client.get(self.at("organisation_member", self.membership(person).membership_uuid)).status_code, 404)
        self.assertRedirects(client.get(self.at("organisation_member", self.membership(oren).membership_uuid)),
                             reverse("my_membership", args=[self.lo.organism_id]), fetch_redirect_response=False)
        office = self.office.get(self.at("organisation_people"))
        self.assertContains(office, "Suspended")
        self.assertEqual([row["name"] for row in office.context["past"]["rows"]], ["Jo Penn"])

    def test_nothing_of_another_organisation_is_read(self):
        """A Coordinator of one organisation opens no list, no path and no application of another."""
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        other, stranger = ordinary_birth()
        client = signed_in(stranger)
        self.assertEqual(client.get(self.at("organisation_people")).status_code, 404)
        self.assertEqual(client.get(self.at("organisation_member", self.membership(oren).membership_uuid)).status_code, 404)
        self.assertEqual(client.get(reverse("organisation_member", args=[other.organism_id, self.membership(oren).membership_uuid])).status_code, 404)
        self.assertEqual(client.get(reverse("my_membership", args=[self.lo.organism_id])).status_code, 404)

    def test_the_list_has_pages_and_finds_a_name(self):
        """Eleven members beside the Coordinator: ten on the first page. A name is found in any case, and a name nobody has is said."""
        for number in range(11):
            rename(add_member(self.lo), f"Reader {number:02}")
        page = self.office.get(self.at("organisation_people"))
        self.assertEqual((page.context["present"]["total"], len(page.context["present"]["rows"]), page.context["present"]["pages"]), (11, 10, 2))
        self.assertContains(page, 'aria-label="Next members"')
        found = self.office.get(self.at("organisation_people"), {"name": "reader 07"})
        self.assertEqual([row["name"] for row in found.context["present"]["rows"]], ["Reader 07"])
        self.assertContains(self.office.get(self.at("organisation_people"), {"name": "nobody"}), "No other member has this name.")

    def test_people_who_left_have_pages(self):
        """Eleven people who left: ten stand on the first page, and the last to leave comes first."""
        for number in range(11):
            person = self.newcomer(f"Leaver {number:02}")
            self.join(person)
            self.leave(person)
        page = self.office.get(self.at("organisation_people"))
        past = page.context["past"]
        self.assertEqual((past["total"], len(past["rows"]), past["pages"]), (11, 10, 2))
        self.assertEqual(past["rows"][0]["name"], "Leaver 10")

    def test_an_application_says_that_the_person_was_a_member_before(self):
        """Read before the answer: when they left, and the standing they had. A new person's application says nothing."""
        ila = self.newcomer("Ila Marsh")
        self.join(ila)
        self.leave(ila)
        key = self.apply(ila)
        page = self.office.get(self.at("office_application", key))
        self.assertContains(page, "Ila Marsh was a member before")
        self.assertContains(page, '<aside class="notice warning" role="status">', count=1)
        self.assertContains(page, "Their standing then: <strong>an active member</strong>.")
        self.assertContains(page, self.at("organisation_member", self.membership(ila).membership_uuid))
        new = self.apply(self.newcomer("Oren Vale"))
        self.assertNotContains(self.office.get(self.at("office_application", new)), "was a member before")

    def test_somebody_suspended_whose_membership_ended_is_seen_when_they_apply_again(self):
        """The standing at the ending is read on the path and on the next application."""
        ila = self.newcomer("Ila Marsh")
        self.join(ila)
        for state in ("SUSPENDED", "ENDED"):
            self.state(ila, state)
        self.assertContains(self.path(self.office, ila)[0], "Standing at that moment: suspended.")
        page = self.office.get(self.at("office_application", self.apply(ila)))
        self.assertContains(page, "Their standing then: <strong>suspended</strong>.")

    def test_a_seat_on_the_board_is_an_office(self):
        """The founder holds the office of Coordinator and a seat on the Board: both are read in the list, and on the path."""
        lo, founder = ordinary_birth(board_seats=3)
        client = signed_in(founder)
        row = client.get(reverse("organisation_people", args=[lo.organism_id])).context["coordinators"][0]
        self.assertEqual((len(row["offices"]), row["offices"][0]), (2, "Organisation Coordinator"))
        self.assertTrue(row["offices"][1].startswith("Trustee, "), row["offices"])
        titles = [one["title"] for one in client.get(reverse("my_membership", args=[lo.organism_id])).context["rows"]]
        self.assertIn("Founded the organisation", titles)
        self.assertIn("Became Organisation Coordinator", titles)
        self.assertTrue(any(title.startswith("Took a seat on the ") for title in titles), titles)

    def test_a_removed_persons_name_is_not_read(self):
        """A person whose data was removed is absent from People and has no path."""
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [oren.pk])
        page = self.office.get(self.at("organisation_people"))
        self.assertNotContains(page, "Former member")
        self.assertNotContains(page, "Oren Vale")
        self.assertEqual(page.context["count"], 1)
        self.assertEqual(self.office.get(self.at("organisation_member", self.membership(oren).membership_uuid)).status_code, 404)
        from src.intevia.services import member_navigation, organisation_people
        with self.assertRaises((organisation_people.PeopleUnavailable, member_navigation.NavigationUnavailable)):
            organisation_people.own(credential=oren.credential, organism_uuid=self.lo.organism_id)

    def test_same_name_members_read_the_board_joined_words(self):
        """Two members of one name are told apart by the Board's joined-day words."""
        first, second = self.newcomer("Ada Vale"), self.newcomer("Ada Vale")
        self.join(first)
        self.join(second)
        page = self.office.get(self.at("organisation_people"))
        rows = page.context["present"]["rows"]
        self.assertEqual([row["name"] for row in rows], ["Ada Vale", "Ada Vale"])
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.disc_member_apart(id) FROM public.core_organismmembership WHERE id=ANY(%s)",
                           [[self.membership(first).pk, self.membership(second).pk]])
            expected = {row[0] for row in cursor.fetchall()}
        self.assertEqual({row["apart"] for row in rows}, expected)
        self.assertEqual(len(expected), 2)
        for apart in expected:
            self.assertContains(page, f"Ada Vale ({apart})")

    def test_own_decline_does_not_name_the_decider(self):
        """A later member's own path tells the decline but not who declined them."""
        oren = self.newcomer("Oren Vale")
        key = self.apply(oren)
        self.case._claim(key)
        self.case._decide(key, "DECLINE")
        self.join(oren)
        own = signed_in(oren).get(self.at("my_membership"))
        other, _ = self.path(self.office, oren)
        for page in (own, other):
            self.assertEqual(page.status_code, 200)
        def decline(page):
            return next(row["details"] for row in page.context["rows"] if row["title"] == "The application was declined")
        self.assertEqual(decline(own), [])
        self.assertEqual(decline(other), ["Decided by Tamsin Ford."])

    def test_you_has_a_tab_for_ones_own_membership(self):
        """Second after You. Joining and leaving stand here, and not on the organisation's page. A row opens the organisation."""
        page = self.office.get(reverse("f0-you"), {"tab": "organisation"})
        for words in (f'href="{reverse("my_membership", args=[self.lo.organism_id])}" aria-current="true"', f'href="{self.at("organisation_home")}"',
                      "The path here", "Join an organisation", "Leave this organisation"):
            self.assertContains(page, words)
        html = page.content.decode()
        self.assertLess(html.index("tab=organisation"), html.index("tab=library"))
        home = self.office.get(self.at("organisation_home"))
        for words in ("Join an organisation", "Leave this organisation"):
            self.assertNotContains(home, words)
        nobody = signed_in(self.newcomer("Oren Vale")).get(reverse("f0-you"), {"tab": "organisation"})
        self.assertContains(nobody, "You are not a member of an organisation yet.")
        self.assertContains(nobody, "Join an organisation")

    def test_the_chips_choose_which_membership_is_shown(self):
        """Somebody in two organisations: a chip for each, and one membership at a time, with its own path and its own way to leave."""
        other, founder = ordinary_birth()
        self.join(founder)
        client = signed_in(founder)
        for lo, first in ((self.lo, "Accepted as a member"), (other, None)):
            page = client.get(reverse("my_membership", args=[lo.organism_id]))
            self.assertEqual({chip["organism_uuid"] for chip in page.context["chips"]}, {self.lo.organism_id, other.organism_id})
            self.assertEqual(page.context["organisation"]["organism_uuid"], lo.organism_id)
            self.assertContains(page, f'href="{reverse("organisation_leave", args=[lo.organism_id])}"', count=1)
            self.assertContains(page, "Open " + page.context["organisation"]["full_name"])
            self.assertEqual("Accepted as a member" in [row["title"] for row in page.context["rows"]], first is not None)

    def test_reading_writes_nothing(self):
        """Every page here only reads."""
        from django.test.utils import CaptureQueriesContext
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        for address in (self.at("organisation_people"), self.at("organisation_member", self.membership(oren).membership_uuid),
                        reverse("my_membership", args=[self.lo.organism_id])):
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.office.get(address).status_code, 200)
            for statement in queries:
                self.assertNotRegex(statement["sql"].upper(), r"^\s*(INSERT|UPDATE|DELETE|MERGE|CALL)\b")
