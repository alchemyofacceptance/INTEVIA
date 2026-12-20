"""Exercise the Curriculum commit boundary and the independent S014 Course chain."""

from contextlib import contextmanager
from dataclasses import asdict
from importlib import import_module
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, migrations, transaction
from django.db.models import UniqueConstraint
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services.education_circle_authority import CourseRefused, Scope
from src.intevia.services.education_course_authority import EducationCourseAuthority
from src.intevia.services.education_course_contract import (
    AppendCourseVersionCommand, CreateCourseCommand, EducationCourseAuthorityResponse,
)
from src.intevia.services.education_course_read_service import EducationCourseReadService
from src.intevia.services.education_course_service import (
    EducationCourseLineageError, EducationCourseNotFound, EducationCourseService,
    EducationCourseStaleHeadConflict,
)
from tests import s015_0021_support as support
from tests import test_law_acts as fixtures


class DefinitionProvider:
    def evaluate_course_definition(self, request):
        return EducationCourseAuthorityResponse(**asdict(request), authority_reference="fixture")


def writer():
    return EducationCourseService(
        authority=EducationCourseAuthority(provider=DefinitionProvider()), clock=support.database_now,
    )


def definition(actor):
    return CreateCourseCommand(
        credential=actor.credential, course_id=uuid4(), course_name="Study",
        course_description="A draft", course_learning_objectives="Identify a source",
        definition_basis_reference="fixture", request_reference=uuid4().hex,
        idempotency_key=uuid4().hex, occurred_at=support.database_now(),
    )


def circle(lo, actor):
    key = uuid4()
    circle_commands.form(
        credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=key,
        kind="GENERIC", purpose="Study " + key.hex, request_uuid=uuid4(),
    )
    return models.Circle.objects.get(circle_uuid=key)


def grant(lo, actor, owner, *, prior=None):
    from src.intevia.services import education_authority as authority

    scope = Scope(actor.credential, actor.identity_id, actor.access_epoch,
                  lo.organism_id, owner.circle_uuid)
    change = authority.Proposal(actor.identity_id, "Offer Courses", prior_delivery=prior)
    preview = authority.prepare_decision(scope, change)
    return authority.decide(scope, change, preview=preview, request=uuid4()).decision


def coordinator_appointment(scope, peer):
    from tests import discussion_support as offices

    place = models.CircleParticipation.objects.get(
        circle__circle_uuid=scope.circle, membership__identity__identity_id=peer.identity)
    authority = offices.S015Authority(provider=offices.ProductionApplicationAuthorityProvider())
    roles = offices.OrganismRoleService(authority=authority, clock=support.database_now)
    assignment, nomination = uuid4(), uuid4()
    args = dict(credential=scope.credential, organism_uuid=scope.organisation, circle_uuid=scope.circle)
    roles.nominate_circle_coordinator(**args, participation_uuid=place.participation_uuid,
                                     assignment_uuid=assignment, request_uuid=nomination)
    at = support.database_now()
    offices.OfficeAppointmentConsentService(authority=authority, clock=support.database_now).record_office_consent(
        offices.RecordOfficeConsentCommand(credential=peer.credential, request_reference="education:" + uuid4().hex,
            idempotency_key=uuid4().hex, occurred_at=at, effective_at=at, assignment_uuid=assignment,
            proposal_event_uuid=nomination, action="CONSENT"))
    return roles, dict(args, assignment_uuid=assignment, request_uuid=uuid4())


def co_coordinator(scope, peer):
    roles, args = coordinator_appointment(scope, peer)
    roles.appoint_circle_coordinator(**args)


def transfer_permission(case, target):
    owner = models.Circle.objects.get(parent_organism=case.lo, circle_uuid=target.circle)
    return grant(case.lo, case.actor, owner, prior=case.teaching)


