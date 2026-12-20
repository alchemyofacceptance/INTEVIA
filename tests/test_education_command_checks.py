"""Check Course authorisation at return, independent edits, effective standing and succession visibility."""

from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import circle_commands, cq, cq_reads, discussion, discussion_posts
from src.intevia.services import education_succession_reads as transfers
from src.intevia.services._record_names import full_name_and_short_label
from src.intevia.services import education_circle_authority as authority
from src.intevia.services import education_curriculum_commands as commands
from src.intevia.services.education_draft_reads import read_drafts
from src.intevia.services import education_session_commands as governed
from src.intevia.services import organism_application_service as gateway
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_course_service import EducationCourseStaleHeadConflict
from src.intevia.services.education_draft_deletion import confirm_deletion
from src.intevia.services.education_usage import organisation_usage
from tests import cq_settings_support as motions
from tests import s015_0021_support as support
from tests import test_education_curriculum as curriculum
from tests import test_education_draft_deletion as deletion
from tests import test_education_session_commands as cases
from tests import test_law_acts as fixtures
from tests.circle_reason_support import REASON


class CommandChecks(TransactionTestCase):
    save = cases.SessionCommandTests.save
    args = cases.SessionCommandTests.args
    proposal = cases.SessionCommandTests.proposal
    confirm = cases.SessionCommandTests.confirm
    leave = cases.SessionCommandTests.leave
    intent = deletion.DraftDeletionTests.intent
    prepared = deletion.DraftDeletionTests.prepared

    def setUp(self):
        cases.SessionCommandTests.setUp(self)
        self.initial = self.save()
        self.first = commands.save_course(**self.initial)
        self.placement = models.CoursePlacement.objects.get(course__course_id=self.first.course)
        self.heads = governed.Heads(self.first.course, None, None)

    def test_unrelated_edits(self):
        """U7-CHECK-01. An unrelated Course change preserves the seal and reading-list receipts."""
        list_request = dict(scope=self.scope, heads=self.heads, readings=(),
                            request=uuid4(), reason="No assigned reading")
        collection = governed.save_reading_list(**list_request)
        self.heads = replace(self.heads, collection=collection.reference)
        edit = self.args()
        saved = governed.save_session(**edit)
        proposal = self.proposal(governed.Selection(saved.reference, saved.reference))
        preview = governed.prepare_release(**proposal)
        other = commands.save_course(**self.save())
        self.assertEqual(governed.save_session(**edit), saved, "Another Course invalidated the SAVE receipt.")
        with self.assertRaises(CourseRefused, msg="A changed curriculum was sealed against stale place counts."):
            self.confirm(proposal, preview)
        preview = governed.prepare_release(**proposal)
        sealed = self.confirm(proposal, preview)
        commands.change_order(scope=self.scope, curriculum=self.first.curriculum, expected=other.revision,
                              order=(other.course, self.first.course), request=uuid4(), reason="Teach it first")
        self.assertEqual(governed.save_reading_list(**list_request), collection,
                         "A reorder invalidated the reading-list receipt.")
        self.assertEqual(models.CourseCollectionRevision.objects.get(placement=self.placement).reference,
                         collection.reference, "An identical retry added a revision.")
        self.assertEqual(self.confirm(proposal, preview), sealed, "A reorder invalidated the seal receipt.")
        self.assertEqual(models.CourseRelease.objects.get(placement=self.placement).reference,
                         sealed.reference, "The confirmed release changed.")

    def test_session_conflicts(self):
        """U7-CHECK-02. Changed request content and another Course's Session give plain refusals."""
        args = self.args()
        first = governed.save_session(**args)
        with self.assertRaisesRegex(CourseRefused, "different change"):
            governed.save_session(**dict(args, source=replace(args["source"], title="Changed")))
        other = commands.save_course(**self.save())
        with self.assertRaisesRegex(CourseRefused, "No matching Session"):
            governed.save_session(**dict(args, request=uuid4(), heads=replace(self.heads, course=other.course)))
        self.assertEqual(governed.save_session(**args), first, "A refusal advanced the Session.")

    def test_erased_append(self):
        """U7-CHECK-03. A placed S014 append prepared before erasure cannot advance the erased tip."""
        prior = self.placement.course.current_version
        pending = curriculum.append_command(self.actor, prior)
        confirm_deletion(**self.prepared(self.intent(self.first.version, self.first.version)))
        with self.assertRaisesRegex(EducationCourseStaleHeadConflict, "editing tip"):
            curriculum.writer().append_version(pending)
        tip, visible = commands.editing_state(scope=self.scope, course=self.first.course)
        self.assertIsNone(visible, "Erased text is still visible.")
        resumed = commands.append_definition(scope=self.scope, course=self.first.course, source=self.source,
                                             expected=tip, request=uuid4(), reason="Resume after erasure")
        self.assertEqual(models.CourseVersion.objects.get(lineage_reference=resumed.version).predecessor_id,
                         prior.pk, "The guarded append lost its predecessor.")

    def test_educator(self):
        """U7-CHECK-04. A suspended educator is refused while the cached membership still says ACTIVE."""
        educator = WorkingCopyTests.participant(self, self.scope)
        person = models.Identity.objects.get(identity_id=educator.identity)
        member = models.OrganismMembership.objects.get(identity=person, living_organism=self.lo)
        head = models.OrganismMembershipTransition.objects.filter(membership=member).latest("sequence")
        with transaction.atomic(), connection.cursor() as cursor:
            at = support.database_now()
            support.append_event(cursor, "core_organismmembershiptransition", member.pk, head.sequence + 1,
                                 "TRANSITION", head.resulting_state, "SUSPENDED", self.actor.pk,
                                 self.lo.founding_authority_basis_id, uuid4().hex, pred_id=head.pk,
                                 eff=at, occ=at, rec=at, extra={"reason_class": "TEST_FIXTURE"})
            member.refresh_from_db()
            self.assertEqual(member.state, "ACTIVE", "The fixture did not leave a stale projection.")
            self.assertFalse(authority.active("default", "core_organismmembership", member, support.database_now()),
                             "The transition did not suspend the educator.")
            with self.assertRaises(CourseRefused, msg="The cached state admitted a suspended educator."):
                commands.save_course(**self.save(source=replace(self.source, educator=person.identity_id)))
            support.refresh(cursor, "core_organismmembership", member.pk, at)
        self.assertEqual(self.placement.introduced_in.curriculum.versions.count(), 1, "Partial addition survived.")

    def test_end_proof(self):
        """U7-CHECK-05. A changed final participation proof refuses a new write and a replay."""
        for change in (self.save(), self.initial):
            with transaction.atomic():
                current = authority.qualify("default", self.lo, self.actor, self.owner)
            with patch.object(commands, "qualify", side_effect=[current, "different"]):
                with self.assertRaises(CourseRefused, msg="A changed place authorised a Course result."):
                    commands.save_course(**change)
        self.assertEqual(self.placement.introduced_in.curriculum.versions.count(), 1, "A failed final check wrote.")

    def test_vote_state(self):
        """U7-CHECK-06. A member may see the exact head for a vote while a non-member may not."""
        self.leave()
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
        outsider = support.register_test_learner(username="outsider-" + uuid4().hex)
        foreign = replace(self.scope, credential=outsider.credential, identity=outsider.identity_id,
                          epoch=outsider.access_epoch)
        with self.assertRaises(CourseRefused, msg="An outsider read succession state."):
            commands.management_state(scope=foreign, curriculum=self.first.curriculum)
        member = people[1]
        scope = replace(self.scope, identity=member.identity_id, epoch=member.access_epoch, credential=member.credential)
        self.assertEqual(commands.management_state(scope=scope, curriculum=self.first.curriculum),
                         (self.first.revision, True), "A voting member could not prepare the transfer.")

    test_vote_state.ISOLATION_FULL_CAPTURE = True


