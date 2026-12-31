from datetime import timedelta
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import patch

from django.http import Http404, QueryDict
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import board_meeting_pages as pages, board_meetings as meetings, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import circle_commands
from src.intevia.services.clock import database_now
from tests.cq_authority_support import appoint_board_coordinator
from tests.test_board_meeting import gather, together
from tests.test_board_meeting_called import board, called
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


class MeetingCallFormTests(SimpleTestCase):
    @override_settings(INTEVIA_BOARD_MEETINGS=False)
    def test_switch_off(self):
        """Every new view returns 404 before reading an identity when the switch is off."""
        request = RequestFactory().get("/")
        for view, args in ((pages.index, [uuid4()]), (pages.call, [uuid4()]),
                           (pages.cancel, [uuid4(), uuid4()]), (pages.detail, [uuid4(), uuid4()]),
                           (pages.status, [uuid4(), uuid4()])):
            with self.assertRaises(Http404):
                view(request, *args)

    def test_ambiguous_local_time(self):
        """The form refuses a local time that occurs twice."""
        form = pages.CallForm(dict(key=uuid4(), title="Budget", day="2026-10-25",
                                   time="01:30", zone="Europe/London"))
        self.assertFalse(form.is_valid())
        self.assertIn("time", form.errors)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class MeetingCallPageTests(TransactionTestCase):
    def start(self, chairs=(1,)):
        self.lo, self.people = board(size=4, chairs=chairs)
        self.list_url = reverse("board_meetings", args=[self.lo.organism_id])
        self.call_url = reverse("board_meeting_call", args=[self.lo.organism_id])

    def form(self, client):
        shown = client.get(self.call_url)
        self.assertEqual(shown.status_code, 200)
        start = database_now() + timedelta(days=2)
        return dict(key=shown.context["form"]["key"].value(), title="Budget",
                    day=start.date().isoformat(), time="15:00", zone="UTC", place="Private room")

    def leave(self, person):
        circle = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        participation = models.CircleParticipation.objects.get(circle=circle, membership__identity=person)
        circle_commands.leave(credential=person.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=circle.circle_uuid, participation_uuid=participation.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)

    def test_double_press(self):
        """Sending the same call form twice creates exactly one meeting and one neutral Event."""
        self.start()
        client = signed_in(self.people[1])
        form = self.form(client)
        self.assertEqual(client.post(self.call_url, form).status_code, 303)
        self.assertEqual(client.post(self.call_url, form).status_code, 303)
        meeting = models.BoardMeeting.objects.get(board__parent_organism=self.lo)
        self.assertEqual((meeting.place, meeting.event.title, meeting.event.description),
                         ("Private room", "Board meeting", ""))
        self.assertEqual(models.Event.objects.filter(event_id__startswith="board-meeting:").count(), 1)

    def test_caller_without_seat(self):
        """The vacancy caller without a seat may call without seeing the private Board list."""
        self.start(chairs=())
        circle = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        appoint_board_coordinator(self.lo, circle, self.people[0], self.people[1])
        self.leave(self.people[0])
        client = signed_in(self.people[0])
        form = self.form(client)
        self.assertEqual(client.post(self.call_url, form).status_code, 303)
        page = client.get(self.list_url)
        self.assertContains(page, "Only trustees can read")
        self.assertNotContains(page, "Private room")

    def test_other_people_read_no_calls(self):
        """A stranger, a member and a former trustee cannot read the Board's private list."""
        self.start()
        client = signed_in(self.people[1])
        self.assertEqual(client.post(self.call_url, self.form(client)).status_code, 303)
        _, strangers = board()
        member = add_member(self.lo)
        former = self.people[-1]
        self.leave(former)
        for person in (strangers[0], member, former):
            with self.subTest(person=person.pk):
                self.assertEqual(signed_in(person).get(self.list_url).status_code, 404)

    def test_only_caller_can_open_call(self):
        """A trustee without calling authority is offered no calling button or form."""
        self.start()
        client = signed_in(self.people[-1])
        self.assertNotContains(client.get(self.list_url), "Call a Board meeting")
        self.assertEqual(client.get(self.call_url).status_code, 404)

    def test_cancel_second_press(self):
        """The cancellation preview saves nothing until a confirmed second press."""
        self.start()
        client = signed_in(self.people[1])
        self.assertEqual(client.post(self.call_url, self.form(client)).status_code, 303)
        meeting = models.BoardMeeting.objects.get(board__parent_organism=self.lo)
        url = reverse("board_meeting_cancel", args=[self.lo.organism_id, meeting.meeting_uuid])
        self.assertContains(client.get(url), "Are you sure")
        self.assertFalse(models.BoardMeetingClose.objects.filter(meeting=meeting).exists())
        self.assertEqual(client.post(url, {}).status_code, 409)
        self.assertFalse(models.BoardMeetingClose.objects.filter(meeting=meeting).exists())
        self.assertEqual(client.post(url, {"confirm": "yes"}).status_code, 303)
        self.assertTrue(models.BoardMeetingClose.objects.filter(meeting=meeting).exists())
        self.assertContains(client.get(self.list_url), "The path here")


