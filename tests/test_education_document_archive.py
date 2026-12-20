"""Witness the shared Library archive decision across releases, classes and enrolments."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from core import models
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase
from src.intevia.services import personal_library as personal
from src.intevia.services.education_releases import Reading, revise_collection
from src.intevia.services.library_service import InvalidLibraryTransition
from tests import s015_0021_support as support
from tests import test_education_delivery_data as delivery
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_personal_library_records import request_for

_CLASS = (
    "This document cannot be archived yet. It is on the reading list of a class of {course}. "
    "The class's Educator can remove it from the list."
)
_LEARNER = (
    "This document cannot be archived yet. A learner enrolled on {course} has it on their reading list. "
    "It can be archived when their enrolment ends."
)
_CURRENT = (
    "This document cannot be archived yet. It is on the reading list of {course}. "
    "Remove it from the Course's reading list and issue a new release first."
)
_OLDER = (
    "This document cannot be archived yet. A class or learner is still on release 2 of {course}, which lists it."
)


class DocumentArchiveFixture:
    command = delivery.DeliveryDataTests.command

    refused = delivery.DeliveryDataTests.refused

    common = delivery.DeliveryDataTests.common

    seal = delivery.DeliveryDataTests.seal

    membership = delivery.DeliveryDataTests.membership

    issue = delivery.DeliveryDataTests.issue

    act = delivery.DeliveryDataTests.act

    schedule = delivery.DeliveryDataTests.schedule

    appoint = delivery.DeliveryDataTests.appoint

    revision_for = delivery.DeliveryDataTests.revision_for

    accept = delivery.DeliveryDataTests.accept

    def setUp(self):
        delivery.DeliveryDataTests.setUp(self)
        self.doc = reads._publish(publishing._args(self.lo, self.actor))
        self.resource = models.LibraryDocument.objects.get(document_key=self.doc.document_key).resource
        self.library = publishing._generic(self.actor)

    def transition(self, command):
        return self.library.transition_resource(
            identity=self.actor.credential,
            resource_id=self.resource.resource_id,
            command=command,
            evidence_reference="fixture:archive:" + uuid4().hex,
        )

    def blocked(self, template):
        prior = self.resource.transitions.count()
        title = self.release.definition.course_name
        deprecated = template.replace("archived", "deprecated").format(course=title)
        with self.assertRaises(InvalidLibraryTransition, msg="The service deprecated a document in use.") as exc:
            self.transition("deprecate_library_resource")
        self.assertEqual(str(exc.exception), deprecated, "The service must identify the use and the Course.")
        for target, command, message in (
            ("deprecated", "deprecate_library_resource", deprecated),
            ("archived", "archive_library_resource", template.format(course=title)),
        ):
            for route in ("state", "transition"):
                with self.subTest(target=target, route=route):
                    self.blocked_write(target, command, message, route)
        self.resource.refresh_from_db()
        self.assertEqual(
            (self.resource.state, self.resource.archived_at, self.resource.transitions.count()),
            ("published", None, prior),
            "Refusal must leave the publication and its history intact.",
        )

    def blocked_write(self, target, command, message, route):
        with (
            self.assertRaises(IntegrityError, msg="Storage retired a document in use.") as refused,
            transaction.atomic(),
        ):
            at = support.database_now()
            if route == "state":
                models.LibraryResource.objects.filter(pk=self.resource.pk).update(
                    state=target, archived_at=at if target == "archived" else None
                )
            else:
                models.LibraryResourceTransition.objects.create(
                    resource=self.resource,
                    version=self.resource.current_version,
                    from_state="published" if target == "deprecated" else "deprecated",
                    to_state=target,
                    command=command,
                    actor=self.actor,
                    authority_reference="fixture:archive",
                    occurred_at=at,
                    previous_transition=self.resource.transitions.order_by("occurred_at", "pk").last(),
                    lineage_reference="fixture:" + uuid4().hex,
                )
        cause = refused.exception.__cause__
        self.assertEqual(
            (cause.sqlstate, cause.diag.constraint_name, cause.diag.message_primary),
            ("23514", "education_document_in_use", message),
            "The named storage guard must explain the exact retirement refusal.",
        )

    def retire(self):
        step = self.transition("deprecate_library_resource")
        self.assertEqual(step.to_state, "deprecated", "The last use ended but deprecation failed.")
        step = self.transition("archive_library_resource")
        self.resource.refresh_from_db()
        self.assertEqual(
            (self.resource.state, self.resource.archived_at, step.to_state),
            ("archived", step.occurred_at, "archived"),
            "The last use ended but the archive did not commit.",
        )

    def release_with(self, readings):
        saved = revise_collection(**self.common(self.release.collection.reference), readings=readings)
        self.release = self.issue(saved.reference, self.release.reference)

    def put_item(self, revision):
        models.DeliveryReadingItem.objects.create(
            revision=revision, position=1, document_id=self.doc.document_key, publication_number=1, level="REQUIRED"
        )

    def assign(self, ends_at=None):
        with transaction.atomic():
            course = self.schedule("EDUCATOR_LED", ends_at=ends_at)
            self.appoint(course)
            root = self.revision_for(course)
            head = self.revision_for(course, predecessor=root, size=1)
            self.put_item(head)
        return head

    def withdraw(self, taking):
        models.CourseEnrolment.objects.filter(pk=taking.pk).update(
            ended_at=support.database_now(),
            end_kind="WITHDRAWN",
            end_actor=self.actor,
            end_authority="learner",
            end_request=uuid4(),
            end_fingerprint="b" * 64,
        )

    def rejected_seal(self, draft, sentence):
        reached_commit = False
        with (
            self.assertRaises(IntegrityError, msg="A retired reading reached a new release.") as refused,
            transaction.atomic(),
        ):
            # Exercise the independent database refusal beyond the earlier Library check.
            with patch("src.intevia.services.education_session_commands._check_readings"):
                self.issue(draft.reference, self.release.reference)
            reached_commit = True
        self.assertTrue(reached_commit, "The seal must reach the deferred check at commit.")
        cause = refused.exception.__cause__
        self.assertEqual(
            (cause.sqlstate, cause.diag.constraint_name, cause.diag.message_primary),
            ("23514", "education_archived_reading", sentence),
            "The release guard must identify the exact retirement state.",
        )
        clear = revise_collection(**self.common(draft.reference), readings=())
        issued = self.issue(clear.reference, self.release.reference)
        self.assertEqual(issued.collection.reference, clear.reference, "The corrected collection must seal.")

    def deprecate_only(self):
        self.transition("deprecate_library_resource")
        self.resource.refresh_from_db()
        self.assertEqual(
            (self.resource.state, self.resource.archived_at),
            ("deprecated", None),
            "The document must be deprecated and still unarchived.",
        )


class DocumentArchiveTests(DocumentArchiveFixture, TransactionTestCase):
    def test_release(self):
        """U8-ARC-01. Only the current release holds a document without a class or learner."""
        self.release_with((Reading(self.doc.document_key, "REQUIRED"),))
        self.blocked(_CURRENT)
        self.release_with(())
        self.retire()

    def test_pinned_release(self):
        """U8-ARC-02. A class retains its starting release after both lists have changed."""
        self.release_with((Reading(self.doc.document_key, "REQUIRED"),))
        with transaction.atomic():
            course = self.schedule("EDUCATOR_LED")
            self.appoint(course)
            root = self.revision_for(course)
            self.put_item(root)
        self.revision_for(course, predecessor=root, size=0)
        self.release_with(())
        self.blocked(_OLDER)

    def test_class_head(self):
        """U8-ARC-03. A class-only addition holds the document only while on its current head."""
        head = self.assign(ends_at=support.database_now() + timedelta(days=1))
        self.blocked(_CLASS)
        self.revision_for(head.delivery, predecessor=head, size=0)
        self.retire()

    def test_live_learner(self):
        """U8-ARC-04. Live enrolment protects an accepted list even after the class replaces it."""
        head = self.assign()
        taking = self.accept(head)
        self.revision_for(head.delivery, predecessor=head, size=0)
        self.blocked(_LEARNER)
        self.withdraw(taking)
        self.retire()

    def test_personal_snapshot(self):
        """U8-ARC-05. A self-delivered learner's snapshot remains held until withdrawal."""
        menu = self.schedule()
        self.release_with((Reading(self.doc.document_key, "REQUIRED"),))
        with transaction.atomic():
            snapshot = self.revision_for(menu, personal=True)
            self.put_item(snapshot)
            taking = self.accept(snapshot)
        self.release_with(())
        self.blocked(_LEARNER)
        self.withdraw(taking)
        self.retire()

    def test_personal_bookmark(self):
        """U8-ARC-06. A member's Library entry survives whole-document archive without blocking it."""
        key = personal.add_to_list(
            request_for(self.actor), document_key=self.doc.document_key, version_number=self.doc.version_number
        )
        self.retire()
        self.assertTrue(
            models.ReadingListEntry.objects.filter(
                pk=key, owner=self.actor, document_id=self.doc.document_key
            ).exists(),
            "Archiving removed the member's personal Library entry.",
        )

    def test_draft_only(self):
        """U8-ARC-07. Archiving can precede a seal only if that seal drops the archived document."""
        draft = revise_collection(
            **self.common(self.release.collection.reference), readings=(Reading(self.doc.document_key, "REQUIRED"),)
        )
        self.retire()
        self.rejected_seal(draft, "An archived document cannot enter a new release.")
