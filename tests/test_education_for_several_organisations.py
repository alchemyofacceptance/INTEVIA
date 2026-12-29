"""Education for a person who belongs to several organisations (direction 262)."""
import re
from html import unescape
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core.education_access import UNREAD
from core.education_pages import address
from src.intevia.services import member_navigation as navigation, organism_formation_service as formation
from tests import test_education_curriculum as curriculum, test_sr_office_guards as offices
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class SeveralOrganisations(TransactionTestCase):
    def setUp(self):
        # One person founds an organisation with a Course in it and joins three more. The first digit of each address is
        # chosen, so that the order of the addresses is neither the order of founding nor its reverse.
        self.orgs = []
        for digit in "9f3c":
            with patch.object(formation, "uuid4", side_effect=lambda digit=digit: UUID(digit + uuid4().hex[1:])):
                organisation, founder = ordinary_birth(offering_choice="FREE")
            if self.orgs:
                with patch.object(offices, "seed_identity", side_effect=lambda cur, tag: self.person.pk):
                    add_member(organisation)
            else:
                first, self.person = organisation, founder
            self.orgs.append(organisation)
        self.assertEqual("".join(str(lo.organism_id)[0] for lo in self.orgs), "9f3c")
        circle = curriculum.circle(first, self.person)
        curriculum.grant(first, self.person, circle)
        curriculum.placed_course(first, self.person, circle)
        self.elsewhere, _founder = ordinary_birth(offering_choice="FREE")
        self.client = signed_in(self.person)
        self.home = reverse("education_home")

    def chips(self, page):
        # The present organisation's chip leads to its first page; the Courses here are one press away in the bar (direction 258).
        return [(address(chip["organism_uuid"]) if chip["current"] else chip["url"], chip["current"]) for chip in page.context["ui"]["chips"]]

    def without(self, *unread):
        """The names of these organisations cannot be read; every other read is the real one."""
        real = navigation.member_organisation_name

        def name(*, credential, organism_uuid):
            if organism_uuid in {lo.organism_id for lo in unread}:
                raise DatabaseError
            return real(credential=credential, organism_uuid=organism_uuid)

        chips = navigation.own_organisations

        def own(*, identity, organisms):
            if set(organisms) & {lo.organism_id for lo in unread}:
                raise DatabaseError
            return chips(identity=identity, organisms=organisms)

        return patch.multiple(navigation, member_organisation_name=name, own_organisations=own)

    def test_every_education_page_opens_from_each_organisation(self):
        """TAR-1: direction 262. A person of four organisations opens Education and is given all four, in the order they were founded, and never one they are not in. From each one's Courses page, whichever address comes first, every Education page that it leads to opens."""
        entry = self.client.get(self.home)
        self.assertEqual(entry.status_code, 200)
        self.assertEqual([card["url"] for card in entry.context["cards"]], [address(lo.organism_id) for lo in self.orgs])
        for lo in sorted(self.orgs, key=lambda lo: lo.organism_id):
            page = self.client.get(address(lo.organism_id))
            with self.subTest(organisation=lo.organism_id):
                self.assertEqual(page.status_code, 200)
                self.assertEqual(self.chips(page), [(address(each.organism_id), each == lo) for each in self.orgs])
                self.assertNotContains(page, str(self.elsewhere.organism_id))
                self.assertNotContains(page, UNREAD)
        waiting, opened = [address(lo.organism_id) for lo in self.orgs], set()
        while waiting:
            url = waiting.pop()
            if url in opened:
                continue
            opened.add(url)
            page = self.client.get(url)
            with self.subTest(url=url):
                self.assertEqual(page.status_code, 200)
            waiting += [link for link in (unescape(found).split("#")[0] for found in re.findall(
                r'href="(/[^"]*)"', page.content.decode())) if "/education/" in link and link != self.home]
        self.assertGreater(len(opened), 20, "The Courses pages led nowhere.")

    def test_one_that_cannot_be_read_hides_no_other(self):
        """TAR-1: direction 262. When one organisation cannot be read, the entry and the Courses page give the others and say that not all could be shown. With one left the entry still says so and does not send the person on. When none can be read the entry says that it could not open."""
        lost, kept = self.orgs[1], [lo for lo in self.orgs if lo is not self.orgs[1]]
        with self.without(lost), self.assertLogs("core.education_access", "ERROR"):
            entry, page = self.client.get(self.home), self.client.get(address(kept[0].organism_id))
        self.assertEqual([card["url"] for card in entry.context["cards"]], [address(lo.organism_id) for lo in kept])
        self.assertContains(entry, UNREAD)
        self.assertEqual([url for url, _ in self.chips(page)], [address(lo.organism_id) for lo in kept])
        self.assertContains(page, UNREAD)
        with self.without(*self.orgs[1:]), self.assertLogs("core.education_access", "ERROR"):
            entry = self.client.get(self.home)
        self.assertContains(entry, UNREAD)
        self.assertEqual(len(entry.context["cards"]), 1)
        with self.without(*self.orgs), self.assertLogs("core.education_access", "ERROR"):
            self.assertContains(self.client.get(self.home), "We couldn’t open this page", status_code=503)
