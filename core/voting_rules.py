"""How an organisation votes: what its constitution says, in the words main's own voting settings hold.

Main holds the settings (migration 0074): how many must take part (CQPT), what counts as carried (CQT), what it
is counted from (BASE) and whether a person may abstain (ABSTENTION). A provision ties a setting to the clause it
comes from, for one body. This module reads the founder's answers about the constitution into those settings and
says each in plain words. It records nothing itself: cq.change_settings does, by main's own rules.
"""
import json
import re
from hashlib import sha256
from math import gcd

from django.db import connection

from core import essential_answers, models, one_press
from core.founding import answers, constitution_import, constitution_words
from src.intevia.services import constitution_reader as reader, library_laws
from src.intevia.services.charter_entry import CHARTERS

USUAL = "INTEVIA's usual rule"
LABELS = (("take_part", "How many must take part"), ("carried", "What counts as carried"),
          ("base", "What it is counted from"), ("abstain", "May a person abstain"))
BODIES = {"BOARD": "Your Board", "MEMBERS": "Your members"}
USUAL_VALUES = {"quorum_form": "MAJORITY", "quorum_value": None, "threshold": "MAJORITY", "numerator": None,
                "denominator": None, "threshold_base": "VOTES_CAST", "abstention": False}
SHARES = {"2/3": (2, 3), "3/4": (3, 4), "3/5": (3, 5)}
FRACTION_WORDS = {(2, 3): "two thirds", (3, 4): "three quarters", (3, 5): "three fifths"}
BASE_WORDS = {"VOTES_CAST": "The votes cast", "PARTICIPANTS": "Everyone who takes part, abstentions included",
              "ELIGIBLE": "Everyone who may vote"}
# What main cannot hold is said, never changed to something near (direction 141).
GAP_PART = ("It says whichever is greater, and INTEVIA could read only one of the two. "
            "Nothing is counted by one part alone.")
# A number or a share, whichever is greater (direction 172). Main holds the share as its own provision of the
# same clause (migration 0219), and never chooses how it is rounded.
ASK_ROUNDING = ("Your constitution does not say how the share is rounded to a whole person. INTEVIA does not choose "
                "for you. Say how it is rounded, and INTEVIA will count by it.")
ASK_ROUNDING_HALF = ("“Nearest” can fall exactly between two whole people with this share. INTEVIA does not choose "
                     "which way a half goes. Say whether it is rounded up or down.")
# Why "nearest" is not offered (finding 75). Main holds a percentage out of 100, and takes "nearest" for no even number.
NO_NEAREST_HALF = "“Nearest” is not offered, because this share can fall on exactly half a person."
NO_NEAREST_PERCENT = "“Nearest” is not offered, because INTEVIA cannot count by it for this percentage."
ASK_ROUNDING_PERCENT = ("INTEVIA cannot count “nearest” for this percentage, and does not choose for you. "
                        "Say whether it is rounded up or down.")
SHARE_KEYS = ("quorum_share_numerator", "quorum_share_denominator", "quorum_share_rounding")
ROUNDINGS = {"UP": "rounded up", "DOWN": "rounded down", "NEAREST": "to the nearest whole person"}
SHARE_WORDS = {(1, 3): "one third", (1, 2): "one half", (1, 4): "one quarter", (1, 5): "one fifth", (2, 3): "two thirds",
               (1, 10): "one tenth"}
_GREATER = re.compile(r"whichever is (?:the )?(?:greater|larger|higher|more)", re.IGNORECASE)
GAP_THIRD_MEMBERS = ("INTEVIA does not count by this for your members. It holds one third as 33%, which is one third "
                     "only for fewer than 100 people, and a membership can pass 100.")
NO_MEETING_VOTE = "INTEVIA cannot hold a vote at a meeting yet."
MEETING_VOTE = ("At a Board meeting, INTEVIA can hold a vote on an ordinary Suggestion. "
                "It cannot yet hold one on a Policy, a seat, an office or a payment.")


def meetings_open():
    from django.conf import settings
    return bool(getattr(settings, "INTEVIA_BOARD_MEETINGS", False))


def meeting_vote_words():
    return MEETING_VOTE if meetings_open() else NO_MEETING_VOTE

LASTS = "How long a vote lasts"
USUAL_VOTE_DAYS = 7
THIRD = "One third, counted up to a whole person. INTEVIA holds it as 33%, which gives the same number for fewer than 100 people."
NEEDS_RECORD = ("Voting is not switched on. Your constitution's words are not on INTEVIA's record yet, so its voting "
                "rules cannot name their clauses. Record your constitution first, from Home. Or open How your "
                "organisation votes, under Organisation settings, to record the rules by hand.")
GAP_SMALL = "INTEVIA asks for at least three people, or at least 51%, to take part."
GAP_UNREAD = "INTEVIA could not read a number or a share in it."
GAP_WHOLE = "INTEVIA could not read the whole of this rule. It does not follow a part of one."
GAP_KIND = "It is for one kind of decision. INTEVIA holds one rule for every decision a body makes."
GAP_SEVERAL = "Your constitution gives more than one. INTEVIA holds one for each body."
GAP_BASE = ("INTEVIA could not read what this is counted from. It does not count by the share alone, "
            "which would be a different rule.")
BASE_NOT_SAID = "Clause {clause} does not say what it is counted from. INTEVIA's usual rule"
# "of the trustees present", "of those attending": a base is named. Where INTEVIA reads neither everyone who may
# vote nor the votes cast in it, that is a gap and never a guess (direction 166).
_NAMED = re.compile(r"\bof\s+(?:all\s+)?(?:of\s+)?(?:the|those)\b|\bpresent\b|\battending\b", re.IGNORECASE)
_MEMBERS = re.compile(r"general meeting|annual general|\bagm\b|members[’']? meeting|meeting of (?:the )?members", re.IGNORECASE)
_SPECIAL = re.compile(r"amend|alter|dissol|wind(?:ing)?[- ]up|remov|expel|merg", re.IGNORECASE)
# Two kinds of vote (his ruling WK): a vote in Discussion follows the rule for decisions outside a meeting; the
# meeting's rule is kept for votes at a meeting. Both are read and shown.
_OUTSIDE = re.compile(r"in writing|written resolution|electronic|by e-?mail|without a meeting|outside (?:of )?a meeting", re.IGNORECASE)
_ALL = re.compile(r"of all (?:of )?the|of the (?:charity )?(?:trustees|directors|members)\b(?! (?:present|voting))|entitled to vote|eligible", re.IGNORECASE)
_CAST = re.compile(r"votes cast|those voting|present and voting|who vote|(?:trustees|directors|members) voting", re.IGNORECASE)
WHERE = {"OUTSIDE": "for decisions outside a meeting", "MEETING": "at a meeting"}
BOARD_WHERE = {"OUTSIDE": "for votes in Discussion", "MEETING": "for meetings only",
               "BOTH": "for votes in Discussion and at meetings"}
_BOARD_OUTSIDE = re.compile(_OUTSIDE.pattern + r"|\bin Discussion\b|\boutside meetings?\b|\bwritten decisions?\b",
                            re.IGNORECASE)
_MEETING_SCOPE = re.compile(r"\bmeetings?\b|\bpresent in person\b|\bin person or by proxy\b", re.IGNORECASE)
_BOTH_SCOPE = re.compile(r"\b(?:at|in) (?:and|or) outside (?:a )?meetings?\b", re.IGNORECASE)
_GENERAL_SCOPE = re.compile(r"\b(?:all|every) (?:of the )?(?:trustees?[’']? |Board )?decisions?\b",
                            re.IGNORECASE)
_MEETING_ONLY_CONTEXT = re.compile(
    r"\b(?:only|solely) (?:at|in) (?:a |the |board )?meetings?\b|"
    r"\b(?:no decisions? (?:may|shall|can) be (?:made|taken)|decisions? (?:must|may|shall|can) not be (?:made|taken)"
    r"|trustees (?:must|may|shall|can) not decide) (?:outside (?:of )?|without )(?:a )?meetings?\b", re.IGNORECASE)
_EXPLICIT_OUTSIDE = re.compile(r"\bin Discussion\b|\bwithout a meeting\b|\boutside (?:of )?(?:a )?meetings?\b",
                               re.IGNORECASE)
_DECISION_OUTSIDE = re.compile(r"\b(?:written (?:resolutions?|decisions?)|(?:decisions?|resolutions?) "
                               r"(?:(?:made|taken) )?(?:in writing|electronically|by e-?mail))\b", re.IGNORECASE)
_JOINED_SCOPE = re.compile(r"\bmeetings? (?:and|or) (?:decisions? (?:in writing|electronically)|written resolutions?"
                           r"|written decisions?|electronic decisions?)\b", re.IGNORECASE)


# A list that names a meeting beside another way of deciding, in either order: "at a meeting, in writing or by e-mail".
_NEXT = r"(?:\s*,\s*(?:(?:or|and)\s+)?|\s+(?:or|and)\s+)(?:(?:made|taken|passed)\s+)?"
_OTHER_WAY = (r"(?:by (?:a |an )?)?(?:in writing|written (?:resolutions?|decisions?)|electronically|electronic (?:means|vote|decisions?)"
              r"|e-?mail|without a meeting|outside (?:of )?(?:a )?meetings?|in Discussion)")
_A_MEETING = r"meetings?(?: of (?:the )?(?:charity )?(?:trustees|directors|board))?"
_LISTED_SCOPE = re.compile(
    rf"\b{_A_MEETING}{_NEXT}{_OTHER_WAY}\b|\b{_OTHER_WAY}{_NEXT}(?:at |in )(?:a |the |any )?{_A_MEETING}\b"
    rf"|\b{_A_MEETING},? (?:or|and) (?:otherwise|elsewhere)\b|\bwhether or not (?:(?:made |taken )?(?:at|in) )?(?:a |the |any )?meeting"
    rf"|\bwhether (?:(?:made|taken) )?(?:at|in) (?:a |the |any )?{_A_MEETING} or not\b"
    r"|\bwith or without (?:a )?meeting", re.IGNORECASE)
# A heading for both subjects limits neither. "Decisions at Board meetings" is still a heading for meetings.
_BOTH_HEADING = re.compile(r"\bmeetings? (?:and|or) (?:other )?decisions?\b(?! (?:at|in)\b)|\bdecisions? and (?:(?:board|trustees?'?) )?meetings?\b",
                           re.IGNORECASE)
# What another sentence of the clause must say before it limits this rule: that the trustees decide, or have a quorum, only
# at a meeting. A sentence about one matter, such as removing a trustee only at a meeting, limits nothing else.
_BOARD_ACT = r"(?:act|decide|vote|(?:make|take) (?:a |any |their )?decisions?)"
_CLAUSE_LIMIT = re.compile(
    rf"\b(?:trustees|directors|board) (?:(?:shall|must) (?:only )?{_BOARD_ACT}(?: only| solely)?"
    rf"|(?:may|can) (?:(?:only|solely) {_BOARD_ACT}|{_BOARD_ACT} (?:only|solely)"
    rf"|{_BOARD_ACT}(?= (?:at|in) (?:a |the |board )?meetings? only\s*(?:[.;:]|$))))"
    r" (?:at|in) (?:a |the |board )?meetings?\b"
    r"|\b(?:decisions?|business)(?: of the (?:trustees|directors|board))? (?:may|can|shall|must|is|are) (?:only )?(?:to )?(?:be )?(?:made|taken|done|transacted)"
    r" (?:only |solely )(?:at|in) (?:a |the |board )?meetings?\b"
    r"|\b(?:decisions?|business)(?: of the (?:trustees|directors|board))? (?:may|can|shall|must) only be (?:made|taken|done|transacted) (?:at|in) (?:a |the |board )?meetings?\b"
    r"|\b(?:no decisions? (?:may|shall|can) be (?:made|taken)|decisions? (?:must|may|shall|can) not be (?:made|taken)"
    r"|trustees (?:must|may|shall|can) not decide) (?:outside (?:of )?|without )(?:a )?meetings?\b", re.IGNORECASE)
_MEETING_QUORUM = re.compile(r"\b(?:at|by) (?:a|any) (?:\w+ )?meeting(?: of [^.;]{1,50})? unless (?:there is )?(?:a|the) quorum\b", re.IGNORECASE)


def board_scope(heading, sentence, context="", part=""):
    """Read the scope of the rule itself before falling back to its heading, and then to the heading of its part."""
    for at, words in enumerate((sentence, heading, part)):
        outside = bool(_BOARD_OUTSIDE.search(words))
        meeting = bool(_MEETING_SCOPE.search(_BOARD_OUTSIDE.sub("", words)))
        if (_BOTH_SCOPE.search(words) or re.search(_BOARD_SCOPE_PAIR, words, re.IGNORECASE) or _JOINED_SCOPE.search(words)
                or _LISTED_SCOPE.search(words) or at and _BOTH_HEADING.search(words)):
            return "BOTH"
        if _MEETING_ONLY_CONTEXT.search(words):
            return "MEETING"
        if outside and meeting and _EXPLICIT_OUTSIDE.search(words):
            return "BOTH"
        # Writing or electronics can be the way people answer *at* a meeting.
        # They are not evidence of a second kind of vote in the same sentence.
        if meeting:
            return "MEETING"
        if outside:
            if at == 0 and _MEETING_SCOPE.search(f"{heading} {part}") and not (
                    _EXPLICIT_OUTSIDE.search(words) or _DECISION_OUTSIDE.search(words)):
                # A method of answering under a meeting heading does not itself name an outside decision.
                continue
            return "OUTSIDE"
        if _CLAUSE_LIMIT.search(context) or at == 0 and re.search(r"\bquorum\b", words, re.IGNORECASE) and _MEETING_QUORUM.search(context):
            return "MEETING"
        if _GENERAL_SCOPE.search(words):
            return "BOTH"
    return "BOTH"  # A general rule for trustees' decisions is not limited to a meeting.


