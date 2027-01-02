from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings

from core import board_seats, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import sealed_board as seals
from src.intevia.services.clock import database_now
from tests import test_law_acts as laws
from tests.test_board_meeting import together
from tests.test_board_meeting_called import board, called
from tests import test_cq_clarity as clarity
from tests.test_who_leads_the_meeting import LATE, VICE, record


def scope(lo):
    return lo.organism_id, models.Circle.objects.get(parent_organism=lo, kind='GOVERNANCE').circle_uuid


@override_settings(INTEVIA_SEALED_BOARD=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class SealTests(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands

    def test_act(self):
        """One accepted warning and exact request make one immutable numbered act on the right Board."""
        lo, (owner, chair, other) = board(chairs=(1,))
        who = chair.credential
        org, circle = scope(lo)
        with self.settings(INTEVIA_SEALED_BOARD=False):
            self.assertFalse(seals.may_read(who, org, circle))
            with self.assertRaises(seals.Unavailable):
                seals.preview(who, org, circle, 'DOCUMENT')
        for person in (owner, chair, other):
            self.assertTrue(seals.may_read(person.credential, org, circle))
        self.assertFalse(seals.may_read(laws.add_member(lo).credential, org, circle))
        self.assertFalse(seals.may_read(who, org, uuid4()))
        with self.assertRaises(seals.Unavailable):
            seals.preview(owner.credential, org, circle, 'DISCUSSION')
        p = seals.preview(who, org, circle, 'DISCUSSION')
        request = uuid4()
        for changed in (replace(p, number=2), replace(p, warning=0), replace(p, board=uuid4())):
            with self.assertRaises(seals.Unavailable):
                seals.seal(who, changed, request, accepted=True)
        with self.assertRaises(seals.Unavailable):
            seals.seal(who, p, request, accepted=False)
        result = seals.seal(who, p, request, accepted=True)
        self.assertEqual((result.proposal.number, p.capacity, p.actor), (1, 'CHAIR', chair.pk))
        self.assertIsNotNone(p.office)
        self.assertEqual(result, seals.seal(who, p, request, accepted=True))
        with self.assertRaises(seals.Unavailable):
            seals.seal(who, p, uuid4(), accepted=True)
        with self.assertRaises(seals.Unavailable):
            seals.seal(who, replace(p, kind='DOCUMENT'), request, accepted=True)
        self.assertEqual(seals.preview(who, org, circle, 'DISCUSSION').number, 2)
        self.assertEqual(seals.preview(who, org, circle, 'DOCUMENT').number, 1)
        with connection.cursor() as c:
            c.execute("SELECT * FROM public.core_boardseal")
            self.assertEqual(c.rowcount, 1)
            self.assertFalse({'title', 'words', 'body', 'content'} & {f.name for f in c.description})
            with self.assertRaises(DatabaseError), transaction.atomic():
                c.execute("DELETE FROM public.core_boardseal")

    def test_loss(self):
        """A waiting reader sees the committed end of the seat even while still a member."""
        lo, (_, _, person) = board()
        org, circle = scope(lo)
        self.assertTrue(seals.may_read(person.credential, org, circle))
        home = board_seats._board(lo)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
        _, reading = self.race(
            lambda: board_seats.end_seat(person.credential, lo, home, member.pk, 'notice', database_now().date()),
            lambda: seals.may_read(person.credential, org, circle))
        self.assertFalse(reading.result())

    def test_order(self):
        """Outside a meeting the first filled office alone can seal, and a stale preview grants nothing."""
        from src.intevia.services.organism_role_service import OrganismRoleService
        from tests.cq_authority_support import authority
        from tests.test_sr_office_actions import SROfficeActionTests

        lo, people = board(size=5, chairs=(1,), vice=(2,), offices=(('SECRETARY', 3), ('TREASURER', 4)))
        home = scope(lo)
        roles = OrganismRoleService(authority=authority(), clock=database_now)
        helper = SROfficeActionTests()
        helper.actor, helper.organism = people[0], lo
        for i, code in enumerate(('CHAIR', 'VICE_CHAIR', 'SECRETARY', 'TREASURER'), 1):
            who = people[i].credential
            for other in people[i+1:]:
                with self.assertRaises(seals.Unavailable):
                    seals.preview(other.credential, *home, 'DOCUMENT')
            p = seals.preview(who, *home, 'DOCUMENT')
            self.assertEqual(p.capacity, code)
            self.assertEqual(seals.seal(who, p, uuid4(), accepted=True).proposal, p)
            waiting = seals.preview(who, *home, 'DOCUMENT')
            assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=p.office)
            roles.transition_assignment(helper._transition_command(assignment, "END", actor=people[i]))
            with self.assertRaises(seals.Unavailable):
                seals.seal(who, waiting, uuid4(), accepted=True)
        for person in people:
            self.assertTrue(seals.may_read(person.credential, *home))
            with self.assertRaises(seals.Unavailable):
                seals.preview(person.credential, *home, 'DISCUSSION')

    def test_term(self):
        """A trustee whose term is over reads and seals until their seat ends, as they still vote."""
        lo, (owner, chair, _) = board(chairs=(1,))
        home = scope(lo)
        p = seals.preview(chair.credential, *home, 'DISCUSSION')
        place = board_seats._board(lo)
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=chair)
        seat = models.CircleParticipation.objects.get(membership=member, circle=place['circle'])
        board_seats.record_term(owner, lo, place, member.pk, seat.seat_id, database_now().date(), False)
        self.assertTrue(seals.may_read(chair.credential, *home))
        self.assertEqual(seals.seal(chair.credential, p, uuid4(), accepted=True).proposal, p)
        board_seats.end_seat(chair.credential, lo, place, member.pk, 'notice', database_now().date())
        self.assertFalse(seals.may_read(chair.credential, *home))

    def test_constitution(self):
        """The meeting's constitutional wait holds the Vice-Chair back until the meeting names them."""
        m, (a, b, c) = called(chairs=(), vice=(1,))
        home = scope(m.board.parent_organism)
        record(m, a, b, VICE + " " + LATE + ".")
        together(m, (a, b, c))
        for meeting in (m.meeting_uuid, None):
            with self.assertRaises(seals.Unavailable):
                seals.preview(b.credential, *home, 'DISCUSSION', meeting=meeting)
        advance_to(m.starts_at + timedelta(minutes=15))
        p = seals.preview(b.credential, *home, 'DISCUSSION', meeting=m.meeting_uuid)
        self.assertEqual(seals.seal(b.credential, p, uuid4(), accepted=True).proposal.capacity, 'VICE_CHAIR')

    def test_chosen(self):
        """The chosen leader acts by nomination and loses that power on the Chair's arrival."""
        from core import board_meetings as meetings, meeting_leader
        from tests.test_who_leads_the_meeting import nominate

        m, (a, chair, c, d) = called(4)
        home = scope(m.board.parent_organism)
        together(m, (a, c, d))
        pick = nominate(m, a, d)
        for person in (c, d):
            meeting_leader.answer(m, person, pick.pk, True)
        p = seals.preview(d.credential, *home, 'DISCUSSION', meeting=m.meeting_uuid)
        act = seals.seal(d.credential, p, uuid4(), accepted=True)
        self.assertEqual((act.proposal.capacity, act.proposal.nomination), ('CHOSEN', pick.pk))
        waiting = seals.preview(d.credential, *home, 'DOCUMENT', meeting=m.meeting_uuid)
        meetings.confirm(m, a, meetings.say_here(m, chair).pk)
        with self.assertRaises(seals.Unavailable):
            seals.seal(d.credential, waiting, uuid4(), accepted=True)
        current = seals.preview(chair.credential, *home, 'DOCUMENT', meeting=m.meeting_uuid)
        self.assertEqual(current.capacity, 'CHAIR')

    def test_no_offices(self):
        """With all offices vacant only a named meeting leader can start a seal."""
        from core import meeting_leader
        from tests.test_who_leads_the_meeting import nominate

        m, (a, b, c) = called(chairs=())
        home = scope(m.board.parent_organism)
        with self.assertRaises(seals.Unavailable):
            seals.preview(c.credential, *home, 'DOCUMENT')
        together(m, (a, b, c))
        pick = nominate(m, a, c)
        for person in (b, c):
            meeting_leader.answer(m, person, pick.pk, True)
        p = seals.preview(c.credential, *home, 'DOCUMENT', meeting=m.meeting_uuid)
        self.assertEqual(seals.seal(c.credential, p, uuid4(), accepted=True).proposal.nomination, pick.pk)

    def test_request(self):
        """Concurrent confirmations share a receipt that a second Board cannot claim."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections

        lo, (_, chair, _) = board(chairs=(1,))
        who = chair.credential
        proposal = seals.preview(who, *scope(lo), 'DOCUMENT')
        request = uuid4()
        ready = Barrier(2, timeout=15)

        def press():
            try:
                ready.wait()
                return seals.seal(who, proposal, request, accepted=True)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(press), pool.submit(press)
            self.assertEqual(first.result(), second.result())
        other, (_, leader, _) = board(chairs=(1,))
        self.assertFalse(seals.may_read(who, *scope(other)))
        other_preview = seals.preview(leader.credential, *scope(other), 'DOCUMENT')
        with self.assertRaises(seals.Unavailable):
            seals.seal(leader.credential, other_preview, request, accepted=True)
        self.assertEqual(seals.preview(leader.credential, *scope(other), 'DOCUMENT').number, 1)