def revision(anchor, owner, actor, count, previous=None, **changes):
    fields = dict(
        curriculum=anchor, owner=owner, actor=actor, enterer=actor,
        actor_access_epoch=actor.access_epoch, course_count=count, name="Studies",
        number=previous.number + 1 if previous else 1, predecessor=previous,
        authority_reference="fixture", request_reference=uuid4().hex,
        idempotency_key=uuid4().hex, lineage_reference=uuid4().hex,
        payload_fingerprint="a" * 64, occurred_at=support.database_now(),
    )
    return models.CurriculumVersion.objects.create(**(fields | changes))


def entry(rev, placement, position=1):
    return models.CurriculumCourse.objects.create(revision=rev, placement=placement, position=position)


def placed_course(lo, actor, owner, *, free=True):
    command = definition(actor)
    with transaction.atomic():
        anchor = models.Curriculum.objects.create(organisation=lo, free_slot=free)
        start = revision(anchor, owner, actor, 1, request_reference=command.request_reference)
        version = models.CourseVersion.objects.get(pk=writer().create(command).course_version_pk)
        placement = models.CoursePlacement.objects.create(course=version.course, introduced_in=start)
        entry(start, placement)
        attach_detail(placement, version, actor)
    return placement, version


def attach_detail(placement, version, actor):
    models.CourseVersionDetail.objects.create(
        version=version, placement=placement, delivery_mode="EDUCATOR_LED",
        educator=actor, audience="Draft audience",
        payload_fingerprint="b" * 64,
    )


def append_command(actor, prior):
    return AppendCourseVersionCommand(
        credential=actor.credential, course_id=prior.course.course_id,
        expected_current_version_pk=prior.pk, expected_current_lineage_reference=prior.lineage_reference,
        course_name=f"Revision {prior.version_number + 1}", course_description="Draft text",
        course_learning_objectives="Explore", definition_basis_reference="fixture",
        request_reference=uuid4().hex, idempotency_key=uuid4().hex, occurred_at=support.database_now(),
    )


def append_definition(actor, placement, prior):
    command = append_command(actor, prior)
    with transaction.atomic():
        result = writer().append_version(command)
        version = models.CourseVersion.objects.get(pk=result.course_version_pk)
        attach_detail(placement, version, actor)
    return version


def decide(version, actor, kind, *, use_version_detail=False):
    return models.CourseVersionDisposition.objects.create(
        version=version, kind=kind, actor=actor, occurred_at=support.database_now(),
        detail_fingerprint=version.detail.payload_fingerprint if use_version_detail else "b" * 64,
    )


