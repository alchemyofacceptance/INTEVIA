"""A vote to fill a seat is about the vacancy it was asked about, a new trustee's term ends on a day still to come, and one
list of documents goes to the Board once (direction 347, findings 65, 66 and 67)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import board_confirmation, board_seats, models
from src.intevia.services import cq, cq_reads
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_board_confirmation as confirmations
from tests import test_law_acts as law
from tests.test_any_trustee_marks_it_prepared import by
from tests.test_the_board_votes_on_what_it_reads import carried
from tests.test_the_clerk_opens_the_board import text
from tests.test_the_coordinator_asks_the_board import Asking, NOTHING, ask, category, newcomer, opened, place, written
from tests.test_uc1_office_page import signed_in

TAKEN = "This seat was taken after the question was put, so this vote fills nothing now."
OVER = "The term it names is over, so this vote fills nothing now."


@override_settings(ALLOWED_HOSTS=["testserver"])
class AVoteFillsTheSeatItWasAskedAboutTests(TransactionTestCase):
    def make(self, clerk, member, **fields):
        return clerk.client.post(reverse("board_seat_offer_make", args=[clerk.org]), {"member": member} | fields, follow=True)

    def seated(self, clerk, person):
        """The members choose this person: offered, accepted and confirmed by the pages."""
        self.make(clerk, place(clerk, person), no_term="yes", members_chose_on=database_now().date().isoformat())
        offer = models.BoardSeatOffer.objects.get(membership_id=place(clerk, person))
        self.accepted(clerk, person, offer)
        clerk.client.post(reverse("board_seat_confirm", args=[clerk.org, offer.offer_uuid]))
        self.assertIn((offer.seat_id, offer.membership_id), board_seats._board(clerk.lo)["held"])
        return offer

    def accepted(self, clerk, person, offer):
        signed_in(person).post(reverse("board_seat_offer", args=[clerk.org, offer.offer_uuid]), {"answer": "accept"})

    def refused(self, clerk, act):
        before = written(clerk)
        with self.assertRaises(NOTHING):
            with transaction.atomic():
                act()
        self.assertEqual(written(clerk), before)

    def later(self, days):
        """The day this many days from now, for the seats' own page and service."""
        now = database_now() + timedelta(days=days)
        return patch.object(board_seats, "database_now", lambda: now)

    def test_a_vote_loses_its_seat_for_good_once_somebody_sits_in_it(self):
        """Finding 65. The members fill the last free seat while the Board votes on it. The vote carries, and fills nothing, also
        after that trustee has left. The members' choice stands, and the Board can be asked again about the same person."""
        clerk = opened()
        before = law.add_member(clerk.lo)
        self.seated(clerk, before)
        chosen, between = newcomer(clerk), law.add_member(clerk.lo)
        thread = ask(clerk, "fill", chosen, no_term=True)
        self.assertEqual(self.seated(clerk, between).seat_id, models.BoardVoteSubject.objects.get(thread_uuid=thread).seat_id)
        self.assertIn(TAKEN, board_seats.outcome(clerk.org, thread))
        result = carried_by(clerk, thread, [*clerk.trustees, before, between])
        said = ["The vote carried.", TAKEN, "The Board can be asked again from the Board's page."]
        self.assertEqual(board_seats.outcome(clerk.org, thread)[1:], [
            *said[:2], "The Board can be asked again once a seat is free."])
        topic = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, thread])
        self.assertContains(signed_in(clerk.trustees[0]).get(topic), "The Board can be asked again once a seat is free.")
        page = reverse("discussion_result", args=[clerk.org, clerk.board.circle_uuid, thread, result["post_uuid"]])
        self.assertIn(TAKEN, text(signed_in(clerk.trustees[0]).get(page)))
        board_seats.give_notice(between.credential, clerk.lo, board_seats._board(clerk.lo), place(clerk, between))
        self.assertNotIn(place(clerk, between), [holder for _, holder in board_seats._board(clerk.lo)["held"]])
        self.assertEqual(board_seats.outcome(clerk.org, thread)[1:], said)
        self.assertNotIn(f'name="decision" value="{result["post_uuid"]}"', clerk.client.get(clerk.page).content.decode())
        self.assertIn(TAKEN, text(self.make(clerk, chosen, decision=result["post_uuid"])))
        self.assertFalse(models.BoardSeatOffer.objects.filter(membership_id=chosen).exists())
        self.assertTrue(ask(clerk, "fill", chosen, no_term=True))

    def test_overtaken_seat_vote_offers_no_service_work(self):
        """D630: A carried seat vote offers work while usable but not after its vacancy is lost."""
        from core import service_work

        clerk = opened(seated=4)
        chosen = newcomer(clerk)
        thread = ask(clerk, "fill", chosen, no_term=True)
        result = carried_by(clerk, thread, clerk.trustees)["post_uuid"]
        page = reverse("discussion_result", args=[clerk.org, clerk.board.circle_uuid, thread, result])
        trustee = clerk.trustees[0]
        client = signed_in(trustee)
        self.assertContains(client.get(page), "Start the work")
        self.seated(clerk, law.add_member(clerk.lo))
        self.assertContains(client.get(page), TAKEN)
        self.assertNotContains(client.get(page), "Start the work")
        self.assertFalse(service_work.may_begin(clerk.board, thread, result, trustee))
        start = reverse("service_work_start", args=[clerk.org, clerk.board.circle_uuid, thread, result])
        self.assertEqual(client.get(start).status_code, 404)
        self.assertFalse(models.ServiceWork.objects.filter(result_uuid=result).exists())

    def test_board_query_count_with_three_and_thirty_overtaken_votes(self):
        """D630: The Coordinator's Board page uses the same query count at three and thirty overtaken decisions."""
        clerk = opened(seated=4)
        results = []
        for number in range(1, 31):
            chosen = newcomer(clerk)
            thread = ask(clerk, "fill", chosen, no_term=True)
            between = law.add_member(clerk.lo)
            self.seated(clerk, between)
            result = carried_by(clerk, thread, [*clerk.trustees, between])["post_uuid"]
            results.append(str(result))
            board_seats.give_notice(between.credential, clerk.lo, board_seats._board(clerk.lo), place(clerk, between))
            if number in (3, 30):
                self.assertEqual(clerk.client.get(clerk.page).status_code, 200)
                with CaptureQueriesContext(connections["default"]) as queries:
                    response = clerk.client.get(clerk.page)
                self.assertEqual(response.status_code, 200)
                listed = response.context["board_seats"]["overtaken_votes"]
                self.assertEqual(len(listed), number)
                self.assertTrue(all(row["why"] == TAKEN for row in listed))
                for key in results:
                    self.assertContains(response, key)
                if number == 3:
                    small = len(queries)
                else:
                    self.assertEqual(small, len(queries))

    def test_the_database_refuses_a_question_about_a_seat_that_is_taken(self):
        """Finding 65. A draft for a seat that somebody has sat in since. The same words for the seat that is still free are accepted."""
        clerk = opened()
        chosen = newcomer(clerk)
        draft = Asking(clerk, chosen)
        self.assertEqual(self.seated(clerk, law.add_member(clerk.lo)).seat_id, draft.seat)
        self.refused(clerk, lambda: draft.topic().subject().forward())
        with transaction.atomic():
            Asking(clerk, chosen).topic().subject().forward()

    def test_a_new_trustees_term_ends_on_a_day_still_to_come(self):
        """Finding 66. Yesterday and today are refused, by the page and by the database, for a vote and for an offer. Tomorrow is not."""
        clerk = opened()
        member, today = newcomer(clerk), database_now().date()
        for day in (today - timedelta(days=1), today):
            self.assertIn("A new trustee's term ends after today. The vote was not started.",
                          text(self.make(clerk, member, term_ends_on=day.isoformat(), start_vote="yes")))
            self.assertIn("A new trustee's term ends after today. No seat was offered.",
                          text(self.make(clerk, member, term_ends_on=day.isoformat(), members_chose_on=today.isoformat())))
            draft = Asking(clerk, member)
            draft.words = board_seats.subject_words("fill", board_seats._names({member})[member], draft.board["seats"].index(draft.seat) + 1,
                                                    len(draft.board["seats"]), None, day)
            self.refused(clerk, lambda: draft.topic().subject(term_ends_on=day).forward())
        self.assertFalse(models.BoardVoteSubject.objects.exists() or models.BoardSeatOffer.objects.filter(membership_id=member).exists())
        self.assertTrue(ask(clerk, "fill", member, term_ends_on=today + timedelta(days=1)))

    def test_an_old_record_can_still_be_put_right(self):
        """Finding 66. The Board is asked to change a recorded date to a day that has passed: the term did end then."""
        clerk = opened()
        member, passed = place(clerk, clerk.trustees[0]), database_now().date() - timedelta(days=30)
        thread = ask(clerk, "change", member, term_ends_on=passed)
        self.assertEqual(models.BoardVoteSubject.objects.get(thread_uuid=thread).term_ends_on, passed)

    def test_a_term_that_ran_out_before_the_offer_fills_nothing(self):
        """Finding 66. The vote carried, and its term is over before the seat is offered. The page says so and leads back to the Board."""
        clerk = opened()
        member = newcomer(clerk)
        thread = ask(clerk, "fill", member, term_ends_on=database_now().date() + timedelta(days=5))
        result = carried(clerk, thread)["post_uuid"]
        self.assertIn(str(result), clerk.client.get(clerk.page).content.decode())
        with self.later(5):
            self.assertIn(f"No seat was offered. {OVER} Ask the Board again below.", text(self.make(clerk, member, decision=result)))
            self.assertIn(OVER, " ".join(board_seats.outcome(clerk.org, thread)))
        self.assertFalse(models.BoardSeatOffer.objects.filter(membership_id=member).exists())
        self.make(clerk, member, decision=result)
        self.assertTrue(models.BoardSeatOffer.objects.filter(membership_id=member, board_result_uuid=result).exists())

    def test_a_term_that_ran_out_before_the_seat_seats_nobody(self):
        """Finding 66. The offer is accepted, and its term is over before it is confirmed. Nobody is seated and the page says what to do."""
        clerk = opened()
        person = law.add_member(clerk.lo)
        member = place(clerk, person)
        self.make(clerk, member, term_ends_on=(database_now().date() + timedelta(days=5)).isoformat(),
                  members_chose_on=database_now().date().isoformat())
        offer = models.BoardSeatOffer.objects.get(membership_id=member)
        address, reads = reverse("board_seat_confirm", args=[clerk.org, offer.offer_uuid]), signed_in(person)
        with self.later(5):
            theirs = reverse("board_seat_offer", args=[clerk.org, offer.offer_uuid])
            self.assertIn("The term this offer names is over, so it can no longer make you a trustee.", text(reads.get(theirs)))
            reads.post(theirs, {"answer": "accept"})
            self.assertFalse(models.CircleJoinRequest.objects.filter(membership_id=member).exists())
        self.accepted(clerk, person, offer)
        with self.later(5):
            page = text(clerk.client.get(clerk.page))
            self.assertIn("The term it names is over, so nobody can be seated on it now.", page)
            self.assertNotIn("Seat this trustee", page)
            self.assertIn("The term this offer names is over. Nobody was seated.", text(clerk.client.post(address, follow=True)))
        self.assertNotIn(member, [holder for _, holder in board_seats._board(clerk.lo)["held"]])
        clerk.client.post(address)
        self.assertIn(member, [holder for _, holder in board_seats._board(clerk.lo)["held"]])

    def test_two_presses_put_one_list_to_the_board_once(self):
        """Finding 67. A second Coordinator presses while the first press has read the list. There is one question, and both are led to it."""
        clerk = opened(second=True, first=lambda lo, person: entered(self, lo, person))
        address, second = reverse("board_confirmation_ask", args=[clerk.org]), signed_in(clerk.second)
        read, finished, reader = Event(), Event(), board_confirmation.waiting

        def pause(org):
            rows = reader(org)
            if not read.is_set():
                read.set()
                finished.wait(timeout=4)  # Long enough for the other press to finish, were it let through.
            return rows

        def other():
            try:
                read.wait(timeout=30)
                return second.post(address)
            finally:
                finished.set()
                connections.close_all()

        with patch.object(board_confirmation, "waiting", pause), ThreadPoolExecutor(1) as one:
            pressed = one.submit(other)
            mine = clerk.client.post(address)
            theirs = pressed.result(timeout=60)
        self.assertEqual((mine.status_code, theirs.status_code), (303, 303))
        self.assertEqual(mine.url, theirs.url)
        self.assertEqual(len(board_confirmation.askings(clerk.org)), 1)

    def test_a_lost_confirmation_can_be_asked_again(self):
        """Finding 67. After a lost vote one press asks a second time, and the press after it is led to that second question."""
        clerk = opened(first=lambda lo, person: entered(self, lo, person))
        board = (clerk.board.circle_uuid, category(clerk))
        press = lambda: board_confirmation.open_vote(clerk.person.credential, clerk.org, board)
        first = press()
        self.assertEqual(press(), first)
        carried_by(clerk, first, clerk.trustees, "NOT_QUALIFIED")
        again = press()
        self.assertNotEqual(again, first)
        self.assertEqual(press(), again)
        carried(clerk, again)
        self.assertEqual(press(), again)
        self.assertEqual(len(board_confirmation.askings(clerk.org)), 2)


def carried_by(clerk, thread, trustees, answer="QUALIFIED"):
    """These trustees prepare it, are clear and all give this answer. Returns the result."""
    clerk.thread = thread
    theirs = by(clerk, trustees[0])
    cq.mark_prepared(**theirs, request_uuid=uuid4())
    version = cq.phase(**theirs)["version"]
    for person in trustees:
        cq.confirm_clarity(**by(clerk, person), request_uuid=uuid4(), version_uuid=version)
    return ballots.settle(theirs, cq_reads.vote_status(**theirs)["ballot"], trustees, [answer] * len(trustees))


def entered(case, lo, person):
    return confirmations.BoardConfirmsTests.enter(case, lo, dict(credential=person.credential, organism_uuid=lo.organism_id),
                                                  "Reserves\n\nWe keep three months of spending.")
