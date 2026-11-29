"""Exercise the internal Policy writer and the real transaction that proves its effects."""
from contextlib import contextmanager
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from core.models import Identity, LibraryResourceVersion
from src.intevia.services import cq, cq_reads, discussion, library_policy, policy_proposals
from tests.s015_0021_support import migrate_to_target_with_restore
from tests.test_c500_mandates import read_mandate
from tests.test_c500_signature import reviewed


@contextmanager
def policy_trial():
    """Install a database-owner-only test gate and restore the exact production body."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.c500_settlement_released(text)'::regprocedure)")
        original, = cursor.fetchone()
        cursor.execute(original.replace("SELECT false", "SELECT kind='PUBLISH_AND_ADOPT_POLICY'"))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(original)


def ready(case, choice="QUALIFIED", *, leave_founder_out=False):
    signed = reviewed(case)
    thread = policy_proposals.start_revision(title="Revision for vote", **signed)
    scope = {key: signed[key] for key in ("credential", "organism_uuid", "circle_uuid")}
    scope["thread_uuid"] = thread
    opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [thread])
    cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(scope))
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**scope)["ballot"]
    people = discussion._rows("SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement()) ORDER BY person", [ballot])
    people = voting_members(case, signed, people, leave_founder_out)
    for person in people:
        command = scope | dict(credential=Identity.objects.get(pk=person["person"]).credential,
                               ballot_uuid=ballot, request_uuid=uuid4(), choice=choice)
        if person != people[-1]:
            cq.answer(**command)
    return signed, scope, command


def settle(scope):
    return discussion._rows("SELECT act_uuid,facts FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE'", [scope["thread_uuid"]])


class PolicySettlementTests(TransactionTestCase):
    def test_carry_mints_publishes_adopts_and_replay_preserves_one_effect(self):
        signed, scope, last = ready(self)
        before = LibraryResourceVersion.objects.count()
        with policy_trial():
            answer = cq.answer(**last)
            self.assertEqual(cq.answer(**last), answer)
        row, = settle(scope)
        self.assertEqual(row["facts"]["disposition"], "APPLIED")
        plan = row["facts"]["domain_plan"]
        self.assertEqual(LibraryResourceVersion.objects.count(), before + 1)
        made = LibraryResourceVersion.objects.get(pk=plan["version"])
        self.assertEqual((made.content, made.predecessor_id), (signed["wording"], signed["head"]))
        facts, = discussion._rows("""SELECT v.author_ids, v.actor_id, f.version_id, b.binding_uuid, e.successor_id
            FROM public.core_libpolicyversion v JOIN public.core_libpublicationfact f ON f.version_id=v.version_id
            JOIN public.core_organismlawbinding b ON b.version_id=v.version_id
            JOIN public.core_organismlawending e ON e.successor_id=b.binding_uuid
            WHERE v.version_id=%s""", [made.pk])
        self.assertEqual(facts["author_ids"], signed["author_ids"])
        self.assertNotIn(facts["actor_id"], signed["author_ids"])
        self.assertEqual(facts["successor_id"], row["act_uuid"])

    def test_stale_predecessor_leaves_count_and_no_successor(self):
        signed, scope, last = ready(self)
        first = LibraryResourceVersion.objects.select_related("resource").get(pk=signed["head"])
        existing = library_policy.draft_policy(credential=signed["credential"], organism_uuid=signed["organism_uuid"],
            resource_reference=first.resource.resource_id, content="Intervening draft", authors=[first.created_by.identity_id],
            predecessor_version_id=first.pk, request_uuid=uuid4())
        before = LibraryResourceVersion.objects.count()
        with policy_trial():
            cq.answer(**last)
        row, = settle(scope)
        self.assertEqual(row["facts"]["disposition"], "NO_EFFECT")
        self.assertEqual(row["facts"]["settlement_row"], "03")
        first.resource.refresh_from_db()
        self.assertEqual((first.resource.current_version_id, LibraryResourceVersion.objects.count()), (existing.pk, before))

    def test_rejected_vote_leaves_no_policy_version(self):
        _, scope, last = ready(self, "NOT_QUALIFIED")
        before = LibraryResourceVersion.objects.count()
        with policy_trial():
            cq.answer(**last)
        row, = settle(scope)
        self.assertEqual(row["facts"]["disposition"], "NO_AUTHORITY")
        self.assertEqual(LibraryResourceVersion.objects.count(), before)

    def test_unreleased_writer_refuses_without_recording_the_last_answer(self):
        migrate_to_target_with_restore(self, ("core", "0141_vote_result_incident"))
        _, scope, last = ready(self)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)

    def test_suppressed_binding_rolls_back_last_answer_and_all_policy_writes(self):
        from django.db import DatabaseError

        signed, scope, last = ready(self)
        before = LibraryResourceVersion.objects.count()
        with connection.cursor() as cursor:
            cursor.execute("""CREATE FUNCTION pg_temp.skip_binding() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN RETURN NULL; END $$""")
            cursor.execute("""CREATE TRIGGER zz_test_c500_missing_binding BEFORE INSERT
                ON public.core_organismlawbinding FOR EACH ROW EXECUTE FUNCTION pg_temp.skip_binding()""")
        try:
            with policy_trial(), self.assertRaises((DatabaseError, cq.CQRefused)):
                cq.answer(**last)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER zz_test_c500_missing_binding ON public.core_organismlawbinding")
                cursor.execute("DROP FUNCTION pg_temp.skip_binding()")
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq_reads.vote_status(**scope)["participated"], 2)
        first = LibraryResourceVersion.objects.select_related("resource").get(pk=signed["head"])
        self.assertEqual((first.resource.current_version_id, LibraryResourceVersion.objects.count()), (first.pk, before))


def voting_members(case, signed, people, leave_founder_out):
    if leave_founder_out:
        case.assertEqual(len(people), 4)
        people = [row for row in people if row["person"] not in signed["author_ids"]]
    case.assertEqual(len(people), 3)
    return people
