"""Direction 786: what the month reads, for whom, and what stays on it when it is past."""
from datetime import timedelta
from unittest.mock import patch

from django.db import connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import board_meetings, event_calendar, event_month, models as m
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services.clock import database_now
from tests import test_circle_events as circle, test_law_acts as fixtures
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class MonthTests(circle.Calendar):
    test_calendar = None  # The list's own claim stays in its own module.

    def shown(self, client, moment):
        page = client.get(reverse("event-list"), dict(month=f"{moment:%Y-%m}", day=moment.day))
        return page.context["month"]

    def test_the_month_keeps_what_the_list_showed_and_shows_nobody_more(self):
        """Three kinds stand on the reader's own day, stay there when past or cancelled, and are never shown to who joined later."""
        event = m.CircleEvent.objects.get(title=self.data["title"])
        slot = m.ScheduledClass.objects.order_by("starts_at").first()
        moments = dict(event=event.starts_at, **{"class": slot.starts_at}, board=self.meeting.starts_at)

        def seen(client):
            return {row["kind"]: row["cancelled"] for at in moments.values() for row in self.shown(client, at)["rows"]}

        three = {"event": False, "class": False, "board": False}
        self.assertEqual(seen(self.lead), three)
        stranger = signed_in(fixtures.add_member(self.lo))
        self.assertEqual(seen(stranger), {})

        # Near midnight, and far from UTC, both tabs name one day.
        m.PersonHours.objects.update_or_create(identity=self.actor, defaults=dict(zone="Pacific/Kiritimati"))
        here = self.shown(self.lead, (event.starts_at + timedelta(hours=14)).replace(tzinfo=None))
        stamp = next(r for r in event_calendar.calendar(self.actor)["rows"] if r["title"] == event.title)["stamp"]
        self.assertTrue(stamp.startswith(f"{here['day']:%A} {here['day'].day} {here['day']:%B %Y}, {here['rows'][0]['clock']}"), stamp)
        self.assertNotEqual(here["day"], event.starts_at.date())
        m.PersonHours.objects.all().delete()

        # As many questions for a month of events as for one.
        at, start = database_now(), event.starts_at - timedelta(days=20)
        with transaction.atomic(), CaptureQueriesContext(connection) as one:
            event_month.events(self.actor, at, start, start + timedelta(days=40))
        key = self.lead.get(self.plan).context["form"]["key"].value()
        self.lead.post(self.plan, dict(self.data, key=key, title="Repeats", every="week", ends="times", times="3"))
        with transaction.atomic(), CaptureQueriesContext(connection) as many:
            self.assertGreater(len(event_month.events(self.actor, at, start, start + timedelta(days=40))), 1)
        self.assertEqual(len(many), len(one))

        with patch.object(event_month, "classes", side_effect=RuntimeError()) as broken:
            broken.__name__ = "classes"
            page = self.lead.get(reverse("event-list"), dict(month=f"{event.starts_at:%Y-%m}", day=event.starts_at.day))
        self.assertContains(page, "We could not check every part of your calendar just now.")
        self.assertContains(page, event.title)

        board_meetings.cancel(self.meeting, self.meeting.called_by)
        advance_to(self.meeting.starts_at + timedelta(days=2))
        self.lead = signed_in(self.actor)
        with transaction.atomic():
            self.assertEqual(event_calendar.meetings(self.actor, database_now()), [])
        self.assertEqual(seen(self.lead), dict(three, board=True))
        late = fixtures.add_member(self.lo)
        self.assertEqual(seen(signed_in(late)), {})
