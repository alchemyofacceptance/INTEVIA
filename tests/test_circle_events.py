from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models as m
from src.intevia.services import circle_commands as commands
from src.intevia.services.clock import database_now
from tests import discussion_support, s015_0021_support as support, test_law_acts as fixtures
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class Events(TransactionTestCase):
    def setUp(self):
        self.lo, self.planner = fixtures.ordinary_birth()
        self.org = self.lo.organism_id
        self.lead = signed_in(self.planner)
        self.group = commands.form(credential=self.planner.credential, organism_uuid=self.org,
                                   circle_uuid=uuid4(), kind="GENERIC", name="Wetland Volunteers",
                                   short_label="Wetland", purpose="Care for the meadow.", request_uuid=uuid4())
        self.args = [self.org, self.group.circle_uuid]
        self.kw = dict(organism_uuid=self.org, circle_uuid=self.group.circle_uuid)
        self.member = fixtures.add_member(self.lo)
        self.reader = signed_in(self.member)
        membership = m.OrganismMembership.objects.get(identity=self.member, living_organism=self.lo)
        request = commands.request_place(**self.kw, credential=self.member.credential,
                                         membership_uuid=membership.membership_uuid, request_uuid=uuid4(),
                                         join_message=discussion_support.REASON, consent="Join the survey")
        self.place = commands.admit(**self.kw, credential=self.planner.credential, request_uuid=request.request_uuid)
        self.plan = reverse("circle_event_plan", args=self.args)
        self.data = dict(title="Wetland survey planning", words="We plan the spring survey of the north reed bed.",
                         day=str((database_now() + timedelta(days=14)).date()), time="19:00", zone="Europe/London",
                         minutes=60, where="online", call_link="https://example.org/meeting")
        self.link = self.create()
        self.item = m.CircleEvent.objects.get(circle=self.group)

    def create(self):
        key = self.lead.get(self.plan).context["form"]["key"].value()
        response = self.lead.post(self.plan, dict(self.data, key=key))
        self.assertEqual(response.status_code, 302)
        return response.url

    def answer(self, value):
        return self.reader.post(self.link, dict(key=self.reader.get(self.link).context["key"], answer=value))

    def test_plan(self):
        """A Coordinator plans an event which a member can open from the Circle."""
        self.assertContains(self.reader.get(reverse("circle_page", args=self.args)), self.link)
        self.assertContains(self.reader.get(self.link), self.data["call_link"])
        self.assertEqual(self.reader.get(self.plan).status_code, 404)

    def test_other_circle(self):
        """A member of another Circle and a stranger see the same unavailable words."""
        other, outsider = discussion_support.independent_circle(self.lo, self.planner, name="Bird walks", short_label="Birds")
        stranger = support.register_test_learner(username="visitor-"+uuid4().hex)
        for person in (outsider, stranger):
            client = signed_in(person)
            for response in (client.get(self.link), client.post(self.link, {"answer": "yes"})):
                self.assertContains(response, "Page unavailable", status_code=404)
                self.assertTemplateUsed(response, "core/organisation_unavailable.html")
                self.assertNotContains(response, self.item.call_link, status_code=404)
                self.assertNotContains(response, self.item.title, status_code=404)

    def test_one_reply(self):
        """Changing a yes to a no leaves just one answer."""
        self.assertEqual(self.answer("yes").status_code, 302)
        self.assertContains(self.reader.get(self.link), "Who is coming")
        self.assertEqual(self.answer("no").status_code, 302)
        self.assertFalse(self.item.replies.get().coming)
        self.assertNotContains(self.reader.get(self.link), "Who said no")
        self.assertContains(self.lead.get(self.link), "Who said no")

    def test_share_of_yes(self):
        """The Circle's page counts who answered yes, names nobody, and tells a member of another Circle nothing."""
        self.answer("yes")
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=database_now())
        page = reverse("circle_page", args=self.args)
        said = " ".join(self.reader.get(page).content.decode().split("Answered yes to a Circle event")[1].split("</dd>")[0].split())
        self.assertIn("1 of 2 members", said)
        _, outsider = discussion_support.independent_circle(self.lo, self.planner, name="Bird walks", short_label="Birds")
        read = signed_in(outsider).get(page)
        self.assertContains(read, "can see this.")
        self.assertNotContains(read, "1 of 2 members")

    def test_started(self):
        """Once the event starts even an already open form cannot answer."""
        key = self.reader.get(self.link).context["key"]
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=database_now())
        self.assertEqual(self.reader.post(self.link, dict(key=key, answer="yes")).status_code, 404)
        self.assertFalse(self.item.replies.exists())

    def edit(self, action, **values):
        address = reverse("circle_event_"+action, args=[*self.args, self.item.event_uuid])
        key = self.lead.get(address).context["form"]["key"].value()
        return self.lead.post(address, dict(values, key=key))

    def told(self):
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT recipient_id FROM core_homenotice WHERE kind LIKE 'event_%'")
            return sorted(row[0] for row in cursor.fetchall())

    def test_cancel(self):
        """A cancellation needs a reason, happens once and tells only those who accepted."""
        self.answer("yes")
        self.assertEqual(self.edit("cancel", reason=" ").status_code, 400)
        page = reverse("circle_event_cancel", args=[*self.args, self.item.event_uuid])
        key = self.lead.get(page).context["form"]["key"].value()
        for status in (302, 404):
            self.assertEqual(self.lead.post(page, dict(key=key, reason="Flooding")).status_code, status)
        self.assertEqual(self.told(), [self.member.pk])
        self.assertEqual(self.item.changes.filter(kind="cancelled").count(), 1)
        page = self.reader.get(self.link)
        self.assertNotContains(page, self.item.call_link)
        self.assertContains(page, "1 of 2 had said yes.")
        self.assertNotContains(page, "Who is coming")

    def test_change(self):
        """A change tells every invitee and preserves the previous time on the event with its Topic."""
        self.answer("no")
        m.PersonHours.objects.create(identity=self.member, zone="Europe/London")
        thread = reverse("discussion_topic", args=[*self.args, self.item.thread_uuid])
        self.assertContains(self.reader.get(thread), self.item.title)
        self.assertEqual(self.edit("change", **dict(self.data, time="18:00", reason="Daylight")).status_code, 302)
        self.assertEqual(self.told(), sorted([self.planner.pk, self.member.pk]))
        result = self.reader.get(self.link)
        self.assertContains(result, "19:00")
        self.assertContains(result, "Daylight")
        self.assertContains(result, thread)

    def test_left(self):
        """Leaving the Circle removes access to the event and its request on Home."""
        self.assertContains(self.reader.get(reverse("shell")), "will you come?")
        commands.leave(**self.kw, credential=self.member.credential, participation_uuid=self.place.participation_uuid,
                       request_uuid=uuid4(), confirmed=True)
        self.assertEqual(self.reader.get(self.link).status_code, 404)
        self.assertNotContains(self.reader.get(reverse("shell")), "will you come?")

    def test_same_moment(self):
        """Two members who answer while each other's press is under way both have their answer kept."""
        import threading
        from django.db import connections
        pages = [(client, client.get(self.link).context["key"]) for client in (self.reader, self.lead)]
        start, codes = threading.Barrier(2), []

        def press(client, key):
            try:
                start.wait()
                codes.append(client.post(self.link, dict(key=key, answer="yes")).status_code)
            finally:
                connections.close_all()
        threads = [threading.Thread(target=press, args=page) for page in pages]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((codes, self.item.replies.filter(coming=True).count()), ([302, 302], 2))

    def test_stale(self):
        """A member whose event changed under an open page is brought to the event as it is now."""
        key = self.reader.get(self.link).context["key"]
        self.edit("change", **dict(self.data, time="18:00", reason="Daylight"))
        self.assertContains(self.reader.post(self.link, dict(key=key, answer="yes"), follow=True), "Daylight")
        self.assertFalse(self.item.replies.exists())

    def test_waiting(self):
        """An invitation waits for an answer and a change waits for its own opening."""
        home = reverse("shell")
        self.reader.get(self.link)
        self.assertContains(self.reader.get(home), "will you come?")
        self.answer("yes")
        self.assertNotContains(self.reader.get(home), "will you come?")
        self.edit("change", **dict(self.data, time="18:00", reason="We need daylight."))
        page = self.reader.get(home)
        self.assertContains(page, "We need daylight.")
        self.assertContains(page, "Wetland survey planning has changed")
        group = next(g for g in page.context["discussions"]["waiting"] if g["stage"] == "EVENTS")
        url = reverse("circle_event_news", args=[group["items"][0]["notice"]])
        self.assertEqual(self.lead.post(url).status_code, 404)
        self.assertRedirects(self.reader.post(url), self.link)
        self.assertNotContains(self.reader.get(home), "We need daylight.")
        self.edit("change", **dict(self.data, time="17:00", reason="Earlier still"))
        self.edit("cancel", reason="Flooding")
        page = self.reader.get(home)
        self.assertContains(page, "Wetland survey planning was cancelled")
        self.assertNotContains(page, "Wetland survey planning has changed")

    def test_file(self):
        """The file carries the named zone and private page address but no call link."""
        address = reverse("circle_event_file", args=[*self.args, self.item.event_uuid])
        response = self.reader.get(address)
        body = response.content.replace(b"\r\n ", b"").decode()
        self.assertIn("DTSTART;TZID=Europe/London:", body)
        self.assertIn("TZID:Europe/London", body)
        self.assertIn(self.link, body)
        self.assertNotIn(self.item.call_link, body)
        self.assertTrue(all(len(line) <= 75 for line in response.content.splitlines()))
        outsider = signed_in(fixtures.add_member(self.lo))
        self.assertEqual(outsider.get(address).status_code, 404)



    def test_own_hours(self):
        """A person’s own choice outranks the browser, with UTC when neither is available."""
        from core import event_hours
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        self.assertContains(self.reader.get(self.link), "UTC your time")
        def report(zone):
            request = SimpleNamespace(user=self.member.credential, POST={"browser_zone": zone})
            event_hours.remember_browser(request, self.member)
        report("America/Toronto")
        self.assertEqual(event_hours.own_zone(self.member), "America/Toronto")
        hours = reverse("event_hours")
        self.assertEqual(self.reader.post(hours, dict(zone="Asia/Tokyo", Monday_from="09:30",
                                                     Monday_to="15:30")).status_code, 302)
        self.assertEqual(m.PersonHours.objects.get(identity=self.member).days, {"Monday": ["09:30", "15:30"]})
        self.assertEqual(event_hours.own_zone(self.member), "Asia/Tokyo")
        self.assertContains(self.reader.get(self.link), self.item.starts_at.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M"))
        self.assertNotContains(self.lead.get(self.link), "Tokyo")
        self.assertNotContains(self.lead.get(self.link), "09:30")
        self.assertEqual(self.reader.post(hours, dict(zone="", every_day="on", from_time="10:00",
                                                     to_time="09:00")).status_code, 400)
        self.reader.post(hours, dict(zone="", every_day="on", from_time="09:00", to_time="15:00"))
        self.assertEqual(event_hours.own_zone(self.member), "America/Toronto")
        report("Not/AZone")
        self.assertEqual(event_hours.own_zone(self.member), "UTC")

    def test_local_clock(self):
        """Only an Organisation Coordinator can put the organisation’s clock next to the reader’s."""
        clock = reverse("event_clock", args=[self.org])
        self.assertEqual(self.reader.post(clock, {"zone": "Asia/Tokyo"}).status_code, 404)
        self.assertEqual(self.lead.post(clock, {"zone": "Asia/Tokyo"}).status_code, 302)
        for url in (self.link, reverse("circle_page", args=self.args), reverse("event-calendar-list"), reverse("shell")):
            result = self.reader.get(url)
            self.assertContains(result, "UTC your time")
            self.assertContains(result, "Organisation’s local time")
            self.assertContains(result, "JST")
        self.lead.post(clock, {"zone": ""})
        self.assertNotContains(self.reader.get(self.link), "Organisation’s local time")


from unittest.mock import patch
from core import board_meetings
from tests import test_board_meeting_called as boards, test_education_date_measures as measures
from tests.test_education_date_taking import TakingFixture


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Calendar(TakingFixture, TransactionTestCase):
    schedule_class = measures.MeasureTests.schedule_class
    create = Events.create

    def setUp(self):
        lo, founder = fixtures.ordinary_birth(offering_choice="FREE", board_seats=3)
        with patch.object(fixtures, "ordinary_birth", return_value=(lo, founder)):
            super().setUp()
        self.lead = signed_in(self.actor)
        self.class_row = self.accept(self.schedule_class(self.day+timedelta(days=3), self.day+timedelta(days=4)))
        self.plan = reverse("circle_event_plan", args=[lo.organism_id, self.owner.circle_uuid])
        self.data = dict(title="Wetland survey planning", words="Care for the meadow.", day=str(self.day+timedelta(days=2)),
                         time="18:00", zone="Europe/London", minutes=60, where="place", place="The meadow")
        self.link = self.create()
        board = m.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        chair = boards.seats.seat_trustee(lo, founder, board, 1)
        boards.seats.seat_trustee(lo, founder, board, 2)
        boards.seats.appoint_board_chairs(lo, founder, chair)
        scope = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        boards.record_outside_answer(lo.organism_id)
        boards.cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(),
                                  changes={"enabled": True, "clarity_stage": True})
        commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        self.meeting = board_meetings.call(lo, chair, uuid4(), "March Board meeting",
                                          database_now()+timedelta(days=6), zone="Europe/London")

    def test_calendar(self):
        """An event, class and private Board meeting appear once in time order for a trustee."""
        page = self.lead.get(reverse("event-calendar-list"))
        calendar = page.context["calendar"]
        self.assertFalse(calendar["failed"])
        self.assertEqual([r["kind"] for r in calendar["rows"]], ["Circle event", "Class", "Board meeting"])
        self.assertContains(page, self.meeting.title, count=1)
        self.assertNotContains(signed_in(fixtures.add_member(self.lo)).get(reverse("event-calendar-list")), self.meeting.title)
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertNotContains(self.lead.get(reverse("event-calendar-list")), self.meeting.title)


