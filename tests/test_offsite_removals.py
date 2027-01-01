"""The off-site copy and the list of removals beside it (direction 227). No database, no bucket, no Machine, no key."""
import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import textwrap
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from intevia import fly_database

ROOT = Path(__file__).resolve().parents[1]
MONTH, HOUR = "2026-12", 3600000
HOME = "production:newcluster01"
LIST = (b'{"v": 2, "list": "intevia-removals-carried-out", "lines": 1, "written": "2026-12-25T03:33:00+00:00", '
        b'"home": "production:newcluster01", "site": "ab", "opened": "FIRST"}\n'
        b'{"v": 1, "number": "AAAA-AAAA"}\n')


def exporter():
    spec = importlib.util.spec_from_file_location("export", ROOT / "ops/backup/export.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExporterTests(SimpleTestCase):
    def run_copy(self, *, tables=b"6\n", text=LIST, list_code=0, monthly="0"):
        """One run of copy(), with psql, age, pg_dump, the bucket and the clock stood in for. Returns what was uploaded and said.

        The exporter takes only the present month, so its own clock is held at MONTH: no later month stops these tests."""
        x, sent = exporter(), []
        self.plain = []

        def run(cmd, **kwargs):
            if cmd[0] == x.PSQL:
                asked = cmd[-2:]
                if asked[0] == "-f":
                    self.assertEqual(Path(asked[1]).name, "removals_list.sql")
                    return SimpleNamespace(returncode=list_code, stdout=text)
                return SimpleNamespace(returncode=0, stdout=tables)
            self.plain.append(kwargs["input"])
            return SimpleNamespace(returncode=0, stdout=b"locked:" + hashlib.sha256(kwargs["input"]).digest())

        def request(url, auth, body, headers):
            data = body.read()
            sent.append((headers["X-Bz-File-Name"], data))
            return dict(fileId=f"id{len(sent)}", fileName=headers["X-Bz-File-Name"], contentLength=len(data),
                        contentSha1=hashlib.sha1(data).hexdigest(), action="upload", bucketId="bucket")

        temporary = x.tempfile.TemporaryFile
        said = io.StringIO()
        with patch.object(x, "recipient", lambda: ["age"]), patch.object(x, "database", dict), \
                patch.object(x, "populated", lambda env: None), \
                patch.object(x, "authorize", lambda *a: lambda op: dict(uploadUrl="u", authorizationToken="t")), \
                patch.object(x, "encrypt", lambda out, cmd, env: out.write(b"the locked copy")), \
                patch.object(x, "request", request), patch.object(x.sp, "run", run), \
                patch.object(x.tempfile, "TemporaryFile", lambda dir=None: temporary()), \
                patch.object(x, "time", SimpleNamespace(strftime=time.strftime, gmtime=lambda: time.strptime(MONTH, "%Y-%m"))), \
                patch.dict(sys.modules, fly_database=fly_database), patch.object(sys, "path", list(sys.path)), \
                patch.dict(os.environ, INTEVIA_DATABASE_TARGET=HOME, BACKUP_RUN="7-1", BACKUP_MONTHLY=monthly, BACKUP_MONTH=MONTH, B2_BUCKET_ID="bucket"), \
                redirect_stdout(said):
            try:
                x.copy()
                stopped = ""
            except SystemExit as error:
                stopped = str(error)
        return dict(sent), said.getvalue(), stopped

    def test_the_list_goes_out_beside_its_copy_under_the_copys_own_run(self):
        """In a simulated monthly backup, the daily and monthly copies and removals list are sent under one run name, and the sample removal number is absent from the sent list bytes."""
        sent, _, stopped = self.run_copy(monthly="1")
        self.assertEqual(stopped, "")
        self.assertEqual(list(sent), [f"copies/{folder}/{MONTH}/7-1.{end}" for folder, end in
                                      (("daily", "dump.age"), ("monthly", "dump.age"), ("removals", "jsonl.age"))])
        self.assertNotIn(b"AAAA", sent[f"copies/removals/{MONTH}/7-1.jsonl.age"], "It leaves locked.")

    def test_a_copy_whose_list_failed_is_a_failed_run_and_the_copy_is_kept(self):
        """In six simulated backup failures involving the removals list, the run explains the failure and still sends the daily copy."""
        for fault, why in ((dict(list_code=3), "psql failed (3)"), (dict(text=LIST.splitlines(True)[0]), "cut short"),
                           (dict(text=b""), "cut short"), (dict(tables=b"3\n"), "some of its tables are missing"),
                           (dict(text=LIST.replace(b"newcluster01", b"oldcluster01")), "could not be read"),
                           (dict(text=LIST.replace(b'"FIRST"', b'"NOT_CLEARED"')), "is a restored copy, and stays shut")):
            with self.subTest(why):
                sent, _, stopped = self.run_copy(**fault)
                self.assertIn("The copy was made. Its list of removals was not: ", stopped)
                self.assertIn(why, stopped)
                self.assertEqual(list(sent), [f"copies/daily/{MONTH}/7-1.dump.age"])

    def test_every_list_has_the_same_size_and_the_public_log_never_prints_it(self):
        """The log of a run can be read by anybody. Neither the locked file nor the log says that somebody was removed."""
        one = json.dumps(dict(v=1, number="BBBB-BBBB", posts=["x" * 36] * 9)).encode() + b"\n"
        sizes = []
        for extra in (0, 1, 40):
            text = LIST.replace(b'"lines": 1', b'"lines": %d' % (1 + extra)) + one * extra
            self.assertEqual(self.run_copy(text=text)[2], "")
            sizes.append(len(self.plain[-1]))
            self.assertEqual(len([line for line in self.plain[-1].splitlines() if line.strip()]), 2 + extra)
        self.assertEqual(sizes, [65536] * 3)

    def test_the_copy_stops_where_the_website_is_joined_to_another_database(self):
        """After a restore the old cluster may still answer. The backup names one cluster by one setting, and copies
        only while the website says the same."""
        x = exporter()
        settings = dict(fly_database.target("production", HOME).connection, INTEVIA_DATABASE_TARGET=HOME, FLY_REGION="lhr",
                        INTEVIA_POSTGRES_USER="intevia_backup", INTEVIA_POSTGRES_PASSWORD="governed-test-password")

        def ask(says, **over):
            env = {key: value for key, value in (settings | over).items() if value is not None}
            with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, fly_database=fly_database), \
                    patch.object(sys, "path", list(sys.path)), patch.object(x.os, "access", return_value=True), \
                    patch.object(x, "joined", return_value=says):
                try:
                    return x.database()["PGHOST"]
                except SystemExit as stopped:
                    return str(stopped)
        self.assertEqual(ask(HOME), "direct.newcluster01.flympg.net")
        self.assertEqual(ask(HOME, INTEVIA_POSTGRES_HOST="direct.3x9jv028vzp06qp7.flympg.net"), "direct.newcluster01.flympg.net",
                         "A host left from before a move does not matter: it follows from the one setting.")
        self.assertIn("The website is joined to production:newcluster01 and this backup is set to production:3x9jv028vzp06qp7.",
                      ask(HOME, INTEVIA_DATABASE_TARGET=fly_database.FIRST_HOME))
        self.assertIn("did not say which database", ask(""))
        self.assertIn("Set INTEVIA_DATABASE_TARGET", ask(HOME, INTEVIA_DATABASE_TARGET=None))
        self.assertNotIn("3x9jv028vzp06qp7", (ROOT / "ops/backup/export.py").read_text() + (ROOT / "fly.backup.toml").read_text())

    def test_the_website_is_asked_and_its_answer_is_read_open_or_shut(self):
        """With simulated website replies, the exporter accepts the valid home value for both open and closed responses and rejects the two tested missing or invalid values."""
        x = exporter()
        for header, status, wanted in ((HOME, 200, HOME), (HOME, 503, HOME), (None, 200, ""), ("<b>", 200, "")):
            with self.subTest(header=header, status=status), patch.object(x.time, "sleep"), \
                    patch.object(x.http.client, "HTTPSConnection") as site:
                said = {fly_database.HOME_HEADER: header}
                site.return_value.getresponse.return_value = SimpleNamespace(status=status, getheader=said.get, read=lambda size: b"ready")
                self.assertEqual(x.joined(fly_database), wanted)
                for body, mode in ((b"closed", None), (b"ready", "check")):
                    said[fly_database.MODE_HEADER] = mode
                    site.return_value.getresponse.return_value.read = lambda size, body=body: body
                    with self.assertRaisesRegex(SystemExit, "closed for a release. Nothing was copied"):
                        x.joined(fly_database)
                site.assert_called_with("intevia-alpha-production.fly.dev", timeout=20)

    def test_before_its_tables_exist_the_run_says_so_and_still_makes_the_copy(self):
        """In a simulated backup before removals tables exist, the run reports their absence, sends only the daily copy and does not report failure."""
        sent, said, stopped = self.run_copy(tables=b"0\n")
        self.assertEqual((stopped, said.count("\n")), ("", 1))
        self.assertIn("this database has no removals tables yet", said)
        self.assertEqual(list(sent), [f"copies/daily/{MONTH}/7-1.dump.age"])

    def test_the_image_carries_the_list_and_nothing_is_switched_on(self):
        """The backup Dockerfile includes the removals-list instructions and the workflow file says backup commissioning is off."""
        self.assertIn("ops/backup/removals_list.sql ./", (ROOT / "ops/backup/Dockerfile").read_text(encoding="utf-8"))
        self.assertIn("  BACKUP_COMMISSIONED: 'no'\n", (ROOT / ".github/workflows/offsite-backup.yml").read_text(encoding="utf-8"))