def board_clause_applies(clause, line, corrected=None, *, said=False):
    """A person may cite a clause for Discussion, but not one that only sets meeting numbers.

    With ``said``, only where a sentence itself names decisions in Discussion, or every decision."""
    text = corrected if corrected is not None else clause_words(clause)
    heading, part = clause.heading, getattr(clause, "section", "")
    sentences = re.split(r"(?<=[.;:])\s+|\n+", text)
    pattern = r"\bquorum\b|\btake part\b|\bparticipat" if line == "take_part" else (
        r"majorit|\bvotes?\b|\bdecisions?\b|\bresolutions?\b|\bagree")
    relevant = [sentence for sentence in sentences if re.search(pattern, sentence, re.IGNORECASE)]
    if line == "carried":
        # A separate entitlement to one vote cannot extend a meeting's share.
        # Leave other wording available for the founder, including unfamiliar shares.
        entitlement = re.compile(
            r"(?:(?:each|every) (?:charity )?(?:trustee|director|board member|member)|the (?:trustees|members) each) "
            r"(?:has|have|shall have|is entitled to) (?:one|a single|1) vote(?: each)?[.;:]?"
            r"|(?:the )?chair(?:person)? (?:has|shall have|may exercise) a (?:second or )?casting vote[.;:]?",
            re.IGNORECASE)
        relevant = [sentence for sentence in relevant if not entitlement.fullmatch(sentence.strip())]
    return any(board_scope(heading, sentence, text, part) != "MEETING" and (
        not said or bool(_BOARD_OUTSIDE.search(sentence) or _GENERAL_SCOPE.search(sentence))) for sentence in relevant or [text])


MEETING_ONLY = "This clause sets the rule for meetings only. Choose a rule for Discussion. Nothing was kept."

# These are scope words, not numbers or conditions. When they occur in the
# recognised places below, the existing whole-rule grammar reads the rest.
_BOARD_OTHER_SCOPE = r"(?:outside (?:a )?meetings?|in writing|in Discussion|electronically|by electronic means|by e-?mail)"
_BOARD_SCOPE_PAIR = (rf"(?:at (?:a )?meetings? (?:and|or) {_BOARD_OTHER_SCOPE}"
                     rf"|{_BOARD_OTHER_SCOPE} (?:and|or) at (?:a )?meetings?"
                     r"|at (?:and|or) outside (?:a )?meetings?)")
_BOARD_SCOPE_MODIFIER = rf"(?:{_BOARD_SCOPE_PAIR}|in Discussion|outside (?:of )?(?:a )?meetings?|without a meeting)"


def _board_majority_sentence(sentence):
    """Recognise explicit scope modifiers without dropping any voting condition."""
    if _CARRIED.fullmatch(_plain(sentence)):
        return sentence
    # A parenthetic scope, a scope immediately after the subject, or a trailing scope.
    # No other part of the sentence is dropped to make it fit.
    sentence = re.sub(rf",\s*(?:whether )?{_BOARD_SCOPE_MODIFIER}\s*,", " ", sentence, flags=re.IGNORECASE)
    sentence = re.sub(rf"^((?:(?:all|every|the) )?(?:decisions?|resolutions?)(?: of the (?:board|trustees))?) (?:whether )?{_BOARD_SCOPE_MODIFIER}(?= )",
                      r"\1", sentence, flags=re.IGNORECASE)
    sentence = re.sub(rf" (?:whether )?{_BOARD_SCOPE_MODIFIER}(?=[.\s]*$)", "", sentence, flags=re.IGNORECASE)
    return sentence


def _board_majority(sentence):
    return _majority(_board_majority_sentence(sentence))


def _board_base(sentence):
    """The subject of a decision is not the base of its majority."""
    match = _CARRIED.fullmatch(_plain(_board_majority_sentence(sentence)))
    if match is None:
        return _base(sentence)
    return _base(match[0][match.end("most" if match["most"] else "share"):])



class NeedsRecord(Exception):
    """The constitution's rules cannot be sent to main until its words are law."""


def sent_words(patch, board_uuid):
    """The rules in a patch, each as one sentence a Coordinator can check against the constitution."""
    said = []
    for law in patch.get("provisions", []):
        if law.get("setting") in ("CQPT", "CQT", "BASE") and law.get("decision") == "ALL_DECISIONS":
            values = dict(USUAL_VALUES, **{key: value for key, value in law["value"].items() if key != "waive_minimum"})
            line = {"CQPT": "take_part", "CQT": "carried", "BASE": "base"}[law["setting"]]
            body = "the Board" if law["body"] == str(board_uuid) else "the members"
            wording = words(values)[line]
            if law["body"] == str(board_uuid):
                if line == "take_part":
                    wording = discussion_minimum(values, "trustees")
                elif line == "base" and values["threshold_base"] == "ELIGIBLE":
                    wording = SEATED
            said.append(f'Clause {law["provision"]}, for {body}: {dict(LABELS)[line].lower()}, {wording.lower()}.')
    return said


def as_an_election_counts(settings, board_uuid, counting=None):
    """The settings an election's ballot will use, from the organisation's settings as they stand. Nothing is read here.

    It follows main's own steps (migration 0074, cq_applicable and cq_scoped_settings; migration 0079 l.128 to 146):
    the Board's clauses for the vote are laid over the general settings; what counts as winning and what it is
    counted from come only from such a clause, and are otherwise more than half of the votes cast; the election
    rule's own counting is laid over last. The call for an election and both rule forms read this one answer.
    """
    applied = [law for law in settings.get("provisions", [])
               if law.get("stage") == "VOTE" and law.get("body") in ("ALL_BOARDS", str(board_uuid))
               and law.get("decision") == "ALL_DECISIONS"]
    counted = {key: value for key, value in settings.items() if key != "provisions"}
    for law in applied:
        counted.update(law.get("value") or {})
    kinds = {law.get("setting") for law in applied}
    if "BASE" not in kinds:
        counted["threshold_base"] = "VOTES_CAST"
    if "CQT" not in kinds:
        counted.update(threshold="MAJORITY", numerator=None, denominator=None)
    counted.update({key: value for key, value in (counting or {}).items() if key != "method"})
    return counted


def refused_alone(organisation_pk, current, patch):
    """The rules of a refused patch that main's own check refuses when each is sent alone. Nothing is written.

    Main's cq4_checked is the check its settings guard runs (migration 0077); it reads and never writes. Each
    rule is put to it with the rules already recorded, inside its own savepoint, since a refusal ends the statement.
    """
    from django.db import IntegrityError, transaction
    from src.intevia.services import discussion

    ours = patch.get("provisions", [])
    kept = [law for law in ours if law in current["settings"].get("provisions", [])]
    stopped = []
    for law in ours:
        if law in kept:
            continue
        alone = {"predecessor": str(current["version"]) if current["version"] else None,
                 "changes": {"enabled": True, "provisions": kept + [law]}}
        try:
            with transaction.atomic():
                discussion._rows("SELECT public.cq4_checked(%s,NULL,%s::jsonb,public.intevia_clock_statement())",
                                 [organisation_pk, json.dumps(alone)])
        except IntegrityError:
            stopped.append(law)
    return {"provisions": stopped} if stopped else {}


def share_words(values):
    """A share as a person says it: "one third of them, to the nearest whole person"."""
    part = (values["quorum_share_numerator"], values["quorum_share_denominator"])
    said = SHARE_WORDS.get(part) or (f"{part[0]}%" if part[1] == 100 else f"{part[0]} in every {part[1]}")
    return f"{said} of them, {ROUNDINGS[values['quorum_share_rounding']]}"


def needed(values, size):
    """How many must take part for a body of this size, by a number or a share, whichever is greater."""
    exact = size * values["quorum_share_numerator"] / values["quorum_share_denominator"]
    way = values["quorum_share_rounding"]
    share = -(-size * values["quorum_share_numerator"] // values["quorum_share_denominator"]) if way == "UP" else (
        int(exact) if way == "DOWN" else int(exact + 0.5))
    return max(values["quorum_value"], share)


def take_part_words(values, who="people", size=None):
    form, number = values["quorum_form"], values.get("quorum_value")
    if form == "ABSOLUTE" and values.get("quorum_share_denominator"):
        said = f"At least {number} {who}, or {share_words(values)}, whichever is greater."
        return said + (f" With {size} {who} that is {needed(values, size)}." if size else "")
    return {"MAJORITY": "More than half of those who may vote", "PERCENT": f"At least {number}% of those who may vote",
            "ABSOLUTE": f"At least {number} people", "NO_FLOOR": "Any number of people"}[form]


SEATED = "all trustees in office when the vote closes"


def discussion_minimum(values, who, size=None, *, third=False):
    """Keep the meeting's rule separate from a Board vote in Discussion."""
    basis = SEATED if who == "trustees" else "those who may vote"
    if third:
        return "At least one third of " + basis
    if who == "trustees":
        if values["quorum_form"] == "NO_FLOOR":
            return "No separate minimum for taking part"
        if values["quorum_form"] == "MAJORITY":
            return "More than half of " + basis
        if values["quorum_form"] == "PERCENT":
            return f"At least {values['quorum_value']}% of {basis}"
    return take_part_words(values, who, size)


def carried_words(values):
    if values["threshold"] == "MAJORITY":
        return "More than half"
    share = (values["numerator"], values["denominator"])
    if share == (1, 1):
        return "Everyone"  # "Agreed by all the trustees" (addition A to direction 196).
    if share[1] == 100:
        return f"At least {share[0]}%"
    return "At least " + FRACTION_WORDS.get(share, f"{share[0]} in every {share[1]}")


def words(values, who="people", size=None):
    """The four lines for one set of main's values, in the order of LABELS."""
    return {"take_part": take_part_words(values, who, size), "carried": carried_words(values),
            "base": BASE_WORDS[values["threshold_base"]], "abstain": "Yes" if values["abstention"] else "No"}


def _heading_of(fact):
    return fact.clause.heading or getattr(fact.clause, "section", "")


def _disagree(fact):
    # The heading speaks of one body, and the sentence of the other alone (finding 81). Or both bodies are named, and
    # nothing says which of them the rule is for (finding 110).
    heading, sentence = _heading_of(fact), f"{fact.quote} {fact.found} {fact.entered}"
    of_board, of_members = bool(_OF_BOARD.search(sentence)), bool(_MEMBERS.search(sentence) or _OF_MEMBERS.search(sentence))
    if of_board and of_members:
        return True
    if not of_board and not of_members:
        return bool(_OF_BOARD.search(heading) and (_MEMBERS.search(heading) or _OF_MEMBERS.search(heading)))
    return bool(_OF_BOARD.search(heading)) if of_members else bool(
        _MEMBERS.search(heading) or _OF_MEMBERS.search(heading)) and not _OF_BOARD.search(heading)


def _named_bodies(words):
    return {body for body, named in (("BOARD", _OF_BOARD.search(words)),
                                     ("MEMBERS", _MEMBERS.search(words) or _OF_MEMBERS.search(words))) if named}


def _opposite_heading(fact, heading=None):
    """Name the heading only when it and the displayed sentence each identify one different body."""
    def alone(words):
        bodies = _named_bodies(words)
        return next(iter(bodies)) if len(bodies) == 1 else ""

    heading = alone(fact.clause.heading if heading is None else heading)
    if not heading:
        return ""
    sentence = (fact.found if getattr(fact, "confirmed", True) else fact.entered).strip()
    if getattr(fact, "key", "") == "majority":
        sentence = _whole(fact, sentence)
    body = alone(sentence)
    return heading if body and body != heading else ""


def _body(fact, opposite=None):
    """Return a provisional body and certainty. Only the founder can settle a disagreement."""
    if opposite is None:
        opposite = _opposite_heading(fact)
    # An inherited heading can conflict too. The generic question is used for it, as it is not this clause's own heading.
    opposite = opposite or _opposite_heading(fact, _heading_of(fact))
    if opposite:
        return ("MEMBERS" if opposite == "BOARD" else "BOARD"), False
    if getattr(fact, "label", "") in reader.WHOSE:
        # The reader said whose it is from the sentence itself (direction 222). An older reading is taken as it was.
        body = reader.WHOSE[fact.label]
        # A correction naming another body, or both, cannot inherit certainty from the rejected reading's label.
        if not getattr(fact, "confirmed", True):
            entered = _named_bodies(fact.entered)
            if len(entered) > 1:
                return body or "BOARD", False
            if body and entered and body not in entered:
                return next(iter(entered)), False
        # Where the heading speaks of the other body alone, the founder is still asked (finding 81).
        board, members = (bool(names.search(_heading_of(fact))) for names in (_OF_BOARD, _OF_MEMBERS))
        members = members or bool(_MEMBERS.search(_heading_of(fact)))
        return body or "BOARD", bool(body) and not (members and not board if body == "BOARD" else board and not members)
    heading = _heading_of(fact)
    told = f"{heading} {fact.quote} {fact.found} {fact.entered}"
    board = re.search(r"trustees|directors|board|committee", heading, re.IGNORECASE)
    if _MEMBERS.search(told) and not board:
        return "MEMBERS", not _disagree(fact)
    return "BOARD", not _disagree(fact) and bool(board or re.search(r"trustees|directors", told, re.IGNORECASE))


