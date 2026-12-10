# Source tests/test_root_organism.py lines 438-486 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_historical_root_inventory_replays_without_new_birth
r'''
    def test_historical_root_inventory_replays_without_new_birth(self):
        """R-03H: only the authorised founder with the original key recovers the unchanged old receipt."""
        from src.intevia.services import root_circles, circle_commands

        lo = self.successful(support.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        support.prepare_root_beta(lo, founder)
        from tests.test_law_acts import add_member

        snapshot = support.prior_inventory(self, lo, founder)
        other = add_member(lo)
        args = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        tables = (models.Circle, models.CircleStateEvent, models.CircleBirthDescription,
                  models.CircleParticipation, models.ContextualRoleAssignment, models.RootCircleBatch)
        before = tuple(table.objects.count() for table in tables)
        batch = root_circles.birth_inventory(**args, request_uuid=snapshot["batch_uuid"])
        self.assertEqual((batch.pk, batch.circles), (snapshot[batch._meta.pk.attname], snapshot["circles"]),
                         "The founder must recover the same receipt and ordered inventory.")
        with self.assertRaisesRegex(circle_commands.CircleAccessRefused, "already recorded",
                                    msg="A different key must not recover this receipt."):
            root_circles.birth_inventory(**args, request_uuid=uuid4())
        receipt_reads = []

        def observe(execute, sql, params, many, context):
            if "core_rootcirclebatch" in str(sql).lower():
                receipt_reads.append(True)
            return execute(sql, params, many, context)

        for command in (root_circles.birth_inventory, root_circles.inventory_receipt):
            with connection.execute_wrapper(observe), self.assertRaises(
                circle_commands.CircleAccessRefused, msg="The correct key alone cannot admit another root member."
            ) as denied:
                command(credential=other.credential, organism_uuid=lo.organism_id, request_uuid=snapshot["batch_uuid"])
            self.assertEqual(str(denied.exception), circle_commands._UNAVAILABLE,
                             "The refusal must not reveal whether a receipt exists.")
        self.assertEqual(receipt_reads, [], "Admit the founder before looking up a receipt.")
        self.assertEqual(models.RootCircleBatch.objects.values().get(living_organism=lo), snapshot,
                         "Reading and replay must preserve every recorded field.")
        self.assertEqual(tuple(table.objects.count() for table in tables), before,
                         "Replay must not repeat any part of the birth.")
        descriptions = models.CircleBirthDescription.objects.filter(circle__parent_organism=lo)
        self.assertEqual(set(descriptions.values_list("name", "purpose")), set(root_circles.INVENTORY),
                         "Preserve the historical names and purposes.")
        self.assertFalse(descriptions.filter(short_label__isnull=False).exists(),
                         "Replay must never confirm a short label on someone's behalf.")
        self.guards()

    test_historical_root_inventory_replays_without_new_birth.ISOLATION_FULL_CAPTURE = True

'''
