"""The website's hourly look at the public receipts: what INTEVIA Support is told, and when it is told nothing. No database, no network."""
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from core import stamp_watch
from core.management.commands import stamp_watch as command
from ops.stamp import stamp

NOW = datetime(2027, 1, 12, 16, 20, tzinfo=timezone.utc)
BASE = "https://receipts.example/main"


HOUR = "2027-01-12T%s:00:00Z"
CALM = "sk=ok previous=held whole=not-read last-whole=2027-01-12T03:00:00Z result=stamped"


class StampWatchTests(SimpleTestCase):
    def judge(self, found, whole=None, down=(), now=NOW):
        # found and whole: an hour's status and its whole reading's result, after the hour itself. down: hours that cannot be read.
        def read(address):
            hour, name = address.removeprefix(BASE + "/stamps/2027/01/12/").split("/")
            if hour in down or f"{hour}/{name}" in down:
                raise OSError("The receipts answered 429.")
            said = (found if name == "status.txt" else whole or {}).get(hour)
            return said and HOUR % hour + (f" checked 2027-01-12T{hour}:05:00.000000Z " if name == "status.txt" else " ") + said + "\n"
        return stamp_watch.judge(BASE, now, read)

    def keys(self, *args, **more):
        return [key for key, *_ in self.judge(*args, **more)]

    def test_no_list_is_made_while_a_release_has_the_site_closed(self):
        """While the site is closed or a release checks it, the stamp says why, reads nothing and ends well. An open site, and one that gives no answer, is stamped."""
        for body, mode, runs in ((b"closed", None, False), (b"ready", "check", False), (b"ready", "live", True), (b"ready", None, True), (None, None, True)):
            answer = MagicMock(headers={"X-Intevia-Mode": mode})
            answer.__enter__.return_value = answer
            answer.read.return_value = body
            said = StringIO()
            with self.subTest(body=body, mode=mode), patch.dict(os.environ, STAMP_SITE="site.example", STAMP_CODE_KEY="ab" * 32, INTEVIA_FLY_STAGE="test"), \
                    patch.object(stamp.sys, "argv", ["stamp.py", "run"]), patch.object(stamp.time, "sleep"), patch.object(stamp, "run") as run, \
                    patch.object(stamp.urllib.request, "urlopen", side_effect=[answer] if body else OSError()), redirect_stdout(said), redirect_stderr(StringIO()):
                stamp.main()
            self.assertEqual((run.called, "No list for this hour" in said.getvalue()), (runs, not runs))

    def test_a_calm_look_and_one_service_missing_for_an_hour_or_two_tell_nobody(self):
        """Nothing is told of calm hours, nor of one service that did not answer and is not yet called silent."""
        self.assertEqual(self.judge({"16": CALM, "15": CALM, "14": CALM}), [])
        self.assertEqual(self.judge({"15": "freetsa=ok sk=missing previous=held whole=not-read last-whole=2027-01-12T03:00:00Z result=incomplete"}), [])

    def test_a_mismatch_is_told_with_what_the_run_published(self):
        """A chain was rewritten, or an old entry was changed and the whole reading found it. Support is told the hour and the chain's public code, and no organisation or person is named."""
        for found, whole, code in (({"15": "freetsa=ok previous=mismatch whole=not-read last-whole=2027-01-12T03:00:00Z result=mismatch rewritten:abc"}, None, "rewritten:abc"),
                                   ({"16": CALM, "15": "sk=ok previous=held whole=begun last-whole=never result=stamped"}, {"15": "whole=mismatch broken:abc"}, "broken:abc")):
            with self.subTest(code=code):
                (key, _, _, facts), = self.judge(found, whole)
                self.assertEqual((key, facts), (stamp_watch.MISMATCH + ":" + HOUR % "15", {"The hour": HOUR % "15", "What the run published": code}))

    def test_a_mismatch_from_before_this_look_is_told_from_a_later_hour(self):
        """The look was away for hours. Every later status names the last hour with a mismatch, so it is told, once, under that hour's own key."""
        later = CALM.replace(" result", " mismatched-hours=2 last-mismatch=2027-01-11T05:00:00Z result")
        (key, _, _, facts), = self.judge({"16": later, "15": later, "14": later})
        self.assertEqual((key, facts["Hours with a mismatch in all"]), (stamp_watch.MISMATCH + ":2027-01-11T05:00:00Z", "2"))
        seen = CALM.replace(" result", f" mismatched-hours=1 last-mismatch={HOUR % '15'} result")
        self.assertEqual(self.keys({"16": seen, "15": "sk=ok previous=mismatch whole=not-read last-whole=2027-01-12T03:00:00Z result=mismatch gone:a", "14": CALM}),
                         [stamp_watch.MISMATCH + ":" + HOUR % "15"])

    def test_a_page_that_cannot_be_read_hides_nothing(self):
        """One hour's page cannot be read, and another hour has a mismatch, and a third is no status. All three are told."""
        for down in ("16", "14"):
            with self.subTest(down=down):
                told = self.keys({"16": CALM, "15": "sk=ok previous=mismatch whole=not-read last-whole=2027-01-12T03:00:00Z result=mismatch gone:a", "14": CALM}, down=(down,))
                self.assertEqual(told, [stamp_watch.MISMATCH + ":" + HOUR % "15", stamp_watch.UNREAD])
        self.assertEqual(self.keys({"16": "nonsense", "14": CALM.replace("held", "mismatch").replace("stamped", "mismatch")}, down=("15",)),
                         [stamp_watch.MISMATCH + ":" + HOUR % "14", stamp_watch.NO_STATUS + ":" + HOUR % "16", stamp_watch.UNREAD])
        self.assertEqual(self.keys({"15": CALM.replace("not-read", "begun")}, down=("15/whole.txt",)), [stamp_watch.UNREAD])
        self.assertEqual(self.keys({}, down=("14", "15", "16")), [stamp_watch.UNREAD])

    def test_hours_that_nobody_signed_are_told(self):
        """Every service missing, or every reply failing its check, in every hour of the look, is told as one lasting fault."""
        for reply in ("missing", "invalid"):
            with self.subTest(reply=reply):
                said = f"freetsa={reply} sk={reply} previous=held whole=not-read last-whole=2027-01-12T03:00:00Z result=incomplete"
                self.assertEqual(self.keys({"16": said, "15": said, "14": said}), [stamp_watch.UNSIGNED])

    def test_one_silent_service_is_told_once_for_each_silence(self):
        """The stamp calls one service silent. Support is told its name and the hour it began, under a key that stays the same from look to look, and that is another one for a silence a year later. Where no service signed at all, that is told, and no single service beside it."""
        def quiet(since, tsa="ok"):
            return f"sk=missing tsa={tsa} previous=held whole=not-read last-whole=2027-01-12T03:00:00Z silent=sk:{since} result=incomplete"
        this, last = HOUR % "13", "2026-01-05T07:00:00Z"
        (key, title, cause, facts), = self.judge({"16": quiet(this), "15": quiet(this), "14": CALM})
        self.assertEqual((key, facts), (stamp_watch.SERVICE + ":sk:" + this, {"The service": "sk", "Silent since": this, "About the hour it fell silent": stamp_watch.SINCE_MEANS}))
        self.assertLessEqual(max(len(title), len(cause)), 160)
        self.assertIn("can lie before a stretch in which the service was not asked at all", stamp_watch.SINCE_MEANS)
        for name, said in facts.items():  # As much of a fact as INTEVIA Support keeps (core/support.py).
            self.assertEqual((name[:40], said[:200]), (name, said))
        self.assertEqual(self.keys({"15": quiet(this)}), [key])
        self.assertEqual(self.keys({"15": quiet(last)}), [stamp_watch.SERVICE + ":sk:" + last])
        self.assertEqual(self.keys({"16": quiet(this), "15": CALM}, down=("14",)), [key, stamp_watch.UNREAD])
        self.assertEqual(self.keys({hour: quiet(this, "missing") for hour in ("14", "15", "16")}), [stamp_watch.UNSIGNED])

    def test_a_service_can_be_the_only_one_and_answer_again(self):
        """One ok in the window does not establish that another service still signs."""
        since = HOUR % "12"
        silent = f"sk=missing previous=held whole=not-read last-whole=2027-01-12T03:00:00Z silent=sk:{since} result=incomplete"
        (key, _, cause, facts), = self.judge({"14": silent, "15": CALM, "16": CALM})
        self.assertEqual(key, stamp_watch.SERVICE + ":sk:" + since)
        self.assertEqual(facts[stamp_watch.ENDED], HOUR % "15")
        self.assertNotIn("Another service", cause)
        self.assertIn("three hours", cause)
        self.assertLessEqual(len(cause), 160)

    def test_a_silence_that_is_over_says_so(self):
        """A list still in sight calls the service silent, and a later one has its answer. Support is told of that silence, with the hour in which it ended. A list that failed again after it is no end."""
        silent = f"sk=missing tsa=ok previous=held whole=not-read last-whole=2027-01-12T03:00:00Z silent=sk:{HOUR % '12'} result=incomplete"
        missing = silent.replace(f" silent=sk:{HOUR % '12'}", "")
        for found, ended in (({"16": silent, "15": CALM}, None), ({"15": CALM, "14": silent}, "15"), ({"16": missing, "15": CALM, "14": silent}, "15"), ({"16": missing, "14": silent}, None)):
            with self.subTest(found=found):
                (key, _, _, facts), = self.judge(found)
                self.assertEqual((key, facts.get(stamp_watch.ENDED)), (stamp_watch.SERVICE + ":sk:" + HOUR % "12", ended and HOUR % ended))

    def test_a_closed_request_comes_back_once_a_day_while_the_silence_lasts(self):
        """A week of hourly looks at one silence, and at hours that nobody signed. INTEVIA Support is played: it closes the request at once each time. The request comes back a day after it was closed, no time is added in between, and "told" is written only when something was told. After the silence nothing comes back."""
        class Support:
            # As core/support.py: what `fault` does and what it returns. The real one is met in tests/test_support_faults.py.
            def __init__(self):
                self.times, self.closed = [], None

            def fault(self, key, *said, once, facts, complete=None):
                if self.times and once:
                    return True
                self.times.append(at)
                self.closed = None
                return "the reference of this time"
        service = stamp_watch.SERVICE + ":sk:" + HOUR % "13"
        for key, facts, wanted in ((service, {}, 7), (stamp_watch.UNSIGNED, {}, 7), (service, {stamp_watch.ENDED: HOUR % "15"}, 1), (stamp_watch.MISMATCH + ":" + HOUR % "13", {}, 1)):
            with self.subTest(key=key, facts=facts):
                support, said = Support(), []
                for hour in range(7 * 24):
                    at, out = NOW + timedelta(hours=hour), StringIO()
                    with override_settings(INTEVIA_RECEIPTS_ADDRESS=BASE), patch.object(command.stamp_watch, "judge", return_value=[(key, "A title", "A cause", facts)]), \
                            patch.object(command, "database_now", return_value=at), patch.object(command, "closed", lambda asked: support.closed), \
                            patch.object(command, "support", support):
                        command.Command(stdout=out).handle()
                    said.append(out.getvalue())
                    self.assertEqual("has been told" in said[-1], support.times[-1] == at)
                    support.closed = support.closed or at
                self.assertEqual(support.times, [NOW + timedelta(days=day) for day in range(wanted)])
                self.assertEqual(said[1], "A title. INTEVIA Support knows of it already. Nothing new was told.\n")

    def test_a_request_that_is_open_is_left_alone_and_a_failure_is_said(self):
        """While the request is open no time is added, so the card of the commonest causes is not filled by the hour. Where Support could not be told, that is written."""
        told = []
        for answer, words in ((True, "knows of it already. Nothing new was told."), (False, "could not be told.")):
            support, out = SimpleNamespace(fault=lambda key, *said, once, facts, complete=None: told.append(once) or answer), StringIO()
            with override_settings(INTEVIA_RECEIPTS_ADDRESS=BASE), patch.object(command.stamp_watch, "judge", return_value=[(stamp_watch.UNSIGNED, "A title", "A cause", {})]), \
                    patch.object(command, "database_now", return_value=NOW), patch.object(command, "closed", return_value=None), \
                    patch.object(command, "support", support):
                command.Command(stdout=out).handle()
            self.assertEqual(out.getvalue(), f"A title. INTEVIA Support {words}\n")
        self.assertEqual(told, [True, True])

    def test_a_history_that_begins_again_and_a_page_that_is_not_a_status_are_told(self):
        """A list that names no list before it is told, under its own hour. So is a page that is not that hour's status, or not its reading's result."""
        self.assertEqual(self.keys({"15": CALM.replace("held", "opening"), "14": CALM}), [stamp_watch.OPENING + ":" + HOUR % "15"])
        self.assertEqual(self.keys({"15": CALM, "14": "sk=ok"}), [stamp_watch.NO_STATUS + ":" + HOUR % "14"])
        self.assertEqual(self.keys({"15": CALM.replace("not-read", "begun")}, {"15": "whole=perhaps"}), [stamp_watch.NO_STATUS + ":" + HOUR % "15"])
        for page in ("<!doctype html><p>Sign in", "", f"2027-01-11T15:00:00Z checked x {CALM}"):
            with self.subTest(page=page):
                told = stamp_watch.judge(BASE, NOW, lambda address: page if address.endswith("/15/status.txt") else None)
                self.assertEqual([key for key, *_ in told], [stamp_watch.NO_STATUS + ":" + HOUR % "15"])

    def test_a_record_not_read_whole_is_told(self):
        """The daily reading failed, was cut off, never ran, or is more than 48 hours old. One still going on in the newest hour is not a fault."""
        begun, late = "whole=begun last-whole=2027-01-12T03:00:00Z", [stamp_watch.NOT_WHOLE]
        for name, found, whole, wanted in (
                ("recent", {"15": "whole=not-read last-whole=2027-01-11T17:00:00Z"}, {}, []),
                ("48 hours before the list", {"15": "whole=not-read last-whole=2027-01-10T15:00:00Z"}, {}, []),
                ("old", {"15": "whole=not-read last-whole=2027-01-10T14:00:00Z"}, {}, late),
                ("never", {"15": "whole=not-read last-whole=never"}, {}, late),
                ("failed", {"15": begun}, {"15": "whole=failed"}, late),
                ("going on", {"15": begun, "14": "whole=not-read last-whole=2027-01-12T03:00:00Z"}, {}, []),
                ("the first of all, going on", {"15": "whole=begun last-whole=never"}, {}, []),
                ("cut off", {"16": begun, "15": begun}, {}, late),
                ("cut off, and then read", {"16": begun, "15": begun}, {"16": "whole=match"}, [])):
            with self.subTest(name=name):
                self.assertEqual(self.keys({hour: f"sk=ok previous=held {said} result=stamped" for hour, said in found.items()}, whole), wanted)

    def test_a_trustee_and_support_are_told_by_one_rule(self):
        """One hour that is late or missed is told to nobody. The stamp has stopped when two whole hours went by with no list, for Support as for the public check, to the second."""
        script = Path(stamp_watch.__file__).resolve().parents[1] / "ops/stamp/receipts/verify.sh"
        stopped = timedelta(seconds=int(re.search(r"\bLIST_STOPPED=(\d+)", script.read_text(encoding="utf-8"))[1]))
        began = datetime(2027, 1, 12, 13, tzinfo=timezone.utc)
        for after, wanted in ((timedelta(hours=2, minutes=5), []), (stopped - timedelta(seconds=1), []), (stopped, [stamp_watch.SILENT])):
            with self.subTest(after=after):
                self.assertEqual(self.keys({"13": CALM}, now=began + after), wanted)

    def test_no_list_for_two_whole_hours_is_told(self):
        """The stamp cannot report its own silence; the website can."""
        self.assertEqual(self.keys({"13": CALM}), [stamp_watch.SILENT])

    def test_a_damaged_status_cannot_say_all_is_well(self):
        """A fragment, a contradictory result or a second line is not a status."""
        for page in ("sk=ok result=stamped", CALM.replace("sk=ok", "sk=missing"),
                     CALM.replace("sk=ok", "sk=ok sk=invalid"), CALM + "\nsecond line"):
            with self.subTest(page=page):
                self.assertIn(stamp_watch.NO_STATUS + ":" + HOUR % "16", self.keys({"16": page}))
        for page in ("", "match", "whole=match\nsecond line"):
            with self.subTest(page=page):
                self.assertIn(stamp_watch.NO_STATUS + ":" + HOUR % "16",
                              self.keys({"16": CALM.replace("not-read", "begun")}, {"16": page}))

    def test_a_missing_status_does_not_hide_a_whole_mismatch(self):
        """Read the surviving result even when its companion status is missing or unavailable."""
        for down in ((), ("15/status.txt",)):
            with self.subTest(down=down):
                keys = self.keys({"16": CALM}, {"15": "whole=mismatch broken:abc"}, down=down)
                self.assertIn(stamp_watch.MISMATCH + ":" + HOUR % "15", keys)
                self.assertIn(stamp_watch.UNREAD if down else stamp_watch.NO_STATUS + ":" + HOUR % "15", keys)

    def test_recovery_is_the_first_seen_success_after_silence(self):
        """Two good replies should report the first recovery visible to the watch."""
        silent = f"sk=missing previous=held whole=not-read last-whole=2027-01-12T03:00:00Z silent=sk:{HOUR % '12'} result=incomplete"
        (row,) = self.judge({"14": silent, "15": CALM, "16": CALM})
        self.assertEqual(row[3][stamp_watch.ENDED], HOUR % "15")

    def test_the_same_instant_in_another_zone_looks_at_the_same_hours(self):
        """The public hours are UTC even when the clock uses a local offset."""
        self.assertEqual(self.judge({"14": CALM}, now=NOW.astimezone(timezone(timedelta(hours=1)))), [])

    def test_damaged_hours_cannot_report_a_fault_at_an_impossible_time(self):
        """The tested impossible and future dates in three status fields are reported as missing status, rather than a fault dated at an impossible time."""
        for bad in ("2027-01-11T27:00:00Z", "2027-01-12T17:00:00Z", "2026-02-30T00:00:00Z"):
            for status in (CALM.replace(HOUR % "03", bad),
                           CALM.replace(" result", f" mismatched-hours=1 last-mismatch={bad} result"),
                           CALM.replace("sk=ok", "sk=missing tsa=ok").replace(
                               "result=stamped", f"silent=sk:{bad} result=incomplete")):
                with self.subTest(bad=bad, field=status):
                    self.assertEqual(self.keys({"16": status}), [stamp_watch.NO_STATUS + ":" + HOUR % "16"])

    def test_a_very_long_mismatch_names_only_complete_codes_and_counts_the_rest(self):
        """A report with 25 mismatch codes keeps the displayed codes whole and in order, respects the limits on fact names and values, and counts those left out."""
        codes = [f"rewritten:{n:032x}" for n in range(25)]
        status = (CALM.replace("previous=held", "previous=mismatch")
                  .replace("result=stamped", "result=mismatch ") + " ".join(codes))
        (row,) = self.judge({"16": status})
        facts = row[3]
        self.assertTrue(all(len(name) <= 40 and len(value) <= 200 for name, value in facts.items()))
        shown = (facts["What the run published"] + " " + facts["More chain codes"]).split()
        self.assertEqual(shown, codes[:len(shown)])
        self.assertEqual(int(facts["Further codes in the public report"]), len(codes) - len(shown))