# A quorum is read whole or not at all (commissions 176, 186 and 189). The reader used to look for a number and leave
# the other words aside, and each word left aside changed a rule: "more than two", "one in three", "two (3)". Every
# word now has a place in the few sentences below. A sentence with any other word is a gap, and the founder is asked.
_WORDS = reader.WORD_NUMBER  # "twenty-five" whole, as the reader reads it (direction 237).
_ONE_REF = (r"(?:sub-?)?(?:clause|article|paragraph|para|section|rule|regulation|by-?law|schedule|part|appendix)s? "
            rf"(?:\d+(?:\.\d+)*|{_WORDS})(?: ?\(\w{{1,4}}\))*(?: above| below)?")
_REFS = _ONE_REF + rf"(?: (?:and|or) (?:{_ONE_REF}|\d+(?:\.\d+)*(?: ?\(\w{{1,4}}\))*))*"
_BODY = (r"(?:charity trustees|trustees|directors|board members|members of the board|members|membership|people|persons)")
_MEET = rf"(?:(?:the|a|any|all|every) )?(?:(?:general|board|trustees[’']?|directors[’']?|members[’']?) )?meetings?(?: of the (?:board|{_BODY}))?"
_ELSE = r"decisions? (?:(?:made|taken) )?(?:in writing|electronically|by e-?mail|without a meeting|outside (?:of )?a meeting)"
_HEAD = (r"(?:\(\w{1,4}\) |\d+(?:\.\d+)+\.? |\d+\. )?"
         rf"(?:(?:subject to|under|in accordance with|unless otherwise resolved under) {_REFS} )?"
         rf"(?:(?:at|for) {_MEET} )?"
         rf"(?:(?:the |a )?(?:necessary )?quorum(?: (?:for|at|of) (?:{_MEET}|{_ELSE}|the (?:board|{_BODY})))? ?"
         r"(?:shall be|must be|will be|should be|is|:)?:? ?)?")
_FLOOR = r"(?:(?:at least|not less than|not fewer than|no less than|no fewer than|a minimum of) )"
_THERE = (r"(?:(?: who are| must be| being)?(?: personally)? present(?: in person(?: or by proxy)?)?(?: at the meeting)?"
          r"(?: and entitled to vote(?: (?:up)?on the business to be conducted at the meeting)?)?"
          r"| entitled to vote| in person or by proxy)")
_COUNT = (rf"{_FLOOR}?(?P<count>\d{{1,3}}|{_WORDS})(?: ?\((?P<again>\d{{1,3}}|{_WORDS})\))?(?: {_BODY})?{_THERE}?")
_UP = r"round(?:ed|ing) up(?: to (?:a|the (?:next|nearest)) whole (?:number|person))?|(?:to )?the next (?:higher |highest )?whole number"
_DOWN = r"round(?:ed|ing) down(?: to (?:a|the (?:next|nearest)) whole (?:number|person))?|(?:disregarding|ignoring) (?:any )?fractions?"
_NEAR = r"(?:round(?:ed|ing) )?to the nearest whole (?:number|person)"


def _rounding_pattern(name):
    """The optional rounding words of a share, captured in groups named for up, down or nearest."""
    return rf"(?: \(?(?:(?P<up{name}>{_UP})|(?P<down{name}>{_DOWN})|(?P<near{name}>{_NEAR}))\)?)?"


_PART = (rf"{_FLOOR}?(?P<nearest>the number nearest to )?(?:(?P<percent>\d{{1,3}}) ?%|(?P<part>one[- ]third|(?:one[- ])?half"
         r"|one[- ]quarter|one[- ]fifth|two[- ]thirds|one[- ]tenth))"
         rf"(?: of (?:all (?:of )?)?(?:the )?(?:total )?(?:number of )?(?:the )?(?:{_BODY}|them)"
         r"(?: for the time being| at the time| (?:then |currently )?in office)?(?: entitled to vote)?)?" + _rounding_pattern("a"))
_MOST = rf"(?:a |the )?(?:simple )?(?:majority|more than half)(?: of (?:all (?:of )?)?(?:the )?{_BODY}(?: (?:then )?in office| for the time being)?)?"
# A larger number the trustees may set later is not a second rule today: what is written holds until they set it.
_TAIL = (r"(?: at any one meeting)?(?: or such (?:larger|greater|higher) number as (?:the (?:charity )?(?:trustees|directors) may "
         r"(?:decide|determine)|may be (?:decided|determined))(?: from time to time)?(?: by the (?:charity )?(?:trustees|directors))?)?")
_WHICH = r" whichever is (?:the )?(?:greater|larger|higher|more)(?: number)?"
_ALONE = re.compile(rf"{_HEAD}(?:{_COUNT}|{_PART}|(?P<most>{_MOST})){_TAIL}", re.IGNORECASE)
_BOTH = [re.compile(rf"{_HEAD}{body}{_rounding_pattern('b')}{_TAIL}", re.IGNORECASE) for body in (
    rf"{_COUNT} or {_PART}{_WHICH}", rf"{_PART} or {_COUNT}{_WHICH}",
    rf"the (?:greater|larger|higher) of {_COUNT} (?:and|or) {_PART}", rf"the (?:greater|larger|higher) of {_PART} (?:and|or) {_COUNT}")]
# The same rule written the other way round: "No decision can be made by the charity trustees unless at least three trustees
# take part in it". Only a decision of any kind is meant, and what follows "unless" is read by the same whole sentences.
_TURNED = re.compile(rf"(?:\(\w{{1,4}}\) |\d+(?:\.\d+)+\.? |\d+\. )?no (?:decisions?|business) (?:can|may|shall|will|must) be (?:made|taken|transacted|done)"
                        rf"(?: by (?:the )?(?:{_BODY}|board))?(?: at {_MEET})?,? unless (?P<rule>.+?) (?:takes? part|participates?)"
                        r"(?: in (?:it|them|the (?:decision|meeting)|that decision|making it))?", re.IGNORECASE)
_PART_OF = {"third": (1, 3), "half": (1, 2), "quarter": (1, 4), "fifth": (1, 5), "tenth": (1, 10)}


def _number(match):
    """The number a sentence gives, or nothing where it is said twice and the two differ, or is no number of people."""
    count, again = int(reader._count(match["count"])), match["again"]
    return count if count >= 1 and (again is None or int(reader._count(again)) == count) else None


def _share_of(match):
    if match["percent"]:
        return (int(match["percent"]), 100) if 1 <= int(match["percent"]) <= 100 else None
    said = match["part"].lower()
    return (2, 3) if said.startswith("two") else _PART_OF[re.split(r"[- ]", said)[-1]]


def _ways(match, places):
    """How the clause says its share is rounded. Two different ways are two answers, and neither is taken."""
    return {way for way, name in (("UP", "up"), ("DOWN", "down"), ("NEAREST", "near")) for place in places if match[name + place]} | (
        {"NEAREST"} if match["nearest"] else set())


def _greater(count, part, said, rounding):
    """A number or a share, whichever is greater: main's number, with the share and how it is rounded beside it."""
    # The clause's own word is followed. Where it gives none, or more than one, the founder's answer is.
    way = next(iter(said)) if len(said) == 1 else rounding
    if part[1] % 2 == 0 and way not in ("UP", "DOWN"):
        # "Nearest" is no whole answer for such a share, so it is never asked for as one (finding 75).
        way = rounding if rounding in ("UP", "DOWN") else None
        if way is None:
            return None, ASK_ROUNDING_HALF if part[1] // gcd(*part) % 2 == 0 else ASK_ROUNDING_PERCENT
    if way not in ROUNDINGS:
        return None, ASK_ROUNDING
    return {"quorum_form": "ABSOLUTE", "quorum_value": count, "waive_minimum": count < 3,
            "share": {"quorum_share_numerator": part[0], "quorum_share_denominator": part[1],
                      "quorum_share_rounding": way}}, ""


def _quorum(value, rounding=None):
    """A quorum's setting, from a sentence INTEVIA understands to its last word; otherwise nothing, and why."""
    said = _plain(value)
    if re.search(r"\b(?:trustees?|directors?)\b", said, re.IGNORECASE) and re.search(
            r"(?<!board )\bmembers(?:hip)?\b(?! of the board)", said, re.IGNORECASE):
        return None, GAP_WHOLE  # The number is of one body and the share, or the meeting, of another.
    turned = _TURNED.fullmatch(said)
    said = turned["rule"] if turned else said
    both = next(filter(None, (form.fullmatch(said) for form in _BOTH)), None)
    if both:
        count, part = _number(both), _share_of(both)
        return _greater(count, part, _ways(both, "ab"), rounding) if count and part else (None, GAP_PART)
    alone = _ALONE.fullmatch(said)
    if alone is None:
        return None, GAP_PART if _GREATER.search(value) else GAP_WHOLE
    if alone["most"]:
        return {"quorum_form": "MAJORITY", "quorum_value": None, "waive_minimum": False}, ""
    if alone["count"]:
        count = _number(alone)
        return ({"quorum_form": "ABSOLUTE", "quorum_value": count, "waive_minimum": count < 3}, "") if count else (None, GAP_WHOLE)
    part = _share_of(alone)
    if part is None or _ways(alone, "a") - {"UP"}:
        # Main counts a share alone up to a whole person. A clause that rounds it another way is another rule.
        return None, GAP_WHOLE
    if part == (1, 3):
        # One third, counted up to a whole person. Main's 33% gives the same number for any body of fewer than 100.
        return {"quorum_form": "PERCENT", "quorum_value": 33, "waive_minimum": True, "third": True}, ""
    if part[1] == 100:
        # Main takes a share below 51% for a clause's quorum (0074 l.114), and counts fewer than three people only
        # with its own waive_minimum (0075 l.71 and the line after).
        return {"quorum_form": "PERCENT", "quorum_value": part[0], "waive_minimum": part[0] < 51}, ""
    return None, GAP_WHOLE


# What counts as carried is read the same way. "More than two thirds", "and the consent of the Chair" and "or, on a
# second vote, a simple majority" were each once read as the share alone.
_MATTER = (rf"(?:(?:at|for) {_MEET} )?(?:(?:a|an|any|each|every|all|the) )?(?:issues?|questions?|matters?|decisions?|resolutions?|motions?)"
           rf"(?: arising| put to the vote)?(?: in writing| at {_MEET}| of the (?:board|{_BODY}))*")
_LEAD = (rf"(?:{_MATTER} (?:(?:shall|may|must|will) )?(?:(?:be|is|are) )?(?:(?:decided|made|taken|passed|determined|carried|agreed)"
         rf"(?: in writing| at {_MEET})? by|needs?|requires?|is|are) )?")
_OF = (rf"(?: of (?:all (?:of )?)?(?:the )?(?:total )?(?:number of )?(?:votes(?: cast(?: by the {_BODY})?(?: at {_MEET})?)?|those"
       rf"|(?:the )?{_BODY})(?: present and voting| present| voting| who vote| (?:entitled|eligible) to vote| (?:then )?in office)?)?")
_CARRIED = re.compile(
    rf"(?:\(\w{{1,4}}\) |\d+(?:\.\d+)+\.? |\d+\. )?(?:(?:subject to|under|in accordance with) {_REFS} )?{_LEAD}{_FLOOR}?(?:a |the )?"
    r"(?:(?P<most>simple majority|majority vote|majority|more than half|50 ?% ?(?:\+|plus) ?(?:1|one)|half plus one)"
    r"|(?P<share>two[- ]thirds|three[- ]quarters|three[- ]fifths|75 ?%|60 ?%)(?: majority)?)"
    rf"{_OF}(?: at {_MEET})?(?: in writing(?: or (?:in )?electronic form)?| by e-?mail)?", re.IGNORECASE)
_SHARE_OF = {"two": (2, 3), "three quarters": (3, 4), "75": (3, 4), "three fifths": (3, 5), "60": (3, 5)}


def _plain(value):
    """A sentence without its commas, its last stop and its line breaks, and with "per cent" as a sign."""
    said = re.sub(r"\s*\bper\s?cent\b", "%", value, flags=re.IGNORECASE)
    # A number, or a share, left in a template's square brackets is that number: "[two] trustees" (direction 222).
    said = re.sub(rf"\[(\d{{1,3}}|{_WORDS}|one[- ]third|(?:one[- ])?half|two[- ]thirds|three[- ]quarters)\](?=\W|$)", r"\1", said, flags=re.IGNORECASE)
    # "3) The quorum is": the part's own number is no part of the rule, however the document writes it.
    said = re.sub(r"^\s*(?:•\s*|(?:\d{1,3}|[a-z]|[ivx]{2,4})\)\s*)", "", said)
    return " ".join(re.sub(r"[.\s]+$", "", re.sub(r"\s*[,;]\s*", " ", said)).split())


