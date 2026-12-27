"""Checks an organisation's own INTEVIA record on your own computer. Python 3 alone: python check_record.py record.txt [manifest.txt ...]

It ends in one of three ways: 0, every supplied chain matched through its final entry in a supplied list; 3, nothing wrong was
found, but some of it was not compared, and it says what; 1, something is wrong."""
from datetime import datetime
from hashlib import sha256
import json
import re
import sys


# The kinds of entry whose text record.sql always writes out: laws adopted, votes, boards, topics, posts and edits.
WRITTEN_OUT = {"ADOPT_LAW": "law act", "RECORD_CQ": "vote act", "RECORD_DISCUSSION": "board act",
               "RECORD_DISCUSSION_POST": "post act"}


# The eight pairs exported by record.sql. The table is part of the entry itself.
EVENT_TABLE = {
    "core_livingorganism": "core_livingorganismevent",
    "core_circle": "core_circlestateevent",
    "core_organismmembership": "core_organismmembershiptransition",
    "core_contextualroleassignment": "core_contextualroleassignmentstateevent",
    "core_membershipcondition": "core_membershipconditionstateevent",
    "core_essentialcoveragecase": "core_coverageassessment",
    "core_restrictedcontinuitycase": "core_restrictedcontinuityevent",
    "core_applicationlineage": "core_applicationlineageevent",
}


def _said(text, chain=None):
    # What an entry or an act holds, as its own JSON. An entry stands last in a list, after its table's name.
    try:
        said = json.loads(text.removeprefix("INTEVIA:DISC1:1:"))
    except (ValueError, RecursionError):
        return {}
    if chain is not None:
        if (not isinstance(said, list) or len(said) != 3 or chain not in EVENT_TABLE
                or said[:2] != ["s015r1", EVENT_TABLE[chain]]):
            return None
        said = said[-1]
    return said if isinstance(said, dict) else {}


