"""The organisation's page has three tabs, and nobody loses a press or a link by it (direction 249, addendum 2). Every name is made up."""
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core.founding import card
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_organisation_people import PeopleFixture
from tests.test_uc1_office_page import signed_in
from tests.test_uc1_render import member_of


def ways(response):
    """Each address that a page links to, or that a form of it sends to, inside the page's own content and its bars."""
    page = Markup(response.content.decode())
    return {tag["attrs"].get("href", "").split("?")[0] for tag in page.select("a")} | {tag["attrs"].get("action", "") for tag in page.select("form")}


@override_settings(ALLOWED_HOSTS=["testserver"])
class TabsTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()

    def reached(self, client, lo):
        """Everything a person reaches from the three tabs, from Setting up and the settings where they have them, and from You."""
        found = set()
        for name in ("organisation_home", "organisation_people", "organisation_circles", "my_membership"):
            page = client.get(reverse(name, args=[lo.organism_id]))
            self.assertEqual(page.status_code, 200, name)
            found |= ways(page)
        for name in ("organisation_setting_up", "organisation_settings"):
            if reverse(name, args=[lo.organism_id]) in found:
                found |= ways(client.get(reverse(name, args=[lo.organism_id])))
        return found

    def to(self, lo, *names):
        return {reverse(name, args=[lo.organism_id]) for name in names}

    def test_each_tab_has_its_own_address_and_the_chip_stays(self):
        """Organisation, People, Circles: the tab that is open is marked, and the chip and the bar stand on each."""
        for name in ("organisation_home", "organisation_people", "organisation_circles"):
            page = self.office.get(self.at(name))
            self.assertContains(page, f'<a class="form-tab" href="{self.at(name)}" aria-current="page">')
            self.assertContains(page, 'class="org-chip"')
            self.assertContains(page, self.at("education_org"), msg_prefix="Education in the bar leads to the Courses here.")
        home = self.office.get(self.at("organisation_home"))
        self.assertNotContains(home, ">Courses</a>")
        self.assertNotContains(home, "Create Circle")

    def test_nobody_loses_a_press_or_a_link(self):
        """A founder who is Coordinator, a second Coordinator's work, a member, and somebody in two organisations."""
        everybody = ("organisation_laws", "organisation_settings", "organisation_leave", "education_org")
        joining = {reverse("organisation_directory"), reverse("my_applications")}
        coordinator = ("application_queue", "circle_birth", "application_settings")
        circle = self.circle_of(self.founder, "River Watch")
        a_circle = {reverse("circle_page", args=[self.lo.organism_id, circle.circle_uuid])}
        founder = self.reached(self.office, self.lo)
        self.assertLessEqual(self.to(self.lo, *everybody, *coordinator, "organisation_setting_up", "application_link", "application_link_replace") | joining | a_circle, founder)
        peer, _, _ = self.case._appoint_another()
        second = self.reached(signed_in(peer), self.lo)
        self.assertLessEqual(self.to(self.lo, *everybody, *coordinator) | joining | a_circle, second)
        self.assertNotIn(self.at("organisation_setting_up"), second, "Only whoever had the card has the line.")
        oren = self.newcomer("Oren Vale")
        self.join(oren)
        member = self.reached(signed_in(oren), self.lo)
        self.assertLessEqual(self.to(self.lo, *everybody) | joining | a_circle, member)
        self.assertFalse(self.to(self.lo, "application_queue", "circle_birth", "organisation_setting_up") & member)
        other, nell = ordinary_birth()
        self.join(nell)
        client = signed_in(nell)
        both = self.reached(client, self.lo)
        self.assertLessEqual(self.to(self.lo, *everybody) | self.to(other, "organisation_home", "my_membership") | joining | a_circle, both)
        self.assertLessEqual(self.to(other, *everybody, *coordinator, "organisation_setting_up"), self.reached(client, other))

    def test_setting_up_is_one_line_and_its_page_has_every_press(self):
        """How many steps are done, and the next. The page holds the card. Nobody else opens it."""
        home = self.office.get(self.at("organisation_home"))
        self.assertContains(home, "4 of 5 steps done · next: accept your first application")
        self.assertNotContains(home, "birthing-card-heading")
        page = self.office.get(self.at("organisation_setting_up"))
        for words in ("birthing-card-heading", "Copy Apply link", "Replace link", "csrfmiddlewaretoken", "core/application_link.js"):
            self.assertContains(page, words)
        self.assertEqual(signed_in(add_member(self.lo)).get(self.at("organisation_setting_up")).status_code, 404)

    def test_a_press_on_the_card_carries_djangos_token(self):
        """The card was included with "only", so its forms had no token and a browser's press was refused with 403."""
        from django.test import Client
        strict = Client(enforce_csrf_checks=True)
        strict.cookies.update(self.office.cookies)
        page = strict.get(self.at("organisation_setting_up"))
        form = page.content.decode().split('id="application-link"')[1]
        token, intent = (form.split(f'name="{name}" value="')[1].split('"')[0] for name in ("csrfmiddlewaretoken", "intent"))
        self.assertNotEqual(strict.post(self.at("application_link"), {"intent": intent, "csrfmiddlewaretoken": token}).status_code, 403)
        self.assertEqual(strict.post(self.at("application_link"), {"intent": intent}).status_code, 403)

    def test_the_line_goes_when_every_step_is_done_and_the_page_stays(self):
        """The last step is done: Organisation settings still leads to the page."""
        self.join(self.newcomer("Oren Vale"))
        self.assertNotContains(self.office.get(self.at("organisation_home")), "Setting up")
        self.assertContains(self.office.get(self.at("organisation_settings")), f'href="{self.at("organisation_setting_up")}?from=settings"')
        self.assertContains(self.office.get(self.at("organisation_setting_up")), "1 application accepted")

    def test_no_smallest_board_is_told_in_words(self):
        """ "1 of None people seated" was said where the organisation has recorded no smallest Board."""
        lo, founder = ordinary_birth(board_seats=3)
        client = signed_in(founder)
        with mock.patch.object(card.answers, "kept_for", return_value=None):
            page = client.get(reverse("organisation_setting_up", args=[lo.organism_id]))
            self.assertContains(page, "1 person seated. INTEVIA needs at least three.")
            self.assertNotContains(page, "None")
            self.assertContains(client.get(reverse("organisation_home", args=[lo.organism_id])), "of 7 steps done")


