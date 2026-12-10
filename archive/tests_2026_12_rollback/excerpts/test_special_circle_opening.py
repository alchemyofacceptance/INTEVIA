# Source tests/test_special_circle_opening.py lines 3-3 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import sha256
r'''
from hashlib import sha256
'''

# Source tests/test_special_circle_opening.py lines 9-9 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_special_circle_opening.py lines 221-259 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_legacy
r'''
    def test_legacy(self):
        """D14: a previously proved instrument opening remains eligible after the upgrade."""
        fixture = operations.CircleOperationsTests()
        fixture.setUp()
        head = support.current_applied_core_head(connection)
        support.migrate_to_target_with_restore(self, ("core", "0145_circle_join_message"))
        target, key, purpose = uuid4(), uuid4(), "Preserve the original accounts."
        act = "FORM:FINANCE:" + sha256(purpose.encode()).hexdigest()
        fixture.fx._custom_entitlement()
        opener = fixture.fx._member().identity
        fixture.grant(target, act, actor=opener, beneficiary=opener)
        with circles.command_context("default", opener.credential, fixture.lo.organism_id) as (lo, actor, at):
            with connection.cursor() as cur:
                cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [lo.pk, actor.pk, at, at])
                self.assertIsNone(cur.fetchone()[0], "The earlier instrument holder must have no office.")
            _, source = circles.evidence("default", lo, target, act, actor, actor, at)
            circles.check_creation_allowance("default", lo, at)
            circles.labels.check_fixed("default", lo, "FINANCE")
            circle = models.Circle.objects.create(
                circle_uuid=target, parent_organism=lo, kind="FINANCE", state="DORMANT",
                current_state_effective_at=at, state_known_at=at, founding_reference=source,
                state_source_event_set_fingerprint=circles._empty_anchor_fingerprint(
                    database_alias="default", anchor_token="core_circle", anchor_uuid=target),
            )
            circles.write_event("default", circle, actor, "CREATE_DORMANT", "DORMANT", source,
                                "circle-purpose:" + purpose, key, at)
        member = fixture.fx.founder_member
        self.assertTrue(eligible(circle, member, support.database_now()), "First prove the historical control.")
        MigrationExecutor(connection).migrate(head)
        self.assertTrue(eligible(circle, member, support.database_now()), "Do not rewrite or lose a legacy formation.")
        before = facts()
        receipt = circles.form(credential=opener.credential, organism_uuid=lo.organism_id, circle_uuid=target,
                               kind="FINANCE", purpose=purpose, request_uuid=key)
        self.assertEqual((receipt.pk, facts()), (circle.pk, before), "Read the old receipt without re-opening.")
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request__circle=circle).exists(),
                         "An upgrade cannot manufacture an admission.")

    test_legacy.ISOLATION_FULL_CAPTURE = True

'''
