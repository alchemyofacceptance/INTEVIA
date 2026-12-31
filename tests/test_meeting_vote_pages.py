from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.template.loader import render_to_string

from core import board_meeting_pages, board_meetings as meet, meeting_vote as vote, meeting_vote_pages as pages, models
from src.intevia.services import discussion_posts as posts
from intevia.test_postgresql_backend.clock import advance_to
from tests.test_meeting_open import Ballot
from tests.test_uc1_office_page import signed_in
from tests.test_meeting_count import CAST, words


class VotePageDrawingTests(SimpleTestCase):
    def test_status_words(self):
        """Clarity distinguishes unanswered, clear, questions and absence without a conflict reason."""
        state = dict(seats=[1, 2, 3, 4], present=[1, 2, 3], eligible=[dict(person=i) for i in (1, 2, 3)],
                     confirmed=[dict(person=1)], questions=[dict(member=dict(person=2))], conflicts=[])
        rows = pages._people(state, {1: "A", 2: "B", 3: "C", 4: "D"})
        self.assertEqual([r["response"] for r in rows], ["Clear", "Has a question", "Has not answered", "Not present"])

    def test_vote_form(self):
        """The unsubmitted choice is checked before the separate send action is shown."""
        html = render_to_string("core/components/meeting_motion_vote.html", dict(
            meeting_url="/meeting/", vote=dict(phase="VOTING", original=True, tokens={"check_vote": "test"},
                                               choices=list(pages.CHOICES.items())[:2])))
        self.assertIn("Check my vote", html)
        self.assertNotIn("Send my vote", html)
        self.assertNotIn(">Abstain<", html)

    def test_count_floors(self):
        """The count offer requires both presence and answer floors."""
        held = dict(may_call=True, present=2, answered=3, needed=3)
        self.assertIn("present", pages._count_reason(held))
        self.assertIn("answer", pages._count_reason(held | {"present": 3, "answered": 2}))
        self.assertEqual(pages._count_reason(held | {"present": 3}), "")

    def test_tie_no_split(self):
        """The pending casting page shows the clause but no tally or casting command."""
        html = render_to_string("core/components/meeting_motion_vote.html", dict(vote=dict(
            phase="AWAITING_CAST", casting="The Chair has a casting vote.",
            clauses=[dict(number="15", words="The Chair has a casting vote.")],
            frozen={"qualified": 1234, "not_qualified": 4321})))
        self.assertIn("Clause 15", html)
        self.assertNotIn("1234", html)
        self.assertNotIn("4321", html)
        self.assertNotIn("<form", html)


    def test_cast_projection(self):
        """Only offered directions and the bound holder reach the casting page."""
        from types import SimpleNamespace
        offer = dict(holder=2, name="Trustee B", due="2026-12-30T12:00:00+00:00", reason=None,
                     tie=uuid4(), ballot=uuid4(), choices=["QUALIFIED"], rule=1, agreement=2,
                     clauses=[{"clause": 1}], figures={"qualified": 1234, "not_qualified": 4321})
        page = dict(phase="AWAITING_CAST", commands={})
        with patch.object(pages.meeting_casting, "offer", return_value=offer):
            pages._casting_page(None, SimpleNamespace(pk=2), offer["ballot"], page)
        self.assertEqual(page["cast_choices"], [("QUALIFIED", "For")])
        self.assertNotIn("figures", page)
        page["tokens"] = {"check_cast": "test"}
        html = render_to_string("core/components/meeting_motion_vote.html", dict(vote=page))
        self.assertIn("Trustee B has the casting vote.", html)
        self.assertIn("Check my casting vote", html)
        self.assertNotIn("1234", html)
        self.assertNotIn("> Against<", html)


    def test_cast_result_note(self):
        """The admitted result supplies the same casting sentence without changing the frozen tally."""
        from src.intevia.services import cq_reads
        rule = dict(total="SEATED_AT_CLOSE", threshold_base="VOTES_CAST", threshold="MAJORITY")
        for direction, reason, kind, sentence in (
            ("QUALIFIED", None, "QUALIFIED", "A separate casting decision was recorded For."),
            ("NOT_QUALIFIED", None, "NOT_QUALIFIED_VOTE", "A separate casting decision was recorded Against."),
            (None, "EXPIRED", "NOT_QUALIFIED_TIE", "No casting vote was used."),
        ):
            with self.subTest(kind=kind):
                count = dict(kind=kind, board_total=4, eligible=4, participated=4, qualified=2,
                             not_qualified=2, abstained=0, required=2)
                row = cq_reads._present(dict(count=count.copy(), ballot="vote", board_rule=rule,
                    invalid_provisions=None, reporting_rule={"value": "TOTALS_ONLY"}, participants=[],
                    casting_direction=direction, casting_reason=reason))
                self.assertIn(sentence, row["casting_decision"])
                self.assertIn(row["casting_decision"], row["markdown"])
                self.assertEqual(row["count"], count)
                self.assertNotIn("participants", row)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class MeetingVotePageTests(Ballot, TransactionTestCase):
    def start(self, **options):
        self.room(**options)
        self.plain_url = reverse("board_meeting", args=[self.lo.organism_id, self.m.meeting_uuid])
        self.url = self.plain_url + "?tab=business"
        self.status_url = reverse("board_meeting_status", args=[self.lo.organism_id, self.m.meeting_uuid])
        self.clients = [signed_in(p) for p in self.people]

    def card(self, response):
        return response.context["current_motions"][0]["vote"]

    def form(self, n, action):
        page = self.clients[n].get(self.url)
        return dict(action=action, shown=self.card(page)["tokens"][action])

    def press(self, n, action, **other):
        return self.clients[n].post(self.url, self.form(n, action) | other)

    def approve(self):
        page = self.press(1, "prepare_motion")
        self.assertEqual(page.status_code, 200)
        self.round = self.view()["head"]

    def open_page_ballot(self, **options):
        self.start(**options)
        self.approve()
        for n in range(len(self.here)):
            self.assertEqual(self.press(n, "clear_motion").status_code, 200)
        self.ballot = self.view()["head"]
        self.assertEqual(self.view()["phase"], "VOTING")

    def checked(self, n, choice="QUALIFIED"):
        response = self.press(n, "check_vote", vote_choice=choice)
        self.assertContains(response, "Send my vote")
        return dict(action="send_vote", shown=self.card(response)["checked"]["token"])

    def test_prepare_leader(self):
        """Only the leader can confirm the review of the exact wording and the eight rules."""
        self.start()
        page = self.clients[1].get(self.url)
        self.assertContains(page, "Open on Saturdays")
        self.assertContains(page, "Confirm and ask for clarity")
        self.assertEqual(len(self.card(page)["terms"]), 8)
        grant = self.form(1, "prepare_motion")
        self.assertNotContains(self.clients[0].get(self.url), "Confirm and ask for clarity")
        self.assertEqual(self.clients[0].post(self.url, grant).status_code, 409)
        self.assertEqual(self.view()["phase"], "PREPARATION")
        self.assertEqual(self.clients[1].post(self.url, grant).status_code, 200)
        self.assertEqual(self.view()["phase"], "CLARITY")

    def test_changed_words(self):
        """The displayed review cannot approve an edited opening post."""
        self.start()
        grant = self.form(1, "prepare_motion")
        posts.edit_post(**self.j, category_uuid=self.category, post_uuid=self.post, predecessor=self.v,
                        request_uuid=uuid4(), markdown="Open on Sundays")
        response = self.clients[1].post(self.url, grant)
        self.assertContains(response, "Nothing changed", status_code=409)
        self.assertContains(response, "Open on Sundays", status_code=409)
        self.assertEqual(self.view()["phase"], "PREPARATION")

    def test_question(self):
        """Only the questioner clears their question, and the last clear opens the ballot automatically."""
        self.start()
        self.approve()
        question = self.form(2, "question_motion")
        self.assertEqual(self.clients[0].post(self.url, question).status_code, 409)
        page = self.clients[2].post(self.url, question)
        self.assertContains(page, "Has a question")
        clear = self.form(2, "clear_motion")
        self.assertEqual(self.clients[0].post(self.url, clear).status_code, 409)
        self.assertEqual(self.press(0, "clear_motion").status_code, 200)
        self.assertEqual(self.press(1, "clear_motion").status_code, 200)
        self.assertEqual(self.view()["phase"], "CLARITY")
        opened = self.clients[2].post(self.url, clear)
        self.assertContains(opened, "Check my vote")
        self.assertNotContains(opened, "Open vote")
        self.assertEqual(self.view()["phase"], "VOTING")

    def test_withdraw(self):
        """Only the leader can withdraw during preparation or clarity."""
        self.start()
        self.approve()
        grant = self.form(1, "withdraw_motion")
        self.assertEqual(self.clients[0].post(self.url, grant).status_code, 409)
        self.assertEqual(self.view()["phase"], "CLARITY")
        self.assertEqual(self.clients[1].post(self.url, grant).status_code, 200)
        self.assertEqual(self.view()["phase"], "WITHDRAWN")

    def test_vote_two_presses(self):
        """Only the signed voter may send their checked choice and the receipt is their own."""
        self.open_page_ballot()
        grant = self.checked(0)
        self.assertIsNone(vote.ballot_status(self.x, self.a)["mine"])
        self.assertEqual(self.clients[1].post(self.url, grant).status_code, 409)
        sent = self.clients[0].post(self.url, grant)
        self.assertContains(sent, "Your vote was sent.")
        self.assertEqual(vote.ballot_status(self.x, self.a)["mine"], "QUALIFIED")
        self.assertIsNone(vote.ballot_status(self.x, self.b)["mine"])
        self.assertNotContains(self.clients[1].get(self.url), "Your vote: For.")

    def test_late(self):
        """A confirmed trustee arriving after opening cannot check or send a vote."""
        self.open_page_ballot(size=4, late=1)
        h = meet.say_here(self.m, self.people[-1])
        meet.confirm(self.m, self.b, h.pk)
        late = self.clients[-1].get(self.url)
        self.assertContains(late, "You can vote on the next motion.")
        self.assertNotContains(late, "Check my vote")
        self.assertEqual(self.clients[-1].post(self.url, self.checked(0)).status_code, 409)
        self.assertIsNone(vote.ballot_status(self.x, self.people[-1])["mine"])

    def test_abstention(self):
        """Abstain is offered and recorded only when the checked rule permits it."""
        with words("The trustees may abstain."):
            self.open_page_ballot()
            grant = self.checked(0, "ABSTAIN")
            self.assertContains(self.clients[0].post(self.url, grant), "Your vote: Abstain.")
            self.assertEqual(vote.ballot_status(self.x, self.a)["mine"], "ABSTAIN")

    def test_switch(self):
        """The detail, status and commands are all unavailable while the switch is off."""
        self.start()
        grant = self.form(1, "prepare_motion")
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertEqual(self.clients[1].get(self.url).status_code, 404)
            self.assertEqual(self.clients[1].get(self.status_url).status_code, 404)
            self.assertEqual(self.clients[1].post(self.url, grant).status_code, 404)
        self.assertEqual(self.view()["phase"], "PREPARATION")


    def count_preview(self):
        response = self.press(1, "check_count")
        self.assertContains(response, "Who will lose the chance to answer")
        return response, dict(action="count_now", shown=self.card(response)["count_checked"])

    def test_count_leader(self):
        """Only the leader may confirm an early count after reading who will lose the chance to answer."""
        self.open_page_ballot(size=5)
        for p in self.people[:3]:
            self.cast(p)
        grant = self.form(1, "check_count")
        self.assertEqual(self.clients[0].post(self.url, grant).status_code, 409)
        preview, form = self.count_preview()
        self.assertEqual(len(self.card(preview)["count_offer"]["unanswered"]), 2)
        self.assertEqual(self.clients[0].post(self.url, form).status_code, 409)
        self.assertEqual(self.view()["phase"], "VOTING")
        result = self.clients[1].post(self.url, form)
        self.assertContains(result, "Carried.")
        self.assertContains(result, "3 For · 0 Against")
        self.assertEqual(self.view()["phase"], "RESULT")

    def test_count_too_few(self):
        """A once-valid count confirmation refuses once too few eligible trustees remain present."""
        with words("The quorum is three trustees."):
            self.open_page_ballot(size=4)
            self.cast(self.a)
            self.cast(self.b)
            self.assertNotContains(self.clients[1].get(self.url), "Count now")
            self.assertEqual(self.clients[1].post(self.url, {"action": "count_now"}).status_code, 409)
            self.assertEqual(self.view()["phase"], "VOTING")
            self.cast(self.c)
            _, form = self.count_preview()
            meet.leave(self.m, self.people[0], self.arrivals[0].pk)
            meet.leave(self.m, self.people[3], self.arrivals[3].pk)
            response = self.clients[1].post(self.url, form)
            self.assertContains(response, "Nothing changed", status_code=409)
            self.assertContains(response, "At least 3 eligible trustees must be present", status_code=409)
            self.assertEqual(self.view()["phase"], "VOTING")

    def test_count_changed_unanswered(self):
        """A further answer invalidates the displayed consequences without counting early."""
        self.open_page_ballot(size=5)
        for p in self.people[:2]:
            self.cast(p)
        _, form = self.count_preview()
        self.cast(self.c)
        self.assertContains(self.clients[1].post(self.url, form), "Nothing changed", status_code=409)
        self.assertEqual(self.view()["phase"], "VOTING")

    def test_running_split_not_projected(self):
        """An open vote exposes only participation, never a running split even in its hidden forms or poll."""
        self.open_page_ballot(size=4)
        self.cast(self.a, "NOT_QUALIFIED")
        page = self.clients[1].get(self.url)
        self.assertContains(page, "1 of 4 have answered.")
        self.assertNotContains(page, "1 Against")
        self.assertNotContains(page, "0 For")
        view = self.card(page)
        self.assertIsNone(view["mine"])
        self.assertFalse({"tally", "result", "frozen", "qualified", "not_qualified", "votes_for", "against"} & view.keys())
        for action, token in view["tokens"].items():
            decoded = board_meeting_pages._read_token(self.m, self.b, action, token)
            self.assertNotIn("NOT_QUALIFIED", str(decoded))
            self.assertNotIn("QUALIFIED", str(decoded))
        self.assertEqual(set(self.clients[1].get(self.status_url).json()), {"mark"})

    def test_deadline_few_answers(self):
        """After the deadline refresh records a no-decision result with the answer floor that was not met."""
        with words("The quorum is three trustees."):
            self.open_page_ballot()
            self.cast(self.a)
            self.cast(self.b)
            advance_to(self.m.starts_at + timedelta(hours=13))
            # The first sign-in no longer holds after eight hours.
            page = signed_in(self.a).get(self.url)
            self.assertContains(page, "This vote needed 3 answers and received 2.")
            self.assertEqual(self.view()["phase"], "RESULT")

    def test_equal_waits(self):
        """A trustee without the casting right reads the clause and no split or casting choice."""
        with words(CAST):
            self.open_page_ballot(size=4)
            for p in self.people[:2]:
                self.cast(p)
            for p in self.people[2:]:
                self.cast(p, "NOT_QUALIFIED")
            page = self.clients[0].get(self.url)
            self.assertContains(page, "a casting vote is awaited")
            self.assertContains(page, "Clause 15")
            self.assertNotContains(page, "2 For")
            self.assertNotContains(page, "Send my vote")
            self.assertNotContains(page, "Confirm and count now")
            self.assertNotContains(page, "Close meeting")
            self.assertEqual(self.card(page)["commands"], {})
            self.assertNotContains(page, "Check my casting vote")

    def test_path_questions_and_count(self):
        """The path contains question asked, cleared, opening and counting moments and Topic links."""
        self.start()
        self.approve()
        self.press(2, "question_motion")
        self.press(0, "clear_motion")
        self.press(1, "clear_motion")
        self.press(2, "clear_motion")
        self.ballot = self.view()["head"]
        for p in self.people:
            self.cast(p)
        page = self.clients[1].get(self.url)
        history = page.context["history"]
        for words_ in ("raised a question", "who asked confirmed", "The vote opened", "Voting ended"):
            matched = next(r for r in history if words_ in r["strong"])
            self.assertTrue(matched["at"])
            self.assertTrue(matched["link"]["url"])
        self.assertEqual([r["at"] for r in history], sorted((r["at"] for r in history), reverse=True))

    def test_unallowed_abstain(self):
        """A forged Abstain choice is rejected when the checked rule disallows abstention."""
        self.open_page_ballot()
        page = self.clients[0].post(self.url, self.form(0, "check_vote") | {"vote_choice": "ABSTAIN"})
        self.assertContains(page, "Nothing changed", status_code=409)
        self.assertIsNone(vote.ballot_status(self.x, self.a)["mine"])


    def tied_page(self):
        self.enterContext(words(CAST))
        self.open_page_ballot(size=4)
        for p, direction in zip(self.people, ("QUALIFIED", "QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED")):
            self.cast(p, direction)
        self.tie = self.view()["head"]
        self.assertEqual(self.view()["phase"], "AWAITING_CAST")

    def checked_cast(self, direction="QUALIFIED"):
        checked = self.press(1, "check_cast", cast_choice=direction)
        self.assertContains(checked, "You are about to cast the deciding vote")
        self.assertContains(checked, "Cast the deciding vote")
        self.assertEqual(self.view()["head"], self.tie)
        return dict(action="send_cast", shown=self.card(checked)["cast_checked"]["token"])

    def test_cast_holder_only(self):
        """Only the holder receives and can confirm the offered directions."""
        self.tied_page()
        holder = self.clients[1].get(self.url)
        self.assertContains(holder, "has the casting vote")
        self.assertContains(holder, "The casting vote must be given before")
        self.assertContains(holder, "Clause 15")
        self.assertEqual(dict(self.card(holder)["cast_choices"]),
                         {"QUALIFIED": "For", "NOT_QUALIFIED": "Against"})
        other = self.clients[0].get(self.url)
        self.assertContains(other, "Waiting for")
        self.assertNotContains(other, "Check my casting vote")
        self.assertNotIn("cast_choices", self.card(other))
        for response in (holder, other):
            self.assertNotContains(response, "2 For")
            self.assertNotContains(response, "2 Against")
            self.assertFalse({"figures", "frozen", "result"} & self.card(response).keys())
        self.assertEqual(set(self.clients[0].get(self.status_url).json()), {"mark"})
        check = self.form(1, "check_cast")
        self.assertEqual(self.clients[0].post(self.url, check | {"cast_choice": "QUALIFIED"}).status_code, 409)
        send = self.checked_cast()
        self.assertEqual(self.clients[0].post(self.url, send).status_code, 409)
        self.assertEqual(self.view()["head"], self.tie)

    def test_cast_for(self):
        """The confirmed For casting vote carries with the original figures unchanged."""
        self.tied_page()
        sent = self.clients[1].post(self.url, self.checked_cast())
        self.assertContains(sent, "Carried.")
        self.assertContains(sent, "A separate casting decision was recorded For.")
        result = self.facts(self.view()["head"])["facts"]
        self.assertEqual(result["count"], dict(self.facts(self.tie)["facts"]["frozen"], kind="QUALIFIED"))
        self.assertEqual(result["casting_record"]["direction"], "QUALIFIED")

    def test_cast_against(self):
        """The confirmed Against casting vote does not carry."""
        self.tied_page()
        sent = self.clients[1].post(self.url, self.checked_cast("NOT_QUALIFIED"))
        self.assertContains(sent, "A separate casting decision was recorded Against.")
        self.assertEqual(self.facts(self.view()["head"])["facts"]["count"]["kind"], "NOT_QUALIFIED_VOTE")

    def test_cast_second_press(self):
        """Submitting the same confirmed casting choice again refuses without a new act."""
        self.tied_page()
        form = self.checked_cast()
        self.assertEqual(self.clients[1].post(self.url, form).status_code, 200)
        head = self.view()["head"]
        refused = self.clients[1].post(self.url, form)
        self.assertContains(refused, "Nothing changed by that press.", status_code=409)
        self.assertEqual(self.view()["head"], head)

    def test_cast_old_page(self):
        """A separately confirmed old page cannot replace the newly settled result."""
        self.tied_page()
        old = self.checked_cast("QUALIFIED")
        fresh = self.checked_cast("NOT_QUALIFIED")
        self.assertEqual(self.clients[1].post(self.url, fresh).status_code, 200)
        head = self.view()["head"]
        self.assertEqual(self.clients[1].post(self.url, old).status_code, 409)
        self.assertEqual(self.view()["head"], head)

    def test_cast_unused(self):
        """After expiry the page can finish unused and cannot send a stale choice."""
        self.tied_page()
        old = self.checked_cast()
        advance_to(self.m.starts_at + timedelta(hours=26))
        # Isolate the explicit page command from the independent due worker.
        with patch.object(board_meeting_pages.cq, "catch_up"):
            self.clients = [signed_in(p) for p in self.people]
            stale = self.clients[1].post(self.url, old)
            self.assertContains(stale, "Nothing changed by that press.", status_code=409)
            self.assertEqual(self.view()["head"], self.tie)
            page = self.clients[0].get(self.url)
            self.assertContains(page, "End without a casting vote")
            self.assertNotContains(page, "Check my casting vote")
            grant = dict(action="finish_cast", shown=self.card(page)["tokens"]["finish_cast"])
            result = self.clients[0].post(self.url, grant)
            self.assertContains(result, "No casting vote was used.")
            facts = self.facts(self.view()["head"])["facts"]
            self.assertEqual(facts["count"]["kind"], "NOT_QUALIFIED_TIE")
            self.assertEqual(facts["casting_record"]["reason"], "EXPIRED")

    def test_cast_next_motion(self):
        """After a casting decision the meeting can take another motion and close."""
        self.tied_page()
        other, _, _ = self.topic(self.scope, title="Another decision")
        waiting = self.clients[1].get(self.url)
        self.assertContains(waiting, "Another decision")
        self.assertNotContains(waiting, "Take to this meeting")
        self.assertEqual(self.clients[1].get(self.url + "&motion=" + str(other["thread_uuid"])).status_code, 409)
        self.assertEqual(self.clients[1].post(self.url, self.checked_cast()).status_code, 200)
        preview = self.clients[1].get(self.url + "&motion=" + str(other["thread_uuid"]))
        self.assertContains(preview, "Take to this meeting")
        taken = self.clients[1].post(self.url, dict(action="take_motion", shown=preview.context["motion_preview"]["token"]))
        self.assertEqual(taken.status_code, 200)
        self.assertTrue(models.MeetingMotion.objects.filter(meeting=self.m, thread_uuid=other["thread_uuid"]).exists())
        self.assertEqual(self.press(1, "withdraw_motion").status_code, 200)
        close = self.clients[1].get(self.url + "&close=1")
        self.assertTrue(close.context["close_preview"])
        closed = self.clients[1].post(self.url, dict(action="close", shown=close.context["close_token"]))
        self.assertContains(closed, "Meeting ended")


    def test_business_frozen_rules(self):
        """An open ballot displays its eight recorded rules after the action, not on Attendance."""
        self.open_page_ballot()
        business = self.clients[0].get(self.url)
        self.assertEqual(len(self.card(business)["terms"]), 8)
        html = business.content.decode()
        self.assertLess(html.index("On the table"), html.index("Check my vote"))
        self.assertLess(html.index("Check my vote"), html.index("The rules for this vote"))
        self.assertContains(business, "Confirmed by")
        self.assertContains(business, "Agreed by")
        attendance = self.clients[0].get(self.plain_url + "?tab=attendance")
        self.assertContains(attendance, "Business: vote open")
        self.assertNotContains(attendance, "Check my vote")
        self.assertEqual(attendance.context["history"], business.context["history"])

    def test_business_result_fold(self):
        """A settled motion is folded with its full-result link and does not appear on Attendance."""
        self.open_page_ballot()
        for person in self.people:
            self.cast(person)
        page = self.clients[1].get(self.url)
        self.assertContains(page, "Decided at this meeting")
        result = page.context["settled_motions"][0]["vote"]["result"]
        self.assertContains(page, result["url"])
        self.assertContains(page, "Read the full result")
        self.assertNotContains(self.clients[1].get(self.plain_url + "?tab=attendance"), "Decided at this meeting")
