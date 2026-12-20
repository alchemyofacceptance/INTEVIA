"""Witness current Circle authority, exact Session changes, confirmed Releases and post-removal guards."""

from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import cq
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services import education_session_commands as governed
from src.intevia.services import organism_application_service as gateway
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, ReleaseConflict, revise_collection, seal_release
from src.intevia.services.education_sessions import SessionConflict, SessionSource, record_session
from tests import cq_settings_support as motions
from tests import s015_0021_support as support
from tests import test_education_circle_authority as authority
from tests import test_education_releases as releases
from tests import test_education_sessions as sessions
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads


class SessionCommandTests(TransactionTestCase):
    save = authority.CircleAuthorityTests.save
    leave = authority.CircleAuthorityTests.leave
    sibling = authority.CircleAuthorityTests.sibling
    topic = authority.CircleAuthorityTests.topic

    def setUp(self):
        authority.CircleAuthorityTests.setUp(self)

    def draft(self):
        self.first = commands.save_course(**self.save())
        self.placement = models.CoursePlacement.objects.get(course__course_id=self.first.course)
        self.heads = governed.Heads(self.first.course, None, None)

    def args(self):
        return dict(scope=self.scope, heads=self.heads, session=uuid4(), target=None, previous=None,
                    request=uuid4(), reason="Write a lesson", authors=(self.actor.identity_id,),
                    source=SessionSource("Evidence", "Check", "Read the minutes.", "First", "", "", "none"))

    def collection(self):
        row = revise_collection(placement_id=self.placement.pk, readings=(), previous=self.heads.collection,
                                actor_id=self.actor.pk, enterer_id=self.actor.pk, authority="fixture",
                                reason="Review", request=uuid4(), clock=support.database_now)
        self.heads = replace(self.heads, collection=row.reference)

    def proposal(self, *versions):
        return dict(scope=self.scope, heads=self.heads, definition=self.first.version,
                    versions=versions, reason="Ready to teach", request=uuid4())

    def confirm(self, args, preview):
        return governed.confirm_release(**args, confirmed=True, csrf_checked=True, confirmation=preview.confirmation)

    def test_credits(self):
        """U7-CMD-01. Saving binds current authority and distinguishes the saver from the surviving authors."""
        self.draft()
        writer = fixtures.add_member(self.lo)
        initial = self.args() | dict(authors=(str(writer.identity_id),))
        with self.assertRaises(CourseRefused, msg="A sibling saved teaching text."):
            governed.save_session(**(initial | dict(scope=self.sibling())))
        one = governed.save_session(**initial)
        act = sessions.stored(one)
        self.assertEqual((act.actor_id, act.composer_id, act.enterer_id, act.credits.get().person_id),
                         (self.actor.pk, self.actor.pk, self.actor.pk, writer.pk), "Credit became authority.")
        next_save = self.args() | dict(session=str(initial["session"]), previous=str(one.reference),
                                       target=str(one.reference), reason="Replace the entire example")
        for changes in (dict(previous=None), dict(target=None), {}, dict(none_survives=((writer.identity_id, " "),))):
            with self.assertRaises(CourseRefused, msg="A stale save or unexplained omission advanced the Session."):
                governed.save_session(**(next_save | changes))
        next_save["none_survives"] = ((writer.identity_id, "The replacement uses no earlier material."),)
        two = governed.save_session(**next_save)
        self.assertEqual(governed.save_session(**next_save), two, "Duplicate SAVE.")
        self.assertEqual(sessions.stored(two).credits.get(person=writer).evidence,
                         next_save["none_survives"][0][1], "The reason was lost.")
        self.assertTrue(act.credits.get().survives, "Earlier credit changed.")
        self.leave()
        with self.assertRaises(CourseRefused, msg="A departed saver obtained a receipt."):
            governed.save_session(**next_save)

    def test_single_erasure(self):
        """U7-CMD-02. Exact confirmation erases one Session Version and refuses a protected one."""
        self.draft()
        self.collection()
        original = self.args()
        first = governed.save_session(**original)
        args = self.proposal(governed.Selection(first.reference, first.reference))
        sealed = self.confirm(args, governed.prepare_release(**args))
        self.heads = replace(self.heads, release=sealed.reference)
        version = sessions.stored(first)
        pin = version.targeting_acts.get(kind="RETAIN")
        action = dict(scope=self.scope, heads=self.heads, session=original["session"], previous=pin.reference,
                      target=first.reference, reason="Remove a draft", request=uuid4())
        with self.assertRaises(CourseRefused, msg="A protected Session could be erased."):
            governed.prepare_session_erasure(**action)
        second = governed.save_session(**(original | dict(heads=self.heads, request=uuid4(),
                                         previous=pin.reference, target=first.reference)))
        action.update(target=str(second.reference), previous=str(second.reference))
        signed = governed.prepare_session_erasure(**action)
        action.update(confirmation=signed, confirmed=True, csrf_checked=True)
        for changed in (dict(target=first.reference), dict(confirmed=False), dict(csrf_checked=False)):
            with self.assertRaises(CourseRefused, msg="An unconfirmed Session erasure committed."):
                governed.erase_session_version(**(action | changed))
        erased = governed.erase_session_version(**action)
        self.assertEqual(governed.erase_session_version(**action), erased, "Duplicate erasure.")
        self.assertEqual(list(models.SessionBody.objects.filter(version__session=version.session).values_list(
            "version_id", flat=True)), [version.pk], "The wrong body survived.")
        self.collection()
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            governed.erase_session_version(**action)

    def test_seal_heads(self):
        """U7-CMD-03. Exact retries succeed until either head changes, including after a reused retention."""
        self.draft()
        self.collection()
        first, second = (governed.save_session(**self.args()) for _ in range(2))
        selected = tuple(governed.Selection(str(v.reference), str(v.reference)) for v in (second, first))
        args = self.proposal(*selected)
        preview = governed.prepare_release(**args)
        self.assertEqual([item.version for item in preview.sessions], [second.reference, first.reference],
                         "Preview changed the order.")
        self.assertEqual((preview.course, preview.title, preview.sessions[0].source.evidence_expected,
                          preview.sessions[0].authors), (self.first.course, self.source.title, "none",
                          (self.actor.identity_id,)), "The proposal lost its disclosures.")
        with self.assertRaises(CourseRefused, msg="Confirmation allowed substitution."):
            self.confirm(args | dict(versions=selected[::-1]), preview)
        receipt = self.confirm(args, preview)
        self.assertEqual(self.confirm(args, preview), receipt, "A current confirmation failed to replay.")
        row = models.CourseRelease.objects.get(reference=receipt.reference)
        self.assertEqual(list(row.items.order_by("position").values_list("version__reference", flat=True)),
                         [second.reference, first.reference], "Sealed order differs from confirmation.")
        self.heads = replace(self.heads, release=receipt.reference)
        chosen = [governed.Selection(i.version.reference, i.retention.reference) for i in row.items.order_by("position")]
        later = self.proposal(*chosen)
        review = governed.prepare_release(**later)
        next_release = self.confirm(later, review)
        self.assertEqual(self.confirm(later, review), next_release, "Retry failed on existing pins.")
        with self.assertRaisesRegex(CourseRefused, "Release has changed"):
            self.confirm(args, preview)
        self.collection()
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            self.confirm(later, review)
        self.assertEqual(models.CourseRelease.objects.filter(placement=self.placement).count(), 2,
                         "A stale retry wrote another Release.")

    def test_confirmation_boundaries(self):
        """U7-CMD-04. A prepared proposal cannot survive a change of Session, Collection or authority."""
        self.draft()
        self.collection()
        original = self.args()
        first = governed.save_session(**original)
        args = self.proposal(governed.Selection(first.reference, first.reference))
        preview = governed.prepare_release(**args)
        second = governed.save_session(**(original | dict(request=uuid4(), previous=first.reference,
                                                         target=first.reference)))
        with self.assertRaisesRegex(CourseRefused, "Session has changed"):
            self.confirm(args, preview)
        args = self.proposal(governed.Selection(first.reference, second.reference))
        preview = governed.prepare_release(**args)
        self.collection()
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            self.confirm(args, preview)
        args = self.proposal(*args["versions"])
        preview = governed.prepare_release(**args)
        self.leave()
        with self.assertRaises(CourseRefused, msg="A departed designer sealed a Release."):
            self.confirm(args, preview)
        self.assertFalse(models.CourseRelease.objects.filter(placement=self.placement).exists(),
                         "A refusal left a Release.")

    def test_lost_vote(self):
        """U7-CMD-05. A real vote on the exact succession wording cannot transfer authority when lost."""
        successor = self.sibling()
        first = commands.save_course(**self.save())
        self.leave()
        grant = authority.curriculum.transfer_permission(self, successor)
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
        wording = commands.succession_wording(self.lo.organism_id, first.curriculum, first.revision,
                                               self.owner.circle_uuid, successor.circle, change["reason"], grant=grant)
        journey, _, topic = self.topic(board, title="Transfer teaching responsibility", markdown=wording)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], people)
        result = motions.settle(journey, ballot, people, choices=["NOT_QUALIFIED"] * len(people))
        self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_VOTE", "The motion was not defeated.")
        vote = commands.Vote(journey["thread_uuid"], UUID(str(result["post_uuid"])))
        with self.assertRaisesRegex(CourseRefused, "vote did not approve"):
            commands.succeed(**change, vote=vote)
        self.assertEqual(models.CurriculumVersion.objects.get(
            curriculum__curriculum_uuid=first.curriculum).owner_id, self.owner.pk, "A lost vote moved the Curriculum.")

    test_lost_vote.ISOLATION_FULL_CAPTURE = True