class CurriculumCommandTests(TransactionTestCase):
    save = cases.SessionCommandTests.save
    sibling = cases.SessionCommandTests.sibling

    def setUp(self):
        offering = "COMPLIMENTARY_BETA" if self._testMethodName == "test_named_start" else "FREE"
        self.lo, self.actor = fixtures.ordinary_birth(offering_choice=offering)
        self.owner = curriculum.circle(self.lo, self.actor)
        self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
        self.scope = authority.Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                                     self.lo.organism_id, self.owner.circle_uuid)
        self.source = commands.Definition("First", "A description", "Check a decision")

    def test_trial_start(self):
        """U7-EXTRA-01. Each authorised Circle starts with its own first placement and counts once."""
        other = self.sibling()
        start = dict(scope=other, request=uuid4(), reason="Study separately")
        with self.assertRaises(CourseRefused, msg="A further list pre-empted the free list."):
            commands.start_curriculum(**start)
        self.assertFalse(models.Curriculum.objects.filter(organisation=self.lo).exists(),
                         "A refused start left a curriculum.")
        first = commands.save_course(**self.save())
        with self.assertRaises(CourseRefused, msg="The sibling wrote before receiving permission."):
            commands.save_course(**self.save(scope=other))
        curriculum.transfer_permission(self, other)
        placed = models.CoursePlacement.objects.get(course__course_id=first.course)
        with self.assertRaises(CourseRefused, msg="A direct placed append bypassed the lost permission."):
            curriculum.writer().append_version(curriculum.append_command(self.actor, placed.course.current_version))
        with self.assertRaises(CourseRefused, msg="The former grant still permitted an implicit save."):
            commands.save_course(**self.save())
        with self.assertRaises(CourseRefused, msg="A grant alone created an empty curriculum."):
            commands.start_curriculum(**start)
        change = self.save(**start)
        receipt = commands.save_course(**change)
        group = models.Curriculum.objects.get(curriculum_uuid=receipt.curriculum)
        row = group.versions.get()
        self.assertEqual((group.organisation_id, group.free_slot, row.owner.circle_uuid, row.number,
                          row.lineage_reference, row.course_count, row.predecessor_id),
                         (self.lo.pk, False, other.circle, 1, receipt.revision, 1, None),
                         "The new curriculum has the wrong parent, owner or first revision.")
        with transaction.atomic():
            organisation, _ = full_name_and_short_label(owner_id=self.lo.pk, cut=row.occurred_at)
            label, _ = full_name_and_short_label(owner_id=self.lo.pk, cut=row.occurred_at, circle=row.owner)
        self.assertEqual((row.name, row.description),
                         (f"{label} courses", f"Courses offered by {label} for {organisation}."),
                         "The default text did not use the Circle and organisation names.")
        self.assertEqual((row.actor_id, row.enterer_id, row.actor_access_epoch, row.reason),
                         (self.actor.pk, self.actor.pk, self.actor.access_epoch, start["reason"]),
                         "The starting member or reason was lost.")
        self.assertTrue(row.authority_reference and row.occurred_at, "The first revision lacks evidence.")
        self.assertEqual(organisation_usage(self.lo)["curricula"]["value"], 2,
                         "The two populated lists must both count.")
        with self.assertRaises(CourseRefused, msg="A sibling wrote to the original curriculum."):
            commands.save_course(**self.save(scope=other, curriculum=first.curriculum, expected=first.revision))
        course = commands.save_course(**self.save(scope=other, curriculum=receipt.curriculum,
                                                   expected=receipt.revision))
        self.assertEqual(group.versions.get(number=2).entries.get(position=2).placement.course.course_id,
                         course.course, "The new course did not reach the chosen list.")
        self.assertEqual(commands.save_course(**change), receipt, "A later save changed the start receipt.")
        free = models.Curriculum.objects.get(organisation=self.lo, free_slot=True)
        self.assertEqual((free.curriculum_uuid, free.versions.get().lineage_reference),
                         (first.curriculum, first.revision), "Starting another list changed the first one.")
        self.assertEqual(organisation_usage(self.lo)["curricula"]["value"], 2, "Replay counted a third list.")

    def test_named_start(self):
        """U7-EXTRA-02. Naming a complimentary curriculum binds the supplied text and keeps later edits."""
        first = commands.save_course(**self.save())
        with self.assertRaises(CourseRefused, msg="An authorised Circle opened another list."):
            commands.start_curriculum(scope=self.scope, request=uuid4(), reason="Duplicate")
        start = dict(scope=self.scope, request=uuid4(), reason="New group", curriculum=first.curriculum,
                     expected=first.revision, name="Trustee learning", description="For new trustees")
        receipt = commands.revise_curriculum(**start)
        self.assertEqual(commands.revise_curriculum(**start), receipt, "The naming request did not replay.")
        for change in (dict(name="Changed"), dict(description="Changed"), dict(reason="Changed")):
            with self.assertRaisesRegex(CourseRefused, "different change", msg="Changed intent replayed."):
                commands.revise_curriculum(**(start | change))
        group = models.Curriculum.objects.get(organisation=self.lo)
        row = group.versions.get(number=2)
        self.assertEqual((row.name, row.description), (start["name"], start["description"]),
                         "The supplied text was replaced.")
        updated = commands.revise_curriculum(scope=self.scope, curriculum=receipt.curriculum,
                                              expected=receipt.revision, request=uuid4(),
                                              reason="Rename before teaching", name="Incoming trustees")
        added = commands.save_course(**self.save(curriculum=receipt.curriculum, expected=updated.revision))
        latest = group.versions.get(lineage_reference=added.revision)
        self.assertEqual((latest.name, latest.description), ("Incoming trustees", start["description"]),
                         "Adding a course reset a deliberate rename.")

    def test_revision_order(self):
        """U7-EXTRA-03. Text changes on the free list preserve the exact ordered placements and bind the head."""
        first = commands.save_course(**self.save())
        second = commands.save_course(**self.save(source=replace(self.source, title="Second")))
        base = dict(scope=self.scope, curriculum=first.curriculum)
        ordered = commands.change_order(**base, request=uuid4(), expected=second.revision,
                                        order=(second.course, first.course), reason="Reverse the sequence")
        group = models.Curriculum.objects.get(curriculum_uuid=first.curriculum)
        original = group.versions.get(number=1)
        previous = group.versions.get(lineage_reference=ordered.revision)
        entries = list(previous.entries.order_by("position").values_list("position", "placement_id"))
        self.assertEqual(len(entries), 2, "Both placements are needed for this comparison.")
        rename = dict(**base, request=uuid4(), expected=ordered.revision, name="Finance", reason="Clarify")
        named = commands.revise_curriculum(**rename)
        with self.assertRaisesRegex(CourseRefused, "The curriculum has changed", msg="A stale revision won."):
            commands.revise_curriculum(**(rename | dict(request=uuid4(), name="Outdated")))
        with self.assertRaisesRegex(CourseRefused, "different change", msg="An edited retry succeeded."):
            commands.revise_curriculum(**(rename | dict(description="Different")))
        described = commands.revise_curriculum(**base, request=uuid4(), expected=named.revision,
                                                description="Check spending", reason="Explain")
        both = commands.revise_curriculum(**base, request=uuid4(), expected=described.revision,
                                           name="Treasurers", description="", reason="Shorten")
        self.assertEqual(commands.revise_curriculum(**rename), named, "Retry returned the wrong revision.")
        for receipt, name, description, reason in (
                (named, "Finance", original.description, "Clarify"),
                (described, "Finance", "Check spending", "Explain"),
                (both, "Treasurers", "", "Shorten")):
            row = group.versions.get(lineage_reference=receipt.revision)
            self.assertEqual((row.predecessor_id, row.owner_id, row.name, row.description, row.reason),
                             (previous.pk, self.owner.pk, name, description, reason), "A revision lost its basis.")
            self.assertEqual(list(row.entries.order_by("position").values_list("position", "placement_id")),
                             entries, "A text change moved or replaced a course.")
            previous = row
        self.assertEqual(group.versions.count(), 6, "A refusal or retry added a revision.")
        self.assertEqual(group.versions.get(number=1).name, "Circle courses", "The original name was overwritten.")

    def test_owner_boundary(self):
        """U7-EXTRA-04. A writer from another Circle cannot act for the owning Circle."""
        first = commands.save_course(**self.save())
        sibling = self.sibling()
        revise = dict(curriculum=first.curriculum, expected=first.revision, name="Changed", reason="Rename")
        with self.assertRaises(CourseRefused, msg="A shared Coordinator edited as the wrong Circle."):
            commands.revise_curriculum(scope=sibling, request=uuid4(), **revise)
        peer = fixtures.add_member(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=peer)
        ctx = dict(organism_uuid=self.lo.organism_id, circle_uuid=sibling.circle)
        join = circle_commands.request_place(**ctx, credential=peer.credential, membership_uuid=member.membership_uuid,
                                             request_uuid=uuid4(), consent="Participate in this Circle",
                                             join_message=REASON)
        circle_commands.admit(**ctx, credential=self.actor.credential, request_uuid=join.request_uuid)
        wrong = replace(self.scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch)
        with self.assertRaises(CourseRefused, msg="A sibling participant started a list for this Circle."):
            commands.start_curriculum(scope=wrong, request=uuid4(), reason="Another group")
        with self.assertRaises(CourseRefused, msg="A sibling participant renamed this list."):
            commands.revise_curriculum(scope=wrong, request=uuid4(), **revise)
        self.assertEqual(models.Curriculum.objects.get(organisation=self.lo).versions.get().lineage_reference,
                         first.revision, "An unauthorised request wrote a revision.")

    test_owner_boundary.ISOLATION_FULL_CAPTURE = True

    def test_organisation_boundary(self):
        """U7-EXTRA-06. A founder from another organisation cannot start or rename a curriculum here."""
        first = commands.save_course(**self.save())
        _, outsider = fixtures.ordinary_birth(offering_choice="FREE")
        foreign = replace(self.scope, credential=outsider.credential, identity=outsider.identity_id,
                          epoch=outsider.access_epoch)
        with self.assertRaises(CourseRefused, msg="A different organisation's founder started a list here."):
            commands.start_curriculum(scope=foreign, request=uuid4(), reason="Another group")
        with self.assertRaises(CourseRefused, msg="A different organisation's founder renamed this list."):
            commands.revise_curriculum(scope=foreign, request=uuid4(), curriculum=first.curriculum,
                                       expected=first.revision, name="Changed", reason="Rename")
        self.assertEqual(models.Curriculum.objects.get(organisation=self.lo).versions.get().lineage_reference,
                         first.revision, "An outsider's request wrote a revision.")

    def test_curriculum_proof(self):
        """U7-EXTRA-05. A changed final participation proof prevents both a write and an exact replay."""
        first = commands.save_course(**self.save())
        start = self.save()
        edit = dict(scope=self.scope, request=uuid4(), curriculum=first.curriculum, expected=first.revision,
                    name="Board", reason="Clarify")
        for action, fields in ((commands.revise_curriculum, edit), (commands.save_course, start)):
            for retry in (False, True):
                if retry:
                    action(**fields)
                with transaction.atomic():
                    current = authority.qualify("default", self.lo, self.actor, self.owner)
                with patch.object(commands, "qualify", side_effect=[current, "changed"]):
                    with self.assertRaises(CourseRefused, msg="A changed place still authorised the request."):
                        action(**fields)
        self.assertEqual(models.CurriculumVersion.objects.filter(curriculum__organisation=self.lo).count(), 3,
                         "A failed final check wrote a revision.")


