"""A recorded term, an offer nobody can be seated on, and one seat for each vote (direction 213, the final review)."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import board_seats, models
from src.intevia.services import circle_commands, cq
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards
from tests import cq_settings_support as ballots
from tests import test_board_seat_placement as placement
from tests import test_board_vote_subject as subjects
from tests import test_law_acts as laws
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class OpenBoardTests(TransactionTestCase):
    carried = subjects.BoardVoteSubjectTests.carried

    def setUp(self):
        """An open Board of three with one seat free, and two members who hold no seat."""
        subjects.BoardVoteSubjectTests.setUp(self)
        self.client = signed_in(self.founder)
        self.page = reverse("circle_page", args=[self.owner.organism_id, self.board["circle"].circle_uuid])
        self.address = reverse("board_seat_term", args=[self.owner.organism_id, self.trustee])

    def ends(self):
        rows = board_seats._terms(self.owner, self.board).get((self.seat, self.trustee), [])
        return rows[0].ends_on if rows else None

    def press(self, day, **more):
        return self.client.post(self.address, {"term_ends_on": day.isoformat(), "shown": self.client.get(self.address).context["shown"], **more})

    def test_a_recorded_end_date_changes_only_on_the_boards_vote_and_a_missing_one_is_filled_in(self):
        """Ruling XW1. The Coordinator fills in a missing date, though not with one that has passed. After that their
        press changes nothing, earlier or later, and the page says so first. The Board's carried vote changes it, once."""
        first, sooner = self.today + timedelta(days=900), self.today + timedelta(days=30)
        self.assertContains(self.press(self.today - timedelta(days=1)), "Give a day that has not passed", status_code=400)
        self.assertIsNone(self.ends())
        self.assertEqual(self.press(first).status_code, 302)
        self.assertEqual(self.ends(), first)
        self.assertContains(self.client.get(self.address), "a recorded end date is changed only by a vote of the Board")
        for day in (sooner, first + timedelta(days=1)):
            self.assertContains(self.press(day), "changed only by a vote of the Board", status_code=400)
        self.assertEqual(self.ends(), first)
        started = self.press(sooner, ask_board="yes")
        self.assertEqual(started.status_code, 302)
        subject = models.BoardVoteSubject.objects.get()
        for words in ("The Board changes when", board_seats._day(first), board_seats._day(sooner)):
            self.assertIn(words, subject.words)
        journey = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                       circle_uuid=self.board["circle"].circle_uuid, thread_uuid=subject.thread_uuid)
        ballot = ballots.open_motion(journey, cq.phase(**journey)["version"], self.people)
        result = ballots.settle(journey, ballot, self.people)["post_uuid"]
        self.assertIsNone(board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, sooner, False,
                                                 str(result)), "A vote on the date renews no term.")
        self.assertContains(self.client.get(self.address), "Change the date: the Board decided")
        self.assertEqual(self.press(first, decision=str(result)).status_code, 302)
        self.assertEqual(self.ends(), sooner, "The date is the one the trustees voted on.")
        self.assertContains(self.press(first, decision=str(result)), "changed only by a vote of the Board", status_code=400)
        self.assertContains(self.client.get(self.page), "by the Board&#x27;s decision")

    def test_an_older_vote_never_undoes_a_newer_term(self):
        """Commission 214. The Board says yes to one date, and the term is then renewed by the members. The older vote
        is offered nowhere, changes nothing when it is pressed, and its page says why. So is an older vote to end the seat."""
        first, older, newer = (self.today + timedelta(days=days) for days in (30, 60, 900))
        self.press(first)
        change = self.carried("change", self.trustee, term_ends_on=older)
        ending = self.carried("end", self.trustee, last_day=self.today)
        self.assertContains(self.client.get(self.address), "Change the date: the Board decided")
        self.press(newer, renew="yes", members_chose_on=self.today.isoformat())
        self.assertEqual(self.ends(), newer)
        self.assertNotContains(self.client.get(self.address), "the Board decided")
        self.assertEqual(self.press(older, decision=str(change)).status_code, 400)
        self.assertEqual(self.ends(), newer)
        end = reverse("board_seat_end", args=[self.owner.organism_id, self.trustee])
        self.assertNotContains(self.client.get(end), "the Board decided")
        self.client.post(end, {"reason": "decision", "decision": str(ending), "last_day": self.today.isoformat()})
        self.assertIn(self.trustee, {held for _, held in board_seats._board(self.owner)["held"]})
        for subject in models.BoardVoteSubject.objects.all():
            self.assertIn(board_seats.OVERTAKEN, " ".join(board_seats.outcome(self.owner.organism_id, subject.thread_uuid)))

    def test_the_boards_vote_ends_the_seat_once(self):
        """The Coordinator acts on the carried vote once, above the record of other ends, and the record says that the Board decided."""
        result = self.carried("end", self.trustee, last_day=self.today)
        end = reverse("board_seat_end", args=[self.owner.organism_id, self.trustee])
        page = self.client.get(end).content.decode()
        self.assertLess(page.index("End this seat: the Board decided"), page.index("Why did the seat end?"))
        sent = {"reason": "decision", "decision": str(result)}
        self.assertEqual([self.client.post(end, sent).status_code for _ in range(2)], [302, 404])
        served, = board_seats.served_before(self.owner, self.board)
        self.assertEqual((served["why"], str(served["result"])), ("The Board's decision", str(result)))

    def test_an_end_recorded_first_leaves_the_vote_nothing(self):
        """A trustee resigns after the Board's vote carried: the vote is offered nowhere again, and its Topic says why."""
        self.carried("end", self.trustee, last_day=self.today)
        self.client.post(reverse("board_seat_end", args=[self.owner.organism_id, self.trustee]),
                         {"reason": "resigned", "last_day": self.today.isoformat()})
        self.assertEqual(board_seats.served_before(self.owner, self.board)[0]["why"], "They resigned")
        self.assertEqual(board_seats.decisions(self.owner, self.board, self.founder, "end", self.trustee), [])
        self.assertEqual(board_seats.carried_seat_votes(self.owner, self.board, self.founder), [])
        lines = board_seats.outcome(self.owner.organism_id, models.BoardVoteSubject.objects.get().thread_uuid)
        self.assertEqual(lines[1:], ["The vote carried.", board_seats.SEAT_ENDED])

    def test_a_renewal_that_finishes_while_the_seat_is_being_ended_keeps_the_trustee(self):
        """Commission 215. The page to end the seat is read, on the Board's older vote and then on a term that is over. A
        renewal is recorded before the seat's end is written. Both are read again under the lock, and the trustee stays."""
        end = reverse("board_seat_end", args=[self.owner.organism_id, self.trustee])
        newer, says = self.today + timedelta(days=900), board_seats._end_as_it_stands
        for reason, said in (("decision", board_seats.NEEDS_END_DECISION), ("term", board_seats.TERM_RUNNING)):
            with self.subTest(reason=reason):
                sent = {"reason": reason, "last_day": self.today.isoformat()}
                if reason == "decision":
                    sent["decision"] = str(self.carried("end", self.trustee, last_day=self.today))
                else:
                    board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, self.today, False)

                def renewed_first(*about):
                    board_seats.renew_term(self.founder, self.owner, self.board, self.trustee, self.seat, newer, False,
                                           members_chose_on=self.today)
                    return says(*about)
                with patch.object(board_seats, "_end_as_it_stands", renewed_first):
                    self.assertContains(self.client.post(end, sent, follow=True), escape(said))
                self.assertIn(self.trustee, {held for _, held in board_seats._board(self.owner)["held"]})
        self.assertEqual(self.client.post(end, sent | {"reason": "notice"}).status_code, 302)
        self.assertIn(self.trustee, {held for _, held in board_seats._board(self.owner)["held"]}, "Only their own notice.")

    def test_two_presses_to_end_a_seat_ask_the_board_once(self):
        """The same press twice: one question, and the second press leads to it."""
        end = reverse("board_seat_end", args=[self.owner.organism_id, self.trustee])
        for _ in range(2):
            answer = self.client.post(end, {"start_vote": "yes", "last_day": self.today.isoformat()})
        subject = models.BoardVoteSubject.objects.get(act="end")
        self.assertIn(str(subject.thread_uuid), answer.url)

    def test_a_second_press_opens_the_question_that_is_there_and_an_old_page_asks_nothing(self):
        """The same press twice, or another date while the Board is still being asked: one question, and the second press leads to it."""
        self.press(self.today + timedelta(days=30))
        old = self.client.get(self.address).context["shown"]
        self.press(self.today + timedelta(days=60), ask_board="yes")
        subject = models.BoardVoteSubject.objects.get()
        for days in (60, 90):
            again = self.press(self.today + timedelta(days=days), ask_board="yes")
            self.assertIn(str(subject.thread_uuid), again.url)
        self.assertEqual(models.BoardVoteSubject.objects.count(), 1)
        board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, self.today + timedelta(days=400), False)
        late = self.client.post(self.address, {"term_ends_on": (self.today + timedelta(days=90)).isoformat(), "shown": old, "ask_board": "yes"})
        self.assertContains(late, "has changed since this page was shown", status_code=400)

    def test_a_renewal_that_was_over_before_the_members_chose_is_refused_and_the_seat_stands(self):
        """The new term ended five days before the members' choice. It was recorded, the page said the term had ended,
        and the seat could be ended on it. Now it is refused, and so is a vote for a new term that ends today."""
        first = self.today + timedelta(days=30)
        self.press(first)
        for ends in (self.today - timedelta(days=5), self.today):
            self.assertContains(self.press(ends, renew="yes", members_chose_on=self.today.isoformat()),
                                board_seats.ENDS_BEFORE_CHOSEN, status_code=400)
            self.assertContains(self.press(ends, renew="yes", ask_board="yes"), board_seats.ENDS_TOO_SOON, status_code=400)
        self.assertEqual(self.ends(), first)
        self.assertEqual(models.BoardVoteSubject.objects.count(), 0)
        self.press(first + timedelta(days=1), renew="yes", members_chose_on=self.today.isoformat())
        self.assertEqual(self.ends(), first + timedelta(days=1))

    def test_two_votes_to_fill_seats_never_take_one_seat(self):
        """One seat is free. The Board is asked to fill it with one member; a second question is not started, and the
        page does not offer it. Once the first is withdrawn the seat can be asked about again."""
        other = models.OrganismMembership.objects.get(living_organism=self.owner, identity=laws.add_member(self.owner)).pk
        offer = reverse("board_seat_offer_make", args=[self.owner.organism_id])
        self.assertContains(self.client.get(self.page), board_seats.ASK["fill"])
        self.client.post(offer, {"member": self.member.pk, "no_term": "yes", "start_vote": "yes"})
        page = self.client.get(self.page)
        self.assertNotContains(page, board_seats.ASK["fill"])
        self.assertContains(page, board_seats.SPOKEN_FOR)
        self.client.post(offer, {"member": other, "no_term": "yes", "start_vote": "yes"})
        first, = models.BoardVoteSubject.objects.filter(act="fill")
        cq.withdraw(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                    circle_uuid=self.board["circle"].circle_uuid, thread_uuid=first.thread_uuid, request_uuid=uuid4())
        self.assertIn("The question was withdrawn", " ".join(board_seats.outcome(self.owner.organism_id, first.thread_uuid)))
        self.client.post(offer, {"member": other, "no_term": "yes", "start_vote": "yes"})
        self.assertEqual(models.BoardVoteSubject.objects.filter(act="fill", membership_id=other).count(), 1)

    def test_a_second_placement_is_withdrawn_once_the_board_has_three_again(self):
        """The Board falls to two. Two members are placed and both accept. Seating the first makes three, so main seats
        nobody on the second. The page says so, and the offer can be withdrawn."""
        other = laws.add_member(self.owner)
        second = models.OrganismMembership.objects.get(living_organism=self.owner, identity=other)
        placement.PlacementTests.falls_to_two(self)
        made = [board_seats.offer_seat(self.founder, self.owner, member.pk, no_term=True) for member in (self.member, second)]
        for person, offer in zip((self.candidate, other), made):
            board_seats.accept(person.credential, self.owner, board_seats._board(self.owner), offer)
        press = [reverse("board_seat_confirm", args=[self.owner.organism_id, offer.offer_uuid]) for offer in made]
        for address in press:
            self.client.post(address)
        self.assertEqual(len(board_seats._board(self.owner)["held"]), 3)
        self.assertNotContains(self.client.get(self.page), "Seat this trustee")
        self.client.post(press[1], {"press": "withdraw"})
        self.assertEqual(board_seats._open_offers(self.owner, board_seats._board(self.owner)), [])

    def test_a_term_that_ends_today_is_over_today_in_every_place(self):
        """The trustee's line, the home page's notice and the page that ends the seat all say the same thing."""
        address = reverse("board_seat_end", args=[self.owner.organism_id, self.trustee])
        board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, self.today + timedelta(days=9), False)
        self.assertNotContains(self.client.get(address), "was not renewed")
        board_seats.record_term(self.founder, self.owner, self.board, self.trustee, self.seat, self.today, False)
        row = next(row for row in board_seats.trustees(self.owner, self.board, self.today, True, None, self.founder)
                   if row["term"].get("ends_on"))
        self.assertEqual((row["term"].get("ended"), row["end_label"]), (True, "End this seat"))
        ending = self.client.get(address)
        self.assertContains(ending, "Their term ended and was not renewed")
        self.assertContains(ending, "Term ends today, " + board_seats._day(self.today))
        self.assertContains(self.client.get(reverse("organisation_home", args=[self.owner.organism_id])),
                            "Renew the term, or end the seat.")

    def test_meeting_only_seats(self):
        """A meeting-only Board can still record the members' choice and a trustee can give notice."""
        from core import outside_meeting
        org = self.owner.organism_id
        url = outside_meeting.link(org)
        seen = self.client.get(url + "?change=1").context["seen"]
        self.assertEqual(self.client.post(url, dict(seen=seen, answer="NO", clause="9")).status_code, 302)
        self.press(self.today + timedelta(days=60))
        end = reverse("board_seat_end", args=[org, self.trustee])
        for path, action in ((self.page, "fill"), (end, "end"), (self.address, "change"),
                             (self.address + "?renew=yes", "renew")):
            with self.subTest(action=action):
                page = self.client.get(path)
                self.assertNotContains(page, escape(board_seats.ASK[action]))
                self.assertContains(page, "INTEVIA cannot hold a vote at a meeting yet.")
        page = self.client.get(self.page)
        self.assertNotContains(page, board_seats.BY_VOTE)
        self.assertContains(page, "Where the members choose")
        mine = models.OrganismMembership.objects.get(living_organism=self.owner, identity=self.founder)
        own = reverse("board_seat_end", args=[org, mine.pk])
        self.assertContains(self.client.get(own), "Give my notice")
        # Direction 513. A trustee who is no Coordinator had this page open before the answer changed. The press says why.
        seats = dict(models.OrganismMembership.objects.filter(living_organism=self.owner).values_list("pk", "identity"))
        held = [member for _, member in board_seats._board(self.owner)["held"] if member != mine.pk]
        trustee = signed_in(models.Identity.objects.get(pk=seats[held[0]]))
        theirs = reverse("board_seat_end", args=[org, held[1]])
        stale = trustee.post(theirs, {"reason": "decision", "start_vote": "yes", "last_day": self.today.isoformat()}, follow=True)
        for shown in (stale, trustee.get(theirs)):
            self.assertContains(shown, "The trustees can decide only at a meeting.")
            self.assertNotContains(shown, escape(board_seats.ASK["end"]))
        self.assertFalse(models.BoardVoteSubject.objects.filter(living_organism=self.owner, act="end").exists())
        # A Coordinator's page says the same where the vote would stand, and never an empty value.
        self.assertNotContains(self.client.get(theirs), ">None<")
        # An older vote's Topic no longer sends the reader to a button that is not there.
        said = board_seats._said_now(org, "The question was withdrawn. The Board can be asked again from the Board's page.")
        self.assertEqual(said, "The question was withdrawn. " + outside_meeting.MEETING_ONLY)

    def test_the_boards_page_offers_only_votes_that_can_be_used(self):
        """A vote carried on words that are not INTEVIA's own chooses nobody, so the page has no button for it."""
        self.carried("fill", self.member.pk, no_term=True)
        self.assertContains(self.client.get(self.page), "The Board chose")
        models.BoardVoteSubject.objects.update(words="Other words.")
        self.assertNotContains(self.client.get(self.page), "The Board chose")


