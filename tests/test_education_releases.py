"""Witness immutable template lists and exact release membership under competing decisions."""

from uuid import uuid4

from django.db import IntegrityError
from django.test import TransactionTestCase

from core import models
from src.intevia.services.education_usage import organisation_usage
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, ReleaseConflict, revise_collection, seal_release
from src.intevia.services.education_sessions import SessionConflict, SessionSource, record_session
from src.intevia.services import root_genesis
from tests import root_genesis_support
from tests import s015_0021_support as support
from tests import test_cq_clarity as clarity
from tests import test_education_curriculum as curriculum
from tests import test_education_sessions as sessions
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads


class ReleaseTests(TransactionTestCase):
    history_refused = curriculum.CurriculumTests.history_refused
    command = sessions.SessionTests.command
    refused = sessions.SessionTests.refused
    contended_commands = clarity.CQClarityTests.contended_commands

    def setUp(self):
        self.lo, self.actor = fixtures.ordinary_birth(offering_choice="FREE")
        self.owner = curriculum.circle(self.lo, self.actor)
        self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
        self.placement, self.definition = curriculum.placed_course(self.lo, self.actor, self.owner)
        self.identity = uuid4()
        self.words = SessionSource("Title", "Aim", "Words", "First", "Notes", "Sources", "none")
        self.save = sessions.stored(record_session(**self.command()))
        self.empty = revise_collection(**self.common(), readings=())
        self.revision = models.CourseCollectionRevision.objects.get(reference=self.empty.reference)

    def common(self, previous=None):
        return dict(placement_id=self.placement.pk, actor_id=self.actor.pk, enterer_id=self.actor.pk,
                    request=uuid4(), clock=support.database_now, authority="fixture", reason="Prepare course",
                    previous=previous)

    def seal(self, **changes):
        return dict(**self.common(), definition_id=self.definition.pk, collection=self.empty.reference,
                    versions=(self.save.reference,)) | changes

    def header(self, **changes):
        return dict(placement=self.placement, number=1, size=1, actor=self.actor, enterer=self.actor,
                    occurred_at=support.database_now(), request=uuid4(), authority="fixture",
                    reason="Check composition", fingerprint="a" * 64) | changes

    def test_collection(self):
        """U7-REL-01. Each revision fixes a complete ordered list of distinct readings for this Course."""
        args = publishing._args(self.lo, self.actor)
        for field in ("reason", "authority"):
            with self.refused("edu_bundle_chain"):
                models.CourseCollectionRevision.objects.create(
                    **self.header(number=2, predecessor=self.revision, size=0, **{field: "\u00a0"}))
        a = Reading(reads._publish(args).document_key, "REQUIRED")
        b = Reading(reads._publish(args).document_key, "RECOMMENDED", self.identity)
        with self.refused("edu_bundle_chain"):
            models.CourseCollectionRevision.objects.create(**self.header(number=2, size=0))
        with self.refused("edu_bundle_chain"):
            models.CourseCollectionRevision.objects.create(**self.header(number=3, predecessor=self.revision, size=0))
        with self.refused("edu_col_complete"):
            models.CourseCollectionRevision.objects.create(**self.header(number=2, predecessor=self.revision))
        with self.refused("edu_col_document"):
            revise_collection(**self.common(self.empty.reference), readings=(a, a))
        with self.refused("edu_col_level"):
            revise_collection(**self.common(self.empty.reference), readings=(Reading(a.document, "OTHER"),))
        with self.assertRaises(ReleaseConflict, msg="An unrelated Session was accepted."):
            revise_collection(**self.common(self.empty.reference), readings=(Reading(a.document, a.level, uuid4()),))
        change = self.common(self.empty.reference)
        receipt = revise_collection(**change, readings=(a, b))
        head = models.CourseCollectionRevision.objects.get(reference=receipt.reference)
        revise_collection(**self.common(receipt.reference), readings=(b, a))
        self.assertEqual(revise_collection(**change, readings=(a, b)), receipt, "Replay lost its revision.")
        with self.assertRaises(ReleaseConflict, msg="A changed retry rewrote the revision."):
            revise_collection(**change, readings=(b,))
        with self.assertRaises(ReleaseConflict, msg="A stale edit replaced a later revision."):
            revise_collection(**self.common(receipt.reference), readings=())
        self.assertFalse(self.revision.items.exists(), "The empty revision gained a reading.")
        self.assertEqual((head.number, head.predecessor_id), (2, self.revision.pk), "Wrong Collection history.")
        self.assertEqual(list(head.items.order_by("position").values_list(
            "position", "document_id", "level", "session_id")),
            [(1, a.document, a.level, None), (2, b.document, b.level, self.save.session_id)],
            "Reordering changed a previous list or lost its Session.")
        with self.history_refused():
            head.items.filter(position=1).update(level="RECOMMENDED")
        with self.refused("edu_col_scope"):
            head.items.create(position=3, document_id=a.document, level=a.level)

    def test_seal(self):
        """U7-REL-02. A seal commits its entire exact composition and both kinds of retention together."""
        course_pins = models.CourseVersionDisposition.objects.filter(version=self.definition)
        pins = models.SessionAct.objects.filter(session__placement=self.placement, kind="RETAIN")
        releases = models.CourseRelease.objects.filter(placement=self.placement)
        with self.refused("ses_missing_body"):
            partial = models.SessionAct.objects.create(
                session=self.save.session, sequence=2, previous=self.save, kind="SAVE", target=self.save,
                version_number=2, request=uuid4(), fingerprint="d" * 64, actor=self.actor, enterer=self.actor,
                authority="fixture", reason="Incomplete", occurred_at=support.database_now(),
                grammar=self.save.grammar, credit_count=1, source_bytes=self.save.source_bytes)
            with self.assertRaises(CourseRefused, msg="Storage admitted a missing Session body."):
                seal_release(**self.seal(versions=(partial.reference,)))
        gone = record_session(**self.command(session_uuid=uuid4()))
        record_session(**self.command(session_uuid=sessions.stored(gone).session.session_uuid,
                                       kind="ERASE", previous=gone.reference, target=gone.reference))
        with self.assertRaisesRegex(ReleaseConflict, "Session Version erased"):
            seal_release(**self.seal(versions=(self.save.reference, gone.reference)))
        self.assertFalse(course_pins.exists() or pins.exists() or releases.exists(),
                         "A failed first seal left a release or a new protection behind.")
        with self.refused("edu_rel_complete"):
            protection = curriculum.decide(self.definition, self.actor, "RETAIN")
            record_session(**self.command(kind="RETAIN", previous=self.save.reference, target=self.save.reference))
            models.CourseRelease.objects.create(**self.header(
                definition=self.definition, retention=protection, collection=self.revision))
        self.assertFalse(course_pins.exists() or pins.exists(), "A partial seal kept a reference.")
        other = sessions.stored(record_session(**self.command(session_uuid=uuid4())))
        change = self.seal(versions=(other.reference, self.save.reference))
        first = seal_release(**change)
        old = releases.get(reference=first.reference)
        with self.history_refused():
            old.items.filter(position=1).update(position=3)
        with self.history_refused():
            releases.filter(pk=old.pk).update(size=3)
        pin = pins.get(target=self.save)
        later = curriculum.append_definition(self.actor, self.placement, self.definition)
        raw = dict(number=2, predecessor=old, definition=self.definition,
                   retention=old.retention, collection=self.revision)
        for stale in (dict(number=3), dict(predecessor=None)):
            with self.refused("edu_bundle_chain"):
                row = releases.create(**self.header(**(raw | stale)))
                row.items.create(position=1, session=self.save.session, version=self.save, retention=pin)
        with self.refused("edu_rel_definition"):
            models.CourseRelease.objects.create(**self.header(**(raw | dict(definition=later))))
        with self.refused("edu_rel_scope"):
            models.CourseRelease.objects.create(**self.header(**raw, size=0))
        item = dict(session=self.save.session, version=self.save, retention=pin)
        with self.refused("edu_rel_item"):
            row = releases.create(**self.header(**raw))
            row.items.create(position=1, **(item | dict(retention=pins.get(target=other))))
        with self.refused("edu_rel_session"):
            row = releases.create(**self.header(**raw, size=2))
            row.items.create(position=1, **item)
            row.items.create(position=2, **item)
        with self.refused("edu_rel_item"):
            old.items.create(position=3, **item)
        with self.assertRaises(ReleaseConflict, msg="A second seal reused a stale head."):
            seal_release(**self.seal())
        with self.assertRaises(ReleaseConflict, msg="A different order reused a request."):
            seal_release(**(change | dict(versions=(self.save.reference, other.reference))))
        new_list = revise_collection(**self.common(self.empty.reference), readings=())
        second = seal_release(**self.seal(previous=first.reference, collection=new_list.reference,
                                          versions=(self.save.reference, other.reference)))
        new = releases.get(reference=second.reference)
        self.assertEqual(seal_release(**change), first, "Retry lost the original release.")
        self.assertEqual((new.number, new.predecessor_id, new.collection.reference, old.collection_id),
                         (2, old.pk, new_list.reference, self.revision.pk), "Wrong predecessor or template.")
        self.assertEqual((new.retention_id, course_pins.count(), pins.count()), (old.retention_id, 1, 2),
                         "A later seal duplicated a protection.")
        for release, order in ((old, [other.pk, self.save.pk]), (new, [self.save.pk, other.pk])):
            self.assertEqual(list(release.items.order_by("position").values_list("version_id", flat=True)),
                             order, "The stored order drifted.")
        corrected = record_session(**self.command(previous=pin.reference, target=self.save.reference))
        with self.refused("edu_rel_item"):
            row = releases.create(**self.header(**(raw | dict(number=3, predecessor=new, collection=new.collection))))
            row.items.create(position=1, **(item | dict(version=sessions.stored(corrected))))
        third = seal_release(**self.seal(previous=second.reference, collection=new_list.reference,
                                         versions=(corrected.reference, other.reference)))
        self.assertEqual(releases.get(reference=third.reference).items.get(position=1).version.reference,
                         corrected.reference, "The corrected Session did not replace the earlier one.")
        self.assertEqual(new.items.get(position=1).version_id, self.save.pk, "A past release changed.")

    def test_course_lock_orders(self):
        """U7-REL-03. A waiting Course erasure or seal sees the other transaction's committed decision."""
        head = revise_collection(**self.common(self.empty.reference), readings=())
        first, waiting = self.contended_commands(
            lambda: seal_release(**self.seal(collection=head.reference)),
            lambda: curriculum.decide(self.definition, self.actor, "ERASE"))
        with self.assertRaises(IntegrityError, msg="Erasure defeated a committed seal.") as failure:
            waiting.result(timeout=5)
        self.assertEqual(failure.exception.__cause__.diag.constraint_name, "edu_disposition_final",
                         "The wrong guard rejected the competing Course decision.")
        later = curriculum.append_definition(self.actor, self.placement, self.definition)
        _, waiting = self.contended_commands(
            lambda: curriculum.decide(later, self.actor, "ERASE"),
            lambda: seal_release(**self.seal(previous=first.reference, collection=head.reference,
                                              definition_id=later.pk)))
        with self.assertRaisesRegex(ReleaseConflict, "Course version erased"):
            waiting.result(timeout=5)
        self.assertEqual(list(models.CourseRelease.objects.filter(placement=self.placement).values_list(
            "definition_id", flat=True)), [self.definition.pk], "An erased definition reached a release.")

    def test_session_lock_orders(self):
        """U7-REL-04. A waiting Session erasure or seal cannot override a committed opposite decision."""
        erase = self.command(kind="ERASE", previous=self.save.reference, target=self.save.reference)
        head = revise_collection(**self.common(self.empty.reference), readings=())
        first, waiting = self.contended_commands(
            lambda: seal_release(**self.seal(collection=head.reference)), lambda: record_session(**erase))
        with self.assertRaisesRegex(SessionConflict, "Session has changed"):
            waiting.result(timeout=5)
        pin = models.SessionAct.objects.get(target=self.save, kind="RETAIN")
        with self.refused("ses_final"):
            record_session(**(erase | dict(previous=pin.reference)))
        key = uuid4()
        other = record_session(**self.command(session_uuid=key))
        _, waiting = self.contended_commands(
            lambda: record_session(**self.command(session_uuid=key, kind="ERASE",
                                                   previous=other.reference, target=other.reference)),
            lambda: seal_release(**self.seal(previous=first.reference, collection=head.reference,
                                              versions=(other.reference,))))
        with self.assertRaisesRegex(ReleaseConflict, "Session Version erased"):
            waiting.result(timeout=5)
        self.assertTrue(models.SessionBody.objects.filter(version=self.save).exists(), "Released words vanished.")
        self.assertEqual(models.CourseRelease.objects.filter(placement=self.placement).count(), 1,
                         "A second seal used erased words.")

    def test_foreign_bindings(self):
        """U7-REL-05. Retention alone cannot release a Course or lend its protected rows to another."""
        scope = curriculum.Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                                 self.lo.organism_id, self.owner.circle_uuid)
        second = curriculum.commands.save_course(scope=scope, course=uuid4(), request=uuid4(),
            reason="Another Course", source=curriculum.commands.Definition("Second", "Read", "Compare"))
        foreign = models.CoursePlacement.objects.get(course__course_id=second.course)
        definition = foreign.course.current_version
        key = uuid4()
        saved = sessions.stored(record_session(**self.command(placement_id=foreign.pk, session_uuid=key)))
        pin = sessions.stored(record_session(**self.command(
            kind="RETAIN", placement_id=foreign.pk, session_uuid=key, previous=saved.reference,
            target=saved.reference)))
        collection = revise_collection(**(self.common() | dict(placement_id=foreign.pk)), readings=())
        revision = models.CourseCollectionRevision.objects.get(reference=collection.reference)
        protection = curriculum.decide(definition, self.actor, "RETAIN", use_version_detail=True)
        own = curriculum.decide(self.definition, self.actor, "RETAIN")
        self.assertFalse(models.CourseRelease.objects.filter(placement__in=(self.placement, foreign)).exists(),
                         "Retention alone issued a release.")
        for values in (dict(versions=(saved.reference,)), dict(collection=collection.reference),
                       dict(definition_id=definition.pk)):
            with self.assertRaises(ReleaseConflict, msg="A seal crossed the Course boundary."):
                seal_release(**self.seal(**values))
        with self.refused("edu_rel_definition"):
            models.CourseRelease.objects.create(**self.header(
                definition=definition, retention=protection, collection=self.revision))
        with self.refused("edu_rel_scope"):
            models.CourseRelease.objects.create(**self.header(
                definition=self.definition, retention=own, collection=revision))
        with self.refused("edu_rel_item"):
            release = models.CourseRelease.objects.create(**self.header(
                definition=self.definition, retention=own, collection=self.revision))
            release.items.create(position=1, session=saved.session, version=saved, retention=pin)
        reading = reads._publish(publishing._args(self.lo, self.actor))
        with self.refused("edu_col_scope"):
            row = models.CourseCollectionRevision.objects.create(**self.header(
                number=2, predecessor=self.revision))
            row.items.create(position=1, document_id=reading.document_key, level="REQUIRED", session=saved.session)
        receipt = seal_release(**self.seal())
        self.assertEqual(models.CourseRelease.objects.get(reference=receipt.reference).retention_id, own.pk,
                         "The first valid seal did not reuse its own protection.")

    def test_latest_collection(self):
        """U7-REL-06. A waiting seal and a direct insert must both use the latest Collection."""
        original = self.seal()
        first = seal_release(**original)
        old = models.CourseRelease.objects.get(reference=first.reference)
        stale = self.seal(previous=first.reference)
        head, waiting = self.contended_commands(
            lambda: revise_collection(**self.common(self.empty.reference), readings=()),
            lambda: seal_release(**stale))
        with self.assertRaisesRegex(ReleaseConflict, "latest Collection"):
            waiting.result(timeout=5)
        with self.refused("edu_rel_latest"):
            row = models.CourseRelease.objects.create(**self.header(
                number=2, predecessor=old, definition=self.definition,
                retention=old.retention, collection=self.revision))
            item = old.items.get()
            row.items.create(position=1, session=item.session, version=item.version, retention=item.retention)
        self.assertEqual(seal_release(**original), first, "Reading an existing receipt issued a new release.")
        current = seal_release(**self.seal(previous=first.reference, collection=head.reference))
        self.assertEqual(models.CourseRelease.objects.get(reference=current.reference).collection.reference,
                         head.reference, "The new seal lost the latest Collection.")
        old.refresh_from_db()
        self.assertEqual(old.collection_id, self.revision.pk, "A later list changed an earlier release.")

    def test_removed_placement(self):
        """U7-REL-07. Whole Course removal bars both kinds of direct header insert."""
        sessions.SessionTests.remove(self)
        with self.refused("edu_bundle_placement"):
            models.CourseCollectionRevision.objects.create(**self.header(
                number=2, predecessor=self.revision, size=0))
        erased = models.CourseVersionDisposition.objects.get(version=self.definition, kind="ERASE")
        with self.refused("edu_bundle_placement"):
            models.CourseRelease.objects.create(**self.header(
                definition=self.definition, retention=erased, collection=self.revision))

    test_latest_collection.ISOLATION_FULL_CAPTURE = True
    test_course_lock_orders.ISOLATION_FULL_CAPTURE = True
    test_session_lock_orders.ISOLATION_FULL_CAPTURE = True

    def test_usage_reuse(self):
        """U7-USE-01. Release reuse and a Library link never multiply the original UTF-8 sources."""
        key = self.placement.course.course_id
        initial = organisation_usage(self.lo)
        source = "Study" + "A draft" + "Identify a source" + "Draft audience"
        size = len(source.encode()) + self.save.source_bytes
        self.assertEqual(initial["course_bytes"][key]["value"], size, "Count definition and Session once.")
        doc = reads._publish(publishing._args(self.lo, self.actor))
        bodies = models.LibraryDocumentVersion.objects.filter(document__organisation=self.lo)
        expected = sum(len(v.version.content.encode()) for v in bodies.select_related("version"))
        self.assertGreater(expected, 0, "A stored Library body is required.")
        first = seal_release(**self.seal())
        reading = Reading(doc.document_key, "REQUIRED")
        revision = revise_collection(**self.common(self.empty.reference), readings=(reading,))
        seal_release(**self.seal(previous=first.reference, collection=revision.reference))
        now = organisation_usage(self.lo)
        self.assertEqual(now["library_bytes"]["value"], expected, "Count Library versions once.")
        self.assertEqual(now["education_bytes"]["value"], size, "A retained source was lost or counted twice.")
        newer = SessionSource("É", "Aim", "💡", "First", "Notes", "Sources", "none")
        record_session(**self.command(session_uuid=uuid4(), source=newer))
        self.assertEqual(organisation_usage(self.lo)["education_bytes"]["value"],
                         size + len("ÉAim💡FirstNotesSourcesnone".encode()), "Count UTF-8 bytes, not characters.")

    def test_usage_scope(self):
        """U7-USE-02. Count every Circle, exclude other organisations and leave root unlimited."""
        root = root_genesis.execute(root_genesis_support.command())
        before = organisation_usage(root)
        for name in ("curricula", "courses", "education_bytes", "library_bytes"):
            self.assertEqual((before[name]["level"], before[name]["status"]), (None, "unlimited"),
                             "Root must have no quota.")
        second = curriculum.circle(self.lo, self.actor)
        curriculum.placed_course(self.lo, self.actor, second, free=False)
        usage = organisation_usage(self.lo)
        self.assertEqual(usage["curricula"], {"value": 2, "level": 1, "status": "above"},
                         "Both Circles must count towards the same allowance.")
        self.assertEqual(usage["courses"]["value"], 2, "Count both placements.")
        self.assertEqual(set(usage), {"courses", "curricula", "course_bytes", "education_bytes", "library_bytes"},
                         "Unit 8 counts must remain absent.")
        self.assertEqual(organisation_usage(root), before, "Another organisation changed root usage.")

    def test_usage_root_course(self):
        """U7-USE-05. A real root Course has measured bytes but no level or limit."""
        root = root_genesis.execute(root_genesis_support.command())
        owner = models.Circle.objects.filter(parent_organism=root).order_by("pk").first()
        if owner is None:
            owner = curriculum.circle(root, root.founder_identity)
        place, definition = curriculum.placed_course(root, root.founder_identity, owner, free=False)
        size = sum(len(value.encode()) for value in (definition.course_name, definition.course_description,
                                                     definition.course_learning_objectives, definition.detail.audience))
        self.assertGreater(size, 0, "A stored definition is required.")
        self.assertEqual(organisation_usage(root)["course_bytes"][place.course.course_id],
                         {"value": size, "level": None, "status": "unlimited"},
                         "Root Course usage lost its bytes or acquired a quota.")

    def test_usage_one_erasure(self):
        """U7-USE-06. Erasing one Session Version frees exactly its bytes and keeps the sibling and definition."""
        sibling = sessions.stored(record_session(**self.command(
            previous=self.save.reference, target=self.save.reference,
            source=SessionSource("É", "Aim", "💡", "First", "Notes", "Sources", "none"))))
        key = self.placement.course.course_id
        before = organisation_usage(self.lo)
        record_session(**self.command(kind="ERASE", previous=sibling.reference, target=self.save.reference))
        after = organisation_usage(self.lo)
        live = len("StudyA draftIdentify a sourceDraft audience".encode()) + sibling.source_bytes
        for old, new in ((before["course_bytes"][key], after["course_bytes"][key]),
                         (before["education_bytes"], after["education_bytes"])):
            self.assertEqual(old["value"] - new["value"], self.save.source_bytes,
                             "Erasure freed the wrong number of bytes.")
            self.assertEqual(new["value"], live, "The sibling or definition stopped counting.")

    test_usage_root_course.ISOLATION_FULL_CAPTURE = True
    test_usage_one_erasure.ISOLATION_FULL_CAPTURE = True
    test_usage_reuse.ISOLATION_FULL_CAPTURE = True
    test_usage_scope.ISOLATION_FULL_CAPTURE = True
