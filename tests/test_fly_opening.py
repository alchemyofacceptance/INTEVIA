"""A restored backup opens INTEVIA from end to end (step B8a, direction 811). Made-up answers of Fly, GitHub and the databases."""
import json
from pathlib import Path

from django.test import SimpleTestCase

from tests import test_fly_way_back as made

r, back, S, N, D = made.r, made.back, made.S, made.N, made.D
FLOW = [("answers", N), ("answers", N), ("create", S, "writer"), ("rotate-password", S), ("create", N, "writer"),
        ("rotate-password", N), ("try", S), ("try", N), ("rehearse", N), ("leave", S), ("open", N), ("delete", S), ("delete", N)]


class ARestoredDatabaseOpensFromEndToEndTests(SimpleTestCase):
    def held(self, restored=True):
        # A release that stopped on purpose, its backup restored to a new cluster, and the hold on it made.
        fly = made.WayBackTests("test_both_production_returns")
        self.addCleanup(fly.doCleanups)
        fly.setUp()
        fly.start(route="data" if restored else "code")
        if restored:
            fly.file.write_text(json.dumps(dict(fly.body, sent="yes", slot=dict(kind="migration"), stopped_on_purpose=True)))
            fly.hold()
            fly.now += 7200
            fly.env["MPG_CLUSTER_ID"] = N
            fly.hold("303", 8)
            fly.acts.clear()
        return fly

    def shut(self, fly, message):
        fly.refused(message)
        self.assertNotIn("live", [mode for mode, *_ in fly.deploys[1:]])
        self.assertEqual(fly.machine["config"]["env"]["INTEVIA_MODE"], "check")
        self.assertFalse(any(fly.logins.values()), "No login of the opening may be left.")

    def test_each_answer_that_is_not_yes_ends_with_the_site_shut(self):
        """One answer of the three that is not yes ends the first job with the restored database shut, its reason on the run's page, and no login made."""
        for key in ("backup", "record", "removals"):
            fly = self.held()
            fly.answers[key] = "No, and this is why."
            self.shut(fly, "Not all three answers are yes. The restored database stays shut. No, and this is why.")
            self.assertEqual(fly.acts, [("answers", N)])
            page = Path(fly.env["GITHUB_STEP_SUMMARY"]).read_text()
            self.assertIn("**No, and this is why.**", page)
            self.assertIn("Not all three are yes", page)

    def test_three_answers_of_yes_and_his_second_approval_open_it(self):
        """With three answers of yes and a second approval, the login is made with the one named role on both clusters and tried, the old database is left before the opening is written, both logins are dropped, and only then does the site open."""
        fly = self.held()
        fly.dispatch()
        self.assertEqual(fly.acts, [tuple(back.OPENING_ROLE if word == "writer" else word for word in act) for act in FLOW])
        self.assertEqual(fly.deploys[-2:], [("check", D, "production:" + N), ("live", D, "production:" + N)])
        record = json.loads(Path("way-back.json").read_bytes())
        self.assertEqual([record[key] for key in ("result", "left", "opening_written", "logins_gone", "prove_way_back_commit")],
                         ["opened", "production:" + S, "production:" + N, True, "not set"])
        log = fly.log.getvalue()
        self.assertLess(log.index("opening written, logins gone"), log.index("WAY BACK deploying live"))
        page = Path(fly.env["GITHUB_STEP_SUMMARY"]).read_text()
        self.assertIn("All three are yes", page)
        self.assertIn("confirm that Fly restored this copy from this backup", page)
        self.assertNotIn("private-word", log + Path("way-back.json").read_text())
        self.assertFalse(any(fly.logins.values()))

    def test_the_old_cluster_out_of_reach_ends_with_the_site_shut(self):
        """Where the old cluster cannot be reached, for the trial or for the row that leaves it, no opening is written, both logins are dropped and the site stays shut."""
        for act in ("try", "leave"):
            fly = self.held()
            fly.says[(act, S)] = "no connection"
            self.shut(fly, "could not be tried on production:" + S if act == "try" else "departure is unconfirmed")
            self.assertNotIn(("open", N), fly.acts)
            self.assertEqual(fly.acts[-2:], [("delete", S), ("delete", N)])

    def test_a_login_that_is_still_there_ends_with_the_site_shut(self):
        """Where a login of the opening is not proved gone, the run stops as urgent and the site does not open."""
        fly = self.held()
        fly.stays = True
        fly.refused("URGENT. The login opening_304 is not proved gone")
        self.assertEqual(fly.machine["config"]["env"]["INTEVIA_MODE"], "check")
        self.assertNotIn("live", [mode for mode, *_ in fly.deploys[1:]])

    def test_without_a_second_approval_nothing_is_written(self):
        """Where GitHub shows one approval alone for the run, the second job makes no login and writes nothing."""
        fly = self.held()
        fly.approvals = fly.approvals[:1]
        self.shut(fly, "GitHub does not show a second approval by the Human Governor")
        self.assertEqual(fly.acts, [("answers", N)])

    def test_answers_that_changed_after_the_approval_write_nothing(self):
        """Where the three answers are no longer those of the first job, no login is made and nothing is written."""
        fly = self.held()
        asked, answer = [], fly.sent

        def sent(payload):
            said = answer(payload)
            if fly.acts[-1][0] == "answers":
                asked.append(1)
                fly.answers["removal"] = [len(asked), "c" * 64]
            return said

        fly.sent = sent
        self.shut(fly, "The three answers are no longer those that were approved")
        self.assertEqual(fly.acts, [("answers", N), ("answers", N)])

    def test_the_trial_before_the_evening_changes_nothing(self):
        """The trial makes the one-run login with the named role on the approved cluster, sends the row that must be refused, drops the login, and deploys nothing; any other answer fails it with the login gone."""
        for said, ends in (("refused by the rule", "tried"), ("no right", None)):
            fly = self.held(restored=False)
            fly.q = dict(stage="production", action="try-login", release_run="1")
            fly.says[("try", S)] = said
            if ends:
                fly.dispatch()
                self.assertEqual(json.loads(Path("way-back.json").read_bytes())["result"], ends)
            else:
                fly.refused("could not add a row to the table of openings .no right.. Nothing was changed, and the login is gone")
            self.assertEqual(fly.acts, [("create", S, back.OPENING_ROLE), ("rotate-password", S), ("try", S), ("delete", S)])
            self.assertFalse(fly.deploys or any(fly.logins.values()))

    def test_the_last_step_says_whether_the_key_of_the_stop_is_still_set(self):
        """After an opening the way back says that PROVE_WAY_BACK_COMMIT is still set, and that it must be deleted."""
        fly = self.held()
        fly.env["PROVE_WAY_BACK_COMMIT"] = "a" * 40
        fly.dispatch()
        self.assertEqual(json.loads(Path("way-back.json").read_bytes())["prove_way_back_commit"], "still set")
        self.assertIn("PROVE_WAY_BACK_COMMIT is still set. Delete it now.", fly.log.getvalue())

    def test_elapsed_time_is_not_part_of_the_approved_record(self):
        """The two readings agree even if the second takes longer."""
        fly = self.held()
        answer = fly.sent
        fly.answers["reading"]["seconds"] = 0.1

        def sent(payload):
            result = answer(payload)
            fly.answers["reading"]["seconds"] = 0.2
            return result

        fly.sent = sent
        fly.dispatch()
        self.assertEqual(fly.deploys[-1][0], "live")

    def test_interruption_during_first_delete_finishes_cleanup_without_deploying(self):
        """A cancellation in cleanup must not leave either login behind or let the job go live."""
        fly = self.held()
        calls = []

        def users(record, action, *args, cluster=None):
            if action == "delete" and not calls:
                calls.append(cluster)
                raise KeyboardInterrupt
            return fly.users(record, action, *args, cluster=cluster)

        r.users.side_effect = users
        self.shut(fly, "KeyboardInterrupt")
        self.assertEqual(fly.acts[-2:], [("delete", S), ("delete", N)])

    def test_lost_opening_answers_do_not_claim_no_write(self):
        """A missing reply leaves the outcome unknown and the website in check mode."""
        fly = self.held()
        fly.says["open", N] = "not known"
        self.shut(fly, "opening is unconfirmed")
        self.assertEqual(fly.acts.count(("open", N)), 2)

    def test_new_hold_after_lost_answers_finishes_the_same_journey(self):
        """Only a matching source departure may stand in for its trial. The copy is still tried and rehearsed."""
        fly = self.held()
        fly.says["open", N] = "not known"
        self.shut(fly, "opening is unconfirmed")
        fly.hold("305", 10)
        fly.acts.clear()
        fly.says.update({("try", S): "left before", ("leave", S): "left before", ("open", N): "opened before"})
        fly.dispatch()
        self.assertEqual(fly.acts, [tuple(back.OPENING_ROLE if word == "writer" else word for word in act) for act in FLOW])
        self.assertEqual([mode for mode, *_ in fly.deploys].count("live"), 1)

    def test_a_left_answer_on_the_copy_never_counts_as_a_trial(self):
        """A departure on the selected copy must stop the run before any permanent write."""
        fly = self.held()
        fly.says["try", N] = "left before"
        self.shut(fly, "could not be tried on production:" + N)
        self.assertNotIn(("leave", S), fly.acts)

    def test_changed_fingerprint_still_stops_before_the_first_login(self):
        """The answers cannot stand if a second reading of the record differs."""
        fly = self.held()
        answer = fly.sent

        def sent(payload):
            result = answer(payload)
            fly.answers["reading"]["fingerprint"] = "b" * 64
            return result

        fly.sent = sent
        self.shut(fly, "The three answers are no longer those that were approved")
        self.assertEqual(fly.acts, [("answers", N), ("answers", N)])

    def test_first_job_can_check_an_uncleared_copy_without_serving_it(self):
        """Exercise the actual readiness middleware when the simulated Fly probes the first deployment."""
        import os
        from unittest.mock import patch
        from django.test import RequestFactory
        from intevia import fly_health as health

        fly = self.held()
        exchange = fly.exchange
        probes = []

        def probe(url, **kwargs):
            values = fly.machine["config"]["env"]
            if values["INTEVIA_MODE"] != "check" or not url.endswith("/_ready"):
                return exchange(url, **kwargs)
            with patch.dict(os.environ, dict(values, T1_SCHEMA="0010_head")), \
                    patch.object(health, "connection") as db, patch.object(health, "cleared", return_value=False):
                cursor = db.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = (True, None, True, None)
                cursor.fetchall.return_value = [("0010_head",)]
                page = health.Readiness(self.fail)
                factory = RequestFactory()
                response = page(factory.get("/_ready"))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response[health.MODE_HEADER], "check")
                self.assertFalse(page.open)
                for method in (factory.get, factory.post):
                    self.assertEqual(page(method("/")).status_code, 503)
                with patch.dict(os.environ, INTEVIA_MODE="live"), self.assertLogs("intevia.fly_health", level="ERROR"):
                    self.assertEqual(page(factory.get("/_ready")).status_code, 503)
                    self.assertEqual(page(factory.get("/")).status_code, 503)
                probes.append(url)
                return response.content, response.headers

        with self.settings(ALLOWED_HOSTS=["testserver"]), patch.object(back.w, "exchange", side_effect=probe):
            fly.dispatch()
        self.assertTrue(probes)
        self.assertEqual(fly.deploys[-1][0], "live")

    def test_ordinary_release_stops_for_a_writer_left_by_a_cancelled_trial(self):
        """The second inventory can reveal an opening login that the first missed."""
        from unittest.mock import patch
        with patch.object(r, "check_machines", return_value=[]), patch.object(r.time, "sleep"), \
                patch.object(r, "accounts", side_effect=[{"intevia_web"}, {"intevia_web", "opening_304"}]):
            with self.assertRaisesRegex(SystemExit, "opening login"):
                r.check_blockers({})

    def test_a_lost_departure_reply_can_mean_the_source_is_already_shut(self):
        """The page must not report a failed write when only its answer is missing."""
        fly = self.held()
        fly.says["leave", S] = "not known"
        self.shut(fly, "departure is unconfirmed.*may already be marked as left")
        self.assertNotIn(("open", N), fly.acts)
