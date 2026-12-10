"""Exercise the release window one migration at a time, with the real dependent views."""
from uuid import uuid4

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from core.models import VoteResultIncident
from src.intevia.services import independent_suggestions
from tests import test_c500_independent as divided
from tests.s015_0021_support import current_applied_core_head, restore_migration_targets
from tests.test_uc2_pages import FIXTURE_HASHERS


HEADS = (
    "0137_joint_settlement_commit_proof",
    "0138_care_discussion_guidance",
    "0139_care_offer_uptake",
    "0140_late_payment_restart",
    "0141_vote_result_incident",
    "0142_release_c500_settlement",
)


def migrate(head):
    MigrationExecutor(connection).migrate([("core", head)])


@override_settings(PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ReleaseMigrationTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        self.addCleanup(restore_migration_targets, connection, current_applied_core_head(connection))

    def assert_views(self, head, child=None, signature=None):
        with connection.cursor() as cursor:
            cursor.execute("""SELECT DISTINCT dependent.relname FROM pg_depend d
                JOIN pg_rewrite r ON r.oid=d.objid JOIN pg_class dependent ON dependent.oid=r.ev_class
                WHERE d.classid='pg_rewrite'::regclass AND d.refobjid='public.c500_independent_words'::regclass
                  AND dependent.oid<>d.refobjid""")
            dependents = {row[0] for row in cursor.fetchall()}
            expected = {"c500_mandate_source", "c500_signature_evidence", "c500_policy_instruments"}
            self.assertEqual(dependents, expected, f"At {head} every dependent view should still be attached, got {dependents}.")
            queries = (
                ("SELECT alternative::text FROM public.c500_independent_words WHERE child=%s", child),
                ("SELECT mandate->>'policy' FROM public.c500_mandate_source WHERE thread_uuid=%s", child),
                ("SELECT signature::text FROM public.c500_signature_evidence WHERE signature=%s AND family='COPY'", signature),
                ("SELECT signature::text FROM public.c500_policy_instruments WHERE thread_uuid=%s AND family='COPY'", child),
            )
            for sql, key in queries:
                if child is None:
                    # Execute the view and count all rows on the empty database.
                    cursor.execute("SELECT count(*) FROM (" + sql.split(" WHERE ")[0] + ") AS view_rows")
                    rows = cursor.fetchall()
                    self.assertEqual(rows, [(0,)], f"At {head} the empty view should answer with zero rows, got {rows} for {sql}.")
                else:
                    cursor.execute(sql, [key])
                    rows = cursor.fetchall()
                    self.assertEqual(rows, [(str(signature),)],
                                     f"At {head} the installed view should resolve this signed alternative, got {rows} for {sql}.")
            cursor.execute("""SELECT public.c500_settlement_released('BUNDLED_BALLOT'),
                                     public.c500_settlement_released('PUBLISH_AND_ADOPT_POLICY')""")
            gate = cursor.fetchone()
            released = head == HEADS[-1]
            self.assertEqual(gate, (released, released), f"At {head} both settlement kinds should follow its release, got {gate}.")

    def traverse(self, child=None, signature=None):
        for head in (*reversed(HEADS), *HEADS[1:]):
            migrate(head)
            self.assert_views(head, child, signature)

    def test_each_empty_step_preserves_all_dependent_views(self):
        self.traverse()

    def test_each_step_retains_a_signed_alternative_and_protects_an_incident(self):
        writer, _, parent, split = divided.parts(self, put_parent_forward=False)
        source = parent | {"credential": writer.credential, "thread_uuid": split["policy_child"]}
        signature = uuid4()
        alternative = independent_suggestions.suggest(
            **source, version=divided.detail(source)["version"], request_uuid=signature,
            changed_words="[#approval] Two trustees review each proposed repair.", affirm=True)
        incident = VoteResultIncident.objects.create(reference=uuid4(), operation="ANSWER",
                                                     version=uuid4(), guard_class="database")
        identity = (incident.reference, incident.version)
        migrate(HEADS[-2])
        with self.assertRaisesMessage(RuntimeError, "Operator incidents still exist"):
            migrate(HEADS[-3])
        self.assert_views(HEADS[-2], alternative, signature)
        migrate(HEADS[-1])
        # Rehearse the older levels without discarding the protected operational record.
        with transaction.atomic():
            VoteResultIncident.objects.filter(pk=incident.pk).delete()
            self.traverse(alternative, signature)
            transaction.set_rollback(True)
        actual = list(VoteResultIncident.objects.values_list("reference", "version"))
        self.assertEqual(actual, [identity], f"The completed rollback rehearsal should preserve the exact incident, got {actual}.")
        self.assert_views(HEADS[-1], alternative, signature)
