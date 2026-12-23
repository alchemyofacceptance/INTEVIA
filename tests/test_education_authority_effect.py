"""Test that only authorised decisions can extend the permanent Education record."""
from dataclasses import replace
from uuid import UUID, uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import cq, education_authority as authority
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from tests import test_education_curriculum as curriculum
from tests import cq_settings_support as motions
from tests import test_committees as committee_cases
from tests import test_law_acts as law


class EducationAuthorityTests(TransactionTestCase):
    topic = committee_cases.CommitteeTests.topic

    def denied(self, sql, args=()):
        with self.assertRaises(IntegrityError, msg="Storage admitted an unsupported write.") as caught:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, args)
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertEqual(caught.exception.__cause__.sqlstate, "23514",
                         "The decision guard itself must refuse this write.")

    def test_p10(self):
        """U8-AUTH-P10. Only a supported decision can extend the immutable Education history."""
        lo, actor = law.ordinary_birth(offering_choice="FREE")
        first = curriculum.circle(lo, actor)
        other = curriculum.circle(lo, actor)
        scope = Scope(actor.credential, actor.identity_id, actor.access_epoch, lo.organism_id, first.circle_uuid)
        proposal = authority.Proposal(actor.identity_id, "Teach reading")
        ready = authority.prepare_decision(scope, proposal)
        self.denied("INSERT INTO public.core_educationauthority(organisation_id) VALUES (%s)", [lo.pk])
        direct = """INSERT INTO public.core_educationdecision
            (organisation_id,actor_id,actor_epoch,request,target,chair,scope,purpose,forming,source_act,preview)
            VALUES (%s,%s,%s,%s,%s,%s,'DELIVERY','Teach reading',false,%s,%s::jsonb)"""
        self.denied(direct, [lo.pk, actor.pk, actor.access_epoch, uuid4(), scope.circle,
                             actor.identity_id, None, ready.snapshot])
        key = uuid4()
        decision = authority.decide(scope, proposal, request=key, preview=ready)
        self.assertEqual(authority.decide(scope, proposal, request=key, preview=ready), decision,
                         "An exact retry must return the recorded effect.")
        with self.assertRaises(CourseRefused, msg="A retry changed the scope."):
            authority.decide(scope, replace(proposal, power="BOTH"), request=key, preview=ready)
        rival = replace(scope, circle=other.circle_uuid)
        fresh = authority.prepare_decision(rival, replace(proposal, prior_delivery=decision.decision))
        self.denied(direct, [lo.pk, actor.pk, actor.access_epoch, uuid4(), rival.circle,
                             actor.identity_id, None, fresh.snapshot])
        self.denied(direct.replace("source_act,preview", "source_act,prior_delivery,preview")
                    .replace("false,%s,%s::jsonb", "false,%s,%s,%s::jsonb"),
                    [lo.pk, actor.pk, actor.access_epoch, uuid4(), rival.circle,
                     actor.identity_id, uuid4(), decision.decision, fresh.snapshot])
        member = law.add_member(lo)
        self.denied(direct.replace("source_act,preview", "source_act,prior_delivery,preview")
                    .replace("false,%s,%s::jsonb", "false,%s,%s,%s::jsonb"),
                    [lo.pk, member.pk, member.access_epoch, uuid4(), rival.circle,
                     actor.identity_id, None, decision.decision, fresh.snapshot])
        self.denied("UPDATE public.core_educationdecision SET target=%s", [rival.circle])
        self.denied("UPDATE public.core_educationauthority SET basis='{}'")
        self.denied("DELETE FROM public.core_educationdecision")
        self.denied("DELETE FROM public.core_educationauthority")
        self.denied("TRUNCATE public.core_educationdecision")
        self.denied("TRUNCATE public.core_educationauthority,public.core_educationdecision")
        with connection.cursor() as cursor:
            cursor.execute("""SELECT d.reference,d.ordinal,d.target,d.evidence->'office'->>'reference',
                                     a.birth FROM public.core_educationdecision d
                              JOIN public.core_educationauthority a USING(organisation_id)
                              WHERE d.organisation_id=%s""", [lo.pk])
            rows = cursor.fetchall()
        self.assertEqual([r[:4] for r in rows], [(decision.decision, 1, scope.circle, str(ready.office))],
                         "The original decision and its office must survive every probe.")
        self.assertIsNotNone(rows[0][4], "Version one must cite the real Birthing record.")
        with connection.cursor() as cursor:
            cursor.execute("""SELECT array_agg(k ORDER BY k) FROM public.core_educationdecision d,
                              jsonb_object_keys(d.evidence) k WHERE d.organisation_id=%s AND k LIKE '%%name%%'""", [lo.pk])
            named, = cursor.fetchone()
        self.assertEqual(named, ["circle_name"],
                         "A decision's evidence must name its Circle and no person (captures TL7 and TO10).")

        self.topic_category_ids = {}
        group, founder = law.ordinary_birth(offering_choice="FREE")
        chair = law.add_member(group)
        voters = [founder, chair, law.add_member(group)]
        general = dict(credential=founder.credential, organism_uuid=group.organism_id)
        motions.configure(self, general, {"enabled": True})
        elected = Scope(chair.credential, chair.identity_id, chair.access_epoch, group.organism_id, uuid4())
        form = authority.Proposal(chair.identity_id, "Teach reading", forming=True)
        view = authority.prepare_decision(elected, form)
        journey, _, topic = self.topic(general, title="Form a teaching Circle", markdown=view.words)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], voters)
        vote = UUID(str(motions.settle(journey, ballot, voters)["post_uuid"]))
        authority.decide(elected, form, request=uuid4(), source=vote, preview=view)
        self.assertTrue(authority.current(elected)["grants"][str(elected.circle)]["operating"],
                        "The first activation must succeed before checking a second seat.")
        circle = models.Circle.objects.get(circle_uuid=elected.circle)
        seat = models.CircleParticipation.objects.get(circle=circle, membership__identity=chair)
        place = "place:" + str(seat.participation_uuid)
        now = database_now()
        incoming = uuid4()
        with connection.cursor() as cursor:
            cursor.execute("""SELECT public.education_first_seat(%s,%s,%s,%s,%s,%s),
                public.circle_appointment_marker(%s,%s,%s,%s,%s,%s,%s,%s),
                public.circle_appointing_office(%s,%s,%s,%s,%s,%s),
                public.education_activation(%s,%s,%s,%s,%s)""",
                [circle.pk, chair.pk, str(vote), place, now, now,
                 circle.pk, incoming, chair.pk, chair.pk, vote, place, now, now,
                 circle.pk, chair.pk, chair.pk, incoming, now, now,
                 group.pk, elected.circle, chair.pk, now, now])
            permitted, marker, office, activation = cursor.fetchone()
        self.assertIs(permitted, False, "The old vote still allowed a first seat after activation.")
        self.assertNotEqual(marker, "|EDU", "A second appointment acquired the formation marker.")
        self.assertNotIn(vote, (office, activation), "The opening vote supplied authority twice.")
        self.assertEqual(models.ContextualRoleAssignment.objects.filter(
            circle=circle, membership__identity=chair, role_definition__code="COORDINATOR").count(),
            1, "The elected founder must hold exactly one recorded seat.")