class TodayHomeTests(SimpleTestCase):
    def test_current_home_notices_and_links_stay_on_the_organisation_tab(self):
        """Today's Support notices, work refusal and separate Settings route survive the tab change."""
        org = uuid4()
        owner = dict(organism_uuid=org, full_name="Fennimere Meadow Trust", short_label="Fennimere Meadow Trust")
        home = reverse("organisation_home", args=[org])
        looked = reverse("organisation_support_looks", args=[org])
        request = RequestFactory().get(home)
        request.resolver_match = resolve(home)
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Rowan")
        request.intevia_identity = SimpleNamespace(display_name="Rowan", access_state="active")
        with member_of(owner):
            html = render_to_string("core/organisation_home.html", {
                "organisation": owner, "library_org": org, "support_looked_url": looked,
                "flags_read": [{"law": "A law of the Trust"}],
                "support_looks": [{"by": "Rowan", "pages_url": looked}],
                "work": {"unread": True}, "show_settings": True,
            }, request)
        page = Markup(html)
        self.assertIn("INTEVIA has read one of this organisation's laws", html)
        self.assertIn("INTEVIA Support can look at this organisation's pages", html)
        self.assertIn("INTEVIA could not show your work.", html)
        self.assertTrue(page.select("a", href=looked))
        self.assertTrue(page.select("a", href=reverse("organisation_settings", args=[org])))

    def test_member_path_uses_the_shared_timeline(self):
        """The shared path renders a numbered entry, its date with zone, and a later recorded date."""
        from datetime import datetime, timezone
        from core.paging import page_list

        when = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        recorded = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        rows = [dict(number=1, at=when, title="Accepted as a member", details=["Decided by Rowan."], recorded=recorded)]
        paging = page_list(rows, {}, page_key="path_page", size_key="path_show", anchor="path", label="entries")
        html = render_to_string("core/components/member_path.html", dict(heading="The path here", rows=rows, total=1, paging=paging))
        self.assertIn("The path here", html)
        self.assertIn('class="office-timeline"', html)
        self.assertIn("Entry 1 of 1", html)
        self.assertIn("26 December 2026, 12:00 UTC", html)
        self.assertIn("28 December 2026, 12:00 UTC", html)
        self.assertIn("Decided by Rowan.", html)