def _majority(value):
    """What counts as carried, from a sentence INTEVIA understands to its last word; otherwise nothing, and why."""
    match = _CARRIED.fullmatch(_plain(value))
    if match is None:
        return None, GAP_WHOLE
    if match["most"]:
        # "50% + 1" and "half plus one" mean more than half: with eleven people that is six.
        return {"threshold": "MAJORITY", "numerator": None, "denominator": None}, ""
    said = match["share"].lower().replace("-", " ").rstrip("% ")
    part = _SHARE_OF["two" if said.startswith("two") else said]
    return {"threshold": "FRACTION", "numerator": part[0], "denominator": part[1]}, ""


def _sentence(fact, value):
    """The whole sentence a confirmed majority stands in, or the words the founder entered."""
    quote = getattr(fact, "quote", "") or ""
    return quote if fact.confirmed and value.lower() in " ".join(quote.split()).lower() else value


def _whole(fact, value):
    """A majority with what it is counted from, as the one confirmed sentence gives them.

    The reader once kept "two-thirds majority" and dropped "of all the trustees" (direction 166). For a fact
    kept that way, the rest is read from the sentence the founder confirmed, which is kept beside it.
    """
    quote = getattr(fact, "quote", "") or ""
    if fact.confirmed and quote:
        kept = re.search(reader.MAJORITY, quote, re.IGNORECASE)
        if kept and kept[0].lower().startswith(value.lower()):
            return kept[0].strip()
    return value


def _base(value):
    """What a majority is counted from: main's base, or nothing where the words say nothing, or a gap."""
    every, cast = bool(_ALL.search(value)), bool(_CAST.search(value))
    if every != cast:
        return ("ELIGIBLE" if every else "VOTES_CAST"), ""
    return None, (GAP_BASE if every or _NAMED.search(value) else "")


def _each(owner):
    return owner if isinstance(owner, tuple) else (owner,)


def read(said, chosen=None, board=True):
    """What the constitution's answered facts mean for voting, body by body.

    ``found``: the rule a vote in Discussion follows, by body and line, with its clause, the words as answered and the
    setting. ``meeting``: the rules for votes at a meeting, which are kept and shown. ``gaps``: what INTEVIA cannot
    follow, with the reason. ``unsure``: rules whose body the reader could not tell. ``ask_rounding``: shares that
    nobody has said how to round. ``chosen`` holds the answers given so far. Nothing is written."""
    chosen = chosen or {}
    whose = chosen.get("whose", {})
    # A clause that people said is the rule of both bodies is read once for each (``owners``, below).
    said = [(fact, owner) for fact in said for owner in _each(whose.get(getattr(fact, "pk", None)))]
    # With no ``board`` in the organisation, nothing is taken as a Board's rule (finding 80). A clause that is surely one
    # is in ``no_board``, for the page to say. A clause that may be the members' is still asked about.
    no_board = []
    rounding = chosen.get("rounding", {})
    found, gaps, seen = {}, [], {}
    for fact, owner in said:
        if fact.key not in ("quorum", "majority") or fact.clause is None or fact.clause.left_out_note:
            continue
        value = (fact.found if fact.confirmed else fact.entered).strip()
        if not value:
            continue
        line = "take_part" if fact.key == "quorum" else "carried"
        base, unread_base = (None, "")
        if fact.key == "majority":
            # The share and its base come from the same confirmed sentence, together.
            value = _whole(fact, value)
            base, unread_base = _base(value)
        fact_id = getattr(fact, "pk", None)
        opposite = _opposite_heading(fact)
        body, sure = _body(fact, opposite)
        entry = {"clause": fact.clause.number, "said": value, "body": owner or body, "line": line,
                 "fact": fact_id, "unsure": not sure, "label": dict(LABELS)[line],
                 "where": "OUTSIDE" if _OUTSIDE.search(f"{_heading_of(fact)} {fact.quote} {value}") else "MEETING"}
        if entry["body"] == "MEMBERS":
            entry["only_at_meeting"] = board_scope(
                fact.clause.heading, fact.quote or value, getattr(fact.clause, "words", ""),
                getattr(fact.clause, "section", "")) == "MEETING"
        if not sure:
            entry["opposite_heading"] = opposite
        if not board and entry["body"] == "BOARD":
            if sure:
                no_board.append(entry)
                continue
            entry["body"] = "MEMBERS"
        special = fact.key == "majority" and (getattr(fact, "label", "") in reader.ONE_MATTER.values()
                                              or _SPECIAL.search(f"{fact.clause.heading} {fact.quote}"))
        setting, why = (None, GAP_KIND) if special else (
            _quorum(value, rounding.get(fact_id)) if fact.key == "quorum" else
            (_board_majority if entry["body"] == "BOARD" else _majority)(_sentence(fact, value)))
        if why in (ASK_ROUNDING, ASK_ROUNDING_HALF, ASK_ROUNDING_PERCENT):
            entry["ask_rounding"] = ("NEAREST", "UP", "DOWN") if why == ASK_ROUNDING else ("UP", "DOWN")
            entry["no_nearest"] = {ASK_ROUNDING_HALF: NO_NEAREST_HALF, ASK_ROUNDING_PERCENT: NO_NEAREST_PERCENT}.get(why, "")
        if entry["body"] == "BOARD":
            sentence = fact.quote or value
            entry["where"] = board_scope(fact.clause.heading, sentence, getattr(fact.clause, "words", ""), getattr(fact.clause, "section", ""))
            if fact.key == "majority":
                base, unread_base = _board_base(value)
        if special:
            # A majority for one kind of decision is no body's general rule, at a meeting or outside one.
            gaps.append(dict(entry, why=why))
            continue
        if setting is not None and unread_base:
            # The share was read and its base was not. The share alone would be a rule near the true one.
            setting, why = None, unread_base
        if setting is None:
            seen.setdefault((entry["body"], line), []).append(dict(entry, why=why))
            continue
        share = setting.pop("share", None)
        entry.update(setting="CQPT" if fact.key == "quorum" else "CQT", third=bool(setting.pop("third", False)), value=setting)
        if fact.key == "majority":
            entry["counted_from"] = base
        if share:
            # Kept on the number's own entry for its words, and as its own entry for main's second provision.
            entry["share"] = share
            seen.setdefault((entry["body"], "share"), []).append(dict(entry, line="share", setting="CQPT_SHARE", value=share))
        seen.setdefault((entry["body"], line), []).append(entry)
        if base:
            # "Of all the trustees" is main's ELIGIBLE base; "of the votes cast" is VOTES_CAST.
            seen.setdefault((entry["body"], "base"), []).append(dict(
                entry, line="base", label=dict(LABELS)["base"], setting="BASE", value={"threshold_base": base}))
    meeting = {}
    for key, entries in seen.items():
        # A Board's Discussion rule may be general or explicitly for Discussion. A meeting-only rule
        # remains on the meeting page. Members retain their existing treatment.
        outside = [entry for entry in entries if entry["where"] in ("OUTSIDE", "BOTH")]
        held = [entry for entry in entries if entry["where"] in ("MEETING", "BOTH")]
        if held:
            meeting[key] = held
        # A majority and its base are one answer. The base is derived from the selected
        # majority below, never borrowed separately from a different clause or kind of vote.
        if key[1] == "base":
            continue
        # The meeting's numbers are borrowed only where INTEVIA can hold every meeting rule the body has for this line.
        borrowed = held if key[0] != "BOARD" and all(entry.get("value") is not None for entry in held) else []
        followed = outside or [dict(entry, from_meeting=True) for entry in borrowed]
        if not outside and not borrowed:
            # No rule for decisions outside a meeting, and a meeting rule INTEVIA cannot hold: the usual rule is
            # used, and that is said. It was dropped silently before (direction 174). The same lines serve the
            # quorum and the majority.
            gaps += [entry for entry in held if entry.get("value") is None]
        # One third of a membership can pass 100 people, where main's 33% is no longer one third: a gap, never sent.
        small = [entry for entry in followed if entry.get("third") and key[0] == "MEMBERS"]
        gaps += [dict(entry, why=GAP_THIRD_MEMBERS) for entry in small]
        followed = [entry for entry in followed if entry not in small]
        usable = [entry for entry in followed if entry.get("value") is not None]
        gaps += [entry for entry in followed if entry.get("value") is None]
        if len({(str(sorted(entry["value"].items(), key=str)), entry.get("counted_from")) for entry in usable}) > 1:
            gaps += [dict(entry, why=GAP_SEVERAL) for entry in usable]
        elif usable and len(usable) == len(followed):
            found[key] = usable[0]
        elif usable:
            # One rule INTEVIA can hold beside one it cannot, for the same body: neither is taken silently.
            gaps += [dict(entry, why=GAP_SEVERAL) for entry in usable]
    for body in BODIES:
        majority = found.get((body, "carried"))
        if majority and majority.get("counted_from"):
            found[(body, "base")] = dict(majority, line="base", label=dict(LABELS)["base"], setting="BASE",
                                         value={"threshold_base": majority["counted_from"]})
        # The share is never followed without the number of the same clause, and the number never without its share.
        number, share = found.get((body, "take_part")), found.get((body, "share"))
        if share is not None and (number is None or number.get("fact") != share.get("fact") or not number.get("share")):
            del found[(body, "share")]
        if number is not None and number.get("share") and (body, "share") not in found:
            gaps.append(dict(found.pop((body, "take_part")), why=GAP_SEVERAL))
    gaps = [gap for gap in gaps if gap["line"] != "share"]
    unsure = [entry for entries in seen.values() for entry in entries
              if entry["unsure"] and entry["line"] not in ("base", "share")]
    # A special majority is still a question about ownership, never a general counting rule.
    unsure += [gap for gap in gaps if gap["unsure"] and gap["why"] == GAP_KIND]
    asked = [entry for entries in seen.values() for entry in entries if entry.get("ask_rounding") and entry["line"] == "take_part"]
    return {"found": found, "gaps": gaps, "meeting": meeting, "unsure": unsure, "ask_rounding": asked,
            "no_board": no_board}


def _source(entry):
    if entry["body"] != "BOARD" and entry.get("from_meeting"):
        return (f'Clause {entry["clause"]}, the rule for meetings. Your constitution gives no rule for decisions outside '
                "a meeting, so votes in Discussion use the meeting's numbers")
    return f'Clause {entry["clause"]}, {(BOARD_WHERE if entry["body"] == "BOARD" else WHERE)[entry["where"]]}'


WHO = {"BOARD": "trustees", "MEMBERS": "members"}


def lines(reading, body="BOARD", usual=USUAL_VALUES, vote_days=USUAL_VOTE_DAYS, size=None):
    """The lines a person reads for one body's votes in Discussion: the words, and the clause or INTEVIA's usual rule."""
    values = dict(usual)
    for line in ("take_part", "carried", "base", "share"):
        if (body, line) in reading["found"]:
            values.update(reading["found"][(body, line)]["value"])
    if body == "BOARD" and usual is USUAL_VALUES:
        board_defaults(values, {line for whose, line in reading["found"] if whose == body})
    said = words(values, WHO[body], size)
    if body == "BOARD" and values["threshold_base"] == "ELIGIBLE":
        said["base"] = "All the trustees"
    third = (reading["found"].get((body, "take_part")) or {}).get("third")
    said["take_part"] = discussion_minimum(values, WHO[body], size, third=third)
    made = [{"key": key, "label": label, "words": said[key], "note": THIRD if third and key == "take_part" else "",
             "source": _source(reading["found"][(body, key)]) if (body, key) in reading["found"] else USUAL}
            for key, label in LABELS]
    if (body, "carried") in reading["found"] and (body, "base") not in reading["found"]:
        # The sentence gives a share and says nothing of what it is counted from: the page says so, and uses main's.
        for row in made:
            if row["key"] == "base":
                row["source"] = BASE_NOT_SAID.format(clause=reading["found"][(body, "carried")]["clause"])
    return made + [{"key": "lasts", "label": LASTS, "words": lasts_words(vote_days), "note": "", "source": USUAL}]


def lasts_words(vote_days):
    return f"{vote_days} day{'' if vote_days == 1 else 's'}. It is counted sooner when everyone has answered."


def meeting_lines(reading, body="BOARD"):
    """The meeting's rule for one body, kept and shown. INTEVIA does not count by it: it cannot hold a vote at a meeting yet."""
    made = []
    for line, label in LABELS:
        for entry in reading["meeting"].get((body, line), []):
            said = None
            if entry.get("value") is not None:
                values = dict(USUAL_VALUES, **{key: value for key, value in entry["value"].items() if key != "waive_minimum"},
                              **entry.get("share", {}))
                said = "At least one third of those who may vote" if entry.get("third") and line == "take_part" else words(values, WHO[body])[line]
            row = {"label": label, "words": said, "said": entry["said"], "clause": entry["clause"],
                   "why": entry.get("why", "")}
            if body == "BOARD":
                row.update(scope=BOARD_WHERE[entry["where"]], meeting_only=entry["where"] == "MEETING")
            elif board_scope("", entry["said"]) == "MEETING" or entry.get("only_at_meeting"):
                row["meeting_only"] = True
            made.append(row)
    return made


