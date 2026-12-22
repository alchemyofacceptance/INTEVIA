"""Test who can be named as Educator and who may release a Course for the owning Circle."""
from dataclasses import replace
from datetime import date
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import models
from core.education_pages import address
from src.intevia.services import circle_commands, education_curriculum_commands as courses
from src.intevia.services import education_delivery_mode as mode, education_session_commands as sessions
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, qualify
from src.intevia.services.education_releases import seal_release
from tests import test_education_command_checks as checks, test_education_curriculum as curriculum
from tests import test_education_session_commands as commands, test_law_acts as law
from tests.circle_reason_support import REASON
from tests.test_uc1_office_page import signed_in


class EducationAuthorityTests(TransactionTestCase):
    setUp = commands.SessionCommandTests.setUp
    save = commands.SessionCommandTests.save
    args = commands.SessionCommandTests.args
    proposal = commands.SessionCommandTests.proposal
    collection = commands.SessionCommandTests.collection
    def confirm(self, args, preview):
        return sessions.confirm_release(**args, confirmed=True, csrf_checked=True,
                                        confirmation=preview.confirmation)

    leave = commands.SessionCommandTests.leave
    participant = checks.WorkingCopyTests.participant

    def compose(self, source, writer):
        self.first = courses.save_course(**self.save(scope=writer, source=source))
        self.placement = models.CoursePlacement.objects.get(course__course_id=self.first.course)
        self.heads = sessions.Heads(self.first.course, None, None)
        self.collection()
        self.act = sessions.save_session(**self.args())
        return self.proposal(sessions.Selection(self.act.reference, self.act.reference))

    def direct(self, who, args):
        version = models.CourseVersion.objects.get(course=self.placement.course,
                                                   lineage_reference=args["definition"])
        actor = models.Identity.objects.get(identity_id=who.identity)
        return seal_release(placement_id=self.placement.pk, definition_id=version.pk,
                            collection=args["heads"].collection, versions=(self.act.reference,),
                            previous=args["heads"].release, actor_id=actor.pk, enterer_id=actor.pk,
                            request=uuid4(), clock=database_now, authority="Coordinator", reason="Teach")

    def test_p06(self):
        """U8-AUTH-P06. The chooser and the released choice require a current place in this Circle."""
        peer = self.participant(self.scope)
        outside = law.add_member(self.lo)
        client = signed_in(self.actor)
        url = address(self.scope.organisation, "add", circle=self.scope.circle)
        ticket = client.get(url).context["ticket"]
        data = dict(ticket=ticket, title="Study", description="Read", objectives="Compare",
                    delivery_mode=mode.LED, reason="Prepare")
        search = client.post(url, dict(data, do="educators", name_search=""))
        hits = {key: path for key, _, path in search.context["people"]}
        self.assertEqual(set(hits), {str(self.scope.identity), str(peer.identity)},
                         "The chooser must show only current members of this Circle.")
        profile = hits[str(peer.identity)]
        self.assertEqual(client.get(profile).status_code, 200, "The selected member has no admitted profile.")
        forged = profile.replace(str(peer.identity), str(outside.identity_id))
        self.assertNotEqual(client.get(forged).status_code, 200, "A forged profile disclosed a non-member.")
        chosen = client.post(url, dict(data, do=f"educator:{peer.identity}"))
        self.assertEqual(chosen.context["form"]["educator"].value(), str(peer.identity),
                         "A current member was lost on handback.")
        for post in (dict(do=f"educator:{outside.identity_id}"),
                     dict(do="save", educator=str(outside.identity_id))):
            rejected = client.post(url, data | post)
            self.assertContains(rejected, mode.CHOOSE, msg_prefix="A forged choice needs a fresh selection.")
        self.assertFalse(models.CoursePlacement.objects.exists(), "A forged choice created a Course.")
        with self.assertRaises(CourseRefused, msg="The service trusted an organisation-only member."):
            courses.save_course(**self.save(source=replace(self.source, educator=outside.identity_id)))
        source = replace(self.source, educator=peer.identity)
        args = self.compose(source, self.scope)
        preview = sessions.prepare_release(**args)
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity__identity_id=peer.identity)
        circle_commands.leave(credential=peer.credential, organism_uuid=peer.organisation, circle_uuid=peer.circle,
                              participation_uuid=place.participation_uuid, confirmed=True, request_uuid=uuid4())
        self.assertNotEqual(client.get(profile).status_code, 200, "The former member's profile stayed available.")
        stale = client.post(url, dict(data, do="save", educator=str(peer.identity)))
        self.assertContains(stale, mode.CHOOSE, msg_prefix="The expired selection needs a fresh choice.")
        self.assertEqual(stale.context["form"]["title"].value(), data["title"], "Reselection lost the draft.")
        with self.assertRaises(CourseRefused, msg="Direct append reused a departed Educator."):
            courses.append_definition(scope=self.scope, course=self.first.course, expected=self.first.version,
                                      source=source, reason="Clarify", request=uuid4())
        with self.assertRaises(CourseRefused, msg="Confirmation used a stale Educator."):
            self.confirm(args, preview)
        with self.assertRaises(CourseRefused, msg="Lower storage accepted the stale Educator."):
            self.direct(self.scope, args)
        self.assertFalse(models.CourseRelease.objects.exists(), "A stale Educator left a release.")

    def test_p07(self):
        """U8-AUTH-P07. Any current owning Coordinator alone may seal an exact, complete delivery choice."""
        peer = self.participant(self.scope)
        writer = self.participant(self.scope)
        source = replace(self.source, educator=writer.identity)
        args = self.compose(source, writer)
        person = models.Identity.objects.get(identity_id=peer.identity)
        roles, appointment = curriculum.coordinator_appointment(self.scope, peer)
        pending = dict(args, scope=peer, request=uuid4())
        # A generic Circle has no fixed term. Scope only the appointment to
        # this fixture transaction. The place, grant and draft predate it.
        with transaction.atomic():
            roles.appoint_circle_coordinator(**appointment)
            admitted = qualify("default", self.lo, person, self.owner)
            reviewed = sessions.prepare_release(**pending)
            transaction.set_rollback(True)
        self.assertEqual(qualify("default", self.lo, person, self.owner), admitted,
                         "The very same place and grant must survive loss of office.")
        with self.assertRaisesRegex(CourseRefused, mode.OFFICE,
                                    msg="A reviewed release survived the loss of office alone."):
            self.confirm(pending, reviewed)
        with self.assertRaisesRegex(CourseRefused, mode.OFFICE,
                                    msg="Storage accepted a continuing place without the office."):
            self.direct(peer, pending)
        self.assertFalse(models.CourseRelease.objects.exists(), "Office loss still left a release.")
        roles.appoint_circle_coordinator(**appointment)
        with self.assertRaisesRegex(CourseRefused, mode.OFFICE, msg="Drafting conferred release authority."):
            sessions.prepare_release(**dict(args, scope=writer))
        with self.assertRaises(CourseRefused, msg="A claimed office bypassed direct sealing."):
            self.direct(writer, args)
        preview = sessions.prepare_release(**args)
        first = self.confirm(args, preview)
        self.assertEqual(self.confirm(args, preview), first, "A current repeat created a new release.")
        one = models.CourseRelease.objects.get(reference=first.reference)
        self.assertEqual((one.actor_id, one.delivery_grant, one.definition.detail.delivery_mode,
                          one.definition.detail.educator.identity_id),
                         (self.actor.pk, self.teaching, mode.LED, writer.identity),
                         "The first Coordinator did not freeze the named choice and grant.")
        tip = models.SessionAct.objects.get(reference=self.act.reference).session
        selection = sessions.Selection(self.act.reference,
                                       models.SessionAct.objects.filter(session=tip).latest("sequence").reference)
        follow = dict(self.proposal(selection), scope=peer, heads=replace(self.heads, release=first.reference))
        change = dict(scope=writer, course=self.first.course, reason="Change delivery")
        token = self.first.version
        with self.assertRaises(CourseRefused, msg="A named self-led draft was accepted."):
            courses.append_definition(**change, expected=token, request=uuid4(),
                                      source=replace(source, delivery_mode=mode.SELF))
        for kind in ("", mode.LED, mode.SELF):
            draft = courses.append_definition(**change, expected=token, request=uuid4(),
                                              source=replace(source, delivery_mode=kind, educator=None,
                                                             estimated_duration_days=12 if kind == mode.SELF else None))
            token = draft.version
            follow["definition"] = token
            if kind != mode.SELF:
                with self.assertRaises(CourseRefused, msg="An incomplete draft was released."):
                    sessions.prepare_release(**follow)
                with self.assertRaises(CourseRefused, msg="Direct seal inferred missing delivery details."):
                    self.direct(peer, follow)
        with self.assertRaises(CourseRefused, msg="Release inferred an opening date."):
            sessions.prepare_release(**follow)
        follow.update(opens_on=date(2027, 1, 1))
        second_preview = sessions.prepare_release(**follow)
        with self.assertRaises(CourseRefused, msg="Confirmation changed the reviewed opening."):
            self.confirm(dict(follow, opens_on=date(2027, 1, 2)), second_preview)
        second = self.confirm(follow, second_preview)
        two = models.CourseRelease.objects.get(reference=second.reference)
        self.assertEqual((two.actor.identity_id, two.delivery_grant, two.definition.detail.delivery_mode,
                          two.definition.detail.educator_id, two.predecessor_id),
                         (peer.identity, self.teaching, mode.SELF, None, one.pk),
                         "The co-Coordinator could not release self-led on equal terms.")
        next_args = dict(follow, scope=self.scope, request=uuid4(), heads=replace(self.heads, release=second.reference))
        ready = sessions.prepare_release(**next_args)
        self.leave()
        with self.assertRaises(CourseRefused, msg="A lost place between review and effect allowed release."):
            self.confirm(next_args, ready)
        with self.assertRaises(CourseRefused, msg="The direct placed-version route ignored a lost place."):
            curriculum.writer().append_version(curriculum.append_command(self.actor, two.definition))
        # The original decision still names this chair. Rejoin without taking office.
        member = models.OrganismMembership.objects.get(identity=self.actor, living_organism=self.lo)
        where = dict(organism_uuid=self.scope.organisation, circle_uuid=self.scope.circle)
        join = circle_commands.request_place(**where, credential=self.actor.credential,
            membership_uuid=member.membership_uuid, request_uuid=uuid4(), consent="Return to teach", join_message=REASON)
        circle_commands.admit(**where, credential=peer.credential, request_uuid=join.request_uuid)
        with connection.cursor() as cursor:
            cursor.execute("SELECT chair FROM public.core_educationdecision WHERE reference=%s", [self.teaching])
            self.assertEqual(cursor.fetchone()[0], self.scope.identity, "The grant must still name the former chair.")
        with self.assertRaisesRegex(CourseRefused, mode.OFFICE, msg="Chair status counted as a current office."):
            sessions.prepare_release(**next_args)
        with self.assertRaises(CourseRefused, msg="Storage treated a rejoined chair as seated."):
            self.direct(self.scope, next_args)
        self.assertEqual(self.confirm(follow, second_preview), second, "A still-seated peer lost the receipt.")
        other = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other, prior=self.teaching)
        with self.assertRaises(CourseRefused, msg="A replaced grant authorised replay."):
            self.confirm(follow, second_preview)
        with self.assertRaises(CourseRefused, msg="A replaced grant authorised a placed S014 append."):
            person = models.Identity.objects.get(identity_id=peer.identity)
            curriculum.writer().append_version(curriculum.append_command(person, two.definition))
        self.assertEqual(models.CourseRelease.objects.filter(placement=self.placement).count(), 2,
                         "A refusal or repeat added a release.")
