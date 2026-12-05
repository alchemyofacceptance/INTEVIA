"""Exercise the signed application routes, their readers and the immutable request at real cuts."""

from datetime import datetime, timedelta
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_applications as applications
from src.intevia.services import circle_commands as circles
from src.intevia.services.circle_participation import CircleAccessRefused
from tests import test_circle_committee_dormancy as committees
from tests import test_circle_vacancy_episode as vacancy
from tests.circle_reason_support import REASON
from tests.s015_0021_support import (
    current_applied_core_head,
    database_now,
    migrate_to_target_with_restore,
)
from tests.test_circle_short_labels import request
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import assert_private, signed_in

MESSAGE = "Please include me. <example> & details\nA second line. " + REASON
SUPPORT = "If you need help, contact INTEVIA Support at team@example.invalid."
HELP = "If you need help, contact a Circle Coordinator."


def page(response):
    return Markup(response.content.decode())


def counts(circle):
    return (
        models.CircleJoinRequest.objects.filter(circle=circle).count(),
        models.CircleAdmissionDecision.objects.filter(request__circle=circle).count(),
        models.CircleParticipation.objects.filter(circle=circle).count(),
    )


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_SUPPORT_ADDRESS=" team@example.invalid ")
class JoinScreenTests(TransactionTestCase):
    def open_circle(self, lo=None, circle=None, holder=None):
        if lo is None:
            lo, holder = ordinary_birth()
            circle = circles.form(**request(lo, holder))
        self.lo, self.circle, self.holder = lo, circle, holder
        self.person = add_member(lo)
        self.member = signed_in(self.person)
        self.coordinator = signed_in(holder)
        args = [lo.organism_id, circle.circle_uuid]
        self.url = reverse("circle_page", args=args)
        self.action = reverse("circle_join", args=args)

    def token(self, client, label, name=None):
        response = client.get(self.url)
        assert_private(self, response)
        self.assertEqual(response.status_code, 200, "An admitted reader must reach this Circle.")
        tree = page(response)
        buttons = [b for b in tree.select("button", type="submit") if b["text"].strip() == label
                   and (name is None or any(p["tag"] == "article" and name in p["text"] for p in b["parents"]))]
        self.assertEqual(len(buttons), 1, f"Expected one available {label} command for this request.")
        button = buttons[0]
        form = next(p for p in button["parents"] if p["tag"] == "form")
        self.assertEqual((form["attrs"]["action"], form["attrs"]["method"]), (self.action, "post"),
                         "A change must use this Circle’s POST route.")
        if button["attrs"].get("name") == "command":
            return button["attrs"]["value"]
        hidden = tree.select("input", name="command", within=form)
        self.assertEqual(len(hidden), 1, "The chosen form needs one signed command.")
        return hidden[0]["attrs"]["value"]

    def post(self, client, token, message=None, *, status=200, **headers):
        data = {"command": token}
        if message is not None:
            data["message"] = message
        response = client.post(self.action, data, **headers)
        assert_private(self, response)
        self.assertEqual(response.status_code, 303, "The form must return to a read.")
        self.assertEqual(response.url.partition("?")[0], self.url, "Return only to the original Circle.")
        self.assertNotIn(token, response.url, "Do not put a command in the return address.")
        self.assertNotIn("message=", response.url, "Do not put an answer in the return address.")
        result = client.get(response.url)
        self.assertEqual(result.status_code, status, "The fresh read must give the authorised response.")
        assert_private(self, result)
        return result

    def ask(self, message=MESSAGE):
        return self.post(self.member, self.token(self.member, "Ask to join"), message)

    def refused(self, response, reason, help_line=HELP):
        tree = page(response)
        cards = tree.select("div", role="alert")
        self.assertEqual(len(cards), 1, "A refusal must give one explanation.")
        parts = [n["text"].strip() for n in tree.select("p", within=cards[0])]
        self.assertEqual(len(parts), 4, "Combine what happened and why, then give effect, next step and help.")
        self.assertIn(reason, parts[0], "Give the actual reason for refusing this step.")
        self.assertTrue(all(parts), "Every part of the refusal must be readable.")
        self.assertEqual(parts[-1], help_line, "Offer help from someone the reader can ask.")
        self.assertFalse(tree.select("form", action=self.action), "A refusal must not resubmit a change.")

    def test_waiting(self):
        """J01: a required reason belongs to one waiting request, never to consent or a place."""
        self.open_circle()
        before = self.member.get(self.url)
        tree = page(before)
        message, = tree.select("textarea", name="message")
        self.assertIn("required", message["attrs"], "A new application must ask for a reason.")
        self.assertTrue(tree.select("p", id=message["attrs"]["aria-describedby"]),
                        "Explain the message audience before the person asks.")
        waiting = self.ask()
        row = models.CircleJoinRequest.objects.get(circle=self.circle)
        self.assertEqual((row.membership.identity_id, row.join_message, counts(self.circle)),
                         (self.person.pk, MESSAGE, (1, 0, 1)), "Keep the exact message without admitting anyone.")
        self.assertNotIn("include me", row.consent_reference, "Message text must stay out of consent.")
        self.assertContains(waiting, "Withdraw request", msg_prefix="The asker must be able to withdraw.")
        self.assertNotContains(waiting, "Ask to join", msg_prefix="There is no second Ask while waiting.")
        self.assertNotContains(waiting, "<example>", msg_prefix="Message markup must stay text.")

    def test_queue(self):
        """J02: only this Circle’s office receives the two requests, with each command bound to its own row."""
        self.open_circle()
        other = add_member(self.lo)
        reader = signed_in(other)
        self.ask()
        self.post(reader, self.token(reader, "Ask to join"), "Second applicant. " + REASON)
        queue = self.coordinator.get(self.url)
        self.assertContains(queue, self.person.display_name, msg_prefix="Show the first requester to the holder.")
        self.assertContains(queue, other.display_name, msg_prefix="Show the second requester to the holder.")
        self.assertContains(queue, "Second applicant.", msg_prefix="Show each applicant’s own reason.")
        self.assertNotContains(queue, "No message supplied.", msg_prefix="Both new requests have reasons.")
        self.assertContains(queue, "&lt;example&gt;", msg_prefix="Escape the stored message for the holder.")
        self.assertEqual(len(page(queue).select("article", classes=("card",))), 2,
                         "Each pending request must occupy one card.")
        for card in page(queue).select("article", classes=("card",)):
            self.assertIn(" UTC", card["text"], "Each request must show its time.")
        private = reader.get(self.url)
        for value in ("Requests to join", self.person.display_name, "include me"):
            self.assertNotContains(private, value, msg_prefix="A different applicant must not read the queue.")
        self.post(self.coordinator, self.token(self.coordinator, "Decline", other.display_name))
        decision = models.CircleAdmissionDecision.objects.get(request__circle=self.circle)
        self.assertEqual(decision.request.membership.identity_id, other.pk, "Answer only the selected person.")

    def test_withdrawal(self):
        """J03: withdrawal is the asker’s single recorded answer and removes the message from both lists."""
        self.open_circle()
        self.ask()
        token = self.token(self.member, "Withdraw request")
        stranger = signed_in(add_member(self.lo))
        self.post(stranger, token, status=404)
        self.assertEqual(counts(self.circle), (1, 0, 1), "Another member cannot withdraw this request.")
        first = self.post(self.member, token)
        self.assertContains(first, "You withdrew your request.", msg_prefix="Identify the completed withdrawal.")
        again = self.post(self.member, token)
        self.assertEqual(counts(self.circle), (1, 1, 1), "Withdrawal replay must add no decision or place.")
        row = models.CircleAdmissionDecision.objects.get(request__circle=self.circle)
        self.assertEqual((row.outcome, row.deciding_identity_id), ("WITHDRAWN", self.person.pk),
                         "The decision must be attributed to the asker.")
        for response in (again, self.coordinator.get(self.url)):
            self.assertNotContains(response, "include me", msg_prefix="Do not expose withdrawn message history.")
        self.token(self.member, "Ask to join")

    def check_answer_time(self, label):
        decision = models.CircleAdmissionDecision.objects.get(request__circle=self.circle)
        self.assertGreater(decision.recorded_at, decision.request.recorded_at,
                           "The answer must have a distinct later time for this check.")
        tree = page(self.member.get(self.url))
        summaries = [s for s in tree.select("summary") if s["text"].strip().startswith(label + " ·")]
        self.assertEqual(len(summaries), 1, "Show one dated answer for the applicant.")
        stamp, = tree.select("time", within=summaries[0])
        self.assertEqual(datetime.fromisoformat(stamp["attrs"]["datetime"]), decision.recorded_at,
                         "Date the answer from the decision record.")
        queue = page(self.coordinator.get(self.url))
        asked = [p for p in queue.select("p") if p["text"].strip().startswith("Asked ")]
        self.assertEqual(len(asked), 1, "Keep the request time in the answered queue.")
        original, = queue.select("time", within=asked[0])
        self.assertEqual(datetime.fromisoformat(original["attrs"]["datetime"]), decision.request.recorded_at,
                         "The Coordinator’s Asked time must still date the request.")

    def test_acceptance(self):
        """J04: accepting once gives one sourced place and retains the message for only the admitted readers."""
        self.open_circle()
        self.ask()
        clock.advance_to(database_now() + timedelta(minutes=5))
        token = self.token(self.coordinator, "Accept")
        self.post(self.coordinator, token)
        self.post(self.coordinator, token)
        self.check_answer_time("Accepted")
        self.assertEqual(counts(self.circle), (1, 1, 2), "An Accept replay must not create a second place.")
        place = models.CircleParticipation.objects.get(circle=self.circle, membership__identity=self.person)
        self.assertEqual((place.decision.route, place.decision.request.join_message, place.decision.deciding_identity_id),
                         ("APPLICATION_MODE", MESSAGE, self.holder.pk), "Preserve the exact request and office basis.")
        for client in (self.member, self.coordinator):
            result = client.get(self.url)
            self.assertContains(result, "Accepted", msg_prefix="Keep the answer for each admitted reader.")
            self.assertContains(result, "include me", msg_prefix="Retain the message with the answer.")
            self.assertNotContains(result, "Withdraw request", msg_prefix="An answer ends the waiting state.")
        outsider = signed_in(add_member(self.lo)).get(self.url)
        self.assertNotContains(outsider, "include me", msg_prefix="Acceptance does not publish a private message.")

    def test_decline(self):
        """J05: declining preserves the private answer without granting a place or disabling a new request."""
        self.open_circle()
        self.ask()
        clock.advance_to(database_now() + timedelta(minutes=5))
        token = self.token(self.coordinator, "Decline")
        self.post(self.coordinator, token)
        self.post(self.coordinator, token)
        self.check_answer_time("Declined")
        self.assertEqual(counts(self.circle), (1, 1, 1), "A declined request gives no place, including on replay.")
        for client in (self.coordinator, self.member):
            response = client.get(self.url)
            self.assertContains(response, "Declined", msg_prefix="The decision remains visible.")
            self.assertContains(response, "include me", msg_prefix="The answer retains the original message.")
        self.assertNotContains(signed_in(add_member(self.lo)).get(self.url), "include me",
                               msg_prefix="A different member cannot read a decline.")
        self.token(self.member, "Ask to join")

    def test_ask_replay(self):
        """J06: the same Ask key recognises only the same message and does not reopen a settled request."""
        self.open_circle()
        token = self.token(self.member, "Ask to join")
        for _ in range(2):
            self.post(self.member, token, MESSAGE)
        self.assertEqual(counts(self.circle), (1, 0, 1), "An identical command must find its original request.")
        changed = self.post(self.member, token, "Different text. " + REASON)
        self.refused(changed, "We could not confirm its details.")
        self.assertContains(changed, "Different text", msg_prefix="Keep the refused answer for the submitting person.")
        self.post(self.coordinator, self.token(self.coordinator, "Decline"))
        self.post(self.member, token, MESSAGE)
        row = models.CircleJoinRequest.objects.get(circle=self.circle)
        self.assertEqual((row.join_message, counts(self.circle)), (MESSAGE, (1, 1, 1)),
                         "Neither a changed nor a late replay may rewrite the first request.")

    def test_stale_ask(self):
        """J07: another open form can neither duplicate a waiting request nor ask again after admission."""
        self.open_circle()
        stale = self.token(self.member, "Ask to join")
        self.ask()
        waiting = self.post(self.member, stale, "Please keep this answer. " + REASON)
        self.refused(waiting, "You’ve already asked to join this Circle.")
        self.assertContains(waiting, "Please keep this answer", msg_prefix="The refused message must be recoverable.")
        self.post(self.coordinator, self.token(self.coordinator, "Accept"))
        joined = self.post(self.member, stale, "Still here. " + REASON)
        self.refused(joined, "You’re already in this Circle.")
        self.assertEqual(counts(self.circle), (1, 1, 2), "The stale form must create no request.")

    def test_settled(self):
        """J08: a settled request refuses both an opposite answer and a late withdrawal."""
        self.open_circle()
        self.ask()
        late = self.token(self.member, "Withdraw request")
        no = self.token(self.coordinator, "Decline")
        self.post(self.coordinator, self.token(self.coordinator, "Accept"))
        self.refused(self.post(self.coordinator, no), "This request is no longer waiting for a decision.", SUPPORT)
        self.refused(self.post(self.member, late), "It is no longer waiting for a decision.")
        self.assertEqual(counts(self.circle), (1, 1, 2), "A stale answer must leave the original decision intact.")

    def test_handover(self):
        """J09: a successor reads prior messages while the former holder loses the queue and an open command."""
        fixture, circle = vacancy.form_with_members()
        self.open_circle(fixture.lo, circle, fixture.actor)
        next_holder = fixture.fx._bystander()
        place = fixture.seat(circle, next_holder)
        self.ask()
        self.post(self.coordinator, self.token(self.coordinator, "Decline"))
        self.ask("Second private request. " + REASON)
        stale = self.token(self.coordinator, "Accept")
        founder = fixture.fx.founder_member
        fixture.appoint(circle, founder, place)
        vacancy.leave(fixture, circle, models.CircleParticipation.objects.get(circle=circle, membership=founder))
        before = counts(circle)
        former = self.coordinator.get(self.url)
        denied = self.post(self.coordinator, stale)
        self.refused(denied, "Only a current Circle Coordinator can answer it.")
        for response in (former, denied):
            for text in ("Requests to join", "include me", "Second private request", self.person.display_name):
                self.assertNotContains(response, text, msg_prefix="The former officer must lose the private reader.")
        self.assertEqual(counts(circle), before, "The superseded command cannot answer a request.")
        successor = signed_in(next_holder.identity).get(self.url)
        for text in ("Requests to join", "include me", "Second private request"):
            self.assertContains(successor, text, msg_prefix="The successor needs both pending and answered records.")

    def test_private_scope(self):
        """J10: neither a foreign reader nor a missing Circle can reveal whether a request exists."""
        self.open_circle()
        self.ask()
        token = self.token(self.coordinator, "Accept")
        _, outsider = ordinary_birth()
        client = signed_in(outsider)
        missing = reverse("circle_page", args=[self.lo.organism_id, uuid4()])
        one, two = client.get(self.url), client.get(missing)
        self.assertEqual((one.status_code, one.content), (404, two.content),
                         "An outside read must match the response for an absent Circle.")
        denied = self.post(client, token, status=404)
        for text in ("River stewards", "include me", "Requests to join", self.person.display_name):
            self.assertNotContains(denied, text, status_code=404, msg_prefix="Private refusal cannot reveal the target.")
        self.assertEqual(counts(self.circle), (1, 0, 1), "An outside submission records nothing.")

    def test_binding(self):
        """J11: a new session, a different Circle and a changed signature cannot use the signed Ask."""
        self.open_circle()
        token = self.token(self.member, "Ask to join")
        self.post(signed_in(self.person), token, status=404)
        self.post(self.member, token + "!", status=404)
        other = circles.form(**request(self.lo, self.holder, "Hill", "Hill walkers"))
        swapped = self.member.post(reverse("circle_join", args=[self.lo.organism_id, other.circle_uuid]),
                                   {"command": token, "message": MESSAGE})
        self.assertEqual(swapped.status_code, 303, "Return the substituted request to a private read.")
        self.assertEqual(self.member.get(swapped.url).status_code, 404, "Another Circle cannot admit this command.")
        self.assertEqual((counts(self.circle), counts(other)), ((0, 0, 1), (0, 0, 1)),
                         "Neither Circle may receive the request.")

    def test_dormancy(self):
        """J12: a held Ask cannot cross effective vacancy expiry or the final place’s closure."""
        fixture, circle = vacancy.form_with_members()
        keeper = fixture.fx._bystander()
        final = fixture.seat(circle, keeper)
        founder = fixture.fx.founder_member
        loss = vacancy.leave(fixture, circle, models.CircleParticipation.objects.get(circle=circle, membership=founder))
        deadline = loss.effective_at + timedelta(hours=720)
        clock.advance_to(deadline - timedelta(minutes=1))
        self.open_circle(fixture.lo, circle, fixture.actor)
        stale = self.token(self.member, "Ask to join")
        before = counts(circle)
        clock.advance_to(deadline + timedelta(microseconds=1))
        dormant = self.post(self.member, stale, "Keep my draft. " + REASON)
        self.refused(dormant, "This Circle is not active.", SUPPORT)
        self.assertContains(dormant, "Keep my draft", msg_prefix="Retain the refused message.")
        vacancy.record_due_pair(fixture, loss)
        circles.leave(credential=keeper.identity.credential, organism_uuid=fixture.lo.organism_id,
                      circle_uuid=circle.circle_uuid, participation_uuid=final.participation_uuid,
                      request_uuid=uuid4(), confirmed=True)
        circle.refresh_from_db()
        self.assertEqual(circle.state, "CLOSED", "The last departure must reach the closed state.")
        self.refused(self.post(self.member, stale, MESSAGE), "This Circle is not active.", SUPPORT)
        self.assertEqual(counts(circle), before, "Neither expired nor closed intake may create a request.")

    def test_reserved_routes(self):
        """J13: an ordinary-looking committee Circle and the Board keep their own admission routes."""
        fixture = committees.CircleCommitteeDormancyTests()
        fixture.setUp()
        committee, _ = fixture.form_mandate()
        person = add_member(fixture.lo)
        client = signed_in(person)
        board = models.Circle.objects.get(parent_organism=fixture.lo, kind="GOVERNANCE")
        for circle in (committee, board):
            response = client.get(reverse("circle_page", args=[fixture.lo.organism_id, circle.circle_uuid]))
            self.assertNotContains(response, "Ask to join", msg_prefix="A reserved Circle needs its own authority.")
            self.assertNotContains(response, "Requests to join", msg_prefix="A reserved route has no ordinary queue.")

    def test_uncertain(self):
        """J14: loss of the response after commit gives a read-only receipt and no second write."""
        self.open_circle()
        token = self.token(self.member, "Ask to join")
        real = applications.submit

        def lost(**data):
            real(**data)
            raise InterfaceError("fixture lost response")

        with patch.object(applications, "submit", side_effect=lost) as submit:
            result = self.post(self.member, token, MESSAGE)
            self.refused(result, "The service could not confirm the outcome.")
            self.assertContains(result, "may already be recorded", msg_prefix="Leave the outcome open.")
            self.assertContains(result, "include me", msg_prefix="Keep the submitting reader’s answer.")
            self.assertNotContains(result, "fixture lost response", msg_prefix="Never publish a driver message.")
            receipt = result.wsgi_request.get_full_path()
            self.member.get(receipt)
            self.assertEqual(submit.call_count, 1, "Reading or refreshing the receipt must not retry.")
        self.assertEqual(counts(self.circle), (1, 0, 1), "The original request must still be recorded once.")
        self.assertEqual(signed_in(self.person).get(receipt).status_code, 404,
                         "A different session cannot recover the private draft.")
        self.token(self.member, "Withdraw request")

    def test_deliberate_post(self):
        """J15: preview, unsafe method and failed CSRF never reach the application writer."""
        self.open_circle()
        token = self.token(self.member, "Ask to join")
        with patch.object(applications, "submit", wraps=applications.submit) as writer:
            self.assertEqual(self.member.get(self.action).status_code, 405, "A GET cannot exercise the command.")
            self.refused(self.post(self.member, token, HTTP_SEC_PURPOSE="prefetch;prerender"),
                         "A preview cannot submit a request or an answer.")
            self.member.handler.enforce_csrf_checks = True
            denied = self.member.post(self.action, {"command": token})
            self.assertEqual(denied.status_code, 403, "The command must also pass CSRF.")
            assert_private(self, denied)
            self.assertFalse(writer.called, "Only an intentional protected POST may reach the writer.")

    def test_reader_failure(self):
        """J16: losing the authorised queue read cannot be reported as an empty list."""
        self.open_circle()
        self.ask()
        with patch.object(applications, "_records", side_effect=DatabaseError("fixture read failure")):
            failed = self.coordinator.get(self.url)
        self.refused(failed, "The request records are unavailable.", SUPPORT)
        for value in ("No requests are waiting.", "include me", "fixture read failure"):
            self.assertNotContains(failed, value, msg_prefix="Do not invent an empty queue or expose its contents.")

    def test_service_replay(self):
        """J17: direct service replay binds the original reason independently of the consent reference."""
        self.open_circle()
        self.ask()
        row = models.CircleJoinRequest.objects.get(circle=self.circle)
        data = {"credential": self.person.credential, "organism_uuid": self.lo.organism_id,
                "circle_uuid": self.circle.circle_uuid, "membership_uuid": row.membership.membership_uuid,
                "request_uuid": row.request_uuid, "consent": row.consent_reference}
        padded = "\n \u00a0" + MESSAGE.replace("\n", "\r\n") + "\t\r\n"
        self.assertEqual(circles.request_place(**data, join_message=padded).pk, row.pk,
                         "Matching evidence must resolve to the recorded request.")
        with self.assertRaises(CircleAccessRefused, msg="Do not accept a different message on an old anchor."):
            circles.request_place(**data, join_message="Another answer. " + REASON)

    def test_immutable_message(self):
        """J18: a direct database edit cannot replace retained request text."""
        self.open_circle()
        self.ask()
        row = models.CircleJoinRequest.objects.get(circle=self.circle)
        with (
            self.assertRaises(DatabaseError, msg="The immutable request guard must reject a rewrite."),
            transaction.atomic(),
            connection.cursor() as cur,
        ):
            cur.execute("UPDATE public.core_circlejoinrequest SET join_message = 'Replacement' WHERE id=%s", [row.pk])
        row.refresh_from_db()
        self.assertEqual(row.join_message, MESSAGE, "The recorded message must remain intact.")

    def test_guarded_reverse(self):
        """J19: an attempted downgrade must refuse before discarding the recorded message."""
        self.open_circle()
        self.ask()
        migration = import_module("core.migrations.0145_circle_join_message")
        with (
            self.assertRaises(DatabaseError, msg="A recorded message must stop removal of its column.") as caught,
            transaction.atomic(),
            connection.cursor() as cur,
        ):
            cur.execute(migration.REVERSE)
        self.assertEqual(caught.exception.__cause__.diag.message_primary,
                         "Reversal would remove a recorded Circle message",
                         "A different database failure does not establish the downgrade guard.")
        self.assertEqual(models.CircleJoinRequest.objects.get(circle=self.circle).join_message, MESSAGE,
                         "A refused reverse may not lose the message.")

    test_guarded_reverse.ISOLATION_FULL_CAPTURE = True

    def test_read_only_after_issue(self):
        """J20: a read-only membership cannot submit the Ask issued before its change of state."""
        self.open_circle()
        stale = self.token(self.member, "Ask to join")
        fixture_membership_state(self.lo, self.holder, self.person, "RESTRICTED")
        refused = self.post(self.member, stale, "A private draft. " + REASON)
        self.refused(refused, "Your membership no longer allows you to ask to join here.")
        self.assertContains(refused, "A private draft", msg_prefix="Preserve the member’s own draft.")
        self.assertNotContains(self.member.get(self.url), "Ask to join", msg_prefix="The read-only view issues no Ask.")
        self.assertEqual(counts(self.circle), (0, 0, 1), "The stale Ask must leave no request.")

    def direct_request(self, reason):
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person)
        at = database_now()
        return models.CircleJoinRequest.objects.create(
            circle=self.circle, membership=member, initiated_by="CIRCLE_MEMBER", consent_reference="fixture",
            enterer_identity=self.person, seat_rule_uuid=self.lo.founding_authority_basis.basis_uuid,
            seat_id=str(member.membership_uuid), occurred_at=at, effective_at=at, received_at=at, join_message=reason,
        )

    def test_message_guard(self):
        """J21: direct ordinary inserts outside the trimmed 180 to 9,999 range fail at the reason guard."""
        self.open_circle()
        for reason in (None, "", " " * 180, "\t" + "x" * 179 + "\u00a0", "a" * 177 + "\r\nb", "z" * 10000):
            with self.subTest(size=len(reason or "")):
                with (
                    self.assertRaises(DatabaseError, msg="The storage guard must reject this reason.") as denied,
                    transaction.atomic(),
                ):
                    self.direct_request(reason)
                self.assertEqual(denied.exception.__cause__.diag.message_primary, "CIRCLE_MESSAGE_SCOPE",
                                 "Only the new message guard proves this refusal.")
                self.assertEqual(denied.exception.__cause__.sqlstate, "23514", "Use the reason constraint failure.")
        self.assertEqual(counts(self.circle), (0, 0, 1), "An invalid insert must leave no request.")

    def test_rollback(self):
        """J22: loss after the inner writer but before outer commit rolls back both text and request."""
        self.open_circle()
        original = circles.request_place

        def interrupt(**kwargs):
            original(**kwargs)
            raise DatabaseError("fixture interrupted transaction")

        with patch.object(circles, "request_place", side_effect=interrupt):
            result = self.ask()
        self.refused(result, "The service could not confirm the outcome.")
        self.assertEqual(counts(self.circle), (0, 0, 1), "The outer transaction must own the whole request.")
        self.assertNotContains(self.coordinator.get(self.url), "include me",
                               msg_prefix="No part of a rolled-back message may appear in the queue.")

    def test_reason_correction(self):
        """J23: an invalid reason returns privately to the editable field without reaching the writer."""
        self.open_circle()
        values = (
            (None, "Add 180 more characters."),
            ("", "Add 180 more characters."),
            (" \t\u00a0" * 60, "Add 180 more characters."),
            ("  <x>" + "a" * 176 + "\t", "Add 1 more character."),
            ("x" * 1000, "Remove 1 character."),
            ("x" * 1005, "Remove 6 characters."),
        )
        with patch.object(circles, "request_place", wraps=circles.request_place) as writer:
            for reason, correction in values:
                with self.subTest(correction=correction, length=len(reason or "")):
                    response = self.ask(reason)
                    tree = page(response)
                    notice, = tree.select("div", role="alert")
                    parts = [p["text"].strip() for p in tree.select("p", within=notice)]
                    self.assertEqual(len(parts), 4, "Combine the refusal and reason, then give effect, advice and help.")
                    explanation = ("Your reason needs at least 180 characters." if correction.startswith("Add")
                                   else "Your reason can have at most 999 characters.")
                    self.assertEqual(parts[0], f"We could not send your request. {explanation} {correction}",
                                     "Give the precise number of characters to add or remove.")
                    self.assertEqual(parts[1], "No request was sent.", "State the effect of the refusal.")
                    self.assertIn("why you chose this Circle and what you would bring", parts[2],
                                  "Suggest how to explain the choice and the contribution.")
                    self.assertEqual(parts[3], HELP, "Give a current route to help.")
                    form, = tree.select("form", action=self.action)
                    field, = tree.select("textarea", name="message", within=form)
                    self.assertEqual(field["text"].removeprefix("\n"), reason or "",
                                     "Preserve the exact draft in the field, including surrounding space.")
                    self.assertFalse(tree.select("x"), "Do not treat the draft as markup.")
                    self.assertFalse(writer.called, "Form validation must stop before the request writer.")
                    self.assertEqual(counts(self.circle), (0, 0, 1), "An invalid length cannot create a record.")
        receipt = response.wsgi_request.get_full_path()
        self.assertEqual(signed_in(self.person).get(receipt).status_code, 404,
                         "A second session cannot read the reason being corrected.")
        command, = tree.select("input", name="command", within=form)
        self.post(self.member, command["attrs"]["value"], REASON)
        self.assertEqual(counts(self.circle), (1, 0, 1), "The corrected form must send one valid request.")
        stale = self.member.get(receipt)
        self.assertFalse(page(stale).select("form", action=self.action),
                         "A stale correction must not offer a second request.")

    def test_reason_edges(self):
        """J24: the signed route stores exactly the counted Unicode reason at both inclusive boundaries."""
        self.open_circle()
        for size in (180, 999):
            with self.subTest(size=size):
                expected = "🌱" * (size - 2) + "\nx"
                text = "\r\n\u00a0" + expected.replace("\n", "\r\n") + "\t\r\n" * 12
                with patch.object(applications, "submit", wraps=applications.submit) as submit:
                    self.ask(text)
                self.assertEqual(submit.call_args.kwargs["message"], expected,
                                 "The form must send only the text it counted.")
                row = models.CircleJoinRequest.objects.filter(circle=self.circle).order_by("-pk").first()
                self.assertIsNotNone(row, "The inclusive boundary must be admitted.")
                self.assertEqual(row.join_message, expected, "Store only the counted reason.")
                self.post(self.member, self.token(self.member, "Withdraw request"))
        self.assertEqual(counts(self.circle), (2, 2, 1), "Each boundary must produce a separate real request.")

    def test_reason_service(self):
        """J25: the ordinary service refuses missing, padded short and over-limit reasons without a form."""
        self.open_circle()
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person)
        for reason in (None, "", " " * 180, "\t" + "x" * 179, "x" * 1000):
            with self.subTest(length=len(reason or "")):
                with self.assertRaises(CircleAccessRefused, msg="The service must enforce the free limits."):
                    circles.request_place(
                        credential=self.person.credential, organism_uuid=self.lo.organism_id,
                        circle_uuid=self.circle.circle_uuid, membership_uuid=member.membership_uuid,
                        request_uuid=uuid4(), consent="fixture", join_message=reason,
                    )
                self.assertEqual(counts(self.circle), (0, 0, 1), "The service must leave no partial application.")

    def test_reason_storage_ceiling(self):
        """J26: the storage guard admits exactly 9,999 trimmed characters without authorising a higher form limit."""
        self.open_circle()
        text = "x" * 9999
        for invalid in ("\u00a0" + REASON, REASON + "\t\r\n", " " + text + " ", "x" * 9998 + "\r\nx"):
            with (
                self.assertRaises(DatabaseError, msg="Reject padding or an oversized stored value.") as denied,
                transaction.atomic(),
            ):
                self.direct_request(invalid)
            self.assertEqual(denied.exception.__cause__.diag.message_primary, "CIRCLE_MESSAGE_SCOPE",
                             "Only the reason guard proves the storage refusal.")
        row = self.direct_request(text)
        row.refresh_from_db()
        self.assertEqual(row.join_message, text, "Do not use the service cap as the storage ceiling.")

    def test_padded_service_reason(self):
        """J28: a direct request records its counted reason once despite different surrounding space on replay."""
        self.open_circle()
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person)
        args = {"credential": self.person.credential, "organism_uuid": self.lo.organism_id,
                "circle_uuid": self.circle.circle_uuid, "membership_uuid": member.membership_uuid,
                "request_uuid": uuid4(), "consent": "fixture"}
        reason = "x" * 178 + "\ny"
        row = circles.request_place(**args, join_message="\n\t" + "x" * 178 + "\r\ny" + "\n" * 1000)
        row.refresh_from_db()
        self.assertEqual(row.join_message, reason, "A direct writer must store exactly 180 characters.")
        same = circles.request_place(**args, join_message="\u2003" + reason + " ")
        self.assertEqual(same.pk, row.pk, "Equivalent whitespace must resolve to the first request.")
        self.assertEqual(counts(self.circle), (1, 0, 1), "A changed representation cannot add a second row.")

    def test_earlier_request(self):
        """J27: upgrading an earlier request preserves its missing reason through replay and decision."""
        self.open_circle()
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person)
        head = current_applied_core_head(connection)
        prior = migrate_to_target_with_restore(self, ("core", "0144_circle_short_labels"))
        at = database_now()
        with transaction.atomic():
            old = prior.get_model("core", "CircleJoinRequest").objects.create(
                circle_id=self.circle.pk, membership_id=member.pk, initiated_by="CIRCLE_MEMBER",
                consent_reference="earlier request", enterer_identity_id=self.person.pk,
                seat_rule_uuid=self.lo.founding_authority_basis.basis_uuid, seat_id=str(member.membership_uuid),
                occurred_at=at, effective_at=at, received_at=at,
            )
        MigrationExecutor(connection).migrate(head)
        same = circles.request_place(
            credential=self.person.credential, organism_uuid=self.lo.organism_id,
            circle_uuid=self.circle.circle_uuid, membership_uuid=member.membership_uuid,
            request_uuid=old.request_uuid, consent=old.consent_reference,
        )
        self.assertEqual((same.pk, same.join_message), (old.pk, None), "Keep the original record without a reason.")
        self.assertContains(self.coordinator.get(self.url), "No message supplied.",
                            msg_prefix="An earlier request has no reason to display.")
        self.post(self.coordinator, self.token(self.coordinator, "Decline"))
        self.assertContains(self.member.get(self.url), "No message supplied.",
                            msg_prefix="Answering cannot invent a reason for the earlier request.")
        self.assertEqual(counts(self.circle), (1, 1, 1), "The same request must survive upgrade and replay.")

    test_earlier_request.ISOLATION_FULL_CAPTURE = True

    def test_applicant_name_after_severance(self):
        """J29: both Coordinator lists show an applicant’s name only through a live resolution."""
        from tests.test_circle_people import rename

        self.open_circle()
        self.ask()
        self.post(self.coordinator, self.token(self.coordinator, "Decline"))
        self.ask()
        current = "Livia Garden"
        rename(self.person, current)

        def request_names(response):
            self.assertEqual(response.status_code, 200, "The Coordinator must reach the Circle.")
            tree = page(response)
            sections = tree.select("section", **{"aria-labelledby": "join-requests"})
            self.assertEqual(len(sections), 1, "There must be one Requests to join section.")
            section = sections[0]
            history = [node for node in tree.select("details", within=section)
                       if any(s["text"].strip() == "Answered requests"
                              for s in tree.select("summary", within=node))]
            self.assertEqual(len(history), 1, "The earlier answer must still be available.")
            waiting = [node["text"] for node in tree.select("strong", within=section)
                       if not any(parent["tag"] == "details" for parent in node["parents"])]
            answered = [node["text"] for node in tree.select("strong", within=history[0])]
            return waiting, answered

        before = self.coordinator.get(self.url)
        with self.subTest(stage="renamed"):
            self.assertEqual(request_names(before), ([current], [current]),
                             "Both requests must show the current resolution name.")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [self.person.pk])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)",
                           [self.person.pk])
            self.assertTrue(cursor.fetchone()[0], "The applicant’s name link must actually be severed.")
        after = self.coordinator.get(self.url)
        with self.subTest(stage="severed"):
            self.assertEqual(request_names(after), (["Member"], ["Member"]),
                             "Keep both requests without disclosing a severed name.")
        for name in (current, self.person.display_name):
            self.assertNotContains(after, name, msg_prefix="No withdrawn or stale name may appear on the page.")
