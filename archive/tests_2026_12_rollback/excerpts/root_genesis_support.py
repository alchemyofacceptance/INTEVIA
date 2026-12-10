# Source tests/root_genesis_support.py lines 127-174 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# prior_inventory
r'''


def prior_inventory(case, lo, founder):
    # Historical evidence only. Commit on 0143 with the original guards live,
    # then restore the received schema before asking today's readers anything.
    from uuid import uuid5
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from src.intevia.services import circle_commands as circles, root_circles
    from src.intevia.services.organism_entitlement_service import check_allowance

    fixtures._require_disposable_fixture_database()
    received = fixtures.current_applied_core_head(connection)
    apps = fixtures.migrate_to_target_with_restore(case, ("core", "0143_bound_committee_refresh"))
    description = apps.get_model("core", "CircleBirthDescription")
    receipt = apps.get_model("core", "RootCircleBatch")
    key = uuid4()
    records = []
    with circles.command_context("default", founder.credential, lo.organism_id,
                                 require_member=True) as (owner, actor, at):
        root_circles._founder("default", owner, actor, at)
        case.assertTrue(models.LivingOrganismEvent.objects.filter(
            living_organism=owner, action="BIRTHING", effective_at__lte=at,
            recorded_at__lte=at).exists(), "Historical setup needs completed Birthing.")
        case.assertEqual(check_allowance(lo.organism_id, "circles", 10, at,
                                         database_alias="default").status, "within",
                         "The original election must cover the historical inventory.")
        for name, purpose in root_circles.INVENTORY:
            opening = uuid5(key, name)
            circle = circles.form(
                credential=founder.credential, organism_uuid=lo.organism_id,
                circle_uuid=uuid5(lo.organism_id, "R:initial:" + name), kind="GENERIC",
                purpose=purpose, request_uuid=opening,
            )
            event = models.CircleStateEvent.objects.get(circle=circle, event_uuid=opening)
            description.objects.create(
                circle_id=circle.pk, birth_event_id=event.pk, name=name, purpose=purpose,
                enterer_id=actor.pk, enterer_access_epoch=actor.access_epoch,
                effective_at=fixtures.database_now(),
            )
            records.append(dict(name=name, circle_uuid=str(circle.circle_uuid)))
        batch = receipt.objects.create(
            batch_uuid=key, living_organism_id=owner.pk, enterer_id=actor.pk,
            circles=records, effective_at=fixtures.database_now(),
        )
    snapshot = receipt.objects.values().get(pk=batch.pk)
    MigrationExecutor(connection).migrate(received)
    return snapshot
'''
