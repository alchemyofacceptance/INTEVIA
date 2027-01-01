import re
from hashlib import sha256

from core import models
from core.founding import constitution_import


QUESTIONS = (
    ("members", "Are there voting members besides the trustees?",
     r"\b(?:members? (?:may|can|shall|entitled to|has (?:one|a)|have (?:one|a)) vot[e]|voting members?|members? (?:of the charity )?(?:are|is) entitled to vote|only (?:the )?trustees (?:may|can) vote)\b"),
    ("abstain", "May a trustee abstain?", r"\babstain\w*\b"),
    ("participates", "Does an abstention count as taking part?",
     r"\babst(?:ain\w*|ention\w*)\b[^.;\n]*(?:quorum|tak\w* part|participat\w*|present|count)|(?:quorum|participat\w*|present|count)[^.;\n]*\babst(?:ain|ention)"),
)
NEEDED = "Check voting membership and both answers about abstaining under Check how your organisation votes."
CHANGED = "The copy or the answers have changed. Read this page again before saving."
UNSUPPORTED = ("INTEVIA counts every abstention as taking part. Voting stays off. "
               "Check the clause or ask Support to help with this rule.")
CHOICES = {"YES": "Yes", "NO": "No", "SILENT": "It does not say"}


TIE_BLOCK = ("This clause gives someone a casting vote outside meetings. INTEVIA cannot count it in Discussion yet. "
             "Voting stays off. Ask Support to help with this rule.")
# Where a clause gives a casting vote and names no meeting, INTEVIA asks where it holds (direction 765, capture APK).
WHERE = {"MEETING": "At meetings only", "SILENT": "It does not say", "OUTSIDE": "Outside meetings too"}
TIE_FOLLOWS = "In Discussion nobody has a casting vote, so when the votes are equal the decision is not carried."
TIE_ASK = "Say where the casting vote holds under Check how your organisation votes."
TIE_UNSAID = "Say where the casting vote holds before saving. Nothing has changed."
TIE_OUTSIDE = ("You said that the casting vote holds outside meetings. INTEVIA cannot count a casting vote in Discussion yet. "
               "Voting stays off. Ask Support to help with this rule.")
_HOLDER = re.compile(r"\b(the [a-z][a-z -]{1,40}?)\s+(?:(?:shall|will|may|must)\s+)?(?:have|has|exercise)\b", re.IGNORECASE)


def _question(sentence, chair):
    # The question names whoever the clause names.
    found = _HOLDER.search(sentence)
    holder = " ".join(found[1].split()) if found else ""
    if chair or re.fullmatch(r"the chair(?:man|woman|person)?", holder, re.IGNORECASE):
        return "Where does the Chair’s casting vote hold?"
    if not holder:
        return "Where does this casting vote hold?"
    return f"Where does the casting vote of {holder[0].lower()}{holder[1:]} hold?"


_AT = r"(?:at|in) (?:a |the |board )?meetings?"
_AWAY = (r"(?:outside (?:of )?(?:a )?meetings?|in discussion|without a meeting|"
         r"(?:on |by )?written (?:resolutions?|decisions?)|in writing|by e-?mail|electronically)")
_PAIR = rf"(?:(?:{_AT}|at|in) (?:and|or) {_AWAY}|{_AWAY} (?:and|or) {_AT})"
_BOTH_PLACES = re.compile(rf"\b{_PAIR}\b", re.I)
_SCOPE_EDGE = re.compile(rf"^(?:{_PAIR}|{_AWAY}),?\s+|\s+(?:{_PAIR}|{_AWAY})[.!]?\s*$", re.I)
_TURNS = re.compile(r"\b(?:except|save|otherwise|other than|unless|apart from|excluding|not|never|cannot|without|no|but|even|including|any time)\b", re.I)
_MEETING_NOT_OUTSIDE = re.compile(rf"\b{_AT},? (?:but |and )?not {_AWAY}[.!]?\s*$", re.I)


def _review(ties):
    # Preserve one entry per rule, including the ones for which no answer is needed.
    return [[t["source"], "BLOCK" if t["blocked"] else "ASK" if t["asked"] else "CLEAR", t["words"]] for t in ties]


def casting(clauses, kept=None):
    from core import voting_rules
    from src.intevia.services import constitution_reader as reader
    held_answers = (kept or {}).get("casting")
    said = {(c.get("source"), c.get("words")): c.get("where") for c in
            (held_answers if isinstance(held_answers, list) else []) if isinstance(c, dict)}
    rows = []
    for clause in clauses:
        words = clause.words
        sentences = reader.casting_rules(words)
        if not sentences and voting_rules._CASTING.search(words):
            sentences = [words]
        for sentence in sentences:
            where = voting_rules.board_scope(clause.heading, sentence, words, clause.section)
            answer, why = reader.casting_vote(sentence) or ("", "")
            # BOTH is also the default for an unspecified place. Only explicit wording settles it.
            if _BOTH_PLACES.search(sentence):
                where = "OUTSIDE"
            # A place can obscure a denial in the general reader. Check the remaining words
            # for a complete denial without attributing it to votes at meetings.
            before = _SCOPE_EDGE.sub("", sentence)
            denied = before != sentence and (reader.casting_vote(before) or ("", ""))[0] == reader.NOBODY_CASTS
            if _MEETING_NOT_OUTSIDE.search(sentence):
                where = "MEETING"
            exclusion = reader.casting_meeting_scope(sentence)
            if exclusion:
                where = "OUTSIDE" if exclusion == "OUTSIDE" else "BOTH"
            elif (where == "MEETING" and not _MEETING_NOT_OUTSIDE.search(sentence) and _TURNS.search(sentence)
                  and not reader._CAST_DENIED.search(sentence)):
                # "It does not apply at meetings", "otherwise than at a meeting": a meeting is named, and the rule may hold away
                # from it. A tie in Discussion must not fail on a guess, so a person says where it holds.
                where = "BOTH"
            meeting = where == "MEETING"
            clear = not why and answer in (reader.CHAIR_CASTS, reader.WHO_CHAIRS_CASTS, reader.NOBODY_CASTS)
            somebody = not meeting and not denied and answer != reader.NOBODY_CASTS
            if exclusion:
                somebody, clear = True, False
            # The clause's own "outside a meeting" still stops. Words that name no place are asked about.
            asked = somebody and where != "OUTSIDE"
            outside_question = exclusion == "ASK_OUTSIDE"
            options = {"SILENT": "It does not say", "OUTSIDE": "It gives one outside meetings"} if outside_question else WHERE
            held = said.get((clause.pk, sentence)) if asked else None
            if held not in options:
                held = None
            question = ("What does the clause say about a casting vote outside meetings?" if outside_question else
                        _question(sentence, clear and answer.startswith(reader.CHAIR_CASTS))) if asked else ""
            rows.append(dict(number=clause.number, source=clause.pk, words=sentence, meeting=meeting,
                             answer=answer if clear else "", blocked=somebody and not asked, asked=asked,
                             key=f"where_{len(rows)}", options=list(options.items()), where=held, said=options.get(held),
                             outside_question=outside_question, question=question))
    return rows


