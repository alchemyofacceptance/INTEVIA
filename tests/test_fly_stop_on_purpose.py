import json
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from tests import test_fly_evidence, test_fly_way_back

r = test_fly_way_back.r
COMMIT, OTHER = "a" * 40, "b" * 40


class TheStopOnPurposeTests(SimpleTestCase):
    def asked(self, choice, named, stage="production", kind="migration", first=False):
        return r.stop_on_purpose(choice, named, COMMIT, stage, kind, first)

    def test_both_keys_turn_it_and_one_alone_holds_the_release_back_with_the_site_open(self):
        """With neither key the release runs as ever and with both it will stop; one key alone, a variable naming another commit, an unknown choice, the test site, a release of code alone or a first release each refuse before anything is changed."""
        self.assertEqual((self.asked("no", ""), self.asked(None, None), self.asked(r.STOP_WORDS, COMMIT)), (False, False, True))
        for choice, named, more, said in (
                (r.STOP_WORDS, "", {}, "does not name it"), ("no", COMMIT, {}, "its form does not ask it to stop"),
                ("no", OTHER, {}, "names another release. Delete it"), (r.STOP_WORDS, OTHER, {}, "names another release. Delete it"),
                ("yes", COMMIT, {}, "Check the choice"), (r.STOP_WORDS, COMMIT, dict(stage="test"), "Production alone"),
                (r.STOP_WORDS, COMMIT, dict(kind="code"), "no backup to go back to"),
                (r.STOP_WORDS, COMMIT, dict(first=True), "no backup to go back to")):
            with self.assertRaisesRegex(SystemExit, said + ".*This run changed nothing. Check both addresses"):
                self.asked(choice, named, **more)

    def test_the_page_sends_to_part_b_and_to_nothing_else(self):
        """The page of a release stopped on purpose says so and names part B alone; where its record does not prove that road it sends to no part at all."""
        page = test_fly_evidence.EvidencePageTests("test_the_one_next_step_follows_what_the_script_allows")
        facts = page.facts(migration_exit=0, stopped_on_purpose=True)
        self.assertEqual(facts["next"], "restore")
        for words in ("stopped on purpose", "Nothing is wrong", "part B of ops/fly/IF_A_RELEASE_FAILS.md", "Do not use part A or part C"):
            self.assertIn(words, facts["next_words"])
        for change in (dict(cleanup_verified=None, absent=None), dict(backup=None), dict(sent=None)):
            facts = page.facts(stopped_on_purpose=True, **change)
            self.assertEqual(facts["next"], "blocked", change)
            self.assertNotRegex(facts["next_words"], "part [ABC]")
        self.assertNotIn("on purpose", page.facts(migration_exit=0)["next_words"])

    def test_part_a_is_closed_to_a_release_that_was_stopped_on_purpose(self):
        """The way back on the same database refuses the record of a release stopped on purpose, and deploys nothing."""
        back = test_fly_way_back.WayBackTests("test_history_and_restored_target")
        self.addCleanup(back.doCleanups)
        back.setUp()
        back.start()
        back.body["stopped_on_purpose"] = True
        back.file.write_text(json.dumps(back.body))
        back.refused("stopped on purpose after its changes were final.*Use hold-data: part B")

    def test_the_repair_is_closed_to_a_release_that_was_stopped_on_purpose(self):
        """A repair forward refuses to begin from the record of a release stopped on purpose."""
        from ops.fly import repair
        with patch.object(repair, "evidence", return_value=(dict(stopped_on_purpose=True), "c" * 64)):
            with self.assertRaisesRegex(SystemExit, "stopped on purpose. Nothing is to be repaired forward: part B"):
                repair.begin(Mock(), dict(stage="production"), dict())

    def test_a_release_stopped_on_purpose_is_never_returned_to_its_older_version(self):
        """After the stop on purpose the release puts no older version anywhere and writes no reason for a return, so its page still names part B."""
        record = dict(stopped_on_purpose=True, site="closed", closed=True, errors=[], history_result="same", predecessor={})
        with patch.object(r, "deploy") as deploy, patch.object(r, "return_block") as block:
            r.return_older(record, Mock(), "fly.production.toml", Mock(), SystemExit(r.STOPPED))
        self.assertEqual((deploy.called, block.called, "return_reason" in record, "returning" in record), (False, False, False, False))

    def test_a_whole_production_release_walks_to_the_stop_on_purpose(self):
        """A whole Production release with both keys turned closes the site, takes its backup, ends its migration with its Machine and login gone, reads the record twice, and then stops with the site closed and no version put anywhere after the closing; its page names part B."""
        from tests import test_fly_database_binding as walk
        got = walk.DatabaseBindingTests("test_next_release_and_plain_machine_push").release_route(walk.production(), stop=True)
        record = got["record"]
        self.assertIn(r.STOPPED, got["said"])
        self.assertIn(r.STOP_AHEAD, got["printed"])
        self.assertEqual((got["modes"], got["judged"], got["sent"], got["machine"]), (["closed"], ["live", "closed", "closed"], [True], {}))
        self.assertNotIn("migrate_90", got["logins"])
        self.assertEqual([record.get(key) for key in ("stopped_on_purpose", "site", "result", "migration_exit", "second_judge", "failed_at")],
                         [True, "closed", "stopped", 0, "matches", "stopped on purpose"])
        self.assertTrue(record["backup"]["id"] == "new" and record["cleanup_verified"] and record["absent"] and record["machine_removed"])
        for absent in ("return_reason", "returning", "older_open", "live_requested", "reopened"):
            self.assertNotIn(absent, record)
        facts = test_fly_evidence.evidence().release_facts(record)
        self.assertEqual(facts["next"], "restore")
        self.assertIn("part B of ops/fly/IF_A_RELEASE_FAILS.md. Do not use part A or part C", facts["next_words"])

    def test_the_proof_release_cannot_migrate_without_the_closing_removal(self):
        """If the closing read lacks the removal, the planned stop would have no way back."""
        from tests import test_fly_database_binding as walk
        got = walk.DatabaseBindingTests("test_next_release_and_plain_machine_push").release_route(
            walk.production(), stop=True, missing_removal=True)
        self.assertFalse(got["sent"])
        self.assertNotIn("stopped_on_purpose", got["record"])
        self.assertIn("last removal", got["said"])

    def test_the_proof_release_never_closes_a_site_whose_version_could_not_go_back(self):
        """The version that is open goes onto the copy. Without the two migrations of an opening the copy could never open, so the release refuses while the site is open."""
        from tests import test_fly_database_binding as walk
        got = walk.DatabaseBindingTests("test_next_release_and_plain_machine_push").release_route(
            walk.production(), stop=True, unprepared=True)
        self.assertEqual((got["modes"], got["sent"], got["record"]["site"]), ([], [], "before"))
        self.assertIsNone(got["record"]["backup"])
        self.assertIn("does not hold migrations 0530 and 0531", got["said"])