class WorkingCopyTests(TransactionTestCase):
    setUp = cases.SessionCommandTests.setUp
    save = cases.SessionCommandTests.save
    leave = cases.SessionCommandTests.leave
    sibling = cases.SessionCommandTests.sibling

    def participant(self, scope):
        peer = fixtures.add_member(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=peer)
        ctx = dict(organism_uuid=self.lo.organism_id, circle_uuid=scope.circle)
        join = circle_commands.request_place(**ctx, credential=peer.credential, membership_uuid=member.membership_uuid,
                                             request_uuid=uuid4(), consent="Participate in this Circle",
                                             join_message=REASON)
        circle_commands.admit(**ctx, credential=self.actor.credential, request_uuid=join.request_uuid)
        return replace(scope, credential=peer.credential, identity=peer.identity_id, epoch=peer.access_epoch)

    def test_vacancy(self):
        """U7-WORK-01. A participant can read through a vacancy and write only after reseating."""
        first = commands.save_course(**self.save())
        peer = self.participant(self.scope)
        self.leave()
        query = dict(scope=peer, curriculum=first.curriculum, course=first.course, version=first.version)
        result = read_drafts(**query)
        self.assertIsNotNone(result, "The remaining member lost the draft.")
        self.assertFalse(result.has_coordinator, "The vacancy was not reported.")
        group, = result.curricula
        item, = group.courses
        self.assertEqual((result.owner, group.revision, item.position, item.title, item.saved_at),
                         (peer.circle, first.revision, 1, self.source.title, result.selected.saved_at),
                         "The working list did not match its owner, order or date.")
        self.assertIsNone(read_drafts(**(query | dict(scope=self.scope))), "A former participant read the draft.")
        edit = dict(scope=peer, course=first.course, request=uuid4(), expected=first.version,
                    reason="Clarify", source=replace(self.source, title="Second"))
        with self.assertRaises(CourseRefused, msg="The write state opened during a vacancy."):
            commands.editing_state(scope=peer, course=first.course)
        with self.assertRaises(CourseRefused, msg="A course changed during the vacancy."):
            commands.append_definition(**edit)
        circle_commands.recover_circle(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                                       circle_uuid=self.owner.circle_uuid, request_uuid=uuid4())
        self.assertTrue(read_drafts(**query).has_coordinator, "The reader missed the restored office.")
        saved = commands.append_definition(**edit)
        self.assertEqual(read_drafts(**(query | dict(version=saved.version))).selected.title,
                         "Second", "The same writer could not resume after recovery.")

    def test_exact(self):
        """U7-WORK-02. Writer, educator, text and time belong to the requested version."""
        peer = self.participant(self.scope)
        first = commands.save_course(**self.save(source=replace(self.source, educator=peer.identity)))
        second = commands.append_definition(scope=peer, course=first.course, expected=first.version,
                                            source=replace(self.source, title="Second"), reason="Clarify",
                                            request=uuid4())
        query = dict(scope=self.scope, course=first.course, version=first.version)
        names = {self.scope.identity: "Ada", peer.identity: "Ben"}
        old = read_drafts(**query, admitted_names=names).selected
        saved = models.CourseVersion.objects.get(lineage_reference=first.version)
        self.assertEqual((old.author, old.educator, old.title, old.saved_at),
                         ("Ada", "Ben", "First", saved.occurred_at), "The earlier credits or time changed.")
        newer = read_drafts(scope=peer, course=first.course, version=second.version, admitted_names=names).selected
        self.assertEqual((newer.author, newer.educator, newer.title), ("Ben", "Ada", "Second"),
                         "The new version borrowed the old credits.")
        hidden = read_drafts(**query).selected
        self.assertEqual((hidden.author, hidden.educator, hidden.educator_chosen), (None, None, True),
                         "A withheld name appeared or the choice was lost.")
        self.assertIsNone(read_drafts(**(query | dict(version="missing"))), "A missing version read the tip.")

    def test_boundaries(self):
        """U7-WORK-03. Neither a sibling participant nor an inactive Circle can open the list."""
        first = commands.save_course(**self.save())
        sibling = self.sibling()
        other = self.participant(sibling)
        for scope in (sibling, replace(other, circle=self.scope.circle), replace(self.scope, epoch=-1)):
            self.assertIsNone(read_drafts(scope=scope, curriculum=first.curriculum),
                              "A different scope read this list.")
        self.assertIsNone(read_drafts(scope=self.scope, curriculum=uuid4()), "An absent list was disclosed.")
        real = authority.active

        def closed(alias, table, obj, at):
            return False if table == "core_circle" else real(alias, table, obj, at)

        with patch.object(authority, "active", side_effect=closed):
            self.assertIsNone(read_drafts(scope=self.scope), "The closed-state check was bypassed.")
        self.leave()
        self.assertTrue(authority.unmanaged(self.lo, self.owner), "The owner still has a member.")
        self.assertIsNone(read_drafts(scope=self.scope), "An empty owner still opened.")

    def test_foreign_draft(self):
        """U7-WORK-04. A foreign founder gets the same answer as for a missing working copy."""
        first = commands.save_course(**self.save())
        _, person = fixtures.ordinary_birth(offering_choice="FREE")
        foreign = replace(self.scope, credential=person.credential, identity=person.identity_id,
                          epoch=person.access_epoch)
        self.assertIsNone(read_drafts(scope=foreign, course=first.course, version=first.version),
                          "A foreign founder saw private working text.")

    test_vacancy.ISOLATION_FULL_CAPTURE = True
    test_exact.ISOLATION_FULL_CAPTURE = True
    test_boundaries.ISOLATION_FULL_CAPTURE = True
    test_foreign_draft.ISOLATION_FULL_CAPTURE = True


