"""The hourly stamp: the list's exact bytes and checks, and what may be published as a receipt or committed."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase

from ops.stamp import stamp

SCHEMA, A, B, C = "5" * 64, "a" * 32, "b" * 32, "c" * 32
ONE, TWO = "s015r1:" + "1" * 64, "s015r1:" + "2" * 64
ROWS = [(B, 2, TWO), (A, 1, ONE), (C, 0, "none")]
TEMPORARY = tempfile.mkdtemp  # its own, for the runs below, whose temporary folders lie in the test's
FIRST = stamp.manifest("2027-01-12T10:02:41.118204Z", SCHEMA, ROWS)


class StampManifestTests(SimpleTestCase):
    def test_same_rows_give_the_same_bytes(self):
        """The same rows in any order give one exact list, and an anchor with no entry says so."""
        self.assertEqual(stamp.manifest("2027-01-12T10:02:41.118204Z", SCHEMA, ROWS[::-1]), FIRST)
        self.assertEqual(FIRST.decode(), "intevia-stamp 1\nperiod 2027-01-12T10:00:00Z\nboundary 2027-01-12T10:02:41.118204Z\n"
                         f"previous opening\nschema {SCHEMA}\nchains 3\nchain {A} 1 {ONE}\nchain {B} 2 {TWO}\nchain {C} 0 none\n")

    def test_chain_lines_are_in_code_order(self):
        """Chain lines are sorted by code, and two chains with one code are refused."""
        codes = [line.split(" ")[1] for line in FIRST.decode().splitlines() if line.startswith("chain ")]
        self.assertEqual(codes, sorted(codes))
        with self.assertRaises(SystemExit):
            stamp.manifest("2027-01-12T10:02:41.118204Z", SCHEMA, ROWS + [(A, 5, TWO)])

    def test_a_gap_names_the_last_list_that_exists(self):
        """After lost hours the list names the last list that exists, by its hour and SHA-256, and never an earlier hour as later."""
        later = stamp.manifest("2027-01-12T13:00:09.000001Z", SCHEMA, ROWS, FIRST)
        self.assertEqual(later.decode().splitlines()[3], "previous 2027-01-12T10:00:00Z " + sha256(FIRST).hexdigest())
        with self.assertRaises(SystemExit):
            stamp.manifest("2027-01-12T10:59:59.000000Z", SCHEMA, ROWS, FIRST)

    def test_a_rewritten_chain_is_caught(self):
        """A stamped head that is no longer the link stored at its position is reported as rewritten."""
        grown = [(A, 4, TWO), (B, 2, TWO), (C, 0, "none")]
        self.assertEqual(stamp.check(FIRST, grown, {A: ONE, B: TWO}), [])
        self.assertEqual(stamp.check(FIRST, grown, {A: TWO, B: TWO}), ["rewritten " + A])
        self.assertEqual(stamp.check(FIRST, grown, {B: TWO}), ["rewritten " + A])

    def test_a_cut_chain_is_caught(self):
        """A stamped chain that is now shorter, or gone, is reported."""
        self.assertEqual(stamp.check(FIRST, [(A, 1, ONE), (B, 1, ONE)], {A: ONE, B: TWO}), ["shorter " + B, "gone " + C])

    def test_an_hour_is_never_written_over(self):
        """A second list for an hour that has one is refused, and the first is left as it was."""
        with tempfile.TemporaryDirectory() as root:
            folder = stamp.write(root, FIRST)
            self.assertEqual(folder.parts[-5:], ("stamps", "2027", "01", "12", "10"))
            with self.assertRaises(SystemExit):
                stamp.write(root, stamp.manifest("2027-01-12T10:40:00.000000Z", SCHEMA, ROWS[:1]))
            self.assertEqual((folder / "manifest.txt").read_bytes(), FIRST)

    def published(self, fails):
        self.seen = []
        with tempfile.TemporaryDirectory() as root:
            folder = stamp.write(root, FIRST)

            def tool(*args):
                self.seen.append(args)
                good = not fails(args)
                if good and ("-query" in args or args[0] == "curl"):
                    Path(args[args.index("-out" if "-query" in args else "-o") + 1]).write_bytes(b"made")
                return good
            with patch.object(stamp, "tool", tool):
                state = stamp.receipts(folder, {"sk-demo": "http://tsa.demo.example/tsa", "freetsa": "https://free.example/tsr"}, root)
            return sorted(path.name for path in folder.iterdir()), stamp.status(FIRST, state, [], True)

    def test_a_reply_that_does_not_verify_is_not_a_receipt(self):
        """A reply that fails its check is kept as rejected, never as a receipt; only a demo is checked loosely, and demo in a name and an address go together."""
        names, line = self.published(lambda args: "-verify" in args and args[args.index("-in") + 1].endswith("sk-demo.tsr"))
        self.assertEqual(names, ["freetsa.tsr", "manifest.txt", "request.tsq", "sk-demo.rejected"])
        self.assertTrue(line.endswith("freetsa=ok sk-demo=invalid previous=opening whole=not-read last-whole=never result=incomplete\n"))
        self.assertEqual([args[-1] == "-partial_chain" for args in self.seen if "-verify" in args], [True, False])
        for wrong in ({"sk": "http://tsa.demo.example/tsa"}, {"sk-demo": "http://tsa.example/tsa"}):
            with tempfile.TemporaryDirectory() as root, patch.object(stamp, "tool", lambda *args: True), self.assertRaises(SystemExit):
                stamp.receipts(stamp.write(root, FIRST), wrong, root)

    def test_one_issuer_missing_is_incomplete(self):
        """An issuer that gives no reply leaves no file, and the hour is incomplete, not a match."""
        names, line = self.published(lambda args: args[0] == "curl" and args[-1].startswith("https://free"))
        self.assertEqual(names, ["manifest.txt", "request.tsq", "sk-demo.tsr"])
        self.assertTrue(line.endswith("freetsa=missing sk-demo=ok previous=opening whole=not-read last-whole=never result=incomplete\n"))
        self.assertEqual([args[-1] == "-partial_chain" for args in self.seen if "-verify" in args], [True])

    def test_no_status_says_match(self):
        """A status is published before any whole reading, so it says that one begins, or names the last one, and never what this one found. It remembers the last hour with a mismatch."""
        said = [stamp.status(FIRST, {"sk": "ok"}, *more).split(" sk=ok ")[1] for more in (
            ([], False, False, "2027-01-12T03:00:00Z"), ([], True, True), (["gone " + A], False),
            ([], False, False, None, ["2027-01-11T03:00:00Z", "2027-01-10T03:00:00Z"]))]
        self.assertEqual(said, ["previous=held whole=not-read last-whole=2027-01-12T03:00:00Z result=stamped\n",
                                "previous=opening whole=begun last-whole=never result=stamped\n",
                                f"previous=mismatch whole=not-read last-whole=never result=mismatch gone:{A}\n",
                                "previous=held whole=not-read last-whole=never mismatched-hours=2 last-mismatch=2027-01-11T03:00:00Z result=stamped\n"])

    def test_the_whole_record_is_read_once_in_a_day(self):
        """The next whole reading is due 24 hours after the last one that ended, whatever it found. One that failed, or was cut off, does not count."""
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(stamp.last_whole(root))
            for hour, whole in (("03", "mismatch broken:x"), ("04", None), ("05", "failed")):
                folder = Path(root, "stamps/2027/01/12", hour)
                folder.mkdir(parents=True)
                (folder / "status.txt").write_text(f"2027-01-12T{hour}:00:00Z checked x sk=ok previous=held whole=begun last-whole=never result=stamped\n", newline="\n")
                if whole:
                    (folder / "whole.txt").write_text(f"2027-01-12T{hour}:00:00Z whole={whole}\n", newline="\n")
            last, wrong = stamp.last_whole(root), stamp.mismatches(root)
        self.assertEqual((last, wrong), ("2027-01-12T03:00:00Z", ["2027-01-12T03:00:00Z"]))
        self.assertEqual([stamp.due(last, "2027-01-13T%s:00:00Z" % hour) for hour in ("02", "03", "09")], [False, True, True])
        self.assertTrue(stamp.due(None, "2027-01-12T10:00:00Z"))

    def rows(self, told):
        # told: (hour, {service: word}), a text for a status that is damaged, or None for one that is lost; and "gone" where the whole hour was taken away after
        # the next one was published. Returns {hour: the silent services, with the hour each began}, as each run in turn would say them.
        found, before, taken = {}, "opening", None
        with tempfile.TemporaryDirectory() as root:
            for period, state, *gone in told:
                period = f"2027-01-{period}:00:00Z"
                if isinstance(state, dict):
                    found[period[8:13]] = [f"{name} {since[8:13]}" for name, since in stamp.silent(root, state, period)]
                    state = f"{period} checked x " + " ".join(f"{name}={word}" for name, word in state.items()) + " previous=held whole=not-read result=incomplete\n"
                folder = Path(root, "stamps", period[:4], period[5:7], period[8:10], period[11:13])
                folder.mkdir(parents=True)
                (folder / "manifest.txt").write_text(f"intevia-stamp 1\nperiod {period}\nboundary x\nprevious {before} 0\n", newline="\n")
                if state is not None:
                    (folder / "status.txt").write_text(state, newline="\n")
                if taken:
                    shutil.rmtree(taken)
                before, taken = period, folder if gone else None
        return {hour: names for hour, names in found.items() if names}

    def test_a_service_is_called_silent_after_three_lists_and_by_the_hour_it_began(self):
        """The third list in a row without a good answer names the service and the hour of the first, and every later list names that same hour. A good answer ends it, and the next silence has an hour of its own. The page for trustees says the same number of lists."""
        words = ("ok", "missing", "invalid", "unnamed", "missing", "ok", "missing", "missing", "missing")
        self.assertEqual(self.rows([(f"12T{hour:02}", {"sk": word, "tsa": "ok"}) for hour, word in enumerate(words)]),
                         {"12T03": ["sk 12T01"], "12T04": ["sk 12T01"], "12T08": ["sk 12T06"]})
        line = stamp.status(FIRST, {"sk": "missing"}, [], False, quiet=[("sk", "2027-01-12T01:00:00Z")])
        self.assertTrue(line.endswith(" last-whole=never silent=sk:2027-01-12T01:00:00Z result=incomplete\n"), line)
        self.assertEqual(stamp.SILENT_AFTER, 3, "Where this number changes, the words of receipts/README.md change with it.")
        self.assertIn("was asked for three lists in a row and gave nothing good", (Path(stamp.__file__).with_name("receipts") / "README.md").read_text(encoding="utf-8"))

    def test_an_hour_with_no_list_or_without_a_question_neither_counts_nor_ends_the_row(self):
        """Two lists without an answer are two, whatever lies between them. Four days with no list are no silence, nor is a month in which the service was not asked."""
        bad, good, other = {"sk": "missing", "tsa": "ok"}, {"sk": "ok", "tsa": "ok"}, {"tsa": "ok"}
        for name, told, wanted in (("no list between", [("12T01", bad), ("12T03", bad)], {}), ("and a third", [("12T01", bad), ("12T03", bad), ("12T04", bad)], {"12T04": ["sk 12T01"]}),
                                   ("four days without a list", [("12T00", good), ("12T01", bad), ("16T01", bad)], {}),
                                   ("not asked between", [("12T01", bad), ("12T02", other), ("12T03", other), ("12T04", bad)], {}),
                                   ("not asked, and a third", [("12T01", bad), ("12T02", bad), ("12T03", other), ("12T04", bad)], {"12T04": ["sk 12T01"]}),
                                   ("not asked, and answered before", [("12T01", bad), ("12T02", good), ("12T03", other), ("12T04", bad), ("12T05", bad)], {})):
            with self.subTest(name):
                self.assertEqual(self.rows(told), wanted)

    def test_a_status_that_is_damaged_or_lost_never_joins_two_silences(self):
        """The one good hour between two silences can no longer be read, in any of the ways that shows. The second silence still has an hour of its own, so Support is told of it."""
        bad, hour = {"sk": "missing", "tsa": "ok"}, "2027-01-12T04:00:00Z"
        second = {f"12T{at:02}": ["sk 12T05"] for at in (7, 8)}
        for name, middle in (("no status", (None,)), ("empty", ("",)), ("not a status", ("\0garbage",)), ("cut short", (f"{hour} checked x sk=o",)), ("the end is gone", (f"{hour} checked x sk=ok tsa=ok previous=held",)),
                             ("another hour's", (f"{hour.replace('04', '03')} checked x sk=missing tsa=ok previous=held result=incomplete",)),
                             ("one word damaged", (f"{hour} checked x s\0=ok tsa=ok previous=held result=stamped",)), ("the answer damaged", (f"{hour} checked x sk=\0k tsa=ok previous=held result=stamped",)),
                             ("the whole hour taken away", ({"sk": "ok", "tsa": "ok"}, "gone"))):
            with self.subTest(name):
                told = [(f"12T{at:02}", bad) for at in (1, 2, 3)] + [("12T04", *middle)] + [(f"12T{at:02}", bad) for at in (5, 6, 7, 8)]
                self.assertEqual(self.rows(told), {"12T03": ["sk 12T01"]} | second)

    def test_a_commit_may_only_add_files_under_its_hour(self):
        """A commit that would change, delete or add anything outside this hour's folder is refused."""
        hour = "stamps/2027/01/12/10"
        stamp.only_adds(f"A  {hour}/manifest.txt\nA  {hour}/status.txt\n", hour)
        for line in (f" M {hour[:-2]}09/manifest.txt", "D  stamps/2027/01/12/09/sk.tsr", "A  verify.sh", "M  certs/sk.pem"):
            with self.assertRaises(SystemExit):
                stamp.only_adds(f"A  {hour}/manifest.txt\n{line}", hour)


    def test_only_public_fields_reach_a_list_or_a_remembered_fault(self):
        """A damaged previous list cannot supply free text for a chain code or period."""
        at = "2027-01-12T11:01:00.000001Z"
        for field in (A, ONE, SCHEMA, "2027-01-12T10:00:00Z"):
            with self.subTest(field=field), self.assertRaises(SystemExit):
                stamp.manifest(at, SCHEMA, ROWS, FIRST.replace(field.encode(), b"unpublished"))
        for row in (("unpublished", 1, ONE), (A, 1, "unpublished"), (A, 1, "none"), (A, 0, ONE)):
            with self.subTest(row=row), self.assertRaises(SystemExit):
                stamp.manifest(at, SCHEMA, [row])
        with self.assertRaises(SystemExit):
            stamp.manifest(at, SCHEMA, ROWS, FIRST.rsplit(b"chain ", 1)[0])
        with self.assertRaises(SystemExit):
            stamp.check(FIRST.replace(A.encode(), b"unpublished"), ROWS, {})

    def test_a_timed_out_service_does_not_cost_the_next_service_or_the_list(self):
        """Even the outer process timeout is a missing answer. A half reply is discarded."""
        def run(args, **options):
            if args[0] == "curl":
                Path(args[args.index("-o") + 1]).write_bytes(b"reply")
                if "slow" in args[-1]:
                    raise subprocess.TimeoutExpired(args, 120)
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as root, patch.object(stamp.sp, "run", run):
            folder = stamp.write(root, FIRST)
            state = stamp.receipts(folder, {"slow": "https://slow.example", "sk": "https://sk.example"}, root)
            self.assertEqual(state, {"slow": "missing", "sk": "ok"})
            self.assertFalse((folder / "slow.tsr").exists())
            self.assertTrue((folder / "sk.tsr").exists())

    def test_an_empty_or_partial_map_cannot_count_as_a_whole_reading(self):
        """An empty map and a one-row map are each refused by the kind-map reader."""
        for found in ([], [["a", "b", "c", "d"]]):
            with self.subTest(found=found), patch.object(stamp, "rows", return_value=found), self.assertRaisesMessage(SystemExit, "Unexpected chain map"):
                stamp.kinds()


