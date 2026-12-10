# Source tests/test_c183_care_account.py lines 3-3 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import re
r'''
import re
'''

# Source tests/test_c183_care_account.py lines 4-4 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import sha256
r'''
from hashlib import sha256
'''

# Source tests/test_c183_care_account.py lines 10-10 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import Group
r'''
from django.contrib.auth.models import Group, User
'''

# Source tests/test_c183_care_account.py lines 14-14 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_c183_care_account.py lines 17-18 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import pg_sql
r'''
from psycopg import sql as pg_sql

'''

# Source tests/test_c183_care_account.py lines 19-19 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import models
r'''
from core import models
'''

# Source tests/test_c183_care_account.py lines 85-89 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# setUp
r'''
    def setUp(self):
        self.executor = MigrationExecutor(connection)
        self.edge = self.executor.loader.get_migration("core", "0113_care_system_account")
        self.parent = self.executor.loader.project_state(self.edge.dependencies)

'''

# Source tests/test_c183_care_account.py lines 136-145 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_occupied_username_refuses_before_any_write
r'''
    def test_occupied_username_refuses_before_any_write(self):
        self.check_name_collisions(
            (
                ("person", "username", "auth_user"),
                ("credential", "username", "auth_user"),
                ("identity", "username", "core_identity"),
                ("resolution", "username", "core_identityresolution"),
            )
        )

'''

# Source tests/test_c183_care_account.py lines 146-153 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_occupied_display_name_refuses_before_any_write
r'''
    def test_occupied_display_name_refuses_before_any_write(self):
        self.check_name_collisions(
            (
                ("identity display", "display name", "core_identity"),
                ("resolution display", "display name", "core_identityresolution"),
            )
        )

'''

# Source tests/test_c183_care_account.py lines 154-162 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# unapply_unused_care_account
r'''
    def unapply_unused_care_account(self):
        # 0138 extends 0113's writer and gateway. Restore their pinned definitions
        # before reversing an unused account. TestCase rolls back both DDL changes.
        uptake = self.executor.loader.get_migration("core", "0139_care_offer_uptake")
        self.executor.unapply_migration(self.executor.loader.project_state(uptake.dependencies), uptake)
        writer = self.executor.loader.get_migration("core", "0138_care_discussion_guidance")
        self.executor.unapply_migration(self.executor.loader.project_state(writer.dependencies), writer)
        self.executor.unapply_migration(self.parent, self.edge)

'''

# Source tests/test_c183_care_account.py lines 163-230 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# check_name_collisions
r'''
    def check_name_collisions(self, cases):
        self.unapply_unused_care_account()
        for namespace, kind, table in cases:
            with self.subTest(namespace=namespace), transaction.atomic():
                # Isolate each location before deferred checks. Roll back each fixture.
                user = User.objects.create_user("CaRe" if namespace in {"person", "credential"} else "human")
                human = uuid4()
                canonical = {"person": "care", "identity": "CaRe"}.get(namespace, "human")
                name = {"person": "care", "resolution": "cArE"}.get(namespace, "human")
                ident_pk = query(
                    """
                    INSERT INTO public.core_identity
                    (identity_id,credential_id,display_name,canonical_username,access_state,access_epoch,created_at,updated_at)
                    VALUES (%s,%s,%s,%s,'active',0,public.intevia_clock_statement(),
                            public.intevia_clock_statement()) RETURNING id
                """,
                    [
                        human,
                        user.pk,
                        " ＣＡＲＥ " if namespace == "identity display" else "Fixture person",
                        canonical,
                    ],
                )[0][0]
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO public.core_identityresolution
                        (identity_id, credential_link, display_name, canonical_username)
                        VALUES (%s,%s,%s,%s)
                    """,
                        [
                            ident_pk,
                            user.pk,
                            " ＣａＲｅ " if namespace == "resolution display" else "Fixture person",
                            name,
                        ],
                    )
                before = account_counts()
                writes = []

                def observe(execute, sql, params, many, context, writes=writes):
                    if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "ALTER")):
                        writes.append(sql.split()[0])
                    return execute(sql, params, many, context)

                with (
                    connection.execute_wrapper(observe),
                    self.assertRaises(
                        RuntimeError, msg="An occupied name must stop the upgrade before any write."
                    ) as refusal,
                ):
                    self.executor.apply_migration(self.parent, self.edge)
                self.assertEqual(
                    str(refusal.exception),
                    COLLISION.format(kind=kind, table=table),
                    "The refusal must tell the operator to resolve the occupied name by hand.",
                )
                self.assertEqual(
                    (writes, account_counts()),
                    ([], before),
                    "A collision must leave every record untouched and issue no write.",
                )
                self.assertFalse(
                    Identity.objects.filter(identity_id=PUBLIC_ID).exists(),
                    "An occupied name must never be adopted as the CARE identity.",
                )
                transaction.set_rollback(True)

'''