@override_settings(ALLOWED_HOSTS=["testserver"])
class OfferBeforeOpeningTests(TransactionTestCase):
    def test_an_offer_accepted_before_the_board_opened_is_withdrawn_and_the_seat_and_person_are_free(self):
        """A member accepts; then the Board opens. Main seats nobody on that offer now. The page says so and offers no
        "Seat this trustee". The Coordinator withdraws it, and the same person is seated on a new offer."""
        owner, founder = laws.ordinary_birth(board_seats=4)
        circle = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        person = laws.add_member(owner)
        member = models.OrganismMembership.objects.get(living_organism=owner, identity=person)
        offer = board_seats.offer_seat(founder, owner, member.pk, no_term=True)
        board_seats.accept(person.credential, owner, board_seats._board(owner), offer)
        for number in (2, 3):
            boards.seat_trustee(owner, founder, circle, number)
        scope = dict(credential=founder.credential, organism_uuid=owner.organism_id)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, changes={"enabled": True, "clarity_stage": False}, request_uuid=uuid4())
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        client, address = signed_in(founder), reverse("circle_page", args=[owner.organism_id, circle.circle_uuid])
        press = reverse("board_seat_confirm", args=[owner.organism_id, offer.offer_uuid])
        client.post(press)
        self.assertEqual(len(board_seats._board(owner)["held"]), 3, "Main seats nobody on this offer once the Board is open.")
        page = client.get(address)
        self.assertNotContains(page, "Seat this trustee")
        self.assertContains(page, "nobody can be seated on it")
        self.assertContains(client.post(press, {"press": "withdraw"}, follow=True), "is withdrawn. Nobody was seated")
        page = client.get(address)
        self.assertContains(page, "The offer of a seat to")
        self.assertNotContains(page, "declined a seat")
        again = board_seats.offer_seat(founder, owner, member.pk, members_chose_on=database_now().date(), no_term=True)
        board = board_seats._board(owner)
        board_seats.accept(person.credential, owner, board, again)
        (_, request), = board_seats._open_offers(owner, board)
        board_seats.seat(founder.credential, owner, again, request)
        self.assertIn(member.pk, {held for _, held in board_seats._board(owner)["held"]})

    def test_the_smallest_board_is_read_from_the_law_in_force(self):
        """The constitution in force asks for at least four trustees. The founding answers hold no number. The page that
        ends a seat, the Board's page and the member's offer all say four."""
        owner, founder = laws.ordinary_birth(board_seats=5, board_minimum=4)
        circle = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        for number in (1, 2, 3):
            boards.seat_trustee(owner, founder, circle, number)
        board = board_seats._board(owner)
        self.assertIn("needs at least 4", board_seats.below_smallest(owner, board) or "")
        board_seats.end_seat(founder.credential, owner, board, board["held"][0][1], "notice", database_now().date())
        person = laws.add_member(owner)
        offer = board_seats.offer_seat(founder, owner, models.OrganismMembership.objects.get(
            living_organism=owner, identity=person).pk, no_term=True)
        self.assertContains(signed_in(founder).get(reverse("circle_page", args=[owner.organism_id, circle.circle_uuid])),
                            "It can vote once four have taken their seats.")
        self.assertContains(signed_in(person).get(reverse("board_seat_offer", args=[owner.organism_id, offer.offer_uuid])),
                            "It can vote once four have taken their seats.")