from tests import test_removal_press as removal


class Removal(TransactionTestCase):
    setUp = removal.RemovalPressTests.setUp
    ready = removal.RemovalPressTests.ready
    granted = removal.RemovalPressTests.granted
    leave = removal.RemovalPressTests.leave

    def test_removed(self):
        """Removal clears hours, replies and marks while the organiser on the retained event reads Former member."""
        from core import removal_press
        from src.intevia.services.person_names import shown_name
        at = database_now()
        root = m.Event.objects.create(owner=self.asker, event_id="circle-event:"+str(uuid4()), title="Circle event",
                                      created_at=at)
        event = m.CircleEvent.objects.create(event=root, event_uuid=uuid4(), circle=self.circle,
                                            living_organism=self.organisation, made_by=self.asker, title="Survey",
                                            starts_at=at+timedelta(days=1), zone="UTC", minutes=60,
                                            online=False, place="The meadow")
        event.changes.create(by=self.asker, kind="made", at=at)
        event.replies.create(person=self.asker, coming=True, at=at)
        m.PersonHours.objects.create(identity=self.asker, zone="Asia/Tokyo", browser_zone="Europe/London")
        event.options.create(position=1, starts_at=event.starts_at)
        event.choices.create(person=self.asker, suits="1", words="An afternoon suits me.", at=at)
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertFalse(m.PersonHours.objects.filter(identity=self.asker).exists())
        self.assertFalse(event.replies.exists())
        self.assertFalse(event.choices.exists())
        event.refresh_from_db()
        self.assertEqual(shown_name(event.made_by_id), "Former member")
        self.assertEqual(shown_name(event.changes.get().by_id), "Former member")
