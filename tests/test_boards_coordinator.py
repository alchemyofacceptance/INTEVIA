"""Migration 0253 (ruling XC3): the Chair is the Board's Coordinator, and nobody stands in once there is one."""
import json
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import discussion as disc
from tests import cq_authority_support as boards
from tests import cq_settings_support as settings


class BoardsCoordinatorTests(TransactionTestCase):
    def test_once_the_board_has_a_chair_the_chair_is_its_coordinator_and_the_organisation_coordinator_is_not(self):
        """TAR-1: XC3. A Board with a Chair in office and no seated Coordinator: main answers for the Chair, as
        Chair, with the Chair's own office as the reference, and no longer for the founder who stood in."""
        lo, scope, people, circle = boards.ordinary(3, board=True)
        founder, chair = people[:2]
        boards.appoint_board_chairs(lo, founder, chair)
        settings.configure(self, scope, {"enabled": True})
        circles.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())

        def answer(person, where):
            with transaction.atomic():
                found = disc._rows("SELECT public.disc_office(%s,%s,%s,public.intevia_clock_statement()) AS office",
                                   [lo.pk, where, person.pk])[0]["office"]
            return json.loads(found) if isinstance(found, str) else found

        as_chair = answer(chair, circle.pk)
        self.assertEqual((as_chair["as"], as_chair["route"]), ("CHAIR", "CIRCLE_COORDINATOR"))
        self.assertIsNone(answer(founder, circle.pk), "With a Chair in office the Organisation Coordinator no longer stands in.")
        self.assertIsNone(answer(people[2], circle.pk), "A trustee who is not the Chair is not the Board's Coordinator.")
        self.assertEqual(answer(founder, None)["route"], "COORDINATOR_ROUTE", "The organisation's own question is as before.")


class OneAnswerTests(TransactionTestCase):
    def test_a_seated_coordinator_and_a_chair_give_one_answer_and_the_office_is_kept_in_sight(self):
        """TAR-1: finding 8, migration 0257. With a Chair in office the Chair is the one answer. The office of somebody seated as the Board's Coordinator is not ended and the Board's page names it. When the Chair leaves office an Organisation Coordinator stands in, before them (XC3)."""
        from core import election_pages
        from tests import test_sr_office_actions
        lo, scope, people, circle = boards.ordinary(3, board=True)
        founder, chair, seated = people
        boards.appoint_board_chairs(lo, founder, chair)
        settings.configure(self, scope, {"enabled": True})
        circles.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, circle, founder, seated)

        def answers():
            return [row["person"] for row in disc._rows(
                "SELECT person FROM unnest(%s::bigint[]) person "
                "WHERE public.disc_office(%s,%s,person,public.intevia_clock_statement()) IS NOT NULL",
                [[person.pk for person in people], lo.pk, circle.pk])]

        self.assertEqual(answers(), [chair.pk])
        holder, = models.ContextualRoleAssignment.objects.filter(circle=circle, state="ACTIVE")
        self.assertEqual(holder.membership.identity_id, seated.pk, "The office stands: nobody loses one in silence.")
        line = election_pages.boards_coordinator(founder.credential, lo.organism_id, circle.circle_uuid)["line"]
        self.assertIn("its Chair.", line)
        self.assertIn("holds the office of the Board's Coordinator on the record, and it has not been ended.", line)
        sample = test_sr_office_actions.SROfficeActionTests()
        sample.actor, sample.organism = founder, lo
        roles = boards.OrganismRoleService(authority=boards.authority(), clock=boards.support.database_now)
        roles.transition_assignment(sample._transition_command(models.ContextualRoleAssignment.objects.get(
            membership__living_organism=lo, membership__identity=chair, role_definition__code="CHAIR"), "END", chair))
        self.assertEqual(answers(), [founder.pk], "XC3: with no Chair the Organisation Coordinator stands in, before the seated person.")
        line = election_pages.boards_coordinator(founder.credential, lo.organism_id, circle.circle_uuid)["line"]
        self.assertIn("stands in as the Board's Coordinator until the Board has a Chair.", line)
        self.assertIn(f"{seated.display_name} holds the office of the Board's Coordinator on the record, and it has not been ended.", line)

    def test_the_stand_in_marks_a_suggestion_prepared_and_the_person_seated_does_not(self):
        """TAR-1: findings 8 and 12 of direction 245, migration 0259. The Board has no Chair and somebody holds its Coordinator's office on the record. A trustee puts a Suggestion to a Board vote. The Organisation Coordinator, who stands in, marks it prepared; the person seated does not."""
        lo, scope, people, circle = boards.ordinary(3, board=True)
        founder, author, third = people
        settings.configure(self, scope, {"enabled": True})
        circles.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, circle, founder, third)
        # The stand-in opens a vote somebody else wrote: Discussion gives the same answer (cq_source, migration 0259).
        from src.intevia.services import cq
        from tests import test_cq_clarity as clarity
        journey, _, opening = clarity.CQClarityTests.topic(self, scope | {"circle_uuid": circle.circle_uuid, "credential": author.credential},
                                                           title="Mend the gate", markdown="Mend the gate.")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        with self.assertRaises(cq.CQRefused, msg="The seated person does not act before the stand-in."):
            cq.mark_prepared(**(journey | {"credential": third.credential}), request_uuid=uuid4())
        cq.mark_prepared(**(journey | {"credential": founder.credential}), request_uuid=uuid4())
        with transaction.atomic():
            done = disc._rows("SELECT authority_source AS source FROM public.core_cqact WHERE thread_uuid=%s AND operation='PREPARED'",
                              [str(journey["thread_uuid"])])[0]["source"]
        done = json.loads(done) if isinstance(done, str) else done
        self.assertEqual(done["as"], "ORGANISATION_COORDINATOR_STANDING_IN")


