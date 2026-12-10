# Source tests/test_circle_short_label_guards.py lines 9-9 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import MigrationExecutor
r'''
from django.db.migrations.executor import MigrationExecutor
'''

# Source tests/test_circle_short_label_guards.py lines 15-15 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import full_name_and_short_label
r'''
from src.intevia.services._record_names import full_name_and_short_label
'''

# Source tests/test_circle_short_label_guards.py lines 17-19 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# retired-only import current_applied_core_head, migrate_to_target_with_restore
r'''
from tests.s015_0021_support import (
    current_applied_core_head, database_now, migrate_to_target_with_restore,
)
'''

# Source tests/test_circle_short_label_guards.py lines 130-155 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_old_name
r'''
    def test_old_name(self):
        """L21: a genuine pre-upgrade full name stays visible and blocks reuse after upgrade."""
        received_head = current_applied_core_head(connection)
        parent, = self.migration.Migration.dependencies
        # Register restoration before descent. A real commit separates each schema
        # step from the two-stage coverage updates made by a normal birth.
        old_apps = migrate_to_target_with_restore(self, parent)
        description = old_apps.get_model("core", "CircleBirthDescription")
        with transaction.atomic():
            fields = unnamed(self.lo, self.actor)
            circle = fields["circle"]
            legacy = description.objects.create(
                circle_id=circle.pk, birth_event_id=fields["birth_event"].pk,
                name="River", purpose=fields["purpose"], enterer_id=self.actor.pk,
                enterer_access_epoch=self.actor.access_epoch, effective_at=fields["effective_at"],
            )
        MigrationExecutor(connection).migrate(received_head)
        with transaction.atomic():
            pair = full_name_and_short_label(owner_id=self.lo.pk, cut=database_now(), circle=circle)
        self.assertEqual(pair, ("River", "River"), "The old full name must fill both display positions.")
        self.assertIsNone(models.CircleBirthDescription.objects.get(pk=legacy.pk, circle=circle).short_label,
                          "An upgrade must never invent a confirmation.")
        with self.assertRaises(BirthRefused, msg="The old full name must block reuse.") as refusal:
            circles.form(**request(self.lo, self.actor, "RIVER"))
        self.assertEqual(refusal.exception.code, "R53", "Only the legacy-name clash proves the claim.")

'''

# Source tests/test_circle_short_label_guards.py lines 183-183 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# D1 retired L21 isolation marker
r'''
    test_old_name.ISOLATION_FULL_CAPTURE = True
'''
