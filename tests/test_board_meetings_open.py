import os
import runpy
import sys
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import board_meetings as meetings, meeting_agenda, models, removal_press
from src.intevia.services.clock import database_now
from tests.test_board_meeting import together
from tests.test_board_meeting_called import called
from tests.test_who_leads_the_meeting import record

ROOT = Path(__file__).resolve().parent.parent


class TheSetting(SimpleTestCase):
    def test_board_meetings_are_open_only_where_a_site_names_itself(self):
        """With nothing set they are shut; a PC opens with "open", and a Fly site only with the name of its own stage."""
        from tests import test_fly_database_binding as fly
        for value, there in ((None, False), ("open", True), ("test", False)):
            with mock.patch.dict(os.environ, {"INTEVIA_BOARD_MEETINGS": value or ""}):
                self.assertIs(runpy.run_path(str(ROOT / "intevia/settings.py"))["INTEVIA_BOARD_MEETINGS"], there)
        for stage in (fly.production(), fly.db.target("test", "test:volume")):
            for value in ("open", "test", "production"):
                with self.subTest(stage=stage.stage, value=value), \
                        mock.patch.dict(os.environ, fly.web(stage) | {"INTEVIA_BOARD_MEETINGS": value}, clear=True), \
                        mock.patch.dict(sys.modules), mock.patch.object(Path, "is_file", return_value=True), \
                        mock.patch.object(os, "access", return_value=True):
                    sys.modules["intevia.settings"] = fly.separate_settings()
                    self.assertIs(runpy.run_module("intevia.fly_settings")["INTEVIA_BOARD_MEETINGS"], value == stage.stage)


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class WhereTheConstitutionIsSilent(TransactionTestCase):
    def test_the_secretary_then_the_treasurer_lead_where_the_constitution_is_silent(self):
        """With no Chair here, the Secretary leads, then the Treasurer, then a choice; a constitution that says who leads goes first."""
        m, people = called(4, chairs=(), offices=(("SECRETARY", 1), ("TREASURER", 2)))
        arrivals = together(m, people)
        who = lambda: (meetings.snapshot(m, people[0])["leader"] or {}).get("capacity")
        self.assertEqual(who(), "SECRETARY")
        meetings.leave(m, people[1], arrivals[1].pk)
        self.assertEqual(who(), "TREASURER")
        meetings.leave(m, people[2], arrivals[2].pk)
        self.assertIsNone(who())
        m, people = called(4, chairs=(), offices=(("SECRETARY", 1),))
        record(m, people[0], people[2], "The Chair shall chair the meeting. If the Chair is absent, the trustees present may choose "
                                        "one of their number to chair the meeting.")
        together(m, people)
        self.assertEqual(meetings.snapshot(m, people[0])["selection"]["state"], "AVAILABLE")

    def test_what_a_person_asked_a_board_for_goes_with_their_removal(self):
        """The words of a removed person's own request for business go, and nobody is asked to answer it any more."""
        m, people = called(4, prepared=True)
        meeting_agenda.ask(m, people[2], uuid4(), "Garden", "My own garden at home.")
        removal_press._meeting_requests(people[2], database_now())
        row = models.MeetingAgendaRequest.objects.get(requester=people[2])
        self.assertEqual((row.title, row.words, row.accepted), ("Request removed", "This text was removed.", False))

    def test_removal_checks_the_request_body_even_when_the_title_matches_the_marker(self):
        """A title is a trustee's choice. It cannot prove that their words were removed."""
        m, people = called(4, prepared=True)
        meeting_agenda.ask(m, people[2], uuid4(), "Request removed", "My own garden at home.")
        meeting_agenda.ask(m, people[3], uuid4(), "Request removed", "Another trustee's request.")
        at = database_now()
        self.assertEqual(removal_press._meeting_requests(people[2], at), 1)
        self.assertEqual(removal_press._meeting_requests(people[2], at), 0)
        own = models.MeetingAgendaRequest.objects.get(requester=people[2])
        other = models.MeetingAgendaRequest.objects.get(requester=people[3])
        self.assertEqual((own.words, own.accepted), ("This text was removed.", False))
        self.assertEqual((other.words, other.accepted), ("Another trustee's request.", None))
