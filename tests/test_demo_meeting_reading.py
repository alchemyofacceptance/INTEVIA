"""Reading only. No session is ever issued for an invented trustee."""
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from core import board_meetings as meetings, demonstration as demo, models
from tests import test_board_meeting_called as fixture
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class Reading(TransactionTestCase):
    def test_boundary(self):
        service = fixture.law.formation.OrganismFormationService
        native = service.found_living_organism

        def next_person(owner):
            people = demo.create_people(owner, owner.founder_identity, 3)
            index = models.OrganismMembership.objects.filter(living_organism=owner).count() - 1
            demo.admit(owner, owner.founder_identity, people[index])
            return people[index]

        with patch.object(service, "found_living_organism", lambda svc, cmd: native(svc, replace(
                cmd, demonstration=True, name="Fennimere Meadow Trust"))), patch.object(
                fixture.law, "add_member", next_person):
            owner, people = fixture.board(size=4, chairs=())
        founder = people[0]
        client = signed_in(founder)
        with self.assertRaisesMessage(meetings.Refused, "Choose a future time"):
            meetings.call(owner, founder, uuid4(), "Test", fixture.database_now())
        # Exercise the service directly on a disposable fixture. The site has no demo meeting call.
        meeting = meetings.call(owner, founder, uuid4(), "Budget", fixture.database_now()+timedelta(minutes=10))
        arrival = meetings.say_here(meeting, founder)
        with self.assertRaises(meetings.Refused):
            meetings.confirm(meeting, founder, arrival.pk)
        self.assertEqual(meetings.snapshot(meeting, founder)["present"], [])
        print("Immediate call refused. One arrival without another witness gives zero confirmed present.")
        board = meeting.board.circle_uuid
        for enabled in (False, True):
            with override_settings(INTEVIA_BOARD_MEETINGS=enabled):
                page = client.get(reverse("circle_page", args=[owner.organism_id, board]))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, reverse("board_meetings", args=[owner.organism_id]))
                for route in ("board_meetings", "board_meeting_call", "board_meeting_rules", "board_meeting", "board_meeting_status",
                              "board_meeting_cancel", "board_meeting_agenda", "meeting_seals", "seal_in_meeting"):
                    args = [owner.organism_id]
                    if route not in ("board_meetings", "board_meeting_call", "board_meeting_rules"):
                        args.append(meeting.meeting_uuid)
                    if route == "seal_in_meeting":
                        args.append("record")
                    self.assertEqual(client.get(reverse(route, args=args)).status_code, 404)
        print("No meeting link or open meeting routes in a demonstration on either site setting.")