class PublishedFirstTests(SimpleTestCase):
    """The run itself, with a repository on this computer. The database and the services are played."""

    def setUp(self):
        keep = tempfile.TemporaryDirectory()
        self.addCleanup(keep.cleanup)
        self.work = Path(keep.name)
        self.git("init", "--quiet", "--bare", "-b", "main", "up.git")
        self.git("clone", "--quiet", "up.git", "seed")
        (self.work / "seed/.gitattributes").write_text("* -text\n", newline="\n")
        (self.work / "seed/certs").mkdir()
        (self.work / "seed/certs/sk.pem").write_bytes(b"a certificate")
        (self.work / "seed/services.txt").write_text(f"# A line\nsk 2027-01-12T10:00:00Z {sha256(b'a certificate').hexdigest()} https://sk.example/page\n", newline="\n")
        self.commit("first")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.example", *args], cwd=cwd or self.work, check=True, capture_output=True, text=True).stdout

    def commit(self, words):
        self.git("add", ".", cwd=self.work / "seed")
        self.git("commit", "--quiet", "-m", words, cwd=self.work / "seed")
        self.git("push", "--quiet", "origin", "HEAD:main", cwd=self.work / "seed")

    def stamp(self, hour, whole, meanwhile=None, said="ok", changed=()):
        # One run at this hour. whole is what the whole reading does. Gives what the run ended with, or None.
        def receipts(folder, issuers, certs):
            if said == "ok":
                (folder / "sk.tsr").write_bytes(b"signed")
            if meanwhile and not (self.work / "came").exists():  # once, even where the run begins afresh
                (self.work / "came").write_text("")
                meanwhile()
            return {"sk": said}
        settings = {"STAMP_ISSUERS": "sk=https://sk.example", "STAMP_REPOSITORY": str(self.work / "up.git"), "STAMP_DEPLOY_KEY": "", "GIT_SSH_COMMAND": ""}
        with patch.dict(os.environ, settings), patch.object(stamp, "read", return_value=(f"2027-01-12T{hour}:05:00.000001Z", SCHEMA, ROWS, {}, changed)), \
                patch.object(stamp, "links", return_value={A: ONE, B: TWO}), patch.object(stamp, "receipts", receipts), patch.object(stamp, "full", side_effect=whole), \
                patch.object(stamp.tempfile, "mkdtemp", side_effect=lambda: TEMPORARY(dir=self.work)), patch("builtins.print"):
            try:
                return stamp.run(b"k" * 32)
            except BaseException as ended:
                return ended

    def published(self):
        return self.git("ls-tree", "-r", "--name-only", "main", cwd=self.work / "up.git").split()

    def page(self, name):
        return self.git("show", "main:stamps/2027/01/12/" + name, cwd=self.work / "up.git")

    def test_a_run_stopped_in_its_whole_reading_has_published_its_hour(self):
        """The Machine is stopped while the whole record is read, two hours running. Each hour is published with its receipt, and the next hour reads again. When a reading ends, its result is added beside the list."""
        for hour in ("10", "11"):
            self.assertIsInstance(self.stamp(hour, KeyboardInterrupt), KeyboardInterrupt)
            self.assertTrue({f"stamps/2027/01/12/{hour}/{name}" for name in ("manifest.txt", "sk.tsr", "status.txt")} <= set(self.published()))
            self.assertIn("whole=begun last-whole=never result=stamped", self.page(hour + "/status.txt"))
        self.assertIsNone(self.stamp("12", [[]]))
        self.assertEqual(self.page("12/whole.txt"), "2027-01-12T12:00:00Z whole=match\n")
        self.assertIsNone(self.stamp("13", AssertionError("not due")))
        self.assertIn("whole=not-read last-whole=2027-01-12T12:00:00Z", self.page("13/status.txt"))
        self.assertNotIn("stamps/2027/01/12/10/whole.txt", self.published())

    def test_a_failed_reading_and_a_changed_entry_are_published_and_the_run_fails(self):
        """Any error in the reading is "failed". A changed entry is a mismatch with the chain's code, and the next hour's status remembers it."""
        self.assertIsInstance(self.stamp("10", ValueError("odd")), SystemExit)
        self.assertEqual(self.page("10/whole.txt"), "2027-01-12T10:00:00Z whole=failed\n")
        self.assertIsInstance(self.stamp("11", [[("core_circle", "x")]]), SystemExit)
        self.assertRegex(self.page("11/whole.txt"), r"^2027-01-12T11:00:00Z whole=mismatch broken:[0-9a-f]{32}\n$")
        self.assertIsNone(self.stamp("12", AssertionError("not due")))
        self.assertIn("mismatched-hours=1 last-mismatch=2027-01-12T11:00:00Z result=stamped", self.page("12/status.txt"))
        # Even with the old head intact, a changed reasons line makes this hour fail publicly.
        self.assertIsInstance(self.stamp("13", AssertionError("not due"), changed=["rewritten " + A]), SystemExit)
        self.assertTrue(self.page("13/status.txt").endswith("result=mismatch rewritten:" + A + "\n"))

    def test_a_run_publishes_which_service_is_silent_and_since_when(self):
        """Three runs in a row get nothing from the service. The third says so in its status, with the first of those hours. The next good answer ends it."""
        self.assertIsNone(self.stamp("10", [[]]))
        for hour in ("11", "12", "13"):
            self.assertIsInstance(self.stamp(hour, AssertionError("not due"), said="missing"), SystemExit)
            self.assertEqual(" silent=sk:2027-01-12T11:00:00Z result=incomplete\n" in self.page(hour + "/status.txt"), hour == "13")
        self.assertIsNone(self.stamp("14", AssertionError("not due")))
        self.assertNotIn("silent=", self.page("14/status.txt"))

    def test_a_commit_made_by_hand_meanwhile_does_not_cost_the_hour(self):
        """Someone enters a lapse while the services are asked. The hour goes on top of it, and the entry stays."""
        def lapse():
            (self.work / "seed/LAPSES.md").write_text("An entry.\n", newline="\n")
            self.commit("a lapse")
        self.assertIsNone(self.stamp("10", [[]], lapse))
        self.assertTrue({"LAPSES.md", "stamps/2027/01/12/10/sk.tsr", "stamps/2027/01/12/10/whole.txt"} <= set(self.published()))

    def follows(self):
        # Every published list names the one before it. This is what the public check asks for ever after.
        before = b"", "opening"
        for name in sorted(name for name in self.published() if name.startswith("stamps/") and name.endswith("/manifest.txt")):
            data = self.git("show", "main:" + name, cwd=self.work / "up.git").encode()
            if data.decode().splitlines()[3] != "previous " + before[1]:
                return False
            before = data, data.decode().splitlines()[1].split(" ")[1] + " " + sha256(data).hexdigest()
        return True

    def test_a_run_that_a_later_hour_overtook_takes_no_place_among_the_lists(self):
        """The run of 11:00 still waits for its receipt when the run of 12:00 publishes. It says so, and its list and receipt are kept apart with the reason. The hours follow one another, and so does the next."""
        self.assertIsNone(self.stamp("10", [[]]))
        ended = self.stamp("11", [[]], lambda: self.assertIsNone(self.stamp("12", [[]])))
        self.assertIsInstance(ended, SystemExit)
        self.assertIn("no longer follows, and takes no place among the lists. It is kept in late/", str(ended))
        self.assertFalse(any(name.startswith("stamps/2027/01/12/11/") for name in self.published()))
        self.assertEqual({name for name in self.published() if name.startswith("late/")},
                         {"late/2027/01/12/11/0500000001/" + name for name in ("manifest.txt", "sk.tsr", "status.txt", "why.txt")})
        self.assertIn("published the list of 2027-01-12T12:00:00Z while this one was at work", self.git("show", "main:late/2027/01/12/11/0500000001/why.txt", cwd=self.work / "up.git"))
        self.assertIsNone(self.stamp("13", [[]]))
        self.assertTrue(self.follows())

    def test_a_run_that_an_earlier_hour_overtook_makes_its_list_afresh(self):
        """The slow run of 11:00 publishes while the run of 12:00 waits for its receipt. The list of 12:00 names 10:00, so it is kept apart and made again, and names 11:00."""
        self.assertIsNone(self.stamp("10", [[]]))
        self.assertIsNone(self.stamp("12", [[]], lambda: self.assertIsNone(self.stamp("11", [[]]))))
        self.assertIn("previous 2027-01-12T11:00:00Z", self.page("12/manifest.txt"))
        self.assertIn("late/2027/01/12/12/0500000001/sk.tsr", self.published())
        self.assertTrue(self.follows())

    def test_two_runs_in_one_hour_leave_one_list(self):
        """The second to publish is refused, and nothing is written over."""
        ended = self.stamp("10", [[]], lambda: self.assertIsNone(self.stamp("10", [[]])))
        self.assertEqual(str(ended), "This hour already has its list. Nothing is written over")
        self.assertIn("late/2027/01/12/10/0500000001/sk.tsr", self.published())
        self.assertEqual([name for name in self.published() if name.startswith("stamps/") and name.endswith("manifest.txt")], ["stamps/2027/01/12/10/manifest.txt"])

    def test_a_service_that_is_not_named_is_not_called_good(self):
        """With no line in services.txt for this certificate and this hour, the receipt is kept and the hour is incomplete, as the public check will say."""
        for wrong in ("sk 2027-01-12T11:00:00Z " + sha256(b"a certificate").hexdigest(), "sk 2027-01-12T10:00:00Z " + "0" * 64, "# none"):
            with self.subTest(wrong=wrong):
                self.setUp()
                (self.work / "seed/services.txt").write_text(wrong + " https://sk.example/page\n", newline="\n")
                self.commit("changed")
                self.assertIsInstance(self.stamp("10", [[]]), SystemExit)
                self.assertIn("sk=unnamed previous=opening whole=begun last-whole=never result=incomplete", self.page("10/status.txt"))
                self.assertIn("stamps/2027/01/12/10/sk.tsr", self.published())

    def test_all_the_parts_of_a_whole_reading_share_one_limit(self):
        """Each part is given what the parts before it left, and the reading ends as failed when nothing is left."""
        given, clock = [], iter([0, 0, 700, 1300])

        def rows(sql, limit):
            given.append(limit)
            return []
        with patch.object(stamp, "kinds", return_value=[("a", "b", "c", "d")] * 3), patch.object(stamp, "rows", rows), \
                patch.object(stamp.time, "monotonic", lambda: next(clock)), patch("builtins.print"):
            self.assertEqual(stamp.read_whole(b"k"), ("failed", []))
        self.assertEqual(given, [stamp.WHOLE_LIMIT, stamp.WHOLE_LIMIT - 700])

    def test_an_ignored_receipt_cannot_leave_a_published_success(self):
        """The file names Git actually staged must account for the whole hour."""
        (self.work / "seed/.gitignore").write_text("*.tsr\n", newline="\n")
        self.commit("ignore a receipt")
        self.assertIsInstance(self.stamp("10", [[]]), SystemExit)
        self.assertFalse(any(path.startswith("stamps/") for path in self.published()))

    def test_a_lost_push_reply_does_not_abandon_the_whole_reading(self):
        """The remote accepted this exact commit. Treat that as publication, once."""
        real, lost = stamp.git, []
        def git(root, *args):
            answer = real(root, *args)
            if args[0] == "push" and not lost:
                lost.append(True)
                raise SystemExit("reply lost")
            return answer
        with patch.object(stamp, "git", git):
            self.assertIsNone(self.stamp("10", [[]]))
        self.assertEqual(self.page("10/whole.txt"), "2027-01-12T10:00:00Z whole=match\n")
        self.assertIsNone(self.stamp("11", AssertionError("not due")))
        self.assertTrue(self.follows())

    def test_a_failed_database_read_leaves_a_gap_and_the_next_list_follows(self):
        """A failed read or a refused publication cannot create a partial hour."""
        self.assertIsNone(self.stamp("10", [[]]))
        with patch.object(stamp, "check", side_effect=SystemExit("read failed")):
            self.assertIsInstance(self.stamp("11", [[]]), SystemExit)
        with patch.object(stamp, "publish", side_effect=SystemExit("push failed")):
            self.assertIsInstance(self.stamp("12", [[]]), SystemExit)
        self.assertIsNone(self.stamp("13", AssertionError("not due")))
        self.assertFalse(any(path.startswith(("stamps/2027/01/12/11/", "stamps/2027/01/12/12/")) for path in self.published()))
        self.assertIn("previous 2027-01-12T10:00:00Z", self.page("13/manifest.txt"))
        self.assertTrue(self.follows())

    def test_a_damaged_latest_hour_cannot_start_a_new_history_or_defer_a_reading(self):
        """A lonely status must never lead to a second opening. A stray result cannot postpone the next reading."""
        with tempfile.TemporaryDirectory() as root:
            folder = stamp.write(root, FIRST)
            (folder / "whole.txt").write_text("2027-01-12T09:00:00Z whole=match\n", newline="\n")
            self.assertIsNone(stamp.last_whole(root))
            (folder / "whole.txt").write_text("2027-01-12T10:00:00Z whole=failed whole=match\n", newline="\n")
            self.assertIsNone(stamp.last_whole(root))
            (folder / "manifest.txt").unlink()
            with self.assertRaises(SystemExit):
                stamp.newest(root)

    def test_a_changed_head_in_the_snapshot_is_not_cleared_by_a_later_read(self):
        """At unchanged length both the snapshot and the follow-up must agree with the public head."""
        self.assertEqual(stamp.check(FIRST, [(A, 1, TWO), (B, 2, TWO), (C, 0, "none")], {A: ONE, B: TWO}), ["rewritten " + A])

    def test_the_published_status_uses_lf_on_windows(self):
        """Look at Git's bytes, before Python can translate line ends on reading."""
        write = Path.write_text

        def windows(path, data, **options):
            if options.get("newline") is None:
                options["newline"] = "\r\n"
            return write(path, data, **options)

        with patch.object(Path, "write_text", windows):
            self.assertIsNone(self.stamp("10", [[]]))
        raw = subprocess.check_output(["git", "show", "main:stamps/2027/01/12/10/status.txt"], cwd=self.work / "up.git")
        self.assertEqual(raw, self.page("10/status.txt").encode("ascii"))
        self.assertTrue(raw.endswith(b"\n"))