def latest(lo):
    return models.VotingRuleCheck.objects.filter(
        living_organism=lo, body="BOARD", line="essentials").order_by("-pk").first()


def answers(lo, copy=None):
    if not lo or not (copy := copy or constitution_import.approved(lo)):
        return {}
    row = latest(lo)
    return row.rule if row and row.rule.get("copy") == copy.pk else {}


def reason(rule):
    if not rule:
        return NEEDED
    held = rule.get("casting")
    if "casting" in rule and (not isinstance(held, list) or any(not isinstance(one, dict) for one in held)):
        return TIE_ASK
    if any(one.get("where") == "OUTSIDE" for one in held or []):
        return TIE_OUTSIDE
    if rule.get("casting_block"):
        return TIE_ASK if held is None else TIE_BLOCK
    if any(one.get("where") not in ("MEETING", "SILENT") for one in held or []):
        return TIE_ASK
    if rule["abstain"] == "SILENT":
        return "Voting stays off until you say whether to offer Abstain. Check the wording or ask Support."
    if rule["abstain"] == "YES" and rule["participates"] != "YES":
        return UNSUPPORTED
    return ""


def problem(lo):
    copy = constitution_import.approved(lo)
    if copy and models.Circle.objects.filter(parent_organism=lo, kind="GOVERNANCE").exists():
        return panel(lo, copy)["problem"]
    return ""


def panel(lo, copy=None):
    copy = copy or constitution_import.approved(lo)
    if not copy:
        return None
    row = latest(lo)
    kept = row.rule if row and row.rule.get("copy") == copy.pk else {}
    clauses = list(copy.clauses.filter(left_out_note="").order_by("position"))
    questions = []
    for key, title, pattern in QUESTIONS:
        options = [(k, v) for k, v in CHOICES.items() if key != "members" or k != "SILENT"]
        found = [c for c in clauses if re.search(pattern, c.words, re.I)]
        questions.append(dict(key=key, title=title, options=options, found=found,
                              answer=CHOICES.get(kept.get(key))))
    source = [(c.pk, c.number, c.heading, c.section, c.words) for c in clauses]
    mark = sha256(repr((copy.pk, source, row and row.pk)).encode()).hexdigest()
    ties = casting(clauses, kept)
    unsaid = any(t["asked"] and not t["where"] for t in ties)
    stale = kept.get("casting_review", []) != _review(ties)
    if any(t["blocked"] for t in ties):
        problem = TIE_BLOCK
    elif kept and unsaid:
        problem = TIE_ASK
    else:
        problem = NEEDED if stale else reason(kept)
    from src.intevia.services import person_names
    return dict(copy=copy.pk, mark=mark, by=person_names.shown(row.checked_by) if kept and row.checked_by_id else "",
                at=row.checked_at if kept else None, questions=questions, saved=bool(kept) and not unsaid and not stale,
                ties=ties, asked=[t for t in ties if t["asked"]], follows=TIE_FOLLOWS, problem=problem)


def save(lo, person, panel, sent):
    from core import voting_rules
    if not panel or sent.get("mark") != panel["mark"]:
        raise ValueError(CHANGED)
    rule = {"copy": panel["copy"], "sources": {}}
    rule["sources"]["casting"] = [t["source"] for t in panel["ties"]]
    rule["casting_review"] = _review(panel["ties"])
    rule["casting"] = []
    for tie in panel["asked"]:
        if sent.get(tie["key"]) not in dict(tie["options"]):
            raise ValueError(TIE_UNSAID)
        rule["casting"].append(dict(source=tie["source"], number=tie["number"], words=tie["words"], where=sent[tie["key"]]))
    if any(t["blocked"] for t in panel["ties"]) or any(one["where"] == "OUTSIDE" for one in rule["casting"]):
        rule["casting_block"] = True
    for item in panel["questions"]:
        key = item["key"]
        if sent.get(key) not in dict(item["options"]):
            raise ValueError("Answer all three questions before saving. Nothing has changed.")
        rule[key] = sent[key]
        rule["sources"][key] = [c.pk for c in item["found"]]
    return voting_rules._write_check(lo, body="BOARD", line="essentials", rule=rule, checked_by=person)


def settings(lo):
    rule = answers(lo)
    if not rule or reason(rule):
        return {}
    return {"abstention": rule["abstain"] == "YES"}
