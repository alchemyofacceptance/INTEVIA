# Source tests/test_circle_join_screen.py lines 9-9 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_circle_join_screen.py lines 21-25 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import current_applied_core_head, migrate_to_target_with_restore
r'''
from tests.s015_0021_support import (
    current_applied_core_head,
    database_now,
    migrate_to_target_with_restore,
)
'''

# Source tests/test_circle_join_screen.py lines 612-641 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_earlier_request
r'''
    def test_earlier_request(self):
        """J27: upgrading an earlier request preserves its missing reason through replay and decision."""
        self.open_circle()
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person)
        head = current_applied_core_head(connection)
        prior = migrate_to_target_with_restore(self, ("core", "0144_circle_short_labels"))
        at = database_now()
        with transaction.atomic():
            old = prior.get_model("core", "CircleJoinRequest").objects.create(
                circle_id=self.circle.pk, membership_id=member.pk, initiated_by="CIRCLE_MEMBER",
                consent_reference="earlier request", enterer_identity_id=self.person.pk,
                seat_rule_uuid=self.lo.founding_authority_basis.basis_uuid, seat_id=str(member.membership_uuid),
                occurred_at=at, effective_at=at, received_at=at,
            )
        MigrationExecutor(connection).migrate(head)
        same = circles.request_place(
            credential=self.person.credential, organism_uuid=self.lo.organism_id,
            circle_uuid=self.circle.circle_uuid, membership_uuid=member.membership_uuid,
            request_uuid=old.request_uuid, consent=old.consent_reference,
        )
        self.assertEqual((same.pk, same.join_message), (old.pk, None), "Keep the original record without a reason.")
        self.assertContains(self.coordinator.get(self.url), "No message supplied.",
                            msg_prefix="An earlier request has no reason to display.")
        self.post(self.coordinator, self.token(self.coordinator, "Decline"))
        self.assertContains(self.member.get(self.url), "No message supplied.",
                            msg_prefix="Answering cannot invent a reason for the earlier request.")
        self.assertEqual(counts(self.circle), (1, 1, 1), "The same request must survive upgrade and replay.")

    test_earlier_request.ISOLATION_FULL_CAPTURE = True

'''
