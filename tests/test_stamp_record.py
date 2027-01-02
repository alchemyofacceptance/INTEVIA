"""The organisation's own record: a changed word, a removed entry and a swapped order are each caught."""
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

from django.test import SimpleTestCase

from intevia.record_picture import WORDS as PICTURED
from ops.stamp.receipts import check_record
from ops.stamp.receipts.check_record import check

HEAD = "record\t1\treference\t2027-01-12T10:05:00.000000Z"
CODE, KEY, WORDS = "a" * 32, "ab" * 32, "We agree to open the hall on Sundays."


def public_list(rows, boundary="2027-01-12T10:05:00.000000Z"):
    """The same six lines and final newline as the hourly writer."""
    return (f"intevia-stamp 1\nperiod {boundary[:13]}:00:00Z\nboundary {boundary}\n"
            f"previous opening\nschema {'5' * 64}\nchains {len(rows)}\n" + "".join(row + "\n" for row in rows))


def record(words=WORDS):
    body = sha256(bytes.fromhex(KEY) + WORDS.encode()).hexdigest()
    act = 'INTEVIA:DISC1:1:{"body_fingerprint":"%s","title":"Sunday opening"}' % body
    lines, link = [HEAD, f"chain\tcore_livingorganism\treference\t{CODE}"], "none"
    for position in (1, 2, 3):
        text = '["s015r1","core_livingorganismevent",{"action":"RECORD_DISCUSSION_POST","payload_fingerprint":"%s","predecessor_l1_commitment":"%s","sequence":%d}]' % (sha256(act.encode()).hexdigest(), link, position)
        link = "s015r1:" + sha256(text.encode()).hexdigest()
        lines.append(f"entry\t{position}\t{link}\t{text}")
    lines += [f"text\tpost act\treference\t{sha256(act.encode()).hexdigest()}\t-\t{json.dumps(act)}",
              f"text\tpost words\treference\t{body}\t{KEY}\t{json.dumps(words)}"]
    return lines, [("manifest.txt", public_list([f"chain {CODE} 3 {link}"]))]


