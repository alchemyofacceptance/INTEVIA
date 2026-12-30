"""The chips on every page: which organisation a page belongs to, and the way to the others (direction 258). Every name is made up."""
from pathlib import Path
from unittest import mock

from django.contrib.staticfiles import finders
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import models, organisation_chips
from src.intevia.services import member_navigation as navigation
from tests import test_board_discussion_opening as opening, test_education_for_several_organisations as several, test_sr_office_guards as offices
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_office_record_services import fixture_membership_state
from tests.test_organisation_people import PeopleFixture
from tests.test_uc1_office_page import signed_in
from tests.test_uc1_render import declarations

DOMAINS = ("organisation_library", "education_org", "service_org")
TABS = ("organisation_people", "organisation_circles")
# One page of each kind that any active member can open.
PAGES = (*DOMAINS, "organisation_home", "organisation_people", "organisation_circles", "organisation_laws", "organisation_settings",
         "organisation_leave", "voting_rules")


def to(name, lo, *more):
    return reverse(name, args=[lo.organism_id, *more])


def strip(response):
    """The chips of a page, as (address, marked), from its one set. None where it has no set."""
    page = Markup(response.content.decode())
    rows = page.select("nav", classes=("org-strip",))
    assert len(rows) < 2, "A page has one set of chips."
    return [(chip["attrs"]["href"], chip["attrs"].get("aria-current") == "true")
            for chip in page.select("a", within=rows[0], classes=("org-chip",))] if rows else None


class Pages:
    def opened(self, client, address):
        page = client.get(address)
        self.assertEqual(page.status_code, 200, address)
        return page

    def every_page(self, lo):
        circles = models.Circle.objects.filter(parent_organism=lo, kind__in=("GENERIC", "APPLICATION")).values_list("circle_uuid", flat=True)
        return [*(to(name, lo) for name in PAGES), *(to("circle_page", lo, circle) for circle in circles), reverse("event-list") + f"?org={lo.organism_id}"]


