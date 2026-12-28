"""The public check reads the history of a copy: what was deleted, changed or added later, and whether a service's line ever counted."""
from hashlib import sha256
import os
import re
from unittest.mock import patch
from pathlib import Path
import shutil
import subprocess
import tempfile

from ops.stamp import stamp
from tests.stamp_verify_support import SCRIPT, shell, StampVerifyCase


class VerifyHistoryTests(StampVerifyCase):
    def test_a_history_written_today_is_never_a_pass(self):
        """Old lists that nobody signed, and today's own, signed: each old hour says so, and the end says how many, which, and from when they are shown to exist."""
        for back in (0, 1, 2):
            self.hour(back, sign=(), state={"sk": "missing"})
        self.hour(30)
        said = self.ends(3, "3 with none", "27 hours have no list", "3 hours have no receipt that proves a time: 2027-01-12T10:00:00Z to 2027-01-12T12:00:00Z.",
                         "existed by Jan 13 16:05:09 2027 GMT", "NOT EVERYTHING IS PROVED", never=("every hour from the first",))
        self.assertEqual(said.count("NO RECEIPT"), 3)

    def test_a_clone_shows_a_file_deleted_with_every_word_about_it(self):
        """A receipt is deleted and the status is rewritten to match. The files alone show an hour that was never signed; the repository's history names both files."""
        lost = self.hour(0)
        self.hour(1)
        self.commit()
        self.ends(3, "was deleted, changed or added after its hour was published", "All of it could have been written in one go", never=("RESULT: every hour",))
        (lost / "sk.tsr").unlink()
        (lost / "status.txt").write_text((lost / "status.txt").read_text().replace("sk=ok", "sk=missing").replace("stamped", "incomplete"), newline="\n")
        self.commit()
        self.ends(1, "2 PUBLISHED FILES WERE DELETED OR CHANGED AFTERWARDS", "stamps/2027/01/12/10/sk.tsr")

    def test_only_a_service_that_intevia_names_counts(self):
        """A history of last year is signed today by a service of one's own, with its certificate beside the others: no hour of it is proved. A named service counts from its own day, and by its own certificate alone. The end gives each number to compare, and the page where it stands."""
        (self.root / "certs/notary.pem").write_bytes(b"my own")
        for back in (0, 1):
            self.hour(back, sign=("notary",), state={"notary": "ok"})
        self.ends(1, "notary=NOT A SERVICE THAT INTEVIA NAMES", "0 with a receipt that holds, 2 with none", "NOT COMPLETE", never=("RESULT: every hour",))
        self.hour(2)
        said = self.ends(3, "1 with a receipt that holds, 2 with none", "NOT EVERYTHING IS PROVED", sha256(b"a certificate").hexdigest(), "https://sk.example/page")
        self.assertNotIn("notary, from", said)
        self.name("notary", "2027-01-12T11:00:00Z")
        self.ends(3, "2027-01-12T10:00:00Z  opening  notary=NOT YET NAMED IN THIS HOUR", "2027-01-12T11:00:00Z  follows  notary=signed", "2 with a receipt that holds, 1 with none")
        (self.root / "certs/sk.pem").write_bytes(b"another certificate")
        self.ends(1, "certs/sk.pem: NOT THE CERTIFICATE THAT services.txt NAMES", "sk=NOT THE CERTIFICATE THAT INTEVIA NAMES")

    def test_a_line_of_services_that_cannot_be_read_is_a_fault(self):
        """A line with a part missing, a demo, or a service named twice. With no services at all nothing is proved."""
        self.hour(0)
        good = (self.root / "services.txt").read_text()
        for line in ("tsa 2027-01-12T10:00:00Z", good, f"sk-demo 2027-01-12T10:00:00Z {'0' * 64} https://a.example\n", f"tsa 2027-01-12T10:30:00Z {'0' * 64} https://a.example\n"):
            with self.subTest(line=line):
                (self.root / "services.txt").write_text(good + line, newline="\n")
                self.ends(1, "services.txt: A LINE CANNOT BE READ")
        (self.root / "services.txt").unlink()
        self.ends(1, "The services that INTEVIA names. Only their receipts are counted: none.", "sk=NOT A SERVICE THAT INTEVIA NAMES")

    def test_a_clone_shows_a_service_or_a_certificate_that_was_changed(self):
        """A service is added in time, and nothing is wrong. One that is said to count from a day already past is a fault, and so is a line or a certificate that was changed. A changed check is said."""
        self.commit()
        self.hour(0)
        self.commit()
        (self.root / "certs/tsa.pem").write_bytes(b"a second one")
        self.name("tsa", "2027-01-12T10:00:00Z")
        self.commit()
        self.hour(1)
        self.commit()
        self.ends(0, "tsa, from 2027-01-12T10:00:00Z", never=("This check itself was changed", "begins with lists already in it"))
        (self.root / "certs/late.pem").write_bytes(b"a third one")
        self.name("late", "2027-01-12T10:00:00Z")
        (self.root / "verify.sh").write_bytes(SCRIPT.read_bytes() + b"# more\n")
        self.commit()
        self.ends(1, "late WAS NAMED AFTER ITS DAY", "the list of 2027-01-12T11:00:00Z was published before it was named", "This check itself was changed", never=("tsa WAS NAMED",))
        listed = (self.root / "services.txt").read_text().replace("tsa 2027-01-12T10", "tsa 2027-01-12T09")
        (self.root / "services.txt").write_text(listed, newline="\n")
        (self.root / "certs/tsa.pem").write_bytes(b"changed")
        self.commit()
        self.ends(1, "THE LINE OF A SERVICE WAS CHANGED OR TAKEN OUT: tsa", "1 PUBLISHED FILE WAS DELETED OR CHANGED AFTERWARDS", "certs/tsa.pem")

    def test_services_txt_has_one_form_of_line(self):
        """A blank in front, two blanks, a tab, another line end, a word too many or a remark without its space: each is a fault, and none is passed over."""
        self.hour(0)
        good = (self.root / "services.txt").read_bytes()
        line = f"tsa 2027-01-12T10:00:00Z {'0' * 64} https://a.example/page"
        for odd in (" " + line, line.replace(" ", "  ", 1), line.replace(" ", "\t", 1), line + "\r", line + " x", "#" + line, line.replace("tsa", "TSA"), line.replace("https", "http")):
            with self.subTest(odd=odd):
                (self.root / "services.txt").write_bytes(good + odd.encode() + b"\n")
                self.ends(1, "services.txt: ")

    def test_a_clone_reads_the_history_of_services_as_bytes(self):
        """A service named after its day is found where .gitattributes says that the file is not to be compared, and where its line stood as a remark from the first commit on."""
        for how in ("attributes", "remark"):
            with self.subTest(how=how):
                self.setUp()
                (self.root / ".gitattributes").write_text("* -text\nservices.txt -diff\n" if how == "attributes" else "* -text\n", newline="\n")
                (self.root / "certs/late.pem").write_bytes(b"a late one")
                line = f"late 2027-01-12T10:00:00Z {sha256(b'a late one').hexdigest()} https://late.example/page\n"
                first = (self.root / "services.txt").read_text()
                (self.root / "services.txt").write_text(first + ("# " + line if how == "remark" else ""), newline="\n")
                self.commit()
                for back in (0, 1):
                    self.hour(back)
                    self.commit()
                self.ends(0)
                (self.root / "services.txt").write_text(first + line, newline="\n")
                self.commit()
                self.ends(1, "late WAS NAMED AFTER ITS DAY", never=("not of the one form",))
        (self.root / "services.txt").write_text(first + " " + line, newline="\n")
        self.commit()
        self.ends(1, "services.txt: A LINE CANNOT BE READ", "THE LINE OF A SERVICE WAS CHANGED OR TAKEN OUT: late", "once held a line that is not of the one form")

    def test_a_clone_names_a_file_that_was_added_to_an_old_hour(self):
        """An hour that nobody signed gets a receipt in a later commit: it is named. The result of a whole reading alone may follow its hour, and not long after it."""
        self.commit()
        self.hour(0, whole="", begun=True)
        self.commit()
        (self.folders[0] / "whole.txt").write_text("2027-01-12T10:00:00Z whole=match\n", newline="\n")
        self.commit()
        self.hour(1, sign=(), state={"sk": "missing"})
        self.commit()
        self.hour(2, last="2027-01-12T10:00:00Z")
        self.commit()
        self.ends(3, "1 hour has no receipt", never=("ADDED",))
        shutil.copy(self.folders[2] / "sk.tsr", self.folders[1] / "sk.rejected")
        (self.folders[1] / "whole.txt").write_text("2027-01-12T11:00:00Z whole=match\n", newline="\n")
        self.commit()
        self.ends(1, "1 FILE WAS ADDED TO AN HOUR THAT WAS ALREADY PUBLISHED:\n    stamps/2027/01/12/11/sk.rejected")
        self.hour(3, last="2027-01-12T10:00:00Z")
        self.commit()
        self.hour(4, last="2027-01-12T10:00:00Z")
        self.commit()
        (self.folders[2] / "whole.txt").write_text("2027-01-12T12:00:00Z whole=match\n", newline="\n")
        (self.folders[0] / "sk.rejected").write_text("x")
        (self.folders[3] / "whole.txt").write_text("2027-01-12T13:00:00Z whole=match\n", newline="\n")
        self.commit()
        self.ends(1, "3 FILES WERE ADDED")

    def test_a_copy_whose_history_was_not_read_is_never_a_pass(self):
        """A status that said "mismatch" was put right in a later commit. A full clone shows it. A ZIP, a shallow clone, a git that is missing, too old, refuses or fails, and a .git that is none cannot, and each says why in its own words. None ends with 0."""
        self.commit()
        self.hour(0)
        self.commit()
        status = self.hour(1, last="2027-01-12T10:00:00Z") / "status.txt"
        honest = status.read_bytes()
        status.write_bytes(honest.replace(b"previous=held", b"previous=mismatch").replace(b"result=stamped", b"result=mismatch"))
        self.commit()
        status.write_bytes(honest)
        self.commit()
        self.ends(1, "1 PUBLISHED FILE WAS DELETED OR CHANGED AFTERWARDS")
        bare, inside, shallow = (self.root.parent / f"{self.root.name}-{kind}" for kind in ("bare", "inside", "shallow"))
        for copy in (bare, inside, shallow):
            self.addCleanup(shutil.rmtree, copy, True)
        shutil.copytree(self.root, bare, ignore=shutil.ignore_patterns(".git"))
        shutil.copytree(bare, inside / "copy")
        (inside / "copy/.git").mkdir()
        for args in (("init", "--quiet"), ("commit", "--quiet", "--allow-empty", "-m", "x")):
            self.git(*args, cwd=inside)
        self.git("clone", "--quiet", "--depth", "1", self.root.as_uri(), str(shallow))
        fails = "git() { echo \"fatal: %s\" >&2; return 128; }"
        for name, at, lacks, said in (
                ("zip", bare, "", "came without its history, as a ZIP does"),
                ("shallow", shallow, "", "This is a shallow clone"),
                ("inside another", inside / "copy", "", "is no repository"),
                ("no git", self.root, "command() { [ \"$2\" != git ] && builtin command \"$@\"; }", "There is no git on this computer"),
                ("old git", self.root, "git() { case \" $* \" in *--is-shallow*) echo --is-shallow-repository ;; *) command git \"$@\" ;; esac; }", "too old to say"),
                ("another's folder", self.root, fails % "detected dubious ownership in repository at 'C:/copy'", "belongs to another user of this computer"),
                ("an error", self.root, fails % "bad object HEAD", "Git said: fatal: bad object HEAD")):
            with self.subTest(name=name):
                self.ends(3, said, "NOT EVERYTHING IS PROVED", "The history of this copy was not read", at=at, lacks=lacks, never=("RESULT: every hour", "was deleted, changed or added after", "SOMETHING IS WRONG", "C:/copy"))

    def test_a_file_that_the_history_does_not_hold_is_not_a_pass(self):
        """An hour lies in the folder and is in no commit: the history says nothing of it, and the check says so."""
        self.commit()
        self.hour(0)
        self.commit()
        self.hour(1)
        self.ends(3, "4 FILES LIE HERE" if (self.folders[1] / "whole.txt").exists() else "3 FILES LIE HERE", "stamps/2027/01/12/11/manifest.txt", never=("RESULT: every hour",))

    def test_a_copy_with_changed_line_ends_says_so_and_a_missing_gitattributes_is_named(self):
        """Git for Windows changes line ends where .gitattributes is missing. The check itself then still says why it cannot run. Where it can run, the missing file is named, and is no fault of the record."""
        self.hour(0)
        (self.root / ".gitattributes").unlink()
        self.ends(3, ".gitattributes IS MISSING HERE", "That is no fault of the record", never=("RESULT: every hour", "SOMETHING IS WRONG"))
        (self.root / "verify.sh").write_bytes(SCRIPT.read_bytes().replace(b"\n", b"\r\n"))
        self.ends(2, "NOT CHECKED. The line ends of this file were changed")

    def test_the_newest_commit_shows_what_the_two_lists_do_not(self):
        """An hour reported a mismatch. A new history is published with the same lists and receipts, and without that word. It passes, and both lists have the numbers that were written down. The commit that was written down is no longer in it, by the line that the check prints. After honest hours it still is, and a copy without its history says that it has no such number."""
        def tell(folder, cwd):
            done = subprocess.run([shell(), "-c", next(line for line in folder.splitlines() if "rev-list" in line).split("print 1:  ")[1].replace("COMMIT", wrote)], cwd=cwd, capture_output=True, text=True)
            return done.stdout.strip()
        self.commit()
        self.hour(0)
        self.commit()
        status = self.hour(1, last="2027-01-12T10:00:00Z") / "status.txt"
        honest = status.read_bytes()
        status.write_bytes(honest.replace(b"previous=held", b"previous=mismatch").replace(b"result=stamped", b"result=mismatch"))
        self.commit()
        self.ends(1, "THE RUN REPORTED A MISMATCH")
        wrote = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True).stdout.strip()
        kept = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, kept, True)
        shutil.copytree(self.root, kept / "real")
        shutil.rmtree(self.root / ".git", onerror=lambda act, path, _: (os.chmod(path, 0o700), act(path)))
        status.write_bytes(honest)
        self.git("init", "--quiet")
        self.git("add", ".", ":!stamps")
        self.git("commit", "--quiet", "-m", "x")
        self.commit()
        said = self.ends(0, "     newest  2027-01-12T11:00:00Z  " + sha256((self.folders[1] / "manifest.txt").read_bytes()).hexdigest())
        self.assertIn("Write them all down today", said)
        self.assertNotIn(wrote, said)
        self.assertEqual((tell(said, self.root), tell(said, kept / "real")), ("0", "1"))
        self.git("commit", "--quiet", "--allow-empty", "-m", "a later hour", cwd=kept / "real")
        self.assertEqual(tell(said, kept / "real"), "1")
        shutil.rmtree(self.root / ".git", onerror=lambda act, path, _: (os.chmod(path, 0o700), act(path)))
        bare = kept / "bare"
        shutil.copytree(self.root, bare)
        self.ends(3, "which this copy cannot give, for its history was not read", at=bare, never=("     commit  ",))

    def test_a_git_read_error_does_not_accuse_a_published_file(self):
        """A failed comparison is incomplete. It supplies no evidence of a change."""
        self.hour(0)
        self.ends(3, "HISTORY OF THIS COPY COULD NOT BE READ", never=("DELETED OR CHANGED",),
                  lacks='git() { case " $* " in *" hash-object "*) return 128 ;; esac; command git "$@"; }')

    def test_an_inherited_git_directory_does_not_change_the_copy_being_checked(self):
        """Use the history under this copy even in a shell left over from a different Git operation."""
        self.hour(0)
        self.ends(0, "RESULT: every hour", lacks='export GIT_DIR=/nonexistent GIT_WORK_TREE=/nonexistent GIT_INDEX_FILE=/nonexistent')

    def test_a_failed_history_read_does_not_clear_or_accuse_files(self):
        """Partial git output cannot establish deletion or a clean service history."""
        self.hour(0)
        for command in ("ls-tree", "hash-object", "cat-file blob"):
            with self.subTest(command=command):
                fail = ('git() { case " $* " in *" ' + command + ' "*) command git "$@" | sed -n 1p; return 128 ;; esac; command git "$@"; }')
                self.ends(3, "HISTORY OF THIS COPY COULD NOT BE READ", never=("DELETED OR CHANGED", "RESULT: every hour"), lacks=fail)

    def test_a_late_failure_reading_the_service_history_is_incomplete(self):
        """The last available day must be readable for every version of services.txt."""
        self.commit()
        self.hour(0)
        self.commit()
        (self.root / "certs/other.pem").write_bytes(b"another")
        self.name("other", "2027-01-12T11:00:00Z")
        self.commit()
        self.ends(0)
        self.ends(3, "HISTORY OF THIS COPY COULD NOT BE READ", never=("RESULT: every hour",),
                  lacks='git() { case " $* " in *" ls-tree -r --name-only "*" -- stamps "*) return 128 ;; esac; command git "$@"; }')

    def test_a_service_first_named_late_cannot_count_from_an_earlier_crlf_line(self):
        """The writer never recognises a CRLF service line, even when a text reader removes CR."""
        services = self.root / "services.txt"
        good = services.read_bytes()
        services.write_bytes(good.replace(b"\n", b"\r\n"))
        self.assertFalse(stamp.named(self.root, "sk", "2027-01-12T10:00:00Z"))
        self.commit()
        self.hour(0)
        self.hour(1)
        self.commit()
        services.write_bytes(good)
        self.commit()
        drops_cr = r"""grep() { case "$1" in
          -aE|-avE) tr -d '\r' | command grep "$@" ;;
          *) command grep "$@" ;; esac; }"""
        for reader in ("", drops_cr):
            with self.subTest(reader=reader):
                self.ends(1, "sk WAS NAMED AFTER ITS DAY", never=("RESULT: every hour",), lacks=reader)

    def test_a_tool_that_dies_while_the_changed_files_are_listed_is_no_pass(self):
        """Finding 330. A published receipt gained a line that its check does not read. The list of changed files was found,
        and lost again when sort or sed failed. The check then said that nothing was changed, and ended with 0."""
        self.hour(0)
        copy = self.clone()
        self.ends(0, at=copy)
        receipt = next(copy.glob("stamps/*/*/*/*/sk.tsr"))
        receipt.write_bytes(receipt.read_bytes() + b"one more line\n")
        self.ends(1, "1 PUBLISHED FILE WAS DELETED OR CHANGED AFTERWARDS", at=copy)
        for tool, last in (("sort", "-u"), ("sed", "/^$/d")):
            # It fails once, where the names are gathered, and works before and after, as when a computer is short of memory.
            dies = f"""{tool}() {{ if [ "${{here:+yes}}${{versions-}} $*" = "yes {last}" ]; then return 1; fi; command {tool} "$@"; }}"""
            with self.subTest(tool=tool):
                self.ends(3, "THE HISTORY OF THIS COPY COULD NOT BE READ", never=("RESULT: every hour", "No list, receipt"), at=copy, lacks=dies)

    def test_a_partial_copy_does_not_fetch_missing_history(self):
        """A locally made partial copy has an earlier service-list blob missing. The check reads only
        what is here, ends incomplete, and leaves the Git metadata as it found it."""
        self.commit()
        earlier = subprocess.run(["git", "rev-parse", "HEAD:services.txt"], cwd=self.root,
                                 check=True, capture_output=True, text=True).stdout.strip()
        self.hour(0)
        self.commit()
        with (self.root / "services.txt").open("ab") as listed:
            listed.write(b"# a later remark\n")
        self.commit()
        self.hour(1, last="2027-01-12T10:00:00Z")
        self.commit()
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        with tempfile.TemporaryDirectory() as kept, patch.dict(os.environ, {
                "GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "0"}):
            copy = Path(kept) / "copy"
            made = subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout",
                                   self.root.as_uri(), str(copy)], capture_output=True, text=True)
            if made.returncode and ("unknown option" in made.stderr or "filter is not supported" in made.stderr):
                self.skipTest("This Git cannot make a partial clone.")
            self.assertEqual(made.returncode, 0, made.stderr)
            self.git("checkout", "--quiet", "HEAD", cwd=copy)

            def missing():
                checked = subprocess.run(["git", "cat-file", "-e", earlier], cwd=copy,
                                         env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
                                         capture_output=True)
                return checked.returncode != 0

            def stored():
                return {str(path.relative_to(copy)): sha256(path.read_bytes()).hexdigest()
                        for path in (copy / ".git").rglob("*") if path.is_file()}

            self.assertTrue(missing(), "The local fixture must actually lack an earlier blob.")
            before = stored()
            self.ends(3, "THE HISTORY OF THIS COPY COULD NOT BE READ", never=("RESULT: every hour",), at=copy)
            self.assertTrue(missing(), "The missing object must not be fetched, even from this local fixture.")
            self.assertEqual(stored(), before, "A read must leave the copy's Git metadata unchanged.")

    def test_comparing_the_check_itself_does_not_run_a_clean_filter_or_refresh_the_index(self):
        """The fixed paths are compared as bytes. The harmless configured filter is not run, the index
        bytes stand, and an actual change to the check or its checkout rule is still named."""
        attributes = self.root / ".gitattributes"
        attributes.write_bytes(attributes.read_bytes() + b"\nverify.sh filter=fixture\n")
        self.commit()
        self.hour(0)
        self.commit()
        self.git("config", "filter.fixture.clean", "cat")
        check = self.root / "verify.sh"
        # Require Git to check content rather than using the index's cached stat information.
        stat = check.stat()
        os.utime(check, (stat.st_atime, stat.st_mtime + 4))
        index = self.root / ".git" / "index"
        before = sha256(index.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as kept:
            trace = Path(kept) / "trace.txt"
            with patch.dict(os.environ, {"GIT_TRACE": str(trace)}):
                self.ends(0, "RESULT: every hour", never=("This check itself was changed",), at=self.root)
                self.assertEqual(sha256(index.read_bytes()).hexdigest(), before)
                check.write_bytes(check.read_bytes() + b"\n# a local fixture comment\n")
                self.ends(0, "This check itself was changed since it was first published", at=self.root)
                attributes.write_bytes(attributes.read_bytes() + b"# a local fixture remark\n")
                self.ends(0, ".gitattributes was changed since it was first published", at=self.root)
            self.assertTrue(trace.is_file(), "Git's trace must have been held.")
            calls = trace.read_text(errors="replace").splitlines()
            self.assertFalse(any(re.search(r"run_command: ['\"]?cat['\"]?(?:\s|$)", line) for line in calls),
                             "The configured clean filter must never have run.")

    def test_a_linked_record_file_is_refused_before_the_report_reads_it(self):
        """A link, including one of the two top-level files, is refused before the ordinary report.
        The benign file outside the copy stands, and the same copy with regular files still completes."""
        self.commit()
        hour = self.hour(0)
        self.commit()
        for path in (self.root / "services.txt", hour / "status.txt", self.root / "certs/sk.pem",
                     self.root / ".gitattributes"):
            with self.subTest(path=path.name), tempfile.TemporaryDirectory() as kept:
                original = path.read_bytes()
                outside = Path(kept) / "ordinary-fixture.txt"
                outside.write_bytes(original)
                path.unlink()
                try:
                    try:
                        path.symlink_to(outside)
                    except (OSError, NotImplementedError):
                        self.skipTest("This computer cannot create a test link.")
                    self.ends(1, "FILES THAT HAVE NO PLACE HERE, by their name or their kind", path.name,
                              never=("hours checked:", "hour checked:", "The services that INTEVIA names"), at=self.root)
                    self.assertEqual(outside.read_bytes(), original)
                finally:
                    if path.is_symlink():
                        path.unlink()
                    path.write_bytes(original)
        self.ends(0, "RESULT: every hour", at=self.root)

    def test_a_top_level_record_file_of_the_wrong_kind_is_not_opened(self):
        """An ordinary directory in place of the service list is refused before the ordinary report."""
        self.commit()
        self.hour(0)
        self.commit()
        listed = self.root / "services.txt"
        original = listed.read_bytes()
        listed.unlink()
        listed.mkdir()
        self.ends(1, "FILES THAT HAVE NO PLACE HERE, by their name or their kind", "services.txt",
                  never=("hours checked:", "hour checked:", "The services that INTEVIA names"), at=self.root)
        listed.rmdir()
        listed.write_bytes(original)
        self.ends(0, "RESULT: every hour", at=self.root)

    def test_an_invalid_status_does_not_name_a_path_for_a_receipt_or_whole_reading(self):
        """An inconsistent status is refused without inventing missing-file reports for a non-date
        and a non-service token. The earlier hour is still read."""
        self.hour(0)
        hour = self.hour(1, last="2027-01-12T10:00:00Z")
        self.ends(0)
        status = hour / "status.txt"
        original = status.read_bytes()
        status.write_bytes(original.replace(b"last-whole=2027-01-12T10:00:00Z", b"last-whole=2027-not-a-day")
                           .replace(b"sk=ok", b"sk=ok not_valid?=ok"))
        self.ends(1, "ITS STATUS IS INCONSISTENT", "2027-01-12T10:00:00Z  opening",
                  never=("THE RESULT OF THE WHOLE READING AT 2027-not-a-day IS GONE", "not_valid?=RECEIPT GONE"))

    def test_git_honours_the_attributes_rule_with_either_line_end(self):
        """The checkout rule itself can have CRLF. It still protects the stamped bytes."""
        self.hour(0)
        path = self.root / ".gitattributes"
        path.write_bytes(b"* -text\r\n")
        self.ends(0, never=(".gitattributes IS MISSING",))
        path.write_bytes(b"* -tex\rt\n")
        self.ends(3, ".gitattributes IS MISSING")