# What INTEVIA may say of a constitution (direction 301). It never says that one is silent unless it read an approved copy.
READ, UNREAD, NO_CONSTITUTION = "READ", "UNREAD", "NO_CONSTITUTION"
NOT_READ = "INTEVIA has not read your constitution, so it follows no rule from it."
NOT_APPROVED = "INTEVIA's copy of your constitution is not approved yet, so INTEVIA follows no rule from it."
THEY_ARE_USUAL = "These are INTEVIA's usual rules."
SOME_ARE_OWN = "These are the rules INTEVIA holds now. Not all of them are its usual rules."
BY_HAND_FIRST = "If your constitution says something else, enter its rules by hand first, before you switch voting on."
COORDINATOR_FIRST = ("If your constitution says something else, the Organisation Coordinator enters its rules by hand first, "
                     "before voting is switched on.")
BY_VOTE_NOW = "Votes are counted by these rules. If your constitution says something else, the rule is changed by a vote."


def constitution(organisation):
    """Whether this organisation has a constitution, and whether INTEVIA read an approved copy of it.

    It has one where the founder said so at Birthing, or where an Article of its own is in force. Where neither is
    so, no page speaks of its constitution."""
    if organisation is None:
        return NO_CONSTITUTION
    if constitution_import.approved(organisation) is not None:
        return READ
    if answers.kept(organisation) is not None:
        return UNREAD
    with connection.cursor() as cursor:
        # INTEVIA's own organisation adopts both charters as its own law. They are not its constitution.
        cursor.execute("""SELECT EXISTS (SELECT 1 FROM public.l_laws_at(%s, public.intevia_clock_statement(),
            public.intevia_clock_statement()) l JOIN public.core_libraryresource r ON r.id=l.resource
            WHERE NOT l.inherited AND l.class_name='ARTICLE' AND r.resource_id<>ALL(%s))""",
                       [organisation.organism_id, [charter.resource for charter in CHARTERS]])
        return UNREAD if cursor.fetchone()[0] else NO_CONSTITUTION


def as_usual(settings):
    """Whether every rule in these settings is INTEVIA's usual one, with no clause laid over it."""
    return not settings.get("provisions") and all(settings.get(key, usual) == usual for key, usual in USUAL_VALUES.items())


def unread_lines(organisation, settings, may_enter=True):
    """What a page says where the organisation has a constitution and no copy of it is approved. Empty anywhere else."""
    if constitution(organisation) != UNREAD:
        return []
    first = NOT_APPROVED if constitution_import.open_reading(organisation) is not None else NOT_READ
    return [first, THEY_ARE_USUAL if as_usual(settings) else SOME_ARE_OWN,
            BY_VOTE_NOW if settings.get("enabled") else BY_HAND_FIRST if may_enter else COORDINATOR_FIRST]


def silent(organisation):
    """The lines, by body, of which a person said that the approved copy gives no clause. Of no other line may a page say so."""
    if constitution(organisation) != READ:
        return set()
    lines = {key for key, row in checked(organisation).items() if row.clause_id is None}
    return lines | {(body, "base") for body, line in lines if line == "carried"}


def answered(organisation):
    copy = constitution_import.approved(organisation)
    if copy is None:
        return []
    return list(copy.facts.select_related("clause").filter(confirmed__isnull=False, clause__isnull=False))


def chosen(organisation):
    """What the founder said at Step 3: whose rule a clause is, where the reader was not sure."""
    rows = models.VotingRuleChoice.objects.filter(fact__reading__living_organism=organisation)
    return {"whose": {row.fact_id: row.whose for row in rows if row.whose},
            "rounding": {row.fact_id: row.rounding for row in rows if row.rounding}}


def has_board(organisation):
    return models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").exists()


def bodies_of(organisation):
    # The bodies whose votes the organisation can hold. No page and no vote speaks of a Board that does not exist.
    if not has_board(organisation):
        return ("MEMBERS",)
    return ("BOARD",) if essential_answers.answers(organisation).get("members") == "NO" else tuple(BODIES)


def _told(organisation):
    # For each clause and line, the bodies that a person said it is the rule of as they checked it. "Our rule is something
    # else" says whose rule it is too.
    copy, bodies, told = constitution_import.approved(organisation), bodies_of(organisation), {}
    rows = [(key, row) for key, row in _newest(organisation).items() if row.rule.get("something_else") and key[0] in bodies
            and copy is not None and row.clause_id is not None and row.clause.reading_id == copy.pk
            and (key[0] != "BOARD" or board_clause_applies(row.clause, key[1]))]
    for (body, line), row in [*checked(organisation).items(), *rows]:
        told.setdefault((row.clause_id, line), set()).add(body)
    return told


def owners(organisation):
    # Whose rule each confirmed clause is: the one answer for Birth, for "How your organisation votes" and for rules by hand.
    # First, what a person said as they checked the rule. Then what the founder answered at Birth. Then the clause's own
    # words, where they leave no doubt. Otherwise nobody has said, and the clause stands in nobody's rules (findings 111
    # to 113). It gives the facts, the answers for ``read``, whether there is a Board, and the facts with no owner.
    facts, said, board, told = answered(organisation), chosen(organisation), has_board(organisation), _told(organisation)
    lines_told = {(body, line) for (_, line), bodies in told.items() for body in bodies}
    whose, nobodys = {}, set()
    for fact in facts:
        if fact.key not in ("quorum", "majority"):
            continue
        line, (body, sure) = "take_part" if fact.key == "quorum" else "carried", _body(fact)
        bodies, answer = set(told.get((fact.clause_id, line), ())), said["whose"].get(fact.pk)
        before = answer if answer and (board or answer != "BOARD") else body if sure else None
        if before and (not bodies or sure and (before, line) not in lines_told and (board or before != "BOARD")):
            # A clause that is surely one body's stays there too, until that body's own line is checked.
            bodies.add(before)
        if bodies:
            whose[fact.pk] = tuple(one for one in BODIES if one in bodies)
        else:
            nobodys.add(fact.pk)
    return facts, {**said, "whose": whose, "at_birth": said["whose"]}, board, nobodys


def reading_of(organisation):
    # The organisation's confirmed facts, each under its owner, for the bodies that it really has.
    return read(*owners(organisation)[:3])


def placed(organisation):
    # The rules that stand under an owner, and the lines of those that nobody has said an owner for, by fact.
    facts, said, board, nobodys = owners(organisation)
    asked = read([fact for fact in facts if fact.pk in nobodys], said, board)["unsure"]
    return read([fact for fact in facts if fact.pk not in nobodys], said, board), {entry["fact"]: entry for entry in asked}


def _keep_answer(fact, answer, value, person):
    """One answer about a clause, with its own person and its own moment. The clause's other answer is not touched."""
    from src.intevia.services.clock import database_now
    models.VotingRuleChoice.objects.update_or_create(
        fact_id=fact, defaults={answer: value, f"{answer}_by": person, f"{answer}_at": database_now(),
                                f"{answer}_unnamed": False})


def keep(organisation, person, sent):
    """Keep what the founder said at Step 3. Only an answer the page asked for is taken; nothing else is read."""
    board, said = has_board(organisation), chosen(organisation)["whose"]
    reading = read(answered(organisation), chosen(organisation), board)
    for entry in reading["unsure"]:
        whose = sent.get(f"whose-{entry['fact']}")
        # An answer that is on the record already keeps its day.
        if whose in (BODIES if board else ("MEMBERS",)) and whose != said.get(entry["fact"]):
            _keep_answer(entry["fact"], "whose", whose, person)
    for entry in reading["ask_rounding"]:
        # How a share is rounded, where the clause does not say. Only a way the page offered for that clause is taken.
        way = sent.get(f"round-{entry['fact']}")
        if way in entry["ask_rounding"]:
            _keep_answer(entry["fact"], "rounding", way, person)


ROUNDING_KEPT = "Recorded. INTEVIA now reads clause {clause} with the share {way}."
ROUNDING_NOT_KEPT = "Choose how the share is rounded. Nothing was recorded."
ROUNDING_ASK_COORDINATOR = ("Your constitution does not say how the share in clause {clause} is rounded to a whole person. "
                            "INTEVIA does not choose, and does not count by this clause until it is said. "
                            "Your Organisation Coordinator can say, on this page.")


def rounding_asked(organisation):
    """The shares that a person should still be asked how to round (C1-1835), each with the ``ways`` that can be
    chosen and the ``mark`` of any answer on the record. Left out: a meeting's rule where the same body has a rule for
    decisions outside a meeting, and a clause whose whole rule a person has already confirmed."""
    said = answered(organisation)
    reading = reading_of(organisation)
    # A rule for meetings that stands beside the same body's rule for decisions outside one is kept and shown. Discussion
    # does not count by it, so its rounding is not asked here: an answer would change nothing INTEVIA does today.
    outside = {entry["body"] for entry in (*reading["found"].values(), *reading["gaps"], *reading["ask_rounding"])
               if entry["line"] == "take_part" and entry["where"] == "OUTSIDE"}
    asked = [entry for entry in reading["ask_rounding"] if
             (entry["where"] != "MEETING" if entry["body"] == "BOARD" else
              entry["where"] == "OUTSIDE" or entry["body"] not in outside)]
    if asked:
        # Where a person has said the whole rule beside that very clause, its rounding is said already.
        clause_of, standing = {fact.pk: fact.clause_id for fact in said}, checked(organisation)
        asked = [entry for entry in asked if clause_of.get(entry["fact"]) is None or getattr(
            standing.get((entry["body"], "take_part")), "clause_id", None) != clause_of[entry["fact"]]]
    marks = {row.pk: _mark(row) for row in _recorded_roundings(organisation)} if asked else {}
    return [dict(entry, ways=[(way, ROUNDINGS[way].capitalize()) for way in entry["ask_rounding"]],
                 mark=marks.get(entry["fact"], "")) for entry in asked]


def _recorded_roundings(organisation):
    """The organisation's recorded answers on how a share is rounded, oldest fact first."""
    return models.VotingRuleChoice.objects.filter(fact__reading__living_organism=organisation).exclude(
        rounding="").select_related("fact__clause").order_by("fact_id")


def _mark(row):
    # The answer on the record when a page is drawn. A form sends it back, and is only ever compared by it.
    return row.rounding_at.isoformat()


ROUNDING_SAID_ALREADY = "Nothing was recorded, because {who} that the share in clause {clause} is {way}."
ROUNDING_NOT_NEAREST = "{why} Nothing was recorded."


def rounding_refused(organisation, sent):
    """The answers in this press that are not to be recorded, each as a sentence under the fact it answers: one that
    would write over an answer given since the page was drawn, and "nearest" for a share that INTEVIA cannot count by
    it. Nothing is written."""
    # What a press on the rounding may not do, each as a sentence, with the clauses it is about: write over an answer
    # that went on the record after the page was drawn, or give an answer INTEVIA cannot count by (finding 75).
    rows = [row for row in _recorded_roundings(organisation)
            if sent.get(f"round-{row.pk}") and sent.get(f"seen-{row.pk}", "") != _mark(row)]
    said, refused = _speakers(rows), {}
    for row in rows:
        name, day = said(row, "rounding")
        refused[row.pk] = ROUNDING_SAID_ALREADY.format(who=f"{name} said on {day}" if name else "it was said before",
                                                       clause=row.fact.clause.number, way=ROUNDINGS[row.rounding])
    for entry in rounding_asked(organisation):
        if sent.get(f"round-{entry['fact']}") == "NEAREST" and entry["no_nearest"]:
            refused.setdefault(entry["fact"], ROUNDING_NOT_NEAREST.format(why=entry["no_nearest"]))
    return refused


def keep_rounding(organisation, person, sent):
    """Records how each share is rounded, as this person has just said, and gives a sentence for each one recorded.
    Only a way that INTEVIA offers for that share is taken. What ``rounding_refused`` names is passed over, and where
    nothing was chosen nothing is written."""
    kept, refused = [], rounding_refused(organisation, sent)
    for entry in rounding_asked(organisation):
        if entry["fact"] in refused:
            continue
        way = sent.get(f"round-{entry['fact']}")
        if way in entry["ask_rounding"]:
            _keep_answer(entry["fact"], "rounding", way, person)
            kept.append(ROUNDING_KEPT.format(clause=entry["clause"], way=ROUNDINGS[way]))
    return kept


OWNED = {"BOARD": "the Board’s", "MEMBERS": "the members’"}
SAID_BEFORE_NAMES = "This was said before INTEVIA kept a name for each answer."


