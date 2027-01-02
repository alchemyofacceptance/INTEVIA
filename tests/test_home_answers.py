"""Home shows questions only to the person who can answer them."""
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import board_seats, home_answers, home_notices, models, privacy_office
from tests.test_f0_ui import Markup

STAMP = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)


def request_for(person):
    return SimpleNamespace(intevia_identity=person, user=person.credential)


class HomeAnswerWordsTests(SimpleTestCase):
    def test_the_cards_replace_the_empty_words(self):
        """A waiting answer is a card without an empty message."""
        row = {"url": "/offer/", "title": "A seat is offered", "by": "Rowan", "at": STAMP}
        data = {"waiting": [], "waiting_empty": "Nothing is waiting for you.", "recoveries": [],
                "recovery_failed": False, "discussions_failed": False, "organisations": [],
                "answers": {"items": [row], "failed": False}}
        page = render_to_string("core/components/home_discussions.html", {"discussions": data})
        self.assertIn('href="/offer/"', page)
        self.assertIn("Rowan asked you on", page)
        self.assertNotIn("Nothing is waiting for you", page)

    def test_a_date_without_a_time_shows_no_time(self):
        """The date to look at a decision again stands on Home as a date alone."""
        row = {"url": "/again/", "title": "Look again at the hedgerow", "by": "The Board", "at": STAMP, "date_only": True}
        page = render_to_string("core/components/home_answers.html", {"answers": {"items": [row], "failed": False}})
        self.assertIn('asked you on <time datetime="2026-12-29">29 December 2026</time>.', page)
        self.assertNotIn("UTC", page)

    def test_an_answer_shows_when_the_discussions_cannot_be_read(self):
        """A question for this person stands on Home although the discussions failed."""
        row = {"url": "/offer/", "title": "A seat is offered", "by": "Rowan", "at": STAMP}
        page = render_to_string("core/components/home_discussions.html", {"discussions": {
            "waiting": [], "recoveries": [], "recovery_failed": False, "discussions_failed": True,
            "answers": {"items": [row], "failed": False}}})
        self.assertIn("Waiting for you", page)
        self.assertIn('href="/offer/"', page)

    def test_a_failed_read_keeps_the_other_kind_and_home(self):
        """One failed answer read leaves the other answer visible."""
        person = SimpleNamespace(pk=12, credential_id=99)
        request = SimpleNamespace(intevia_identity=person, user=SimpleNamespace(pk=99))
        row = {"url": "/offer/", "title": "A seat is offered", "by": "Rowan", "at": STAMP}
        with patch.object(home_answers._draft_snapshot, "home_read", side_effect=lambda: nullcontext()), \
             patch.object(home_answers, "_privacy", side_effect=ValueError()), \
             patch.object(home_answers, "_board", return_value=[row]), \
             patch.object(home_answers, "_nominations", return_value=[]), \
             patch.object(home_answers, "database_now", return_value=STAMP):
            result = home_answers.home_rows(request)["answers"]
        self.assertEqual(result, {"items": [row], "failed": True})
        page = render_to_string("core/components/home_answers.html", {"answers": result})
        self.assertIn("A seat is offered", page)
        self.assertIn("We could not check questions", page)

    def test_nomination_card_names_the_office_and_its_topic(self):
        """An admitted nomination links to the election's answer form."""
        person = SimpleNamespace(pk=12, credential_id=99)
        org, circle, thread = uuid4(), uuid4(), uuid4()
        row = {"at": STAMP, "owner_id": 8, "organisation": org, "circle": circle, "thread": thread,
               "place": "TREASURER", "nominated_by": "Rowan"}
        with patch.object(home_answers.discussion, "_rows", return_value=[row]) as read, \
             patch.object(home_answers, "organisation_labels", return_value={8: ("Fennimere Meadow Trust", "Fennimere")}):
            cards = home_answers._nominations(person, STAMP)
        self.assertEqual(cards[0]["title"], "You have been nominated as Treasurer of Fennimere Meadow Trust")
        self.assertEqual(cards[0]["by"], "Rowan")
        self.assertEqual(cards[0]["url"], reverse("discussion_topic", args=(org, circle, thread)) + "#candidates")
        self.assertEqual(read.call_count, 1)

    def test_nomination_read_failure_preserves_other_answers(self):
        """A failed nomination read leaves other answer cards available."""
        person = SimpleNamespace(pk=12, credential_id=99)
        request = SimpleNamespace(intevia_identity=person, user=SimpleNamespace(pk=99))
        row = {"url": "/office/", "title": "An office", "by": "Rowan", "at": STAMP}
        with patch.object(home_answers._draft_snapshot, "home_read", side_effect=lambda: nullcontext()), \
             patch.object(home_answers, "_privacy", return_value=[row]), \
             patch.object(home_answers, "_board", return_value=[]), \
             patch.object(home_answers, "_nominations", side_effect=ValueError()), \
             patch.object(home_answers, "database_now", return_value=STAMP):
            result = home_answers.home_rows(request)["answers"]
        self.assertEqual(result, {"items": [row], "failed": True})

    def test_a_mismatched_session_receives_no_answer(self):
        """A different credential receives no private questions."""
        request = SimpleNamespace(intevia_identity=SimpleNamespace(pk=1, credential_id=2), user=SimpleNamespace(pk=3))
        with patch.object(home_answers, "_privacy") as privacy, patch.object(home_answers, "_board") as board:
            self.assertEqual(home_answers.home_rows(request)["answers"]["items"], [])
            privacy.assert_not_called()
            board.assert_not_called()

    def test_privacy_office_names_the_specific_office(self):
        """The successor form names only the Privacy Coordinator office."""
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        request.resolver_match = None
        page = render_to_string("core/privacy_office.html", {"heading": "Office", "crumbs": [],
            "show_office": True, "propose": "fixture", "holder": "Founder", "up_url": "/"}, request=request)
        self.assertIn("Name the next INTEVIA Privacy Coordinator", page)
        self.assertIn("This is about this office alone.", page)


