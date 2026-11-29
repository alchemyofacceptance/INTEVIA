"""Real commit faults and competing commands on the two-part Board instrument."""
from contextlib import contextmanager
from functools import partial
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core.models import LibraryResourceVersion
from src.intevia.services import cq, cq_reads, discussion
from tests.test_c500_joint_settlement import approvals, joint_ready, settlement_trial
from tests.test_c500_policy_settlement import settle
from tests import test_cq_clarity as clarity_cases


# Counts before the final answer also capture any effects orphaned from the result.
EFFECT_TABLES = (
    "core_cqact", "core_livingorganismevent", "core_libraryresource", "core_libraryresourceversion",
    "core_libraryresourcetransition", "core_libraryresourceevidencereference",
    "core_libpolicyversion", "core_libauthorclaim", "core_libreleasepermission",
    "core_libpublicationfact", "core_organismlawending", "core_organismlawbinding",
    "core_c500paymentapproval",
)


def snapshot():
    query = "SELECT " + ",".join(f"(SELECT count(*) FROM public.{name}) AS {name}" for name in EFFECT_TABLES)
    return discussion._rows(query, [])[0]


@contextmanager
def fault(table, action, *, condition="true", operation="INSERT"):
    """A nontransactional sequence proves the selected fault was actually reached."""
    if table not in EFFECT_TABLES or operation not in ("INSERT", "UPDATE"):
        raise ValueError("Unrecognised fault target")
    with connection.cursor() as cur:
        cur.execute("CREATE TEMP SEQUENCE c500_fault_seen")
        cur.execute(f"""CREATE FUNCTION pg_temp.c500_fault() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF ({condition}) THEN PERFORM nextval('pg_temp.c500_fault_seen'); {action} END IF; RETURN NEW; END $$""")
        cur.execute(f"""CREATE TRIGGER zzz_test_c500_fault BEFORE {operation} ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION pg_temp.c500_fault()""")
    try:
        yield
    finally:
        with connection.cursor() as cur:
            cur.execute(f"DROP TRIGGER zzz_test_c500_fault ON public.{table}")
            cur.execute("DROP FUNCTION pg_temp.c500_fault()")
            cur.execute("SELECT is_called FROM pg_temp.c500_fault_seen")
            reached, = cur.fetchone()
            cur.execute("DROP SEQUENCE pg_temp.c500_fault_seen")
        if not reached:
            raise AssertionError(f"The fault on {table} was never reached")


FAULTS = (
    ("core_cqact", "NEW.operation='SETTLE'"),
    ("core_cqact", "NEW.operation='IMPLEMENT'"),
    ("core_livingorganismevent", "NEW.action='RECORD_CQ' AND EXISTS(SELECT FROM public.core_cqact a WHERE a.act_uuid=NEW.event_uuid AND a.operation='SETTLE')"),
    ("core_livingorganismevent", "NEW.action='RECORD_CQ' AND EXISTS(SELECT FROM public.core_cqact a WHERE a.act_uuid=NEW.event_uuid AND a.operation='IMPLEMENT')"),
    ("core_libraryresource", "NEW.state='draft'"),
    ("core_libraryresource", "NEW.state='published'"),
    ("core_libraryresourceversion", "true"),
    ("core_libraryresourcetransition", "NEW.command='create_library_resource_version'"),
    ("core_libraryresourceevidencereference", "NEW.reference_type='version_creation'"),
    ("core_libpolicyversion", "true"),
    ("core_libauthorclaim", "NEW.held_proof IS NOT NULL"),
    ("core_libauthorclaim", "NEW.inherited_from IS NOT NULL"),
    ("core_libreleasepermission", "true"),
    ("core_libraryresourcetransition", "NEW.command='publish_library_resource'"),
    ("core_libraryresourceevidencereference", "NEW.reference_type='lifecycle_transition'"),
    ("core_libpublicationfact", "true"),
    ("core_organismlawending", "true"),
    ("core_organismlawbinding", "true"),
    ("core_c500paymentapproval", "true"),
)


