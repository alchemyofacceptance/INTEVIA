"""The public check and INTEVIA Support say by one rule when the stamps stopped, a service is silent, or the reading of the whole record is overdue."""
from datetime import timedelta, timezone

from core import stamp_watch
from tests.stamp_verify_support import START, StampVerifyCase


class VerifySilenceTests(StampVerifyCase):
    def test_a_stamp_that_stopped_is_not_a_pass(self):
        """Up to two hours after the newest hour began, all is well. Then one hour is late: it is said, and is no alarm. After three, two whole hours went by with no list, and the stamp has stopped. A clock that is behind the list judges nothing."""
        self.hour(0)
        for minutes, code, said in ((119, 0, "It began 119 minutes ago"), (120, 3, "ONE HOUR IS LATE"), (121, 3, "ONE HOUR IS LATE"), (179, 3, "Check again in an hour"), (180, 1, "THE STAMP HAS STOPPED"), (300000, 1, "began 5000 hours ago"), (-4, 0, "RESULT: every hour"), (-60, 3, "its age cannot be judged")):
            with self.subTest(minutes=minutes):
                self.now = START + timedelta(minutes=minutes)
                self.ends(code, said, "support@openintevia.org" if code else "RESULT")
        self.now = START + timedelta(days=200)
        self.ends(1, "RESULT: THE STAMP HAS STOPPED, or this copy is old. Nothing here shows what happened to the record since 2027-01-12T10:00:00Z", "take a new copy",
                  "If it still says this, the stamp has stopped, or later lists were taken out. The watch, when running,")

    def test_a_reading_of_the_whole_record_that_is_overdue_is_not_a_pass(self):
        """The last good one may be 48 hours older than the newest list. In the first hour of all it may still be going on. Later, or failed, it is overdue."""
        self.hour(0, whole="", begun=True)
        self.ends(3, "unchanged, at: never", "first whole reading has no result", never=("OVERDUE",))
        (self.folders[0] / "whole.txt").write_text("2027-01-12T10:00:00Z whole=failed\n", newline="\n")
        self.ends(3, "THE READING OF THE WHOLE RECORD IS OVERDUE", "none has ever ended well here", "an old entry that was changed may not have been noticed")
        self.setUp()
        for back in range(50):
            self.hour(back)
            if back in (48, 49):
                self.ends(0 if back == 48 else 3, never=("OVERDUE",) if back == 48 else ("RESULT: every hour",))

    def test_a_trustee_and_support_are_told_of_unsigned_hours_by_one_rule(self):
        """One hour that no service signed is no alarm, for a trustee as for Support. When no list of the last three hours has a receipt, both are told. So is each of the ways between."""
        def read(address):
            page = self.root / address.removeprefix("https://receipts.example/")
            return page.read_text() if page.exists() else None
        for signed, minutes, told in (("yyn", 0, False), ("ynn", 0, False), ("nnn", 0, True), ("n", 0, True), ("ynnn", 0, True), ("ynnny", 0, False), ("ynn", 60, True), ("ypp", 0, False)):
            with self.subTest(signed=signed, minutes=minutes):
                self.setUp()
                for back, how in enumerate(signed):
                    self.hour(back, sign=() if how == "n" else ("sk",), state={"y": {"sk": "ok"}, "n": {"sk": "missing"}, "p": {"sk": "ok", "tsa": "missing"}}[how], last=back and "2027-01-12T10:00:00Z" or None)
                self.now += timedelta(minutes=minutes)
                support = [key for key, *_ in stamp_watch.judge("https://receipts.example", self.now.replace(tzinfo=timezone.utc), read)]
                self.assertEqual(stamp_watch.UNSIGNED in support, told)
                self.ends(1 if told else 3, "No list of the last three hours has a receipt that counts" if told else "NOT EVERYTHING IS PROVED")

    def test_a_trustee_and_support_are_told_of_a_silent_service_by_one_rule(self):
        """One of two services is missing for one hour or two: said, and Support is not told. From the third on Support is told, by the word that the check reads as well, and the check names the service and the hour. It still ends with 3."""
        def read(address):
            page = self.root / address.removeprefix("https://receipts.example/")
            return page.read_text() if page.exists() else None
        for signed, since in (("yyp", None), ("ypp", None), ("yppp", 11), ("yppppp", 11), ("ypppy", None), ("pppypp", None)):
            with self.subTest(signed=signed):
                self.setUp()
                for back, how in enumerate(signed):
                    self.hour(back, state={"sk": "ok", "tsa": "missing" if how == "p" else "ok"}, last=back and "2027-01-12T10:00:00Z" or None)
                    if how == "y":
                        (self.folders[back] / "tsa.tsr").write_bytes((self.folders[back] / "sk.tsr").read_bytes())
                if since is not None or signed[-1] == "p":
                    began = f"2027-01-12T{since}:00:00Z"
                    support = [key for key, *_ in stamp_watch.judge("https://receipts.example", self.now.replace(tzinfo=timezone.utc), read)]
                    self.assertEqual([key for key in support if key.startswith(stamp_watch.SERVICE)], [f"{stamp_watch.SERVICE}:tsa:{began}"] if since else [])
                    told, not_told = f"A service has fallen silent: tsa since {began}. The watch can report it to Support.", "The latest status does not report a lasting silence."
                    self.ends(3, told if since else not_told, "The newest hour is proved by one service", never=(not_told if since else "has fallen silent", "SOMETHING IS WRONG"))
                else:
                    self.ends(0, never=("has fallen silent",))
