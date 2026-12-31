from unittest import TestCase
from unittest.mock import Mock

from ops.fly import repair


class RepairTests(TestCase):
    def setUp(self):
        self.new = dict(stage="test", app="test", release_app="receiver", database_target="target",
                        commit="b"*40, digest="sha256:"+"e"*64)
        self.closed = dict(mode="closed", image="sha256:"+"a"*64, machine="web", instance="1")
        self.old = dict(self.new, commit="a"*40, digest=self.closed["image"], closure=self.closed,
                        run="101", site="closed", result="stopped", closed="yes", closed_requested="yes",
                        errors=[], predecessor=dict(target="target"))

    def test_live(self):
        """A live site cannot take the repair road."""
        for mode in ("closed", "live"):
            probe = Mock(return_value=dict(self.closed, mode=mode))
            if mode == "closed":
                self.assertEqual(repair.recognise(self.old, self.new, probe)["observations"], 2)
                self.assertEqual(probe.call_count, 2)
            else:
                with self.assertRaises(SystemExit):
                    repair.recognise(self.old, self.new, probe)

    def test_generation(self):
        """A changed generation at the second reading voids the incident."""
        probe = Mock(side_effect=[self.closed, dict(self.closed, instance="2")])
        with self.assertRaisesRegex(SystemExit, "generation"):
            repair.recognise(self.old, self.new, probe)
        self.assertEqual(probe.call_count, 2)

    def test_input(self):
        """An unresolved migration prevents a new automatic release."""
        with self.assertRaisesRegex(SystemExit, "migration"):
            repair.recognise(dict(self.old, sent="yes"), self.new, lambda: self.closed)

    def test_next_push(self):
        """Only a proved closed Test site admits the next declared version."""
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="push"):
            from ops.fly import release as r
        row = dict(id="web", instance_id="1", image_ref=dict(digest=self.closed["image"]),
                   config=dict(env=dict(INTEVIA_MODE="closed")))
        self.old.update(actor_id=7)
        self.old["predecessor"].update(digest=self.closed["image"], schema_head="one")
        self.new.update(run="102")
        source = dict(id=101, workflow_id=4, path=r.WORKFLOW, event="push", head_branch="fly-trial",
                      head_repository=dict(full_name="local/repo"), run_attempt=1, status="completed",
                      conclusion="failure", head_sha=self.old["commit"], actor=dict(id=7))
        current = dict(id=102, workflow_id=4, head_sha=self.new["commit"])
        with TemporaryDirectory() as folder:
            env = dict(RUNNER_TEMP=folder, GITHUB_SHA=self.new["commit"], REPAIR_RUN="101",
                       TEST_DECLARATION=self.new["commit"]+":no", WINDOW_CONFIRMED="true",
                       PREVIOUS_PRODUCTION_DIGEST="initial", GITHUB_REPOSITORY="local/repo")
            path = Path(folder)/"incident"/"release.json"
            path.parent.mkdir()
            for wrong in (False, True):
                path.write_text(json.dumps(dict(self.old, **({"live_requested": "yes"} if wrong else {}))))
                with patch.object(r, "ENV", env), patch.object(r, "fleet", return_value=[row]),                      patch.object(r, "check_head"), patch.object(repair, "observe", return_value=self.closed),                      patch.object(r, "github", side_effect=[dict(workflow_runs=[current, source]), dict(total_count=0)]):
                    if wrong:
                        with self.assertRaises(SystemExit):
                            r.plan(dict(self.new), False, None)
                    else:
                        self.assertIs(r.plan(self.new, False, None), row)
                        self.assertEqual(self.new["repair"]["source"], "101")

    def production(self):
        import hashlib
        import json
        from tests import test_fly_windows as base

        env = base.settings()
        bounds = json.loads(env["BACKUP_WINDOWS"])
        for kind, floors in base.w.LIMITS.items():
            bounds[kind].update(floors)
        env.update(WARNING_PLAN="", REPAIR_RUN="101", TEST_RUN="102", REQUEST_DIGEST=self.new["digest"],
                   MPG_CLUSTER_ID=base.r.LEGACY_PRODUCTION, BACKUP_WINDOWS=json.dumps(bounds))
        env["REPAIR_PLAN"] = "|".join(("101", "c"*64, base.SHA, env["REQUEST_DIGEST"], "102", base.IMAGE,
                                       "code", env["MPG_CLUSTER_ID"],
                                       hashlib.sha256(env["BACKUP_WINDOWS"].encode()).hexdigest(),
                                       str(base.T+90000), "schedule-confirmed-and-approved"))
        return base, env

    def test_wrong_trial(self):
        """A different Test image cannot use the approved incident."""
        base, env = self.production()
        base.w.admission(env, base.T)
        with self.assertRaises(SystemExit):
            base.w.admission(dict(env, REQUEST_DIGEST="sha256:"+"d"*64), base.T)

    def test_reserve(self):
        """The first fitting minute includes every phase and the whole reserve."""
        base, env = self.production()
        slot = base.w.admission(env, base.T)
        d = sum(slot["phases"].values()) + slot["reserve"]
        self.assertEqual(slot["D"], d)
        latest = slot["end"] - d
        self.assertGreater(base.w.admission(env, latest)["target"], slot["end"])
        self.assertLess(base.w.admission(env, latest-60)["target"], slot["end"])

    def test_busy(self):
        """An active competing backup stops the repair."""
        with self.assertRaisesRegex(SystemExit, "backup"):
            repair.no_competing_backup({"other": dict(status="pending", type="diff")})

    def test_writer(self):
        """Another writer prevents handing off the login."""
        runner = Mock()
        runner.check_machines.return_value = [dict(name="one", id="1", state="started")]
        runner.leftover_logins.return_value = ["mine", "another"]
        with self.assertRaisesRegex(SystemExit, "writer"):
            repair.sole_receiver(runner, dict(machine_name="one", machine_id="1", login="mine"))

    def test_no_repeat(self):
        """Proved closure reaches a fresh Production backup without a repeat notice."""
        from contextlib import ExitStack
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        base, env = self.production()
        r = base.r
        with ExitStack() as stack:
            use = stack.enter_context
            root = Path(use(TemporaryDirectory()))
            env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                       FLY_OPERATION="promote-production", GITHUB_RUN_ID="103", GITHUB_ACTOR="actor",
                       GITHUB_ACTOR_ID="7", GITHUB_TRIGGERING_ACTOR="actor", HG_ID="7", T2_ISOLATION_PROVED="yes",
                       RUNNER_TEMP=str(root), GITHUB_STEP_SUMMARY=str(root/"summary"))
            env.update(dict.fromkeys(("WARNING_SIGNING_KEY", "FLY_API_TOKEN", "RELEASE_TOKEN",
                                      "MPG_USERS_TOKEN", "MPG_BACKUP_TOKEN"), "fixture"))
            use(patch.multiple(r, ENV=env, STAGE="production", RELEASE="receiver", RECORD=root/"release.json"))
            use(patch.object(r, "Path", side_effect=lambda name: base.ROOT/name))
            proof = dict(digest=self.new["digest"], run="102", schema_head="one", previous_digest=base.IMAGE,
                         every_row="no", impact_declaration=base.SHA+":no", window_confirmed=True,
                         smoke="passed", smoke_digest=base.IMAGE, smoke_schema="one")
            row = dict(id="web", instance_id="1", image_ref=dict(digest=base.IMAGE),
                       config=dict(env=dict(INTEVIA_MODE="closed")))
            prior = dict(digest=base.IMAGE, target=r.approved().binding, schema_head="one", names=["core.one"],
                         count=1, sha256="e"*64, schema_sha256="d"*64, repair_sha256="9"*64, ordered_sha256="f"*64)
            old = dict(self.old, commit="d"*40, app=r.PROD, stage="production", database_target=prior["target"],
                       predecessor=prior, closure=repair.stamp(row), digest="sha256:"+"d"*64)
            use(patch.object(repair, "evidence", return_value=(old, "c"*64)))
            use(patch.object(repair, "observe", return_value=old["closure"]))
            use(patch.object(r, "read_site", return_value=prior))
            use(patch.object(r, "verify_test", return_value=proof))
            use(patch.object(r, "fleet", return_value=[row]))
            for name in ("check_addresses", "serving_target", "check_head", "check_blockers"):
                use(patch.object(r, name))
            arm = use(patch.object(r.warning, "arm"))
            use(patch.object(r.warning, "ed25519"))
            clock = [base.T-1]
            use(patch.object(r.time, "time", side_effect=lambda: clock[0]))
            use(patch.object(r.time, "monotonic", side_effect=lambda: clock[0]))
            use(patch.object(repair.time, "sleep", side_effect=lambda n: clock.__setitem__(0, clock[0]+n)))
            (root/"admission.json").write_text(json.dumps(base.w.admission(env, clock[0])))
            fresh = Mock()

            def backup(record, save, close, timing, *, early=False):
                if early:
                    return
                timing.sample = (clock[0], clock[0], clock[0])
                close(fresh=fresh)
                self.assertEqual(timing.phase, "close")
                raise SystemExit("fixture at backup")

            use(patch.object(r, "named_backup", side_effect=backup))
            use(patch.object(r, "database_after"))
            with self.assertRaisesRegex(r.ReportedError, "fixture at backup"):
                r.release(True)
            arm.assert_not_called()
            fresh.assert_called_once()

    def test_own_login(self):
        """The release's own login does not count as a changed database, and any other difference does."""
        from unittest.mock import patch

        same = dict(target="target", count=1, names=["core.one"], sha256="a", ordered_sha256="b", schema_sha256="c", repair_sha256="d")
        record = dict(predecessor=same, login="migrate_689")
        with patch.object(repair, "guard"), patch.object(repair, "read_quiet") as read:
            read.return_value = same
            repair.unchanged(Mock(), record, login=True)
            self.assertEqual(read.call_args.kwargs, {"login": record["login"]})
            read.return_value = dict(same, schema_sha256="different")
            with self.assertRaisesRegex(SystemExit, "Database differs"):
                repair.unchanged(Mock(), record, login=True)
            read.return_value = dict(same, repair_sha256="changed login")
            with self.assertRaisesRegex(SystemExit, "Database differs"):
                repair.unchanged(Mock(), record, login=True)
            read.return_value = dict(same, names=["core.two"])
            with self.assertRaisesRegex(SystemExit, "Database differs"):
                repair.unchanged(Mock(), record, login=True)

    def test_blip(self):
        """An answer that did not come is asked for again. Another generation refuses at once."""
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="push"):
            from ops.fly import release as r
        row = dict(id="web", instance_id="1", image_ref=dict(digest=self.closed["image"]),
                   config=dict(env=dict(INTEVIA_MODE="closed")))
        for second, calls in ((("web", "1"), 2), (("web", "2"), 2)):
            with patch.object(r.warning, "machine", side_effect=[r.warning.Temporary("host"), second]) as machine, \
                 patch.object(r.warning, "ready"), patch.object(r.warning, "pages"), \
                 patch.object(r.warning, "inventory", return_value=[row]), patch.object(r, "serving_target"), \
                 patch.object(r, "bound"), patch.object(r.warning.time, "sleep"):
                if second == ("web", "1"):
                    self.assertEqual(repair.observe(r, self.new, self.closed), self.closed)
                else:
                    with self.assertRaisesRegex(SystemExit, "generation changed"):
                        repair.observe(r, self.new, self.closed)
                self.assertEqual(machine.call_count, calls)

    def test_normalised_catalog(self):
        """One expected login is neutral; other catalog changes remain in the fingerprint."""
        import ast
        import hashlib
        import json
        from pathlib import Path

        tree = ast.parse((Path(repair.__file__).with_name("way_back_read.py")).read_text())
        namespace = dict(hashlib=hashlib, json=json)
        exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef)], []),
                     "reader", "exec"), namespace)
        row = lambda kind, value: (kind, json.dumps(value))
        original = [row("schema", {"name": "public"}), row("grantee", [101, "schema_admin", True, False, False])]
        added = [row("login", [102, "migrate_689"]), row("grantee", [102, "migrate_689", True, False, False]),
                 row("membership", [101, 102, 103, False, True, True])]
        cursor = Mock()
        cursor.fetchall.return_value = original
        before = namespace["public_schema"](cursor)
        cursor.fetchall.return_value = original + added
        self.assertEqual(namespace["public_schema"](cursor, "migrate_689"), before)
        cursor.fetchall.return_value = original + added + [row("relation", ["new table"])]
        self.assertNotEqual(namespace["public_schema"](cursor, "migrate_689"), before)
        self.assertIsNone(namespace["public_schema"](cursor, "migrate_690"))

    def test_observation_deadline(self):
        """A retry does not extend a shorter active phase."""
        from unittest.mock import patch
        from types import SimpleNamespace

        tick = [100.0]
        clock = SimpleNamespace(monotonic=lambda: tick[0], sleep=lambda n: tick.__setitem__(0, tick[0]+n))
        import os
        with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="push"):
            from ops.fly import release as r
        with patch.object(repair, "time", clock), patch.object(r.warning, "time", clock), \
             patch.object(r.warning, "machine", side_effect=r.warning.Temporary("fixture")) as machine:
            with self.assertRaisesRegex(SystemExit, "unconfirmed"):
                repair.observe(r, self.new, self.closed, deadline=102)
            self.assertEqual(tick[0], 102)
            self.assertEqual(machine.call_count, 1)
            self.assertEqual(machine.call_args.args[3], 102)

    def test_unhealthy_changed_machine_is_not_a_retry(self):
        """A changed generation, mode or image is a refusal even when health is unsettled."""
        from unittest.mock import patch
        from ops.fly import warning

        expected = self.closed
        row = dict(id=expected["machine"], instance_id=expected["instance"], state="started",
                   region="lhr", image_ref=dict(digest=expected["image"]),
                   config=dict(env=dict(INTEVIA_MODE=expected["mode"])), host_status="unhealthy")
        with patch.object(warning, "inventory") as inventory:
            for changed in (dict(row, instance_id="other"),
                            dict(row, image_ref=dict(digest="other")),
                            dict(row, config=dict(env=dict(INTEVIA_MODE="check")))):
                with self.subTest(changed=changed):
                    inventory.return_value = [changed]
                    with self.assertRaisesRegex(SystemExit, "changed"):
                        warning.machine("fixture", expected["image"], expected["mode"], 100,
                                        expected_generation=(expected["machine"], expected["instance"]))
            inventory.return_value = [row]
            with self.assertRaises(warning.Temporary):
                warning.machine("fixture", expected["image"], expected["mode"], 100,
                                expected_generation=(expected["machine"], expected["instance"]))

    def reader(self, answers):
        import ast
        import json
        from pathlib import Path
        import sys

        # A program for the website's own Machine: only its functions are taken from it, as in test_fly_health.
        tree = ast.parse((Path(repair.__file__).with_name("way_back_read.py")).read_text())
        connection, clock = Mock(), Mock()
        cursor = connection.cursor.return_value = Mock(__enter__=lambda one: one, __exit__=Mock(return_value=False))
        cursor.fetchone.side_effect = answers
        reader = dict(json=json, sys=sys, time=clock, connection=connection)
        exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef)], []), "reader", "exec"), reader)
        return reader["require_quiet"], cursor, clock

    def test_short_visitor(self):
        """A session that leaves within seconds does not end the repair, and one that stays does."""
        quiet, cursor, clock = self.reader([(True,), (False,)])
        quiet()
        clock.sleep.assert_called_once_with(1)
        quiet, cursor, clock = self.reader([(True,)] * 5)
        with patch_output() as said, self.assertRaises(SystemExit):
            quiet()
        self.assertEqual(said.getvalue(), '{"writers": true}\n')
        self.assertEqual(cursor.execute.call_count, 5)


def patch_output():
    import contextlib
    import io

    return contextlib.redirect_stdout(io.StringIO())