# Source tests/test_c183_care_account.py lines 231-264 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_empty_reverse_removes_only_the_triplet_and_reinstalls
r'''
    def test_empty_reverse_removes_only_the_triplet_and_reinstalls(self):
        old = care()
        self.unapply_unused_care_account()
        self.assertFalse(
            Identity.objects.filter(identity_id=PUBLIC_ID).exists(),
            "Reversing the empty migration must remove CARE's identity.",
        )
        self.assertFalse(
            User.objects.filter(pk=old.credential_id).exists(),
            "Reversing the empty migration must remove CARE's linked credential.",
        )
        self.assertEqual(resolution(old), [], "Reversing must remove CARE's name record.")
        self.assertEqual(
            query(
                "SELECT identity_id FROM public.core_identityresolutionsevered WHERE identity_id=%s", [old.pk]
            ),
            [],
            "Removing CARE must leave no severance record.",
        )
        self.assertEqual(
            query("""SELECT tgenabled FROM pg_catalog.pg_trigger
                                  WHERE tgrelid='public.core_identityresolution'::regclass
                                  AND tgname='s015_0022_resolution_severance'"""),
            [("O",)],
            "The severance recorder must be enabled again at the previous head.",
        )
        self.executor.apply_migration(self.parent, self.edge)
        restored = care()
        self.assertEqual(
            resolution(restored),
            [("care", "CARE", restored.credential_id)],
            "Reinstalling must restore the name and credential under the same public identity.",
        )

'''

# Source tests/test_c183_care_account.py lines 265-299 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# assert_reverse_preflight
r'''
    def assert_reverse_preflight(self, expected):
        from tests.test_office_record_guards import change_verbs

        def snapshot():
            return query("""
                SELECT i.id, u.id, r.identity_id, r.credential_link, t.tgenabled,
                       (SELECT count(*) FROM public.core_identityresolutionsevered WHERE identity_id=i.id),
                       EXISTS (SELECT FROM django_migrations WHERE app='core' AND name='0113_care_system_account')
                  FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                  LEFT JOIN public.core_identityresolution r ON r.identity_id=i.id
                  JOIN pg_trigger t ON t.tgrelid='public.core_identityresolution'::regclass
                       AND t.tgname='s015_0022_resolution_severance'
                 WHERE i.identity_id=%s
            """, [PUBLIC_ID])

        def observe(execute, statement, params, many, context):
            text = statement.as_string(connection.connection) if isinstance(statement, pg_sql.Composable) else statement
            # A locking SELECT is a read. Scan the rest, including DDL and the body of a write CTE.
            writes = change_verbs(re.sub(r"\bFOR (?:NO KEY )?UPDATE\b", "", text, flags=re.IGNORECASE))
            self.assertEqual(writes, [], "The reverse must refuse before issuing any data or schema change.")
            return execute(statement, params, many, context)

        before = snapshot()
        self.assertEqual([(row[4], row[6]) for row in before], [("O", True)],
                         "The recorder must be enabled and 0113 applied before the reverse.")
        with connection.execute_wrapper(observe):
            try:
                self.executor.unapply_migration(self.parent, self.edge)
            except (RuntimeError, TypeError) as exc:
                outcome = (type(exc), str(exc))
            else:
                outcome = (None, "reversed")
        self.assertEqual(outcome, (RuntimeError, expected), "The reverse must give the ruled preflight refusal.")
        self.assertEqual(snapshot(), before, "The triplet, severance record, recorder and ledger must be preserved.")

'''

# Source tests/test_c183_care_account.py lines 300-309 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_reverse_refuses_a_reference_before_pausing_the_recorder
r'''
    def test_reverse_refuses_a_reference_before_pausing_the_recorder(self):
        ident = care()
        group = Group.objects.create(name="migration reference witness")
        ident.credential.groups.add(group)
        self.assert_reverse_preflight(REFERENCE_REFUSAL)
        self.assertTrue(
            care().credential.groups.filter(pk=group.pk).exists(),
            "A refused reverse must keep the dependent record intact.",
        )

'''

