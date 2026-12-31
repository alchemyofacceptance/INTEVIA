from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_meetings as meetings, meeting_agenda as agenda, models
from tests.test_board_meeting import together
from tests.test_board_meeting_called import called
from tests import test_cq_clarity as clarity
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class PreparedBusiness(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands
    topic = clarity.CQClarityTests.topic

    def test_stale_writers(self):
        """Two preparers cannot overwrite each other's list or silently save against an older revision."""
        m, (a, b, c) = called(offices=(("SECRETARY", 2),), prepared=True)
        def press(person, title):
            return agenda.prepare(m, person, 0, "add", title=title, words="Keep these words.", kind="NOTE")
        _, other = self.race(lambda: press(b, "Winter work"), lambda: press(c, "Spring work"))
        with self.assertRaises(meetings.Refused):
            other.result()
        self.assertEqual(list(m.agenda.items.values_list("title", flat=True).order_by("position")),
                         ["Declarations of interest", "Winter work"])
        agenda.prepare(m, c, 1, "add", title="Spring work", words="Keep these words.", kind="NOTE")
        self.assertEqual(m.agenda.items.count(), 3)

    def test_preparer(self):
        """The Chair and current Secretary prepare, while an ordinary trustee reads but cannot write."""
        m, (a, b, c) = called(offices=(("SECRETARY", 2),), prepared=True)
        agenda.prepare(m, c, 0, "add", title="Meadow", words="Read the report.", kind="DISCUSSION")
        with self.assertRaises(meetings.Refused):
            agenda.prepare(m, a, 1, "add", title="Not authorised", kind="NOTE")
        url = reverse("board_meeting_agenda", args=[m.board.parent_organism.organism_id, m.meeting_uuid])
        self.assertContains(signed_in(a).get(url), "Meadow")
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertEqual(signed_in(b).get(url).status_code, 404)

    def test_request_answer(self):
        """Acceptance keeps the original request and gives only its asker a Home answer until acknowledged."""
        m, (a, b, c) = called(prepared=True)
        key = uuid4()
        agenda.ask(m, a, key, "Footpath", "What about the gate?")
        row = m.agenda.requests.get(request_uuid=key)
        with transaction.atomic():
            self.assertEqual(len(agenda.home_rows(b, meetings.database_now())), 1)
            self.assertEqual(agenda.home_rows(c, meetings.database_now()), [])
        agenda.answer(m, b, row.pk, True, "Added for discussion.")
        row.refresh_from_db()
        self.assertEqual((row.item.title, row.item.words), (row.title, row.words))
        with transaction.atomic():
            self.assertEqual(len(agenda.home_rows(a, meetings.database_now())), 1)
            self.assertEqual(agenda.home_rows(c, meetings.database_now()), [])
        agenda.acknowledge(m, a, row.pk)
        with transaction.atomic():
            self.assertEqual(agenda.home_rows(a, meetings.database_now()), [])

    def test_serving_and_carry(self):
        """Declarations precede one-at-a-time business, with an explicitly carried item offered once at the next meeting."""
        m, (a, b, c) = called(prepared=True)
        agenda.prepare(m, b, 0, "add", title="Meadow", kind="DISCUSSION")
        agenda.prepare(m, b, 1, "add", title="Paths", words="Keep paths open.", kind="NOTE")
        declaration, meadow, paths = list(m.agenda.items.order_by("position"))
        together(m, (a, b, c))
        meeting_url = reverse("board_meeting", args=[m.board.parent_organism.organism_id, m.meeting_uuid]) + "?tab=business"
        self.assertContains(signed_in(b).get(meeting_url), "Declarations of interest", count=1)
        with self.assertRaises(meetings.Refused):
            agenda.serve(m, b, 2, "serve", meadow.pk)
        agenda.serve(m, b, 2, "serve", declaration.pk)
        agenda.serve(m, b, 3, "finish", declaration.pk, "No declarations.")
        agenda.serve(m, b, 4, "serve", paths.pk)
        with self.assertRaises(meetings.Refused):
            agenda.serve(m, b, 5, "serve", meadow.pk)
        agenda.serve(m, b, 5, "carry", paths.pk, "Discuss in January.")
        meetings.close(m, b, meetings.snapshot(m, b)["mark"])
        with self.assertRaises(meetings.Refused):
            agenda.serve(m, b, 6, "serve", meadow.pk)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.MeetingAgendaItem.objects.filter(pk=paths.pk).update(words="Changed after closing")
        next_meeting = meetings.call(m.board.parent_organism, b, uuid4(), "Next meeting",
                                     meetings.database_now()+timedelta(minutes=10))
        agenda.import_item(next_meeting, b, 0, paths.pk)
        kept = next_meeting.agenda.items.get(source=paths)
        self.assertEqual((kept.words, kept.title), ("Keep paths open.", "Paths"))
        with self.assertRaises(meetings.Refused):
            agenda.import_item(next_meeting, b, 1, paths.pk)
        agenda.prepare(next_meeting, b, 1, "remove", item_id=kept.pk)
        agenda.import_item(next_meeting, b, 2, paths.pk)
        self.assertEqual(next_meeting.agenda.items.get(source=paths).title, "Paths")

    def test_decision(self):
        """A prepared decision binds the existing exact Suggestion motion rather than making its own vote."""
        m, (a, b, c) = called(prepared=True)
        org = m.board.parent_organism.organism_id
        scope = dict(credential=a.credential, organism_uuid=org, circle_uuid=m.board.circle_uuid)
        topic, _, post = self.topic(scope)
        thread = topic["thread_uuid"]
        agenda.prepare(m, b, 0, "add", title="Opening hours", kind="DECISION", suggestion=thread)
        with self.assertRaisesMessage(meetings.Refused, "Choose an available Board Suggestion."):
            agenda.prepare(m, b, 1, "add", title="Footpath", kind="DECISION")
        declaration, decision = list(m.agenda.items.order_by("position"))
        together(m, (a, b, c))
        agenda.serve(m, b, 1, "serve", declaration.pk)
        agenda.serve(m, b, 2, "finish", declaration.pk)
        next_page = signed_in(b).get(reverse("board_meeting", args=[org, m.meeting_uuid]) + "?tab=business")
        self.assertContains(next_page, "Read the Suggestion", count=1)
        agenda.serve(m, b, 3, "serve", decision.pk)
        url = reverse("board_meeting", args=[org, m.meeting_uuid]) + "?tab=business&motion=" + str(thread)
        client = signed_in(b)
        page = client.get(url)
        self.assertContains(page, "Take this Suggestion to the vote")
        result = client.post(url, dict(action="take_motion", shown=page.context["motion_preview"]["token"]))
        self.assertContains(result, "The Board is discussing this Suggestion.")
        self.assertContains(result, "Opening hours", count=1)
        decision.refresh_from_db()
        self.assertEqual(decision.motion.version_uuid, post["version"])
        self.assertEqual(models.MeetingMotion.objects.filter(meeting=m).count(), 1)
        with self.assertRaises(meetings.Refused):
            agenda.serve(m, b, 5, "finish", decision.pk)

    def test_motion_and_item_together(self):
        """A motion and its item of business are recorded together or not at all, once, and only for a person whose standing holds."""
        from copy import copy
        from unittest.mock import patch
        m, (a, b, c) = called(prepared=True)
        topic, _, post = self.topic(dict(credential=a.credential, organism_uuid=m.board.parent_organism.organism_id,
                                         circle_uuid=m.board.circle_uuid))
        thread, version, key = topic["thread_uuid"], post["version"], uuid4()
        agenda.prepare(m, b, 0, "add", title="Opening hours", kind="DECISION", suggestion=thread)
        declaration, decision = list(m.agenda.items.order_by("position"))
        together(m, (a, b, c))
        agenda.serve(m, b, 1, "serve", declaration.pk)
        agenda.serve(m, b, 2, "finish", declaration.pk)
        agenda.serve(m, b, 3, "serve", decision.pk)
        earlier = copy(b)
        earlier.access_epoch -= 1
        with self.assertRaisesMessage(meetings.Refused, "Sign in again before taking a motion."):
            agenda.take_motion(m, earlier, thread, version, key)
        with patch.object(agenda, "_bump", side_effect=DatabaseError), self.assertRaises(DatabaseError):
            agenda.take_motion(m, b, thread, version, key)
        decision.refresh_from_db()
        self.assertEqual((decision.motion, models.MeetingMotion.objects.count()), (None, 0))
        def press():
            return agenda.take_motion(m, b, thread, version, key)
        one, other = self.race(press, press)
        self.assertEqual(one.pk, other.result().pk)
        with self.assertRaises(meetings.Refused):
            agenda.take_motion(m, b, thread, version, uuid4())
        decision.refresh_from_db()
        self.assertEqual((decision.motion_id, models.MeetingMotion.objects.count()), (one.pk, 1))

    def test_withdrawn_decision_left(self):
        """A withdrawn decision can be left for the next meeting without being called decided."""
        from core import meeting_vote
        m, (a, b, c) = called(prepared=True)
        org = m.board.parent_organism.organism_id
        topic, _, post = self.topic(dict(credential=a.credential, organism_uuid=org,
                                         circle_uuid=m.board.circle_uuid))
        thread = topic["thread_uuid"]
        agenda.prepare(m, b, 0, "add", title="Opening hours", kind="DECISION", suggestion=thread)
        declaration, decision = list(m.agenda.items.order_by("position"))
        together(m, (a, b, c))
        agenda.serve(m, b, 1, "serve", declaration.pk)
        agenda.serve(m, b, 2, "finish", declaration.pk)
        agenda.serve(m, b, 3, "serve", decision.pk)
        motion = agenda.take_motion(m, b, thread, post["version"], uuid4())
        meeting_vote.respond(motion, b, post["version"], uuid4(), "WITHDRAW")
        url = reverse("board_meeting", args=[org, m.meeting_uuid]) + "?tab=business"
        page = signed_in(b).get(url)
        self.assertNotContains(page, "Withdrawn motions")
        self.assertContains(page, "Read the account of the Suggestion")
        self.assertNotContains(page, "Decided at this meeting")
        self.assertContains(page, "Leave for the next meeting")
        agenda.serve(m, b, 5, "carry", decision.pk, "Revisit the opening hours.")
        decision.refresh_from_db()
        self.assertEqual(decision.state, "CARRIED")
        meetings.close(m, b, meetings.snapshot(m, b)["mark"])
        later = meetings.call(m.board.parent_organism, b, uuid4(), "Next meeting",
                              meetings.database_now()+timedelta(minutes=10))
        self.assertIn(decision.pk, [item.pk for item in agenda.read(
            later, b, meetings.database_now(), "GATHERING")["carried"]])
        closed = signed_in(b).get(url)
        self.assertNotContains(closed, "Withdrawn motions")
        self.assertContains(closed, "Read the account of the Suggestion")
        agenda.import_item(later, b, 0, decision.pk)
        imported = later.agenda.items.get(source=decision)
        self.assertEqual((imported.kind, imported.suggestion), ("DISCUSSION", None))
        later_url = reverse("board_meeting_agenda", args=[org, later.meeting_uuid])
        self.assertContains(signed_in(b).get(later_url), "A new Suggestion is needed for a vote.")

    def test_unanswered_request_left(self):
        """An unanswered request is offered once for later business without rewriting its original answer."""
        m, (a, b, c) = called(prepared=True)
        org = m.board.parent_organism.organism_id
        agenda.ask(m, a, uuid4(), "Footpath", "Discuss the gate.")
        old = m.agenda.requests.get()
        together(m, (a, b, c))
        old_url = reverse("board_meeting_agenda", args=[org, m.meeting_uuid])
        self.assertContains(signed_in(a).get(old_url), "Not answered before the meeting.")
        meetings.close(m, b, meetings.snapshot(m, b)["mark"])
        later = meetings.call(m.board.parent_organism, b, uuid4(), "Next meeting",
                              meetings.database_now()+timedelta(minutes=10))
        url = reverse("board_meeting_agenda", args=[org, later.meeting_uuid])
        client = signed_in(b)
        self.assertContains(client.get(url), "Footpath")
        self.assertEqual(client.post(url, dict(action="import_request", revision=0, item=old.pk)).status_code, 303)
        item = later.agenda.items.get(source_request=old)
        self.assertEqual((item.title, item.words), (old.title, old.words))
        old.refresh_from_db()
        self.assertIsNone(old.answered_at)
        self.assertNotContains(client.get(url), "Requests not answered before an earlier meeting")

    def test_save_after_open(self):
        """A Secretary's stale preparation form names the opening and returns the unsaved words."""
        m, (a, b, c) = called(offices=(("SECRETARY", 2),), prepared=True)
        url = reverse("board_meeting_agenda", args=[m.board.parent_organism.organism_id, m.meeting_uuid])
        client = signed_in(c)
        self.assertContains(client.get(url + "?kind=NOTE"), "Save item")
        together(m, (a, b, c))
        response = client.post(url, dict(action="add", revision=0, kind="NOTE",
                                         title="Late title", words="Words kept for me.", suggestion=""))
        self.assertContains(response, "The meeting has opened.", status_code=409)
        self.assertContains(response, "Words kept for me.", status_code=409)
        self.assertEqual(m.agenda.items.count(), 1)

    def test_nonseated_preparer_read(self):
        """A nonseated preparer reads ordinary business but not the Board's private decision words."""
        from src.intevia.services import circle_commands
        from tests.cq_authority_support import appoint_board_coordinator
        m, (a, b, c, d, e) = called(size=5, chairs=(), prepared=True)
        org = m.board.parent_organism.organism_id
        appoint_board_coordinator(m.board.parent_organism, m.board, a, b)
        topic, _, _ = self.topic(dict(credential=b.credential, organism_uuid=org,
                                      circle_uuid=m.board.circle_uuid))
        agenda.prepare(m, a, 0, "add", title="Private decision title", words="Private decision words.",
                       kind="DECISION", suggestion=topic["thread_uuid"])
        agenda.prepare(m, a, 1, "add", title="Ordinary business", kind="NOTE")
        participation = models.CircleParticipation.objects.get(circle=m.board, membership__identity=a)
        circle_commands.leave(credential=a.credential, organism_uuid=org, circle_uuid=m.board.circle_uuid,
                              participation_uuid=participation.participation_uuid, request_uuid=uuid4(), confirmed=True)
        url = reverse("board_meeting_agenda", args=[org, m.meeting_uuid])
        page = signed_in(a).get(url)
        self.assertContains(page, "A decision for the Board")
        self.assertContains(page, "Ordinary business")
        self.assertNotContains(page, "Private decision title")
        self.assertNotContains(page, "Private decision words.")


    def test_confirmed_presence_path_before_motion(self):
        """Confirmed attendance appears in the meeting path even before there is a motion."""
        m, people = called(prepared=True)
        together(m, people)
        url = reverse("board_meeting", args=[m.board.parent_organism.organism_id, m.meeting_uuid]) + "?tab=business"
        page = signed_in(people[1]).get(url)
        self.assertContains(page, "was confirmed present.", count=3)
        self.assertNotContains(page, "Nothing has been recorded here yet")

    def test_cancelled_request_answers(self):
        """After cancellation, only a written answer still gives the requester a Home notice."""
        from tests.test_board_meeting_called import board
        lo, (a, b, c) = board(chairs=(1,))
        m = meetings.call(lo, b, uuid4(), "Later meeting",
                          meetings.database_now()+timedelta(hours=2))
        agenda.ask(m, a, uuid4(), "Lights", "Please discuss the lights.")
        agenda.ask(m, a, uuid4(), "Gate", "Please discuss the gate.")
        lights = m.agenda.requests.get(title="Lights")
        gate = m.agenda.requests.get(title="Gate")
        agenda.answer(m, b, lights.pk, True, "")
        agenda.answer(m, b, gate.pk, False, "The gate is already being repaired.")
        meetings.cancel(m, b)
        with transaction.atomic():
            rows = agenda.home_rows(a, meetings.database_now())
        self.assertEqual([(row["title"], row["line"]) for row in rows],
                         [("Your request was answered before the meeting was cancelled", "Gate")])
