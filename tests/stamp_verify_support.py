"""What the tests of the public check, verify.sh, share: a small public history, and the check run on it as a trustee runs it.

The script itself runs, in bash. openssl is played by a few lines of shell, so that a receipt can bear any time: its first
line is the fingerprint it was signed for, its second the time, and its third, where there is one, the life of its certificate,
as two numbers of seconds. So is this computer's clock, which else would be the day of the test."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from django.test import SimpleTestCase

from ops.stamp import stamp

SCRIPT = Path(stamp.__file__).with_name("receipts") / "verify.sh"
OPENSSL = r"""openssl() { case "$1 $2" in
  "dgst -sha256") shift 3; sha256sum "$@" ;;
  "ts -help") echo " -verify $OPENSSL_HELP" ;;
  "ts -verify") local digest actual stamp life now=$NOW all="$*"
    { IFS= read -r digest; IFS= read -r stamp; IFS= read -r life || :; } <"$6"
    actual=$(sha256sum "$4") || return 1
    [ "$digest" = "${actual%% *}" ] || return 1
    [ -n "$life" ] || return 0
    case "$*" in *-no_check_time*) return 0 ;; *-attime*) now="${all##*-attime }" ;; esac
    [ "$now" -ge "${life% *}" ] && [ "$now" -le "${life#* }" ] ;;
  "ts -reply") local digest stamp
    { IFS= read -r digest; IFS= read -r stamp || :; } <"$4"
    echo "Time stamp: $stamp" ;; esac; }
git() { case " $* " in *" log "*) [ -z "$NO_LOG" ] || return 128 ;; esac; command git "$@"; }
date() { if [ "$*" = "-u +%s" ]; then echo "$NOW"; else command date "$@"; fi; }
[ -z "$LACKS" ] || eval "$LACKS"
. ./verify.sh ."""
START, CODE = datetime(2027, 1, 12, 10), "a" * 32
LINK = "s015r1:" + "1" * 64


def shell():
    # Git's own bash on Windows: the one Windows itself finds first may belong to another system.
    if os.name == "nt":
        return next(str(path) for path in (up / "bin/bash.exe" for up in Path(shutil.which("git")).parents) if path.exists())
    return shutil.which("bash")


class StampVerifyCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        keep = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keep.cleanup)
        cls.history_dir = Path(keep.name)
        cls.histories = {}

    def setUp(self):
        keep = tempfile.TemporaryDirectory()
        self.addCleanup(keep.cleanup)
        self.root = Path(keep.name)
        (self.root / "verify.sh").write_bytes(SCRIPT.read_bytes())
        (self.root / ".gitattributes").write_bytes(SCRIPT.with_name(".gitattributes").read_bytes())
        (self.root / "certs").mkdir()
        (self.root / "certs/sk.pem").write_bytes(b"a certificate")
        self.name("sk", "2027-01-12T10:00:00Z")
        self.previous, self.folders, self.now = None, [], None

    def name(self, service, since, fingerprint=None):
        # INTEVIA names a service, as a line added at the end of services.txt.
        fingerprint = fingerprint or sha256((self.root / f"certs/{service}.pem").read_bytes()).hexdigest()
        with open(self.root / "services.txt", "a", encoding="utf-8", newline="\n") as listed:
            listed.write(f"# {service}\n{service} {since} {fingerprint} https://{service}.example/page\n")

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.example", "-c", "core.autocrlf=false", *args], cwd=cwd or self.root, check=True, capture_output=True)

    def commit(self):
        if not (self.root / ".git").exists():
            self.git("init", "--quiet")
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "x")

    def hour(self, back, minute="05", sign=("sk",), late=0, life=None, whole=None, state=None, length=3, faults=(), edit=None, **words):
        # One hour as the run publishes it. The first reads the whole record, unless it is said otherwise. The check is run half an hour after the last.
        at = START + timedelta(hours=back)
        whole = "match" if whole is None and not self.folders else whole or None
        self.now = at + timedelta(minutes=30)
        self.previous = data = stamp.manifest(at.strftime(f"%Y-%m-%dT%H:{minute}:00.000001Z"), "5" * 64, [(CODE, length, LINK)], self.previous)
        if edit:
            self.previous = data = edit(data)
        folder = stamp.write(self.root, data)
        for name in sign:
            signed = at + timedelta(minutes=5, seconds=9 + late)
            (folder / (name + ".tsr")).write_text(f"{sha256(data).hexdigest()}\n{signed:%b %d %H:%M:%S %Y} GMT\n{life or ''}\n", newline="\n")
        line = stamp.status(data, state or {"sk": "ok"}, faults, not self.folders, bool(whole) or words.get("begun", False), words.get("last"), words.get("wrong", ()), stamp.silent(self.root, state or {"sk": "ok"}, f"{at:%Y-%m-%dT%H}:00:00Z"))
        (folder / "status.txt").write_text(line, newline="\n")
        if whole:
            (folder / "whole.txt").write_text(f"{at:%Y-%m-%dT%H}:00:00Z whole={whole}\n", newline="\n")
        self.folders.append(folder)
        return folder

    def clone(self):
        # These files as an honest publishing leaves them: a first commit with no list, and the lists after it. A test that makes its own history is run as it is.
        if (self.root / ".git").exists():
            return self.root
        keep = tempfile.TemporaryDirectory()
        self.addCleanup(keep.cleanup)
        copy = Path(keep.name) / "clone"
        shutil.copytree(self.root, copy)
        # Share only Git metadata for identical files. Each check has its own
        # working files and index, even when only the clock or tools change.
        files = tuple((p.relative_to(copy).parts, p.stat().st_mode, p.read_bytes())
                      for p in sorted(copy.rglob("*")) if p.is_file())
        first = tuple(row for row in files if row[0][0] not in ("stamps", "late"))
        initial, published = ("initial", first), ("published", files)
        if published in self.histories:
            shutil.copytree(self.histories[published], copy / ".git")
            return copy
        if initial in self.histories:
            shutil.copytree(self.histories[initial], copy / ".git")
        else:
            self.git("init", "--quiet", cwd=copy)
            self.git("add", ".", ":!stamps", ":!late", cwd=copy)
            self.git("commit", "--quiet", "-m", "x", cwd=copy)
            self.remember_history(initial, copy)
        self.git("add", ".", cwd=copy)
        self.git("commit", "--quiet", "--allow-empty", "-m", "x", cwd=copy)
        self.remember_history(published, copy)
        return copy

    def remember_history(self, key, copy):
        target = self.history_dir / str(len(self.histories))
        # Git can remove its background maintenance lock while the copy is being made.
        self.histories[key] = shutil.copytree(copy / ".git", target, ignore=shutil.ignore_patterns("*.lock"))

    def ends(self, code, *said, never=(), dated=True, readable=True, at=None, lacks=""):
        # at: a copy of another kind. lacks: shell lines that take a tool away.
        env = {**os.environ, "NO_LOG": "" if readable else "1", "OPENSSL_HELP": "-attime intmax" if dated else "", "LACKS": lacks,
               "NOW": str(int((self.now or START).replace(tzinfo=timezone.utc).timestamp()))}
        done = subprocess.run([shell(), "-c", OPENSSL], cwd=at or self.clone(), env=env, capture_output=True, text=True, timeout=600)
        self.assertEqual((done.returncode, done.stderr), (code, ""), done.stdout)
        for words in said:
            self.assertIn(words, done.stdout)
        for words in never:
            self.assertNotIn(words, done.stdout)
        return done.stdout