class HomeAnswerRecordsTests(TransactionTestCase):
    def test_privacy_nominee_alone_sees_it_until_accept_or_take_back(self):
        """The nominated person alone sees the unanswered Privacy appointment."""
        from src.intevia.services import root_genesis
        from tests import root_genesis_support
        from tests.test_law_acts import add_member
        root = root_genesis.execute(root_genesis_support.command())
        founder = models.RootGenesis.objects.get(organism_uuid=root.organism_id).founder
        nominee, other = add_member(root), add_member(root)
        member = models.OrganismMembership.objects.get(living_organism=root, identity=nominee)
        def press(actor, operation, nomination=None):
            seen = privacy_office.snapshot()
            return privacy_office.command(actor, operation, key=uuid4(), holder=seen["holder"], head=seen["head"],
                revision=seen["revision"], proposal=seen["proposal"], nominee=nomination)
        def privacy(person):
            return [row for row in home_answers.home_rows(request_for(person))["answers"]["items"] if row["kind"] == "privacy"]
        press(founder, "PROPOSE", member.pk)
        rows = privacy(nominee)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], reverse("privacy_office"))
        self.assertEqual(privacy(other), [])
        press(nominee, "DECLINE")
        self.assertEqual(privacy(nominee), [])
        press(founder, "PROPOSE", member.pk)
        press(founder, "TAKE_BACK")
        self.assertEqual(privacy(nominee), [])
        press(founder, "PROPOSE", member.pk)
        press(nominee, "ACCEPT")
        self.assertEqual(privacy(nominee), [])

    def test_board_offer_only_awaits_its_person_until_answer_or_withdrawal(self):
        """An unanswered Board offer appears only to the offered person."""
        from tests import test_law_acts as law
        owner, founder = law.ordinary_birth(board_seats=3)
        nominee, other = law.add_member(owner), law.add_member(owner)
        member = models.OrganismMembership.objects.get(living_organism=owner, identity=nominee)
        def offers(person):
            return [row for row in home_answers.home_rows(request_for(person))["answers"]["items"] if row["kind"] == "board"]
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        rows = offers(nominee)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid]))
        self.assertEqual(offers(other), [])
        from tests.test_uc1_office_page import signed_in
        declined = signed_in(nominee).post(reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid]),
                                           {"answer": "decline"})
        self.assertEqual(declined.status_code, 302)
        self.assertEqual(offers(nominee), [])
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        self.assertEqual(len(offers(nominee)), 1)
        board_seats.withdraw(founder, owner, offer.offer_uuid)
        self.assertEqual(offers(nominee), [])
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        board_seats.accept(nominee.credential, owner, board_seats._board(owner), offer)
        self.assertEqual(offers(nominee), [])

    def test_an_offer_to_somebody_who_left_is_no_question_and_no_error(self):
        """Somebody who left is not asked to take a Board seat, and the offer's old address refuses plainly."""
        from tests import test_law_acts as law
        from tests.test_uc1_office_page import signed_in
        owner, founder = law.ordinary_birth(board_seats=3)
        nominee = law.add_member(owner)
        member = models.OrganismMembership.objects.get(living_organism=owner, identity=nominee)
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        client, leaving = signed_in(nominee), reverse("organisation_leave", args=[owner.organism_id])
        client.raise_request_exception = False
        client.post(leaving, {"word": "LEAVE", "command": client.get(leaving).context["command"]})
        answers = home_answers.home_rows(request_for(nominee))["answers"]
        address = reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid])
        self.assertEqual((answers, client.get(address).status_code), ({"items": [], "failed": False}, 404))
        self.assertEqual(client.post(address, {"answer": "accept"}).status_code, 404)