class ChairElectedOnAnOpenBoardTests(TransactionTestCase):
    def test_a_trustee_opens_the_chairs_election_and_the_elected_chair_becomes_the_boards_coordinator(self):
        """TAR-1: XC3, VT1, migrations 0253 to 0255. On an open Board with no Chair and nobody seated as its
        Coordinator: the founder stands in; a trustee who holds no office opens the Chair's election; the founder
        names another trustee, and that nomination carries the person alone; the nominee's own proposal goes with
        their acceptance; the Board votes; and from that moment the Chair is the Board's Coordinator and the
        founder no longer stands in."""
        from src.intevia.services import cq, cq_reads, elections
        from tests import election_support as fx
        from tests import test_elections
        from tests import test_law_acts as law

        self.topic = lambda *args, **kwargs: test_elections.ElectionTests.topic(self, *args, **kwargs)
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        lo, founder, scope, circle, citation = fx.owner(seats=3, elected=(), rules=rules, voting=False)
        office = fx.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation, board_members=True)
        fx.enable_voting(scope)
        second = boards.seat_trustee(lo, founder, circle, 1)
        third = boards.seat_trustee(lo, founder, circle, 2)
        circles.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())

        def answer(person):
            with transaction.atomic():
                found = disc._rows("SELECT public.disc_office(%s,%s,%s,public.intevia_clock_statement()) AS office",
                                   [lo.pk, circle.pk, person.pk])[0]["office"]
            return json.loads(found) if isinstance(found, str) else found

        self.assertEqual(answer(founder)["as"], "ORGANISATION_COORDINATOR_STANDING_IN")
        self.assertIsNone(answer(third))

        on_board = scope | {"circle_uuid": circle.circle_uuid}
        election = fx.call(self, on_board | {"credential": third.credential}, citation, provision="Chair", place="CHAIR")
        named = fx.nominate(election, second, by=founder)
        own = fx.office_proposal(lo, founder, second, office, self_proposed=True)
        with self.assertRaises(cq.CQRefused):
            elections.consent(**(election | {"credential": second.credential}), request_uuid=uuid4(), nomination_uuid=named)
        elections.consent(**(election | {"credential": second.credential}), request_uuid=uuid4(), nomination_uuid=named,
                          assignment_uuid=own.assignment_uuid)
        with self.assertRaises(cq.CQRefused, msg="A trustee who opened the election does not run it."):
            fx.open_election(election)
        ballot = fx.end_preparation_by_rule(election)
        for person in (founder, second, third):
            fx.cast(election, ballot, person)
        seated = models.ContextualRoleAssignmentStateEvent.objects.get(assignment=own, action="ASSIGN")
        self.assertEqual(seated.resulting_state, "ACTIVE")
        self.assertEqual(answer(second)["as"], "CHAIR")
        self.assertIsNone(answer(founder), "Once there is a Chair the Organisation Coordinator no longer stands in.")