def chosen_lines(organisation):
    """The sentences on "How your organisation votes" for what people have said about a clause: whose rule it is, and
    how its share is rounded. Each gives the person and the day, or says that it was said before INTEVIA kept a name
    for each answer."""
    rows = list(models.VotingRuleChoice.objects.filter(fact__reading__living_organism=organisation).select_related(
        "fact__clause").order_by("fact_id"))
    said = _speakers(rows)

    def said_by(row, answer):
        name, day = said(row, answer)
        return f"Said by {name} on {day}." if name else SAID_BEFORE_NAMES

    whose = owners(organisation)[1]["whose"] if any(row.whose for row in rows) else {}
    displaced = [row.fact_id for row in rows if row.whose and row.whose not in whose.get(row.fact_id, ())]
    earlier = set(models.EarlierClauseAnswer.objects.filter(
        fact_id__in=displaced, answer="whose").values_list("fact_id", flat=True)) if displaced else set()

    def taken(row):
        # What was checked since is the newer word, and the line says so: no page names two owners for one rule (finding 112).
        clause, now = f"Clause {row.fact.clause.number} ({row.fact.label.lower()})", whose.get(row.fact_id, ())
        if row.whose in now:
            return [f"{clause} is taken as {OWNED[row.whose]} rule. {said_by(row, 'whose')}"]
        first = "" if row.fact_id in earlier else "first "
        return [f"{clause} was {first}taken as {OWNED[row.whose]} rule. {said_by(row, 'whose')}"] + [
            f"{clause} is now taken as {OWNED[body]} rule, as it was checked." for body in now]

    return [line for row in rows if row.whose for line in taken(row)] + [
        _answer_line(row.fact, "rounding", row.rounding, said_by(row, "rounding"))
        for row in rows if row.rounding]


def _answer_line(fact, answer, value, credit, earlier=False):
    """One recorded answer about a clause as a sentence, with who said it."""
    verb = "was" if earlier else "is"  # An earlier answer no longer counts, so it is said in the past.
    if answer == "whose":
        return f"Clause {fact.clause.number} ({fact.label.lower()}) {verb} taken as {OWNED[value]} rule. {credit}"
    way = ROUNDINGS[value]
    said = way if way.startswith("rounded") else "rounded " + way
    return f"Clause {fact.clause.number}: the share {verb} {said}. {credit}"


def earlier_lines(organisation):
    """The answers that no longer count, newest first, each as a sentence in the past."""
    from src.intevia.services.person_names import shown_names

    rows = list(models.EarlierClauseAnswer.objects.filter(fact__reading__living_organism=organisation)
                .select_related("fact__clause").order_by("-said_at", "-pk"))
    names = shown_names(row.speaker_id for row in rows if not row.unnamed)
    lines = []
    for row in rows:
        credit = SAID_BEFORE_NAMES
        if not row.unnamed:
            at = row.said_at
            credit = f"Said by {names[row.speaker_id]} on {at.day} {at:%B %Y}."
        lines.append(_answer_line(row.fact, row.answer, row.value, credit, earlier=True))
    return lines


def _speakers(rows):
    from src.intevia.services.person_names import shown_names

    names = shown_names(person for row in rows for person in (row.whose_by_id, row.rounding_by_id))

    def said(row, answer):
        if getattr(row, f"{answer}_unnamed"):
            return "", ""
        at = getattr(row, f"{answer}_at")
        return names[getattr(row, f"{answer}_by_id")], f"{at.day} {at:%B %Y}"

    return said


HEADINGS = {"BOARD": ("When the Board votes in Discussion", "When the Board votes at a meeting"),
            "MEMBERS": ("When the members vote in Discussion", "When the members vote at a meeting")}


def meeting_cards(reading):
    """Each body's meeting rule as a card for a page, in the Board's then the members' order. Empty where none."""
    return [{"heading": HEADINGS[body][1], "lines": shown} for body in BODIES
            for shown in [meeting_lines(reading, body)] if shown]


NOBODYS = "Nobody has said whose rule this is."
NO_BOARD = "Your organisation has no Board, so INTEVIA does not count by this rule."


def _clause_line(entry):
    return f'Clause {entry["clause"]}, {entry["label"].lower()}: "{entry["said"]}"'


def no_board_lines(reading):
    return [_clause_line(entry) for entry in reading["no_board"]]


def for_organisation(organisation):
    """What Birthing shows: each body's votes in Discussion, its meeting rule kept beside them, and the gaps."""
    # An organisation with no Board has no Board's votes to show (direction 307). Its members' votes are shown instead.
    # A clause whose owner INTEVIA is not sure of is a question, and stands in nobody's rules until a person answers.
    facts, said, board, waiting = owners(organisation)
    asking, reading = read(facts, said, board), read([fact for fact in facts if fact.pk not in waiting], said, board)
    # Birthing previews new checks. It cannot borrow a general meeting's numbers.
    reading["found"] = {key: entry for key, entry in reading["found"].items()
                        if not entry.get("only_at_meeting")}
    seats = getattr(answers.kept(organisation), "board_seats", None)
    shown = []
    for body in BODIES if board else ("MEMBERS",):
        at_meeting = meeting_lines(reading, body)
        if body == "BOARD" or not board or at_meeting or any(found_body == body for found_body, _ in reading["found"]):
            shown.append({"body": HEADINGS[body][0], "lines": lines(reading, body, size=seats if body == "BOARD" else None),
                          "meeting": HEADINGS[body][1] if at_meeting else "", "meeting_lines": at_meeting})
    # Meeting-only gaps are already shown with their clause on the meeting page.
    shown_meeting_gaps = {(entry["fact"], entry["line"]) for (body, _), entries in reading["meeting"].items()
                          if body == "BOARD" for entry in entries if entry["where"] == "MEETING" and entry.get("why")}
    gaps = [gap for gap in reading["gaps"] if gap["body"] != "BOARD" or
            (gap["fact"], gap["line"]) not in shown_meeting_gaps]
    for gap in gaps:
        gap["shown"] = f'{BODIES[gap["body"]]}: {gap["label"].lower()}, clause {gap["clause"]}, {(BOARD_WHERE if gap["body"] == "BOARD" else WHERE)[gap["where"]]}: "{gap["said"]}"'
    half = (f"With {seats} people on your Board, more than half is {seats // 2 + 1}." if seats and board else "")
    copy = constitution_import.approved(organisation) if board else None
    ties = essential_answers.casting(copy.clauses.filter(left_out_note="").order_by("position"), essential_answers.answers(organisation, copy)) if copy else []
    # A clause that speaks of abstaining is not followed until a person has answered for it, and Birth says so beside the line.
    speaks = [clause.number for clause in copy.clauses.filter(left_out_note="", words__icontains="abst").order_by("position")] if copy else []
    for line in (line for body in shown[:1] for line in body["lines"]):
        if speaks and line["key"] == "abstain" and line["source"] == USUAL:
            line["note"] = (f"Clause {speaks[0]} speaks of abstaining." if len(speaks) == 1 else "Your constitution speaks of abstaining.") + \
                " INTEVIA asks you about it before voting is switched on"
    return {"bodies": shown, "gaps": gaps, "half": half, "reading": reading, "ties": ties,
            "unsure": [dict(entry, choices=list(BODIES.items()) if board else [],
                            answer="" if entry["fact"] in waiting else entry["body"]) for entry in asking["unsure"]],
            "no_board": no_board_lines(asking), "no_board_why": NO_BOARD,
            "ask_rounding": [dict(entry, ways=[(way, ROUNDINGS[way].capitalize()) for way in entry["ask_rounding"]])
                             for entry in asking["ask_rounding"]],
            "from_constitution": bool(reading["found"] or reading["meeting"]), "no_meeting_vote": "" if meetings_open() else NO_MEETING_VOTE}


# The founder says the rule is right (direction 196, capture XF; ruling XF1: the reader's grammar is not repaired).
# INTEVIA reads, and its reading is a suggestion. What main is sent is what a named person said, beside the whole
# clause, and nothing else. Two lines are checked for each body: how many must take part (with its share, where
# the rule is a number or a share), and what counts as carried (with what it is counted from).
CHECKED_LINES = ("take_part", "carried")
REQUIRED = tuple((body, line) for body in BODIES for line in CHECKED_LINES)
ASK_SEVERAL = "INTEVIA found more than one rule here, so it asks you."
ASK_UNREAD = "INTEVIA could not read this rule, so it asks you."
ASK_WHOSE = "INTEVIA could not tell whose rule this is, so it asks you."
ASK_BASE = "INTEVIA could not read what this is counted from, so it asks you."
NOT_FOUND = "INTEVIA found nothing in your constitution about this."
NO_CLAUSE = ("A rule that differs from INTEVIA's usual rule is said beside the clause it comes from. "
             "Choose the clause, or record your organisation's own rules by hand.")
NOT_CHECKED = ("Voting is not switched on. INTEVIA follows a rule only after a person who knows your constitution "
               "says it is right. Still to be checked: {lines}. Check them from How your organisation votes.")
SOMETHING_ELSE = ("INTEVIA does not hold this rule yet. Voting waits for this line. Ask INTEVIA Support, who can "
                  "say when it will.")
# How many must agree, as a person chooses it (addition A to direction 196): the words, then main's own share.
AGREE = (("MAJORITY", "More than half", None), ("3/5", "At least three fifths (60%)", (3, 5)),
         ("2/3", "At least two thirds", (2, 3)), ("3/4", "At least three quarters (75%)", (3, 4)),
         ("ALL", "Everyone", (1, 1)), ("PERCENT", "Another percentage", None),
         ("OTHER", "Our rule is something else", None))
_ABOUT = re.compile(r"quorum|majorit|\bvot(?:e|es|ed|ing)\b|\bdecisions?\b|\bresolutions?\b|\bcounted\b|\bagreed\b",
                    re.IGNORECASE)
_OF_BOARD = re.compile(r"trustees?|directors?|\bboard\b|committee", re.IGNORECASE)
_OF_MEMBERS = re.compile(r"(?<!board )\bmembers(?:hip)?\b(?! of the (?:board|committee))", re.IGNORECASE)
_RULE_KEYS = {"take_part": ("quorum_form", "quorum_value"), "carried": ("threshold", "numerator", "denominator", "threshold_base")}


def required(organisation):
    # The lines to check: those of the bodies that the organisation has.
    bodies = bodies_of(organisation)
    return tuple(key for key in REQUIRED if key[0] in bodies)


def clause_words(clause):
    """The whole clause's exact words as they stand on the approved copy: every sentence of it."""
    return (clause.words or "").strip()


def about(clause):
    """The sentences of a clause that speak of a quorum, a majority, a vote or how it is counted."""
    return [part.strip() for part in re.split(r"(?<=[.;:])\s+|\n+", clause_words(clause)) if _ABOUT.search(part)]


def usual_rule(line):
    """INTEVIA's usual rule for one line, in main's own values."""
    return {key: USUAL_VALUES[key] for key in _RULE_KEYS[line]}


def rule_of(line, sent):
    """Main's own values for one line, from what a person said. ValueError where INTEVIA does not hold it.

    The kinds are those the page for rules by hand has, with addition A's choices for how many must agree, and
    a number or a share, whichever is greater, which main holds for a clause (migration 0219).
    """
    if line == "take_part":
        form, value = sent.get("quorum_form"), sent.get("quorum_value")
        share = {key: sent.get(key) for key in SHARE_KEYS if sent.get(key) is not None}
        if form == "MAJORITY" and value is None and not share:
            return {"quorum_form": "MAJORITY", "quorum_value": None}
        if type(value) is not int or form not in ("ABSOLUTE", "PERCENT") or not 1 <= value <= (100 if form == "PERCENT" else 999):
            raise ValueError("How many must take part is more than half, a number of people or a percentage.")
        if not share:
            return {"quorum_form": form, "quorum_value": value}
        top, bottom, way = (share.get(key) for key in SHARE_KEYS)
        if (form != "ABSOLUTE" or type(top) is not int or type(bottom) is not int or not 1 <= top < bottom <= 100
                or way not in ROUNDINGS or (way == "NEAREST" and bottom % 2 == 0)):
            raise ValueError("A number or a share needs a number of people, a share, and how the share is rounded.")
        return {"quorum_form": form, "quorum_value": value, **dict(zip(SHARE_KEYS, (top, bottom, way)))}
    if line == "carried":
        part = (sent.get("numerator"), sent.get("denominator"))
        if sent.get("threshold_base") not in BASE_WORDS:
            raise ValueError("Say what it is counted from.")
        if sent.get("threshold") == "MAJORITY" and part == (None, None):
            return {"threshold": "MAJORITY", "numerator": None, "denominator": None, "threshold_base": sent["threshold_base"]}
        named = part in [share for _, _, share in AGREE if share]
        percent = type(part[0]) is int and part[1] == 100 and 51 <= part[0] <= 100
        if sent.get("threshold") != "FRACTION" or not (named or percent):
            raise ValueError(SOMETHING_ELSE)
        return {"threshold": "FRACTION", "numerator": part[0], "denominator": part[1], "threshold_base": sent["threshold_base"]}
    raise ValueError("Unknown line.")


