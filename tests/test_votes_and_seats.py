"""Votes and seats: one answer each and one's own, and a seat or an office only for the person it is for (direction 715, box 2)."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, organisation_recovery as recovery
from src.intevia.services import cq, cq_reads
from tests import (test_cq_clarity as clarity, test_law_acts as law, test_organisation_recovery as offers,
                   test_removal_press as removal, test_uc2_ballot_page as ballot_page, test_uc2_ballot_reads as ballots)
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class Votes(TransactionTestCase):
    race = clarity.CQClarityTests.contended_commands
    refused = clarity.CQClarityTests.refused
    endpoint = ballot_page.BallotPageTests.endpoint
    vote_section = ballot_page.BallotPageTests.vote_section
    open_form = ballot_page.BallotPageTests.open_form

    def setUp(self):
        self.case = ballots.open_board_vote()
        self.founder, _, self.trustee = self.case.people
        self.ballot = cq_reads.vote_status(**self.case.scope)["ballot"]

    def cast(self, choice):
        return partial(cq.answer, **(self.case.scope | {"credential": self.trustee.credential}), ballot_uuid=self.ballot,
                       choice=choice, request_uuid=uuid4())

    def test_two_answers_at_one_moment_leave_one(self):
        """Two different answers by one person on two connections at one moment leave the first, and the second is told."""
        _, second = self.race(self.cast("QUALIFIED"), self.cast("NOT_QUALIFIED"))
        self.refused("CQ_DUPLICATE", "You have already answered this vote.", second.result)
        self.assertEqual(ballot_page.answers(self.ballot), [{"actor_id": self.trustee.pk, "choice": "QUALIFIED"}])

    def test_the_database_alone_refuses_a_second_answer(self):
        """With every check above it stepped around, the index cq_one_answer refuses a second answer row."""
        self.cast("QUALIFIED")()
        with self.assertRaisesRegex(IntegrityError, "cq_one_answer"), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute("""
                INSERT INTO public.core_cqact SELECT (jsonb_populate_record(a, jsonb_build_object(
                    'act_uuid', gen_random_uuid(), 'ordinal', a.ordinal + 1000000,
                    'request', a.request || '{"choice":"NOT_QUALIFIED"}'::jsonb))).*
                FROM public.core_cqact a WHERE a.operation='ANSWER' AND a.request->>'ballot'=%s""", [str(self.ballot)])
        self.assertEqual(len(ballot_page.answers(self.ballot)), 1)

    def test_a_vote_is_never_recorded_for_the_name_in_the_form(self):
        """A ballot form that names another member in its fields records the signed-in person's answer and no other."""
        client = signed_in(self.trustee)
        fields = self.open_form(self.case, client)[3]
        other = models.OrganismMembership.objects.get(living_organism=self.case.owner, identity=self.founder)
        named = dict.fromkeys(("actor", "actor_id", "person", "identity", "member", "voter", "credential", "user"), self.founder.pk)
        named.update(membership=other.membership_uuid, username=self.founder.credential.username)
        client.post(self.endpoint(self.case), fields | named | {"choice": "QUALIFIED"})
        self.assertEqual(ballot_page.answers(self.ballot), [{"actor_id": self.trustee.pk, "choice": "QUALIFIED"}])


@override_settings(ALLOWED_HOSTS=["testserver"])
class Seats(TransactionTestCase):
    leave = removal.RemovalPressTests.leave

    def test_nobody_else_can_accept_or_confirm_a_seat(self):
        """Another member, another organisation's Coordinator and the offered person once they have left seat nobody."""
        self.organisation, founder = law.ordinary_birth(board_seats=3)
        self.asker, other, outsider = law.add_member(self.organisation), law.add_member(self.organisation), law.ordinary_birth()[1]
        membership = models.OrganismMembership.objects.get(living_organism=self.organisation, identity=self.asker)
        offer = board_seats.offer_seat(founder, self.organisation, membership.pk, no_term=True)
        keys = [self.organisation.organism_id, offer.offer_uuid]
        accept, confirm = reverse("board_seat_offer", args=keys), reverse("board_seat_confirm", args=keys)
        offered = signed_in(self.asker)
        self.assertEqual(offered.get(accept).status_code, 200)
        said = [signed_in(person).post(accept, {"answer": "accept"}).status_code for person in (other, outsider)]
        said += [signed_in(person).post(confirm).status_code for person in (other, outsider, self.asker)]
        self.leave()
        said.append(offered.post(accept, {"answer": "accept"}).status_code)
        self.assertEqual(said, [404] * 6)
        board = board_seats._board(self.organisation)
        (_, accepted), = board_seats._open_offers(self.organisation, board)
        self.assertIsNone(accepted)
        self.assertFalse(models.CircleParticipation.objects.filter(circle=board["circle"], membership=membership).exists())


@override_settings(ALLOWED_HOSTS=["testserver"])
class Volunteers(TransactionTestCase):
    setUp = offers.CoordinatorOfferTests.setUp
    depart = offers.CoordinatorOfferTests.depart

    def test_two_volunteers_at_one_moment_make_one_coordinator(self):
        """A second member who volunteers on another connection while the first is being recorded is told, and one holds the office."""
        other = self.fx._member()
        second = signed_in(other.identity)
        self.depart()
        seats = models.ContextualRoleAssignment.objects.filter(
            membership__living_organism=self.lo, role_definition__code="COORDINATOR", circle=None, state="ACTIVE")
        mine = {"command": self.client.get(self.url).context["command"]}
        theirs = {"command": second.get(self.url).context["command"]}
        inside, go, appoint = Event(), Event(), recovery._appoint

        def held(*args):
            inside.set()
            if not go.wait(30):
                raise TimeoutError()
            return appoint(*args)

        def first():
            try:
                return self.client.post(self.url, mine).status_code
            finally:
                connections.close_all()

        with patch.object(recovery, "_appoint", held), ThreadPoolExecutor(max_workers=1) as pool:
            pressed = pool.submit(first)
            try:
                self.assertTrue(inside.wait(30))
                self.assertContains(second.post(self.url, theirs), "An offer to volunteer is being recorded at this moment.",
                                    status_code=409)
            finally:
                go.set()
            self.assertEqual(pressed.result(30), 302)
        self.assertContains(second.post(self.url, theirs), "has just become Organisation Coordinator", status_code=409)
        self.assertEqual(seats.get().membership, self.member)