class MeetingDrawingTests(SimpleTestCase):
    def test_tab_default(self):
        """The plain meeting address follows presence and the meeting's business outside its active time."""
        early = dict(phase="WAITING", own_state="ABSENT", current_motions=[], settled_motions=[])
        self.assertEqual(pages._meeting_tab(early, None), "attendance")
        self.assertEqual(pages._meeting_tab(early | {"phase": "OPEN", "own_state": "PRESENT"}, None), "business")
        self.assertEqual(pages._meeting_tab(early | {"phase": "OPEN"}, None), "attendance")
        self.assertEqual(pages._meeting_tab(early | {"phase": "CLOSED", "settled_motions": [1]}, None), "business")
        self.assertEqual(pages._meeting_tab(early | {"phase": "CLOSED"}, "business"), "business")

    def test_tab_links(self):
        """Explicit tab links and refresh addresses retain the chosen tab with a notice for another action."""
        context = dict(meeting_url="/meeting/", change_mark="abc", selection={}, active=True, own_state="PRESENT",
                       offered=[1], current_motions=[dict(vote=dict(phase="VOTING", commands={"check_vote": []}))])
        pages._tab_context(context, "attendance")
        self.assertEqual(context["meeting_url"], "/meeting/?tab=attendance")
        self.assertEqual(context["refresh_url"], "/meeting/?tab=attendance&seen=abc")
        self.assertEqual(context["business_need"], "vote open")
        self.assertEqual(context["attendance_need"], "confirm presence")

    def test_tab_post(self):
        """A POST remains on its explicit tab and legacy forms without a tab follow their action."""
        context = dict(phase="OPEN", own_state="PRESENT")
        self.assertEqual(pages._meeting_tab(context, "attendance", "here"), "attendance")
        self.assertEqual(pages._meeting_tab(context, None, "leave"), "attendance")
        self.assertEqual(pages._meeting_tab(context, None, "send_vote"), "business")
        self.assertEqual(pages._meeting_tab(context, None, business_link=True), "business")

    def test_poll_mark_ignores_clock(self):
        """An advancing clock without a change in the meeting does not raise a change notice."""
        person = SimpleNamespace(pk=1)
        view = dict(phase="OPEN", mark="same", leader=None, present=[1, 2, 3], waiting=[],
                    names={1: "A", 2: "B", 3: "C"}, can_confirm=[], selection={"state": "ASKING"},
                    mine=None)
        first = pages._fingerprint(view, None, person)
        self.assertEqual(first, pages._fingerprint(view | {"at": "later"}, None, person))
        self.assertNotEqual(first, pages._fingerprint(view | {"selection": {"state": "ASKING", "answered": 1}},
                                                      None, person))

    def test_confirmation_retains_shown_name(self):
        """A stale confirmation still reports the name originally offered by the page."""
        person = SimpleNamespace(pk=1)
        meeting = SimpleNamespace(meeting_uuid=uuid4())
        token = pages._token(meeting, person, "confirm", {"names": {"20": "Cedar Meadow"}, "multiple": False})
        data = QueryDict(mutable=True)
        data.update({"shown": token, "arrival": "20"})
        with patch.object(pages, "_confirm_one", return_value=
                {"arrival": 20, "saved": False, "name": None}) as saved:
            self.assertEqual(pages._confirm_names(meeting, person, data), [
                {"name": "Cedar Meadow", "saved": False}])
            saved.assert_called_once_with(meeting, person, 20)

    def test_confirmation_grant_is_bound_to_reader(self):
        """A confirmation form belongs to the meeting and trustee to whom it was drawn."""
        meeting = SimpleNamespace(meeting_uuid=uuid4())
        token = pages._token(meeting, SimpleNamespace(pk=1), "confirm", {})
        with self.assertRaises(meetings.Refused):
            pages._read_token(meeting, SimpleNamespace(pk=2), "confirm", token)
        with self.assertRaises(meetings.Refused):
            pages._read_token(SimpleNamespace(meeting_uuid=uuid4()), SimpleNamespace(pk=1), "confirm", token)

    def test_minute_changes_digest(self):
        """A witness becoming eligible changes the poll mark without a new database step."""
        person = SimpleNamespace(pk=3)
        view = dict(phase="OPEN", mark="same", leader=None, present=[1, 2, 3], waiting=[],
                    names={1: "A", 2: "B", 3: "C"}, can_confirm=[], selection={}, mine=None)
        before = view | {"page_records": {"pending_reports": [{"can_yes": False}]}}
        after = view | {"page_records": {"pending_reports": [{"can_yes": True}]}}
        self.assertNotEqual(pages._fingerprint(before, None, person), pages._fingerprint(after, None, person))

    def test_refresh_is_not_a_report(self):
        """The report refresh action never calls the departure writer."""
        data = QueryDict("action=report&refresh=yes&reason=Unsent")
        with patch.object(pages, "_report") as report:
            self.assertEqual(pages._press(None, None, data), [])
            report.assert_not_called()


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class MeetingPeoplePageTests(TransactionTestCase):
    def start(self, size=3, chairs=(1,)):
        self.meeting, self.people = called(size, chairs)
        self.org = self.meeting.board.parent_organism.organism_id
        self.plain_url = reverse("board_meeting", args=[self.org, self.meeting.meeting_uuid])
        self.url = self.plain_url + "?tab=attendance"
        self.business_url = self.plain_url + "?tab=business"
        self.status_url = reverse("board_meeting_status", args=[self.org, self.meeting.meeting_uuid])
        self.clients = [signed_in(p) for p in self.people]

    def test_two_tab_addresses(self):
        """The default follows confirmed presence and both explicit addresses keep one shared path."""
        self.start()
        client = self.clients[0]
        self.assertEqual(client.get(self.plain_url).context["tab"], "attendance")
        together(self.meeting, self.people)
        self.assertEqual(client.get(self.plain_url).context["tab"], "business")
        att = client.get(self.url)
        business = client.get(self.business_url)
        self.assertContains(att, "Your attendance")
        self.assertNotContains(att, "On the table")
        self.assertContains(business, "On the table")
        self.assertNotContains(business, "Your attendance</h2>")
        self.assertEqual(att.context["history"], business.context["history"])
        self.assertEqual(att.context["change_mark"], business.context["change_mark"])

    def test_add_suggestion_present(self):
        """An authorised present trustee can open a Suggestion form even with no waiting motions."""
        self.start()
        together(self.meeting, self.people)
        client = self.clients[0]
        page = client.get(self.business_url)
        self.assertContains(page, "Waiting for its turn")
        self.assertContains(page, "Add a Suggestion")
        self.assertFalse(page.context["waiting_motions"])
        form = client.get(page.context["suggestion_start_url"])
        self.assertEqual(form.status_code, 200)
        self.assertEqual(form.context["board_circle"], self.meeting.board.circle_uuid)
        self.assertEqual(form.context["entered"]["type"], "SUGGESTION")

    def test_add_suggestion_not_offered(self):
        """A trustee without confirmed presence or START permission is not offered the link."""
        from src.intevia.services import discussion
        self.start()
        client = self.clients[0]
        self.assertNotContains(client.get(self.business_url), "Add a Suggestion")
        x, _, _ = together(self.meeting, self.people)
        real_categories = discussion.board_categories

        def read_only(**kwargs):
            listing = real_categories(**kwargs)
            for row in listing["categories"]:
                row["can_start_topic"] = False
            return listing

        with patch.object(discussion, "board_categories", side_effect=read_only):
            self.assertNotContains(client.get(self.business_url), "Add a Suggestion")
        meetings.leave(self.meeting, self.people[0], x.pk)
        self.assertNotContains(client.get(self.business_url), "Add a Suggestion")

    def test_suggestion_meeting_return(self):
        """The signed start form keeps its same-meeting Business return through correction and receipt."""
        self.start()
        together(self.meeting, self.people)
        client = self.clients[0]
        form = client.get(client.get(self.business_url).context["suggestion_start_url"])
        action = reverse("discussion_start", args=(self.org, self.meeting.board.circle_uuid))
        payload = dict(command=form.context["command"], category=form.context["category"]["category_uuid"],
                       type="SUGGESTION", title="Repair the west fence", markdown="")
        refused = client.post(action, payload)
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.context["meeting_return_url"], self.business_url)
        self.assertContains(refused, "Repair the west fence", status_code=400)
        saved = client.post(action, payload | {"markdown": "Repair the fence before winter.",
                                              "meeting": "https://example.invalid/elsewhere"})
        self.assertEqual(saved.status_code, 303)
        topic = client.get(saved["Location"])
        self.assertContains(topic, "Repair the west fence")
        self.assertContains(topic, f'href="{self.business_url}">Back to the meeting</a>')
        self.assertEqual(client.get(topic.context["meeting_return_url"]).context["tab"], "business")

    def test_suggestion_foreign_return_refused(self):
        """A foreign address supplied as a meeting return is refused rather than used as a link."""
        self.start()
        together(self.meeting, self.people)
        client = self.clients[0]
        start = reverse("discussion_start_form", args=(self.org, self.meeting.board.circle_uuid))
        for address in ("https://example.invalid/elsewhere", "//example.invalid/elsewhere"):
            with self.subTest(address=address):
                response = client.get(start, {"meeting": address})
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, "Back to the meeting", status_code=404)

    def test_press_stays_on_attendance(self):
        """An attendance POST retains its explicit address and common receipt after presence changes."""
        self.start()
        x, _, _ = together(self.meeting, self.people)
        response = self.clients[0].post(self.url, {"action": "leave", "arrival": x.pk})
        self.assertEqual(response.context["tab"], "attendance")
        self.assertContains(response, "Your departure was recorded.")
        self.assertEqual(response.context["refresh_url"].split("&")[0], self.url)

    def test_detail_access(self):
        """The meeting and change check remain private to current trustees, not callers without seats."""
        self.start(size=5, chairs=())
        lo = self.meeting.board.parent_organism
        founder, former = self.people[0], self.people[-1]
        appoint_board_coordinator(lo, self.meeting.board, founder, self.people[1])
        for person in (founder, former):
            participation = models.CircleParticipation.objects.get(
                circle=self.meeting.board, membership__identity=person)
            circle_commands.leave(credential=person.credential, organism_uuid=self.org,
                                  circle_uuid=self.meeting.board.circle_uuid,
                                  participation_uuid=participation.participation_uuid,
                                  request_uuid=uuid4(), confirmed=True)
        _, outsiders = board()
        for person in (founder, former, add_member(lo), outsiders[0]):
            client = signed_in(person)
            with self.subTest(person=person.pk):
                self.assertEqual(client.get(self.url).status_code, 404)
                self.assertEqual(client.get(self.business_url).status_code, 404)
                self.assertEqual(client.get(self.status_url).status_code, 404)
        self.assertEqual(self.clients[1].get(self.url).status_code, 200)

    def test_self_confirmation_not_offered(self):
        """The page never offers one's own arrival for confirmation."""
        self.start()
        a, b, _ = self.people
        x, y = gather(self.meeting, (a, b))
        page = self.clients[0].get(self.url)
        self.assertContains(page, "Waiting for confirmation")
        self.assertEqual([r["arrival"] for r in page.context["offered"]], [y.pk])
        refused = self.clients[0].post(self.url, {"action": "confirm", "arrival": x.pk,
                                                 "shown": page.context["confirmation_token"]})
        self.assertEqual(refused.status_code, 409)
        x.refresh_from_db()
        self.assertIsNone(x.confirmed_at)

    def test_stale_batch_names(self):
        """A leader's batch can confirm several people and report a stale arrival by its displayed name."""
        self.start(size=4)
        a, b, c, d = self.people
        x, y, z, w = gather(self.meeting, self.people)
        meetings.confirm(self.meeting, a, y.pk)
        page = self.clients[1].get(self.url)
        self.assertTrue(page.context["multiple"])
        names = {r["arrival"]: r["name"] for r in page.context["offered"]}
        self.assertEqual(set(names), {x.pk, z.pk, w.pk})
        meetings.leave(self.meeting, c, z.pk)
        result = self.clients[1].post(self.url, {"action": "confirm", "shown": page.context["confirmation_token"],
                                                "arrival": [x.pk, z.pk, w.pk]})
        self.assertContains(result, names[z.pk] + " was not confirmed.", status_code=409)
        self.assertContains(result, names[x.pk] + " is confirmed.", status_code=409)
        self.assertContains(result, names[w.pk] + " is confirmed.", status_code=409)
        w.refresh_from_db()
        self.assertIsNotNone(w.confirmed_at)
        x.refresh_from_db()
        z.refresh_from_db()
        self.assertIsNotNone(x.confirmed_at)
        self.assertIsNone(z.confirmed_at)

    def test_return_needs_confirmation(self):
        """Leaving and returning through the page requires a fresh arrival and witness."""
        self.start()
        a, b, _ = self.people
        client = self.clients[0]
        self.assertContains(client.get(self.url), "Say when you are here.")
        self.assertContains(client.post(self.url, {"action": "here", "after": ""}), "Waiting for confirmation")
        first = models.BoardMeetingHere.objects.get(meeting=self.meeting, identity=a)
        chair = meetings.say_here(self.meeting, b)
        meetings.confirm(self.meeting, a, chair.pk)
        meetings.confirm(self.meeting, b, first.pk)
        self.assertContains(client.get(self.url), "Your presence is confirmed")
        self.assertContains(client.post(self.url, {"action": "leave", "arrival": first.pk}), "I am here")
        self.assertContains(client.post(self.url, {"action": "here", "after": first.pk}), "Waiting for confirmation")
        returned = models.BoardMeetingHere.objects.get(meeting=self.meeting, identity=a, gone_at=None)
        self.assertNotEqual(returned.pk, first.pk)
        self.assertIsNone(returned.confirmed_at)

    def test_chosen_leader(self):
        """A single current nominee receives one answer from each present trustee and leads once chosen."""
        self.start(chairs=())
        a, b, c = self.people
        together(self.meeting, self.people)
        page = self.clients[0].get(self.url)
        self.assertTrue(page.context["selection"]["can_propose"])
        proposed = self.clients[0].post(self.url, {"action": "propose", "nominee": b.pk,
                                                 "mark": page.context["selection"]["mark"]})
        self.assertEqual(proposed.status_code, 200)
        self.assertContains(proposed, "has been put forward")
        choice = proposed.context["selection"]["choice"]
        answer = {"action": "answer", "choice": choice, "answer": "yes"}
        self.assertEqual(self.clients[0].post(self.url, answer).status_code, 200)
        self.assertEqual(self.clients[0].post(self.url, answer).status_code, 409)
        chosen = self.clients[2].post(self.url, answer)
        self.assertContains(chosen, "The trustees present chose this trustee to lead this meeting.")
        self.assertEqual(models.MeetingAnswer.objects.filter(nomination_id=choice).count(), 2)
        self.assertEqual(meetings.snapshot(self.meeting, b)["leader"]["person"], b.pk)

    def test_close_second_press(self):
        """The close preview saves nothing and a changed attendance list requires a fresh confirmation."""
        self.start()
        a, b, c = self.people
        x, y, z = together(self.meeting, self.people)
        client = self.clients[1]
        preview = client.get(self.business_url + "&close=1")
        self.assertContains(preview, "Close the meeting with this list?")
        self.assertEqual(len(preview.context["present"]), 3)
        self.assertFalse(models.BoardMeetingClose.objects.filter(meeting=self.meeting).exists())
        self.assertEqual(client.post(self.url, {"action": "close"}).status_code, 409)
        meetings.leave(self.meeting, c, z.pk)
        self.assertEqual(client.post(self.url, {"action": "close", "shown": preview.context["close_token"]}).status_code, 409)
        self.assertFalse(models.BoardMeetingClose.objects.filter(meeting=self.meeting).exists())
        fresh = client.get(self.business_url + "&close=1")
        self.assertEqual(len(fresh.context["present"]), 2)
        closed = client.post(self.business_url, {"action": "close", "shown": fresh.context["close_token"]})
        self.assertEqual(closed.context["tab"], "business")
        self.assertContains(client.get(self.url), "Present when the meeting ended")
        self.assertEqual(models.BoardMeetingClose.objects.get(meeting=self.meeting).snapshot["present"],
                         sorted([a.pk, b.pk]))

    def test_change_check_with_or_without_script(self):
        """The digest changes on an arrival and the manual check displays the change notice."""
        self.start()
        page = self.clients[0].get(self.url)
        original = page.context["change_mark"]
        self.assertEqual(self.clients[0].get(self.status_url).json(), {"mark": original})
        meetings.say_here(self.meeting, self.people[1])
        self.assertNotEqual(self.clients[0].get(self.status_url).json()["mark"], original)
        changed = self.clients[0].get(page.context["refresh_url"])
        self.assertTrue(changed.context["changed"])
        self.assertContains(changed, "Something has changed at this meeting.")

    def test_read_saves_end_with_one_snapshot(self):
        """A late reader draws the final attendance from one snapshot and saves the due end."""
        self.start()
        together(self.meeting, self.people)
        advance_to(self.meeting.starts_at + timedelta(hours=13))
        with patch.object(meetings, "snapshot", wraps=meetings.snapshot) as snapshot:
            page = signed_in(self.people[0]).get(self.url)  # A sign-in ends after eight hours.
        self.assertContains(page, "Present when the meeting ended")
        self.assertEqual(snapshot.call_count, 1)
        self.assertEqual(models.BoardMeetingClose.objects.get(meeting=self.meeting).snapshot["present"],
                         sorted(p.pk for p in self.people))

    def report_form(self, client, arrival, reason="Connection lost"):
        page = client.get(self.url)
        return dict(action="report", arrival=arrival.pk, reason=reason, shown=page.context["report_token"])

    def test_departure_minute_and_back(self):
        """Only the invited trustee can confirm after a minute and only the subject can return."""
        self.start()
        a, b, c = self.people
        x, y, z = together(self.meeting, self.people)
        first = self.clients[1].post(self.url, self.report_form(self.clients[1], x))
        self.assertContains(first, "Connection lost")
        step = models.MeetingDeparture.objects.get(action="REPORT")
        self.assertEqual(step.asked_id, z.pk)
        press = dict(action="departure_yes", invitation=step.pk)
        original = self.clients[2].get(self.status_url).json()["mark"]
        self.assertFalse(self.clients[2].get(self.url).context["pending_reports"][0]["can_yes"])
        self.assertEqual(self.clients[2].post(self.url, press).status_code, 409)
        advance_to(step.recorded + timedelta(minutes=1))
        self.assertNotEqual(self.clients[2].get(self.status_url).json()["mark"], original)
        self.assertTrue(self.clients[2].get(self.url).context["pending_reports"][0]["can_yes"])
        self.assertEqual(self.clients[1].post(self.url, press).status_code, 409)
        self.assertEqual(self.clients[2].post(self.url, press).status_code, 200)
        yes = models.MeetingDeparture.objects.get(action="YES")
        self.assertContains(self.clients[0].get(self.url), "I am back")
        back = dict(action="back", invitation=yes.pk)
        self.assertEqual(self.clients[2].post(self.url, back).status_code, 409)
        restored = self.clients[0].post(self.url, back)
        self.assertContains(restored, "Your presence is confirmed")
        self.assertContains(restored, "came back")
        self.assertEqual(self.clients[0].post(self.url, back).status_code, 409)

    def test_departure_still_here(self):
        """The reported trustee alone can end the report by saying they are still here."""
        self.start()
        x, y, z = together(self.meeting, self.people)
        self.clients[1].post(self.url, self.report_form(self.clients[1], x))
        step = models.MeetingDeparture.objects.get(action="REPORT")
        press = dict(action="departure_here", invitation=step.pk)
        self.assertEqual(self.clients[1].post(self.url, press).status_code, 409)
        self.assertContains(self.clients[0].get(self.url), "I am still here")
        self.assertEqual(self.clients[0].post(self.url, press).status_code, 200)
        self.assertEqual(self.clients[2].post(self.url, dict(action="departure_no", invitation=step.pk)).status_code, 409)
        self.assertEqual(models.MeetingDeparture.objects.get(previous=step).action, "HERE")

    def test_report_leader_and_no(self):
        """A confirmed peer can report the leader but only the invited witness can say No."""
        self.start()
        x, y, z = together(self.meeting, self.people)
        form = self.report_form(self.clients[0], y)
        wrong = form | {"arrival": z.pk}
        self.assertContains(self.clients[0].post(self.url, wrong), "Nothing changed", status_code=409)
        self.assertFalse(models.MeetingDeparture.objects.exists())
        self.assertEqual(self.clients[0].post(self.url, form).status_code, 200)
        step = models.MeetingDeparture.objects.get(action="REPORT")
        press = dict(action="departure_no", invitation=step.pk)
        self.assertEqual(self.clients[0].post(self.url, press).status_code, 409)
        self.assertEqual(self.clients[2].post(self.url, press).status_code, 200)
        self.assertEqual(models.MeetingDeparture.objects.get(previous=step).action, "NO")

    def test_report_refresh_keeps_reason(self):
        """A stale report changes nothing and keeps the reason on a fresh page."""
        self.start(size=4)
        x, y, z, w = together(self.meeting, self.people)
        form = self.report_form(self.clients[1], x, "Lost <signal>")
        meetings.leave(self.meeting, self.people[0], x.pk)
        page = self.clients[1].post(self.url, form)
        self.assertContains(page, "Nothing changed", status_code=409)
        self.assertContains(page, "Lost &lt;signal&gt;", status_code=409)
        self.assertFalse(models.MeetingDeparture.objects.exists())
        refreshed = self.clients[1].post(self.url, form | {"refresh": "yes"})
        self.assertContains(refreshed, "Lost &lt;signal&gt;")
        self.assertFalse(models.MeetingDeparture.objects.exists())

    def test_ask_next_person(self):
        """After two minutes only the original reporter can ask the next eligible witness."""
        self.start(size=4)
        x, y, z, w = together(self.meeting, self.people)
        self.clients[1].post(self.url, self.report_form(self.clients[1], x))
        step = models.MeetingDeparture.objects.get(action="REPORT")
        press = dict(action="departure_next", invitation=step.pk)
        self.assertEqual(self.clients[1].post(self.url, press).status_code, 409)
        advance_to(step.recorded + timedelta(minutes=2))
        self.assertContains(self.clients[1].get(self.url), "Ask the next person")
        self.assertEqual(self.clients[0].post(self.url, press).status_code, 409)
        self.assertEqual(self.clients[1].post(self.url, press).status_code, 200)
        new = models.MeetingDeparture.objects.get(previous=step)
        self.assertNotEqual(new.asked_id, step.asked_id)
        self.assertEqual(self.clients[1].post(self.url, press).status_code, 409)

    def test_voluntary_path(self):
        """Voluntary departure and confirmed return appear newest first."""
        self.start()
        x, y, z = together(self.meeting, self.people)
        self.clients[0].post(self.url, dict(action="leave", arrival=x.pk))
        self.clients[0].post(self.url, dict(action="here", after=x.pk))
        arrived = models.BoardMeetingHere.objects.get(meeting=self.meeting, identity=self.people[0], gone_at=None)
        meetings.confirm(self.meeting, self.people[1], arrived.pk)
        page = self.clients[0].get(self.url)
        history = page.context["history"]
        self.assertTrue(history[0]["strong"].endswith("came back"))
        self.assertTrue(history[1]["strong"].endswith("left"))
        self.assertGreaterEqual(history[0]["at"], history[1]["at"])

    def test_report_reason_for_participants(self):
        """An absent trustee who has not participated can see the invitation but not its reason."""
        self.start(size=4)
        x, y, z = together(self.meeting, self.people[:3])
        self.clients[1].post(self.url, self.report_form(self.clients[1], x, "Private connection reason"))
        self.assertContains(self.clients[2].get(self.url), "Private connection reason")
        absent = self.clients[3].get(self.url)
        self.assertNotContains(absent, "Private connection reason")
        self.assertContains(absent, "was asked to confirm")
