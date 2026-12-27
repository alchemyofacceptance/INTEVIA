"""The public check, verify.sh, as a trustee runs it: each state an hour can be in is said, and a pass is never given by silence."""
from datetime import timezone
from hashlib import sha256
import shutil

from tests.stamp_verify_support import CODE, LINK, START, StampVerifyCase


class VerifyTests(StampVerifyCase):
    def test_a_sound_history_passes_and_says_what_it_is(self):
        """Every hour signed in its time and following: the check ends with 0, and names the hour whose whole reading found nothing changed."""
        self.hour(0, whole="match")
        self.hour(1, last="2027-01-12T10:00:00Z")
        self.ends(0, "2 hours checked: 2 with a receipt that holds, 0 with none.", "found it unchanged, at: 2027-01-12T10:00:00Z",
                  "No list, receipt, status or certificate was deleted, changed or added", "RESULT: every hour", never=(".gitattributes",))

    def test_a_receipt_that_an_hour_had_and_lost_is_a_fault(self):
        """The hour's status says that the service answered, and its receipt is not there. So with the status itself gone."""
        lost = self.hour(0)
        self.hour(1)
        (lost / "sk.tsr").unlink()
        self.ends(1, "sk=RECEIPT GONE", "SOMETHING IS WRONG")
        (lost / "status.txt").unlink()
        self.ends(1, "NO STATUS LINE")

    def test_a_list_that_cannot_be_read_is_a_fault_and_the_next_hours_are_still_read(self):
        """A made time that is no time, though it was signed, and a list that is gone: each is named, and a mismatch two hours later is still found."""
        self.hour(0)
        self.hour(1, edit=lambda data: data.replace(b":05:00.", b":99:00."))
        # The next hour refers to the damaged bytes, even though the live writer would stop here.
        damaged = self.previous
        self.previous = damaged.replace(b":99:00.", b":05:00.")
        self.hour(2, edit=lambda data: data.replace(sha256(damaged.replace(b":99:00.", b":05:00.")).hexdigest().encode(), sha256(damaged).hexdigest().encode()))
        self.hour(3, faults=["gone " + CODE])
        self.ends(1, "THE TIME IT WAS MADE CANNOT BE READ", "4 hours checked", "2027-01-12T13:00:00Z  follows  sk=signed", "reported a mismatch at: 2027-01-12T13:00:00Z")
        (self.folders[2] / "manifest.txt").unlink()
        self.ends(1, "stamps/2027/01/12/12/  NO LIST", "2027-01-12T13:00:00Z  DOES NOT FOLLOW")

    def test_a_late_receipt_a_list_out_of_place_and_a_chain_cut_short_still_fail(self):
        """What the check found before, it still finds. A demo is no proof, and an hour that one of two services signed says which did not."""
        for change, code, said in ((dict(late=3700), 1, "SIGNED AT ANOTHER TIME"), (dict(length=2), 1, "1 shorter"),
                                   (dict(sign=("sk-demo",), state={"sk-demo": "ok"}), 3, "The newest hour is one of them"),
                                   (dict(state={"sk": "ok", "tsa": "missing"}), 3, "not every service that INTEVIA asked gave one: tsa=missing.")):
            with self.subTest(said=said):
                self.setUp()
                self.hour(0)
                self.hour(1, **change)
                self.ends(code, said, never=("RESULT: every hour",))
        shutil.move(self.folders[1], self.folders[1].with_name("23"))
        self.ends(1, "IN ANOTHER HOUR'S FOLDER")

    def test_unchanged_is_never_said_of_an_hour_with_a_mismatch(self):
        """The hour whose whole reading held had a mismatch in its newest links. It is not the hour named as unchanged, and the mismatch is remembered by the hours after it."""
        self.hour(0, whole="match")
        self.hour(1, whole="match", faults=["rewritten " + CODE], last="2027-01-12T10:00:00Z")
        self.hour(2, last="2027-01-12T11:00:00Z", wrong=["2027-01-12T11:00:00Z"])
        self.ends(1, "found it unchanged, at: 2027-01-12T10:00:00Z", "reported a mismatch at: 2027-01-12T11:00:00Z.")
        (self.folders[1] / "status.txt").write_text((self.folders[1] / "status.txt").read_text().replace("mismatch", "held", 1).split(" result=")[0] + " result=stamped\n", newline="\n")
        self.ends(1, "A MISMATCH AT 2027-01-12T11:00:00Z IS NO LONGER SHOWN THERE")

    def test_a_whole_reading_cut_off_or_failed_is_said_and_costs_the_hour_nothing(self):
        """The hour keeps its receipt. A result that a later hour speaks of, and that is gone, is a fault."""
        self.hour(0, whole="", begun=True)
        self.hour(1, whole="failed")
        self.ends(3, "2 with a receipt that holds", "(a whole reading was begun, and has no result)", "(the whole reading failed)", "unchanged, at: never")
        self.hour(2, last="2027-01-12T10:00:00Z")
        self.ends(1, "THE RESULT OF THE WHOLE READING AT 2027-01-12T10:00:00Z IS GONE")
        self.hour(3, whole="mismatch broken:" + CODE)
        self.ends(1, "THE RUN REPORTED A MISMATCH")

    def test_no_list_at_all_is_not_a_pass(self):
        """An empty copy of the repository fails."""
        self.ends(1, "0 hours checked", "NOT COMPLETE")

    def test_a_list_that_names_a_chain_twice_or_miscounts_is_a_fault(self):
        """Two lines for one chain could show either of two histories. So with a line too many for the list's own count."""
        twice, other = f"chain {CODE} 2 s015r1:{'2' * 64}\n".encode(), f"chain {'b' * 32} 2 {LINK}\n".encode()
        for more, said in ((twice, "NAMES A CHAIN TWICE"), (other, "NOT AS MANY CHAINS AS IT SAYS"), (b"chain odd\n", "NOT AS MANY CHAINS AS IT SAYS")):
            with self.subTest(said=said):
                self.setUp()
                for back in (0, 1):
                    self.hour(back, edit=(lambda data: data + more) if back else None)
                self.ends(1, "2027-01-12T11:00:00Z  " + said, "2 with a receipt that holds")

    def test_the_end_names_what_is_wrong_and_whom_to_ask(self):
        """Every hour with a fault is named again under the last lines, with its fault, and where an explanation stands. A list that was overtaken is said, and is no fault."""
        for back in range(4):
            self.hour(back)
        (self.folders[1] / "sk.tsr").unlink()
        shutil.copytree(self.folders[2], self.root / "late/2027/01/12/12/0500000001")
        said = self.ends(1, "1 list was overtaken by another run and kept in late/")
        self.assertIn("What is wrong:\n  2027-01-12T11:00:00Z: sk=RECEIPT GONE\nRESULT: SOMETHING IS WRONG.", said)
        self.assertRegex(said.splitlines()[-1], r"support@openintevia\.org.*LAPSES\.md")

    def test_a_receipt_with_a_cunning_name_is_never_counted(self):
        """A receipt is named with the service's own line in it, and signed by anybody. It holds against a certificate of the same name. No name but the one strict form counts, for a receipt, a certificate or any other file."""
        self.hour(0)
        self.hour(1)
        self.ends(0)
        seconds = int(START.replace(tzinfo=timezone.utc).timestamp())
        for name in (f"sk {seconds}", "sk ", "-sk", "sk--1", "Tsa", "sk.pem"):
            with self.subTest(name=name):
                forged = self.folders[1] / (name + ".tsr")
                shutil.copy(self.folders[1] / "sk.tsr", forged)
                (self.folders[1] / "sk.tsr").rename(self.root / "aside")
                (self.root / f"certs/{name}.pem").write_bytes(b"my own")
                self.ends(1, "FILES THAT HAVE NO PLACE HERE", "1 with a receipt that holds, 1 with none", never=(f"{name}=signed",))
                forged.unlink()
                (self.root / f"certs/{name}.pem").unlink()
                (self.root / "aside").rename(self.folders[1] / "sk.tsr")
        self.ends(0)
        (self.root / "stamps/2027/note.txt").write_text("x")
        self.ends(1, "stamps/2027/note.txt")

    def test_a_tool_that_is_missing_is_no_fault_of_the_record(self):
        """Without openssl, or with a Windows find or sort in its place, nothing is checked. The check names the tool, says nothing of the record, and ends with 2."""
        self.hour(0)
        for tool, lacks in (("openssl", "openssl() { return 127; }"), ("find", "find() { echo 'FIND: Parameter format not correct'; return 2; }"),
                            ("sort", "sort() { echo 'Input file specified two times.'; return 1; }"),
                            ("comm paste", "command() { case \"$2\" in comm | paste) return 1 ;; esac; builtin command \"$@\"; }")):
            with self.subTest(tool=tool):
                said = self.ends(2, f"under its name: {tool}. Nothing was checked", "says nothing of INTEVIA's record", lacks=lacks)
                self.assertEqual(len(said.splitlines()), 1)

    def test_a_receipt_is_judged_by_the_day_it_was_signed(self):
        """A certificate that ran out since leaves its receipts good. One that was not in its life on that day proves nothing, and is no fault. A receipt that does not fit its list still fails. An openssl that cannot be told a day leaves the question open."""
        signed = int(START.replace(tzinfo=timezone.utc).timestamp()) + 309
        for life, code, said in ((f"{signed - 9} {signed + 9}", 0, "sk=signed"), (f"{signed - 99} {signed - 9}", 3, "CANNOT BE SHOWN TO LIE WITHIN ITS CERTIFICATE'S LIFE"),
                                 (f"{signed + 9} {signed + 9999}", 3, "That is no sign that anything was changed.")):
            with self.subTest(life=life):
                self.setUp()
                self.hour(0, life=life)
                self.ends(code, said, never=("SOMETHING IS WRONG", "NOT COMPLETE"))
        (self.folders[0] / "sk.tsr").write_text(f"{'0' * 64}\nJan 12 10:05:09 2027 GMT\n{life}\n", newline="\n")
        self.ends(1, "sk=FAILS ITS CHECK")
        self.setUp()
        self.hour(0)
        self.ends(3, "judges by today", dated=False, never=("RESULT: every hour",))

    def test_the_end_says_what_to_compare_and_with_what(self):
        """No clone can show that its history was made hour by hour. The end says so, and gives the first and the newest list by their number."""
        self.commit()
        for back in range(3):
            self.hour(back)
            self.commit()
        first, newest = (sha256((self.folders[place] / "manifest.txt").read_bytes()).hexdigest() for place in (0, 2))
        self.ends(0, "WHAT YOU COMPARE, for this copy cannot show it", f"first   2027-01-12T10:00:00Z  {first}", f"newest  2027-01-12T12:00:00Z  {newest}", "with the one on the service's own page")
        self.ends(3, "THE HISTORY OF THIS COPY COULD NOT BE READ", never=("No list, receipt, status or certificate was deleted",), readable=False)

    def test_a_new_empty_chain_is_not_a_rewritten_chain(self):
        """An anchor may begin with zero entries. Nothing preceded it."""
        self.hour(0)
        self.hour(1, edit=lambda data: data.replace(b"chains 1", b"chains 2") + f"chain {'b'*32} 0 none\n".encode())
        self.ends(0, never=("rewritten",))

    def test_a_signed_list_still_needs_its_exact_public_shape(self):
        """Only positions, codes and digests in the declared format belong in the chain rows."""
        for old, change in ((CODE, "unpublished"), (LINK, "none"), ("schema ", "note "), (" 3 ", " 03 ")):
            with self.subTest(field=old):
                self.setUp()
                self.hour(0, edit=lambda data: data.replace(old.encode(), change.encode()))
                self.ends(1, "LIST FORMAT", never=("RESULT: every hour",))

    def test_an_hour_cannot_have_two_results_or_a_different_boundary(self):
        """Do not choose one answer from a contradictory report."""
        folder = self.hour(0)
        status = folder / "status.txt"
        good = status.read_text()
        for text in (good.replace("result=", "result=mismatch result="), good + "result=mismatch\n",
                     good.replace("05:00.", "08:00."), good.replace("sk=ok", "sk=missing")):
            with self.subTest(text=text):
                status.write_text(text, newline="\n")
                self.ends(1, "STATUS", never=("RESULT: every hour",))
        status.write_text(good, newline="\n")
        (folder / "whole.txt").write_text("2027-01-12T10:00:00Z whole=match\nsecond line\n", newline="\n")
        self.ends(1, "WHOLE READING CANNOT BE READ")

    def test_a_status_must_agree_with_the_opening(self):
        """The first list must say opening in both places."""
        path = self.hour(0) / "status.txt"
        path.write_text(path.read_text().replace("previous=opening", "previous=held"), newline="\n")
        self.ends(1, "ITS STATUS DISAGREES ABOUT THE OPENING")

    def test_a_failed_whole_reading_cannot_be_the_last_completed_one(self):
        """A file present at the named hour must show a completed reading."""
        self.hour(0)
        self.hour(1, whole="failed")
        self.hour(2, last="2027-01-12T11:00:00Z")
        self.ends(1, "NO COMPLETED WHOLE READING", never=("RESULT: every hour",))
