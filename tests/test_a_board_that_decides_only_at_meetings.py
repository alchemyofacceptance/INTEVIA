from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation as confirmation, board_meetings as meetings, first_business, meeting_agenda, meeting_vote as vote
from core import meeting_leader as leaders, meeting_rules as rules, models, rules_in_force, whose_rules
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services import cq, cq_reads, discussion
from src.intevia.services.clock import database_now
from tests import test_collective_voice as voice
from tests.test_board_discussion_count import board_with_clause
from tests.test_first_business import MAJORITY
from tests.test_board_meeting import together
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, INTEVIA_FIRST_BUSINESS=True,
                   ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=voice.FIXTURE_HASHERS)
class AtAMeeting(TransactionTestCase):
    def meet(self, here):
        m = meetings.call(self.lo, self.people[0], uuid4(), "Board meeting", database_now() + self.wait)
        together(m, here)
        choice = leaders.propose(m, here[0], self.people[1], leaders.status(m, here[0])["mark"])
        for person in here[:len(here) // 2 + 1]:
            leaders.answer(m, person, choice.pk, True)
        items = m.agenda.items
        for action in ("serve", "finish"):
            meeting_agenda.serve(m, self.people[1], models.MeetingAgenda.objects.get(meeting=m).revision, action, items.get().pk)
        return m

    def test_such_a_board_confirms_its_constitution_at_a_meeting_and_every_trustee_must_vote_for(self):
        """The question waits for a meeting; no vote opens while a trustee is away; one vote against confirms nothing; every vote for confirms."""
        from datetime import timedelta
        self.wait = timedelta(minutes=10)
        self.lo, scope, self.people, board = board_with_clause([("majority", MAJORITY)], seats=4, check_page=True)
        org, (founder, chair, third, away) = self.lo.organism_id, self.people
        models.VotingRuleCheck.objects.create(living_organism=self.lo, body="BOARD", line="outside", checked_by=founder,
                                              checked_at=database_now(), rule={"answer": "NO"}, clause_number="18")
        client = signed_in(founder)
        for line in rules.USUAL:
            rule = rules.overview(self.lo, founder)[line]
            minute = dict(minute="Board minute 6", minute_on=database_now().date()) if rule["unclear"] else {}
            rules.confirm(self.lo, founder, line, rule["mark"], **minute)
            rules.agree(self.lo, chair, line, rules.overview(self.lo, chair)[line]["mark"])
        ask = lambda: signed_in(founder).post(reverse("board_confirmation_ask", args=[org]))
        self.assertEqual(ask().status_code, 303)
        ready = confirmation.prepared(org)
        self.assertEqual(ask().status_code, 303)
        self.assertEqual(ready["thread"], confirmation.prepared(org)["thread"], "A second press asks nothing twice.")
        page = client.get(reverse("discussion_topic", args=[org, board.circle_uuid, ready["thread"]]))
        self.assertContains(page, confirmation.AT_A_MEETING)
        self.assertContains(page, "A meeting can vote by it.")

        def answers(m, thread, version, last):
            key = uuid4()
            meeting_agenda.take_motion(m, chair, thread, version, key)
            x = models.MeetingMotion.objects.get(request_uuid=key)
            round_id = vote.prepare(x, chair, vote.preview(x, chair), uuid4())
            for person in self.people:
                vote.respond(x, person, version, uuid4(), "CONFIRM", round_id=round_id)
            ballot = vote.ballot_status(x, chair)["ballot"]
            for person, choice in zip(self.people, ("QUALIFIED", "QUALIFIED", "QUALIFIED", last)):
                vote.answer(x, person, ballot, choice, uuid4())
            table = models.MeetingAgendaItem.objects.get(motion=x)
            meeting_agenda.serve(m, chair, table.agenda.revision, "finish", table.pk)
            return confirmation.rounds_of([thread])[0]

        m = self.meet([founder, chair, third])
        key = uuid4()
        meeting_agenda.take_motion(m, chair, ready["thread"], ready["version"], key)
        x = models.MeetingMotion.objects.get(request_uuid=key)
        review = vote.preview(x, chair)
        self.assertEqual(review["plan"]["needed"], 4)
        with self.assertRaisesMessage(rules.Refused, cq.MESSAGES["CQ_ROOM_FEW"]):
            vote.prepare(x, chair, review, uuid4())
        with self.assertRaisesMessage(rules.Refused, cq.MESSAGES[first_business.CODE]):
            other, _, post = voice_topic(scope | {"circle_uuid": board.circle_uuid, "credential": third.credential})
            with vote.taking():
                vote.bind(m, vote.admit(m, chair, uuid4()), other["thread_uuid"], post["version"], uuid4())
        advance(timedelta(hours=13))
        vote.catch_up(chair.credential)
        self.assertIsNone(confirmation.rounds_of([ready["thread"]])[0]["result"], "The meeting ended. The question went back to the Board.")
        m = self.meet(self.people)
        ended = answers(m, ready["thread"], ready["version"], "NOT_QUALIFIED")
        self.assertEqual((ended["result"]["carried"], ended["altered"]), (False, False))
        self.assertIsNone(first_business.standing(self.lo))
        self.assertEqual(ask().status_code, 303)
        again = confirmation.prepared(org)
        self.assertNotEqual(again["thread"], ready["thread"])
        ended = answers(m, again["thread"], again["version"], "QUALIFIED")
        self.assertEqual((ended["result"]["carried"], ended["altered"]), (True, False))
        self.assertTrue(any(line["confirmed"] for line in rules_in_force.read(self.lo)))
        self.assertFalse(confirmation.waiting(org))
        answers(m, other["thread_uuid"], post["version"], "QUALIFIED")
        made, = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE'", [other["thread_uuid"]])
        record = cq_reads.result_post(credential=away.credential, organism_uuid=org, circle_uuid=board.circle_uuid,
                                      thread_uuid=other["thread_uuid"], result_uuid=made["act_uuid"], governance_only=True, detail=True)
        self.assertEqual(whose_rules.of_result(self.lo, record), "", "The rules of Discussion did not count this vote.")

    def test_a_question_put_forward_after_the_answer_changed_says_nothing_untrue(self):
        """The Board may vote in Discussion after all: two presses put the waiting question forward once, and its words do not say that the trustees vote only at a meeting."""
        lo, _, people, board = board_with_clause([("majority", MAJORITY)], seats=4, check_page=True)
        org, founder = lo.organism_id, people[0]
        say = lambda answer: models.VotingRuleCheck.objects.create(
            living_organism=lo, body="BOARD", line="outside", checked_by=founder, checked_at=database_now(),
            rule={"answer": answer}, clause_number="18")
        ask = lambda: self.assertEqual(signed_in(founder).post(reverse("board_confirmation_ask", args=[org])).status_code, 303)
        say("NO")
        ask()
        thread = confirmation.prepared(org)["thread"]
        say("YES")
        ask()
        ask()
        self.assertEqual(models.BoardConfirmationItem.objects.values("thread_uuid").distinct().count(), 1)
        self.assertEqual(discussion._rows("SELECT count(*) AS n FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'",
                                          [thread])[0]["n"], 1)
        page = signed_in(people[2]).get(reverse("discussion_topic", args=[org, board.circle_uuid, thread]))
        self.assertContains(page, "If that has changed, they vote here.")
        self.assertNotContains(page, "Your trustees decide only at a meeting.")


def voice_topic(scope):
    from tests.test_board_discussion_count import BoardDiscussionCountTests
    return BoardDiscussionCountTests("test_the_default_counts_silent_and_conflicted_trustees").topic(scope)