class StorageBoundaryTests(TransactionTestCase):
    command = sessions.SessionTests.command
    refused = sessions.SessionTests.refused
    header = releases.ReleaseTests.header
    common = releases.ReleaseTests.common
    seal = releases.ReleaseTests.seal

    def setUp(self):
        releases.ReleaseTests.setUp(self)

    def test_removed_items(self):
        """U7-CMD-06. Removal in the same transaction bars a late reading and a late contribution."""
        document = reads._publish(publishing._args(self.lo, self.actor))
        with self.refused("edu_col_removed"):
            revision = models.CourseCollectionRevision.objects.create(**self.header(number=2, predecessor=self.revision))
            sessions.SessionTests.remove(self)
            revision.items.create(position=1, document_id=document.document_key, level="REQUIRED")
        with self.refused("ses_removed"):
            late = models.SessionAct.objects.create(
                session=self.save.session, sequence=2, previous=self.save, kind="SAVE", target=self.save,
                version_number=2, request=uuid4(), fingerprint="e" * 64, actor=self.actor, enterer=self.actor,
                authority="fixture", reason="Late credit", occurred_at=support.database_now(),
                grammar=self.save.grammar, credit_count=1, source_bytes=self.save.source_bytes)
            sessions.SessionTests.remove(self)
            models.SessionCredit.objects.create(version=late, person=self.actor, survives=True)

    def test_storage_inputs(self):
        """U7-CMD-07. Check UUIDs and bad inputs. Missing detail is stubbed because edu_version_detail_complete forbids it."""
        for changes in (dict(kind="OTHER", target=self.save.reference),
                        dict(kind="ERASE", target=self.save.reference, source_release=uuid4(), permission_reference="p"),
                        dict(kind="SAVE", source_release=uuid4()), dict(kind="SAVE", permission_reference="p"),
                        dict(kind="SAVE", source_release="bad", permission_reference="p")):
            with self.assertRaisesRegex(SessionConflict, "action|source Release|identifier"):
                record_session(**self.command(previous=self.save.reference, **changes))
        document = reads._publish(publishing._args(self.lo, self.actor))
        new = revise_collection(**self.common(str(self.empty.reference)),
                                readings=(Reading(str(document.document_key), "REQUIRED", str(self.identity)),))
        args = self.seal(collection=str(new.reference), versions=(str(self.save.reference),))
        first = seal_release(**args)
        self.assertEqual(seal_release(**dict(args, request=str(args["request"]), collection=new.reference,
                                              versions=(self.save.reference,))), first, "UUID forms diverged.")
        with patch.object(models.CourseVersionDetail.objects, "using",
                          return_value=models.CourseVersionDetail.objects.none()):
            with self.assertRaisesRegex(ReleaseConflict, "Course detail"):
                seal_release(**self.seal(previous=str(first.reference), collection=new.reference))
