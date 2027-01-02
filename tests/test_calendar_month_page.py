"""Direction 786: the calendar's page, its addresses, "Plan an event", and the pages under You."""
from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models as m
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services.clock import database_now
from tests import test_circle_events as circle
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class MonthPageTests(TransactionTestCase):
    setUp = circle.Events.setUp
    create = circle.Events.create

    def test_the_month_page_opens_its_days_and_plans_only_where_the_person_may(self):
        """The address decides the month and the day, a full day says how many more, a past day leaves with the Circle, and Plan an event asks the rule."""
        address, at = reverse("event-list"), self.item.starts_at
        today = database_now().date()
        for wrong in ("2027-13", "0000-01", "10000-01", "never", "2027-1"):
            page = self.reader.get(address, dict(month=wrong, day="99"))
            self.assertEqual(page.context["month"]["first"], today.replace(day=1), wrong)
        self.assertContains(page, 'aria-current="date"')
        self.assertContains(self.reader.get(reverse("event-calendar-list")), self.item.title)

        for _ in range(4):
            self.create()
        month = f"{at:%Y-%m}"
        page = self.reader.get(address, dict(month=month))
        self.assertContains(page, "2 more<span")
        self.assertContains(page, f"{at:%A} {at.day} {at:%B}, 5 Events" if at.date() != today else "today, 5 Events")
        day = self.reader.get(address, dict(month=month, day=at.day))
        self.assertEqual(len(day.context["month"]["rows"]), 5)
        table, = Markup(day.content.decode()).select("table")
        self.assertIn("Event: ", table["text"], "The kind is in the words, not in the colour alone.")

        whole = reverse("organisation_event_plan", args=[self.org])
        asks = reverse("event-calendar-plan")
        self.assertNotContains(self.reader.get(address), "Plan an event")
        self.assertEqual(self.reader.get(asks).status_code, 404)
        self.assertContains(self.lead.get(address), f'href="{asks}"')
        choice = self.lead.get(asks)
        for link in (whole, self.plan, "Wetland Volunteers"):
            self.assertContains(choice, link)

        advance_to(at + timedelta(days=1))
        self.reader = signed_in(self.member)
        self.assertEqual(len(self.reader.get(address, dict(month=month, day=at.day)).context["month"]["rows"]), 5)
        place = m.CircleParticipation.objects.get(circle=self.group, membership__identity=self.member)
        circle.commands.leave(**self.kw, credential=self.member.credential, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        self.assertEqual(self.reader.get(address, dict(month=month, day=at.day)).context["month"]["rows"], [])

        for route in ("event_hours", "f0-you"):
            page = Markup(self.reader.get(reverse(route)).content.decode())
            you, = page.select("a", classes=("nav-item",), href=reverse("f0-you"))
            self.assertEqual(you["attrs"].get("aria-current"), "page")
            self.assertTrue(page.select("nav", classes=("domain-nav",)))
