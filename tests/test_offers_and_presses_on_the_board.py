"""One press at a time on a Board's seats and questions, and an acceptance that belongs to its own offer.

From Astra's reading of release 5 (direction 224, part 23, findings 181 to 183), brought in by direction 397. The presses
run on real PostgreSQL connections. The events say which goes first. No answer of the database is made up."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation as confirmations
from core import board_seats as seats
from core import models
from intevia.test_postgresql_backend import clock
from src.intevia.services import discussion, first_laws, library_policy
from src.intevia.services import organism_governance_service as boards
from src.intevia.services.clock import database_now
from src.intevia.services.organism_authority import S015AuthorityDenied
from tests import test_law_acts as law
from tests.test_a_vote_fills_the_seat_it_was_asked_about import entered
from tests.test_the_board_votes_on_what_it_reads import RESERVES
from tests.test_the_coordinator_asks_the_board import ask, category, newcomer, opened, place


@override_settings(ALLOWED_HOSTS=["testserver"])
class OffersAndPressesTests(TransactionTestCase):
    def accepted_offer(self):
        """A Coordinator without a seat, an offer whose term ends tomorrow, and the member's acceptance of it."""
        clerk = opened()
        person = law.add_member(clerk.lo)
        member = place(clerk, person)
        day = database_now().date()
        offer = seats.offer_seat(clerk.person, clerk.lo, member, members_chose_on=day, term_ends_on=day + timedelta(days=1))
        seats.accept(person.credential, clerk.lo, seats._board(clerk.lo), offer)
        request = models.CircleJoinRequest.objects.get(membership_id=member)
        return clerk, offer, request

    def test_a_question_and_a_law_sent_at_once_both_go_through(self):
        """A Coordinator who asks the Board and sends it a law in two tabs at once has both done, and neither blocks the other (181)."""
        clerk = opened(first=lambda lo, person: entered(self, lo, person))
        board = clerk.board.circle_uuid, category(clerk)
        member = newcomer(clerk)

        def confirm():
            return confirmations.open_vote(clerk.person.credential, clerk.org, board)

        def fill():
            return ask(clerk, "fill", member, no_term=True)
        for press in (confirm, fill):
            with self.subTest(question=press.__name__):
                held, other = Event(), Event()
                register = library_policy._lock_registered_organism

                def after_actor(*a, **kw):
                    other.set()
                    return register(*a, **kw)

                def send():
                    try:
                        if not held.wait(15):
                            raise AssertionError("No organisation lock")
                        return first_laws.send(**clerk.scope(), key=uuid4(), category_uuid=board[1], **RESERVES)
                    finally:
                        connections.close_all()

                def after_org(execute, sql, params, many, context):
                    result = execute(sql, params, many, context)
                    if not held.is_set() and 'FROM "core_livingorganism"' in sql and 'FOR UPDATE' in sql:
                        held.set()
                        other.wait(2)
                    return result
                with patch.object(library_policy, '_lock_registered_organism', after_actor), ThreadPoolExecutor(1) as pool:
                    sending = pool.submit(send)
                    with connection.execute_wrapper(after_org):
                        self.assertTrue(press())
                    self.assertTrue(sending.result(timeout=30))
                    self.assertTrue(other.is_set())

    def test_two_presses_to_confirm_make_one_question(self):
        """Two presses at one moment make one question, which lists every document that waits, once (181)."""
        clerk = opened(first=lambda lo, person: entered(self, lo, person))
        board = clerk.board.circle_uuid, category(clerk)
        waiting = {(row["id"], confirmations._versions(row)[-1]["version"]) for row in confirmations.waiting(clerk.org)}
        start = Barrier(2, timeout=15)

        def press():
            try:
                start.wait()
                return confirmations.open_vote(clerk.person.credential, clerk.org, board)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(press) for _ in range(2)]
            left, right = [c.result(timeout=45) for c in calls]
        self.assertTrue(left)
        self.assertEqual(left, right)
        self.assertEqual(len(confirmations.askings(clerk.org)), 1)
        items = models.BoardConfirmationItem.objects.filter(thread_uuid=left)
        self.assertTrue(waiting)
        self.assertCountEqual(items.values_list("resource_id", "version_id"), waiting)

    def test_a_change_that_waited_for_a_renewal_is_refused(self):
        """A change of date that waited while the term was renewed is refused, and nothing is asked (181)."""
        clerk = opened()
        member = place(clerk, clerk.trustees[0])
        board = seats._board(clerk.lo)
        seat = next(s for s, m in board["held"] if m == member)
        today = database_now().date()

        def renew(days):
            return seats.renew_term(clerk.person, clerk.lo, board, member, seat, today + timedelta(days=days),
                                    False, members_chose_on=today)
        first = renew(90)
        waiting = Event()

        def on_read(execute, sql, params, many, context):
            if 'FROM "core_livingorganism"' in sql and 'FOR UPDATE' in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def press():
            try:
                with connection.execute_wrapper(on_read):
                    with seats._term_as_shown(clerk.lo, board, member, seat, str(first.pk), asking=clerk.person.credential):
                        return ask(clerk, "change", member, term_ends_on=today + timedelta(days=120))
            finally:
                connections.close_all()
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                second = renew(180)
                self.assertTrue(second)
                pending = pool.submit(press)
                self.assertTrue(waiting.wait(15))
            with self.assertRaises(seats.TermChanged):
                pending.result(timeout=30)
        self.assertFalse(models.BoardVoteSubject.objects.filter(living_organism=clerk.lo).exists())

    def test_a_person_who_may_no_longer_act_asks_nothing_about_a_term(self):
        """A press on a term by a person who can no longer act is answered as not found, and nothing is asked (181)."""
        clerk = opened()
        member = place(clerk, clerk.trustees[0])
        url = reverse("board_seat_term", args=[clerk.org, member])
        shown = clerk.client.get(url).context["shown"]
        with patch.object(discussion, "_actor", side_effect=discussion.DiscussionUnavailable):
            response = clerk.client.post(url, {"ask_board": "yes", "term_ends_on": "2031-01-05", "shown": shown})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(models.BoardVoteSubject.objects.filter(living_organism=clerk.lo).exists())

    def test_nobody_is_seated_once_the_offered_term_is_over(self):
        """A term that ends between the page's check and the decision seats nobody (182)."""
        clerk, offer, req = self.accepted_offer()
        service = seats._service()
        decide = service.decide_governance_seat

        def stale(command):
            # The day has arrived between the page check and the decision.
            clock.advance(timedelta(days=1))
            self.assertEqual(models.BoardSeatTerm.objects.get(membership_id=offer.membership_id).ends_on, database_now().date())
            return decide(command)
        with patch.object(seats, '_service', return_value=service), patch.object(service, 'decide_governance_seat', stale):
            with self.assertRaises((seats.OfferedTermOver, boards.SBGGovernanceRefused)):
                seats.seat(clerk.person.credential, clerk.lo, offer, req)
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists())
        self.assertNotIn((offer.seat_id, offer.membership_id), seats._board(clerk.lo)['held'])

    def test_an_acceptance_seats_nobody_on_a_later_offer(self):
        """An acceptance of an offer that was withdrawn seats nobody on the offer that replaced it (183)."""
        clerk, offer, req = self.accepted_offer()
        self.assertTrue(seats.withdraw(clerk.person, clerk.lo, offer.offer_uuid))
        replacement = seats.offer_seat(clerk.person, clerk.lo, offer.membership_id, members_chose_on=database_now().date(), no_term=True)
        self.assertEqual(offer.seat_id, replacement.seat_id)
        self.assertGreater(replacement.offered_at, req.recorded_at)
        with self.assertRaises((boards.SBGGovernanceRefused, S015AuthorityDenied)):
            seats.seat(clerk.person.credential, clerk.lo, offer, req)
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists())
        board = seats._board(clerk.lo)
        self.assertIn((replacement, None), seats._open_offers(clerk.lo, board))
        seats.accept(replacement.membership.identity.credential, clerk.lo, board, replacement)
        current = models.CircleJoinRequest.objects.filter(membership_id=offer.membership_id).latest('pk')
        self.assertNotEqual(current.pk, req.pk)
        seats.seat(clerk.person.credential, clerk.lo, replacement, current)
        self.assertIn((offer.seat_id, offer.membership_id), seats._board(clerk.lo)['held'])