from tests import test_election_answers as election_fixtures


class HomeNominationRecordsTests(TransactionTestCase):
    setUp = election_fixtures.NomineesOwnAnswerTests.setUp
    _signed_in = election_fixtures.NomineesOwnAnswerTests._signed_in
    election = election_fixtures.NomineesOwnAnswerTests.election
    press = election_fixtures.NomineesOwnAnswerTests.press

    def nominations_for(self, person):
        answers = home_answers.home_rows(request_for(person))["answers"]
        self.assertFalse(answers["failed"])
        return [row for row in answers["items"] if row["kind"] == "nomination"]

    def test_only_nominee_sees_the_nomination(self):
        """Only the person nominated sees the link to their election."""
        rows = self.nominations_for(self.nominee)
        self.assertEqual(len(rows), 1)
        self.assertIn("nominated as Treasurer of", rows[0]["title"])
        self.assertEqual(rows[0]["url"], self.topic + "#candidates")
        self.assertEqual(self.nominations_for(self.third), [])
        self.assertEqual(self.nominations_for(models.Identity.objects.get(credential=self.founder)), [])

    def test_acceptance_removes_the_nomination(self):
        """Accepting removes the nominee's Home card."""
        self.assertEqual(len(self.nominations_for(self.nominee)), 1)
        self.press(self.page, "election_accept", "Accept nomination")
        self.assertEqual(self.nominations_for(self.nominee), [])

    def test_decline_removes_the_nomination(self):
        """Declining removes the nominee's Home card."""
        self.assertEqual(len(self.nominations_for(self.nominee)), 1)
        self.press(self.page, "election_decline", "Decline")
        self.assertEqual(self.nominations_for(self.nominee), [])
        # Whoever nominated them is told, with the election's own Topic.
        told, = home_notices.read(models.Identity.objects.get(credential=self.founder), include_news=False)
        self.assertEqual((told["kind"], told["url"]), ("stand", self.topic + "#candidates"))

    def test_withdrawal_removes_the_nomination(self):
        """A withdrawn nomination no longer waits on Home."""
        from src.intevia.services import elections
        row, = self.election()["rows"]
        self.assertEqual(len(self.nominations_for(self.nominee)), 1)
        elections.withdraw(credential=self.nominee.credential, organism_uuid=self.org, circle_uuid=self.board,
                           thread_uuid=self.thread, nomination_uuid=row["nomination"], request_uuid=uuid4())
        self.assertEqual(self.nominations_for(self.nominee), [])

    def test_closed_nominations_remove_the_card(self):
        """A nomination no longer waits when the deadline has passed."""
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock
        self.assertEqual(len(self.nominations_for(self.nominee)), 1)
        clock.advance_to(self.election()["deadline"] + timedelta(minutes=1))
        self.assertEqual(self.nominations_for(self.nominee), [])

    def test_self_nomination_creates_no_waiting_card(self):
        """A person who stood for themselves is not asked to accept."""
        from core.management.commands import setup_alpha_trustee as setup
        _, third, browser = self._signed_in(setup.PEOPLE["trustee-three"][0])
        response = browser.post(self.page, {"key": str(uuid4()), "seen": str(self.thread),
                                           "last": str(self.thread), "person": str(third.identity_id)})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.nominations_for(third), [])
