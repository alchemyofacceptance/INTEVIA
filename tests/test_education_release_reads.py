"""Witness exact committed Releases and reader-specific disclosure of documents and linked sources."""

from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from core import models
from src.intevia.services import education_release_reads as reader
from src.intevia.services import education_session_commands as governed
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_sessions import record_session
from src.intevia.services.library_document_reads import admitted_document_links
from tests import s015_0021_support as support
from tests import test_education_reading_list as lists
from tests import test_education_releases as releases
from tests import test_education_sessions as sessions
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads


def link(key):
    return "[Private heading](" + reverse("library_document", kwargs={"document_key": key}) + ")"


class ReleaseReadTests(TransactionTestCase):
    command = releases.ReleaseTests.command
    common = releases.ReleaseTests.common
    seal = releases.ReleaseTests.seal
    header = releases.ReleaseTests.header
    refused = releases.ReleaseTests.refused
    history_refused = releases.ReleaseTests.history_refused

    def setUp(self):
        releases.ReleaseTests.setUp(self)
        self.lookup = dict(credential=self.actor.credential, course=self.placement.course.course_id)

    def test_committed_only(self):
        """U7-READ-01. Neither a partial header nor a complete seal in the writer transaction is readable."""
        def pending(reference, *, top_level):
            rows = models.CourseRelease.objects.filter(reference=reference)
            self.assertTrue(rows.exists(), "The writer must see its own row before filtering.")
            with connection.cursor() as cursor:
                cursor.execute(f"""
                    SELECT xmin::text::bigint = mod(pg_current_xact_id_if_assigned()::text::numeric, 4294967296)
                    FROM {rows.model._meta.db_table} WHERE reference = %s
                """, [reference])
                self.assertEqual(cursor.fetchone(), (top_level,), "Unexpected inserting transaction depth.")
            self.assertFalse(reader._committed(rows).exists(), "An in-progress header passed the filter.")
            with self.assertLogs(reader.__name__, level="WARNING") as log:
                self.assertIsNone(reader.read_release(**self.lookup, release=reference),
                                  "The writer disclosed a pending Release.")
            self.assertEqual([r.getMessage() for r in log.records], ["Course read refused. not found"],
                             "A database error or another refusal masked the pending row.")

        with self.refused("edu_rel_complete"):
            from tests import test_education_curriculum as curriculum

            pin = curriculum.decide(self.definition, self.actor, "RETAIN")
            record_session(**self.command(kind="RETAIN", previous=self.save.reference, target=self.save.reference))
            row = models.CourseRelease.objects.create(**self.header(
                definition=self.definition, retention=pin, collection=self.revision))
            pending(row.reference, top_level=True)
        with transaction.atomic():
            ref = seal_release(**self.seal()).reference
            pending(ref, top_level=False)
        self.assertIsNotNone(reader.read_release(**self.lookup, release=ref), "Commit did not expose the Release.")

        start = self.placement.introduced_in
        with transaction.atomic():
            move = curriculum.revision(start.curriculum, self.owner, self.actor, 1, start)
            curriculum.entry(move, self.placement)
            with self.assertLogs(reader.__name__, level="WARNING") as log:
                self.assertIsNone(reader.read_release(**self.lookup, release=ref),
                                  "The pending Curriculum or its old owner authorised this read.")
            self.assertEqual([r.getMessage() for r in log.records], ["Course read refused. not authorised"],
                             "The pending Curriculum must fail the authority check.")
        self.assertIsNotNone(reader.read_release(**self.lookup, release=ref), "The committed head was ignored.")

    def test_exact_membership(self):
        """U7-READ-02. Only the named live SAVE appears, even after a correction, erasure and direct tampering."""
        ref = seal_release(**self.seal()).reference
        lookup = dict(self.lookup, release=ref)
        row = models.CourseRelease.objects.get(reference=ref)
        edge = row.items.get()
        later = record_session(**self.command(previous=edge.retention.reference, target=self.save.reference,
                                             source=replace(self.words, title="Unreleased")))
        with self.history_refused():
            row.items.update(version_id=sessions.stored(later).pk)
        with self.history_refused():
            row.items.all().delete()
        self.assertIsNone(reader.read_session(**lookup, version=later.reference), "An unnamed draft escaped.")
        record_session(**self.command(kind="ERASE", previous=later.reference, target=later.reference))
        for key in (later.reference, edge.retention.reference, uuid4()):
            self.assertIsNone(reader.read_session(**lookup, version=key), "An unavailable version escaped.")
        exact = reader.read_session(**lookup, version=self.save.reference)
        self.assertIsNotNone(exact, "The sealed SAVE disappeared.")
        self.assertEqual((exact["grammar"], exact["text"]["teaching_text"], exact["version"]),
                         (self.save.grammar, self.words.teaching_text, self.save.reference), "Wrong stored lesson.")
        self.assertIsNone(reader.read_release(**dict(lookup, course=uuid4())), "A wrong Course resolved.")
        self.assertIsNone(reader.read_release(**dict(lookup, release=uuid4())), "A missing Release resolved.")

    def test_incomplete_projection(self):
        """U7-READ-03. Reject incomplete and substituted projections even where immutable storage prevents them."""
        ref = seal_release(**self.seal()).reference
        lookup = dict(self.lookup, release=ref)
        original = reader._ordered

        def corrupt(row, entries):
            result = original(row, entries)
            if isinstance(row, models.CourseRelease):
                damage(result[0])
            return result

        for damage in (lambda edge: setattr(edge.version, "body", None),
                       lambda edge: setattr(edge.version, "reference", uuid4()),
                       lambda edge: setattr(edge.version, "grammar", "unknown"),
                       lambda edge: setattr(edge.retention, "kind", "ERASE")):
            with patch.object(reader, "_ordered", side_effect=corrupt):
                self.assertIsNone(reader.read_release(**lookup), "Corrupt composition returned content.")
        self.assertIsNotNone(reader.read_release(**lookup), "The control Release was unavailable.")

    def test_private_source(self):
        """U7-READ-04. A stored foreign reading and its source link disclose no identifier or label."""
        other, owner = fixtures.ordinary_birth()
        private = reads._publish(publishing._args(other, owner)).document_key
        visible = reads._publish(publishing._args(self.lo, self.actor)).document_key
        revision = revise_collection(**self.common(self.empty.reference), readings=(
            Reading(private, "REQUIRED"), Reading(visible, "RECOMMENDED")))
        source = replace(self.words, source_references=link(private), materials=link(uuid4()))
        saved = record_session(**self.command(session_uuid=uuid4(), source=source))
        historical = self.seal(collection=revision.reference, versions=(saved.reference,))
        with self.assertRaises(CourseRefused, msg="Direct sealing admitted a private foreign reading."):
            seal_release(**historical)
        # Seed the historical composition only. The real reader must still filter it.
        with patch.object(governed, "_check_readings"):
            ref = seal_release(**historical).reference
        lookup = dict(self.lookup, release=ref)
        result = reader.read_release(**lookup)
        self.assertIsNotNone(result, "A private reading hid the whole Course.")
        items = reader.read_collection(**lookup)
        self.assertEqual(items, result["readings"], "The list and Release disagree.")
        self.assertEqual([x["document"] for x in items], [visible], "The foreign reading escaped.")
        words = reader.read_session(**lookup, version=saved.reference)["text"]
        self.assertEqual((words["source_references"], words["materials"]),
                         ("Document unavailable",) * 2, "Private and absent sources differ.")
        self.assertNotIn(str(private), repr(result), "The document identifier escaped.")
        self.assertNotIn("Private heading", repr(result), "The private link label escaped.")
        with patch.object(reader, "admitted_document_links", side_effect=lambda targets, **kw: targets):
            self.assertEqual(reader.read_release(**lookup), result,
                             "Unrestricted Library admission bypassed the organisation and platform limit.")