# Source tests/test_c183_care_account.py lines 310-390 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_reverse_refuses_each_non_fk_reference
r'''
    def test_reverse_refuses_each_non_fk_reference(self):
        from src.intevia.services.command_intake import (
            FINGERPRINT_SCHEMA,
            INSERT_COMMAND_INTAKE_SQL,
        )
        from src.intevia.services.organism_authority import (
            authority_target_fingerprint,
            canonical_json_bytes,
        )
        from tests.test_law_records import Document

        ident = care()
        human = register_test_learner(username="tb2-reference-reader")
        stamp = database_now()
        event = models.Event.objects.create(event_id="tb2-event", title="Reference fixture", owner=human, created_at=stamp)
        doc = Document(human)
        link = models.EventResourceRelationship.objects.create(
            relationship_id="tb2-link", event=event, library_resource=doc.resource, created_at=stamp,
        )
        assertion = models.EventResourceAssertion.objects.create(
            relationship=link, revision=1, library_resource_version=doc.first, purpose="REFERENCE",
            state="CURRENT", created_by=human, actor_access_epoch=human.access_epoch, created_at=stamp,
        )
        transition = models.EventResourceRelationshipTransition.objects.create(
            relationship=link, sequence=1, action="CREATE", resulting_assertion=assertion,
            actor=human, actor_access_epoch=human.access_epoch, authority_scope="create",
            event_authority_reference="tb2-authority", event_authority_evaluated_at=stamp,
            request_reference="tb2-request", consumer_reference="tb2-consumer", idempotency_key="tb2-link",
            payload_fingerprint=sha256(b"tb2-link").hexdigest(), transaction_reference=uuid4(), occurred_at=stamp,
        )
        link.head_assertion = assertion
        link.save(update_fields=["head_assertion"])

        def evidence(field):
            payload = b'{"result":"QUALIFIED"}'
            return models.EventResourceRelationshipEvidence.objects.create(
                transition=transition, kind="EVENT_AUTHORITY", schema_id="tb2", schema_version=1,
                canonicalization="json", result="QUALIFIED", determination_reference="tb2-determination",
                policy_reference="tb2-policy", canonical_payload=payload, payload_sha256=sha256(payload).hexdigest(),
                evaluated_at=stamp, **{field: PUBLIC_ID},
            )

        def intake(_field):
            pk, _ = query(INSERT_COMMAND_INTAKE_SQL, [
                human.pk, PUBLIC_ID, human.access_epoch, "FOUND_LIVING_ORGANISM", "FOUND_LIVING_ORGANISM",
                "tb2-intake", "tb2-request", sha256(b"tb2-intake").hexdigest(), FINGERPRINT_SCHEMA, None,
            ])[0]
            return models.CommandIntake.objects.get(pk=pk)

        def decision(field):
            target = {"fixture": "tb2"}
            actor_uuid = PUBLIC_ID if field == "actor_identity_id" else human.identity_id
            credential_pk = ident.credential_id if field == "actor_credential_pk" else human.credential_id
            payload = {"actor_identity_id": str(actor_uuid), "actor_credential_pk": credential_pk, "target": target}
            encoded = canonical_json_bytes(payload)
            return models.AuthorityDecision.objects.create(
                decision_reference="s015d1:" + sha256(b"INTEVIA:S015:ORGANISM_AUTHORITY_DECISION:v1\x00" + encoded).hexdigest(),
                decision_payload=payload, decision_payload_bytes=encoded, request_kind="COMMAND",
                action="FOUND_LIVING_ORGANISM", command_subtype="tb2", actor=human, actor_identity_id=actor_uuid,
                actor_access_epoch=human.access_epoch, actor_credential_pk=credential_pk, target=target,
                target_bytes=canonical_json_bytes(target), target_fingerprint=authority_target_fingerprint(target),
                effective_at=stamp, evaluated_at=stamp, facts_read=["fixture"], outcome="QUALIFIED",
                provider_identity="tb2", provider_version="1", request_reference="tb2-request", idempotency_key="tb2",
            )

        for make, field in ((evidence, "actor_identity_id"), (evidence, "viewer_identity_id"),
                            (intake, "actor_identity_id"), (decision, "actor_identity_id"),
                            (decision, "actor_credential_pk")):
            with self.subTest(table=make.__name__, field=field), transaction.atomic():
                ref = make(field)
                # Force real FK and deferred checks before observing the migration.
                with connection.cursor() as cur:
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                stored = type(ref).objects.filter(pk=ref.pk)
                before = stored.values().get()
                expected = ident.credential_id if field == "actor_credential_pk" else PUBLIC_ID
                self.assertEqual(before[field], expected, "This stored snapshot must refer to CARE.")
                self.assert_reverse_preflight(REFERENCE_REFUSAL)
                self.assertEqual(stored.values().get(), before, "The complete referring row must survive.")
                transaction.set_rollback(True)  # The next case starts without this reference.

'''

# Source tests/test_c183_care_account.py lines 391-404 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_reverse_refuses_an_incomplete_triplet
r'''
    def test_reverse_refuses_an_incomplete_triplet(self):
        ident = care()
        removed = query("DELETE FROM public.core_identityresolution WHERE identity_id=%s RETURNING identity_id",
                        [ident.pk])
        self.assertEqual(removed, [(ident.pk,)], "Remove only CARE's name record inside the test transaction.")
        self.assertEqual(resolution(ident), [])
        self.assertTrue(User.objects.filter(pk=ident.credential_id).exists())
        self.assert_reverse_preflight(
            "CARE's account could not be removed. Its three linked records could not be "
            "identified together. Nothing was removed. Keep this migration in place "
            "and ask the database operator to check the records."
        )


'''
