from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from django.contrib.auth.models import User
from django.db import DatabaseError
from django.http import HttpResponse
from django.template import Template
from django.template.loader import render_to_string
from django.template.loader_tags import ExtendsNode
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from core import application_personal as personal, home_discussions as cards, views
from core.models import ApplicationDecision
from src.intevia.services import organism_application_reads as reads
from tests.test_seed_o24_application_terminal_finality import _ApplicationReaderCase


class ApplicationsOnHomePageTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get(reverse("shell"))
        self.request.user = User(pk=1)
        self.request.intevia_identity = reads.Identity(pk=1, identity_id=UUID(int=1), credential_id=1)
        self.request.resolver_match = resolve(self.request.path_info)
        self.enterContext(patch.object(views.EventReadService, "home", return_value=SimpleNamespace(
            events=[], display_name="Reader")))
        self.enterContext(patch("core.founding.progress.home_links", return_value=[]))
        self.enterContext(patch.object(cards, "cards_or_none", return_value={
            "waiting": [], "organisations": [], "discussions_empty": cards.DISCUSSIONS_EMPTY}))
        self.enterContext(patch.object(cards.application_office, "waiting_for_you", return_value=([], None)))
        self.enterContext(patch.object(cards, "home_offers", return_value=([], False)))
        self.source = self.enterContext(patch.object(personal, "reader")).return_value
        self.enterContext(patch.object(personal.transaction, "atomic"))

    def home(self):
        base = Template("{% block content %}{% endblock %}")

        def render(request, template, context):
            with patch.object(ExtendsNode, "get_parent", return_value=base):
                return HttpResponse(render_to_string(template, context))

        with patch.object(views, "render", side_effect=render):
            response = self.request.resolver_match.func(self.request)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_no_applications(self):
        """No applications means no section on Home."""
        self.source.read_home_applications.return_value = ()
        self.assertNotIn('id="your-applications-heading"', self.home())

    def test_one_application(self):
        """A personal application appears above discussions with its own page, familiar status and UTC date."""
        from datetime import datetime, timezone
        key = UUID(int=10)
        at = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
        self.source.read_home_applications.return_value = (
            reads.HomeApplication(key, "Fennimere Meadow Trust", at, "WAITING", None),)
        html = self.home()
        self.assertLess(html.index('id="your-applications-heading"'), html.index('id="your-discussions-heading"'))
        self.assertIn(f'href="{reverse("my_application", args=[key])}"', html)
        self.assertIn("Fennimere Meadow Trust", html)
        self.assertIn("Waiting for an Organisation Coordinator. Applied 15 December 2026, 09:00 UTC", html)
        self.source.read_home_applications.assert_called_once_with(self.request.intevia_identity)

    def test_failed_read(self):
        """A failed application read leaves discussions and events visible with one quiet warning."""
        self.source.read_home_applications.side_effect = DatabaseError("private detail")
        # Home shows the calendar always, and "Events in your view" when there is an event to show.
        event = SimpleNamespace(title="Open day", description="", event_id="open-day", attendance=None,
                                registration=SimpleNamespace(message="You are registered."))
        with self.assertLogs(personal.actions.log, level="WARNING") as logs, \
                patch.object(views.EventReadService, "home", return_value=SimpleNamespace(events=[event], display_name="Reader")):
            html = self.home()
        self.assertIn("Your calendar", html)
        self.assertEqual(html.count("Your applications could not be shown just now."), 1)
        self.assertNotIn('id="your-applications-heading"', html)
        self.assertIn(cards.DISCUSSIONS_EMPTY, html)
        self.assertIn("Events in your view", html)
        self.assertNotIn("private detail", html + str(logs.output))


class ApplicationsOnHomeReadTests(_ApplicationReaderCase):
    def test_own_waiting_read(self):
        """One SQL read returns only this applicant's live summary and no reason."""
        other = self._new_person()
        self.service.submit_application(self._submission(other))
        with self.assertNumQueries(1):
            rows = self.reader.read_home_applications(self.person)
        self.assertEqual([(r.application_uuid, r.status) for r in rows], [(self.key, "WAITING")])
        self.assertNotIn(self.submission.answer, repr(rows))

    def test_no_own_applications(self):
        """An active applicant with no attempt has an empty Home read."""
        person = self._new_person()
        self.assertEqual(self.reader.read_home_applications(person), ())

    def test_accepted(self):
        """A recent acceptance appears with the recorded answer time."""
        self._claim(self.key)
        self._decide(self.key, "ACCEPT")
        decision = ApplicationDecision.objects.get(application__application_uuid=self.key)
        row, = self.reader.read_home_applications(self.person)
        self.assertEqual((row.status, row.status_at),
                         ("ACCEPT", max(decision.effective_at, decision.recorded_at)))

    def test_claimed_since(self):
        """A claimed application shows the time it entered review rather than its deadline."""
        from core.models import CSAAssignment
        self._claim(self.key)
        claim = CSAAssignment.objects.get(application__application_uuid=self.key)
        row, = self.reader.read_home_applications(self.person)
        self.assertEqual((row.status, row.status_at),
                         ("CLAIMED", max(claim.effective_at, claim.recorded_at)))

    def test_answer_window(self):
        """An answer remains for fourteen days from the decision rather than submission, then leaves Home."""
        from intevia.test_postgresql_backend import clock
        self._claim(self.key)
        self._decide(self.key, "DECLINE")
        decision = ApplicationDecision.objects.get(application__application_uuid=self.key)
        row, = self.reader.read_home_applications(self.person)
        at = max(decision.effective_at, decision.recorded_at)
        self.assertEqual((row.status, row.status_at), ("DECLINE", at))
        clock.advance_to(at + timedelta(days=14) - timedelta(seconds=2))
        self.assertEqual([r.application_uuid for r in self.reader.read_home_applications(self.person)], [self.key])
        clock.advance_to(at + timedelta(days=14, seconds=1))
        self.assertEqual(self.reader.read_home_applications(self.person), ())

    def test_withdrawn_not_shown(self):
        """A withdrawn application is not a current or answered application on Home."""
        self._withdraw()
        self.assertEqual(self.reader.read_home_applications(self.person), ())
