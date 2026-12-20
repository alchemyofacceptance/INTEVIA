"""Test when the Coordinator, members or Board can decide who delivers Courses."""
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands, committees, cq
from src.intevia.services.clock import database_now
from src.intevia.services import education_authority as authority
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from tests import committee_support as c
from tests import cq_settings_support as motions
from tests import test_committees as committee_cases
from tests import cq_authority_support as trustees
from tests import test_law_acts as law


def scope_for(lo, actor, target):
    return Scope(actor.credential, actor.identity_id, actor.access_epoch, lo.organism_id, target)


class EducationAuthorityTests(TransactionTestCase):
    topic = committee_cases.CommitteeTests.topic
    activate_board = committee_cases.CommitteeTests.activate_board
    committee = committee_cases.CommitteeTests.committee

    def test_p01(self):
        """U8-AUTH-P01. The effective decision maker changes immediately on voting and Board takeover."""
        self.topic_category_ids = {}
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3)
        local = scope_for(lo, founder, uuid4())
        form = authority.Proposal(founder.identity_id, "Teach together", forming=True)
        ready = authority.prepare_decision(local, form)
        recorded = authority.decide(local, form, request=uuid4(), preview=ready)
        state = authority.current(local)
        self.assertEqual(state["authority"]["route"], "COORDINATOR", "The founding office must govern.")
        self.assertEqual(state["grants"][str(local.circle)]["decision"], str(recorded.decision),
                         "The Coordinator’s explicit formation grant was not recorded.")
        general = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        motions.configure(self, general, {"enabled": True, "clarity_stage": False})
        self.assertEqual(authority.current(local)["settings"]["route"], "MEMBERS",
                         "The settings flag must not preserve the Coordinator’s power.")
        with self.assertRaises(CourseRefused, msg="The prior office could still grant alone."):
            new = replace(local, circle=uuid4())
            authority.decide(new, form, request=uuid4(), preview=authority.prepare_decision(new, form))
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        chair = trustees.seat_trustee(lo, founder, board, 1)
        trustees.seat_trustee(lo, founder, board, 2)
        circle_commands.activate(**general, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        trustees.appoint_board_coordinator(lo, board, founder, chair)
        target = scope_for(lo, chair, board.circle_uuid)
        state = authority.current(target)
        self.assertEqual((state["authority"]["route"], state["delivery_default"], state["grants"]),
                         ("BOARD", str(target.circle), {}), "Board activation must supersede the old grant.")
        record = authority.Proposal(chair.identity_id, "Record Board activation", power="DEFAULT")
        effect = authority.decide(target, record, request=uuid4(), preview=authority.prepare_decision(target, record))
        with connection.cursor() as cur:
            cur.execute("""SELECT e.event_uuid FROM public.core_educationdecision d
                JOIN public.core_circlestateevent e ON e.event_uuid::text=d.evidence->>'activation'
                WHERE d.reference=%s AND e.action='ACTIVATE' AND d.approved_at=e.effective_at""",
                        [effect.decision])
            self.assertIsNotNone(cur.fetchone(), "The default must be tied to a real activation.")

    def test_p02(self):
        """U8-AUTH-P02. The membership ballot fixes the new Circle, its first Coordinator and its grant."""
        self.topic_category_ids = {}
        lo, founder = law.ordinary_birth(offering_choice="FREE")
        members = [founder, law.add_member(lo), law.add_member(lo)]
        general = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        motions.configure(self, general, {"enabled": True})
        chair = members[1]
        proposed = scope_for(lo, chair, uuid4())
        form = authority.Proposal(chair.identity_id, "Teach clear writing", forming=True)
        ready = authority.prepare_decision(proposed, form)
        journey, _, topic = self.topic(general, title="Consider a teaching Circle", markdown=ready.words)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], members)
        with self.assertRaises(CourseRefused, msg="A still-open ballot gave authority."):
            authority.decide(proposed, form, request=uuid4(), source=UUID(str(ballot)), preview=ready)
        lost = motions.settle(journey, ballot, members, choices=["NOT_QUALIFIED"] * len(members))
        self.assertEqual(lost["count"]["kind"], "NOT_QUALIFIED_VOTE", "The proposal must have lost.")
        with self.assertRaises(CourseRefused, msg="A defeated proposal gave authority."):
            authority.decide(proposed, form, request=uuid4(), source=UUID(str(lost["post_uuid"])), preview=ready)
        self.assertEqual(authority.current(proposed)["version"], 0, "A non-winning vote left a decision.")
        self.assertFalse(models.Circle.objects.filter(circle_uuid=proposed.circle).exists(),
                         "A non-winning vote left a Circle behind.")
        journey, _, topic = self.topic(general, title="Form a teaching Circle", markdown=ready.words)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], members)
        carried = UUID(str(motions.settle(journey, ballot, members)["post_uuid"]))
        for other, changed in ((scope_for(lo, founder, proposed.circle), replace(form, chair=founder.identity_id)),
                               (replace(proposed, circle=uuid4()), form),
                               (proposed, replace(form, purpose="A different purpose"))):
            with self.assertRaises(CourseRefused, msg="A changed formation used the ballot."):
                authority.decide(other, changed, request=uuid4(), source=carried,
                                 preview=authority.prepare_decision(other, changed))
        self.assertFalse(models.Circle.objects.filter(circle_uuid=proposed.circle).exists(),
                         "Refused formation left a Circle and seat.")
        self.assertEqual(authority.current(proposed)["version"], 0, "A refusal installed an effect.")
        args = dict(request=uuid4(), source=carried, preview=ready)
        receipt = authority.decide(proposed, form, **args)
        self.assertEqual(authority.decide(proposed, form, **args), receipt, "A retry duplicated formation.")
        self.assertTrue(models.ContextualRoleAssignment.objects.filter(
            circle__circle_uuid=proposed.circle, membership__identity=chair,
            role_definition__code="COORDINATOR").exists(), "The approved member did not receive the seat.")
        self.assertTrue(authority.current(proposed)["grants"][str(proposed.circle)]["operating"],
                        "The seated Circle did not receive an operating grant.")
        self.assertFalse(models.Curriculum.objects.filter(organisation=lo).exists(),
                         "Formation created a curriculum without a Course.")

    def test_p03(self):
        """U8-AUTH-P03. Only the implementing act of a live Board education mandate delegates power."""
        self.topic_category_ids = {}
        lo, general, board, voters = c.formation_board(self, offering="FREE")
        founder = voters[0]
        body = self.committee(general)
        local = scope_for(lo, founder, body.circle_uuid)
        proposal = authority.Proposal(founder.identity_id, "Teach and decide retention", power="BOTH")
        ready = authority.prepare_decision(local, proposal)
        with self.assertRaises(CourseRefused, msg="A committee title stood in for a mandate."):
            authority.decide(local, proposal, preview=ready, source=uuid4(), request=uuid4())
        until = database_now() + timedelta(days=1)
        attachment, _ = c.mandate(lo, founder, body, "1", kind="AD_HOC", ends_at=until.isoformat(),
                                  areas={"education": {"POLICY": "ADOPT"}},
                                  policy_fields={"education": ready.words}, publisher=c.first_version)
        implementation = c.decide_instrument(self, board, attachment, voters)
        history = committees.history(**general, circle_uuid=body.circle_uuid)
        self.assertTrue(history[-1]["in_force"], "The fixture must produce a live mandate.")
        act = UUID(str(implementation["implementation"]))
        with connection.cursor() as cur:
            cur.execute("""SELECT public.education_board(%s,%s,%s,%s,%s,%s,%s)""",
                        [lo.pk, models.Circle.objects.get(circle_uuid=board["circle_uuid"]).pk,
                         act, body.pk, ready.chair_office, ready.words, until])
            self.assertIsNone(cur.fetchone()[0], "An expired mandate authorised a new grant.")
        wrong = replace(proposal, power="DELIVERY")
        with self.assertRaises(CourseRefused, msg="A different scope was substituted for the agreed one."):
            authority.decide(local, wrong, source=act, preview=authority.prepare_decision(local, wrong),
                             request=uuid4())
        with self.assertRaises(CourseRefused, msg="A settlement was accepted without its implementation."):
            authority.decide(local, proposal, source=UUID(str(implementation["result"])),
                             preview=ready, request=uuid4())
        now = authority.prepare_decision(local, proposal)
        receipt = authority.decide(local, proposal, source=act, preview=now, request=uuid4())
        state = authority.current(local)
        self.assertEqual((state["settings"]["decision"], state["delivery_default"],
                          state["grants"][str(local.circle)]["mandate"]),
                         (str(receipt.decision), None, str(history[-1]["binding"])),
                         "Both powers must trace to the same implementing mandate.")

