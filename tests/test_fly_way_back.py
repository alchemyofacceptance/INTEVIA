"""Protected Fly recovery tests. Synthetic operator, control channel, database reads and Machines."""
from contextlib import chdir, redirect_stdout
from hashlib import sha256
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase

from intevia import fly_notice
with patch.dict(os.environ, RUNNER_TEMP=".", GITHUB_EVENT_NAME="workflow_dispatch", FLY_OPERATION="promote-production"):
    from ops.fly import way_back as back

r, w = back.r, back.w
ROOT = Path(__file__).resolve().parents[1]
D, E = ("sha256:" + c*64 for c in "de")
SHA = "b"*40
S, N = "source0123", "restored012345678"
T = int(datetime(2026, 12, 16, 14, 20, tzinfo=timezone.utc).timestamp())
HISTORY = [["auth", "0001_initial"], ["core", "0010_head"], ["sessions", "0001_initial"]]


class WayBackTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(sys, "argv", ["way_back.py", "run"]))
        self.enterContext(patch.object(r, "RECORD", self.root/"release.json"))
        self.enterContext(patch.object(r, "STAGE", "production"))
        self.enterContext(patch.object(r, "RELEASE", "fixture"))
        self.enterContext(patch.object(r, "MACHINES", "fixture"))
        self.enterContext(patch.object(r, "github", side_effect=self.github))
        self.enterContext(patch.object(r, "command", side_effect=self.command))
        self.enterContext(patch.object(r, "cli", side_effect=self.ssh))
        self.enterContext(patch.object(r, "check_addresses", side_effect=lambda stage: self.assertEqual(stage, self.stage)))
        self.enterContext(patch.object(r, "api", side_effect=self.api))
        self.enterContext(patch.object(r, "accounts", side_effect=self.accounts))
        self.enterContext(patch.object(r, "users", side_effect=self.users))
        self.enterContext(patch.object(w, "inventory", side_effect=self.inventory))
        self.enterContext(patch.object(w, "exchange", side_effect=self.exchange))
        self.enterContext(patch.object(w, "bounded", side_effect=lambda hosts, op, end: [op(h) for h in hosts]))
        self.enterContext(patch.object(w, "ed25519", return_value="proof"))
        self.enterContext(patch.object(fly_notice, "ed25519", return_value=True))
        self.enterContext(patch.object(fly_notice, "instant", side_effect=lambda: self.now))
        for name in ("time", "monotonic"):
            self.enterContext(patch.object(r.time, name, side_effect=lambda: self.now))
        self.enterContext(patch.object(r.time, "sleep", side_effect=self.advance))
        self.log = self.enterContext(redirect_stdout(StringIO()))

    def advance(self, delay):
        self.now += delay

    def start(self, stage="production", route="code", mode="live"):
        self.stage, self.route, self.now = stage, route, T-1200
        if mode != "live":
            self.now = T
        self.app = r.TEST if stage == "test" else r.PROD
        self.deploys, self.reads, self.calls = [], [], []
        # The opening of a restored database (step B8a): what the made-up Fly, GitHub and databases answer.
        self.acts, self.logins, self.stays, self.says = [], {}, False, {}
        self.answers = dict(backup="yes", record="yes", removals="yes", removal=[0, ""],
                            reading=dict(form="s015f4", fingerprint="f"*64, chains=2, entries=5, words=9, faults=0))
        self.approvals = [dict(state="approved", user=dict(id=9), environments=[dict(name="fly-production")])] * 2
        self.lose = self.later = self.wrong_target = self.short = self.unreadable = False
        self.matches = 1
        self.ending = "failure"
        self.notice = fly_notice.Notice()
        self.config = "fly.toml" if stage == "test" else "fly.production.toml"
        Path(self.config).write_text((ROOT/self.config).read_text().replace(r.LEGACY_PRODUCTION, S))
        operation = w.REHEARSE if stage == "test" else w.PROMOTE
        self.env = os.environ
        self.env.clear()
        self.env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF=r.REF, GITHUB_RUN_ATTEMPT="1",
                        GITHUB_SHA=SHA, GITHUB_RUN_ID="301", GITHUB_RUN_NUMBER="7", GITHUB_ACTOR="governor",
                        GITHUB_ACTOR_ID="9", HG_ID="9", GITHUB_TRIGGERING_ACTOR="governor", FLY_OPERATION=operation,
                        GITHUB_REPOSITORY="example/site", RELEASE_KIND="code", EVERY_ROW="no", WINDOW_CONFIRMED="true",
                        T2_ISOLATION_PROVED="yes", RUNNER_TEMP=str(self.root),
                        WARNING_PLAN=f"{SHA}|{E}|{T}|{T+300}|live", FLY_API_TOKEN="fixture", RELEASE_TOKEN="fixture",
                        GITHUB_STEP_SUMMARY=str(self.root/"page.md"))
        if stage == "production":
            self.env.update(MPG_CLUSTER_ID=S, MPG_USERS_TOKEN="fixture")
        r.STAGE = w.stage_for(self.env)
        r.RELEASE = "intevia-alpha-release-"+stage
        r.MACHINES = r.API+"/apps/"+r.RELEASE+"/machines"
        self.source = r.approved()
        self.q = dict(stage=stage, action="hold-"+route, release_run="201")
        self.runs = {}
        self.body = dict(stage=stage, run="201", actor_id=9, commit=SHA, app=self.app, digest=E,
                         database_target=self.source.binding, previous_digest=D if stage == "production" else "initial",
                         result="stopped", creation_attempt=True, cleanup_verified="yes",
                         predecessor=dict(digest=D, target=self.source.binding, schema_head="0010_head",
                                          count=len(HISTORY),
                                          sha256=sha256(w.canonical(HISTORY)).hexdigest()))
        if route == "data":
            self.env["WAY_BACK_ROW"] = "sample id 1 version 7"
            self.body.update(cluster=S, restore_original_id=S, backup_verified_at="2026-12-16T10:10:10Z",
                             backup=dict(cluster=S, id="backup1", type="full", size_bytes=101, status="completed",
                                         accepted_at="2026-12-16T10:10:01Z", started_at="2026-12-16T10:10:03Z",
                                         finished_at="2026-12-16T10:10:08Z"))
        Path("release").mkdir(exist_ok=True)
        self.file = Path("release/release.json")
        self.file.write_text(json.dumps(self.body))
        self.machine = dict(id="abc123", instance_id="original", state="started", region="lhr",
                            host_status="ok", image_ref=dict(digest=E), checks=[dict(status="passing")],
                            config=dict(env=dict(self.source.connection, INTEVIA_MODE=mode,
                                                 INTEVIA_POSTGRES_USER="intevia_web",
                                                 INTEVIA_DATABASE_TARGET=self.source.binding)))

    def github(self, path):
        if path == "/git/ref/heads/fly-trial":
            return {"object": {"sha": SHA}}
        if path.endswith("/approvals"):
            self.assertEqual(path, "/actions/runs/" + self.env["GITHUB_RUN_ID"] + "/approvals")
            return self.approvals
        run = path.split("/")[-1]
        self.assertIn(run, ["201", *self.runs])
        hold = run in self.runs
        return dict(id=int(run), path=".github/workflows/way-back.yml" if hold else r.WORKFLOW, run_attempt=1,
                    run_number=self.runs.get(run, 12), head_sha=SHA, actor=dict(id=9),
                    head_repository=dict(full_name="example/site"), head_branch="fly-trial", status="completed",
                    event="workflow_dispatch" if hold or self.stage == "production" else "push", conclusion="success" if hold else self.ending)

    def api(self, url, token):
        self.calls.append(url)
        if url == r.MACHINES:
            self.assertEqual(token, "RELEASE_TOKEN")
            return []
        self.assertEqual(url, r.API+"/apps/"+self.app+"/machines")
        return [self.machine]

    def accounts(self, record, cluster=None, until=None):
        self.assertEqual(r.bound(record), r.approved())
        return {"intevia_web", "fly-user", *self.logins.get(cluster, ())}

    def users(self, record, action, *args, cluster=None):
        name = args[args.index("-u")+1]
        self.acts.append((action, cluster, *(args[args.index("-r")+1:][:1] if "-r" in args else ())))
        if action == "create":
            self.logins.setdefault(cluster, set()).add(name)
        elif action == "delete" and not self.stays:
            self.logins[cluster].discard(name)
        return json.dumps(dict(password="private-word")).encode()

    def sent(self, payload):
        # The two small programs of the opening, as the website's Machine would answer them.
        first, _, program = payload.partition(b"\n")
        given = json.loads(eval(first[len(b"GIVEN = "):].decode()))
        if program == (ROOT/"ops/fly/opening_read.py").read_bytes():
            self.acts.append(("answers", given["host"].split(".")[1]))
            return b"INTEVIA opening answers: " + json.dumps(self.answers).encode()
        self.assertEqual(program, (ROOT/"ops/fly/opening_write.py").read_bytes())
        self.assertEqual((given["password"], given["login"]), ("private-word", "opening_" + self.env["GITHUB_RUN_ID"]))
        where = given["host"].split(".")[1]
        self.acts.append((given["act"], where))
        said = self.says.get((given["act"], where), dict(leave="left", open="opened", rehearse="taken").get(given["act"], "refused by the rule"))
        return b"INTEVIA opening write: " + json.dumps(said).encode()

    def inventory(self, app, end):
        self.assertEqual(app, self.app)
        return [self.machine]

    def exchange(self, url, *, data=None, proof=None, page=False):
        host = url.split("/")[2]
        self.assertIn(host, w.HOSTS[self.stage])
        self.calls.append(url)
        mode = self.machine["config"]["env"]["INTEVIA_MODE"]
        if data:
            self.assertEqual(mode, "live")
            result = self.notice.control(data, proof, self.stage, host, "fixture")
            if self.short and result.get("elapsed", 0) >= 900:
                result["elapsed"] = 899
            return json.dumps(result).encode(), {"Cache-Control": "no-store"}
        if page:
            self.assertIn(mode, ("closed", "check"))
            return b"back shortly", {"Cache-Control": "no-store", "Retry-After": "60"}
        return (b"closed" if mode == "closed" else b"ready"), {"X-Intevia-Core-Applied": "0010_head"}

    def command(self, args, fly=False):
        if "deploy" not in args:
            self.assertTrue("auth" in args or args == ["docker", "pull", r.IMAGE+"@"+D])
            return
        self.assertEqual(args[args.index("--app")+1], self.app)
        config = r.tomllib.loads(Path(args[args.index("--config")+1]).read_text())
        self.assertEqual(config["app"], self.app)
        values = config["env"]
        values.update(args[i+1].split("=", 1) for i, arg in enumerate(args) if arg == "--env")
        digest = args[args.index("--image")+1].split("@")[1]
        mode = values["INTEVIA_MODE"]
        if mode == "closed":
            self.assertGreaterEqual(self.now, T)
        self.deploys.append((mode, digest, r.db.checked(values).binding))
        self.machine.update(config=dict(env=values), instance_id=str(len(self.deploys)), image_ref=dict(digest=digest))
        self.notice = fly_notice.Notice()
        if mode == "live" and self.lose:
            raise TimeoutError("private response")

    def ssh(self, args, token, payload, timeout=None):
        self.assertEqual(args[:6], ["ssh", "console", "--app", self.app, "--machine", "abc123"])
        self.assertEqual(token, "FLY_API_TOKEN")
        if payload.startswith(b"GIVEN = "):
            return self.sent(payload)
        for guard in (b"REPEATABLE READ, READ ONLY", b'os.environ["FLY_APP_NAME"] != app', b"info.host != host",
                      b"info.port != 5432", b'settings_dict["HOST"] != host', b'"PGHOSTADDR" in os.environ',
                      b'!= "verify-full"', b'("intevia", "intevia_web", "intevia_web", 17)', b"ORDER BY app,name,id"):
            self.assertIn(guard, payload)
        values = self.machine["config"]["env"]
        self.reads.append(values["INTEVIA_MODE"])
        host = values["INTEVIA_POSTGRES_HOST"]
        if self.unreadable:
            raise TimeoutError("private connection")
        suffix = " "+self.env["WAY_BACK_ROW"] if self.route == "data" else ""
        self.assertTrue(args[-1].endswith(" "+host+suffix))
        history = [*HISTORY]
        if self.later == "replace":
            history[0] = ["auth", "0002_changed"]
        elif self.later:
            history.insert(1, ["auth", "0002_later"])
        answer = dict(host=self.source.host if self.wrong_target else host, identity=True, count=len(history),
                      sha256=sha256(w.canonical(history)).hexdigest())
        if suffix:
            answer["matches"] = self.matches
        else:
            answer["names"] = [".".join(entry) for entry in history]  # As way_back_read.py answers.
        return json.dumps(answer).encode()

    def dispatch(self):
        self.env.update(REQUEST=json.dumps(self.q), WARNING_SIGNING_KEY="synthetic-private")
        back.main()
        if self.q["action"] == "open-data":
            # As the workflow does: the first job's record goes to the second job, which waits for its own approval.
            Path("answered").mkdir(exist_ok=True)
            Path("way-back.json").replace("answered/way-back.json")
            self.env["WARNING_SIGNING_KEY"] = "synthetic-private"
            with patch.object(sys, "argv", ["way_back.py", "open"]):
                back.main()

    def hold(self, ident="301", sequence=7):
        self.env.update(GITHUB_RUN_NUMBER=str(sequence), GITHUB_RUN_ID=ident)
        self.q.update(hold_run="", action="hold-"+self.route, last_removal="")
        self.dispatch()
        self.runs[ident] = sequence
        Path("hold").mkdir(exist_ok=True)
        Path("way-back.json").replace("hold/way-back.json")
        self.env.update(GITHUB_RUN_NUMBER=str(sequence+1), GITHUB_RUN_ID=str(int(ident)+1))
        self.q.update(hold_run=ident, action="open-"+self.route, last_removal="0 -" if self.route == "data" else "")
        return json.loads(Path("hold/way-back.json").read_bytes())

    def refused(self, message):
        with self.assertRaisesRegex(SystemExit, message) as stop:
            self.dispatch()
        self.assertIn("WAY BACK STOP", str(stop.exception))
        self.assertNotIn("private", str(stop.exception))
        self.assertEqual(len(str(stop.exception).splitlines()), 1)

        failure = json.loads(Path("failed.json").read_bytes())
        self.assertEqual(failure["result"], "failed")
        self.assertIn(failure["cause"], str(stop.exception))
        self.assertNotIn("private", json.dumps(failure))

    def test_both_production_returns(self):
        """Return on the same database or a new approved one using only the failed release and latest hold."""
        for route, target in (("code", S), ("data", N)):
            self.start(route=route)
            # A failed plan check made no change. An interrupted migration needs the restored route.
            kind = "code" if route == "code" else "migration"
            self.file.write_text(json.dumps(dict(self.body, sent="yes", slot=dict(kind=kind))))
            self.assertGreaterEqual(self.hold()["warning_seconds"], 900)
            if route == "data":
                self.now += 7200
                self.env["MPG_CLUSTER_ID"] = N
                receipt = self.hold("303", 8)
                self.assertEqual(receipt["backup"], "backup1")
                self.assertEqual(receipt["serving"], "production:"+S)
                self.assertEqual(receipt["database_target"], "production:"+N)
            self.now += 1800  # Longer than the warning slot and still inside the hour.
            self.dispatch()
            self.assertEqual(self.deploys, [("closed", E, "production:"+S), ("check", D, "production:"+target),
                                            ("live", D, "production:"+target)])
            self.assertEqual(self.reads, ["check", "check", "live"] if route == "data" else ["live", "check", "live"])
            self.assertEqual(json.loads(Path("way-back.json").read_bytes())["result"], "opened")
            self.assertEqual(self.env["MPG_CLUSTER_ID"], target)
            self.assertNotIn("private", Path("way-back.json").read_text())
            self.assertIn("WAY BACK opened", self.log.getvalue())

    def test_hold_authority_identity_age_and_use(self):
        """Refuse altered evidence, an initial release, wrong actors and stale or failed holds while closed."""
        self.start(mode="closed")
        good = self.file.read_bytes()
        self.file.unlink()
        self.refused("expired release")
        for change, reason in ((dict(predecessor="initial"), "no previous image"),
                               (dict(previous_digest=E), "image or cleanup")):
            self.file.write_text(json.dumps(dict(self.body, **change)))
            self.refused(reason)
        self.file.write_bytes(good)
        self.hold()
        for changes, message in (({"GITHUB_RUN_NUMBER": "9"}, "reused"), ({"GITHUB_ACTOR_ID": "8"}, "Governor"),
                                 ({"GITHUB_RUN_ATTEMPT": "2"}, "Governor"), ({"MPG_CLUSTER_ID": N}, "recorded database")):
            with patch.dict(self.env, changes):
                self.refused(message)
        with patch.dict(self.q, hold_run="201"):
            self.refused("Wrong source")
        for change, message in ((dict(conclusion="failure"), "Unconfirmed hold"), (dict(actor=dict(id=8)), "Wrong source")):
            with patch.object(r, "github", side_effect=lambda path: dict(
                    self.github(path), **(change if path.endswith("/301") else {}))):
                self.refused(message)
        with patch.dict(self.machine, instance_id="changed"):
            self.refused("generation changed")
        self.file.write_bytes(good+b" ")
        self.refused("stale hold")
        self.file.write_bytes(good)
        self.now += 3601
        self.refused("stale hold")
        self.now -= 3601
        # Even with a successful outer run and forged filename the failed record cannot authorise open.
        failure = json.loads(Path("failed.json").read_bytes())
        self.runs["302"] = 8
        self.env.update(GITHUB_RUN_ID="303", GITHUB_RUN_NUMBER="9")
        self.q.update(hold_run="302")
        Path("hold/way-back.json").write_text(json.dumps(failure))
        self.refused("stale hold")
        self.assertFalse(self.deploys)
        self.assertEqual(self.machine["config"]["env"]["INTEVIA_MODE"], "closed")

    def unsure(self, **change):
        """The record of a release whose Machine Fly never confirmed: the login is gone, nothing was sent."""
        body = dict(self.body, release_app=r.RELEASE, machine_name="migration-201",
                    creation_unconfirmed="migration-201", absent="yes", **change)
        del body["cleanup_verified"]
        self.file.write_text(json.dumps(body))

    def test_a_machine_that_was_never_made_does_not_shut_the_way_back(self):
        """326, S2. The record is not sure. A fresh look finds the release app empty, and the site opens again."""
        for stage in ("test", "production"):
            self.start(stage, mode="closed")
            self.unsure()
            self.hold()
            self.calls.clear()
            self.dispatch()
            self.assertEqual(self.calls[0], r.MACHINES, "The opening must look for itself too.")
            self.assertEqual([d[0] for d in self.deploys], ["check", "live"])
            self.assertEqual(json.loads(Path("way-back.json").read_bytes())["result"], "opened")

    def test_a_release_machine_that_is_there_stops_the_way_back_by_name(self):
        """326, S2. The Machine was made after all, or another is there, or Fly cannot say: nothing is deployed."""
        self.start("test", mode="closed")
        self.unsure()
        for found, message in (("migration-201", "migration-201 was made after all and is still there"),
                               ("migration-199", "Another release Machine is there")):
            with patch.object(r, "machines", return_value=[dict(name=found, state="stopped")]):
                self.refused(message)
        with patch.object(r, "machines", side_effect=TimeoutError("private")):
            self.refused("TimeoutError during looking for the release Machine")
        self.assertFalse(self.deploys)

    def test_one_empty_list_does_not_let_the_way_back_go_on(self):
        """TAR-1: direction 354, B. The way back looks a second time before it calls the release app empty."""
        self.start("test", mode="closed")
        self.unsure()
        with patch.object(r, "machines", side_effect=[[], [dict(name="migration-201", state="stopped")]]), \
                patch.object(back.time, "sleep") as pause:
            self.refused("migration-201 was made after all and is still there")
        pause.assert_called_once_with(2)
        self.assertFalse(self.deploys)

    def test_a_fresh_look_never_settles_a_login_or_a_migration(self):
        """326, S2. Only the unconfirmed Machine is looked at afresh. A login not proved gone, a login sent, or a
        name that is not this release's is refused as before, and Fly is not asked."""
        self.start("test", mode="closed")
        for change in (dict(absent=None), dict(sent="yes"), dict(machine_hold="held"),
                       dict(creation_unconfirmed="migration-199"), dict(release_app="other"), dict(creation_unconfirmed=None)):
            self.unsure()
            self.file.write_text(json.dumps(dict(json.loads(self.file.read_bytes()), **change)))
            with self.subTest(change=change):
                self.refused("Release, image or cleanup differs")
        self.assertNotIn(r.MACHINES, self.calls)
        self.assertFalse(self.deploys)

    def test_a_cancelled_release_whose_record_is_clean_can_be_opened_again(self):
        """326 box 2, row 9. Cancelled on GitHub after the site closed: the same clean record opens the same door."""
        self.start("test", mode="closed")
        self.ending = "cancelled"
        self.hold()
        self.dispatch()
        self.assertEqual([d[0] for d in self.deploys], ["check", "live"])
        self.assertEqual(json.loads(Path("way-back.json").read_bytes())["result"], "opened")

    def test_a_cancelled_release_that_is_not_clean_is_refused_and_the_words_say_why(self):
        """326 box 2, row 9, the guard. No clean record, no record, or any other ending: refused before any action."""
        self.start("test", mode="closed")
        for ending in ("skipped", "neutral", "action_required", "stale", "startup_failure", None):
            self.ending = ending
            self.refused("Unconfirmed release run")
        self.ending = "cancelled"
        for lie in ({}, dict(run_conclusion="failure"), dict(sent="yes", migration_exit=0)):
            body = dict(self.body, **lie)
            del body["cleanup_verified"]
            self.file.write_text(json.dumps(body))
            self.refused("was cancelled or timed out, and its record does not show that its Machine and its login are gone")
        self.file.unlink()
        self.refused("Missing or expired release record")
        self.file.write_text(json.dumps(self.body))
        self.hold()
        with patch.object(r, "github", side_effect=lambda path: dict(
                self.github(path), **(dict(conclusion="cancelled") if path.endswith("/301") else {}))):
            self.refused("Unconfirmed hold run")
        self.assertFalse(self.deploys)

    def test_a_timed_out_release_is_taken_on_the_same_proof_as_a_cancelled_one(self):
        """TAR-1: direction 354, N5. GitHub's "timed_out" opens a clean record and refuses one that is not."""
        self.start("test", mode="closed")
        self.ending = "timed_out"
        clean = self.file.read_bytes()
        body = dict(self.body)
        del body["cleanup_verified"]
        self.file.write_text(json.dumps(body))
        self.refused("was cancelled or timed out, and its record does not show")
        self.assertFalse(self.deploys)
        self.file.write_bytes(clean)
        self.hold()
        self.dispatch()
        self.assertEqual([d[0] for d in self.deploys], ["check", "live"])

    def test_a_machine_that_was_read_and_is_gone_does_not_shut_the_way_back(self):
        """TAR-1: direction 354, row 7 of return 326. Removal unconfirmed, nothing sent: the way back asks Fly."""
        self.start("test", mode="closed")
        body = dict(self.body, release_app=r.RELEASE, machine_name="migration-201", machine_id="abc", absent="yes")
        del body["cleanup_verified"]
        self.file.write_text(json.dumps(body))
        there = [dict(name="migration-201", state="stopped")]
        with patch.object(r, "machines", return_value=there):
            self.refused("is still there. No login was sent to it")
        self.hold()
        self.calls.clear()
        self.dispatch()
        self.assertEqual(self.calls[:2], [r.MACHINES, r.MACHINES])
        self.assertEqual([d[0] for d in self.deploys], ["check", "live"])

    def test_a_record_too_large_to_read_is_refused_in_its_own_words(self):
        """TAR-1: direction 354, C1-2241. A record over the limit is not called missing or expired."""
        self.start("test", mode="closed")
        self.file.write_text(json.dumps(self.body).ljust(r.RECORD_BYTES))
        self.refused("release record is too large to read .65536 bytes or more")
        self.assertFalse(self.deploys)

    def test_the_record_of_a_failed_production_release_is_small_enough_to_go_back_with(self):
        """TAR-1: direction 359, F4. A failed Production release writes about 9,000 bytes. The way back reads it."""
        self.start("production", mode="closed")
        self.body["phase_times"] = [dict(phase="waiting for one completed full backup", started_at="2026-12-26T00:00:00.000Z",
                                         ended_at="2026-12-26T00:00:00.000Z")] * 64
        self.file.write_text(json.dumps(self.body))
        self.assertGreater(self.file.stat().st_size, 9000)
        self.hold()
        self.dispatch()
        self.assertEqual([d[0] for d in self.deploys], ["check", "live"])

    def test_a_held_machine_does_not_shut_the_way_back_to_the_backup(self):
        """378. An unproved end holds the Machine, so that release is never "verified". The backup is still the way back."""
        for change in (dict(machine_hold="no exit event"), dict(machine_hold="out of memory"), dict(migration_exit=0)):
            with self.subTest(change=change):
                self.start(route="data")
                body = dict(self.body, sent="yes", release_app=r.RELEASE, machine_name="migration-201", machine_id="abc",
                            absent="yes", **change)
                del body["cleanup_verified"]
                self.file.write_text(json.dumps(body))
                with patch.object(r, "machines", return_value=[dict(name="migration-201", state="stopped")]):
                    self.refused("held for inspection, or its removal was not confirmed")
                self.hold()
                self.env["MPG_CLUSTER_ID"] = N
                self.hold("303", 9)
                self.dispatch()
                self.assertEqual(self.deploys[-1], ("live", D, "production:"+N))
                self.file.write_text(json.dumps(dict(body, absent=None)))
                self.refused("Release, image or cleanup differs")
                self.start()
                self.file.write_text(json.dumps(body))
                self.refused("Release, image or cleanup differs")
                self.assertFalse(self.deploys)

    def test_well_ended_change_and_unknown_end_are_distinct(self):
        """RS-14. Cleanup alone cannot settle a migration, but a clean exit with unchanged history can."""
        self.start("test", mode="closed")
        for code in (None, 1, False):
            self.file.write_text(json.dumps(dict(self.body, sent="yes", migration_exit=code)))
            self.refused("Migration end unproved")
            self.assertFalse(self.deploys)
        self.file.write_text(json.dumps(dict(self.body, sent="yes", migration_exit=0)))
        self.hold()
        self.dispatch()
        self.assertEqual([d[0] for d in self.deploys], ["check", "live"])

    def test_history_changes_during_the_last_blocker_check(self):
        """Check the database after the last slow blocker check, before deploying live."""
        self.start("test", mode="closed")
        self.hold()
        blockers = r.check_blockers

        def check(*args, **kwargs):
            blockers(*args, **kwargs)
            if self.deploys:
                self.later = "replace"

        with patch.object(r, "check_blockers", side_effect=check):
            self.refused("Migration history changed. Do not open")
        self.assertEqual([d[0] for d in self.deploys], ["check"])

    def test_wrong_stage_is_named(self):
        """RS-15. A wrong-stage file gets a separate reason before any deployment."""
        self.start("test", mode="closed")
        self.file.write_text(json.dumps(dict(self.body, stage="production")))
        self.refused("Wrong stage for release record")
        self.assertFalse(self.deploys)

    def test_history_and_restored_target(self):
        """Compare before warning, keep the later gate on a failed read and require the current row only for a copy."""
        self.start()
        self.later = "replace"
        self.refused("database has changed since the previous version.*Repair it forward.*Do not use a restored copy")
        self.assertEqual(self.reads, ["live"])
        self.assertEqual(self.machine["config"]["env"]["INTEVIA_MODE"], "live")
        self.assertFalse(self.deploys or self.notice.active or w.receipt().exists())
        self.unreadable = True
        self.assertEqual(self.hold()["mode"], "closed")
        self.assertIn("Database read command failed", self.log.getvalue())
        self.assertIn("Holding anyway", self.log.getvalue())
        self.assertNotIn("private connection", self.log.getvalue())
        self.unreadable = False
        self.later = True
        self.refused("Migration history")
        self.assertEqual(self.machine["config"]["env"]["INTEVIA_MODE"], "check")
        self.assertEqual([d[0] for d in self.deploys], ["closed", "check"])
        self.start(route="data")
        del self.env["WAY_BACK_ROW"]
        self.refused("Set WAY_BACK_ROW")
        self.assertFalse(self.deploys or self.reads)
        self.env["WAY_BACK_ROW"] = "sample id 1 version 7"
        self.hold()
        self.refused("different restored cluster")
        self.env["MPG_CLUSTER_ID"] = N
        self.refused("stale hold")
        self.hold("303", 9)
        with patch.dict(self.env, MPG_CLUSTER_ID="other0123"):
            self.refused("stale hold")
        with patch.dict(self.env, WAY_BACK_ROW=""):
            self.refused("Set WAY_BACK_ROW")
        self.assertEqual(self.reads, [])
        self.wrong_target = True
        self.refused("wrong website or direct connection")
        failure = json.loads(Path("failed.json").read_bytes())
        self.assertEqual((failure["site"],failure["generation"]), ("closed", ["abc123", "2"]))
        self.assertTrue(failure["started"] and failure["finished"])
        self.assertEqual(self.machine["config"]["env"]["INTEVIA_MODE"], "check")
        self.wrong_target = False
        self.assertEqual(self.hold("305", 11)["serving"], "production:"+N)
        self.env["WAY_BACK_ROW"] = "sample id 2 version 8"
        self.matches = 0
        self.refused("known record exactly once")
        self.assertNotIn("sample id", Path("failed.json").read_text())
        self.assertEqual(self.machine["config"]["env"]["INTEVIA_MODE"], "check")
        self.matches = 1
        self.hold("307", 13)
        self.dispatch()
        self.assertEqual([d[0] for d in self.deploys], ["closed", "check", "check", "check", "live"])
        self.assertEqual(self.deploys[-1], ("live", D, "production:"+N))

    def test_warning_and_uncertain_live(self):
        """A short warning cannot close, and losing a live reply never sends a second live command."""
        self.start()
        self.short = True
        self.refused("15-minute")
        self.assertFalse(self.deploys)
        self.assertIsNone(self.notice.active)
        self.start()
        self.hold()
        self.lose = True
        self.refused("Live result uncertain")
        failure = json.loads(Path("failed.json").read_bytes())
        self.assertEqual(failure["site"], "opening")
        self.assertIn("live_requested", failure)
        self.env.update(GITHUB_RUN_NUMBER="9", GITHUB_RUN_ID="303")
        self.refused("reused")
        self.assertEqual([d[0] for d in self.deploys], ["closed", "check", "live"])

    def test_isolated_test_stage(self):
        """Test uses only the private Machine and its grants, and refuses a data return before provider access."""
        self.start("test", "data")
        self.refused("C1-1335")
        self.assertFalse(self.calls)
        self.start("test")
        with patch.dict(self.env, MPG_USERS_TOKEN="fixture"):
            self.refused("Production grant")
        self.hold()
        self.dispatch()
        self.assertEqual(self.deploys, [("closed", E, "test:volume"), ("check", D, "test:volume"),
                                        ("live", D, "test:volume")])
        self.assertFalse(any("production" in url or "openintevia.app" in url for url in self.calls))
        self.assertNotIn("MPG_CLUSTER_ID", self.env)
        workflow = (ROOT/".github/workflows/way-back.yml").read_text()
        self.assertIn("environment: ${{ inputs.stage == 'production' && 'fly-production' || 'fly-test-warning' }}", workflow)
        self.assertIn("WAY_BACK_ROW: ${{ inputs.stage == 'production' && endsWith(inputs.action, '-data') && "
                      "vars.WAY_BACK_ROW || '' }}", workflow)
        # Twice on Production: the job of the way back, and the job that opens a restored database (step B8a).
        for stage, names, times in (("production", ("vars.MPG_CLUSTER_ID", "secrets.MPG_USERS_TOKEN"), 2),
                                    ("test", ("secrets.TEST_PROXY_TOKEN", "secrets.TEST_DB_ADMIN"), 1)):
            for name in names:
                self.assertEqual(workflow.count(name), times)
                self.assertEqual(workflow.count(f"${{{{ inputs.stage == '{stage}' && {name} || '' }}}}"), times)
        for live, test, uses in (("WARNING_SIGNING_KEY", "TEST_WARNING_SIGNING_KEY", 3),
                                 ("PRODUCTION_FLY_API_TOKEN", "TEST_FLY_API_TOKEN", 2),
                                 ("PRODUCTION_RELEASE_TOKEN", "TEST_RELEASE_TOKEN", 2)):
            self.assertEqual(workflow.count(f"${{{{ secrets[inputs.stage == 'production' && '{live}' || '{test}'] }}}}"), uses)
