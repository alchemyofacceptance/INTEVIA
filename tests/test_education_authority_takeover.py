"""Witness delivery continuing across the change from members to a Board."""
import json
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands, cq, cq_reads, discussion
from src.intevia.services import education_authority as authority
from src.intevia.services import education_grant, education_session_commands as sessions
from src.intevia.services import education_admission as admission, education_scheduling as scheduling
from src.intevia.services.education_calendar import opening
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope
from tests import committee_support as c
from tests import cq_authority_support as trustees
from tests import cq_settings_support as motions
from tests import election_support as fx
from tests import test_committees as committee_cases
from tests import test_education_authority_allocation as allocation
from tests import test_education_curriculum as curriculum
from tests import test_law_acts as law
from tests.test_education_authority_route import scope_for


class TakeoverTests(allocation.AllocationFixture, TransactionTestCase):
    topic = committee_cases.CommitteeTests.topic
    activate_board = committee_cases.CommitteeTests.activate_board
    committee = committee_cases.CommitteeTests.committee

    def teaching(self, lo, founder):
        self.lo, self.actor = lo, founder
        self.owner = curriculum.circle(lo, founder)
        self.scope = scope_for(lo, founder, self.owner.circle_uuid)
        self.grant = authority.Proposal(founder.identity_id, "Teach reading")
        self.topic_category_ids = {}
        return self.scope

    def begin(self, offering="FREE"):
        lo, founder = law.ordinary_birth(offering_choice=offering, board_seats=3)
        self.teaching(lo, founder)
        return lo, founder

    def record(self, scope=None, proposal=None, source=None):
        scope = scope or self.scope
        proposal = proposal or self.grant
        return authority.decide(scope, proposal, request=uuid4(),
                                preview=authority.prepare_decision(scope, proposal), source=source)

    def activate(self, *, voting=False):
        general = dict(credential=self.actor.credential, organism_uuid=self.lo.organism_id)
        board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        chair = trustees.seat_trustee(self.lo, self.actor, board, 1)
        other = trustees.seat_trustee(self.lo, self.actor, board, 2)
        if not voting:
            motions.configure(self, general, {"enabled": True, "clarity_stage": False})
        circle_commands.activate(**general, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        trustees.appoint_board_coordinator(self.lo, board, self.actor, chair)
        return board, general, [self.actor, chair, other]

    def history(self):
        with connection.cursor() as cur:
            cur.execute("SELECT to_jsonb(d) FROM public.core_educationdecision d "
                        "WHERE organisation_id=%s ORDER BY ordinal", [self.lo.pk])
            return cur.fetchall()

    def test_coordinator_grant_keeps_the_course_release_class_and_teaching_offer(self):
        """562.1 A Board's activation preserves the original Course release, scheduled class and actual teaching offer."""
        self.begin()
        receipt = self.record()
        args = self.compose()
        self.confirm(args, sessions.prepare_release(**args))
        first_offer = self.run_offer(self.first.course)
        key = uuid4()
        first_class = self.schedule(first_offer, key)
        release = models.CourseRelease.objects.get(placement=self.placement)
        interest_request = uuid4()
        interest_args = dict(scope=self.scope, course=self.first.course, release=release.reference,
                             request=interest_request, csrf_checked=True)
        interest = scheduling.offer_to_teach(**interest_args)
        plan = replace(self.run_offer(self.first.course).plan, interest=interest)
        pending = scheduling.prepare_schedule(scope=self.scope, plan=plan)
        learner = law.add_member(self.lo)
        learner_scope = LearnerScope(learner.credential, learner.identity_id, learner.access_epoch,
                                     self.lo.organism_id)
        self.activate()
        self.assertEqual(education_grant.delivery(self.lo, self.owner, database_now()).reference, receipt.decision)
        self.assertEqual(models.CourseRelease.objects.get(placement=self.placement).delivery_grant, receipt.decision)
        self.assertEqual(self.schedule(first_offer, key), first_class)
        self.assertEqual(scheduling.offer_to_teach(**interest_args), interest)
        fresh = scheduling.prepare_schedule(scope=self.scope, plan=plan)
        self.assertEqual((fresh.release, fresh.reviewed, fresh.places.used, fresh.places.proposed),
                         (pending.release, pending.reviewed, pending.places.used, pending.places.proposed))
        self.assertNotEqual(fresh.places.evidence, pending.places.evidence,
                            "The confirmation must still bind the current deciding authority.")
        with self.assertRaises(CourseRefused, msg="A pre-activation confirmation must be reviewed again."):
            self.schedule(pending, uuid4())
        self.schedule(fresh, uuid4())
        self.assertEqual(models.CourseTeachingInterest.objects.get(pk=interest).grant, receipt.decision)
        self.assertEqual(models.ScheduledCourse.objects.filter(starting_release__placement=self.placement).count(), 2)
        reading = models.DeliveryReading.objects.get(delivery_id=first_class.delivery)
        advance_to(opening(first_offer.plan.calendar.opens_on))
        offered = admission.Proposal(self.first.course, release.reference, first_class.delivery,
                                     self.scope.circle, reading.pk, admission.CONSENT, uuid4())
        admission.take_place(scope=learner_scope, proposal=offered, method="POST",
                             confirmed=True, csrf_checked=True)
        self.assertTrue(models.CourseEnrolment.objects.filter(delivery_id=first_class.delivery).exists())

    def test_member_vote_grant_retains_its_original_reference(self):
        """562.1 A grant approved by the members remains the same operating grant when the Board begins."""
        _, founder = self.begin()
        general = dict(credential=founder.credential, organism_uuid=self.lo.organism_id)
        voters = [founder, law.add_member(self.lo), law.add_member(self.lo)]
        motions.configure(self, general, {"enabled": True, "clarity_stage": False})
        ready = authority.prepare_decision(self.scope, self.grant)
        vote = self.carry(general, voters, ready, "Teaching permission")
        receipt = self.record(source=vote)
        self.activate(voting=True)
        state = authority.current(self.scope)
        self.assertEqual(state["authority"]["route"], "BOARD")
        self.assertEqual(state["grants"][str(self.scope.circle)]["decision"], str(receipt.decision))
        self.assertTrue(state["grants"][str(self.scope.circle)]["operating"])

    def test_board_replacement_ends_the_carried_grant(self):
        """562.2 The Board can replace an inherited delivery grant only through the existing implementing Policy."""
        def before(lo, founder, *_):
            self.teaching(lo, founder)
            self.carried = self.record()
        lo, general, board, voters = c.formation_board(self, offering="FREE", after_article=before)
        body = self.committee(general)
        target = scope_for(lo, self.actor, body.circle_uuid)
        change = replace(self.grant, prior_delivery=self.carried.decision)
        ready = authority.prepare_decision(target, change)
        self.assertFalse(ready.refusal)
        with self.assertRaises(CourseRefused):
            self.record(target, change, uuid4())
        attachment, _ = c.mandate(lo, self.actor, body, "1", kind="AD_HOC",
                                  ends_at=(database_now()+timedelta(days=1)).isoformat(),
                                  areas={"education": {"POLICY": "ADOPT"}},
                                  policy_fields={"education": ready.words}, publisher=c.first_version)
        result = c.decide_instrument(self, board, attachment, voters)
        new = self.record(target, change, UUID(str(result["implementation"])))
        state = authority.current(self.scope)
        self.assertEqual(set(state["grants"]), {str(target.circle)})
        self.assertEqual(state["grants"][str(target.circle)]["decision"], str(new.decision))
        with self.assertRaises(CourseRefused):
            education_grant.delivery(lo, self.owner, database_now())

    def test_coordinator_departure_pauses_the_carried_grant(self):
        """562.2 The inherited grant still needs a standing Circle Coordinator."""
        self.begin()
        receipt = self.record()
        self.activate()
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.actor)
        circle_commands.leave(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        grant = authority.current(self.scope)["grants"][str(self.scope.circle)]
        self.assertEqual((grant["decision"], grant["operating"]), (str(receipt.decision), False))
        with self.assertRaises(CourseRefused):
            education_grant.delivery(self.lo, self.owner, database_now())

    def test_pre_board_replaced_grant_does_not_return(self):
        """562.3 Only the immediately preceding epoch's unreplaced permission crosses activation."""
        self.begin()
        original = self.record()
        other = curriculum.circle(self.lo, self.actor)
        target = replace(self.scope, circle=other.circle_uuid)
        kept = self.record(target, replace(self.grant, prior_delivery=original.decision))
        self.activate()
        self.assertEqual(set(authority.current(self.scope)["grants"]), {str(target.circle)})
        self.assertEqual(education_grant.delivery(self.lo, other, database_now()).reference, kept.decision)
        with self.assertRaises(CourseRefused):
            education_grant.delivery(self.lo, self.owner, database_now())

    def test_restored_board_does_not_resurrect_the_previous_boards_grant(self):
        """562.3 A new Board activation cannot recover an earlier Board's delivery grant."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=6,
                                        elected=(3, 4, 5), board_minimum=None)
        self.teaching(lo, founder)
        original = self.record()
        member_board = discussion._board_id(lo.organism_id, None)
        origin = database_now()
        rules = {f"Seat {n}": fx.seat(place=f"trustee-{n}",
                                    term={"end": (origin+timedelta(days=n)).isoformat()})
                 for n in (3, 4, 5)}
        text = {"board_makeup": {"minimum": 3},
                "board_restoration": {"Restore": {"body": str(member_board)}},
                "committees": {"chair_board_member": False}, "elections": rules}
        charter = law.Document(founder, content=json.dumps(text, sort_keys=True))
        proposal = law.adoption(lo, charter, "ARTICLE")
        self.assertEqual(law.law.OrganismLawService().adopt_law(law.command(founder, proposal)).status, "ADOPT")
        citation = {"binding_uuid": proposal.proposal, "version_id": charter.first.pk}
        provision = {"binding": str(proposal.proposal), "version": charter.first.pk, "provision": "Restore"}
        _, general, board, voters = self.activate_board(lo, founder)
        gov = models.Circle.objects.get(circle_uuid=board["circle_uuid"])
        first = models.CircleStateEvent.objects.get(circle=gov, action="ACTIVATE")
        self.assertEqual(education_grant.delivery(lo, self.owner, database_now()).reference, original.decision)
        body = self.committee(general)
        target = scope_for(lo, founder, body.circle_uuid)
        change = replace(self.grant, prior_delivery=original.decision)
        ready = authority.prepare_decision(target, change)
        attachment, _ = c.mandate(lo, founder, body, "1", kind="AD_HOC",
                                  ends_at=(origin+timedelta(days=1)).isoformat(),
                                  areas={"education": {"POLICY": "ADOPT"}},
                                  policy_fields={"education": ready.words}, publisher=c.first_version)
        implementation = c.decide_instrument(self, board, attachment, voters)
        newer = self.record(target, change, UUID(str(implementation["implementation"])))
        self.assertEqual(authority.current(target)["grants"][str(target.circle)]["decision"], str(newer.decision))
        down = c.decide_instrument(self, general, cq.stand_down_attachment(
            organism_uuid=lo.organism_id, circle_uuid=gov.circle_uuid,
            lifecycle_uuid=first.event_uuid, board_uuid=member_board), voters)["result"]
        self.assertEqual(authority.current(self.scope)["grants"], {})
        restoration = c.decide_instrument(self, general, cq.restoration_attachment(
            organism_uuid=lo.organism_id, circle_uuid=gov.circle_uuid,
            stand_down_uuid=down, board_uuid=member_board, citation=provision), voters)
        for n, person in zip((3, 4, 5), voters, strict=True):
            election = fx.call(self, general, citation, provision=f"Seat {n}", place=f"trustee-{n}")
            fx.nominate(election, person)
            ballot = fx.open_election(election)
            for voter in voters:
                fx.cast(election, ballot, voter)
            self.assertIsNotNone(cq_reads.vote_status(**election)["result_uuid"])
        circle_commands.activate(**general, circle_uuid=gov.circle_uuid, request_uuid=uuid4(),
                                 restoration_result_uuid=restoration["result"])
        state = authority.current(self.scope)
        self.assertNotEqual(state["authority"]["epoch"], str(first.event_uuid))
        self.assertEqual((state["grants"], state["delivery_default"]), ({}, str(gov.circle_uuid)))

    def test_nonstanding_grant_before_activation_does_not_return(self):
        """562.3 A grant without a standing Coordinator at activation is not restored by the Board."""
        self.begin()
        self.record()
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.actor)
        circle_commands.leave(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        board, _, _ = self.activate()
        state = authority.current(self.scope)
        self.assertEqual((state["grants"], state["delivery_default"]), ({}, str(board.circle_uuid)))

    def test_free_teaching_place_and_empty_default_are_exclusive(self):
        """562.4 The free plan carries its single teaching place or defaults to the Board when none stood."""
        for teaching in (False, True):
            with self.subTest(teaching=teaching):
                self.begin()
                receipt = self.record() if teaching else None
                board, _, _ = self.activate()
                state = authority.current(self.scope)
                if teaching:
                    self.assertEqual(set(state["grants"]), {str(self.scope.circle)})
                    self.assertIsNone(state["delivery_default"])
                    self.assertEqual(state["grants"][str(self.scope.circle)]["decision"], str(receipt.decision))
                    with self.assertRaises(CourseRefused):
                        education_grant.delivery(self.lo, board, database_now())
                    other = curriculum.circle(self.lo, self.actor)
                    rival = replace(self.scope, circle=other.circle_uuid)
                    self.assertTrue(authority.prepare_decision(rival, self.grant).refusal)
                else:
                    self.assertEqual(state["grants"], {})
                    self.assertEqual(education_grant.delivery(self.lo, board, database_now()).reference,
                                     UUID(state["authority"]["epoch"]))

    def test_beta_carries_each_standing_place_without_creating_a_default(self):
        """562.4 A Beta organisation keeps both standing Circles without an extra Board place."""
        self.begin("COMPLIMENTARY_BETA")
        first = self.record()
        other = curriculum.circle(self.lo, self.actor)
        target = replace(self.scope, circle=other.circle_uuid)
        second = self.record(target)
        self.activate()
        state = authority.current(target)
        self.assertIsNone(state["delivery_default"])
        self.assertEqual({key: value["decision"] for key, value in state["grants"].items()},
                         {str(self.scope.circle): str(first.decision), str(target.circle): str(second.decision)})
        self.assertEqual(education_grant.delivery(self.lo, other, database_now()).reference, second.decision)

    def test_activation_changes_the_projection_not_the_decision(self):
        """562.6 The original decision bytes remain unchanged and a pre-Board preview cannot grant after activation."""
        self.begin()
        receipt = self.record()
        rival = replace(self.scope, circle=curriculum.circle(self.lo, self.actor).circle_uuid)
        change = replace(self.grant, prior_delivery=receipt.decision)
        stale = authority.prepare_decision(rival, change)
        before = self.history()
        self.activate()
        with self.assertRaises(CourseRefused):
            authority.decide(rival, change, preview=stale, request=uuid4())
        self.assertEqual(self.history(), before)
        self.assertEqual(authority.current(self.scope)["version"], receipt.version)