class BucketCheckTests(SimpleTestCase):
    """The program inside the workflow file, with a bucket that is a list of rows."""

    def setUp(self):
        text = (ROOT / ".github/workflows/offsite-backup.yml").read_text(encoding="utf-8")
        source = textwrap.dedent(re.search(r"python3 -IB - <<'PY'\n(.*?)\n +PY\n", text, re.S)[1])
        source = source[:source.rindex("\ntry:\n    main()")]
        path = patch.object(sys, "path", list(sys.path))
        path.start(); self.addCleanup(path.stop)
        held = patch.dict(sys.modules, export=exporter())
        held.start(); self.addCleanup(held.stop)
        self.ns = {}
        exec(compile(source, "offsite-backup.yml", "exec"), self.ns)
        self.now = self.ns["dt"].datetime(2026, 12, 25, 10, tzinfo=self.ns["dt"].timezone.utc)
        self.now = int(self.now.timestamp() * 1000)
        self.ns["now"] = lambda: self.now
        self.rows = []

    def put(self, folder, run, hours, size, end=None, **over):
        stamp = self.now - int(hours * HOUR)
        end = end or ("jsonl.age" if folder == "removals" else "dump.age")
        row = dict(action="upload", bucketId="bucket", fileName=f"copies/{folder}/{MONTH}/{run}.{end}", contentLength=size,
                   fileId=f"{folder}{run}".replace("-", "_"), uploadTimestamp=stamp, contentSha1="a" * 40, fileRetention=dict(
                       isClientAuthorizedToRead=True, value=dict(mode="compliance", retainUntilTimestamp=stamp + 14 * 24 * HOUR)))
        self.rows.append(row | over)

    def run_main(self, mode, machine=lambda: None):
        def call(operation, *, prefix, **_):
            return dict(files=[dict(r) for r in self.rows if r["fileName"].startswith(prefix)], nextFileName=None, nextFileId=None)

        def run_machine(inputs):
            machine()
            return self.now - HOUR // 60
        self.ns.update(authorize=lambda *a: call, run_machine=run_machine)
        said = io.StringIO()
        with patch.dict(os.environ, MODE=mode, B2_BUCKET_ID="bucket", GITHUB_RUN_ID="9", GITHUB_RUN_ATTEMPT="1",
                        ACCEPTED_SMALLER_COPY=""), redirect_stdout(said):
            try:
                self.ns["main"]()
                return said.getvalue(), ""
            except SystemExit as error:
                return said.getvalue(), str(error)

    def good(self):
        self.put("monthly", "5-1", 200, 1000)
        self.put("daily", "8-1", 5, 1000)

    def test_the_morning_check_wants_the_newest_copys_own_list(self):
        """With simulated uploads, the check accepts no lists yet; once one exists, it needs a good list for the newest daily copy and reports the list without its size."""
        self.good()
        said, stopped = self.run_main("check")
        self.assertEqual(stopped, "")
        self.assertIn("No list of removals yet", said)
        self.put("removals", "7-1", 29, 60)
        self.assertIn(f"no good list of removals beside it: copies/removals/{MONTH}/8-1.jsonl.age", self.run_main("check")[1])
        self.put("removals", "8-1", 4.9, 60)
        said, stopped = self.run_main("check")
        self.assertEqual(stopped, "")
        self.assertIn(f"copies/removals/{MONTH}/8-1.jsonl.age (its size is not shown) ", said)
        self.assertIn(f"copies/daily/{MONTH}/8-1.dump.age 1000 ", said)

    def test_a_list_without_its_lock_or_older_than_its_copy_is_refused(self):
        """The check rejects the tested removals lists with no retention information, no contents or an upload older than the copy."""
        for over in (dict(fileRetention=None), dict(contentLength=0), dict(uploadTimestamp=self.now - 6 * HOUR)):
            with self.subTest(over):
                self.rows = []
                self.good()
                self.put("removals", "8-1", 4.9, 60, **over)
                self.assertIn("no good list of removals", self.run_main("check")[1])

    def test_a_small_list_is_never_a_copy_nor_a_fall_in_size_and_a_copy_is_never_a_list(self):
        """A small simulated removals list is not counted as a fall in copy size; the tested wrong combinations of copy and list paths and file endings are rejected."""
        self.good()
        self.put("removals", "8-1", 4.9, 60)
        self.assertEqual(self.run_main("check")[1], "", "Sixty bytes beside a thousand is no fall in size.")
        valid, row = self.ns["valid_upload"], dict(self.rows[-1])
        with patch.dict(os.environ, B2_BUCKET_ID="bucket"):
            self.assertFalse(valid(row, self.now))
            self.assertFalse(valid(row | dict(fileName=f"copies/daily/{MONTH}/8-1.jsonl.age"), self.now))
            self.assertFalse(valid(row | dict(fileName=f"copies/removals/{MONTH}/8-1.dump.age"), self.now))
        self.rows = []
        self.good()
        self.put("removals", "8-1", 4.9, 1000, end="dump.age")
        self.assertIn("no good list of removals", self.run_main("check")[1])

    def test_the_copy_run_wants_its_own_list_once_there_is_one(self):
        """Once simulated lists exist, a new daily copy without its own list fails the check; the run passes and reports the list when both are present."""
        self.good()
        self.put("removals", "8-1", 4.9, 60)
        self.assertIn("no good list of removals beside it: copies/removals/2026-12/9-1.jsonl.age",
                      self.run_main("copy", lambda: self.put("daily", "9-1", 0, 1000))[1])
        self.rows = [row for row in self.rows if "9-1" not in row["fileName"]]

        def both():
            self.put("daily", "9-1", 0.001, 1000)
            self.put("removals", "9-1", 0, 60)
        said, stopped = self.run_main("copy", both)
        self.assertEqual(stopped, "")
        self.assertIn("copies/removals/2026-12/9-1.jsonl.age", said)