class StampRecordTests(SimpleTestCase):
    def test_a_whole_record_checks_and_each_change_is_caught(self):
        """An untouched record has no fault against its public list; a changed word, a removed entry and a swapped order each have one."""
        lines, lists = record()
        self.assertEqual(check(lines, lists)[:2], ([], []))
        self.assertIn("words of this post words have been changed", " ".join(check(record(WORDS.replace("Sundays", "Mondays"))[0], lists)[0]))
        self.assertTrue(check(lines[:3] + lines[4:], lists)[0])
        self.assertTrue(check(lines[:2] + [lines[3], lines[2]] + lines[4:], lists)[0])
        self.assertIn("is not the one stamped", " ".join(check(lines, [("manifest.txt", public_list([f"chain {CODE} 3 s015r1:{'0' * 64}"]))])[0]))

    def test_the_releases_picture_reads_every_kind_of_words_in_record_sql(self):
        """A kind of text that record.sql writes and intevia/record_picture.py does not read would pass a release unseen."""
        script = (Path(check_record.__file__).parents[1] / "record.sql").read_text(encoding="utf-8")
        self.assertEqual(sorted(kind.replace(" adopted by a vote", "") for kind in PICTURED),
                         sorted(re.findall(r"'text' \|\| E'\\t([^\\]+)\\t", script)))

    def test_what_is_tied_to_nothing_or_not_listed_is_a_fault(self):
        """Words changed with their fingerprint are a fault, untied Policy words a note; the count found is said; the own chain unlisted is a fault."""
        (lines, lists), changed, policy = record(), "We agree to close the hall.", "Reserves are kept at three months."
        swapped = lines[:-1] + [f"text\tpost words\treference\t{sha256(bytes.fromhex(KEY) + changed.encode()).hexdigest()}\t{KEY}\t{json.dumps(changed)}"]
        self.assertIn("tied to no entry", " ".join(check(swapped)[0]))
        kept = check(lines + [f"text\tPolicy words\tP version 1\t{sha256(policy.encode()).hexdigest()}\t-\t{json.dumps(policy)}"])
        faults, _, said, _ = check(lines, [("manifest.txt", public_list([f"chain {'b' * 32} 3 s015r1:{'0' * 64}"]))])
        self.assertEqual((kept[0], len(kept[1]), "1 of 1 chains were found" in check(lines, lists)[2], "0 of 1 chains were found" in said), ([], 1, True, True))
        self.assertIn("the organisation's own chain is not in manifest.txt", faults[0])

    def test_a_new_topics_title_is_tied_through_its_act_and_a_changed_title_is_caught(self):
        """Direction 182: from migration 0264 the act holds the title's fingerprint, locked with the Topic's key; the record gives the title and the key."""
        title = sha256(bytes.fromhex(KEY) + "Sunday opening".encode()).hexdigest()
        act = 'INTEVIA:DISC1:1:{"title_fingerprint":"%s"}' % title
        entry = '["s015r1","core_livingorganismevent",{"action":"RECORD_DISCUSSION_POST","payload_fingerprint":"%s","predecessor_l1_commitment":"none","sequence":1}]' % sha256(act.encode()).hexdigest()
        lines = [HEAD, f"chain\tcore_livingorganism\treference\t{CODE}",
                 f"entry\t1\ts015r1:{sha256(entry.encode()).hexdigest()}\t{entry}",
                 f"text\tpost act\treference\t{sha256(act.encode()).hexdigest()}\t-\t{json.dumps(act)}"]
        named = f"text\ttopic title\treference\t{title}\t{KEY}\t"
        self.assertEqual(check(lines + [named + json.dumps("Sunday opening")])[0], [])
        self.assertIn("have been changed", " ".join(check(lines + [named + json.dumps("Monday opening")])[0]))

    def test_removed_words_are_a_note_and_a_false_removal_is_a_fault(self):
        """Words removed with a person's data are said to be removed and are no fault. A line that says so of words no act holds is a fault."""
        lines, lists = record()
        fingerprint = lines[-1].split("\t")[3]
        faults, notes, *_ = check(lines[:-1] + [f"removed\tpost words\treference\t{fingerprint}"], lists)
        self.assertEqual((faults, len(notes)), ([], 1))
        self.assertIn("post words, removed. The fingerprint is still in the record", notes[0])
        self.assertIn("no act in the record holds that fingerprint", " ".join(check(lines[:-1] + [f"removed\tpost words\treference\t{'0' * 64}"], lists)[0]))

    def test_a_piece_taken_out_of_the_file_is_said(self):
        """An act whose words are not in the file is a fault, unless they are said to be removed. So is an entry that records a post and has no text. Entries of other kinds are counted in a note, and so are chains of the public list that the file does not hold."""
        lines, lists = record()
        self.assertIn("names words that are not in this file", " ".join(check(lines[:-1], lists)[0]))
        # The same entries, each said to record a post, and then a membership.
        def kept(action):
            made, link = lines[:2], "none"
            for position in (1, 2, 3):
                text = '["s015r1","core_livingorganismevent",{"action":"%s","payload_fingerprint":"%s","predecessor_l1_commitment":"%s","sequence":%d}]' % (action, "7" * 64, link, position)
                link = "s015r1:" + sha256(text.encode()).hexdigest()
                made.append(f"entry\t{position}\t{link}\t{text}")
            return check(made)
        self.assertEqual(kept("RECORD_DISCUSSION_POST")[0],
                         [f"Line {n + 2}: entry {n} records words, and its text is not in this file." for n in (1, 2, 3)])
        self.assertEqual(kept("TRANSITION_MEMBERSHIP")[0], [])
        self.assertIn("3 of 3 entries are of a kind whose text is not written out here", kept("TRANSITION_MEMBERSHIP")[1][0])
        wider = [(lists[0][0], lists[0][1].replace("chains 1", "chains 2") + f"chain {'c' * 32} 4 s015r1:{'1' * 64}\n")]
        self.assertIn("1 of the 2 chains in manifest.txt are not in this file", " ".join(check(lines, wider)[1]))

    def test_a_law_whose_words_are_not_in_the_file_is_named(self):
        """A law act names its Policy by document and version. Without those words the record is at fault; with them, or for an act that names no version, it is not."""
        words = "Reserves are kept at three months."
        for version, given, wanted in ((2, 2, 0), (2, 1, 1), (2, None, 1), (None, None, 0)):
            act = json.dumps({"action": "ADOPT_LAW", "command": {"resource": "policy-1", "version": version}})
            prefix = b"INTEVIA:S015:COMMAND_INTAKE:v1\x00"
            entry = '["s015r1","core_livingorganismevent",{"action":"ADOPT_LAW","payload_fingerprint":"%s","predecessor_l1_commitment":null,"sequence":1}]' % sha256(prefix + act.encode()).hexdigest()
            lines = [HEAD, f"chain\tcore_livingorganism\treference\t{CODE}", f"entry\t1\ts015r1:{sha256(entry.encode()).hexdigest()}\t{entry}",
                     f"text\tlaw act\treference\t{sha256(prefix + act.encode()).hexdigest()}\t{prefix.hex()}\t{json.dumps(act)}"]
            if given:
                lines.append(f"text\tPolicy words\tpolicy-1 version {given}\t{sha256(words.encode()).hexdigest()}\t-\t{json.dumps(words)}")
            with self.subTest(version=version, given=given):
                faults = check(lines)[0]
                self.assertEqual(len(faults), wanted, faults)
                self.assertTrue(all("policy-1, version 2, and the words of that law are not in this file" in fault for fault in faults))

    def test_a_file_that_holds_no_record_is_a_fault(self):
        """An empty file, a head line alone and a file without the organisation's own chain are each named."""
        lines, lists = record()
        self.assertIn("no line that says whose it is", " ".join(check([])[0]))
        for part in ([], lines[:1], lines[:2]):
            self.assertIn("does not hold the organisation's own chain", check(part)[0][-1])
        self.assertIn("it holds more than one", " ".join(check(lines + [HEAD])[0]))

    def test_a_chain_whose_first_entries_are_gone_is_named_without_any_list(self):
        """The first entry is taken out and the rest are numbered again. Each entry's own text still says its place."""
        lines, _ = record()
        cut = lines[:2] + [line.replace(f"entry\t{n}\t", f"entry\t{n - 1}\t") for n, line in zip((2, 3), lines[3:5])] + lines[5:]
        self.assertIn("given as entry 1, and its own text says 2", " ".join(check(cut)[0]))

    def test_a_record_read_before_the_list_accuses_nobody(self):
        """The list holds more entries because it was made later: a note says so. A list made first, or two files that do not say when, is a fault that says entries are missing."""
        lines, _ = record()
        for boundary, faulty, said in (("2027-01-12T14:05:00.000001Z", False, "That accuses nobody, and it proves nothing either"), ("2027-01-12T09:05:00.000001Z", True, "The list was made first"),
                                       ("later", True, "the two do not both say when")):
            faults, notes, summary, _ = check(lines, [("manifest.txt", public_list([f"chain {CODE} 5 s015r1:{'4' * 64}"], boundary))])
            with self.subTest(boundary=boundary):
                self.assertEqual(bool(faults), faulty)
                self.assertIn(said, " ".join(faults + notes))
                self.assertNotIn("was changed", " ".join(faults + notes))
                self.assertIn("0 of 1 chains were found", summary)

    def ends(self, text, *lists):
        # The check itself, as a trustee runs it: how it ends, and what it says.
        with tempfile.TemporaryDirectory() as folder:
            names = []
            for name, said in (("record.txt", text), *((f"list{n}.txt", said) for n, said in enumerate(lists))):
                names.append(Path(folder, name))
                names[-1].write_text(said, encoding="utf-8", newline="\n")
            done = subprocess.run([sys.executable, "-IB", check_record.__file__, *names], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout.replace(str(names[0].parent) + os.sep, "")

    def test_what_was_not_compared_is_never_a_pass(self):
        """A record made again from the start, with every link right, does not end as a pass where it was not compared: with no list, with a code that no list has, or where the file says that it was read before the list. Each chain is named. With its own list the record passes, and the rewritten one is wrong."""
        lines, ((_, own),) = record()
        whole = "\n".join(lines) + "\n"
        longer = own.replace("T10:", "T14:").replace(f"{CODE} 3", f"{CODE} 4")
        code, said = self.ends(whole, own)
        self.assertEqual(code, 0, said)
        circle = own.replace("chains 1", "chains 2") + f"chain {'c' * 32} 1 s015r1:{'1' * 64}\n"
        entry = '["s015r1","core_circlestateevent",{"payload_fingerprint":"%s","predecessor_l1_commitment":"none","sequence":1}]' % lines[-2].split("\t")[3]
        rewritten = whole.replace("text\tpost act", f"chain\tcore_circle\tthe circle\t%s\nentry\t1\ts015r1:{sha256(entry.encode()).hexdigest()}\t{entry}\ntext\tpost act", 1)
        for name, text, lists, wanted, words in (
                ("no list", whole, (), 3, "core_livingorganism reference: no public list was given"),
                ("read before the list, by its own word", whole, (longer,), 3, "core_livingorganism reference: list0.txt lists more entries than this file has"),
                ("a code that is not in the list", rewritten % ("d" * 32), (circle,), 3, f"core_circle the circle: its code {'d' * 32} is not in list0.txt"),
                ("its true code", rewritten % ("c" * 32), (circle,), 1, "entry 1 is not the one stamped in list0.txt"),
                ("one of two lists has it", whole, (longer, own), 0, "RESULT: no fault was found")):
            with self.subTest(name=name):
                code, said = self.ends(text, *lists)
                self.assertEqual(code, wanted, said)
                self.assertIn(words, said)
                if wanted:
                    self.assertNotIn("no fault was found", said)
                    self.assertRegex(said.splitlines()[-1], r"^RESULT: .*support@openintevia\.org.*LAPSES\.md")
                if wanted == 3:
                    self.assertIn("1 OF ", said)

    def test_a_list_that_names_a_chain_twice_or_miscounts_is_a_fault(self):
        """Two lines for one chain could show either of two histories. So with a line too many, a line out of shape, or no count."""
        lines, ((_, own),) = record()
        for listed, said in ((own.replace("chains 1", "chains 2") + f"chain {CODE} 2 s015r1:{'2' * 64}\n", "names a chain twice"),
                             (own + f"chain {'b' * 32} 2 s015r1:{'2' * 64}\n", "does not hold as many chains as it says"),
                             (own + "chain odd\n", "does not hold as many chains as it says"), (own.replace("chains 1\n", ""), "does not hold as many chains as it says")):
            with self.subTest(said=said):
                self.assertIn(f"manifest.txt cannot be relied on: it {said}", " ".join(check(lines, [("manifest.txt", listed)])[0]))

    def test_a_file_cut_short_is_told_in_a_sentence(self):
        """Cut anywhere, the file ends as wrong with words that a trustee can follow, and never with an error of the program."""
        lines, ((_, own),) = record()
        whole = "\n".join(lines) + "\n"
        for cut in range(1, len(whole), 97):
            code, said = self.ends(whole[:cut], own)
            self.assertEqual(code, 1, cut)
            check(whole[:cut].split("\n"), [("manifest.txt", own)])
        code, said = self.ends(whole[:-20], own)
        self.assertEqual(code, 1)
        self.assertIn("The file stops in the middle of its last line. It was cut short: ask for it again.", said)
        self.assertIn("this line is not whole", said)

    def test_every_read_is_bound_to_the_one_organisation(self):
        """Each statement that reads rows in record.sql names the one organisation asked for; the database proof is not here."""
        sql = "\n".join(line for line in (Path(__file__).parents[1] / "ops/stamp/record.sql").read_text(encoding="utf-8").splitlines() if not line.startswith("--"))
        reads = re.split(r";|\\gset|\\gexec", sql)[1:-2]
        self.assertGreater(len(reads), 10)
        owner, header, chains, *texts = reads
        self.assertIn("WHERE organism_id = :'org'", owner)
        self.assertIn(":'org'", header)
        self.assertEqual(chains.count(":lo"), 8)
        self.assertEqual(chains.count("WHERE %5$s"), 2)
        for statement in texts:
            self.assertRegex(statement, r"WHERE [abe]\.(living_)?organism_id = :lo\b")

    def test_the_predecessor_is_a_field_and_the_record_has_one_owner(self):
        """A matching value in another field is not a link. The file must identify one organisation."""
        lines, lists = record()
        first = lines[2].split("\t")[2]
        second = json.loads(lines[3].split("\t")[3])[-1]
        second["note"], second["predecessor_l1_commitment"] = first, None
        text = json.dumps(["s015r1", "core_livingorganismevent", second])
        bad = lines[:3] + [f"entry\t2\ts015r1:{sha256(text.encode()).hexdigest()}\t{text}"] + lines[5:]
        self.assertIn("does not follow", " ".join(check(bad)[0]))
        self.assertTrue(check([HEAD.replace("reference", "another")] + lines[1:], lists)[0])
        self.assertTrue(check(lines + lines[1:5], lists)[0])

    def test_a_later_entry_is_not_covered_by_an_earlier_head(self):
        """A stamped prefix alone leaves the chain incomplete. A second list can cover the tail."""
        lines, ((_, own),) = record()
        short = own.replace("3 " + lines[4].split("\t")[2], "2 " + lines[3].split("\t")[2])
        body = "\n".join(lines) + "\n"
        self.assertEqual(self.ends(body, short)[0], 3)
        self.assertEqual(self.ends(body, short, own)[0], 0)
        self.assertEqual(self.ends(body, own, short)[0], 0)

    def test_a_title_or_a_note_cannot_stand_in_for_a_missing_body(self):
        """Only the proper kind and reference of material satisfies a post act."""
        lines, lists = record()
        for kind in ("Policy words", "topic title", "other"):
            with self.subTest(kind=kind):
                self.assertTrue(check(lines[:-1] + [lines[-1].replace("post words", kind)], lists)[0])
        self.assertTrue(check(lines[:-1] + [lines[-1].replace("reference", "another")], lists)[0])
        self.assertTrue(check(lines + ["removed\tpost words\treference\t" + lines[-1].split("\t")[3]], lists)[0])

    def test_a_public_list_must_be_whole_before_a_comparison(self):
        """An excerpt or a damaged schema is not a public list."""
        lines, ((_, own),) = record()
        for bad in (own[own.index("chains "):], own.replace("schema ", "note "), own.rstrip(), own + "extra\n"):
            with self.subTest(size=len(bad)):
                self.assertTrue(check(lines, [("list", bad)])[0])

    def test_the_exported_field_boundaries_are_checked(self):
        """An intact post has the prescribed key size. Moving bytes out of the displayed words is not an export."""
        lines, lists = record()
        body = "\n".join(lines) + "\n"
        self.assertEqual(self.ends(body, lists[0][1])[0], 0)
        fields = lines[-1].split("\t")
        fields[4] += WORDS[:3].encode().hex()
        fields[5] = json.dumps(WORDS[3:])
        self.assertEqual(self.ends(body.replace(lines[-1], "\t".join(fields)), lists[0][1])[0], 1)

    def test_the_event_table_must_belong_to_the_chain(self):
        """A circle entry is not an organisation entry even if its link was compared."""
        for table, expected in (("core_livingorganismevent", 0), ("core_circlestateevent", 1)):
            text = json.dumps(["s015r1", table, {"sequence": 1, "predecessor_l1_commitment": None}])
            link = "s015r1:" + sha256(text.encode()).hexdigest()
            data = f"{HEAD}\nchain\tcore_livingorganism\treference\t{CODE}\nentry\t1\t{link}\t{text}\n"
            self.assertEqual(self.ends(data, public_list([f"chain {CODE} 1 {link}"]))[0], expected)
