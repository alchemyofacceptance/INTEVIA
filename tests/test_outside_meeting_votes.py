"""An answer controls an opening, never the count of an existing vote."""
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import outside_meeting as meeting
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, cq_reads, discussion, discussion_posts
from tests import test_board_discussion_count as counts, test_board_clarity_questions as questions
from tests import test_cq_clarity as clarity
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class MeetingOnly(TransactionTestCase):
    board = counts.BoardDiscussionCountTests.board
    topic = counts.BoardDiscussionCountTests.topic
    begin = counts.BoardDiscussionCountTests.begin
    answer = counts.BoardDiscussionCountTests.answer
    results = counts.BoardDiscussionCountTests.results
    close = counts.BoardDiscussionCountTests.close
    start = questions.BoardClarityQuestionsTests.start
    status = questions.BoardClarityQuestionsTests.status
    no_ballot = questions.BoardClarityQuestionsTests.no_ballot
    facts = questions.BoardClarityQuestionsTests.facts
    confirm = questions.BoardClarityQuestionsTests.confirm

    def ready(self, **options):
        self.lo, self.general, self.people, self.circle = self.board(size=3, **options)
        self.org = self.lo.organism_id
        self.scope = self.general | {"circle_uuid": self.circle.circle_uuid}
        self.client = signed_in(self.people[0])

    def correct(self, answer="NO"):
        url = meeting.link(self.org)
        page = self.client.get(url + "?change=1")
        data = dict(seen=page.context["seen"], answer=answer, clause="18(b)")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(meeting.latest(self.org).rule["answer"], answer)

    def path(self, route, journey):
        return reverse(route, args=[self.org, self.circle.circle_uuid, journey["thread_uuid"]])

    def test_silent_then_no_then_yes(self):
        """The advice appears once before the press. A saved press cannot outlive a correction. Replies still work."""
        self.ready()
        journey, category, post = self.topic(self.scope)
        url = self.path("discussion_topic", journey)
        shown = self.client.get(url)
        self.assertContains(shown, "Your organisation recorded that the constitution does not say "
                                   "whether trustees may decide outside a meeting.", count=1)
        for line in meeting.ADVICE:
            self.assertContains(shown, line, count=1)
        old = shown.context["vote"]["command"]
        self.correct()
        refused = self.client.post(self.path("discussion_put_forward", journey), {"vote_command": old})
        self.assertContains(refused, "The trustees can decide only at a meeting.", status_code=409)
        shown = self.client.get(url)
        self.assertNotContains(shown, "Put to a Board vote")
        self.assertContains(shown, "Your organisation recorded that clause 18(b) says trustees decide at a meeting.")
        self.assertContains(shown, "Reply to this Topic")
        discussion_posts.reply(**journey, category_uuid=category, request_uuid=uuid4(),
                               post_uuid=uuid4(), markdown="We can meet on Saturday.")
        self.assertContains(self.client.get(url), "We can meet on Saturday.")
        self.correct("YES")
        shown = self.client.get(url)
        self.assertContains(shown, "Your organisation recorded that clause 18(b) lets the trustees decide outside a meeting.")
        self.assertNotContains(shown, meeting.ADVICE[0])
        cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4())
        self.assertEqual(cq.phase(**journey)["phase"], "PREPARATION")

    def test_direct_and_members(self):
        """A direct command reaches the database gate while the same organisation's members can vote."""
        self.ready()
        self.correct()
        journey, _, post = self.topic(self.scope)
        with self.assertRaises(cq.CQRefused) as blocked:
            cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4())
        self.assertEqual(blocked.exception.code, "CQ_MEETING_ONLY")
        self.assertEqual(discussion._rows("SELECT operation FROM public.core_cqact WHERE thread_uuid=%s",
                                          [journey["thread_uuid"]]), [])
        self.begin(self.general, self.people)
        self.correct("YES")

    def test_direct_proceed_and_clock(self):
        """A proposal already in Clarity cannot open by the Chair or by the response deadline after No."""
        self.ready()
        # Legacy Board with voting on before the first answer was required.
        meeting.records(self.org).delete()
        journey, version, _, window = self.start(self.scope)
        self.confirm(journey, version, self.people[1])
        self.correct()
        self.assert_waits()
        with clarity.elapsed_clarity(window, response_due=False):
            page = self.client.get(self.path("discussion_clarity", journey))
            self.assertContains(page, "Your organisation recorded that clause 18(b) says trustees decide at a meeting.")
            self.assertNotContains(page, "Open the vote")
            self.assertNotContains(page, "the Chair can open the vote")
            with self.assertRaises(cq.CQRefused) as blocked:
                cq.finish_clarity(**journey, request_uuid=uuid4())
            self.assertEqual(blocked.exception.code, "CQ_MEETING_ONLY")
        with clarity.elapsed_clarity(window, response_due=True):
            cq.catch_up(credential=self.scope["credential"])
        self.no_ballot(journey, "NO_DECISION_MEETING_ONLY")
        page = self.client.get(self.path("discussion_topic", journey))
        self.assertContains(page, "The trustees could decide only at a meeting.")
        ended = self.client.get(self.path("discussion_clarity", journey))
        self.assertContains(ended, "The trustees could decide only at a meeting.")
        self.assertNotContains(ended, "can be started again")

    def test_preparation_without_clarity(self):
        """With Clarity waived, the preparation preview and its automatic outcome must agree."""
        self.ready(clarity_on=False)
        # Legacy Board with voting on before the first answer was required.
        meeting.records(self.org).delete()
        journey, _, post = self.topic(self.scope)
        cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4())
        self.correct()
        preview = cq.board_topic_vote(**journey, preview_prepared=True)["confirmation"]
        self.assertEqual(preview["destination"], "NO_DECISION_MEETING_ONLY")
        cq.confirm_prepared(**journey, confirmation=preview, request_uuid=uuid4())
        self.no_ballot(journey, "NO_DECISION_MEETING_ONLY")

    def test_open_vote_finishes(self):
        """Recording the first answer cannot cancel votes already cast or stop the remaining trustees answering."""
        self.ready()
        # Legacy Board with voting on before the first answer was required.
        meeting.records(self.org).delete()
        journey, ballot = self.begin(self.scope, self.people)
        self.answer(journey, ballot, self.people[:1], ["QUALIFIED"])
        self.correct()
        self.answer(journey, ballot, self.people[1:], ["QUALIFIED"] * 2)
        result = self.close(journey, ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["qualified"]), ("QUALIFIED", 3))

    def test_no_retry(self):
        """A low-turnout rule cannot create a second ballot, but must still record the first result."""
        self.ready(beta=True, changes={"low_turnout": "NEW_CQ", "quorum_value": 3, "quorum_form": "ABSOLUTE"})
        # Legacy Board with voting on before the first answer was required.
        meeting.records(self.org).delete()
        journey, ballot = self.begin(self.scope, self.people)
        self.correct()
        result = self.close(journey, ballot)
        self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        self.assertFalse(result["restart"])
        self.assertEqual(cq_reads.vote_status(**journey)["phase"], "RESULT")

    def test_enabled_before_question(self):
        """An enabled Board with no answer still opens a vote and gets the question on its rules page."""
        self.ready()
        meeting.records(self.org).delete()
        page = self.client.get(reverse("voting_rules", args=[self.org]))
        self.assertContains(page, "Voting is on, but nobody has recorded")
        self.begin(self.scope, self.people)
        self.assertIsNone(meeting.latest(self.org))

    def assert_waits(self):
        url = meeting.link(self.org)
        before = list(meeting.records(self.org).values_list("pk", flat=True))
        for suffix in ("", "?change=1"):
            page = self.client.get(url + suffix)
            self.assertNotContains(page, "Correct the answer")
            self.assertNotContains(page, "Record answer")
            self.assertNotContains(page, "Nothing was changed.")
            self.assertLess(page.content.index(b"A Suggestion is before"), page.content.index(b"Recorded answer"))
        self.assertNotContains(signed_in(self.people[2]).get(url), "A Suggestion is before")
        for answer in ("YES", "NO", "SILENT"):
            data = dict(seen=page.context["seen"], answer=answer, clause="15")
            response = self.client.post(url, data)
            self.assertContains(response, "<p>A Suggestion is before the Board now.</p>", status_code=409)
            self.assertContains(response, "<p>You can change this answer when it has ended.</p>", status_code=409)
            self.assertContains(response, "<p>Nothing was changed.</p>", status_code=409)
            self.assertNotContains(response, "Correct the answer", status_code=409)
        self.assertEqual(list(meeting.records(self.org).values_list("pk", flat=True)), before)

    def after_deadline(self, deadline):
        advance_to(deadline)
        self.assertFalse(meeting.before_board(self.lo))
        # Jumping days can expire the original browser session.
        self.client = signed_in(self.people[0])
        self.correct()

    def due_work_first(self, journey, deadline, was):
        """Direction 510: after the time, the answer still waits until the due work is recorded."""
        advance_to(deadline)
        self.assertTrue(meeting.before_board(self.lo))
        # Jumping days can expire the original browser session.
        self.client = signed_in(self.people[0])
        url = meeting.link(self.org)
        seen = self.client.get(url).context["seen"]
        self.assertContains(self.client.post(url, dict(seen=seen, answer="NO", clause="18(b)")),
                            "Nothing was changed.", status_code=409)
        cq.catch_up(credential=self.scope["credential"])
        self.assertNotEqual(cq.phase(**journey)["phase"], was)
        self.assertEqual(meeting.latest(self.org).rule["answer"], "SILENT")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_preparation_waits_until_deadline(self):
        """A preloaded correction cannot pass a new preparation, even before the clock job runs."""
        self.ready()
        url = meeting.link(self.org)
        seen = self.client.get(url + "?change=1").context["seen"]
        journey, _, post = self.topic(self.scope)
        cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4())
        self.assertContains(self.client.post(url, dict(seen=seen, answer="NO", clause="15")),
                            "Nothing was changed.", status_code=409)
        self.assert_waits()
        # 510: a "No" between the time and the due work would stop the vote, so the answer waits for that work.
        self.due_work_first(journey, cq.phase(**journey)["deadline"], "PREPARATION")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_clarity_waits_through_chair_response(self):
        """The Chair still has a turn after the first period, but a missed response cannot hold the answer."""
        self.ready()
        journey, _, _, _ = self.start(self.scope)
        state = cq.phase(**journey)
        self.assertEqual(state["phase"], "CLARITY")
        self.assert_waits()
        advance_to(state["deadline"])
        self.assertTrue(meeting.before_board(self.lo))
        # 510: as for preparation, the answer waits until the vote is opened for the missed response.
        self.due_work_first(journey, state["response_deadline"], "CLARITY")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_ballot_waits_until_deadline(self):
        """The open ballot holds a recorded Yes until its own deadline without waiting for settlement."""
        self.ready()
        self.correct("YES")
        journey, _ = self.begin(self.scope, self.people)
        self.assert_waits()
        self.after_deadline(cq.phase(**journey)["deadline"])

    def test_first_answer_then_early_result(self):
        """A first answer is allowed during voting and a settled result frees it before the deadline."""
        self.ready()
        meeting.records(self.org).delete()
        journey, ballot = self.begin(self.scope, self.people)
        self.correct("YES")
        self.assertTrue(meeting.before_board(self.lo))
        self.answer(journey, ballot, self.people, ["QUALIFIED"] * 3)
        cq.catch_up(credential=self.scope["credential"])
        self.assertEqual(cq.phase(**journey)["phase"], "RESULT")
        self.correct()

    def compete(self, put_first):
        self.ready()
        journey, _, post = self.topic(self.scope)
        url = meeting.link(self.org)
        seen = self.client.get(url + "?change=1").context["seen"]

        def record():
            return self.client.post(url, dict(seen=seen, answer="NO", clause="18(b)")).status_code

        def put():
            try:
                cq.put_forward(**journey, version_uuid=post["version"], request_uuid=uuid4())
                return "initiated"
            except cq.CQRefused as exc:
                return exc.code

        # The registered lock is on the organisation row (FOR UPDATE).
        first, pending = clarity.CQClarityTests.contended_commands(
            self, put if put_first else record, record if put_first else put)
        self.assertEqual((first, pending.result()), ("initiated", 409) if put_first else (302, "CQ_MEETING_ONLY"))
        self.assertEqual(meeting.latest(self.org).rule["answer"], "SILENT" if put_first else "NO")

    def test_suggestion_first(self):
        """The second connection must observe the preparation after waiting for the lock."""
        self.compete(True)

    def test_answer_first(self):
        """The second connection must observe the refusal to vote after waiting for the lock."""
        self.compete(False)

    def test_first_laws_when_meeting_only(self):
        """Writing a first Policy or stating election rules leads to adoption by a Board decision."""
        from core import board_confirmation, policy_add, voting_rules
        from tests.test_election_rule_beside import a_chair_from_clause_nine
        from tests.test_election_rule_form import ANSWERS
        self.lo, self.people, _ = a_chair_from_clause_nine()
        self.org = self.lo.organism_id
        self.client = signed_in(self.people[0])

        def choose(answer):
            url = meeting.link(self.org)
            seen = self.client.get(url + "?change=1").context["seen"]
            clause = voting_rules.clauses_to_name(self.lo)[0].pk
            self.assertEqual(self.client.post(url, dict(seen=seen, answer=answer, clause=clause)).status_code, 302)

        policy = reverse("policy_add", args=[self.org])
        words = dict(title="Reserves", wording="Keep three months of spending.", family="MANAGEMENT",
                     key=str(uuid4()), road="TO_THE_BOARD")
        self.assertContains(self.client.post(policy, words | {"do": "check"}), "Send to the Board")
        choose("NO")
        for do in ("check", "record"):
            with self.subTest(do=do):
                shown = self.client.post(policy, words | {"do": do})
                self.assertContains(shown, words["wording"], status_code=409)
                self.assertContains(shown, "The trustees can decide only at a meeting.", status_code=409)
                self.assertNotContains(shown, "Send to the Board", status_code=409)
        for route, fields in (("election_rule", {"office": "CHAIR", "clause": "9"}),
                              ("election_rules", {"offices": "CHAIR"})):
            with self.subTest(route=route):
                url = reverse(route, args=[self.org])
                page = self.client.post(url, {**ANSWERS, **fields, "do": "check", "key": str(uuid4())})
                self.assertTrue(page.context["checking"])
                self.assertContains(page, "The trustees can decide only at a meeting.")
                self.assertNotContains(page, 'name="do" value="vote"')
        # Direction 513. Every other way to the same promise, and each older page's press.
        opened = self.client.post(policy, words | {"do": "record", "road": "ALREADY_AGREED", "agreed_by": "TRUSTEES"})
        self.assertContains(opened, policy_add.BOARD_OPENED, status_code=409)
        self.assertContains(opened, words["wording"], status_code=409)
        self.assertContains(opened, meeting.MEETING_ONLY, status_code=409)
        for promise in ("you can send these words to the Board", "sent to the Board", 'value="edit"'):
            self.assertNotContains(opened, promise, status_code=409)
        asked = self.client.post(reverse("board_confirmation_ask", args=[self.org]))
        self.assertContains(asked, "The trustees can decide only at a meeting.", status_code=409)
        offices = self.client.get(reverse("board_offices", args=[self.org]))
        self.assertNotContains(offices, "Next, the Board adopts")
        self.assertContains(offices, "needs an election rule before any trustee can nominate.")
        self.assertFalse(board_confirmation.may_ask(self.people[0].credential, self.org))
        self.assertFalse(policy_add.may_put_again(self.people[0].credential, self.org))
        choose("YES")
        self.assertContains(self.client.get(reverse("board_offices", args=[self.org])), "Next, the Board adopts")
        # A Policy goes to the Board, its question ends, and the answer then changes to No.
        sent = self.client.post(policy, words | {"do": "record"})
        self.assertEqual(sent.status_code, 303)
        thread = UUID(sent["Location"].split("#")[0].rstrip("/").rsplit("/", 1)[-1])
        circle = discussion._rows("SELECT board_uuid, circle_uuid FROM public.discp_threads t JOIN public.core_discboard b USING(board_uuid) "
                                  "JOIN public.core_circle c ON c.id=b.circle_id WHERE t.thread_uuid=%s", [thread])[0]["circle_uuid"]
        cq.withdraw(credential=self.people[0].credential, organism_uuid=self.org, circle_uuid=circle, thread_uuid=thread,
                    request_uuid=uuid4())
        from src.intevia.services import first_laws
        reference = first_laws.reference("POLICY", UUID(words["key"]))
        law, press = (reverse(name, args=[self.org, reference]) for name in ("law_proposed", "law_propose_again"))
        self.assertContains(self.client.get(law), "can put it to the Board again while the Board is open.")
        choose("NO")
        self.assertNotContains(self.client.get(law), "can put it to the Board again")
        self.assertContains(self.client.get(law), meeting.MEETING_ONLY)
        self.assertContains(self.client.post(press), "The trustees can decide only at a meeting.", status_code=409)
        changed = self.client.post(policy, words | {"do": "record", "wording": "Keep six months of spending."})
        self.assertContains(changed, "This Policy was already sent to the Board", status_code=409)
        self.assertContains(changed, "Keep six months of spending.", status_code=409)
        self.assertNotContains(changed, "Start a new one", status_code=409)
        choose("YES")
        self.assertTrue(board_confirmation.may_ask(self.people[0].credential, self.org))
        self.assertContains(self.client.post(policy, words | {"do": "check"}), "Send to the Board")
