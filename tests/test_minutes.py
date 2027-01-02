from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services.clock import database_now
from tests import test_collective_voice as voice, test_law_acts as laws
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in


def said(response):
    page = Markup(response.content.decode())
    return page, " ".join(" ".join(node["text"].split()) for node in page.select("main"))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=voice.FIXTURE_HASHERS, INTEVIA_BOARD_MEETINGS=False)
class MinutesAndDecisions(TransactionTestCase):
    def test_a_trustee_reads_the_decision_as_the_record_has_it_and_nobody_else_opens_the_page(self):
        """A trustee reads a decision's words, vote, rule and reasons from the Board's page; a member and a visitor read nothing."""
        case = voice.decided()
        writer = signed_in(case.writer)
        writer.post(case.reasons_url, voice.form(writer, case.reasons_url) | voice.WORDS)
        org = case.owner.organism_id
        url = reverse("board_minutes", args=[org])
        trustee = signed_in(case.others[0])
        board = trustee.get(reverse("circle_page", args=[org, case.board.circle_uuid])).content.decode()
        self.assertIn(f'href="{url}"', board, "The Board's page leads a trustee to the minutes.")
        response = trustee.get(url)
        self.assertEqual(response.status_code, 200)
        page, text = said(response)
        for words in ("One decision.", "A topic", voice.WORDS["decided"], voice.WORDS["why"], "Carried. 3 for, 0 against.",
                      "2 votes for were needed out of 3 trustees.", "Signed by the Chair"):
            self.assertIn(words, text)
        self.assertNotIn("eeting", text, "While Board meetings are shut the page does not speak of meetings.")
        self.assertLess(text.index("Approve one payment."), text.index("Collective voice"), "The words voted on come first.")
        self.assertLess(text.index("In the writer's words"), text.index(voice.WORDS["decided"]), "This Board has no Chair whose words they could be.")
        self.assertEqual(len(page.select("div", classes=("participation-ring",))), 1)
        self.assertNotIn("clause", text, "A vote that holds no clause names none.")
        member = laws.add_member(case.owner)
        self.assertEqual(signed_in(member).get(url).status_code, 404)
        self.assertNotIn(url, signed_in(member).get(reverse("circle_page", args=[org, case.board.circle_uuid])).content.decode())
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_a_declared_conflict_reads_truthfully_and_an_empty_span_says_so_in_one_sentence(self):
        """A trustee who could not vote is counted as such, a span with nothing says so once, and dates the wrong way round show no record."""
        case = voice.seated_decision(conflicted=True)
        url = reverse("board_minutes", args=[case.owner.organism_id])
        trustee = signed_in(case.people[0])
        _, text = said(trustee.get(url))
        for words in ("3 could vote and 1 could not.", "Approve one payment.", "The reasons have not been recorded yet."):
            self.assertIn(words, text)
        today = database_now().date()
        early = dict(start=str(today - timedelta(days=30)), end=str(today - timedelta(days=1)))
        _, text = said(trustee.get(url, early))
        self.assertEqual(text.count("The Board made no decision between these dates."), 1)
        self.assertNotIn("Approve one payment.", text)
        response = trustee.get(url, dict(start=early["end"], end=early["start"]))
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Approve one payment.", said(response)[1])

    def test_many_results_read_at_once_are_the_results_of_their_own_pages_and_cost_no_more_for_more(self):
        """Results read together equal each result's own read, part for part, and the page asks the database as often for three decisions as for one."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from src.intevia.services import cq, cq_reads
        from tests import test_discussion_posts as posts
        from tests.cq_settings_support import settle
        case = voice.seated_decision(conflicted=True)
        org, circle = case.owner.organism_id, case.board.circle_uuid
        reader = signed_in(case.people[0])
        url = reverse("board_minutes", args=[org])

        def asked():
            with CaptureQueriesContext(connection) as questions:
                self.assertEqual(reader.get(url).status_code, 200)
            return len(questions)

        one = asked()
        fixture = posts.DiscussionPostTests()
        args = fixture.board(case.owner, case.people[0], case.board)
        results = [(case.thread, case.result)]
        for choices in (["QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"], ["QUALIFIED", "QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"]):
            topic = fixture.start(args, topic_type="SUGGESTION", markdown="Employ a second warden.")
            scope = fixture.read_args(args) | {"thread_uuid": topic["thread"]}
            cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=topic["version"])
            cq.mark_prepared(**scope, request_uuid=uuid4())
            results.append((topic["thread"], settle(scope, cq_reads.vote_status(**scope)["ballot"], case.people, choices)["post_uuid"]))
        self.assertEqual(asked(), one, "More decisions must not mean more questions to the database.")
        scope = dict(credential=case.people[0].credential, organism_uuid=org, circle_uuid=circle)
        together = cq_reads.result_posts(**scope, results=results)
        self.assertEqual(len(together), 3)
        kinds = set()
        for thread, result in results:
            alone = cq_reads.result_post(**scope, thread_uuid=thread, result_uuid=result, governance_only=True, detail=True)
            for part in ("own_answer", "contributions", "deciding_body", "meeting_record", "settled_policy"):
                alone.pop(part, None)
            self.assertEqual(together[str(thread), str(result)], alone)
            kinds.add(alone["count"]["kind"])
        self.assertEqual(len(kinds), 3, "A carried vote, a vote not carried and a tie were each compared.")
        member = laws.add_member(case.owner)
        stranger = cq_reads.result_posts(credential=laws.ordinary_birth()[1].credential, organism_uuid=org, circle_uuid=circle, results=results)
        self.assertEqual(stranger, {}, "Somebody outside the organisation reads no result this way either.")

    def test_a_result_whose_discussion_is_hidden_is_said_to_be_left_out(self):
        """After a vote its discussion can be hidden. The minutes of a trustee who cannot open it say that a result is left out, and never that nothing was decided."""
        from src.intevia.services import discussion, discussion_posts
        case = voice.decided()
        org = case.owner.organism_id
        url = reverse("board_minutes", args=[org])
        trustee = signed_in(case.others[0])
        self.assertNotIn("not shown", said(trustee.get(url))[1])
        first, = discussion._rows("""SELECT p.post_uuid,t.category_uuid FROM public.core_discpost p JOIN public.core_discthread t USING(thread_uuid)
            WHERE p.thread_uuid=%s AND p.post_number=1""", [case.thread])
        discussion_posts.set_post_hidden(credential=case.writer.credential, organism_uuid=org, circle_uuid=case.board.circle_uuid,
                                         thread_uuid=case.thread, **first, request_uuid=uuid4(), hidden=True, as_coordinator=True)
        text = said(trustee.get(url))[1]
        self.assertIn("One result between these dates is not shown, because you cannot open its discussion.", text)
        self.assertNotIn("made no decision", text)
        self.assertNotIn("Approve one payment.", text)
        self.assertIn("One decision.", said(signed_in(case.writer).get(url))[1])

    def test_a_refusal_is_not_the_proposal(self):
        """A vote that did not carry shows the words that were voted on, and the Board's own refusal beside them."""
        from src.intevia.services import cq, cq_reads
        from tests import test_discussion_posts as posts
        from tests.cq_settings_support import settle
        case = voice.seated_decision()
        org, circle = case.owner.organism_id, case.board.circle_uuid
        fixture = posts.DiscussionPostTests()
        args = fixture.board(case.owner, case.people[0], case.board)
        topic = fixture.start(args, topic_type="SUGGESTION", markdown="Employ a second warden.")
        scope = fixture.read_args(args) | {"thread_uuid": topic["thread"]}
        cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=topic["version"])
        cq.mark_prepared(**scope, request_uuid=uuid4())
        result = settle(scope, cq_reads.vote_status(**scope)["ballot"], case.people, ["QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"])
        address = reverse("decision_reasons", args=[org, circle, topic["thread"], result["post_uuid"]])
        chair = signed_in(case.chair)
        refusal = "We will not employ a second warden."
        self.assertEqual(chair.post(address, voice.form(chair, address) | voice.WORDS | {"decided": refusal}).status_code, 302)
        _, text = said(chair.get(reverse("board_minutes", args=[org])))
        places = [text.index(words) for words in ("The proposal was:", "Employ a second warden.", "Not carried.", "In the Chair's words",
                                                  refusal, "The Board has not voted on these words.")]
        self.assertEqual(places, sorted(places))
        self.assertNotIn("What we decided", text)

    def test_the_results_page_has_the_same_order_as_the_minutes(self):
        """A decision's own page shows the words voted on first, then the ring, then the Chair's words under the name they have in the minutes."""
        case = voice.seated_decision()
        chair = signed_in(case.chair)
        chair.post(case.reasons_url, voice.form(chair, case.reasons_url) | voice.WORDS)
        page = Markup(chair.get(case.result_url).content.decode())
        words, = page.select("div", classes=("decision-words",))
        ring, = page.select("div", classes=("participation-ring",))
        heading, = page.select("h2", id="voice-heading")
        first, *_ = page.select("h3", within=page.select("article", id="collective-voice")[0])
        self.assertEqual((words["text"].strip(), first["text"]), ("Approve one payment.", "In the Chair's words"))
        self.assertEqual([page.nodes.index(node) for node in (words, ring, heading, first)],
                         sorted(page.nodes.index(node) for node in (words, ring, heading, first)))

    def test_a_question_that_ended_without_a_vote_is_no_decision(self):
        """It is not counted among the decisions, and no line says that it was decided."""
        from src.intevia.services import cq
        from tests import test_board_without_a_chair as chairless, test_cq_clarity
        made = chairless.EachUnderTheirOwnNameTests("test_every_act_for_the_board_is_recorded_under_the_name_of_the_person_who_pressed")
        made.begin()
        journey, _, opening = made.topic(made.on_board(made.trustees[1]), title="Mend the gate", markdown="Mend the gate.")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        office = made.on_board(made.founder) | {"thread_uuid": journey["thread_uuid"]}
        window = cq.mark_prepared(**office, request_uuid=uuid4())
        with test_cq_clarity.elapsed_clarity(window, response_due=False):
            cq.close_without_vote(**office, request_uuid=uuid4())
        _, text = said(signed_in(made.trustees[0]).get(reverse("board_minutes", args=[made.lo.organism_id])))
        self.assertIn("made no decision between these dates. One question ended without a decision.", text)
        self.assertIn("No vote opened.", text)
        self.assertNotIn("Decided", text)

    def test_the_clause_a_vote_was_counted_by_stands_on_the_minutes_and_on_the_result(self):
        """A vote counted by a clause of the constitution names that clause, from the vote's own record, on both pages."""
        from tests import test_board_discussion_count as counted
        made = counted.BoardDiscussionCountTests("test_the_default_counts_silent_and_conflicted_trustees")
        lo, scope, people, board = counted.board_with_clause(
            [("majority", "All decisions of the trustees are made by a majority of the votes cast")], seats=3, check_page=True)
        journey, ballot = made.begin(scope, people, board)
        made.answer(journey, ballot, people, ["QUALIFIED"] * 3)
        made.close(journey, ballot)
        result, = made.results(journey)
        reader = signed_in(people[1])
        _, text = said(reader.get(reverse("board_minutes", args=[lo.organism_id])))
        self.assertIn("Constitution, clause 15.", text)
        _, text = said(reader.get(reverse("discussion_result", args=[
            lo.organism_id, board.circle_uuid, journey["thread_uuid"], result["act_uuid"]]), follow=True))
        self.assertIn("Constitution, clause 15.", text)

    @override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_a_tied_vote_settled_by_a_casting_vote_stands_under_its_meeting_with_those_present(self):
        """Where Board meetings are open, a decision made at a meeting stands under it, and a tie with a casting vote reads as the record has it."""
        from tests import test_meeting_record as record
        made = record.Record("test_pages")
        self.addCleanup(made.doCleanups)
        made.setUp()
        made.release()
        page, text = said(signed_in(made.a).get(reverse("board_minutes", args=[made.lo.organism_id])))
        for words in ("One meeting, and one decision.", "Meeting of ", "(led the meeting)",
                      "Carried. 2 for, 2 against. The original vote was tied. "
                      "A separate casting decision was recorded For. Clause 15."):
            self.assertIn(words, text)
        self.assertNotIn("Decisions between meetings", text, "Its one decision was made at the meeting.")
        present = [node["text"].strip() for node in page.select("dd")][
            [node["text"].strip() for node in page.select("dt")].index("Present")]
        self.assertEqual(present.count(","), 3, "All four trustees were confirmed present.")
        with patch("core.minutes.database_now", return_value=database_now() - timedelta(days=30)):
            _, text = said(signed_in(made.a).get(reverse("board_minutes", args=[made.lo.organism_id])))
        self.assertNotIn("Meeting of", text, "A meeting that has not begun is in no minutes.")

    @override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_what_a_meeting_only_discussed_stands_in_its_minutes(self):
        """Business with no decision stands under its meeting with what was said of it, and what nobody took up does not."""
        from core import board_meetings as meetings, meeting_agenda as agenda
        from tests.test_board_meeting import together
        from tests.test_board_meeting_called import called
        m, (a, b, c) = called(prepared=True)
        for number, title in enumerate(("The roof", "The gate", "The path", "The pond")):
            agenda.prepare(m, b, number, "add", title=title, kind="DISCUSSION")
        declared, roof, gate, path, _ = m.agenda.items.order_by("position")
        together(m, (a, b, c))
        revision = lambda: models.MeetingAgenda.objects.get(meeting=m).revision
        for item, action, account in ((declared, "finish", ""), (roof, "finish", "Tom Farrow will ask for a price."),
                                      (gate, "finish", ""), (path, "carry", "Wait for the survey.")):
            agenda.serve(m, b, revision(), "serve", item.pk)
            agenda.serve(m, b, revision(), action, item.pk, account)
        meetings.close(m, b, meetings.snapshot(m, b)["mark"])
        _, text = said(signed_in(a).get(reverse("board_minutes", args=[m.board.parent_organism.organism_id])))
        self.assertIn("No decision was made at this meeting. Discussed, with no decision The roof Tom Farrow will ask for a price. "
                      "The gate Nobody wrote down what was said. The path Wait for the survey. Left for the next meeting.", text)
        for words in ("The pond", "Declarations of interest"):
            self.assertNotIn(words, text)

    def test_minutes_keep_the_motion_beside_the_attached_action(self):
        """The minutes keep the Board's voted wording as well as the separate committee action."""
        from tests import committee_support, test_vote_words
        helper = test_vote_words.CommitteeEffectTests()
        self.addCleanup(helper.doCleanups)
        case, proposal = helper.chair()
        words, topic = "Appoint a Chair for the rest of this term.", case.topic
        case.topic = lambda *args, **kwargs: topic(*args, **(kwargs | {"markdown": words}))
        committee_support.decide_instrument(case, case.board, proposal, case.voters)
        response = signed_in(case.founder).get(reverse("board_minutes", args=[case.lo.organism_id]))
        self.assertContains(response, words)
        self.assertContains(response, f"Make {case.member.display_name} the Chair of Nominations and Elections.")

    @override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_released_result_explains_a_casting_vote_without_the_private_path(self):
        """A former trustee can see what settled a tied vote without receiving the meeting record."""
        from tests import test_meeting_record
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        made = test_meeting_record.Record("test_pages")
        self.addCleanup(made.doCleanups)
        made.setUp()
        made.release()
        BoardDiscussionCountTests.leave_seat(self, made.lo, made.c)
        url = reverse("discussion_result", args=[made.lo.organism_id, made.m.board.circle_uuid, made.t, made.result])
        page = signed_in(made.c).get(url)
        self.assertNotIn("meeting_record", page.context["result"])
        self.assertContains(page, "A separate casting decision was recorded For.")

    def test_minutes_keep_the_admitted_words_of_a_link(self):
        """The trustee's linked words survive in both meeting and between-meeting minutes."""
        from django.template.loader import render_to_string
        from django.test import RequestFactory
        from src.intevia.services.text_display import SIMPLE_MARKDOWN_1
        from django.contrib.auth.models import User
        request = RequestFactory().get("/")
        request.user = User()
        link = reverse("glossary")
        motion = dict(words=f"Use [the agreed definition]({link}).", grammar=SIMPLE_MARKDOWN_1)
        shown = dict(meetings=[dict(decisions=[motion])], between=[motion])
        html = render_to_string("core/minutes.html", dict(shown=shown, request=request))
        self.assertEqual(html.count(f'<a href="{link}">the agreed definition</a>'), 2)

    def test_critical_path_when_nobody_is_chair(self):
        """The result credits the person doing the Chair's part without inventing a Chair."""
        case = voice.decided_with_ticks(1)
        client = signed_in(case.writer)
        self.assertEqual(voice.collective_voice.standing(case.writer.credential, case.result), "CHAIRS_PART")
        client.post(case.reasons_url, {"act": "raise"})
        _, text = said(client.get(case.result_url))
        self.assertIn("The person doing the Chair’s part raised the decision to critical", text)
