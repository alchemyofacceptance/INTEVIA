# Source tests/test_timed_events.py lines 908-1000 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# test_measures_are_read_by_the_technology_circle_and_nobody_else
r'''
    def test_measures_are_read_by_the_technology_circle_and_nobody_else(self):
        """TE-04. The engine's measures are read across LOs by a current member of INTEVIA's Technology Circle, and by nobody else.

        Cases: the root's founder, who holds a place in the Technology Circle the root's own
        pre-upgrade birth batch names, reads counts for an ordinary LO's opening; nothing in what is
        returned names an LO, a source or an effect; a member of the root with no place in
        that Circle, and a member of an ordinary LO, each get the one unavailable answer; so
        does the place holder once their credential is inactive or their identity restricted,
        and a credential with no identity: the answer never tells one reason from another.
        """
        from src.intevia.services import circle_participation as places
        from src.intevia.services import root_circles
        from src.intevia.services import root_genesis as genesis
        from src.intevia.services import timed_events_measures as measures
        from tests import root_genesis_support

        root = genesis.execute(root_genesis_support.command())
        steward = models.RootGenesis.objects.get(organism_uuid=root.organism_id).founder
        root_genesis_support.prepare_root_beta(root, steward)
        snapshot = root_genesis_support.prior_inventory(self, root, steward)
        batch = root_circles.birth_inventory(credential=steward.credential, organism_uuid=root.organism_id,
                                             request_uuid=snapshot["batch_uuid"])
        (technology,) = [entry["circle_uuid"] for entry in batch.circles if entry["name"] == "INTEVIA Technology"]
        self.assertTrue(models.CircleParticipation.objects.filter(
            circle__circle_uuid=technology, membership__identity=steward).exists(),
            "The reader must hold a real place in the recorded Technology Circle.")

        # One real opening in an ordinary LO, so there is something to add up.
        lo, founder, _treasurer, _scope, assignment, _office_end = _ended_treasury_term()
        fx.idle_until_turn_of(lo, founder, "ELECT")
        opened = te.run(_wake(lo, founder), alias="default")
        self.assertEqual((opened.result, opened.consumer, opened.purpose), ("OPENED", "ELECT", "TERM_END"),
                         "The ordinary election must open before the measures are read.")

        read = measures.read(credential=steward.credential)
        self.assertEqual(sorted(read), ["consumers", "pace_rows_by_last_failure", "receipts", "sampled_at", "skips_lower_bound"],
                         "Only the admitted measure groups may be visible.")
        (elect,) = [row for row in read["consumers"] if row["consumer"] == "ELECT"]
        self.assertEqual((elect["organisms"], elect["opened"], elect["found_done"], elect["blocked"], elect["failed"]),
                         (1, 1, 0, 0, 0), "TE-04: the one opening is counted once, under its consumer")
        self.assertGreaterEqual(elect["probes"], 1, "The opening needs a recorded probe.")
        self.assertIsNotNone(elect["max_ms"], "The opening must have a measured duration.")
        (receipt,) = read["receipts"]
        self.assertEqual((receipt["consumer"], receipt["purpose"], receipt["outcome"], receipt["receipts"]),
                         ("ELECT", "TERM_END", "OPENED", 1), "Count the real term opening once.")
        self.assertGreaterEqual(receipt["lateness_max"], timedelta(0), "TE-04: lateness is the effect's time less its due time")
        self.assertEqual(set(read["skips_lower_bound"]),
                         {"busy_lo", "busy_inner", "in_transaction", "not_eligible", "no_limits", "commit_failed", "errors"},
                         "Only aggregate skip categories may leave the reader.")
        told = repr(read)
        for private in (str(lo.organism_id), str(assignment.assignment_uuid), str(root.organism_id)):
            self.assertNotIn(private, told, "TE-04: the read names no LO, no source and no effect")
        keys = {key for row in read["consumers"] + read["receipts"] + read["pace_rows_by_last_failure"] for key in row}
        self.assertFalse(keys & {"organism_id", "source_ref", "effect_ref", "occurrence", "enterer_id"},
                         "TE-04: no column that could open an LO's records is returned")

        unavailable = "This request cannot use the selected Circle or membership. Check the organisation and selection."
        outside_circle = law.add_member(root)
        for person, why in ((outside_circle, "a member of the root with no place in the Technology Circle"),
                            (founder, "a member of an ordinary LO")):
            with self.assertRaises(places.CircleAccessRefused, msg=f"TE-04: {why} must be refused") as refused:
                measures.read(credential=person.credential)
            self.assertEqual(str(refused.exception), unavailable, f"TE-04: {why} gets the one unavailable answer")

        # The place holder, refused by the landed actor check before any place is looked at, and a
        # credential nobody holds: each reason has its own landed wording, and none of it may leave the read.
        from django.contrib.auth import get_user_model

        users = get_user_model().objects
        nobody = users.create_user(username="nobody-" + uuid4().hex)
        identities = models.Identity.objects.filter(pk=steward.pk)

        def refusal(credential):
            with self.assertRaises(places.CircleAccessRefused, msg="An unavailable reader must be refused.") as refused:
                measures.read(credential=credential)
            return str(refused.exception), refused.exception.__cause__, refused.exception.__context__

        users.filter(pk=steward.credential_id).update(is_active=False)
        inactive = refusal(steward.credential)
        users.filter(pk=steward.credential_id).update(is_active=True)
        identities.update(access_state=models.Identity.AccessState.RESTRICTED)
        restricted = refusal(steward.credential)
        identities.update(access_state=models.Identity.AccessState.ACTIVE)
        self.assertEqual({"an inactive credential": inactive, "a restricted identity": restricted,
                          "a credential with no identity": refusal(nobody)},
                         dict.fromkeys(("an inactive credential", "a restricted identity", "a credential with no identity"),
                                       (unavailable, None, None)),
                         "TE-04: every refusal of access is the one unavailable answer, with no other refusal attached")
        self.assertEqual(sorted(measures.read(credential=steward.credential)), sorted(read),
                         "TE-04: the place holder, active again, reads as before")

    test_measures_are_read_by_the_technology_circle_and_nobody_else.ISOLATION_FULL_CAPTURE = True

'''