@override_settings(ALLOWED_HOSTS=["testserver"])
class ChipTests(Pages, PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()

    def in_two(self):
        """Nell founded one organisation and joined Tamsin's."""
        other, nell = ordinary_birth()
        self.join(nell)
        return other, nell, signed_in(nell)

    def test_a_member_of_one_has_one_chip_on_every_page(self):
        """It is marked and leads to the organisation's first page. The path under it begins below the organisation."""
        home = self.at("organisation_home")
        work = [self.at(name) for name in ("application_queue", "application_settings", "organisation_setting_up", "circle_birth")]
        for address in [*self.every_page(self.lo), *work, reverse("event-list")]:
            with self.subTest(address=address):
                page = self.opened(self.office, address)
                self.assertEqual(strip(page), [(home, True)])
                markup = Markup(page.content.decode())
                for crumb in markup.select("nav", **{"aria-label": "Breadcrumb"}):
                    self.assertFalse(markup.select("a", within=crumb, href=home), "The chip names the organisation already.")

    def test_another_chip_opens_the_same_domain_there(self):
        """The Library to the Library, and a law too; Education, Events and Service to their own; People and Circles to theirs; the settings and a Circle to the first page."""
        self.circle_of(self.founder, "River Watch")
        other, _, client = self.in_two()
        same = {to(name, self.lo): to(name, other) for name in (*DOMAINS, *TABS)}
        same[self.at("organisation_laws")] = to("organisation_library", other)
        same[reverse("event-list") + f"?org={self.lo.organism_id}"] = reverse("event-list") + f"?org={other.organism_id}"
        for address in self.every_page(self.lo):
            with self.subTest(address=address):
                expected = same.get(address, to("organisation_home", other))
                page = self.opened(client, address)
                self.assertCountEqual(strip(page), [(self.at("organisation_home"), True), (expected, False)])
                footer = Markup(page.content.decode())
                nav, = footer.select("nav", **{"aria-label": "Domains"})
                self.assertCountEqual([a["attrs"]["href"] for a in footer.select("a", within=nav)],
                                      [to("organisation_library", self.lo), to("education_org", self.lo),
                                       reverse("event-list") + f"?org={self.lo.organism_id}",
                                       to("service_org", self.lo), to("discussion_index", self.lo)])
                self.assertIn((to("organisation_home", other), True), strip(self.opened(client, expected)))

    def test_another_chip_keeps_the_tab(self):
        """From People to People and from Circles to Circles, there and back; the own chip leads to the first page, and the bar marks no domain."""
        other, _, client = self.in_two()
        for name in TABS:
            for here, there in ((self.lo, other), (other, self.lo)):
                with self.subTest(tab=name, here=here.organism_id):
                    page = self.opened(client, to(name, here))
                    self.assertCountEqual(strip(page), [(to("organisation_home", here), True), (to(name, there), False)])
                    markup = Markup(page.content.decode())
                    self.assertFalse(markup.select("a", classes=("domain-item",), **{"aria-current": "page"}))
                    word = "People" if name == TABS[0] else "Circles"
                    arrived = Markup(self.opened(client, to(name, there)).content.decode())
                    self.assertEqual([a["text"] for a in arrived.select("a", classes=("form-tab",), **{"aria-current": "page"})], [word])

    def test_the_tab_opens_for_whoever_has_the_chip(self):
        """Suspended, restricted or on probation there, or applying there: no chip of People or Circles leads to a refusal."""
        other, nell, client = self.in_two()
        for state in ("SUSPENDED", "RESTRICTED", "PROBATIONARY"):
            self.state(nell, state)
            for name in TABS:
                with self.subTest(state=state, tab=name):
                    way, = [url for url, marked in strip(self.opened(client, to(name, other))) if not marked]
                    self.assertEqual(way, self.at(name))
                    self.assertIn((self.at("organisation_home"), True), strip(self.opened(client, way)))
        third, applicant = ordinary_birth()
        self.apply(applicant)
        for name in TABS:
            self.assertEqual(strip(self.opened(signed_in(applicant), to(name, third))), [(to("organisation_home", third), True)])

    def test_events_keep_the_organisation_that_the_person_came_from(self):
        """No event records its organisation, so the address does. The bar below stays in it."""
        other, _, client = self.in_two()
        events = reverse("event-list") + f"?org={self.lo.organism_id}"
        self.assertContains(client.get(self.at("organisation_home")), f'href="{events}"')
        self.assertContains(client.get(events), f'href="{self.at("education_org")}"')
        self.assertContains(client.get(events), f'href="{self.at("service_org")}"')
        for address in (reverse("event-list"), reverse("event-list") + "?org=nobody"):
            self.assertFalse([marked for _, marked in strip(self.opened(client, address)) if marked])
        self.assertEqual(strip(client.get(reverse("event-list") + f"?org={ordinary_birth()[0].organism_id}")),
                         strip(client.get(reverse("event-list"))), "An organisation that is not theirs is not named.")

    def test_somebody_suspended_in_one_never_meets_an_error(self):
        """Education is closed to them there, so that chip opens the first page. Every other chip opens too."""
        other, nell, client = self.in_two()
        self.state(nell, "SUSPENDED")
        self.assertIn((self.at("organisation_home"), False), strip(self.opened(client, to("education_org", other))))
        self.assertIn((self.at("organisation_library"), False), strip(self.opened(client, to("organisation_library", other))))
        for address in self.every_page(other):
            for way, _ in strip(self.opened(client, address)):
                with self.subTest(address=address, way=way):
                    self.assertIn((self.at("organisation_home"), False) if way.count(str(other.organism_id)) else
                                  (self.at("organisation_home"), True), [(self.at("organisation_home"), marked) for url, marked in strip(
                                      self.opened(client, way)) if str(self.lo.organism_id) in url])

    def test_a_page_that_belongs_to_no_organisation_has_none(self):
        """Home, Explore, History, the Glossary and sign-in. You has its own. A refused page has none, for anybody."""
        other, _, client = self.in_two()
        for name in ("shell", "f0-explore", "f0-history", "f0-you", "glossary"):
            self.assertIsNone(strip(self.opened(client, reverse(name))), name)
        self.assertIsNone(strip(self.client.get(reverse("login"))))
        self.assertCountEqual(strip(self.opened(client, self.at("my_membership"))),
                              [(self.at("my_membership"), True), (to("my_membership", other), False)])
        for reader in (client, self.office):
            refused = reader.get(to("organisation_home", ordinary_birth()[0]))
            self.assertEqual(refused.status_code, 404)
            self.assertIsNone(strip(refused))

    def test_the_first_tab_has_no_second_name(self):
        """One heading, for a screen reader. A full name that differs from the chip's label stands once, small and grey."""
        name = models.LOFoundingContentVersion.objects.get(living_organism=self.lo, version=1).name
        page = Markup(self.office.get(self.at("organisation_home")).content.decode())
        main, = page.select("main")
        self.assertEqual([(h["text"], h["attrs"]["class"]) for h in page.select("h1", within=main)], [(name, "sr-only")])
        self.assertFalse([p for p in page.select("p", within=main, classes=("meta",)) if p["text"] == name])
        with mock.patch.object(navigation, "_organisation_name", return_value={
                "organism_uuid": self.lo.organism_id, "full_name": "The River Trust", "short_label": "River"}):
            page = Markup(self.office.get(self.at("organisation_home")).content.decode())
        self.assertEqual(len([p for p in page.select("p", classes=("meta",)) if p["text"] == "The River Trust"]), 1)

    def test_the_gaps_are_24_px(self):
        """Under the chips of You, and over "People who left", after a row of page buttons too. A name with no link is inset as far as the member's own row."""
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        wide = "var(--space-lg)"
        self.assertEqual(declarations(sheet, ".you-tabs~.org-strip").get("padding-block-end"), wide)
        self.assertEqual(declarations(sheet, ".you-tabs~.record-section" + ".people-left" * 3).get("padding-block-start"), wide)
        self.assertEqual(declarations(sheet, ".you-tabs~.record-section>.circle-list a").get("padding"), wide)
        self.assertEqual(declarations(sheet, ".you-tabs~.record-section>.circle-list>li.content-insets").get("padding"), wide)
        self.assertContains(self.office.get(self.at("organisation_people")), 'class="record-section people-left"')

    def test_you_says_organisations_for_somebody_in_two(self):
        """The tab's word follows the number, as the bar's does."""
        you = reverse("f0-you")
        self.assertContains(self.office.get(you), "?tab=organisation\">Organisation</a>")
        self.assertContains(self.in_two()[2].get(you), "?tab=organisation\">Organisations</a>")


@override_settings(ALLOWED_HOSTS=["testserver"])
class BoardTests(Pages, TransactionTestCase):
    def test_a_board_and_its_discussion_have_the_chips(self):
        """From a discussion the other chip opens the other organisation’s discussion index; a Board’s own page still uses the organisation home."""
        homes = [opening.seated() for _ in range(2)]
        for _, scope, _, room in homes:
            opening.activate(scope, room)
        (here, _, _, room), (there, _, _, far) = homes
        quiet, _ = ordinary_birth()
        person = add_member(here)
        for lo in (there, quiet):
            with mock.patch.object(offices, "seed_identity", side_effect=lambda cur, tag: person.pk):
                add_member(lo)
        client = signed_in(person)
        present, first = (to("organisation_home", here), True), (to("organisation_home", quiet), False)
        self.assertEqual(strip(self.opened(client, to("board_discussion", here, room.circle_uuid))),
                         [present, (to("discussion_index", there), False), (to("discussion_index", quiet), False)])
        self.assertEqual(strip(self.opened(client, to("circle_page", here, room.circle_uuid))),
                         [present, (to("organisation_home", there), False), first])
        self.assertEqual(strip(self.opened(client, to("board_offices", here))),
                         [present, (to("organisation_home", there), False), first])
        self.assertEqual(len(strip(self.opened(client, to("board_discussion", there, far.circle_uuid)))), 3)


@override_settings(ALLOWED_HOSTS=["testserver"])
class FourOrganisationsTests(Pages, TransactionTestCase):
    """One person in four organisations, whose addresses are out of the order of founding (addendum 1)."""

    def setUp(self):
        several.SeveralOrganisations.setUp(self)

    def test_every_kind_of_page_opens_with_all_four(self):
        """Each page of each organisation, and each place that a chip of it leads to."""
        ways = set()
        for lo in self.orgs:
            for address in self.every_page(lo):
                with self.subTest(address=address):
                    chips = strip(self.opened(self.client, address))
                    self.assertEqual([marked for _, marked in chips], [each == lo for each in self.orgs])
                    ways |= {way for way, _ in chips}
        for way in ways:
            self.assertEqual(len(strip(self.opened(self.client, way))), 4, way)

    def test_the_chips_cost_the_same_and_take_no_lock(self):
        """The clock, the memberships and the names: three questions for one organisation or for four. PostgreSQL refuses a row lock in a transaction that only reads, and gives the chips."""
        orgs = [lo.organism_id for lo in self.orgs]
        asked = []
        for chosen in (orgs[:1], orgs):
            with CaptureQueriesContext(connection) as queries:
                rows, failed = organisation_chips.read(self.person, chosen, chosen=chosen[0], into="education")
            self.assertEqual((len(rows), failed), (len(chosen), False))
            sql = [row["sql"] for row in queries if "SAVEPOINT" not in row["sql"] and row["sql"] not in ("BEGIN", "COMMIT")]
            self.assertFalse([line for line in sql if "FOR UPDATE" in line.upper() or "ADVISORY" in line.upper() or "FOR SHARE" in line.upper()])
            asked.append(len(sql))
        self.assertEqual(asked, [3, 3])
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
            with self.assertRaises(DatabaseError), transaction.atomic():
                navigation.member_organisation_name(credential=self.person.credential, organism_uuid=orgs[0])
            rows, failed = organisation_chips.read(self.person, orgs, chosen=orgs[0])
        self.assertEqual((len(rows), failed), (4, False))

    def test_one_that_cannot_be_read_hides_no_other(self):
        """The others are shown, on a page of any domain, with one sentence that says so."""
        real, lost = navigation.own_organisations, self.orgs[1]

        def own(*, identity, organisms):
            if lost.organism_id in organisms:
                raise DatabaseError
            return real(identity=identity, organisms=organisms)

        with mock.patch.object(navigation, "own_organisations", side_effect=own), self.assertLogs("core.organisation_chips", "ERROR"):
            for name in (*DOMAINS, "organisation_home"):
                page = self.opened(self.client, to(name, self.orgs[0]))
                self.assertEqual([marked for _, marked in strip(page)], [True, False, False])
                self.assertContains(page, organisation_chips.UNREAD, count=1)
