from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase
from django.urls import reverse

from core import board_seats, home_notices, models, privacy_office
from src.intevia.services import root_genesis
from tests import root_genesis_support
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


class NoticeTests(TransactionTestCase):
    def setUp(self):
        root = root_genesis.execute(root_genesis_support.command())
        self.founder = models.RootGenesis.objects.get(organism_uuid=root.organism_id).founder
        self.nominee = add_member(root)
        self.member = models.OrganismMembership.objects.get(living_organism=root, identity=self.nominee)

    def press(self, actor, action):
        seen = privacy_office.snapshot()
        return privacy_office.command(actor, action, key=uuid4(), holder=seen["holder"], head=seen["head"],
                                      revision=seen["revision"], proposal=seen["proposal"],
                                      nominee=self.member.pk if action == "PROPOSE" else None)

    def decline(self):
        self.press(self.founder, "PROPOSE")
        self.press(self.nominee, "DECLINE")

    def test_open(self):
        """Only the asker's deliberate opening clears the refusal across sessions."""
        self.decline()
        self.press(self.founder, "PROPOSE")
        with self.assertNumQueries(1):
            notice, = home_notices.read(self.founder)
        url = reverse("open_notice", args=[notice["notice"]])
        first, other = signed_in(self.founder), signed_in(self.nominee)
        self.assertEqual(first.get(url).status_code, 405)
        self.assertRedirects(other.post(url), reverse("shell"), fetch_redirect_response=False)
        home = first.get(reverse("shell"))
        self.assertContains(home, url)
        self.assertContains(home, 'name="csrfmiddlewaretoken"')
        first.handler.enforce_csrf_checks = True
        self.assertEqual(first.post(url).status_code, 403)
        first.handler.enforce_csrf_checks = False
        self.assertRedirects(first.post(url), reverse("privacy_office"))
        self.assertNotContains(signed_in(self.founder).get(reverse("shell")), url)

    def test_whoever_asked_is_told_of_every_decline(self):
        """A declined request to join, Board seat and Circle office each wait on the asker's Home until opened."""
        from src.intevia.services import circle_commands as circles
        from tests import test_law_acts as laws, test_special_circle_join as special
        lo, officer, circle, person, asked = special.journey("OPERATIONS")
        circles.request_place(**asked)
        special.answer(asked, officer, "DECLINE")
        case = special.AppointmentTests()
        case.setUp()
        office, _, _ = case.nominate(lo, officer, circle)
        case.respond(office, "DECLINE")
        owner, founder = laws.ordinary_birth(board_seats=3)
        offered = laws.add_member(owner)
        member = models.OrganismMembership.objects.get(living_organism=owner, identity=offered)
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        signed_in(offered).post(reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid]), {"answer": "decline"})
        for asker, words in ((person, "Your request to join Operations was declined"),
                             (officer, "declined the office of Circle Coordinator, Operations"),
                             (founder, "declined a seat on the Board of LAW ")):
            with self.subTest(words):
                browser = signed_in(asker)
                notice, = home_notices.read(asker)
                self.assertIn(words, notice["title"])
                self.assertContains(browser.get(reverse("shell")), words)
                self.assertRedirects(browser.post(reverse("open_notice", args=[notice["notice"]])), notice["url"])
                self.assertFalse(home_notices.read(asker))

    def test_outer_rollback(self):
        """A rolled-back refusal leaves no notice."""
        with transaction.atomic():
            self.decline()
            self.assertTrue(home_notices.read(self.founder))
            transaction.set_rollback(True)
        self.assertFalse(home_notices.read(self.founder))

    def test_failed_write(self):
        """A notice database error leaves the refusal recorded."""
        with patch.dict(home_notices.SOURCES, privacy="SELECT 1/0"):
            self.decline()
        self.assertIsNone(privacy_office.snapshot()["proposal"])
        self.assertFalse(home_notices.read(self.founder))

    def test_paging(self):
        """Two pages of mixed news and answers show each line once in a single query per page."""
        for _ in range(11):
            self.decline()
        rows = home_notices.read(self.founder, limit=12)
        self.assertEqual(len(rows), 11)
        answer = {"at": rows[5]["at"], "title": "A decision"}
        seen = []
        for number in (1, 2):
            with self.assertNumQueries(1):
                page = home_notices.page(SimpleNamespace(GET={"waiting": number}), self.founder, [answer], False)
            seen.extend(page["answers"]["items"])
        self.assertEqual(seen, rows[:5] + [answer] + rows[5:])