def provisions_of(line, rule):
    """Main's settings for one checked rule: each is one provision of a clause."""
    if line == "take_part":
        form, value = rule["quorum_form"], rule["quorum_value"]
        # Main counts fewer than three people, or a share below 51%, only for a clause and only with its own
        # waive_minimum (0074 l.114, 0075 l.71). His rulings WV2 and WV3 stand: main still asks for three.
        waive = (form == "ABSOLUTE" and value < 3) or (form == "PERCENT" and value < 51)
        # The order main's record already has for rules sent before direction 196: the share, then its number.
        share = [("CQPT_SHARE", {key: rule[key] for key in SHARE_KEYS})] if rule.get(SHARE_KEYS[1]) else []
        return share + [("CQPT", {"quorum_form": form, "quorum_value": value, "waive_minimum": waive})]
    return [("BASE", {"threshold_base": rule["threshold_base"]}),
            ("CQT", {key: rule[key] for key in ("threshold", "numerator", "denominator")})]


def _read_rule(reading, body, line):
    # What INTEVIA read for one line, as main's values: the suggestion. None where it read no whole rule.
    entry = reading["found"].get((body, line))
    if entry is None:
        return None
    rule = {key: value for key, value in entry["value"].items() if key in _RULE_KEYS[line]}
    if line == "take_part":
        rule.update((reading["found"].get((body, "share")) or {}).get("value") or {})
    else:
        base = reading["found"].get((body, "base"))
        if base is None:
            return None  # A share with nothing read of what it is counted from is asked, never filled in.
        rule.update(base["value"])
    try:
        return rule_of(line, rule)
    except ValueError:
        return None


def clauses_to_name(organisation):
    """Every clause of the approved copy a rule can be said beside, in the copy's order."""
    copy = constitution_import.approved(organisation)
    return [] if copy is None else [clause for clause in copy.clauses.order_by("position")
                                    if clause_words(clause) and not clause.left_out_note]


def suggested(organisation):
    """For each body and line: the clauses that speak of it, whole, and what INTEVIA would do. Never sent.

    ``rule`` is the suggestion, or None where the person is asked with nothing chosen: a clause with more than
    one sentence about a quorum, a majority or a vote; a rule INTEVIA could not read whole; a clause of one
    body under another body's heading; more than one clause for the line. ``ask`` says which. ``read`` is what
    INTEVIA read all the same, with its clause, for the page to say and the person to choose. Where INTEVIA
    found nothing, ``clauses`` is empty and the suggestion is its usual rule, so a rule the reader missed is seen.
    """
    # Use the same owners as the voting page. Unplaced facts still need a card on which to ask.
    kept, choices, board, nobodys = owners(organisation)
    clause_of = {fact.pk: fact.clause for fact in kept}
    reading, made = read(kept, choices, board), {}
    for body, line in REQUIRED:
        lines = (line, "share") if line == "take_part" else (line, "base")
        entries = [entry for (found_body, found_line), entry in reading["found"].items()
                   if found_body == body and found_line in lines]
        entries += [entry for entry in reading["gaps"] + reading["unsure"] if entry["body"] == body and entry["line"] in lines]
        if body != "BOARD":
            entries += [entry for key in lines for entry in reading["meeting"].get((body, key), [])]
        else:
            entries = [entry for entry in entries if entry["where"] != "MEETING" or entry.get("unsure")]
            # One clause may give a meeting's rule in one sentence and another way of deciding in the next. It is asked.
            entries = entries or [entry for key in lines for entry in reading["meeting"].get((body, key), [])
                                  if board_clause_applies(clause_of[entry["fact"]], line, said=True)]
        # A clause with no owner yet is a possibility for either body. An otherwise empty card must ask about
        # it too, even if neither the sentence nor the heading names a body (finding 314).
        entries = entries or [entry for entry in reading["unsure"] if entry["fact"] in nobodys and entry["line"] in lines]
        clauses = list({clause.pk: clause for clause in (clause_of.get(entry.get("fact")) for entry in entries)
                        if clause is not None}.values())
        # The older reading lists members’ meeting numbers for reference.
        # A new Discussion check may cite only a rule that applies here.
        meetings = []
        if body == "BOARD":
            meetings = list({clause_of[e["fact"]].pk: clause_of[e["fact"]] for key in lines
                             for e in reading["meeting"].get((body, key), [])
                             if e["where"] == "MEETING" and e["fact"] in clause_of}.values())
        if body == "MEMBERS":
            meetings = [clause for clause in clauses if not board_clause_applies(clause, line)]
            clauses = [clause for clause in clauses if clause not in meetings]
        if not clauses:
            made[(body, line)] = {"clauses": [], "meetings": meetings, "rule": usual_rule(line), "ask": "", "ask_whose": False, "found": False, "read": None, "read_clause": None}
            continue
        source = clause_of.get((reading["found"].get((body, line)) or {}).get("fact"))
        selected = reading["found"].get((body, line)) or {}
        rule = _read_rule(reading, body, line) if source in clauses and not selected.get("only_at_meeting") else None
        ask = ""
        # Whose rule it is, is asked whatever else is asked (finding 111).
        ask_whose = any(entry.get("unsure") for entry in entries) or any(
            _OF_BOARD.search(both) and _OF_MEMBERS.search(both)
            for both in (f"{clause.heading} {clause_words(clause)}" for clause in clauses))
        if len(clauses) > 1 or any(len(about(clause)) > 1 for clause in clauses):
            ask = ASK_SEVERAL
        elif ask_whose:
            ask = ASK_WHOSE
        elif rule is None:
            ask = ASK_BASE if line == "carried" and (body, "carried") in reading["found"] else ASK_UNREAD
        made[(body, line)] = {"clauses": clauses, "rule": None if ask else rule, "ask": ask, "ask_whose": ask_whose, "found": True,
                              "whose_before": sorted({(fact.clause.number, choices["at_birth"][fact.pk]) for fact in kept
                                                      if fact.pk in choices["at_birth"]
                                                      and fact.clause_id in {clause.pk for clause in clauses}
                                                      and (fact.key == "quorum") == (line == "take_part")}),
                              "read": rule if ask and source is not None else None, "read_clause": source}
    return made


TURN_TAKEN = ("Someone is changing how your organisation votes, or switching voting on, at this moment. "
              "Nothing was changed. Read the page again, then press.")


def taking_turns(organisation):
    """One press at a time on how an organisation votes: saying a rule is right, and switching voting on.

    Main's settings command is a transaction of its own and cannot run inside another, so this is a lock of the
    connection, by the organisation, held from the first read to main's answer (core/one_press.py). It is tried
    once and never waited for: a press that finds it taken changes nothing. A holder may take it again.
    """
    return one_press.hold("voting-rules:" + str(organisation.organism_id), TurnTaken)


class TurnTaken(Exception):
    """Another press on how this organisation votes is not finished."""


def _write_check(organisation, **said):
    with taking_turns(organisation):
        return models.VotingRuleCheck.objects.create(living_organism=organisation, **said)


def shown_before_on(organisation, board_uuid, settings, named=None):
    """How votes will be counted once voting is on, as the Board's page says it beside the press, and its mark.

    The press sends the mark back: voting goes on by what the person was shown, or not at all (direction 209).
    """
    left = to_check(organisation)
    held, shown = as_switched_on(organisation, board_uuid, settings), []
    for body in () if left else bodies_of(organisation):
        rule, who = main_counts_by(held, body, board_uuid, named), WHO[body]
        shown.append({"body": BODIES[body], "lines": [
            f"{label}: {part_words(part, rule, who)}." for part, label in LABELS if part != "base"
            and not (body == "BOARD" and part == "take_part" and rule["quorum_form"] == "NO_FLOOR")]})
    answer = essential_answers.latest(organisation)
    return shown, sha256(repr((shown, left, answer and answer.pk)).encode()).hexdigest()[:24]


def asked_of(organisation, board_uuid, settings, seated, named=None):
    """Show the minimum to take part, or the votes needed to agree where there is no separate minimum.

    It is no part of the mark above. A trustee seated meanwhile changes this sentence and no rule, so the press stands."""
    if seated < 3 or to_check(organisation):
        return ""
    rule = main_counts_by(as_switched_on(organisation, board_uuid, settings), "BOARD", board_uuid, named)
    line = "carried" if rule["quorum_form"] == "NO_FLOOR" else "take_part"
    return example(line, _own(line, rule), seated)


def say(organisation, person, body, line, rule, clause=None):
    """Keep that a named person says this is the rule, beside the whole clause as it stands. Returns the check.

    The rule is the person's, whether they pressed "Yes, this is our rule" on INTEVIA's suggestion or changed it.
    With no clause, only INTEVIA's usual rule can be said right: "INTEVIA found nothing. Its usual rule is more
    than half. Is that right?"
    """
    if (body, line) not in REQUIRED or person is None:
        raise ValueError("Unknown rule.")
    rule = rule_of(line, rule)
    if clause is None and rule != usual_rule(line):
        raise ValueError(NO_CLAUSE)
    if clause is not None:
        copy = constitution_import.approved(organisation)
        if copy is None or clause.reading_id != copy.pk or clause.left_out_note or not clause_words(clause):
            raise ValueError("That clause is not in your organisation's approved copy.")
        if not board_clause_applies(clause, line):
            raise ValueError(MEETING_ONLY)
    return _write_check(
        organisation, body=body, line=line, clause=clause, rule=rule, checked_by=person,
        clause_number=clause.number if clause else "", clause_words=clause_words(clause) if clause else "")


def say_something_else(organisation, person, body, line, clause=None):
    """Keep that a person says their rule is one INTEVIA does not hold. Voting then waits for that line."""
    if (body, line) not in REQUIRED or person is None:
        raise ValueError("Unknown rule.")
    if clause is not None and not board_clause_applies(clause, line):
        raise ValueError(MEETING_ONLY)
    return _write_check(
        organisation, body=body, line=line, clause=clause, rule={"something_else": True}, checked_by=person,
        clause_number=clause.number if clause else "", clause_words=clause_words(clause) if clause else "")


def review_marks(organisation, carried=True):
    """What the Board's review of the copy marked as copied wrongly: the review, and each clause's parts by its key.

    With ``carried`` only a review whose vote has carried is given: until then the copy's words stand (WF1).
    """
    from core import service_project_review as review

    project = models.ServiceProject.objects.filter(
        living_organism=organisation, template_key=review.ConstitutionReview.key).select_related("circle").order_by("-pk").first()
    if project is None:
        return None, {}
    asked = review.latest(project)
    if carried and not (asked and asked["result"] and asked["result"]["carried"]):
        return project, {}
    return project, {row.about_id: list(row.answers["clauses"].values())
                     for row in project.activities.all() if (row.answers or {}).get("clauses")}


def corrected_words(clause, parts):
    """The whole clause as the Board corrected it: each part marked as copied wrongly, with its right words."""
    words = clause_words(clause)
    for part in parts or ():
        entered, right = (part.get("entered") or "").strip(), (part.get("right") or "").strip()
        words = words.replace(entered, right) if entered and entered in words else "\n".join(filter(None, (words, right)))
    return words


_CASTING = re.compile(r"\b(?:casting|deciding|second)\s+vote\b", re.IGNORECASE)


def casting_note(organism_uuid):
    """For equal votes: names the clauses in the approved copy of the constitution that speak of a casting vote, and
    says that INTEVIA used none. It looks for the words and does not judge what they allow. "" where there is no such
    copy or no such clause."""
    organisation = models.LivingOrganism.objects.filter(organism_id=organism_uuid).first()
    copy = constitution_import.approved(organisation) if organisation else None
    if copy is None:
        return ""
    right = review_marks(organisation)[1]
    found = [clause.number for clause in copy.clauses.order_by("position") if _CASTING.search(corrected_words(clause, right.get(clause.pk)))]
    if not found:
        return ""
    named = ", ".join(found[:-1]) + (" and " if len(found) > 1 else "") + found[-1]
    return (f"Clause{'' if len(found) == 1 else 's'} {named} of your constitution {'speaks' if len(found) == 1 else 'speak'} of a casting "
            "vote. INTEVIA cannot use one yet, and used none here.")


def _by_the_boards_vote(organisation, project, right):
    """Where the Board's own vote corrected a clause and carried its rule to main, that vote is the check (WF1).

    The rule is the one the vote carried (core/corrected_rules.py, migration 0207), said in the Topic the Board
    read beside the corrected words. Nothing is written here: the check is given as it stands on main's record.
    """
    vote = project.rule_votes.order_by("-pk").first() if project is not None and right else None
    if vote is None:
        return {}
    board, made = str(project.circle.circle_uuid), {}
    for clause in models.ConstitutionClause.objects.filter(pk__in=right):
        held = {law["setting"]: law["value"] for law in (vote.patch.get("changes") or {}).get("provisions", [])
                if law.get("provision") == clause.number and law.get("body") == board and law.get("decision") == "ALL_DECISIONS"}
        for line, rule in (("take_part", {**held.get("CQPT", {}), **held.get("CQPT_SHARE", {})}),
                           ("carried", {**held.get("CQT", {}), **held.get("BASE", {"threshold_base": "VOTES_CAST"})})):
            if (line == "take_part" and "CQPT" in held) or (line == "carried" and "CQT" in held):
                if not board_clause_applies(clause, line, corrected_words(clause, right[clause.pk])):
                    continue
                try:
                    said = rule_of(line, rule)
                except ValueError:
                    continue
                check = models.VotingRuleCheck(living_organism=organisation, body="BOARD", line=line, clause=clause, rule=said,
                                               clause_number=clause.number, clause_words=corrected_words(clause, right[clause.pk]),
                                               checked_at=vote.sent_at)
                check.by_vote = True
                made[("BOARD", line)] = check
    return made