class JointProofTests(TransactionTestCase):
    def test_fault_at_each_child_leaves_the_complete_old_record_then_retries_once(self):
        signed, scope, last, _, _ = joint_ready(self)
        before = snapshot()
        with settlement_trial():
            for table, condition in FAULTS:
                with self.subTest(table=table, condition=condition):
                    with fault(table, "RETURN NULL;", condition=condition,
                               operation="UPDATE" if table=="core_libraryresource" else "INSERT"):
                        with self.assertRaises((DatabaseError, cq.CQRefused)):
                            cq.answer(**last)
                    self.assertEqual(snapshot(), before)
                    self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)
                    resource = LibraryResourceVersion.objects.get(pk=signed["head"]).resource
                    self.assertEqual((resource.current_version_id, resource.state), (signed["head"], "published"))
            answer = cq.answer(**last)
            self.assertEqual(cq.answer(**last), answer)
        self.assertEqual(len(approvals(scope)), 1)
        self.assertEqual(len(settle(scope)), 1)

    def test_reverse_proof_refuses_a_different_recorded_time(self):
        _, scope, last, _, _ = joint_ready(self)
        before = snapshot()
        with settlement_trial(), fault("core_c500paymentapproval",
                "NEW.recorded_at:=NEW.recorded_at+interval '1 second'; RETURN NEW;"):
            with self.assertRaises((DatabaseError, cq.CQRefused)) as wrong_time:
                cq.answer(**last)
        self.assertIn("CQ_COMPLETE", str(wrong_time.exception.__cause__ or wrong_time.exception))
        self.assertEqual(snapshot(), before)
        self.assertEqual(settle(scope), [])

    def test_populated_downgrade_preserves_the_commit_proof_and_both_release_gates(self):
        _, scope, last, _, _ = joint_ready(self)
        with settlement_trial():
            cq.answer(**last)
        before, gates_before = approvals(scope), release_gates()
        self.assertEqual(len(before), 1)
        # 0138 can descend while its receipt table is empty. Roll the entire
        # rehearsal back when 0137 refuses, so the test keeps the received head.
        with self.assertRaisesMessage(RuntimeError, "Reversal would remove the commit proof"), transaction.atomic():
            MigrationExecutor(connection).migrate([("core", "0136_ordered_joint_settlement")])
        self.assertEqual(approvals(scope), before)
        gates_after = release_gates()
        self.assertEqual(gates_after, gates_before,
                         f"Refused populated downgrade should preserve release settings {gates_before}. Got {gates_after}.")

    def competing_revisions(self, *, newer_first):
        signed, first, last1, _, _ = joint_ready(self)
        revision = signed | {"request_uuid": uuid4(), "wording": "[#approval] Obtain two quotations."}
        with patch("tests.test_c500_bundle.reviewed", return_value=revision):
            _, second, last2, _, _ = joint_ready(self, edited=True)
        winner, loser = (second, first) if newer_first else (first, second)
        admitted, stale_command = (last2, last1) if newer_first else (last1, last2)
        with settlement_trial():
            _, waiting = clarity_cases.CQClarityTests.contended_commands(self, partial(cq.answer, **admitted),
                                                          partial(cq.answer, **stale_command))
            receipt = waiting.result(timeout=15)
            self.assertEqual(cq.answer(**stale_command), receipt)
        carried, = settle(winner)
        stale, = settle(loser)
        self.assertEqual(carried["facts"]["disposition"], "APPLIED")
        self.assertEqual((stale["facts"]["disposition"], stale["facts"]["settlement_row"]), ("NO_EFFECT", "03"))
        child, = approvals(winner)
        self.assertEqual(child["wording"], "Approve £94 for the repair.\nKeep both quotations." if newer_first
                         else "Approve the £84 door repair.")
        self.assertEqual(approvals(loser), [])

    def test_first_bundle_competes_for_the_common_predecessor(self):
        self.competing_revisions(newer_first=False)

    def test_second_bundle_competes_for_the_common_predecessor(self):
        self.competing_revisions(newer_first=True)

    def nomination_contests(self, *, nomination_first):
        from django.db import transaction
        from tests import s015_0021_support as fixtures
        from tests import test_sr_office_guards as offices
        from tests.test_c500_law_plan import office_payment
        office = {}

        def start_with_office(case):
            fields, scope, opening, records = office_payment(case)
            office.update(records)
            return fields, scope, opening

        with patch("tests.test_c500_pair_clarity.payment", side_effect=start_with_office):
            _, scope, last, _, _ = joint_ready(self)
        fx, role = office["fixture"], office["definition"]
        tag = uuid4().hex
        with transaction.atomic(), connection.cursor() as cur:
            member, _, membership_uuid = offices._add_member(cur, fx.ids, tag, fixtures.database_now())

        def nominate():
            with transaction.atomic(), connection.cursor() as cur:
                return offices._propose(cur, fx.ids, proposer_id=fx.actor.pk, proposer_membership_id=fx.ids["membership"],
                    nominee_membership_id=member, nominee_membership_uuid=membership_uuid,
                    definition_id=role.pk, definition_uuid=role.role_uuid, at=fixtures.database_now(), tag=tag)

        answer = partial(cq.answer, **last)
        first, second = (nominate, answer) if nomination_first else (answer, nominate)
        with settlement_trial():
            _, waiter = clarity_cases.CQClarityTests.contended_commands(self, first, second)
            waiter.result(timeout=20)
        result, = settle(scope)
        if nomination_first:
            self.assertEqual((result["facts"]["disposition"], result["facts"]["settlement_row"]), ("NO_EFFECT", "08"))
            self.assertEqual(approvals(scope), [])
        else:
            self.assertEqual(result["facts"]["disposition"], "APPLIED")
            self.assertEqual(len(approvals(scope)), 1)

    def test_pending_nomination_precedes_final_answer(self):
        self.nomination_contests(nomination_first=True)

    def test_final_answer_precedes_nomination(self):
        self.nomination_contests(nomination_first=False)

    def stand_down_contests(self, *, stand_down_first):
        from core.models import Circle, CircleStateEvent, Identity
        from tests import committee_support
        _, scope, last, _, _ = joint_ready(self)
        board = Circle.objects.select_related("parent_organism__founder_identity").get(circle_uuid=scope["circle_uuid"])
        general = {"organism_uuid": scope["organism_uuid"], "credential": board.parent_organism.founder_identity.credential}
        general_board = discussion._board_id(scope["organism_uuid"], None)
        opened = CircleStateEvent.objects.get(circle=board, action="ACTIVATE")
        instrument = cq.stand_down_attachment(organism_uuid=scope["organism_uuid"], circle_uuid=board.circle_uuid,
                                             lifecycle_uuid=opened.event_uuid, board_uuid=general_board)
        journey = committee_support.start(clarity_cases.CQClarityTests(), general, instrument)
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        people = discussion._rows("SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement()) ORDER BY person", [ballot])
        self.assertEqual(len(people), 3)
        for index, person in enumerate(people):
            down = journey | dict(credential=Identity.objects.get(pk=person["person"]).credential,
                                  ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
            if index < 2:
                cq.answer(**down)
        first, second = (down, last) if stand_down_first else (last, down)
        with settlement_trial():
            _, other = clarity_cases.CQClarityTests.contended_commands(self, partial(cq.answer, **first), partial(cq.answer, **second))
            if stand_down_first:
                with self.assertRaises(discussion.DiscussionUnavailable):
                    other.result(timeout=20)
            else:
                other.result(timeout=20)
        down_result, = settle(journey)
        self.assertEqual(down_result["facts"]["disposition"], "APPLIED")
        self.assertEqual(len(approvals(scope)), int(not stand_down_first))
        if stand_down_first:
            self.assertEqual(discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE act_uuid=%s", [last["request_uuid"]]), [])
            self.assertFalse(any(row["facts"].get("disposition") == "APPLIED" for row in settle(scope)))
        else:
            carried, = settle(scope)
            self.assertEqual(carried["facts"]["disposition"], "APPLIED")

    def test_stand_down_precedes_the_joint_result(self):
        self.stand_down_contests(stand_down_first=True)

    def test_joint_result_precedes_stand_down(self):
        self.stand_down_contests(stand_down_first=False)

    def test_foreign_binding_and_another_genuine_result_fail_reverse_verification(self):
        signed, scope, last, _, _ = joint_ready(self)
        foreign, _, _, _, _ = joint_ready(self)
        self.assertNotEqual(signed["organism_uuid"], foreign["organism_uuid"])
        earlier, = discussion._rows("""SELECT act_uuid FROM public.core_cqact WHERE organism_id=(
              SELECT id FROM public.core_livingorganism WHERE organism_id=%s) AND operation='SETTLE'
              ORDER BY ordinal LIMIT 1""", [scope["organism_uuid"]])
        before = snapshot()
        with settlement_trial():
            for key, value in (("binding_id", foreign["binding"]), ("result", earlier["act_uuid"])):
                with self.subTest(key=key):
                    with fault("core_c500paymentapproval", f"NEW.{key}:='{value}'::uuid; RETURN NEW;"):
                        with self.assertRaises((DatabaseError, cq.CQRefused)) as refused:
                            cq.answer(**last)
                    self.assertIn("CQ_COMPLETE", str(refused.exception.__cause__ or refused.exception))
                    self.assertEqual(snapshot(), before)
                    self.assertEqual(settle(scope), [])

    def test_simultaneous_retry_and_conflicting_reuse_leave_one_approval(self):
        _, scope, last, _, _ = joint_ready(self)
        final = partial(cq.answer, **last)
        with settlement_trial():
            saved, retried = clarity_cases.CQClarityTests.contended_commands(self, final, final)
            self.assertEqual(retried.result(timeout=15), saved)
            after = snapshot()
            with self.assertRaises(discussion.DiscussionRefused):
                cq.answer(**(last | {"choice": "NOT_QUALIFIED"}))
        self.assertEqual(snapshot(), after)
        self.assertEqual(len(approvals(scope)), 1)
        self.assertEqual(len(settle(scope)), 1)

    def test_scheduled_coordinator_expiry_crosses_the_deferred_commit(self):
        from datetime import timedelta
        from django.db import transaction
        from core import models
        from intevia.test_postgresql_backend import clock
        from src.intevia.services.organism_role_service import OrganismRoleService
        from tests import cq_authority_support as boards, s015_0021_support as fixtures
        from tests.test_c500_recovery import RecoveryBallotTests
        from tests.test_sr_office_actions import SROfficeActionTests

        expiry = fixtures.database_now() + timedelta(hours=4)
        board = boards.ordinary(3, board=True)
        owner = board[0]
        with patch.object(boards, "ordinary", return_value=board):
            _, successor = RecoveryBallotTests.board_and_coordinator(self, until=expiry)
            _, scope, last, _, _ = joint_ready(self)
        founder_seat = models.ContextualRoleAssignment.objects.get(membership__living_organism=owner,
            membership__identity=owner.founder_identity, role_definition__scope="LIVING_ORGANISM",
            role_definition__code="COORDINATOR", state="ACTIVE")
        OrganismRoleService(authority=boards.authority(), clock=fixtures.database_now).transition_assignment(
            SROfficeActionTests()._transition_command(founder_seat, "END", owner.founder_identity))
        clock.advance_to(expiry - timedelta(seconds=6))
        def seats():
            row, = discussion._rows("""SELECT public.circle_lo_office(%s,%s,t.cut,t.cut) AS seat
                FROM (SELECT public.intevia_clock_statement() AS cut) t""", [owner.pk, successor.pk])
            return row["seat"]
        with settlement_trial(), transaction.atomic():
            self.assertIsNotNone(seats())
            cq.answer(**last)
            child, = approvals(scope)
            self.assertLess(child["effective_at"], expiry)
            # Time passes naturally in the open transaction. The test clock may only be advanced outside it.
            discussion._rows("""SELECT pg_sleep(greatest(0,extract(epoch FROM
                (%s::timestamptz-public.intevia_clock_instant())))+0.1) AS waited""", [expiry])
            self.assertIsNone(seats())
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertEqual(len(approvals(scope)), 1)

    def test_departed_signer_keeps_the_original_declaration_and_a_different_trustee_enters(self):
        from core import models
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        from src.intevia.services.organism_authority import S015Authority
        from tests import cq_authority_support as boards, test_c1b_departure as departures
        from tests import s015_0021_support as fixtures
        from tests.test_c500_recovery import RecoveryBallotTests

        four, _ = RecoveryBallotTests.board_and_coordinator(self)
        owner = four[0]
        with patch.object(boards, "ordinary", return_value=four):
            signed, scope, last, _, _ = joint_ready(self, skip_signer=True)
        signer = owner.founder_identity
        membership = models.OrganismMembership.objects.get(identity=signer, living_organism=owner)
        leave = departures.memberships.OrganismMembershipService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=fixtures.database_now)
        leave.leave_organism(departures.DepartureTests().command(membership))
        with settlement_trial():
            cq.answer(**last)
        child, = approvals(scope)
        result, = settle(scope)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        row, = discussion._rows("""SELECT claim.author_id,claim.actor_id,claim.held_proof->>'signature' AS signature,
                    claim.held_proof->>'epoch' AS epoch,h.author_epoch,h.author_id AS signed_by,h.signed_at,
                    claim.held_proof->>'signed_at' AS proof_time
             FROM public.core_libauthorclaim claim JOIN public.core_heldpolicyproposal h
                ON claim.held_proof->>'signature'=h.request_uuid::text
             WHERE claim.version_id=%s AND claim.held_proof IS NOT NULL""", [child["law_version"]])
        from datetime import datetime
        self.assertEqual(row["signature"], str(signed["request_uuid"]))
        self.assertEqual((row["author_id"], row["signed_by"], row["actor_id"]),
                         (signer.pk, signer.pk, last["credential"].intevia_identity.pk))
        self.assertNotEqual(row["actor_id"], row["author_id"])
        self.assertEqual(datetime.fromisoformat(row["proof_time"]), row["signed_at"])
        self.assertEqual(int(row["epoch"]), row["author_epoch"])

    def executor_epoch_contests(self, *, restriction_first):
        from core.models import Identity, IdentityTransition
        from src.intevia.services.identity_service import IdentityLifecycleService
        _, scope, last, _, _ = joint_ready(self)
        person = Identity.objects.get(credential=last["credential"])
        before = person.access_epoch
        restrict = partial(IdentityLifecycleService.change_access, identity_id=person.identity_id,
            action=IdentityTransition.Action.RESTRICT, requesting_actor=person,
            authority_reference="fixture:restriction", technical_executor="identity-service",
            evidence_reference="fixture:joint-vote-epoch", reason_category=IdentityTransition.ReasonCategory.HUMAN_REQUEST,
            correlation_id=uuid4())
        answer = partial(cq.answer, **last)
        first, second = (restrict, answer) if restriction_first else (answer, restrict)
        with settlement_trial():
            _, future = clarity_cases.CQClarityTests.contended_commands(self, first, second)
            if restriction_first:
                with self.assertRaises(discussion.DiscussionUnavailable):
                    future.result(timeout=20)
            else:
                future.result(timeout=20)
        person.refresh_from_db()
        self.assertEqual(person.access_epoch, before+1)
        if restriction_first:
            self.assertEqual(settle(scope), [])
            self.assertEqual(approvals(scope), [])
        else:
            receipt, = approvals(scope)
            enterer, = discussion._rows("SELECT actor_epoch FROM public.core_cqact WHERE act_uuid=%s",
                                        [receipt["implementation"]])
            self.assertEqual(enterer["actor_epoch"], before)

    def test_executor_restriction_precedes_last_answer(self):
        self.executor_epoch_contests(restriction_first=True)

    def test_last_answer_precedes_executor_restriction(self):
        self.executor_epoch_contests(restriction_first=False)

    def test_interrupted_writes_return_the_database_failure_and_retry_once(self):
        signed, scope, last, _, _ = joint_ready(self)
        before = snapshot()
        interrupt = "RAISE EXCEPTION USING ERRCODE='40001', MESSAGE='test settlement interruption';"
        with settlement_trial():
            for table, condition in FAULTS:
                with self.subTest(table=table, condition=condition):
                    operation = "UPDATE" if table == "core_libraryresource" else "INSERT"
                    with fault(table, interrupt, condition=condition, operation=operation):
                        with self.assertRaises(DatabaseError) as aborted:
                            cq.answer(**last)
                    self.assertEqual(aborted.exception.__cause__.diag.sqlstate, "40001")
                    self.assertEqual(snapshot(), before)
                    self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)
                    resource = LibraryResourceVersion.objects.get(pk=signed["head"]).resource
                    self.assertEqual((resource.state, resource.current_version_id), ("published", signed["head"]))
            original = cq.answer(**last)
            self.assertEqual(cq.answer(**last), original)
        self.assertEqual(len(settle(scope)), 1)
        self.assertEqual(len(approvals(scope)), 1)

    # These transaction cases use independent connections, temporary triggers or explicit commit probes.
    ISOLATION_FULL_CAPTURE = True


def release_gates():
    return discussion._rows("""SELECT public.c500_settlement_released('PUBLISH_AND_ADOPT_POLICY') AS policy,
                                      public.c500_settlement_released('BUNDLED_BALLOT') AS bundle""")