class AudienceTests(TransactionTestCase):
    save = lists.ReadingListTests.save
    draft = lists.ReadingListTests.draft
    args = lists.ReadingListTests.args
    proposal = lists.ReadingListTests.proposal
    confirm = lists.ReadingListTests.confirm
    change = lists.ReadingListTests.change
    colleague = lists.ReadingListTests.colleague
    sibling = lists.ReadingListTests.sibling

    def test_circle_publication(self):
        """U7-READ-05. Isolate the Library gate during probation, then restore access to the same sealed sources."""
        lists.ReadingListTests.setUp(self)
        peer = self.colleague()
        sibling = models.Circle.objects.get(circle_uuid=self.sibling().circle)
        local = reads._publish(publishing._args(self.lo, self.actor), circle_id=sibling.pk).document_key
        general = reads._publish(publishing._args(self.lo, self.actor)).document_key
        change = self.change(Reading(local, "REQUIRED"), Reading(general, "RECOMMENDED"))
        revision = governed.save_reading_list(**change)
        self.heads = replace(self.heads, collection=revision.reference)
        args = self.args()
        args["source"] = replace(args["source"], source_references=link(local))
        version = governed.save_session(**args)
        proposal = self.proposal(governed.Selection(version.reference, version.reference))
        seal = self.confirm(proposal, governed.prepare_release(**proposal))
        lookup = dict(course=self.first.course, release=seal.reference, credential=peer.credential)
        before = reader.read_release(**lookup)
        self.assertIsNotNone(before, "A current participant could not read the Release.")
        self.assertEqual([item["document"] for item in before["readings"]], [local, general],
                         "The admitted publication was missing.")
        self.assertEqual(before["sessions"][0]["text"]["source_references"], link(local),
                         "The admitted source was suppressed.")
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity__identity_id=peer.identity)
        tip = models.OrganismMembershipTransition.objects.filter(membership=member).latest("sequence")
        with transaction.atomic(), connection.cursor() as cursor:
            at = support.database_now()
            support.append_event(cursor, "core_organismmembershiptransition", member.pk, tip.sequence + 1,
                                 "TRANSITION", tip.resulting_state, "PROBATIONARY", self.actor.pk,
                                 self.lo.founding_authority_basis_id, uuid4().hex, pred_id=tip.pk,
                                 eff=at, occ=at, rec=at, extra={"reason_class": "TEST_FIXTURE"})
            support.refresh(cursor, "core_organismmembership", member.pk, at)
            self.assertEqual(admitted_document_links({(local, None), (general, None)}, credential=peer.credential),
                             {(general, None)}, "The fixture did not isolate the Circle publication.")
            edit = dict(self.change(Reading(local, "REQUIRED")), scope=peer)
            with self.assertRaises(CourseRefused, msg="The probationary editor wrote a list."):
                governed.save_reading_list(**edit)
            self.assertIsNone(reader.read_release(**lookup), "The default Course gate admitted probation.")
            # Isolate the later Library decision. Both real Course gates already refused above.
            with patch.object(governed, "qualify", return_value="isolated"):
                with self.assertRaisesRegex(CourseRefused, "Document unavailable"):
                    governed.save_reading_list(**edit)
            with patch.object(reader, "_audience", return_value=None):
                blocked = reader.read_release(**lookup)
                self.assertIsNotNone(blocked, "The Library decision hid the entire projection.")
                self.assertEqual([r["document"] for r in reader.read_collection(**lookup)], [general],
                                 "The excluded Circle publication was shown.")
                self.assertNotIn(str(local), repr(blocked), "The excluded source identifier escaped.")
                self.assertNotIn("Private heading", repr(blocked), "The excluded source label escaped.")
            transaction.set_rollback(True)
        self.assertEqual(reader.read_release(**lookup), before, "Restored access did not restore the same sources.")
        self.assertEqual(models.CourseCollectionRevision.objects.filter(placement=self.placement).count(), 1,
                         "The refused editor wrote a revision.")

    test_circle_publication.ISOLATION_FULL_CAPTURE = True
