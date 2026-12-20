"""Exercise the Circle boundary, first-save race, succession and removal time under contention."""

from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import replace
from uuid import UUID, uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import circle_commands, cq
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services import organism_application_service as gateway
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from src.intevia.services.education_draft_deletion import Deletion, confirm_deletion, prepare_deletion
from src.intevia.services.education_course_read_service import EducationCourseReadService
from src.intevia.services.education_course_service import EducationCourseNotFound
from src.intevia.services.education_sessions import SessionConflict, SessionSource, record_session
from tests import cq_settings_support as motions
from tests import s015_0021_support as support
from tests import test_cq_clarity as clarity
from tests import test_education_curriculum as curriculum
from tests import test_law_acts as fixtures
from tests.circle_reason_support import REASON


class CircleAuthorityTests(TransactionTestCase):
    contended_commands = clarity.CQClarityTests.contended_commands
    topic = clarity.CQClarityTests.topic

    def setUp(self):
        self.lo, self.actor = fixtures.ordinary_birth(offering_choice="FREE")
        self.owner = curriculum.circle(self.lo, self.actor)
        self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
        self.scope = Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                           self.lo.organism_id, self.owner.circle_uuid)
        self.source = commands.Definition("First", "A description", "Check a decision", "Adults", self.actor.identity_id, "EDUCATOR_LED")

    def save(self, **changes):
        return dict(scope=self.scope, course=uuid4(), source=self.source, request=uuid4(), reason="First draft") | changes

    def leave(self):
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.actor)
        circle_commands.leave(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.owner.circle_uuid, participation_uuid=place.participation_uuid,
                              confirmed=True, request_uuid=uuid4())

    def sibling(self):
        return replace(self.scope, circle=curriculum.circle(self.lo, self.actor).circle_uuid)

    def test_first_save(self):
        """U7-AUTH-01. Only a committed first save takes the slot and concurrent saves cannot steal it."""
        rival = self.sibling()
        attempt = self.save()
        with self.assertRaises(CourseRefused, msg="An invalid detail claimed the free slot."):
            commands.save_course(**(attempt | dict(source=replace(self.source, educator=uuid4()))))
        self.assertFalse(models.Curriculum.objects.filter(organisation=self.lo).exists(), "An empty anchor leaked.")
        self.assertFalse(models.Course.objects.filter(course_id=attempt["course"]).exists(), "The Course leaked.")
        loser = self.save(scope=rival)
        first, waiting = self.contended_commands(
            lambda: commands.save_course(**attempt), lambda: commands.save_course(**loser))
        with self.assertRaisesRegex(CourseRefused, "permission", msg="An ungranted Circle claimed the curriculum."):
            waiting.result(timeout=5)
        self.assertFalse(models.Course.objects.filter(course_id=loser["course"]).exists(), "Sibling draft leaked.")
        anchor = models.Curriculum.objects.get(organisation=self.lo)
        row = anchor.versions.get()
        self.assertEqual((anchor.free_slot, row.owner_id, row.actor_id, row.course_count),
                         (True, self.owner.pk, self.actor.pk, 1), "First save lost its authority.")
        self.assertEqual(row.name, "Circle courses", "The initial Circle name was lost.")
        self.assertEqual(row.entries.get().placement.course.course_id, first.course, "Wrong first placement.")
        self.assertEqual(commands.save_course(**attempt), first, "Retry duplicated the initial Course.")
        with self.assertRaises(CourseRefused, msg="The losing Circle supplied the winner's slot."):
            commands.save_course(**(loser | dict(curriculum=first.curriculum, expected=first.revision)))
        with self.assertRaises(CourseRefused, msg="A changed request received the same receipt."):
            commands.save_course(**(attempt | dict(reason="Different")))

    def test_same_circle_order(self):
        """U7-AUTH-02. Concurrent saves by one Circle append once and an order binds the whole current set."""
        peer = fixtures.add_member(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=peer)
        ctx = dict(organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid)
        join = circle_commands.request_place(**ctx, credential=peer.credential, membership_uuid=member.membership_uuid,
                                             request_uuid=uuid4(), consent="Participate in this Circle",
                                             join_message=REASON)
        circle_commands.admit(**ctx, credential=self.actor.credential, request_uuid=join.request_uuid)
        second_scope = replace(self.scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch)
        a, b = self.save(), self.save(scope=second_scope)
        first, waiting = self.contended_commands(lambda: commands.save_course(**a), lambda: commands.save_course(**b))
        second = waiting.result(timeout=5)
        reader = EducationCourseReadService(clock=support.database_now)
        visible = reader.get_current_course(credential=peer.credential, course_id=first.course)
        self.assertEqual(visible.version_number, 1, "The Circle participant could not read another author's draft.")
        self.assertEqual(commands.save_course(**b), second, "The waiting writer added two Courses.")
        change = dict(scope=self.scope, request=uuid4(), curriculum=first.curriculum,
                      expected=second.revision, order=(second.course, first.course), reason="Teach this first")
        for fields in (dict(expected=first.revision), dict(order=(first.course, first.course)),
                       dict(scope=self.sibling()), dict(order=(second.course,))):
            with self.assertRaises(CourseRefused, msg="An invalid reorder reached the record."):
                commands.change_order(**(change | fields))
        receipt = commands.change_order(**change)
        self.assertEqual(commands.change_order(**change), receipt, "Replay created an order revision.")
        with self.assertRaises(CourseRefused, msg="An obsolete head allowed another order."):
            commands.change_order(**(change | dict(request=uuid4())))
        rows = models.CurriculumVersion.objects.filter(curriculum__curriculum_uuid=first.curriculum)
        self.assertEqual(rows.count(), 3, "A refused change left a revision.")
        for ref, order in ((receipt.revision, change["order"]), (second.revision, (first.course, second.course))):
            row = rows.get(lineage_reference=ref)
            self.assertEqual(tuple(row.entries.order_by("position").values_list("placement__course__course_id",
                                                                               flat=True)), order,
                             "The order changed retroactively or omitted a Course.")

    def test_definition_boundary(self):
        """U7-AUTH-03. Append binds exact detail and tip, and lost authority bars even an old receipt."""
        first = commands.save_course(**self.save())
        change = dict(scope=self.scope, request=uuid4(), course=first.course, source=replace(self.source, title="Two"),
                      expected=first.version, reason="Explain the procedure")
        for scope in (self.sibling(), replace(self.scope, epoch=self.scope.epoch + 1),
                      replace(self.scope, organisation=uuid4())):
            with self.assertRaises(CourseRefused, msg="An unrelated authority wrote the Course."):
                commands.append_definition(**(change | dict(scope=scope)))
        with self.assertRaises(CourseRefused, msg="An invalid detail left a new Course head."):
            commands.append_definition(**(change | dict(source=replace(self.source, educator=uuid4()))))
        saved = commands.append_definition(**change)
        self.assertEqual(commands.append_definition(**change), saved, "An identical append created another version.")
        row = models.CourseVersion.objects.get(lineage_reference=saved.version)
        self.assertEqual((row.version_number, row.detail.educator_id, row.detail.audience),
                         (2, self.actor.pk, "Adults"), "The detail did not commit with its definition.")
        with self.assertRaises(CourseRefused, msg="A changed detail replayed."):
            commands.append_definition(**(change | dict(source=replace(self.source, audience="Other"))))
        with self.assertRaises(CourseRefused, msg="A stale tip advanced."):
            commands.append_definition(**(change | dict(request=uuid4())))
        self.leave()
        with self.assertRaises(CourseRefused, msg="A former participant recovered an append receipt."):
            commands.append_definition(**change)
        with self.assertRaises(CourseRefused, msg="The earlier writer bypassed Circle authority."):
            curriculum.writer().append_version(curriculum.append_command(self.actor, row))
        reader = EducationCourseReadService(clock=support.database_now)
        with self.assertRaises(EducationCourseNotFound, msg="Past authorship disclosed the draft."):
            reader.get_current_course(credential=self.actor.credential, course_id=first.course)

    def test_no_adoption(self):
        """U7-AUTH-04. Replaying an S014 creator request cannot turn an unplaced Course into a placed one."""
        attempt = self.save()
        key, _ = commands._intent(self.scope, attempt["request"], "save")
        command = replace(curriculum.definition(self.actor), course_id=attempt["course"],
                          request_reference=key, idempotency_key=key)
        service = curriculum.writer()
        service.create(command)
        self.assertTrue(service.create(command).replayed, "The unplaced control did not replay.")
        with self.assertRaises(CourseRefused, msg="Replaying a creator adopted a Course."):
            commands.save_course(**attempt)
        self.assertFalse(models.CoursePlacement.objects.filter(course__course_id=command.course_id).exists(),
                         "The original unplaced Course gained a placement.")

    def test_succession(self):
        """U7-AUTH-05. An empty owner stays in place until a current settings decision moves the exact order."""
        successor = self.sibling()
        first = commands.save_course(**self.save())
        change = dict(scope=self.scope, curriculum=first.curriculum, expected=first.revision,
                      request=uuid4(), new_circle=successor.circle, reason="Continue teaching")
        with self.assertRaises(CourseRefused, msg="An operating Circle lost its Curriculum."):
            commands.succeed(**change)
        self.leave()
        with self.assertRaises(CourseRefused, msg="A vacant curriculum transferred without a grant."):
            commands.succeed(**change)
        curriculum.transfer_permission(self, successor)
        self.assertEqual(commands.management_state(scope=self.scope, curriculum=first.curriculum),
                         (first.revision, True), "Departure silently moved or recycled the Curriculum.")
        for fields in (dict(reason=" "), dict(expected="stale"), dict(new_circle=uuid4()),
                       dict(vote=commands.Vote(uuid4(), uuid4()))):
            with self.assertRaises(CourseRefused, msg="Invalid succession was accepted."):
                commands.succeed(**(change | fields))
        peer = fixtures.add_member(self.lo)
        other = replace(self.scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch)
        with self.assertRaises(CourseRefused, msg="A member without the settings office moved the Curriculum."):
            commands.succeed(**(change | dict(scope=other)))
        reader = EducationCourseReadService(clock=support.database_now)
        lookup = dict(credential=self.actor.credential, course_id=first.course)
        placement = models.CoursePlacement.objects.get(course__course_id=first.course)
        prior = placement.course.current_version
        with self.assertRaises(EducationCourseNotFound, msg="The future owner read before succession."):
            reader.get_current_course(**lookup)
        with self.assertRaises(CourseRefused, msg="The future owner wrote before succession."):
            curriculum.writer().append_version(curriculum.append_command(self.actor, prior))
        receipt = commands.succeed(**change)
        self.assertEqual(commands.succeed(**change), receipt, "Succession replay moved the Curriculum twice.")
        row = models.CurriculumVersion.objects.get(lineage_reference=receipt.revision)
        self.assertEqual((row.owner.circle_uuid, row.predecessor.owner_id, row.reason),
                         (successor.circle, self.owner.pk, change["reason"]), "Succession lost its basis.")
        self.assertTrue(row.succession_reference.startswith("coordinator:"), "No settings decision was recorded.")
        self.assertEqual(row.entries.get().placement_id, row.predecessor.entries.get().placement_id,
                         "Succession replaced the placed Course.")
        with self.assertRaises(CourseRefused, msg="The former Circle retained control."):
            commands.save_course(**self.save())
        self.assertEqual(reader.get_current_course(**lookup).version_pk, prior.pk,
                         "The new Circle could not read the inherited definition.")
        appended = curriculum.append_definition(self.actor, placement, prior)
        self.assertEqual(reader.get_current_course(**lookup).version_pk, appended.pk,
                         "The new Circle could not advance the inherited Course.")
        newer = commands.save_course(**self.save(scope=successor))
        self.assertEqual(newer.curriculum, first.curriculum, "Succession consumed another slot.")

    def test_removal_clock(self):
        """U7-AUTH-06. A waiting removal reads the Clock after acquiring the Course behind a Session save."""
        first = commands.save_course(**self.save())
        placement = models.CoursePlacement.objects.get(course__course_id=first.course)
        target = Deletion(first.curriculum, first.revision, first.course, first.version, None, uuid4(), "Withdraw draft")
        confirmation = prepare_deletion(scope=self.scope, target=target)

        def save():
            return record_session(placement_id=placement.pk, session_uuid=uuid4(), previous=None,
                                  actor_id=self.actor.pk, enterer_id=self.actor.pk, kind="SAVE",
                                  reason="Late save", authority="fixture", request=uuid4(), clock=support.database_now,
                                  source=SessionSource("Late", "Aim", "Words", "First", "", "", "none"),
                                  authors=(self.actor.pk,))

        def remove():
            receipt = confirm_deletion(scope=self.scope, target=target, confirmation=confirmation,
                                       confirmed=True, csrf_checked=True)
            return models.CurriculumVersion.objects.get(lineage_reference=receipt.reference).occurred_at

        backend = Future()

        def competitor():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '12s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    backend.set_result(cursor.fetchone()[0])
                return remove()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            # Enter the same actor and organisation scope as the Session writer before the Course.
            commands.lock_scope(self.scope)
            models.Course.objects.select_for_update().get(pk=placement.course_id)
            waiting = pool.submit(competitor)
            pid = backend.result(timeout=5)
            with connection.cursor() as cursor:
                for _ in range(250):
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if waiting.done():
                        waiting.result()
                        self.fail("Removal did not wait for the Course.")
                    wait([waiting], timeout=0.02)
                else:
                    self.fail("The removal never blocked behind the Session writer.")
            saved = save()
        stamp = waiting.result(timeout=5)
        act = models.SessionAct.objects.get(reference=saved.reference)
        self.assertGreaterEqual(stamp, act.occurred_at, "The removal predates the late save.")
        self.assertEqual(models.SessionAct.objects.get(target=act, kind="ERASE").occurred_at, stamp, "The erasure changed the removal time.")

    def test_voted_succession(self):
        """U7-AUTH-07. Where settings require a vote, bind its exact result, wording and organisation."""
        successor = self.sibling()
        first = commands.save_course(**self.save())
        self.leave()
        grant = curriculum.transfer_permission(self, successor)
        service = gateway.OrganismApplicationService(
            authority=fixtures.S015Authority(provider=fixtures.ProductionApplicationAuthorityProvider()),
            clock=support.database_now)
        common = dict(credential=self.actor.credential, living_organism_id=self.lo.organism_id,
                      action=OrganismAction.EFFECT_GOVERNANCE_CONFIGURATION)
        at = support.database_now()
        draft = service.save_gateway_draft(gateway.GatewayDraftCommand(
            **common, fields=dict(cq_active=False, governance_enabled=False, inherit_portal_cq_settings=False,
                                  require_cq_to_change_lo_settings=True, require_cq_to_change_application_question=False),
            occurred_at=at, effective_at=at, request_reference=uuid4().hex, idempotency_key=uuid4().hex))
        at = support.database_now()
        service.effect_gateway_version(gateway.EffectGatewayVersionCommand(
            **common, version_uuid=draft.version_uuid, occurred_at=at, effective_at=at,
            request_reference=uuid4().hex, idempotency_key=uuid4().hex))
        board = dict(credential=self.actor.credential, organism_uuid=self.lo.organism_id)
        people = [self.actor, fixtures.add_member(self.lo), fixtures.add_member(self.lo)]
        motions.configure(self, board, {"enabled": True})
        change = dict(scope=self.scope, curriculum=first.curriculum, expected=first.revision,
                      request=uuid4(), new_circle=successor.circle, reason="Continue teaching")
        with self.assertRaises(CourseRefused, msg="The office replaced a required vote."):
            commands.succeed(**change)
        wording = commands.succession_wording(self.lo.organism_id, first.curriculum, first.revision,
                                               self.owner.circle_uuid, successor.circle, change["reason"], grant=grant)
        journey, _, topic = self.topic(board, title="Transfer teaching responsibility", markdown=wording)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], people)
        result = motions.settle(journey, ballot, people)
        vote = commands.Vote(journey["thread_uuid"], UUID(str(result["post_uuid"])))
        with self.assertRaises(CourseRefused, msg="An invented decision moved the Curriculum."):
            commands.succeed(**change, vote=replace(vote, result=uuid4()))
        with self.assertRaises(CourseRefused, msg="The motion approved different words."):
            commands.succeed(**(change | dict(reason="Another reason")), vote=vote)
        outsider = support.register_test_learner(username="outsider-" + uuid4().hex)
        foreign = replace(self.scope, credential=outsider.credential, identity=outsider.identity_id,
                          epoch=outsider.access_epoch)
        with self.assertRaises(CourseRefused, msg="A non-member presented a carried decision."):
            commands.succeed(**(change | dict(scope=foreign)), vote=vote)
        presenter = people[1]
        change["scope"] = replace(self.scope, credential=presenter.credential,
                                  identity=presenter.identity_id, epoch=presenter.access_epoch)
        saved = commands.succeed(**change, vote=vote)
        self.assertEqual(commands.succeed(**change, vote=vote), saved, "Vote replay changed the receipt.")
        row = models.CurriculumVersion.objects.get(lineage_reference=saved.revision)
        self.assertEqual((row.actor_id, row.enterer_id), (presenter.pk, presenter.pk),
                         "The decision was attributed to someone other than the presenting member.")
        self.assertEqual(row.succession_reference, f"vote:{vote.thread}:{vote.result}", "Wrong decision recorded.")

    def test_session_lock_scope(self):
        """U7-AUTH-08. A foreign Session stays unlocked even when the caller knows its exact identifier."""
        first, second = (commands.save_course(**self.save()) for _ in range(2))
        placements = models.CoursePlacement.objects
        left = placements.get(course__course_id=first.course)
        right = placements.get(course__course_id=second.course)
        session = uuid4()

        def save(placement):
            return record_session(placement_id=placement.pk, session_uuid=session, previous=None,
                                  actor_id=self.actor.pk, enterer_id=self.actor.pk, kind="SAVE",
                                  reason="Session", authority="fixture", request=uuid4(), clock=support.database_now,
                                  source=SessionSource("Title", "Aim", "Text", "First", "", "", "none"),
                                  authors=(self.actor.pk,))

        def other():
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                    return save(right)
            finally:
                connections.close_all()

        save(left)
        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            models.CourseSession.objects.select_for_update().get(session_uuid=session)
            with self.assertRaisesRegex(SessionConflict, "No matching Session"):
                pool.submit(other).result(timeout=8)
        self.assertFalse(models.CourseSession.objects.filter(placement=right).exists(),
                         "The second placement gained a Session.")

    test_session_lock_scope.ISOLATION_FULL_CAPTURE = True
    test_voted_succession.ISOLATION_FULL_CAPTURE = True
    test_first_save.ISOLATION_FULL_CAPTURE = True
    test_same_circle_order.ISOLATION_FULL_CAPTURE = True
    test_removal_clock.ISOLATION_FULL_CAPTURE = True
