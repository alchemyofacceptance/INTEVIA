"""Witness reading-list authority, Library admission and the independent Session editing boundary."""

from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import education_release_reads as reader
from tests import test_education_curriculum as curriculum
from src.intevia.services import circle_commands, cq, root_genesis, root_publication
from tests import root_genesis_support
from src.intevia.services import education_session_commands as governed
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from src.intevia.services.education_curriculum_commands import Definition
from tests import s015_0021_support as support
from tests import test_education_sessions as sessions
from src.intevia.services.education_releases import Reading
from tests import test_education_session_commands as session_cases
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.circle_reason_support import REASON


class ReadingListTests(TransactionTestCase):
    save = session_cases.SessionCommandTests.save
    draft = session_cases.SessionCommandTests.draft
    args = session_cases.SessionCommandTests.args
    sibling = session_cases.SessionCommandTests.sibling
    leave = session_cases.SessionCommandTests.leave
    proposal = session_cases.SessionCommandTests.proposal
    confirm = session_cases.SessionCommandTests.confirm

    def setUp(self):
        if self._testMethodName in ("test_interest_reader", "test_clear_refusals"):
            self.lo, self.actor = fixtures.ordinary_birth(offering_choice="COMPLIMENTARY_BETA")
            self.owner = curriculum.circle(self.lo, self.actor)
            self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
            self.scope = Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                               self.lo.organism_id, self.owner.circle_uuid)
            self.source = Definition("First", "A description", "Check a decision", "Adults", self.actor.identity_id, "EDUCATOR_LED")
        else:
            session_cases.SessionCommandTests.setUp(self)
        self.draft()

    def change(self, *readings):
        return dict(scope=self.scope, heads=self.heads, request=uuid4(), reason="Revise the readings",
                    readings=readings)

    def colleague(self):
        peer = fixtures.add_member(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=peer)
        ctx = dict(organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid)
        join = circle_commands.request_place(**ctx, credential=peer.credential, membership_uuid=member.membership_uuid,
                                             request_uuid=uuid4(), consent="Participate in this Circle",
                                             join_message=REASON)
        circle_commands.admit(**ctx, credential=self.actor.credential, request_uuid=join.request_uuid)
        return replace(self.scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch)

    def test_admission(self):
        """U7-LIST-01. Only visible home and platform publications are admitted, even with foreign public access simulated."""
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        platform = reads._publish(publishing._args(root, founder))
        other, owner = fixtures.ordinary_birth()
        private = reads._publish(publishing._args(other, owner))
        home = publishing._args(self.lo, self.actor)
        unseen = publishing._add(home)
        visible = reads._publish(home)
        first = Reading(str(visible.document_key), "REQUIRED")
        for key in (private.document_key, unseen.document_key, uuid4(), "malformed"):
            with self.assertRaisesRegex(CourseRefused, r"^Document unavailable\.$"):
                governed.save_reading_list(**self.change(first, Reading(key, "RECOMMENDED")))
        # v1.0 has no public route outside the root. Give a real foreign publication
        # unrestricted admission at the Library boundary. BD1 must still refuse it.
        with patch.object(governed, "admitted_document_links", side_effect=lambda targets, **kw: targets):
            with self.assertRaisesRegex(CourseRefused, r"^Document unavailable\.$"):
                governed.save_reading_list(**self.change(Reading(private.document_key, "REQUIRED")))
        self.assertFalse(self.placement_revisions().exists(), "A partial list survived refusal.")
        receipt = governed.save_reading_list(**self.change(first, Reading(platform.document_key, "RECOMMENDED")))
        revision = self.placement_revisions().get(reference=receipt.reference)
        self.assertEqual(list(revision.items.order_by("position").values_list("document_id", flat=True)),
                         [visible.document_key, platform.document_key], "Wrong reading admitted.")

    test_admission.ISOLATION_FULL_CAPTURE = True

    def placement_revisions(self):
        return models.CourseCollectionRevision.objects.filter(placement=self.placement)

    def test_authority_and_retries(self):
        """U7-LIST-02. A qualified writer can replay only the same current revision."""
        saved = reads._publish(publishing._args(self.lo, self.actor))
        session = self.args()
        governed.save_session(**session)
        item = Reading(saved.document_key, "REQUIRED", session["session"])
        change = self.change(item)
        with self.assertRaises(CourseRefused, msg="A sibling changed this Course."):
            governed.save_reading_list(**dict(change, scope=self.sibling()))
        first = governed.save_reading_list(**change)
        row = self.placement_revisions().get()
        self.assertEqual((row.actor_id, row.composer_id, row.enterer_id), (self.actor.pk,) * 3,
                         "Reading authorship was not derived from the actor.")
        self.assertIn(str(self.owner.circle_uuid), row.authority, "The owning Circle is absent.")
        self.assertEqual(row.items.get().session.session_uuid, session["session"], "The Session link changed.")
        self.assertEqual(governed.save_reading_list(**change), first, "Retry changed the receipt.")
        with self.assertRaisesRegex(CourseRefused, "different change"):
            governed.save_reading_list(**dict(change, readings=(replace(item, level="RECOMMENDED"),)))
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            governed.save_reading_list(**self.change())
        self.heads = replace(self.heads, collection=str(first.reference))
        empty = self.change()
        second = governed.save_reading_list(**empty)
        self.assertEqual(second.number, 2, "Saving an empty list lost its predecessor.")
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            governed.save_reading_list(**change)
        self.leave()
        with self.assertRaises(CourseRefused, msg="A departed writer obtained a current receipt."):
            governed.save_reading_list(**empty)
        self.assertEqual(self.placement_revisions().count(), 2, "Refusal advanced the list.")

    def test_independent_save(self):
        """U7-LIST-03. A colleague can revise or seal elsewhere without displacing this Session's editor."""
        peer = self.colleague()
        original = self.args()
        first = governed.save_session(**original)
        other = governed.save_session(**dict(self.args(), scope=peer))
        edit = dict(original, request=uuid4(), previous=first.reference, target=first.reference)
        revision = governed.save_reading_list(**dict(self.change(), scope=peer))
        second = governed.save_session(**edit)
        self.heads = replace(self.heads, collection=revision.reference)
        third_edit = dict(edit, heads=self.heads, request=uuid4(), previous=second.reference, target=second.reference)
        curriculum.co_coordinator(self.scope, peer)
        proposal = dict(self.proposal(governed.Selection(other.reference, other.reference)), scope=peer)
        sealed = self.confirm(proposal, governed.prepare_release(**proposal))
        self.assertEqual(governed.save_session(**edit), second, "Head changes invalidated the current SAVE receipt.")
        third = governed.save_session(**third_edit)
        self.assertEqual(third.version_number, 3, "An unrelated seal blocked a save.")
        self.heads = replace(self.heads, release=sealed.reference)
        with self.assertRaisesRegex(CourseRefused, "Session has changed"):
            governed.save_session(**dict(third_edit, heads=self.heads, scope=peer, request=uuid4()))

    def test_erasure_heads(self):
        """U7-LIST-04. An unchanged target still needs fresh erasure consent after either head advances."""
        original = self.args()
        first = governed.save_session(**original)
        action = dict(scope=self.scope, heads=self.heads, session=original["session"], previous=first.reference,
                      target=first.reference, reason="Remove a draft", request=uuid4())
        signature = governed.prepare_session_erasure(**action)
        revision = governed.save_reading_list(**self.change())
        with self.assertRaisesRegex(CourseRefused, "Collection has changed"):
            governed.erase_session_version(**action, confirmation=signature, confirmed=True, csrf_checked=True)
        self.heads = replace(self.heads, collection=revision.reference)
        action.update(heads=self.heads, request=uuid4())
        signature = governed.prepare_session_erasure(**action)
        other = governed.save_session(**self.args())
        proposal = self.proposal(governed.Selection(other.reference, other.reference))
        self.confirm(proposal, governed.prepare_release(**proposal))
        with self.assertRaisesRegex(CourseRefused, "Release has changed"):
            governed.erase_session_version(**action, confirmation=signature, confirmed=True, csrf_checked=True)
        self.assertTrue(models.SessionBody.objects.filter(version__reference=first.reference).exists(),
                        "The draft vanished despite a stale confirmation.")

    def test_interest(self):
        """U7-LIST-05. Only the qualified saver declares on an immutable item and exact retries preserve origin."""
        published = reads._publish(publishing._args(self.lo, self.actor))
        item = Reading(str(published.document_key), "REQUIRED", interest="AUTHOR")
        change = self.change(item)
        with self.assertRaises(CourseRefused, msg="The submitted identity replaced the writer."):
            governed.save_reading_list(**dict(change, scope=replace(self.scope, identity=uuid4())))
        with self.assertRaises(CourseRefused, msg="A submitted actor field was accepted."):
            governed.save_reading_list(**self.change(dict(document=item.document, level=item.level,
                                                           interest="AUTHOR", actor_id=self.actor.pk)))
        with self.assertRaises(CourseRefused, msg="An unknown declaration was recorded."):
            governed.save_reading_list(**self.change(replace(item, interest="OTHER")))
        first = governed.save_reading_list(**change)
        self.assertEqual(governed.save_reading_list(**change), first, "A retry duplicated the declaration.")
        row = self.placement_revisions().get(reference=first.reference)
        original = {str(self.scope.identity): {"kind": "AUTHOR", "revision": str(first.reference)}}
        self.assertEqual((row.items.get().declarations, row.actor_id, row.enterer_id, row.composer_id),
                         (original, self.actor.pk, self.actor.pk, self.actor.pk), "The declaration lost its origin.")
        with self.assertRaisesRegex(CourseRefused, "different change"):
            governed.save_reading_list(**dict(change, readings=(replace(item, interest=None),)))
        with curriculum.CurriculumTests.history_refused(self):
            row.items.update(declarations={})
        self.heads = replace(self.heads, collection=row.reference)
        with self.assertRaises(CourseRefused, msg="The retired NONE statement was accepted."):
            governed.save_reading_list(**self.change(replace(item, interest="NONE")))
        peer = self.colleague()
        person = models.Identity.objects.get(identity_id=peer.identity)
        for forged in ({}, {str(self.scope.identity): {"kind": "AUTHOR", "revision": str(uuid4())}}):
            with sessions.SessionTests.refused(self, "edu_col_interest"):
                header = self.placement_revisions().create(
                    placement=self.placement, number=2, predecessor=row, actor=person, enterer=person,
                    composer=person, size=1, occurred_at=support.database_now(), request=uuid4(),
                    authority="fixture", reason="Check the declarer", fingerprint="a" * 64)
                header.items.create(document_id=published.document_key, level=item.level,
                                    position=1, declarations=forged)
        self.assertEqual(row.items.get().declarations, original, "The original record changed.")

    def test_interest_reader(self):
        """U7-LIST-06. Real visibility admits a non-participant to the reading but only Circle participants see interests."""
        saved = governed.save_session(**self.args())
        published = reads._publish(publishing._args(self.lo, self.actor))
        reading = Reading(published.document_key, "REQUIRED", interest="AUTHOR")
        revision = governed.save_reading_list(**self.change(reading))
        self.heads = replace(self.heads, collection=revision.reference)
        args = self.proposal(governed.Selection(saved.reference, saved.reference))
        sealed = self.confirm(args, governed.prepare_release(**args))
        lookup = dict(credential=self.actor.credential, course=self.first.course, release=sealed.reference)
        member = fixtures.add_member(self.lo)
        outside = dict(lookup, credential=member.credential)
        self.assertIsNone(reader.read_collection(**outside), "A non-participant had access before the decision.")
        cq.decide_course_visibility(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                                    circle_uuid=self.owner.circle_uuid, request_uuid=uuid4(), predecessor=None,
                                    choice="ON", reason="Share the Course with members.")
        plain = {"document": published.document_key, "level": "REQUIRED", "session": None}
        self.assertEqual(reader.read_collection(**outside), (plain,),
                         "An admitted member lost the reading or received a private declaration.")
        marks = {str(self.scope.identity): {"kind": "AUTHOR", "revision": str(revision.reference)}}
        self.assertEqual(reader.read_collection(**lookup), (dict(plain, declarations=marks),),
                         "The owning Circle lost its declaration.")
        self.assertEqual(reader.read_release(**lookup)["readings"], (plain,), "The general reader leaked it.")
        # The historical disclosure fixture predates admission at the storage boundary.
        from src.intevia.services.education_releases import _store_collection, seal_release

        draft = publishing._add(publishing._args(self.lo, self.actor))
        hidden = Reading(draft.document_key, "RECOMMENDED", interest="AUTHOR")
        fields = dict(placement_id=self.placement.pk, actor_id=self.actor.pk, enterer_id=self.actor.pk,
                      composer_id=self.actor.pk, authority="fixture", reason="Check Library admission",
                      clock=support.database_now)
        mixed = _store_collection(**fields, previous=revision.reference, request=uuid4(), declarer=self.actor,
                                  readings=(Reading(published.document_key, "REQUIRED"), hidden))
        row = self.placement_revisions().get(reference=mixed.reference)
        self.assertIn(str(self.scope.identity), row.items.get(position=2).declarations,
                      "The unpublished reading must have a declaration before filtering.")
        definition = models.CourseRelease.objects.get(reference=sealed.reference).definition_id
        historical = dict(fields, previous=sealed.reference, request=uuid4(), definition_id=definition,
                          collection=mixed.reference, versions=(saved.reference,))
        with self.assertRaises(CourseRefused, msg="Direct sealing admitted an unpublished reading."):
            seal_release(**historical)
        with patch.object(governed, "_check_readings"):
            second = seal_release(**historical)
        self.assertEqual(reader.read_collection(**dict(lookup, release=second.reference)),
                         (dict(plain, declarations=marks),), "The hidden reading leaked or its neighbour vanished.")

    def test_coauthors(self):
        """U7-LIST-07. Two educators declare independently and only each declarer may withdraw their own statement."""
        peer, third = self.colleague(), self.colleague()
        published = reads._publish(publishing._args(self.lo, self.actor))
        reading = Reading(published.document_key, "REQUIRED")

        def save_list(scope, *items):
            result = governed.save_reading_list(**dict(self.change(*items), scope=scope))
            self.heads = replace(self.heads, collection=result.reference)
            return self.placement_revisions().get(reference=result.reference)

        blank = save_list(self.scope, reading)
        self.assertEqual(blank.items.get().declarations, {}, "A credit became a declaration automatically.")
        author = replace(reading, interest="AUTHOR")
        first = save_list(self.scope, author)
        second = save_list(peer, author)
        both = {str(self.scope.identity): {"kind": "AUTHOR", "revision": str(first.reference)},
                str(peer.identity): {"kind": "AUTHOR", "revision": str(second.reference)}}
        self.assertEqual(second.items.get().declarations, both, "The second declaration displaced the first.")
        edited = save_list(third, replace(reading, level="RECOMMENDED"))
        self.assertEqual(edited.items.get().declarations, both, "A colleague took credit or lost either origin.")
        with self.assertRaises(CourseRefused, msg="A non-declarer withdrew someone else's declaration."):
            save_list(third, replace(reading, interest="WITHDRAW"))
        with self.assertRaises(CourseRefused, msg="A submitted declaration map replaced the trusted declarers."):
            save_list(third, replace(reading, interest=both))
        save_list(third)
        restored = save_list(third, reading)
        self.assertEqual(restored.items.get().declarations, both, "Removing and restoring the reading lost credit.")
        last = save_list(self.scope, replace(reading, interest="WITHDRAW"))
        self.assertEqual(last.items.get().declarations, {str(peer.identity): both[str(peer.identity)]},
                         "Withdrawal affected the co-author or left the declarer on the list.")
        self.assertEqual(second.items.get().declarations, both, "Withdrawal rewrote an earlier version.")

    test_interest.ISOLATION_FULL_CAPTURE = True
    test_interest_reader.ISOLATION_FULL_CAPTURE = True
    test_coauthors.ISOLATION_FULL_CAPTURE = True

    def _list_revision(self, scope, *items):
        receipt = governed.save_reading_list(**dict(self.change(*items), scope=scope))
        self.heads = replace(self.heads, collection=receipt.reference)
        return self.placement_revisions().get(reference=receipt.reference)

    def _clear_args(self, document, educator):
        return dict(scope=self.scope, heads=self.heads, request=str(uuid4()), document=str(document),
                    declarer=str(educator.identity), reason="Correct the mistaken attribution.")

    def test_clear_declaration(self):
        """U7-LIST-08. A Coordinator clears one co-author and only that educator can declare again after restoration."""
        peer = self.colleague()
        publication = publishing._args(self.lo, self.actor)
        item = Reading(reads._publish(publication).document_key, "REQUIRED")
        other = Reading(reads._publish(publication).document_key, "RECOMMENDED")
        self._list_revision(self.scope, replace(item, interest="AUTHOR"), other)
        first = self._list_revision(peer, replace(item, interest="AUTHOR"), replace(other, interest="AUTHOR"))
        before = first.items.get(position=1).declarations
        coauthor = str(peer.identity)
        mine = str(self.scope.identity)
        self.assertEqual(set(before), {coauthor, mine}, "Both authors must be present before clearance.")
        args = dict(self._clear_args(item.document, peer), reason="é" * 999)
        cleared = governed.clear_reading_declaration(**args)
        self.assertEqual(governed.clear_reading_declaration(**args), cleared, "Retry duplicated the clearance.")
        with self.assertRaises(CourseRefused, msg="The same request replaced the reason."):
            governed.clear_reading_declaration(**dict(args, reason="A different reason"))
        row = self.placement_revisions().get(reference=cleared.reference)
        self.assertEqual((row.predecessor_id, row.actor_id, row.composer_id, row.enterer_id, row.reason),
                         (first.pk, self.actor.pk, self.actor.pk, self.actor.pk, args["reason"]),
                         "Clearance must be the Coordinator's own act with its exact reason.")
        self.assertEqual(row.clearance, dict(circle=str(self.owner.circle_uuid), route="CIRCLE_COORDINATOR",
                         document=str(item.document), declarer=coauthor, origin=str(first.reference)),
                         "The clearance lost the target, office or origin.")
        self.assertEqual(row.items.get(position=1).declarations, {mine: before[mine]},
                         "The wrong co-author was cleared.")
        self.assertEqual(row.items.get(position=2).declarations, first.items.get(position=2).declarations,
                         "The same author's other reading changed.")
        self.heads = replace(self.heads, collection=cleared.reference)
        self._list_revision(self.scope, other)
        restored = self._list_revision(self.scope, other, item)
        self.assertEqual(restored.items.get(position=2).declarations, {mine: before[mine]},
                         "Re-adding the document undid the clearance.")
        fresh = self._list_revision(peer, other, replace(item, interest="AUTHOR"))
        self.assertEqual(fresh.items.get(position=2).declarations[coauthor],
                         {"kind": "AUTHOR", "revision": str(fresh.reference)}, "The new declaration lost its origin.")
        self.assertEqual(first.items.get(position=1).declarations, before, "The earlier list was rewritten.")

    def test_clear_refusals(self):
        """U7-LIST-09. Membership, another office, one's own statement and invalid reasons cannot authorise clearance."""
        from tests import discussion_support

        peer = self.colleague()
        item = Reading(reads._publish(publishing._args(self.lo, self.actor)).document_key, "REQUIRED",
                       interest="AUTHOR")
        self._list_revision(self.scope, item)
        last = self._list_revision(peer, item)
        args = self._clear_args(item.document, peer)
        with self.assertRaises(CourseRefused, msg="An educator without office cleared another's declaration."):
            governed.clear_reading_declaration(**dict(args, scope=peer, declarer=self.scope.identity))
        with self.assertRaisesRegex(CourseRefused, "Only the owning Circle") as refusal:
            governed.clear_reading_declaration(**dict(args, scope=peer, declarer=self.scope.identity, reason=""))
        self.assertNotIn("reason", str(refusal.exception), "Reason validation preceded office.")
        other, officer = discussion_support.independent_circle(self.lo, self.actor)
        outside = Scope(officer.credential, officer.identity_id, officer.access_epoch,
                        self.lo.organism_id, other.circle_uuid)
        with self.assertRaises(CourseRefused, msg="A different Circle's Coordinator could clear this declaration."):
            governed.clear_reading_declaration(**dict(args, scope=outside))
        with self.assertRaises(CourseRefused, msg="The Coordinator bypassed personal withdrawal."):
            governed.clear_reading_declaration(**dict(args, declarer=self.scope.identity))
        for reason in ("", "   ", "\t\u00a0\u2007\u202f", "é" * 1000):
            with self.assertRaises(CourseRefused, msg="The Coordinator supplied an invalid reason."):
                governed.clear_reading_declaration(**dict(args, reason=reason))
        self.assertEqual(self.placement_revisions().count(), last.number, "A refusal added a revision.")

    def test_clear_storage(self):
        """U7-LIST-10. Direct writes cannot impersonate a clearance or change a second mark during clearance."""
        from django.db import connection

        peer = self.colleague()
        item = Reading(reads._publish(publishing._args(self.lo, self.actor)).document_key, "REQUIRED",
                       interest="AUTHOR")
        self._list_revision(self.scope, item)
        current = self._list_revision(peer, item)
        header = dict(placement=self.placement, number=current.number + 1, predecessor=current,
                      actor=self.actor, composer=self.actor, enterer=self.actor, size=1,
                      occurred_at=support.database_now(), request=uuid4(), authority="fixture",
                      reason="Clear one declaration.", fingerprint="a" * 64)
        clear = dict(route="CIRCLE_COORDINATOR", circle=str(self.owner.circle_uuid), document=str(item.document),
                     declarer=str(peer.identity), origin=str(current.reference))
        with sessions.SessionTests.refused(self, "edu_col_clear"):
            models.CourseCollectionRevision.objects.create(**header, clearance=clear)
        with sessions.SessionTests.refused(self, "edu_col_interest"):
            appended = models.CourseCollectionRevision.objects.create(**header)
            appended.items.create(document_id=item.document, level=item.level, position=1, declarations={})
        # Even with the request marker, storage must independently enforce office, reason and exact delta.
        person = models.Identity.objects.get(identity_id=peer.identity)
        for values, action in (
            (dict(header, actor=person, composer=person, enterer=person),
             dict(clear, declarer=str(self.scope.identity), origin=str(current.predecessor.reference))),
            (dict(header, reason="\u00a0"), clear), (dict(header, reason="é" * 1000), clear), (header, clear),
        ):
            with sessions.SessionTests.refused(self, "edu_col_clear"):
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('intevia.clear_request',%s,true)", [str(header["request"])])
                appended = models.CourseCollectionRevision.objects.create(**values, clearance=action)
                self.assertIs(values, header, "The database accepted a bad office or reason.")
                appended.items.create(document_id=item.document, level=item.level, position=1, declarations={})
        self.assertEqual(self.placement_revisions().count(), current.number, "A forged revision survived.")
        receipt = governed.clear_reading_declaration(**self._clear_args(item.document, peer))
        self.heads = replace(self.heads, collection=receipt.reference)
        saved = governed.save_session(**self.args())
        args = self.proposal(governed.Selection(saved.reference, saved.reference))
        sealed = self.confirm(args, governed.prepare_release(**args))
        shown = reader.read_collection(credential=self.actor.credential, course=self.first.course,
                                       release=sealed.reference)
        self.assertEqual(shown, (dict(document=item.document, level=item.level, session=None,
                                      declarations=current.predecessor.items.get().declarations),),
                         "The sealed list lost the remaining credit or exposed the clearance.")

    def test_restored_tick(self):
        """U7-LIST-11. A restored tick keeps its first origin and cannot be submitted for someone else."""
        peer = self.colleague()
        item = Reading(reads._publish(publishing._args(self.lo, self.actor)).document_key, "REQUIRED",
                       interest="AUTHOR")
        first = self._list_revision(self.scope, item)
        self._list_revision(peer)
        with self.assertRaises(CourseRefused, msg="A submitted educator was accepted on restoration."):
            self._list_revision(peer, dict(document=item.document, level=item.level, interest="AUTHOR",
                                           actor_id=self.actor.pk))
        with self.assertRaises(CourseRefused, msg="A colleague used the author's identity."):
            self._list_revision(replace(peer, identity=self.scope.identity), item)
        args = self.change(item)
        restored = governed.save_reading_list(**args)
        self.assertEqual(governed.save_reading_list(**args), restored, "A restored tick was not replayable.")
        row = self.placement_revisions().get(reference=restored.reference)
        self.assertEqual(row.items.get().declarations, first.items.get().declarations,
                         "Restoration overwrote the first origin or added a second declaration.")
        self.heads = replace(self.heads, collection=restored.reference)
        self._list_revision(self.scope)
        other = self._list_revision(peer, item)
        self.assertEqual(other.items.get().declarations,
                         {str(self.scope.identity): {"kind": "AUTHOR", "revision": str(first.reference)},
                          str(peer.identity): {"kind": "AUTHOR", "revision": str(other.reference)}},
                         "A colleague's own tick changed the original declaration.")

    test_clear_declaration.ISOLATION_FULL_CAPTURE = True
    test_clear_refusals.ISOLATION_FULL_CAPTURE = True
    test_clear_storage.ISOLATION_FULL_CAPTURE = True
    test_restored_tick.ISOLATION_FULL_CAPTURE = True