def _moment(text):
    # "2027-01-12T14:05:11.123456Z" as itself, or None. Two of them compare as text.
    try:
        moment = datetime.strptime(text or "", "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return None
    return text if moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ") == text else None


def _listed(listed):
    # The chains of a public list, and what is wrong with the list itself. A chain named twice could show either of two histories.
    lines = [line.split(" ") for line in listed.splitlines()]
    rows = [line for line in lines if line[0] == "chain"]
    good = [line for line in rows if len(line) == 4 and re.fullmatch("[0-9]{1,19}", line[2])]
    said, codes, wrong = [line[1:] for line in lines if line[0] == "chains"], [line[1] for line in good], []
    if len(set(codes)) != len(codes):
        wrong.append("it names a chain twice, so it can show two different histories")
    if len(good) != len(rows) or said != [[str(len(rows))]]:
        wrong.append("it does not hold as many chains as it says")
    header = listed.split("\n")[:6]
    boundary = _moment(header[2][9:]) if len(header) == 6 else None
    if not (boundary and header[:3] == ["intevia-stamp 1", "period " + boundary[:13] + ":00:00Z", "boundary " + boundary]
            and re.fullmatch(r"previous (opening|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z [0-9a-f]{64})", header[3])
            and (header[3] == "previous opening" or
                 (_moment(header[3][9:28] + ".000000Z") and header[3][9:29] < header[1][7:]))
            and re.fullmatch(r"schema [0-9a-f]{64}", header[4]) and header[5] == f"chains {len(rows)}"
            and listed.isascii() and listed.endswith("\n") and listed.count("\n") == 6 + len(rows)
            and codes == sorted(codes) and all(re.fullmatch(r"chain [0-9a-f]{32} (0 none|[1-9][0-9]{0,18} s015r1:[0-9a-f]{64})", row)
                                              for row in listed.split("\n")[6:-1])):
        wrong.append("it is not a complete stamp list in the public format")
    return {code: (int(n), head) for _, code, n, head in good}, wrong


def _whole(part):
    # False for a line that was cut short, or changed out of shape.
    try:
        if part[0] == "entry":
            int(part[1])
        elif part[0] == "text" and len(part) == 6:
            # Each kind has a fixed field boundary. Only older post bodies can lack a key.
            if part[1] == "law act":
                if part[4] != b"INTEVIA:S015:COMMAND_INTAKE:v1\x00".hex():
                    return False
            elif part[1] == "topic title" or (part[1] == "post words" and part[4] != "-"):
                if not re.fullmatch("[0-9a-f]{64}", part[4]):
                    return False
            elif part[4] != "-":
                return False
            value = json.loads(part[5])
            if not isinstance(value, str):
                return False
            value.encode()
            return True
    except (ValueError, IndexError, RecursionError):
        return False
    return True


def check(lines, lists=()):
    # Gives the faults, the notes, what was read, and the chains that were not compared with any public list.
    faults, notes, chains, entries, texts, removed = [], [], [], [], [], []
    compared, reasons = set(), {}
    heads_seen, read_at, owner, laws = 0, None, None, set()
    for number, line in enumerate(lines, 1):
        part = line.rstrip("\r\n").split("\t", 3 if line.startswith("entry") else -1)
        if not _whole(part):
            faults.append(f"Line {number}: this line is not whole. The file was cut short, or changed. Ask for it again, and compare the two.")
        elif part[0] == "chain" and len(part) == 4:
            chains.append({"name": part[1] + " " + part[2], "code": part[3], "links": []})
        elif part[0] == "entry" and len(part) == 4 and chains:
            links, position, link, text = chains[-1]["links"], int(part[1]), part[2], part[3]
            if position != len(links) + 1:
                faults.append(f"Line {number}: entry {position} is out of order, or an entry before it is missing.")
            event = _said(text, chains[-1]["name"].split(" ", 1)[0])
            if event is None:
                faults.append(f"Line {number}: entry {position} does not name the event table of this chain.")
                event = {}
            place = event.get("sequence")
            if type(place) is not int or place != position:
                faults.append(f"Line {number}: this entry is given as entry {position}, and its own text says {place or 'nothing of its place'}. "
                              "Entries before it are missing, or it was moved.")
            if "s015r1:" + sha256(text.encode()).hexdigest() != link:
                faults.append(f"Line {number}: entry {position} has been changed. Its text no longer gives its link.")
            predecessor = event.get("predecessor_l1_commitment")
            if (links and predecessor != links[-1]) or (not links and predecessor not in (None, "none")):
                faults.append(f"Line {number}: entry {position} does not follow the entry before it.")
            links.append(link)
            entries.append((number, position, event))
        elif part[0] == "text" and len(part) == 6:
            if part[1] == "Policy words":
                if part[2] in laws:
                    faults.append(f"Line {number}: the same version of a law is given twice.")
                laws.add(part[2])
            texts.append([number, part[1], part[3], b"" if part[4] == "-" else bytes.fromhex(part[4]), json.loads(part[5]), part[2]])
        elif part[0] == "removed" and len(part) == 4:
            removed.append((number, part[1], part[3], part[2]))
        elif part[0] == "record" and len(part) == 4:
            heads_seen, read_at, owner = heads_seen + 1, _moment(part[3]), part[2]
            if number != 1 or not owner or part[1] != "1" or not read_at:
                faults.append(f"Line {number}: the record header is incomplete, unsupported or in the wrong place.")
        else:
            faults.append(f"Line {number}: not a line of a record.")
    if heads_seen != 1:
        faults.append("This file is not one organisation's record: " + ("it has no line that says whose it is." if not heads_seen else "it holds more than one."))
    own = [chain for chain in chains if chain["name"].startswith("core_livingorganism ")]
    if not own or not own[0]["links"]:
        faults.append("This file does not hold the organisation's own chain. Nothing in it shows what the organisation decided.")
    elif not owner or len(own) != 1 or own[0]["name"] != "core_livingorganism " + owner:
        faults.append("This file must have one organisation chain matching its header.")
    if len({c["code"] for c in chains}) != len(chains) or len({c["name"] for c in chains}) != len(chains):
        faults.append("This record repeats a chain or a chain code.")

    # Follow fields, not occurrences in prose. Post versions use the act reference. A title uses the thread.
    acts, required, untold = {}, [], 0
    for number, position, event in entries:
        fingerprint = event.get("payload_fingerprint")
        kind = WRITTEN_OUT.get(event.get("action")) if isinstance(event.get("action"), str) else None
        if isinstance(fingerprint, str):
            ref = event.get("event_uuid")
            acts.setdefault(fingerprint, set()).add((kind, ref if isinstance(ref, str) else None))
        if kind:
            required.append((number, position, kind, fingerprint))
        elif fingerprint:
            untold += 1
    given, wanted, supplied = set(), {}, set()
    for number, kind, fingerprint, prefix, words, ref in texts:
        if sha256(prefix + words.encode()).hexdigest() != fingerprint:
            faults.append(f"Line {number}: the words of this {kind} have been changed. They no longer give their fingerprint.")
        if kind == "Policy words":
            notes.append(f"Line {number}: these Policy words are checked against the file's fingerprint alone. Compare your own copy.")
            continue
        if kind in ("post words", "topic title"):
            continue
        if kind not in WRITTEN_OUT.values() or not any(k == kind and r in (None, ref) for k, r in acts.get(fingerprint, ())):
            faults.append(f"Line {number}: this {kind} is tied to no entry by its kind, reference and fingerprint.")
            continue
        if (kind, fingerprint) in given:
            faults.append(f"Line {number}: this act is given twice.")
        given.add((kind, fingerprint))
        act = _said(words)
        if kind == "post act":
            for field, label, reference in (("body_fingerprint", "post words", ref), ("title_fingerprint", "topic title", act.get("thread", ref))):
                if field in act and act[field] is not None:
                    wanted[(label, str(reference), str(act[field]))] = number
        elif kind == "law act":
            command = act.get("command")
            if isinstance(command, dict) and type(command.get("version")) is int and f"{command.get('resource')} version {command['version']}" not in laws:
                faults.append(f"Line {number}: this law act names {command.get('resource')}, version {command['version']}, and the words of that law are not in this file.")
        elif kind == "vote act" and act.get("operation") == "IMPLEMENT":
            facts = act.get("facts")
            plan = facts.get("domain_plan") if isinstance(facts, dict) else None
            if isinstance(plan, dict) and (plan.get("domain") == "PUBLISH_AND_ADOPT_POLICY"
                                          or (plan.get("domain") == "LAW" and plan.get("kind") == "ADOPT")):
                if not any(label.endswith(" adopted by " + ref) for label in laws):
                    faults.append(f"Line {number}: this vote adopted a law whose words are missing from the file.")
    for number, position, kind, fingerprint in required:
        if not isinstance(fingerprint, str) or (kind, fingerprint) not in given:
            faults.append(f"Line {number}: entry {position} records words, and its text is not in this file.")
    for number, kind, fingerprint, _, _, ref in texts:
        if kind in ("post words", "topic title"):
            item = kind, ref, fingerprint
            if item not in wanted or item in supplied:
                faults.append(f"Line {number}: this {kind} is tied to no entry or repeats a line.")
            supplied.add(item)
    for number, kind, fingerprint, ref in removed:
        item = kind, ref, fingerprint
        if item not in wanted or item in supplied:
            faults.append(f"Line {number}: no act in the record holds that fingerprint for a missing {kind}, or it is repeated.")
        else:
            notes.append(f"Line {number}: {kind}, removed. The fingerprint is still in the record. The file reports removal. It cannot establish why the words are absent.")
        supplied.add(item)
    for item, number in wanted.items():
        if item not in supplied:
            what = "words" if item[0] == "post words" else "title"
            faults.append(f"Line {number}: this post act names {what} that are not in this file, and does not say that they were removed.")
    if untold:
        notes.append(f"{untold} of {len(entries)} entries are of a kind whose text is not written out here. Their links were checked, and what they record cannot be read from this file.")
    said = f"{len(chains)} chains, {len(entries)} entries, {len(texts)} texts read."
    for name, listed in lists:
        heads, wrong = _listed(listed)
        faults += [f"{name} cannot be relied on: {why}." for why in wrong]
        listed_at = _moment(next((line[9:] for line in listed.splitlines() if line.startswith("boundary ")), None))
        found = later = newer = 0
        for place, chain in enumerate(chains):
            n, links = heads.get(chain["code"], (0, ""))[0], chain["links"]
            if n > len(links):
                if read_at and listed_at and read_at < listed_at:
                    later += 1  # it may only have grown since, and nothing here can show that
                    reasons[place] = f"{name} lists more entries than this file has"
                else:
                    faults.append(f"{chain['name']}: this file holds {len(links)} entries, and {name} lists {n}. " + (
                        "The list was made first, so entries are missing from this file." if read_at and listed_at
                        else "Entries are missing from this file, or the file was read before the list was made: the two do not both say when."))
            elif n == 0 and chain["code"] in heads:
                notes.append(f"{chain['name']}: it had no entry yet in {name}.")
                reasons[place] = f"it had no entry yet in {name}"
            elif n and len(links) >= n and links[n - 1] == heads[chain["code"]][1]:
                found += 1
                newer += len(links) - n
                if n == len(links):
                    compared.add(place)
                else:
                    reasons[place] = f"only the first {n} of {len(links)} entries were compared with {name}"
            elif n or chain["name"].startswith("core_livingorganism "):
                faults.append(f"{chain['name']}: " + (f"entry {n} is not the one stamped in {name}. Check whether the record or the copy of the list differs."
                                                 if n else f"the organisation's own chain is not in {name}."))
            else:
                notes.append(f"{chain['name']}: not in {name}. It began after that list, or it is not the chain that was stamped.")
                reasons[place] = f"its code {chain['code']} is not in {name}"
        if later:
            notes.append(f"This file says that it was read at {read_at}, before {name} was made at {listed_at}. {later} of its chains have more entries "
                         "in that list, and were not compared with it. That accuses nobody, and it proves nothing either: the time is the file's own word. "
                         "Take the last list made before the record was read, or ask for the record again.")
        if newer:
            notes.append(f"{newer} entries came after {name} was made, by this file, and that list does not cover them. Compare again with a later list.")
        here = {chain["code"] for chain in chains}
        missing = sorted(code for code in heads if code not in here)
        if missing:
            notes.append(f"{len(missing)} of the {len(heads)} chains in {name} are not in this file. The list covers every organisation and "
                         "gives no names, so nobody can tell from it alone whose they are. If you know a code that should be yours, look for it.")
        said += f" {found} of {len(chains)} chains were found in {name} with their stamped entry."
    alone = [f"{chain['name']}: {reasons.get(place, 'it does not agree with the list' if lists else 'no public list was given')}."
             for place, chain in enumerate(chains) if place not in compared]
    return faults, notes, said, alone


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    files = []
    for name in sys.argv[1:]:
        try:
            with open(name, encoding="utf-8", newline="") as source:
                files.append((name, source.read()))
        except (OSError, UnicodeError):
            raise SystemExit("The check could not read a file as UTF-8. Check the copies and paths. No conclusion about the record.") from None
    record, *lists = files
    faults, notes, summary, alone = check(re.findall(r"[^\n]*\n|[^\n]+", record[1]), lists)
    if record[1] and not record[1].endswith("\n"):
        faults.insert(0, "The file stops in the middle of its last line. It was cut short: ask for it again.")
    print("\n".join([summary] + notes))
    ask = ("Ask INTEVIA Support, support@openintevia.org, and send these last lines, not the file: it holds people's words. "
           "LAPSES.md, beside the public lists, says what INTEVIA knows of each hour that went wrong.")
    left = "A whole chain left out of the file does not show here: compare the number of chains with the number INTEVIA gives you."
    if faults:
        print("\nWhat is wrong:\n" + "\n".join("  " + fault for fault in faults))
        print(f"RESULT: SOMETHING IS WRONG. {len(faults)} {'fault' if len(faults) == 1 else 'faults'}. Check the record and the list before relying on either. Keep it as it is. {ask}")
        raise SystemExit(1)
    if alone:
        print("\nWhat was not compared with a public list:\n" + "\n".join("  " + chain for chain in alone))
        print(f"RESULT: NOTHING WRONG WAS FOUND, BUT {len(alone)} OF {summary.split(' ')[0]} CHAINS WERE NOT COMPARED IN FULL. A match at an earlier entry does not cover later entries. "
              "Where no position matched, the entire chain remains unchecked against a list. Try a later list and a record read after it. "
              f"If a chain still cannot be compared: {ask} {left}")
        raise SystemExit(3)
    print("RESULT: no fault was found. Each supplied chain matches through its last entry in at least one supplied list. "
          f"Check the receipts separately and read the notes above. {left}")


if __name__ == "__main__":
    main()