class SuccessionChoiceTests(TransactionTestCase):
    setUp = cases.SessionCommandTests.setUp
    save = cases.SessionCommandTests.save
    leave = cases.SessionCommandTests.leave
    sibling = cases.SessionCommandTests.sibling
    topic = cases.SessionCommandTests.topic

    def motion(self):
        successor = self.sibling()
        first = commands.save_course(**self.save())
        self.leave()
        curriculum.transfer_permission(self, successor)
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
        presenter = people[1]
        scope = replace(self.scope, credential=presenter.credential, identity=presenter.identity_id,
                        epoch=presenter.access_epoch)
        self.query = dict(scope=scope, curriculum=first.curriculum, expected=first.revision,
                          new_circle=successor.circle, reason="Continue teaching")
        self.title = "Transfer teaching responsibility"
        self.proposal = transfers.succession_proposal(**self.query)
        self.assertTrue(self.proposal.vote_required, "The proposal missed the settings route.")
        journey, _, topic = self.topic(board, title=self.title, markdown=self.proposal.binding)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = motions.open_motion(journey, topic["version"], people)
        return journey, ballot, people

    def test_select(self):
        """U7-HAND-01. Select an exact carried vote by title and date and refuse an obsolete selection."""
        journey, ballot, people = self.motion()
        result = motions.settle(journey, ballot, people)
        listed = transfers.succession_proposal(**self.query)
        self.assertEqual(len(listed.choices), 1, "The eligible decision was missing or duplicated.")
        selected, = listed.choices
        result_id = UUID(str(result["post_uuid"]))
        record = cq_reads.result_post(credential=people[1].credential, organism_uuid=self.lo.organism_id,
                                      thread_uuid=journey["thread_uuid"], result_uuid=result_id, detail=True)
        self.assertEqual((selected.title, selected.decided_at, selected.vote),
                         (self.title, record["effective_at"], commands.Vote(journey["thread_uuid"], result_id)),
                         "The choice lost its title, decision date or binding.")
        self.assertFalse(transfers.succession_proposal(
            **(self.query | dict(reason="A different reason"))).choices, "Different words matched.")
        saved = commands.succeed(**self.query, vote=selected.vote, request=uuid4())
        row = models.CurriculumVersion.objects.get(lineage_reference=saved.revision)
        self.assertEqual(row.owner.circle_uuid, self.query["new_circle"], "The chosen vote did not move ownership.")
        with transaction.atomic():
            self.assertFalse(transfers._choices(self.query["scope"], self.lo, listed.binding),
                             "The applied decision was offered again.")
        with self.assertRaises(CourseRefused, msg="An obsolete proposal was offered again."):
            transfers.succession_proposal(**self.query)
        with self.assertRaises(CourseRefused, msg="A stale selection moved the curriculum again."):
            commands.succeed(**self.query, vote=selected.vote, request=uuid4())

    def test_pending_and_defeated(self):
        """U7-HAND-02. A pending ballot and its actual defeat confer no choice."""
        journey, ballot, people = self.motion()
        self.assertFalse(transfers.succession_proposal(**self.query).choices, "An open vote was offered.")
        result = motions.settle(journey, ballot, people, choices=["NOT_QUALIFIED"] * len(people))
        self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_VOTE", "The motion was not defeated.")
        self.assertFalse(transfers.succession_proposal(**self.query).choices, "A lost vote was offered.")

    def test_topic_admission(self):
        """U7-HAND-03. Even an admitted result cannot disclose a Topic when category access is refused."""
        journey, ballot, people = self.motion()
        motions.settle(journey, ballot, people)
        self.assertTrue(transfers.succession_proposal(**self.query).choices, "No positive admission control.")
        with patch.object(discussion_posts, "_category", side_effect=discussion.DiscussionUnavailable) as gate:
            self.assertFalse(transfers.succession_proposal(**self.query).choices,
                             "A result alone disclosed the Topic.")
            gate.assert_called_once()
        with patch.object(discussion_posts, "read_thread", return_value={"topic": {"title": None}}):
            self.assertFalse(transfers.succession_proposal(**self.query).choices,
                             "A withheld title became a choice.")

    def test_plain_words(self):
        """U7-HAND-04. The two Circle names, list and reason are separate from all evidence keys."""
        successor = self.sibling()
        first = commands.save_course(**self.save())
        self.leave()
        grant = curriculum.transfer_permission(self, successor)
        reason = "Keep the course available"
        proposal = transfers.succession_proposal(scope=self.scope, curriculum=first.curriculum,
                                                 expected=first.revision, new_circle=successor.circle,
                                                 reason=reason)
        row = models.CurriculumVersion.objects.get(lineage_reference=first.revision)
        after = models.Circle.objects.get(circle_uuid=successor.circle)
        for circle in (self.owner, after):
            with transaction.atomic():
                label, _ = full_name_and_short_label(owner_id=self.lo.pk, cut=support.database_now(),
                                                     circle=circle)
            self.assertIn(label, proposal.text, "The proposal omitted a Circle name.")
        for part in (row.name, reason):
            self.assertIn(part, proposal.text, "The proposal omitted the curriculum or reason.")
        keys = (self.lo.organism_id, first.curriculum, first.revision, self.scope.circle, successor.circle)
        for key in (*keys, grant):
            self.assertNotIn(str(key), proposal.text, "A binding key appeared in the proposed text.")
        self.assertEqual(proposal.binding, commands.succession_wording(*keys, reason, grant=grant), "The binding changed.")
        self.assertFalse(proposal.vote_required or proposal.choices, "The direct route offered a vote.")

    test_select.ISOLATION_FULL_CAPTURE = True
    test_pending_and_defeated.ISOLATION_FULL_CAPTURE = True
    test_topic_admission.ISOLATION_FULL_CAPTURE = True
    test_plain_words.ISOLATION_FULL_CAPTURE = True