class CurriculumTests(TransactionTestCase):
    @contextmanager
    def refused(self, name):
        with self.assertRaises(IntegrityError, msg=f"The database admitted a violation of {name}.") as error:
            with transaction.atomic():
                yield
        self.assertEqual(error.exception.__cause__.diag.constraint_name, name,
                         f"A different constraint masked {name}.")

    def test_placement_commit(self):
        """U7-CUR-01. Refuse mixed ownership, broken orders and partial placement without losing historical ownership."""
        lo, actor = fixtures.ordinary_birth(offering_choice="FREE")
        other, founder = fixtures.ordinary_birth(offering_choice="FREE")
        first, successor, foreign = circle(lo, actor), circle(lo, actor), circle(other, founder)
        anchors = models.Curriculum.objects
        placements = models.CoursePlacement.objects
        details = models.CourseVersionDetail.objects
        with self.refused("edu_anchor_complete"):
            anchors.create(organisation=lo, free_slot=True)
        with self.refused("edu_initial_revision"):
            revision(anchors.create(organisation=lo, free_slot=True), first, actor, 0)
        with self.refused("edu_owner_scope"):
            revision(anchors.create(organisation=lo, free_slot=False), foreign, actor, 0)

        command = definition(actor)
        with self.refused("edu_placement_complete"):
            abandoned = anchors.create(organisation=lo, free_slot=True)
            trial = revision(abandoned, first, actor, 1, request_reference=command.request_reference)
            receipt = writer().create(command)
            course = models.CourseVersion.objects.get(pk=receipt.course_version_pk).course
            entry(trial, placements.create(course=course, introduced_in=trial))
        self.assertFalse(models.Course.objects.filter(course_id=command.course_id).exists(),
                         "The failed save left an unplaced Course.")
        with transaction.atomic():
            anchor = anchors.create(organisation=lo, free_slot=True)
            start = revision(anchor, first, actor, 1, request_reference=command.request_reference)
            receipt = writer().create(command)
            version = models.CourseVersion.objects.get(pk=receipt.course_version_pk)
            placed = placements.create(course=version.course, introduced_in=start)
            entry(start, placed)
            detail = dict(version=version, placement=placed, payload_fingerprint="b" * 64)
            with self.refused("edu_detail_feedback"):
                details.create(**detail, evaluation_purpose="Exam")
            with self.refused("edu_detail_grammar"):
                details.create(**detail, grammar="unknown")
            with self.refused("edu_detail_digest"):
                details.create(**(detail | {"payload_fingerprint": "x"}))
            details.create(**detail, educator=actor, audience="Members")
        self.assertEqual(details.get(version=version).educator_id, actor.pk, "Lost the version's Educator.")
        with self.refused("edu_free_anchor_uniq"):
            anchors.create(organisation=lo, free_slot=True)
        with transaction.atomic():
            extra = anchors.create(organisation=lo, free_slot=False)
            empty = revision(extra, successor, actor, 0)
        with self.refused("edu_placement_course_uniq"):
            placements.create(course=version.course, introduced_in=empty)
        with self.refused("edu_course_position_scope"):
            entry(revision(extra, successor, actor, 1, empty), placed)
        with self.refused("edu_revision_chain"):
            revision(extra, successor, actor, 1, start)
        with self.refused("edu_owner_succession"):
            revision(anchor, successor, actor, 1, start, succession_reference="decision", reason=" ")
        with self.refused("edu_owner_succession"):
            revision(anchor, successor, actor, 1, start, reason="Transfer")
        with self.refused("edu_revision_retry_uniq"):
            revision(anchor, first, actor, 1, start, idempotency_key=start.idempotency_key)
        with self.refused("edu_revision_name"):
            revision(anchor, first, actor, 1, start, name=" ")
        with self.refused("edu_revision_evidence"):
            revision(anchor, first, actor, 1, start, authority_reference=" ")
        with self.refused("edu_revision_digest"):
            revision(anchor, first, actor, 1, start, payload_fingerprint="a")
        with self.refused("edu_position_positive"):
            entry(revision(anchor, first, actor, 1, start), placed, 0)
        with self.refused("edu_order_complete"):
            revision(anchor, first, actor, 0, start)
        with self.refused("edu_order_complete"):
            revision(anchor, first, actor, 1, start)
        with self.refused("edu_member_uniq"):
            duplicate = revision(anchor, first, actor, 2, start)
            entry(duplicate, placed)
            entry(duplicate, placed, 2)
        with self.refused("edu_course_position_scope"):
            entry(revision(anchor, first, actor, 1, start), placed, 2)
        with self.refused("edu_revision_uniq"):
            revision(anchor, first, actor, 1)
        with transaction.atomic():
            second = definition(actor)
            next_rev = revision(anchor, first, actor, 2, start, request_reference=second.request_reference)
            newer = models.CourseVersion.objects.get(pk=writer().create(second).course_version_pk)
            added = placements.create(course=newer.course, introduced_in=next_rev)
            with self.refused("edu_detail_scope"):
                details.create(version=newer, placement=placed, payload_fingerprint="c" * 64)
            details.create(version=newer, placement=added, payload_fingerprint="c" * 64)
            entry(next_rev, added)
            with self.refused("edu_position_uniq"):
                entry(next_rev, placed)
            entry(next_rev, placed, 2)
        with transaction.atomic():
            transfer = revision(anchor, successor, actor, 2, next_rev,
                                succession_reference="settings-decision", reason="Transfer")
            entry(transfer, placed)
            entry(transfer, added, 2)
        self.assertEqual(list(anchor.versions.order_by("number").values_list("owner_id", flat=True)),
                         [first.pk, first.pk, successor.pk], "Succession changed the ownership history.")
        self.assertEqual(list(transfer.entries.order_by("position").values_list("placement_id", flat=True)),
                         [placed.pk, added.pk], "The revised order lost a placed Course.")
        with self.assertRaises(DatabaseError, msg="An earlier revision could be rewritten."):
            with transaction.atomic():
                anchor.versions.filter(pk=start.pk).update(name="Changed")

    def test_unplaced_definition(self):
        """U7-CUR-02. Preserve every S014 Course constraint and create, replay, append and read without placement."""
        foundation = import_module("core.migrations.0018_s014_education_course_foundation")
        original = {op.constraint.name: op.constraint for op in foundation.Migration.operations
                    if isinstance(op, migrations.AddConstraint) and op.constraint.name.startswith("s014_course_")}
        self.assertEqual(len(original), 12, "The foundation baseline is incomplete.")
        current = {}
        for model in (models.Course, models.CourseVersion):
            with connection.cursor() as cursor:
                live = connection.introspection.get_constraints(cursor, model._meta.db_table)
            for rule in model._meta.constraints:
                if rule.name.startswith("s014_course_"):
                    current[rule.name] = rule
                    self.assertIn(rule.name, live, f"Missing stored rule {rule.name}.")
                    kind = "unique" if isinstance(rule, UniqueConstraint) else "check"
                    self.assertTrue(live[rule.name][kind], f"Changed rule type for {rule.name}.")
        self.assertEqual(current, original, "A Course constraint differs from migration 0018.")
        actor = support.register_test_learner(username="edu-" + uuid4().hex)
        command = definition(actor)
        service = writer()
        first = service.create(command)
        self.assertTrue(service.create(command).replayed, "The original definition no longer replays.")
        lookup = dict(credential=actor.credential, course_id=command.course_id)
        second = service.append_version(AppendCourseVersionCommand(
            **lookup, expected_current_version_pk=first.course_version_pk,
            expected_current_lineage_reference=first.lineage_reference, course_name="Study revised",
            course_description="Second draft", course_learning_objectives="Identify a source",
            definition_basis_reference="fixture", request_reference=uuid4().hex,
            idempotency_key=uuid4().hex, occurred_at=support.database_now(),
        ))
        reader = EducationCourseReadService(clock=support.database_now)
        head = reader.get_current_course(**lookup)
        old = reader.get_course_version(**lookup, version_number=1)
        self.assertEqual((head.version_number, head.version_pk, head.lineage_reference),
                         (2, second.course_version_pk, second.lineage_reference), "Wrong current definition.")
        self.assertEqual((old.lineage_reference, head.predecessor_lineage_reference),
                         (first.lineage_reference, first.lineage_reference), "Broken definition lineage.")
        self.assertFalse(models.CoursePlacement.objects.filter(course__course_id=command.course_id).exists(),
                         "A historical Course acquired a placement.")
        self.assertFalse(models.CourseVersionDetail.objects.filter(version__course__course_id=command.course_id).exists(),
                         "A historical definition acquired detail.")

        root = models.Course.objects.get(course_id=command.course_id)
        rows = list(root.versions.order_by("version_number"))
        rows[0].course_name = ""
        for validator in (reader, service):
            with self.assertRaises(EducationCourseLineageError, msg="A blank unplaced name bypassed validation."):
                validator._validate_lineage(root, rows)
        with self.refused("edu_disposition_placed"):
            decide(rows[0], actor, "ERASE")

    @contextmanager
    def history_refused(self):
        with self.assertRaises(IntegrityError, msg="The history guard admitted a change.") as error:
            with transaction.atomic():
                yield
        self.assertIn("s015_refuse_row_mutation", error.exception.__cause__.diag.context or "",
                      "A different guard masked the history guard.")

    def test_draft_deletion_and_retention(self):
        """U7-CUR-03. Erase draft payloads while keeping exact release protection and historical positions."""
        lo, actor = fixtures.ordinary_birth(offering_choice="FREE")
        owner = circle(lo, actor)
        teaching = grant(lo, actor, owner)
        mixed, one = placed_course(lo, actor, owner)
        two = append_definition(actor, mixed, one)
        three = append_definition(actor, mixed, two)
        with self.refused("edu_version_detail_complete"):
            writer().append_version(append_command(actor, three))
        versions = models.CourseVersion.objects
        details = models.CourseVersionDetail.objects
        removals = models.CourseRemoval.objects
        protected = list(versions.filter(pk__in=[one.pk, three.pk]).order_by("pk").values())
        decide(one, actor, "RETAIN")
        decide(three, actor, "RETAIN")
        with self.refused("edu_disposition_final"):
            decide(one, actor, "ERASE")
        with self.refused("edu_removal_retained"):
            start = mixed.introduced_in
            gone = revision(start.curriculum, owner, actor, 0, start)
            removals.create(placement=mixed, revision=gone)
        original = (two.pk, two.version_number, two.predecessor_id, two.payload_fingerprint,
                    two.authority_decision_reference, two.lineage_reference, two.actor_id, two.occurred_at)
        receipt = decide(two, actor, "ERASE")
        two.refresh_from_db()
        self.assertEqual((two.pk, two.version_number, two.predecessor_id, two.payload_fingerprint,
                          two.authority_decision_reference, two.lineage_reference, two.actor_id, two.occurred_at),
                         original, "Erasure changed the original chain evidence.")
        self.assertEqual((two.course_name, two.course_description, two.course_learning_objectives,
                          two.definition_basis_reference), ("", "", "", ""), "Draft words survived.")
        self.assertFalse(details.filter(version=two).exists(), "The erased detail still exists.")
        self.assertEqual((receipt.actor_id, receipt.detail_fingerprint, receipt.version_id),
                         (actor.pk, "b" * 64, two.pk), "Receipt is bound to the wrong act.")
        with self.refused("edu_disposition_final"):
            decide(two, actor, "RETAIN")
        with self.refused("edu_definition_fixed"):
            versions.filter(pk=two.pk).update(course_name="Resurrected")
        with self.refused("edu_detail_scope"):
            attach_detail(mixed, two, actor)
        self.assertEqual(list(versions.filter(pk__in=[one.pk, three.pk]).order_by("pk").values()),
                         protected, "A protected definition changed.")
        self.assertEqual(details.filter(version__in=[one, three]).count(), 2, "Lost a retained detail.")

        owner = circle(lo, actor)
        grant(lo, actor, owner, prior=teaching)
        draft, first = placed_course(lo, actor, owner, free=False)
        last = append_definition(actor, draft, first)
        before = draft.introduced_in
        anchor = before.curriculum
        with self.refused("edu_removal_scope"):
            removals.create(placement=draft, revision=before)
        with self.refused("edu_order_complete"):
            invalid = revision(anchor, owner, actor, 1, before)
            removals.create(placement=draft, revision=invalid)
        self.assertEqual(details.filter(placement=draft).count(), 2, "Failed removal leaked erasure.")
        with transaction.atomic():
            after = revision(anchor, owner, actor, 0, before)
            removals.create(placement=draft, revision=after)
        self.assertEqual(before.entries.get().position, 1, "The old order lost the original position.")
        self.assertEqual(before.entries.get().placement.removal.revision_id, after.pk,
                         "The historic order cannot identify the deletion.")
        self.assertFalse(after.entries.exists(), "A removed Course remains in the revised order.")
        self.assertEqual(list(versions.filter(course=draft.course).order_by("version_number").values_list(
            "version_number", "course_name", "course_description", "course_learning_objectives",
            "definition_basis_reference", "disposition__kind")),
            [(1, "", "", "", "", "ERASE"), (2, "", "", "", "", "ERASE")],
            "Removing the Course did not erase every version.")
        self.assertFalse(details.filter(placement=draft).exists(), "A removed Course kept its detail.")
        with self.refused("edu_course_position_scope"):
            entry(revision(anchor, owner, actor, 1, after), draft)
        with self.refused("edu_disposition_final"):
            decide(last, actor, "RETAIN")

        # Fable's S2 and S3 (capture AE): raw changes are refused table by table.
        with self.refused("edu_course_position_scope"):
            entry(after, draft)
        with self.refused("edu_course_position_scope"):
            entry(mixed.introduced_in, mixed, position=2)
        rows = (("core_curriculum", anchor.pk), ("core_curriculumversion", after.pk),
                ("core_courseplacement", mixed.pk), ("core_curriculumcourse", before.entries.get().pk),
                ("core_courseversiondetail", details.get(version=one).pk),
                ("core_courseversiondisposition", receipt.pk), ("core_courseremoval", draft.removal.pk))
        for table, pk in rows:
            with self.subTest(table=table, change="UPDATE"), self.history_refused(), connection.cursor() as cur:
                cur.execute(f"UPDATE public.{table} SET id = id WHERE id = %s", [pk])
            if table == "core_courseversiondetail":
                continue
            with self.subTest(table=table, change="DELETE"), self.history_refused(), connection.cursor() as cur:
                cur.execute(f"DELETE FROM public.{table} WHERE id = %s", [pk])
        with self.refused("edu_detail_fixed"), connection.cursor() as cur:
            cur.execute("DELETE FROM public.core_courseversiondetail WHERE version_id = %s", [one.pk])
        with self.refused("edu_definition_fixed"), connection.cursor() as cur:
            cur.execute("UPDATE public.core_courseversion SET course_name = '', course_description = '', "
                        "course_learning_objectives = '', definition_basis_reference = '' WHERE id = %s", [three.pk])
        with self.refused("edu_definition_fixed"), connection.cursor() as cur:
            cur.execute("DELETE FROM public.core_courseversion WHERE id = %s", [three.pk])
        with connection.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
                        "AND table_name = 'core_courseversion' AND column_name <> 'id'")
            columns = ", ".join(f'"{name}"' for (name,) in cur.fetchall())
        with self.refused("edu_course_removed"), connection.cursor() as cur:
            cur.execute(f"INSERT INTO public.core_courseversion ({columns}) "
                        f"SELECT {columns} FROM public.core_courseversion WHERE id = %s", [last.pk])

        # Gemini U6 (capture AI): an unplaced Course that already has a later version cannot be placed.
        late = definition(actor)
        origin = versions.get(pk=writer().create(late).course_version_pk)
        writer().append_version(append_command(actor, origin))
        with self.refused("edu_placement_complete"):
            adopted = models.Curriculum.objects.create(organisation=lo, free_slot=False)
            start = revision(adopted, owner, actor, 1, request_reference=late.request_reference)
            placement = models.CoursePlacement.objects.create(course=origin.course, introduced_in=start)
            entry(start, placement)
            attach_detail(placement, origin, actor)
        self.assertFalse(models.CoursePlacement.objects.filter(course=origin.course).exists(),
                         "A Course with a later version was placed.")

    def test_placed_receipt_chain(self):
        """U7-CUR-04. Validate both sides of an erasure and keep historical numbering separate from readable content."""
        lo, actor = fixtures.ordinary_birth(offering_choice="FREE")
        owner = circle(lo, actor)
        grant(lo, actor, owner)
        placement, one = placed_course(lo, actor, owner)
        lookup = dict(credential=actor.credential, course_id=one.course.course_id)
        service = writer()
        reader = EducationCourseReadService(clock=support.database_now)
        command = append_command(actor, one)
        with transaction.atomic():
            result = service.append_version(command)
            two = models.CourseVersion.objects.get(pk=result.course_version_pk)
            attach_detail(placement, two, actor)
        three = append_definition(actor, placement, two)
        decide(two, actor, "ERASE")
        replay = service.append_version(command)
        self.assertTrue(replay.replayed, "A retry created another definition.")
        self.assertEqual(replay.course_version_pk, two.pk, "The original retry identity changed.")
        self.assertFalse(models.CourseVersionDetail.objects.filter(version=two).exists(),
                         "Replaying an erased draft restored its detail.")
        self.assertEqual(reader.get_current_course(**lookup).version_number, 3, "The chain stopped at a receipt.")
        with self.assertRaises(EducationCourseNotFound, msg="An erased position returned content."):
            reader.get_course_version(**lookup, version_number=2)
        exact = reader.get_course_version(**lookup, version_number=3)
        self.assertEqual((exact.version_pk, exact.predecessor_lineage_reference),
                         (three.pk, two.lineage_reference), "The surviving version lost its original link.")
        self.assertEqual([item.version_number for item in reader.get_course_lineage(**lookup).versions],
                         [1, 3], "The reader exposed or renumbered an erased draft.")

        root = models.Course.objects.get(pk=one.course_id)
        for position, field, replacement in (
            (0, "course_name", "Changed"),
            (1, "course_description", "Recovered"),
            (1, "payload_fingerprint", "0" * 64),
            (1, "authority_decision_reference", "s014d1:" + "0" * 64),
            (2, "course_learning_objectives", "Changed"),
        ):
            rows = list(root.versions.order_by("version_number"))
            setattr(rows[position], field, replacement)
            for validator in (reader, service):
                with self.subTest(position=position, field=field, validator=type(validator).__name__):
                    with self.assertRaises(EducationCourseLineageError, msg="Altered chain evidence was accepted."):
                        validator._validate_lineage(root, rows)

        decide(three, actor, "ERASE")
        visible = reader.get_course_lineage(**lookup)
        self.assertEqual((visible.current_version_number, [item.version_number for item in visible.versions]),
                         (1, [1]), "The erased head was presented as current.")
        self.assertTrue(reader.get_course_version(**lookup, version_number=1).is_current,
                        "The latest surviving definition was not current.")
        self.assertEqual(reader.get_current_course(**lookup).version_pk, one.pk, "Wrong readable head.")
        with self.assertRaises(EducationCourseStaleHeadConflict, msg="The reader's head replaced the chain tip."):
            service.append_version(append_command(actor, one))
        with self.assertRaisesRegex(EducationCourseStaleHeadConflict, "editing tip"):
            service.append_version(append_command(actor, three))

        from src.intevia.services import education_curriculum_commands as commands
        from src.intevia.services.education_circle_authority import Scope

        scope = Scope(actor.credential, actor.identity_id, actor.access_epoch, lo.organism_id,
                      placement.introduced_in.owner.circle_uuid)
        token, _ = commands.editing_state(scope=scope, course=one.course.course_id)
        resumed = commands.append_definition(
            scope=scope, course=one.course.course_id, expected=token, request=uuid4(),
            source=commands.Definition("Revision 4", "Draft text", "Explore", "Draft audience", actor.identity_id, "EDUCATOR_LED"),
            reason="Resume after erasure")
        four = models.CourseVersion.objects.get(course=one.course, lineage_reference=resumed.version)
        self.assertEqual((four.version_number, four.predecessor_id), (4, three.pk), "A number was reused.")
        self.assertEqual(reader.get_current_course(**lookup).version_number, 4, "Append after erasure was hidden.")
        start = placement.introduced_in
        with transaction.atomic():
            after = revision(start.curriculum, start.owner, actor, 0, start)
            models.CourseRemoval.objects.create(revision=after, placement=placement)
        for read in (reader.get_current_course, reader.get_course_lineage):
            with self.assertRaises(EducationCourseNotFound, msg="A removed Course returned content."):
                read(**lookup)
        with self.assertRaises(EducationCourseNotFound, msg="Append resurrected a removed Course."):
            service.append_version(append_command(actor, four))


class CurriculumTextTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.actor = fixtures.ordinary_birth(offering_choice="FREE")
        owner = circle(self.lo, self.actor)
        grant(self.lo, self.actor, owner)
        self.scope = Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                           self.lo.organism_id, owner.circle_uuid)

    def first(self):
        return commands.save_course(scope=self.scope, request=uuid4(), course=uuid4(), reason="Start",
                                    source=commands.Definition("First", "A description", "Check a decision"))

    def refused(self, action, code, message, **fields):
        with self.assertRaises(CourseRefused, msg="The command should have refused this change.") as caught:
            action(request=uuid4(), reason="Clarify", **fields)
        self.assertEqual(str(caught.exception), message, "The writer saw the wrong cause.")
        self.assertEqual(getattr(caught.exception, "reason_code", None), code, "Wrong refusal code.")

    def test_causes_and_trim(self):
        """U7-CUR-05. Give admitted writers distinct causes and compare the trimmed text even on retry."""
        self.refused(commands.start_curriculum, "CURRICULUM_FIRST_COURSE",
                     "Save the first Course to create a curriculum for an authorised Circle.", scope=self.scope, name="Law")
        initial = self.first()
        self.refused(commands.start_curriculum, "CURRICULUM_NAME_BLANK",
                     "Give the curriculum a name.", scope=self.scope, name=" \t\u2003")
        fields = dict(scope=self.scope, request=uuid4(), reason="New group",
                      curriculum=initial.curriculum, expected=initial.revision)
        saved = commands.revise_curriculum(**fields, name=" Law ", description="  Duties\n")
        self.assertEqual(commands.revise_curriculum(**fields, name="Law", description="Duties"), saved,
                         "Outer spaces changed the retry.")
        group = models.Curriculum.objects.get(curriculum_uuid=saved.curriculum)
        row = group.versions.get(number=2)
        self.assertEqual((row.name, row.description), ("Law", "Duties"), "Untrimmed curriculum text.")
        edit = dict(scope=self.scope, curriculum=saved.curriculum, expected=saved.revision)
        self.refused(commands.revise_curriculum, "CURRICULUM_UNCHANGED", "Nothing has changed.",
                     **edit, name="Law ", description=" Duties ")
        self.refused(commands.revise_curriculum, "CURRICULUM_NAME_BLANK", "Give the curriculum a name.",
                     **edit, name="   ")
        self.assertEqual(group.versions.count(), 2, "A refusal left another revision.")

    def test_text_boundaries(self):
        """U7-CUR-06. Trimmed curriculum text accepts 90 and 240 characters without truncation."""
        first = self.first()
        name, description = "é" * 90, "界" * 240
        for action, extra in ((commands.start_curriculum, {}),
                              (commands.revise_curriculum, dict(curriculum=first.curriculum, expected=first.revision))):
            self.refused(action, "CURRICULUM_NAME_LONG", "Use up to 90 characters for the curriculum name.",
                         scope=self.scope, name=name + "a", **extra)
            self.refused(action, "CURRICULUM_DESCRIPTION_LONG",
                         "Use up to 240 characters for the curriculum description.",
                         scope=self.scope, name="Law", description=description + "b", **extra)
            if action is commands.start_curriculum:
                self.refused(action, "CURRICULUM_FIRST_COURSE",
                             "Save the first Course to create a curriculum for an authorised Circle.",
                             scope=self.scope, name=name, description=description)
                continue
            saved = action(scope=self.scope, request=uuid4(), reason="Explain", name=" " + name + "\t",
                           description="\n" + description + " ", **extra)
            row = models.CurriculumVersion.objects.get(lineage_reference=saved.revision)
            self.assertEqual((row.name, row.description), (name, description), "Boundary text changed.")

    def test_neutral_before_admission(self):
        """U7-CUR-07. An organisation member outside the owning Circle cannot elicit text or claim details."""
        peer = fixtures.add_member(self.lo)
        other = Scope(peer.credential, peer.identity_id, peer.access_epoch, self.scope.organisation, self.scope.circle)
        self.refused(commands.start_curriculum, None, "Course unavailable.", scope=other, name=" ")
        first = self.first()
        self.refused(commands.revise_curriculum, None, "Course unavailable.", scope=other, name="a" * 91,
                     curriculum=first.curriculum, expected=first.revision)
