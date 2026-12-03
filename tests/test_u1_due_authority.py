"""U1 P1a. Deadline authority, Topic-local receipts and the vote request boundary."""
from unittest import mock
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import discussion_forms
from core.models import OrganismMembership
from intevia.test_postgresql_backend import clock
from src.intevia.services import cq, discussion, timed_events, timed_events_handoff as handoff
from tests.s015_0021_support import register_test_learner
from tests import test_cq_clarity as clarity
from tests.test_f0_ui import Markup
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_ballot_reads import open_board_vote, recorded_acts
from tests.test_uc2_pages import BoardClarityFixture, FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=True)
class DueAuthorityTests(BoardClarityFixture, TransactionTestCase):
    def ballot_case(self, *, due=True):
        case = open_board_vote(overdue=due)
        self.owner, self.board, self.thread, self.people = case.owner, case.board, case.thread, case.people
        self.url, self.scope = case.url, case.scope
        return signed_in(self.people[2])

    def check_wake(self, client, person, route, data):
        with mock.patch.object(timed_events, "run") as engine:
            response = client.post(self.endpoint(route), data)
            self.assertEqual(response.status_code, 303, "The authorised command must succeed before checking its wake.")
            self.assertEqual(engine.call_count, 1, "A successful vote POST must leave exactly one engine attempt.")
            wake = engine.call_args.args[0]
            self.assertEqual((wake.organism_uuid, wake.identity_id, wake.credential_id, wake.access_epoch),
                             (str(self.owner.organism_id), person.pk, person.credential_id, person.access_epoch),
                             "Only the signed-in person and the marked organisation may reach the engine.")

    def test_reads_leave_an_empty_slip(self):
        """An admitted overdue Topic read leaves neither a mark, a confirmation, a sweep nor an engine attempt."""
        client = self.ballot_case()
        before = recorded_acts(self.thread)
        with mock.patch.object(handoff, "note", wraps=handoff.note) as note, mock.patch.object(
                cq, "catch_up") as sweep, mock.patch.object(timed_events, "run") as run:
            page = client.get(self.url)
            self.assertEqual(page.status_code, 200, "The control must actually reach the overdue Topic.")
            self.assertEqual(note.call_count, 1, "The read must pass through the request middleware.")
            slip = note.call_args.args[2]
            self.assertEqual((slip.organism_uuid, slip.identity_id, slip.confirmed, sweep.called, run.called),
                             (None, None, False, False, False), "A read must leave no mark or work for the engine.")
        self.assertEqual(recorded_acts(self.thread), before, "Reading must preserve the vote history.")

    def test_non_member_cannot_dispatch(self):
        """An outsider with a correctly bound form cannot start even the first step of the member sweep."""
        self.ballot_case()
        client = signed_in(register_test_learner(username="due-outsider-" + uuid4().hex))
        page = client.get(self.url)
        self.assertEqual(page.status_code, 404, "The outsider must have no Topic grant.")
        token = discussion_forms.issue_form(page.wsgi_request, "RECORD_DUE", self.owner.organism_id,
                                           self.board.circle_uuid, thread=self.thread,
                                           window=recorded_acts(self.thread)[1][0]["act_uuid"])
        with mock.patch.object(cq, "catch_up") as sweep, mock.patch.object(timed_events, "run") as run:
            sent = client.post(self.endpoint("discussion_record_result"), {"vote_command": token})
            self.assertEqual((sent.status_code, sweep.called, run.called), (404, False, False),
                             "A non-member must learn nothing and start neither catch-up nor a wake.")

    def test_standing_rechecked(self):
        """A signed form held by a now suspended reader cannot dispatch a sweep in any organisation."""
        client = self.ballot_case()
        route = "discussion_record_result"
        fields = self.fields(client.get(self.url), route)
        fixture_membership_state(self.owner, self.people[0], self.people[2], OrganismMembership.State.SUSPENDED)
        with mock.patch.object(cq, "catch_up") as sweep, mock.patch.object(timed_events, "run") as run:
            sent = client.post(self.endpoint(route), fields)
            self.assertEqual((sent.status_code, sweep.called, run.called), (404, False, False),
                             "Reading a ballot after suspension must not authorise a cross-organisation check.")

    def test_sweep_result_does_not_prove_this_result(self):
        """Work elsewhere cannot turn an unchanged due head into local success or confirm a wake."""
        client = self.ballot_case()
        route = "discussion_record_result"
        fields = self.fields(client.get(self.url), route)
        before = recorded_acts(self.thread)
        with mock.patch.object(cq, "catch_up", return_value="Due work recorded.") as sweep, mock.patch.object(
                timed_events, "run") as run:
            sent = client.post(self.endpoint(route), fields)
            self.assertEqual((sent.status_code, sweep.call_count), (303, 1), "The press must reach the member check.")
            page = Markup(client.get(self.url).content.decode())
            notices = [n["text"].strip() for n in page.select("aside", role="status")]
            self.assertEqual(notices, ["This decision is still due. Try the check again. If it stays due, contact an Organisation Coordinator."],
                             "A successful sweep elsewhere cannot be reported as this vote's result.")
            self.assertFalse(run.called, "An unchanged due head must not confirm success to the engine.")
        self.assertEqual(recorded_acts(self.thread), before, "The target must still be due in this control.")

    def test_record_confirms_only_the_first_press(self):
        """Only the press that clears this deadline leaves a wake. A replay never sweeps a second time."""
        client = self.ballot_case()
        route = "discussion_record_result"
        fields = self.fields(client.get(self.url), route)
        self.check_wake(client, self.people[2], route, fields)
        self.assertEqual(cq.phase(**self.scope)["phase"], "RESULT", "A real settlement must precede this wake.")
        with mock.patch.object(cq, "catch_up") as sweep, mock.patch.object(timed_events, "run") as run:
            sent = client.post(self.endpoint(route), fields)
            self.assertEqual((sent.status_code, sweep.called, run.called), (303, False, False),
                             "Replaying a settled form must not touch other work or wake the engine.")

    def test_answer_handoff(self):
        """Only a valid signed answer leaves an engine attempt for this member and Board."""
        client = self.ballot_case(due=False)
        route = "discussion_answer"
        fields = self.fields(client.get(self.url + "?ballot=answer"), route)
        with mock.patch.object(handoff, "confirm", wraps=handoff.confirm) as confirm:
            refused = client.post(self.endpoint(route), fields)
            self.assertGreaterEqual(refused.status_code, 400, "An empty choice must be refused.")
            self.assertFalse(confirm.called, "A refused answer must never confirm a wake.")
        self.check_wake(client, self.people[2], route, fields | {"choice": "QUALIFIED"})

    def test_prepare_handoff(self):
        """A successful signed preparation leaves one wake for the member and Board that prepared it."""
        self.journey(prepare=False)
        client = signed_in(self.people[2])
        route = "discussion_prepare"
        self.check_wake(client, self.people[2], route, self.fields(client.get(self.url + "?prepare=1"), route))

    def test_clarity_handoff(self):
        """A successful Clarity confirmation leaves one wake for the responding member's Board."""
        self.journey()
        client = signed_in(self.people[0])
        route = "discussion_confirm_clarity"
        self.check_wake(client, self.people[0], route, self.fields(client.get(self.url), route))

    def verify_deadline(self, operation, field, *, next_stage_due):
        clock.advance_to(cq.phase(**self.scope)[field])
        client = signed_in(self.people[1])
        route = "discussion_record_result"
        page = client.get(self.url)
        self.assertTrue((page.context["vote"] or {}).get("due_command"),
                        "An active reader must have a signed check at the rule deadline.")
        old_head = page.context["vote"]["due_head"]
        fields = self.fields(page, route)
        with self.settings(INTEVIA_TIMED_EVENTS_WAKE=False):
            sent = client.post(self.endpoint(route), fields)
            self.assertEqual(sent.status_code, 303, "The explicit check must work with the host wake off.")
            after = recorded_acts(self.thread)
            rows = discussion._rows(
                """SELECT authority_source->>'kind' AS source FROM public.core_cqact
                   WHERE thread_uuid=%s AND operation=%s""", [self.thread, operation])
            self.assertEqual(rows, [{"source": "RULE"}], "Only the rule may advance this due stage, exactly once.")
            # Make the next stage due, then bind a fresh form to the old head in a fresh session, so that only
            # the head check can stop it (not session or form expiry, and not "nothing is due").
            successor = cq.phase(**self.scope)
            end = successor["response_deadline"] if successor["phase"] == "CLARITY" else successor["deadline"]
            # Each caller states which path it expects, so a fixture change cannot quietly drop the head check.
            self.assertEqual(end is not None, next_stage_due,
                             "The next stage's due time is not what this test expects; the head check would be skipped.")
            if end is None:
                # The Suggestion was decided or ended at this deadline, so nothing can fall due after it: the old form
                # records nothing.
                self.assertIn(successor["phase"], ("RESULT", "CLOSED", "WITHDRAWN", "NO_BALLOT"),
                              "A next stage without a due time must be a decided or ended Suggestion.")
                with mock.patch.object(cq, "catch_up") as sweep:
                    sent = client.post(self.endpoint(route), fields)
                self.assertEqual((sent.status_code, sweep.called), (303, False),
                                 "The old form on a decided or ended Suggestion must answer plainly and start no sweep.")
                self.assertEqual(recorded_acts(self.thread), after, "The old form must never advance an ended Suggestion.")
                return
            clock.advance_to(end)
            client = signed_in(self.people[1])
            current = client.get(self.url)
            self.assertTrue(current.context["vote"].get("due_command"), "The next stage must now be due.")
            stale = discussion_forms.issue_form(current.wsgi_request, "RECORD_DUE", self.owner.organism_id,
                                                self.board.circle_uuid, thread=self.thread, window=old_head)
            with mock.patch.object(cq, "catch_up") as sweep:
                sent = client.post(self.endpoint(route), {"vote_command": stale})
            self.assertEqual((sent.status_code, sweep.called), (303, False),
                             "The old head's form must never start the next stage's sweep, even once that stage is due.")
            self.assertEqual(recorded_acts(self.thread), after, "The old form must never advance the next stage.")

    def test_preparation_due(self):
        """The explicit check records one preparation expiry by rule and cannot advance its successor."""
        self.journey(prepare=False)
        self.verify_deadline("PREPARATION_DUE", "deadline", next_stage_due=True)

    def test_response_due(self):
        """Only the Clarity response deadline allows the rule press, even after confirmations close."""
        self.journey()
        clock.advance_to(cq.phase(**self.scope)["deadline"])
        page = signed_in(self.people[1]).get(self.url)
        self.assertFalse(page.context["vote"].get("due_command"),
                         "The Coordinator must keep the entire response period after confirmations close.")
        self.verify_deadline("RESPONSE_DUE", "response_deadline", next_stage_due=False)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ElectionDeadlineTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def test_board_election_head_is_bound(self):
        """A preparation press cannot be reused on a due Board election ballot or expose sealed choices."""
        from src.intevia.services import circle_commands
        from tests import cq_authority_support as board, election_support as fx

        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder, scope, circle, citation = fx.owner(seats=3, elected=(), rules=rules, voting=False)
        office = fx.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation, board_members=True)
        fx.enable_voting(scope)
        second = board.seat_trustee(lo, founder, circle, 1)
        third = board.seat_trustee(lo, founder, circle, 2)
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        board.appoint_board_coordinator(lo, circle, founder, second)
        assignment = fx.office_proposal(lo, founder, third, office, self_proposed=True)
        election = fx.call(self, scope | {"credential": second.credential,
                           "circle_uuid": circle.circle_uuid}, citation, provision="Chair", place="CHAIR")
        fx.nominate(election, third, assignment=assignment.assignment_uuid)
        thread = election["thread_uuid"]
        args = (lo.organism_id, circle.circle_uuid, thread)
        url = reverse("discussion_topic", args=args)
        endpoint = reverse("discussion_record_result", args=args)
        clock.advance_to(cq.phase(**election)["deadline"])
        client = signed_in(second)
        first = client.get(url).context["vote"]
        self.assertTrue(first.get("due_command"), "The first Chair election must have a way past preparation.")
        old = {"vote_command": first["due_command"]}
        self.assertEqual(client.post(endpoint, old).status_code, 303, "A rule press must end preparation.")
        voting = cq.phase(**election)
        self.assertEqual(voting["phase"], "VOTING", "The elected office must now have a ballot.")
        clock.advance_to(voting["deadline"])
        # Bind a fresh form for the old head in the current session, isolating the head check from session expiry.
        client = signed_in(second)
        page = client.get(url)
        current = page.context["vote"]
        self.assertTrue(current.get("election") and current.get("due_command"),
                        "The overdue election must offer the rule press even without an ordinary ballot panel.")
        self.assertNotIn("ballot", current, "No ordinary ballot projection may expose election choices.")
        stale = discussion_forms.issue_form(page.wsgi_request, "RECORD_DUE", *args[:2], thread=thread,
                                            window=first["due_head"])
        with mock.patch.object(cq, "catch_up") as sweep:
            sent = client.post(endpoint, {"vote_command": stale})
            self.assertEqual((sent.status_code, sweep.called), (303, False),
                             "The preparation form must never start the election ballot's sweep.")
        self.assertEqual(client.post(endpoint, {"vote_command": current["due_command"]}).status_code, 303,
                         "The form for this ballot must reach the existing election rule.")
        self.assertNotEqual(recorded_acts(thread)[1][0]["act_uuid"], UUID(current["due_head"]),
                            "An unblocked election must leave its old head when the current deadline is checked.")