def _newest(organisation):
    newest = {}
    for row in models.VotingRuleCheck.objects.filter(living_organism=organisation, line__in=CHECKED_LINES).select_related(
            "clause", "checked_by__credential").order_by("pk"):
        newest[(row.body, row.line)] = row
    return newest


def checked(organisation):
    """The check that stands for each body and line: the newest, unless its clause's words have changed since.

    A check falls away, and the rule is asked again, when the clause it was said beside reads differently now,
    is left out, or belongs to a copy that is no longer the approved one. A line whose newest word is "our rule
    is something else" has no check that stands: voting waits for it.
    """
    copy = constitution_import.approved(organisation)
    # A clause the Board has corrected reads as its right words from the day that vote carried (WF1). A check said
    # beside the copied words falls away with them, and the Board's own vote is then the check.
    project, right = review_marks(organisation)
    # A rule once said for a Board stays on the record, and counts for nothing where there is no Board (finding 113).
    bodies = bodies_of(organisation)
    standing = {key: row for key, row in _newest(organisation).items() if key[0] in bodies and not row.rule.get("something_else") and (
        row.clause_id is None or (copy is not None and row.clause.reading_id == copy.pk and not row.clause.left_out_note
                                  and corrected_words(row.clause, right.get(row.clause_id)) == row.clause_words
                                  and (key[0] != "BOARD" or board_clause_applies(row.clause, key[1], row.clause_words))))}
    return {**_by_the_boards_vote(organisation, project, right), **standing}


def waiting(organisation):
    """The lines whose newest word is that the rule is something else. INTEVIA does not hold it; Support is offered."""
    bodies = bodies_of(organisation)
    return [key for key, row in _newest(organisation).items() if key[0] in bodies and row.rule.get("something_else")
            and (key[0] != "BOARD" or row.clause_id is None or board_clause_applies(row.clause, key[1]))]


def to_check(organisation):
    """The lines still to be checked before voting can be switched on. Empty where INTEVIA read no constitution.

    An organisation with no approved copy has nothing INTEVIA read: its rules are INTEVIA's usual ones or the
    Organisation Coordinator's own, recorded by hand, which are a person's word already.
    """
    if constitution_import.approved(organisation) is None:
        return []
    standing = checked(organisation)
    return [key for key in required(organisation) if key not in standing]


def not_checked_words(left):
    return NOT_CHECKED.format(lines="; ".join(f"{BODIES[body]}, {dict(LABELS)[line].lower()}" for body, line in left))


# What a person said and what main counts by are one rule (direction 206). One comparison, by everything main counts
# by (public.cq_count_decision, migrations 0075 and 0219), for both roads that switch voting on, for the page a
# member reads and for an election rule.
COUNTED = {"take_part": ("quorum_form", "quorum_value", *SHARE_KEYS), "carried": ("threshold", "numerator", "denominator"),
           "base": ("threshold_base",), "abstain": ("abstention",)}
TWO_RULES = "Voting is not switched on. INTEVIA holds two different rules for one vote. Say which is right."


def board_defaults(values, named):
    """Only unnamed Board fields follow the Board's Discussion default."""
    if "base" not in named:
        values["threshold_base"] = "ELIGIBLE"
    if values["threshold_base"] == "ELIGIBLE" and "take_part" not in named:
        values.update(quorum_form="NO_FLOOR", quorum_value=None)


def main_counts_by(settings, body, board_uuid, named=None):
    """The rule main would really use for one body's votes: every clause for that body, laid over the general settings.

    Main's own steps (cq_applicable and cq_scoped_settings, migration 0074). A clause for all boards is for the
    members' votes too: main lays it over both.
    """
    bodies = ("ALL_BOARDS", str(board_uuid) if body == "BOARD" else "LO")
    values = {**USUAL_VALUES, **dict.fromkeys(SHARE_KEYS), **{key: settings[key] for key in USUAL_VALUES if key in settings}}
    cited = set()
    for law in settings.get("provisions", []):
        if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS" and law.get("body") in bodies:
            values.update({key: value for key, value in law["value"].items() if key in values})
            cited.update(part for part, keys in COUNTED.items() if keys[0] in law["value"])
    # Old callers comparing stored settings continue to get the stored values.
    # Display of a Board's Discussion vote has the actual names from the settings record.
    if body == "BOARD" and named is not None:
        board_defaults(values, set(named) | cited)
    return values


def rules_differ(one, other):
    """Which parts of two rules count a vote differently: "take_part", "carried", "base", "abstain".

    A part is compared where both hold it. Three quarters and 75 in 100 are the same share.
    """
    apart = []
    for part, keys in COUNTED.items():
        if keys[0] not in one or keys[0] not in other:
            continue
        a, b = ([rule.get(key) for key in keys] for rule in (one, other))
        same = a == b or (part == "carried" and a[0] == b[0] == "FRACTION" and a[1] * b[2] == b[1] * a[2])
        if not same:
            apart.append(part)
    return apart


def said_rule(check):
    """A check as main counts by it. What a person never said about abstaining is INTEVIA's usual rule."""
    return check.rule if check.line == "take_part" else {"abstention": USUAL_VALUES["abstention"], **check.rule}


def as_switched_on(organisation, board_uuid, settings):
    """The settings main would hold once voting is on: these, with each checked rule laid over its own body."""
    said = [(key, row) for key, row in sorted(checked(organisation).items()) if row.clause_id is not None]
    return {**settings, **essential_answers.settings(organisation),
            "provisions": _kept(settings, board_uuid) + _cited(said, board_uuid, {})}


def differences(organisation, board_uuid, settings):
    """Where main, by these settings, would count a vote by a rule other than the one a person said is right.

    One row for each body and each part that differs: "take_part", "carried" (with what it is counted from) or
    "abstain". Empty where nobody has said a rule, as where there is no approved copy: rules by hand are then
    themselves the person's word.
    """
    rows = []
    standing = checked(organisation)
    extras = essential_answers.settings(organisation)
    for body, line in REQUIRED:
        check = standing.get((body, line))
        if check is None:
            continue
        said, used = said_rule(check), main_counts_by(settings, body, board_uuid)
        if line == "carried":
            said = {**said, **extras}
        apart = rules_differ(said, used)
        for part in ("take_part", "carried", "abstain"):
            if part in apart or (part == "carried" and "base" in apart):
                rows.append({"body": body, "line": line, "part": part, "said": said, "used": used, "check": check})
    return rows


def part_words(part, rule, who="people"):
    """One part of a rule as a person says it."""
    if part == "abstain":
        return words({**USUAL_VALUES, "abstention": rule["abstention"]})["abstain"].rstrip(".")
    return rule_words(part, rule, who).rstrip(".")


def say_recorded(organisation, person, check, part, rule):
    """Keep that a named person says the rule recorded by hand is the right one, in place of an earlier check.

    A rule by hand has no clause: it is main's general setting, and nothing is cited for it. Where only
    abstaining differs, the check keeps its rule and its clause.
    """
    if part == "abstain":
        kept, clause = {**check.rule, "abstention": rule["abstention"]}, check.clause
    else:
        keys = COUNTED["take_part"] if part == "take_part" else COUNTED["carried"] + COUNTED["base"]
        kept = {key: rule.get(key) for key in keys if key not in SHARE_KEYS or rule.get(key) is not None}
        clause = None
        if part == "carried":
            kept["abstention"] = said_rule(check)["abstention"]
    return _write_check(
        organisation, body=check.body, line=check.line, clause=clause, rule=kept, checked_by=person,
        clause_number=check.clause_number if clause else "", clause_words=check.clause_words if clause else "")


def rule_words(line, rule, who="people"):
    """One checked or suggested rule as a person says it, with what a majority is counted from beside it."""
    if line == "take_part":
        return discussion_minimum({**USUAL_VALUES, **rule}, who)
    base = "all the trustees" if who == "trustees" and rule["threshold_base"] == "ELIGIBLE" else BASE_WORDS[rule["threshold_base"]].lower()
    return f"{carried_words(rule)}, counted from: {base}"


def example(line, rule, size, who="trustees"):
    """A worked example for a body of this size, by main's own counting and no second sum here.

    Every number comes from public.cq_count_decision, the function that settles a ballot (migration 0075, as
    0219 left it). Where main asks for three people to take part and the rule alone gives fewer, both are said.
    """
    from src.intevia.services import discussion

    if not size or (line == "take_part" and rule.get("quorum_form") == "NO_FLOOR"):
        return ""
    if size < 3:
        if who == "trustees":
            from src.intevia.services.decision_words import BOARD_MINIMUM
            return BOARD_MINIMUM
        return f"With {size} {who}, INTEVIA holds no vote. It asks for at least three people who can vote."
    if line == "take_part":
        rules = dict(USUAL_VALUES)
        for _, value in provisions_of(line, rule):
            rules.update(value)
        if who == "trustees":
            # Match cq_board_rules for this example only. Three seats are not three answers.
            rules["waive_minimum"] = True
        row = discussion._rows(
            "SELECT (public.cq_count_decision(%s::jsonb,%s,%s,0,0)->>'required')::int AS asked,"
            " (public.cq_count_decision(%s::jsonb,%s,%s,0,0)->>'required')::int AS own",
            [json.dumps(rules), size, size, json.dumps(dict(rules, waive_minimum=True)), size, size])[0]
        said = f"With your {size} {who}, {row['asked']} must take part."
        if row["asked"] != row["own"]:
            said += (f" Your rule alone gives {row['own']}. INTEVIA asks for at least three people to take part, "
                     f"so it uses {row['asked']}.")
        return said
    rules = dict(USUAL_VALUES, quorum_form="NO_FLOOR", waive_minimum=True, **rule)
    row = discussion._rows(
        "SELECT min(y) AS agree FROM generate_series(0,%s) y"
        " WHERE public.cq_count_decision(%s::jsonb,%s,y,%s-y,0)->>'kind'='QUALIFIED'",
        [size, json.dumps(rules), size, size])[0]
    if row["agree"] is None:
        return ""
    voting = "" if rule["threshold_base"] == "ELIGIBLE" else f"if all {size} vote, "
    return f"With your {size} {who}, {voting}{row['agree']} must agree."


def used_example(line, rule, used, size, who="trustees"):
    """The worked example beside a rule, always by the rule main would really use, and saying so where that is another."""
    if "take_part" in rules_differ(rule, used) if line == "take_part" else {"carried", "base"} & set(rules_differ(rule, used)):
        return " ".join(filter(None, (f"INTEVIA would count by another rule, recorded by hand: {part_words(line, used, who)}.",
                                      example(line, _own(line, used), size, who))))
    return example(line, _own(line, rule), size, who)


def _own(line, rule):
    return {key: rule.get(key) for key in _RULE_KEYS[line] + (SHARE_KEYS if line == "take_part" else ()) if key in rule}


def _law(credential, org):
    # The constitution's own words as law, where they are on the record: main cites a clause of a law in force.
    binding = constitution_words.names(org)["binding"]
    rows = library_laws.our_laws(credential=credential, organism_uuid=org)["laws"]
    row = next((law for law in rows if not law["inherited"] and str(law["binding"]) == str(binding)), None)
    return {"binding": str(binding), "version": row["version"]} if row else None


def _kept(current, board_uuid):
    # The clauses main holds that are not the checked lines' own.
    ours = {(setting, body) for setting in ("CQPT", "CQPT_SHARE", "CQT", "BASE") for body in ("LO", str(board_uuid))}
    return [row for row in current.get("provisions", []) if (row.get("setting"), row.get("body")) not in ours
            or row.get("decision") != "ALL_DECISIONS"]


def _cited(said, board_uuid, law):
    return [{**law, "provision": row.clause_number, "body": str(board_uuid) if body == "BOARD" else "LO",
             "decision": "ALL_DECISIONS", "stage": "VOTE",
             "denominator": "Those who may vote on the Board" if body == "BOARD" else "Members who may vote",
             "setting": setting, "value": value}
            for (body, line), row in said for setting, value in provisions_of(line, row.rule)]


def changes(credential, organisation, board_uuid, current):
    """The patch for cq.change_settings that makes main's settings follow the rules a person has said are right.
    Empty where nothing differs.

    Each checked rule is one of main's provisions citing its clause, for its own body. Main cites a clause of a law in
    force, so the constitution's words must be on the record first: without them NeedsRecord is raised and
    nothing is sent (direction 148).
    """
    # What is sent is what a named person said, never what INTEVIA read (direction 196, capture XF). Nothing
    # is read here: the reading only fills in the suggestion a person checks (suggested, above).
    said = [(key, row) for key, row in sorted(checked(organisation).items()) if row.clause_id is not None]
    kept, cited = _kept(current, board_uuid), []
    if said:
        law = _law(credential, organisation.organism_id)
        if law is None:
            raise NeedsRecord(NEEDS_RECORD)
        cited = _cited(said, board_uuid, law)
    return {} if kept + cited == current.get("provisions", []) else {"provisions": kept + cited}
