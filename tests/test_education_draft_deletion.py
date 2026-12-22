"""Exercise exact draft confirmation, erasure, release exclusion and actor lock compatibility."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services.education_usage import organisation_usage
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_course_read_service import EducationCourseReadService
from src.intevia.services.education_course_service import EducationCourseNotFound
from src.intevia.services import education_draft_deletion as deletion
from src.intevia.services.education_draft_deletion import Deletion, confirm_deletion, prepare_deletion
from src.intevia.services.education_releases import ReleaseConflict, revise_collection, seal_release
from src.intevia.services.education_sessions import SessionSource, record_session
from tests import s015_0021_support as support
from tests import test_education_circle_authority as authority
from tests import test_education_curriculum as curriculum


class DraftDeletionTests(TransactionTestCase):
    save = authority.CircleAuthorityTests.save
    sibling = authority.CircleAuthorityTests.sibling
    leave = authority.CircleAuthorityTests.leave
    contended_commands = authority.CircleAuthorityTests.contended_commands

    def setUp(self):
        authority.CircleAuthorityTests.setUp(self)
        self.first = commands.save_course(**self.save())
        self.placement = models.CoursePlacement.objects.get(course__course_id=self.first.course)
        self.one = self.placement.course.current_version
        self.reader = EducationCourseReadService(clock=support.database_now)
        self.lookup = dict(credential=self.actor.credential, course_id=self.first.course)

    def intent(self, tip, version, **changes):
        target = Deletion(self.first.curriculum, self.first.revision, self.first.course, tip, version,
                          uuid4(), "Discard the draft")
        return replace(target, **changes)

    def prepared(self, target):
        return dict(scope=self.scope, target=target, confirmation=prepare_deletion(scope=self.scope, target=target),
                    confirmed=True, csrf_checked=True)

    def append(self, token, title):
        return commands.append_definition(scope=self.scope, course=self.first.course, expected=token,
                                          request=uuid4(), source=replace(self.source, title=title),
                                          reason="Clarify the text")

    def test_confirmation(self):
        """U7-DEL-01. Viewing, cancellation, substitution and lost authority leave the draft intact."""
        target = self.intent(self.first.version, None)
        action = self.prepared(target)
        with self.assertRaises(CourseRefused, msg="The sibling prepared a deletion."):
            prepare_deletion(scope=self.sibling(), target=target)
        for change in (dict(confirmed=False), dict(confirmed=None), dict(csrf_checked=False),
                       dict(confirmation=""), dict(target=replace(target, course=uuid4())),
                       dict(target=replace(target, version=self.first.version)),
                       dict(target=replace(target, revision="different")),
                       dict(target=replace(target, expected_tip="different"))):
            with self.assertRaises(CourseRefused, msg="An unconfirmed change deleted the Course."):
                confirm_deletion(**(action | change))
        self.append(self.first.version, "Updated")
        with self.assertRaisesRegex(CourseRefused, "draft has changed"):
            confirm_deletion(**action)
        fresh = self.prepared(self.intent(self.reader.get_current_course(**self.lookup).lineage_reference, None))
        self.leave()
        with self.assertRaises(CourseRefused, msg="The original author deleted after leaving."):
            confirm_deletion(**fresh)
        self.assertFalse(models.CourseRemoval.objects.filter(placement=self.placement).exists(),
                         "A read or refusal removed the Course.")
        self.assertEqual(self.placement.details.count(), 2, "A refusal erased a definition.")

    def test_whole_draft(self):
        """U7-DEL-02. A whole removal compacts one order atomically and retries even after a further save."""
        first = self.first
        second = commands.save_course(**self.save())
        stale = self.prepared(self.intent(first.version, None, revision=second.revision))
        third = commands.save_course(**self.save())
        with self.assertRaisesRegex(CourseRefused, "draft has changed"):
            confirm_deletion(**stale)
        target = Deletion(first.curriculum, third.revision, second.course, second.version, None, uuid4(), "Withdraw")
        action = self.prepared(target)
        other = self.prepared(self.intent(first.version, None, request=target.request, revision=third.revision))
        place = models.CoursePlacement.objects.get(course__course_id=second.course)
        insert = models.CourseRemoval.objects.create

        def fail_after_erasure(**fields):
            insert(**fields)
            self.assertFalse(place.details.exists(), "The detail survived removal.")
            raise RuntimeError("Interrupted after erasure")

        with patch.object(models.CourseRemoval.objects, "create", side_effect=fail_after_erasure):
            with self.assertRaisesRegex(RuntimeError, "Interrupted after erasure"):
                confirm_deletion(**action)
        self.assertEqual(place.details.count(), 1, "A rolled-back removal lost its detail.")
        self.assertEqual(place.course.current_version.course_name, self.source.title, "Rollback lost source text.")
        self.assertEqual(place.introduced_in.curriculum.versions.count(), 3, "Rollback changed the order.")
        receipt = confirm_deletion(**action)
        removal = models.CourseRemoval.objects.get(placement=place)
        row = removal.revision
        self.assertEqual((row.lineage_reference, row.owner_id, row.course_count),
                         (receipt.reference, self.owner.pk, 2), "The removal lost the anchor or owner.")
        self.assertEqual(list(row.entries.order_by("position").values_list("position", "placement__course__course_id")),
                         [(1, first.course), (2, third.course)], "The remaining order was not compacted.")
        self.assertEqual(row.predecessor.entries.get(position=2).placement_id, place.pk, "Old order rewritten.")
        self.assertFalse(place.details.exists(), "Deleted detail survived.")
        self.assertEqual(models.CourseVersion.objects.get(course=place.course).course_name, "", "Deleted title survived.")
        self.assertEqual(commands.editing_state(scope=self.scope, course=second.course), (None, None),
                         "A historical entry projected a removed title.")
        with self.assertRaisesRegex(CourseRefused, r"^This request already records a different change\.$"):
            confirm_deletion(**other)
        # A matching prior lookup still needs the removal of the exact placement.
        with patch.object(deletion, "_curriculum_prior", return_value=row):
            with self.assertRaisesRegex(CourseRefused, r"^This request already records a different change\.$"):
                confirm_deletion(**other)
        self.assertEqual(commands.save_course(**self.save()).curriculum, first.curriculum, "The slot was recycled.")
        self.assertEqual(confirm_deletion(**action), receipt, "Retry created another order.")
        self.assertEqual(models.CourseRemoval.objects.filter(placement=place).count(), 1, "Duplicate removal.")
        self.leave()
        with self.assertRaises(CourseRefused, msg="A former member retrieved the deletion receipt."):
            confirm_deletion(**action)

    def release_args(self):
        common = dict(placement_id=self.placement.pk, actor_id=self.actor.pk, enterer_id=self.actor.pk,
                      authority="fixture", reason="Teach", clock=support.database_now, previous=None)
        session = record_session(**common, session_uuid=uuid4(), request=uuid4(), kind="SAVE",
                                 authors=(self.actor.pk,), source=SessionSource("A", "B", "C", "D", "", "", "none"))
        collection = revise_collection(**common, request=uuid4(), readings=())
        return dict(common, request=uuid4(), definition_id=self.one.pk, collection=collection.reference,
                    versions=(session.reference,))

    def test_versions(self):
        """U7-DEL-03. Mixed history keeps released bytes and appends beyond an erased terminal receipt."""
        seal_release(**self.release_args())
        change = dict(scope=self.scope, course=self.first.course, expected=self.first.version,
                      request=uuid4(), source=replace(self.source, title="Middle"), reason="Earlier draft")
        two = commands.append_definition(**change)
        three = self.append(two.version, "Last")
        for version in (self.first.version, None):
            with self.assertRaises(CourseRefused, msg="A later draft unlocked released material."):
                self.prepared(self.intent(three.version, version))
        conflict = self.prepared(self.intent(three.version, two.version, request=change["request"]))
        with self.assertRaisesRegex(CourseRefused, r"^This request already records a Course change\.$"):
            confirm_deletion(**conflict)
        middle = self.prepared(self.intent(three.version, two.version))
        changed = self.prepared(self.intent(three.version, three.version, request=middle["target"].request))
        receipt = confirm_deletion(**middle)
        with self.assertRaisesRegex(CourseRefused, r"^This request already records a different deletion\.$"):
            confirm_deletion(**changed)
        self.assertEqual(commands.append_definition(**change), two, "A replay changed the original save receipt.")
        with self.assertRaises(EducationCourseNotFound, msg="An erased middle version returned."):
            self.reader.get_course_version(**self.lookup, version_number=2)
        self.assertEqual(self.reader.get_current_course(**self.lookup).version_number, 3, "The live tip moved.")
        terminal = self.prepared(self.intent(three.version, three.version))
        confirm_deletion(**terminal)
        self.assertEqual(confirm_deletion(**middle), receipt, "A later deletion invalidated the original receipt.")
        token, visible = commands.editing_state(scope=self.scope, course=self.first.course)
        self.assertEqual((visible.version_number, visible.course_name), (1, self.source.title),
                         "The editor projected erased material.")
        for stale in (visible.lineage_reference, three.version):
            with self.assertRaises(CourseRefused, msg="A stale tip advanced the chain."):
                self.append(stale, "Stale")
        four = self.append(token, "Resume")
        row = models.CourseVersion.objects.get(lineage_reference=four.version)
        self.assertEqual((row.version_number, row.predecessor.lineage_reference), (4, three.version),
                         "The append reused a position or bypassed the receipt.")
        self.assertEqual(list(self.placement.details.order_by("version__version_number").values_list(
            "version__version_number", flat=True)), [1, 4], "Erased detail returned or retained detail vanished.")
        self.assertEqual([v.version_number for v in self.reader.get_course_lineage(**self.lookup).versions],
                         [1, 4], "Reader restored erased content.")
        self.assertEqual(models.CourseVersion.objects.get(pk=self.one.pk).course_description,
                         self.source.description, "The released text changed.")

    def test_competing_seal(self):
        """U7-DEL-04. The waiting command sees retention or erasure in both Course lock orders."""
        args = self.release_args()
        action = self.prepared(self.intent(self.first.version, self.first.version))
        first, waiting = self.contended_commands(lambda: seal_release(**args), lambda: confirm_deletion(**action))
        with self.assertRaisesRegex(CourseRefused, "already been kept"):
            waiting.result(timeout=5)
        two = self.append(self.first.version, "Next")
        draft = models.CourseVersion.objects.get(lineage_reference=two.version)
        action = self.prepared(self.intent(two.version, two.version))
        second = dict(args, request=uuid4(), previous=first.reference, definition_id=draft.pk)
        _, waiting = self.contended_commands(lambda: confirm_deletion(**action), lambda: seal_release(**second))
        with self.assertRaisesRegex(ReleaseConflict, "Course version erased"):
            waiting.result(timeout=5)
        self.assertEqual(list(models.CourseRelease.objects.filter(placement=self.placement).values_list(
            "definition_id", flat=True)), [self.one.pk], "The losing seal left a Release.")

    def test_actor_locks(self):
        """U7-DEL-05. Referencing either actor row remains possible while S014 holds it."""
        def compatible():
            try:
                with transaction.atomic(), connection.cursor() as cur:
                    for row in (self.actor, self.actor.credential):
                        table = connection.ops.quote_name(row._meta.db_table)
                        cur.execute(f"SELECT id FROM {table} WHERE id=%s FOR KEY SHARE NOWAIT", [row.pk])
                        self.assertEqual(cur.fetchone(), (row.pk,), "Actor row missing.")
                        with self.assertRaises(OperationalError, msg="The actor row was not locked.") as failure:
                            with transaction.atomic():
                                cur.execute(f"SELECT id FROM {table} WHERE id=%s FOR SHARE NOWAIT", [row.pk])
                        self.assertEqual(failure.exception.__cause__.sqlstate, "55P03",
                                         "The competing share failed for a different reason.")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                self.reader.get_current_course(**self.lookup)
                pool.submit(compatible).result(timeout=6)
            with transaction.atomic():
                curriculum.append_definition(self.actor, self.placement, self.one)
                pool.submit(compatible).result(timeout=6)

    test_competing_seal.ISOLATION_FULL_CAPTURE = True
    test_actor_locks.ISOLATION_FULL_CAPTURE = True

    def test_usage_deletion(self):
        """U7-USE-03. Erasing a whole draft frees all its stored definition versions."""
        second = self.append(self.first.version, "Revised")
        size = len("A descriptionCheck a decisionAdults".encode())
        self.assertEqual(organisation_usage(self.lo)["education_bytes"]["value"],
                         2 * size + len("FirstRevised"), "Both stored definitions must count.")
        confirm_deletion(**self.prepared(self.intent(second.version, None)))
        current = organisation_usage(self.lo)
        self.assertEqual((current["education_bytes"]["value"], current["course_bytes"]), (0, {}),
                         "Deleted definitions must free their bytes.")

    def test_usage_no_gate(self):
        """U7-USE-04. Both the third and fourth Course allow another governed save."""
        for expected in range(2, 6):
            commands.save_course(**self.save())
            measure = organisation_usage(self.lo)["courses"]
            self.assertEqual((measure["value"], measure["status"]),
                             (expected, "within" if expected <= 3 else "above"),
                             "Usage must report the boundary without enforcing it.")

    test_usage_deletion.ISOLATION_FULL_CAPTURE = True
    test_usage_no_gate.ISOLATION_FULL_CAPTURE = True
