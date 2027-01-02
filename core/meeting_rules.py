"""Board meeting terms. Never substitute the Discussion settings."""
import hashlib
import json
import re

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from core import models, voting_rules as voting, board_confirmation
from core.founding import constitution_import, constitution_words
from src.intevia.services import constitution_reader as reader, discussion
from src.intevia.services.clock import database_now
from src.intevia.services.organism_command_support import _lock_registered_organism


class Refused(ValueError):
    """Nothing has changed. Read the current record before trying again."""


USUAL = {
    "quorum": {"quorum_form": "NO_FLOOR", "quorum_value": None},
    "majority": {"threshold": "MAJORITY", "threshold_base": "ELIGIBLE",
                 "numerator": None, "denominator": None},
    "lead": {"order": "OFFICES", "minutes": 0},  # Capture AOW. A constitution that says who leads goes first.
    "casting": {"holder": "NONE"},
    "abstention": False,
    "duration": {"hours": 12},
    "format": "In person or remotely",
    "notice": "The caller gives notice separately",
}
TIE = re.compile(r"casting|second vote|deciding vote|equal|\btie[ds]?\b|ayes and noes|same number|evenly divided"
                 r"|deadlock|\bsplit\b|balanced|final say|(?:additional|extra|further) vote", re.I)
TOPICS = {
    "quorum": r"\bquorum\b|minimum attendance|must be present",
    "majority": r"majority|unanim|two.thirds|three.quarters|more than half|\d+\s*%|votes? (?:in favour|required)",
    "notice": r"\bnotice\b",
    "format": r"remotely|electronic|video|in person|physical presence|telephone",
    "duration": r"last (?:for )?|duration|adjourn|hours? long",
    "abstention": r"abstain|abstention",
}
# Rules that never use the usual word for their subject. INTEVIA does not read them. It must not take them for silence.
_SOME = (r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|half|(?:one |a |two )?(?:third|quarter)s?|all|both|every)"
         r"(?: of)?(?: (?!and\b|or\b)[\w-]+){0,2} (?:trustees?|directors?|them|persons?|people)\b")
_NOT_NAMED = {
    "quorum": re.compile(rf"^(?!.*\b(?:in office|remain\w*|notice|writing|written|signed|must act in|shall act in)\b)(?=.*\b(?:meetings?|business|act|decisions?|discussions?)\b)"
                         rf"(?=.*\b(?:attend\w*|present|gather\w*|without|fewer than|less than|valid|competent|unless|only (?:if|when|where|with))\b)"
                         rf".*\b{_SOME}", re.I),
    "majority": re.compile(rf"^(?=.*\b(?:decisions?|motions?|questions?|resolutions?|matters?|carried)\b).*(?:\bconsensus\b|\bnem\.? con\b"
                           rf"|\bgreater number\b|\bmore\b.*\bthan against\b|\b(?:any|no|a|one) (?:trustee|director) (?:objects|disagrees|dissents)\b"
                           rf"|\b(?:agreement|consent|approval|assent|support) (?:of|from) {_SOME}"
                           rf"|\b{_SOME} (?:must |shall |have to |has to )?(?:agree|consent|approve|assent|support|vote|say yes)\b)", re.I),
}
_NOT_NAMED_LEAD = re.compile(r"\bin the chair\b|\bturns? to chair\b|\b(?:takes?|hosts?|directs?|facilitates?|oversees?|guides?)\b[^.;]*"
                             r"\b(?:the|each|every|all|any) meetings?\b(?<!of the meeting)"
                             r"|\bmeetings?\b[^.;]*\b(?:hosted|directed|facilitated|overseen|guided)\b", re.I)
_ABOUT_MEETINGS = re.compile(r"\bmeet(?:s|ings?)?\b|\bdecisions?\b|\bquorum\b|\bvot(?:e|es|ing)\b|\bchair", re.I)
_IN_HEADING = {"quorum": re.compile(r"\bquorum\b", re.I), "majority": re.compile(r"\bmajorit", re.I), "casting": TIE,
               "lead": re.compile(r"chairing|who leads|who chairs|presiding", re.I)}
BOARD = re.compile(r"\b(board|trustees?|directors?)\b", re.I)
OTHER = re.compile(r"working group|committee|general meeting|members[’']? meeting|meetings? of (?:the )?members", re.I)
# A vocabulary of general headings avoids treating an unrecognised subject as unlimited.
GENERAL = set("""the of at a and or by for in charity trustees trustee directors director board meetings meeting
               decisions decision votes vote voting on taking quorum majority casting rules how are made is to
               make about chairing chair who leads proceedings conduct business appointment presiding officers
               outside both resolutions notice holding calling""".split())


def general(heading):
    return set(re.findall(r"[a-z]+", heading.lower())) <= GENERAL


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, cls=DjangoJSONEncoder).encode()).hexdigest()


def board_for(lo, person):
    board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    rights = discussion._rows("""
        SELECT public.meeting_trustee(%s,%s,t) AS trustee,
               public.circle_lo_office(%s,%s,t,t) IS NOT NULL AS coordinator
        FROM public.intevia_clock_statement() t
        JOIN public.core_identity i ON i.id=%s JOIN public.auth_user u ON u.id=i.credential_id
        WHERE i.access_state='active' AND u.is_active
    """, [board.pk, person.pk, lo.pk, person.pk, person.pk])
    if not rights or not any(rights[0].values()):
        raise Refused("Only a trustee or the Organisation Coordinator can check these rules.")
    return board, rights[0]


def sources(lo):
    copy = constitution_import.approved(lo)
    docs = board_confirmation.documents(lo.organism_id)
    project, marks = voting.review_marks(lo)
    law = [{"resource": d["reference"], "versions": d["versions"]} for d in docs]
    identity = dict(law=law, project=project.pk if project else None, corrections=marks)
    clauses = []
    if copy:
        ref = constitution_words.names(lo.organism_id)["reference"]
        published = next((d for d in docs if d["reference"] == ref), None)
        revised = {}
        if published and len(published["versions"]) > 1:
            # Use the effective Article even if the review marks have since been superseded.
            chunks = re.split(r"(?m)^\[#([^\]]+)\][ \t]*", published["current_content"])
            for mark, chunk in zip(chunks[1::2], chunks[2::2]):
                heading, _, body = chunk.partition("\n")
                revised[mark] = (heading.strip(), body.strip())
        identity.update(reading=copy.pk, approved=copy.approved_at, by=copy.approved_by_id, file=copy.file_id)
        kept = list(constitution_words._kept(copy))
        if published and len(published["versions"]) > 1 and (
                len(revised) != len(chunks[1::2]) or set(revised) != {mark for mark, _ in kept}):
            identity["unmapped"] = True
        facts_by_clause = {}
        for fact in copy.facts.order_by("pk").values(
                "id", "clause_id", "key", "quote", "found", "entered", "confirmed", "meaning", "given_to"):
            facts_by_clause.setdefault(fact["clause_id"], []).append(fact)
        for mark, c in kept:
            heading, words = revised.get(mark, (c.heading, voting.corrected_words(c, marks.get(c.pk))))
            facts = facts_by_clause.get(c.pk, [])
            for fact in facts:
                if fact["given_to"] and fact["given_to"] != (heading or c.section).strip() + "\n" + words:
                    fact["confirmed"] = False
            clauses.append(dict(id=c.pk, number=c.number, section=c.section, heading=heading,
                                words=words, omitted=c.left_out_note,
                                checked=c.checked, facts=facts))
    # Include even sentences formerly irrelevant to this line. A new exception invalidates silence.
    evidence = json.loads(json.dumps(dict(identity, clauses=clauses), cls=DjangoJSONEncoder))
    return evidence


def _casting(words, facts):
    result = reader.casting_vote(words)
    if not result or result[1]:
        return None
    answer = result[0]
    holder = {reader.CHAIR_CASTS: "CHAIR", reader.WHO_CHAIRS_CASTS: "LEADER",
              reader.NOBODY_CASTS: "NONE"}.get(answer.removesuffix(reader.NOT_A_SECOND))
    if not holder:
        return None
    if answer.endswith(reader.NOT_A_SECOND):
        meanings = [f["meaning"] for f in facts if f["key"] == "casting_vote" and f["confirmed"]
                    and f["found"] == answer and f["quote"].strip(". ") == words.strip(". ")]
        if len(meanings) != 1 or meanings[0] not in ("ONE_VOTE_DECIDES", "ONLY_IF_NOT_ANSWERED"):
            return None
        return dict(holder=holder, meaning=meanings[0])
    if holder != "NONE" and re.search(r"\bsecond\b", words, re.I):
        return dict(holder=holder, second=True)
    return dict(holder=holder)


def _interpret(line, words, facts, rounding):
    if line == "quorum":
        value, why = voting._quorum(words, rounding)
        return None if why else value
    if line == "majority":
        value, why = voting._board_majority(words)
        base, gap = voting._board_base(words)
        if value and not (why or gap):
            return dict(value, threshold_base=base or "ELIGIBLE")
    if line == "casting":
        return _casting(words, facts)
    if line == "abstention":
        if re.fullmatch(r"(?:the )?trustees may (not )?abstain", words, re.I):
            return "not" not in words.lower()
    if line in ("notice", "format"):
        return words
    if line == "duration" and re.fullmatch(r"(?:the )?meeting may last (?:up to )?(12|twelve) hours", words, re.I):
        return {"hours": 12}
    return None


# Adapted from the earlier Board meeting grammar, with both timer positions retained.
_OFFICE = r"\b(?:(?:vice|deputy)[- ]?)?(?:chair\w*|president|convenor|moderator)\b"
_ABOUT = (r"\b(?:meetings?|quor\w+|absen\w+|away|unable|unwilling|unavailable|present|presence|attend\w*|without|instead|in place of|in (?:his|her|their) place|"
          r"on behalf|acts?|acting|deputi[sz]\w*|stands? in|substitut\w*|nominat\w+|lead|leads|led|leading|runs?)\b")
_SPEAKS = re.compile(rf"\bpresid(?:e|es|ed|ing)\b|\btakes? the chair\b|\bdeputi[sz]\w*|{_OFFICE}[^.;]*?{_ABOUT}|{_ABOUT}[^.;]*?{_OFFICE}"
                     r"|\b(?:lead|leads|led|leading|runs?|running|conduct(?:s|ed|ing)?)\b[^.;]*?\bmeetings?\b"
                     r"|\bmeetings?\b[^.;]*?\b(?:lead|leads|led|leading|runs?|running|conducted)\b", re.IGNORECASE)
_BODY = r"(?:trustees|directors|board)"
_THE_CHAIR = rf"the chair(?:man|person|woman)?(?: of the (?:charity )?{_BODY})?"
_THE_VICE = r"the (?:vice|deputy)[- ]?chair(?:man|woman|person)?"
_MEETING = (rf"(?:(?:the|that|a|any|each|all|its|their) meetings?(?: of the (?:charity )?{_BODY})?|meetings(?: of the (?:charity )?{_BODY})?"
            r"|(?:board|trustees[’']|directors[’']) meetings|it)")
_LEADS = rf"(?:(?:shall|will|must|may) )?(?:chairs?|presides? (?:at|over)) {_MEETING}"
_MISSING = r"(?:is |are )?(?:both )?(?:absent|not present|not at the meeting|unable to attend)"
_LATE = r"(?: within (?P<minutes>five|ten|fifteen|twenty|thirty|\d{1,2}) minutes (?:after|of) the time (?:appointed|set) for the meeting)?"
_ONE_AWAY = rf"(?:(?:if|when|where) {_THE_CHAIR} {_MISSING}{_LATE}|in the absence of {_THE_CHAIR})"
_BOTH_AWAY = (rf"(?:(?:if|when|where) (?:both )?{_THE_CHAIR} and {_THE_VICE} {_MISSING}|(?:if|when|where) neither {_THE_CHAIR} nor {_THE_VICE} is present"
              rf"|in the absence of (?:both )?{_THE_CHAIR} and {_THE_VICE})")
_CHOOSE = (rf"the (?:charity )?(?:trustees|directors) present (?:shall|may|must|will) (?:choose|elect|appoint|select) one of (?:themselves|their number)"
           rf" to (?:chair|preside (?:at|over)) {_MEETING}")


def _known(pattern):
    return re.compile(pattern, re.IGNORECASE)


_KNOWN = (
    ("", _known(rf"{_THE_CHAIR} {_LEADS}")),
    ("VICE", _known(rf"{_ONE_AWAY},? {_THE_VICE} {_LEADS}")),
    ("VICE", _known(rf"{_THE_VICE} {_LEADS} {_ONE_AWAY}")),
    ("VICE", _known(rf"{_THE_CHAIR},? or,? in (?:the chair(?:man|person|woman)?[’']s|his|her|their|his or her) absence,? {_THE_VICE},? {_LEADS}")),
    ("BOTH", _known(rf"{_BOTH_AWAY},? {_CHOOSE}")),
    ("CHOOSE", _known(rf"{_ONE_AWAY},? {_CHOOSE}")),
    ("CHOOSE", _known(rf"{_CHOOSE},? {_ONE_AWAY}")),
    # The standard constitution of a charitable incorporated organisation, in its own two sentences.
    ("", _known(r"the charity trustees may appoint one of their number to chair their meetings and may at any time revoke such appointment")),
    ("CHOOSE", _known(r"if no-?one has been so appointed, or if the person appointed is unwilling to preside or is not present within "
                      r"(?P<minutes>10|ten) minutes after the time of the meeting, the charity trustees present may appoint one of their number to chair that meeting")),
)
_NUMBERS = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}



def _succession(sentence):
    for route, pattern in _KNOWN:
        match = pattern.fullmatch(sentence)
        if match:
            delay = (match.groupdict().get("minutes") or "0").lower()
            return route, int(delay) if delay.isdigit() else _NUMBERS[delay]
    return None


def _order(values):
    if None in values:
        return None
    routes = {route for route, _ in values if route}
    waits = {delay for route, delay in values if route in ("VICE", "CHOOSE")}
    if len(waits) > 1 or ("CHOOSE" in routes and len(routes) > 1):
        return None
    order = {(): "CHAIR", ("VICE",): "VICE", ("CHOOSE",): "CHOICE",
             ("BOTH", "VICE"): "VICE_CHOICE"}.get(tuple(sorted(routes)))
    if order:
        return {"order": order, "minutes": next(iter(waits), 0)}


_AWAY_FROM_MEETINGS = re.compile(r"\b(?:not|never|cannot|except|but|outside|other than|otherwise than)\b[^.;]*\bmeetings?\b", re.I)


def read(clauses, rounding=None):
    """Classify sentences in the context of the whole heading, preserving every candidate."""
    matches = {line: [] for line in USUAL}
    unread, headed = [], {}
    for c in clauses:
        heading = (c["section"] + " " + c["heading"]).strip()
        if c["omitted"]:
            if _ABOUT_MEETINGS.search(heading + " " + c["words"]):
                unread.append(c["id"])  # A person left it out of the copy. Two people confirm the rules, so they are told.
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", c["words"]):
            words = re.sub(r"^\(\w+\)\s*", "", " ".join(sentence.split())).strip(". ")
            scope = voting.board_scope(c["heading"], words, c["words"], c["section"])
            casting_exclusion = reader.casting_meeting_scope(words)
            if scope == "OUTSIDE" and not casting_exclusion:
                continue
            if OTHER.search(heading) and not BOARD.search(words) and not (
                    BOARD.search(heading) and "working group" not in heading.lower()):
                continue
            if OTHER.search(words) and not BOARD.search(heading + " " + words):
                continue
            if scope == "OUTSIDE" and casting_exclusion:
                # Do not import other outside-meeting rules into a meeting.
                matches["casting"].append((c["id"], None, "BOTH"))
                continue
            sure = (bool(BOARD.search(heading + " " + words)) and general(heading)
                    and not OTHER.search(heading + " " + words))
            lines = [k for k, pattern in TOPICS.items() if re.search(pattern, words, re.I)]
            if "quorum" in lines and "majority" in lines and not re.search(
                    r"decid|carried|pass|motion|settled|determined|resolved|questions?\b|resolutions?\b|votes? cast|majority vote", words, re.I):
                lines.remove("majority")
            if not {"quorum", "majority"} & set(lines):
                lines.extend(k for k, pattern in _NOT_NAMED.items() if pattern.search(words))
            if TIE.search(words):
                lines.append("casting")
            conduct = re.search(r"chair proceedings|takes? charge|chair the|preside|"
                                r"(?:leads?|conducts?|runs?|chairs?) (?:the )?proceedings", words, re.I)
            if conduct or ((_SPEAKS.search(words) or _NOT_NAMED_LEAD.search(words)) and "casting" not in lines):
                lines.append("lead")
            if not lines:
                # A clause can leave its subject in its heading.
                lines.extend(k for k, pattern in TOPICS.items() if re.search(pattern, heading, re.I))
                if re.search(r"chairing|who leads|who chairs|presiding", heading, re.I):
                    lines.append("lead")
                if TIE.search(heading):
                    lines.append("casting")
            if not {"notice", *_IN_HEADING} & set(lines) and _ABOUT_MEETINGS.search(heading + " " + words):
                unread.append(c["id"])
            for line in _IN_HEADING:
                if _IN_HEADING[line].search(heading):
                    headed.setdefault((line, heading), []).append((c["id"], scope, line in lines))
            for line in lines:
                if line == "casting" and not casting_exclusion:
                    # A next sentence can take the casting vote away from meetings: "This does not apply at meetings."
                    told = next((" ".join(one.split()) for one in reader.casting_rules(c["words"]) if words in " ".join(one.split())), "")
                    casting_exclusion = _AWAY_FROM_MEETINGS.search(told.partition(words)[2])
                if line == "casting" and casting_exclusion:
                    # The clause concerns both contexts, but does not establish a holder at a meeting.
                    matches[line].append((c["id"], None, "BOTH"))
                    continue
                if line == "quorum" and re.fullmatch(
                        r"No decision shall be taken at a meeting unless a quorum is present", words, re.I) and re.search(
                            r"the quorum is", c["words"], re.I):
                    continue
                value = None
                if sure:
                    value = (_succession(words) if line == "lead" else
                             _interpret(line, words, c["facts"], rounding))
                matches[line].append((c["id"], value, scope))
    for (line, _), said in headed.items():
        # The heading names the rule, and no sentence below it was seen to be about it.
        if not any(seen for _, _, seen in said):
            matches[line].append((said[0][0], None, said[0][1]))
    result = {}
    for line, found in matches.items():
        values = [v for _, v, _ in found]
        if not values:
            value = USUAL[line]
        elif line == "lead":
            value = _order(values)
        else:
            value = values[0] if all(v == values[0] for v in values) else None
        result[line] = dict(line=line, value=value, usual=not found, unclear=value is None,
                            citations=[dict(clause=k, scope=s) for k, _, s in found],
                            unread=list(dict.fromkeys(unread)) if not found and line in _IN_HEADING else [])
    return result


def _current(board, source, rounding=None):
    rows = {}
    for row in models.MeetingRule.objects.filter(board=board).select_related("meetingagreement").order_by("pk"):
        rows[row.line] = row
    saved = rows.get("quorum")
    way = rounding
    if not way and saved and saved.evidence.get("source") == source:
        way = saved.evidence.get("rounding")
    lines = read(source["clauses"], way)
    for name, rule in lines.items():
        if source.get("unmapped"):
            rule.update(value=None, usual=False, unclear=True)
        row = rows.get(name)
        evidence = dict(rule, source=source, rounding=way if name == "quorum" else None)
        current = row if row and row.evidence == evidence else None
        other = getattr(current, "meetingagreement", None)
        rule.update(mark=digest([evidence, row and row.pk, other and other.pk]), evidence=evidence,
                    previous=row, confirmation=current, agreement=other,
                    blocked=not other or (rule["unclear"] and name != "casting"))
        if source.get("unmapped"):
            rule["warning"] = "The revised constitution no longer matches the clause list. Check the copy first."
            rule["blocked"] = True
        elif rule["unclear"]:
            rule["warning"] = ("If the votes are equal, this motion cannot be decided." if name == "casting"
                               else "The Board needs to check this clause before a vote can start.")
        elif rule["unread"]:
            rule["warning"] = ("INTEVIA shows its usual rule. It did not recognise every clause about your meetings. "
                               "Read the clauses named here before you confirm.")
    return lines


@transaction.atomic
def overview(lo, person, *, rounding=None):
    """Return each rule, its sources, receipts and the mark to send back."""
    _lock_registered_organism("default", lo.organism_id)
    board, _ = board_for(lo, person)
    if rounding is not None and rounding not in ("UP", "DOWN", "NEAREST"):
        raise Refused("Check how the share is rounded.")
    return _current(board, sources(lo), rounding)


@transaction.atomic
def confirm(lo, person, line, mark, *, minute="", minute_on=None, rounding=None):
    rule = overview(lo, person, rounding=rounding)[line]
    board, rights = board_for(lo, person)
    if rule["evidence"]["source"].get("unmapped"):
        raise Refused(rule["warning"])
    if not rights["coordinator"] or rule["mark"] != mark:
        raise Refused("The Organisation Coordinator must check the current words.")
    if rule["unclear"] != bool(minute.strip()) or bool(minute.strip()) != bool(minute_on):
        raise Refused("Give a dated minute only where the words are unclear.")
    if minute_on and minute_on > database_now().date():
        raise Refused("The minute must already exist.")
    if rule["confirmation"] and (minute.strip(), minute_on) == (rule["confirmation"].minute, rule["confirmation"].minute_on):
        return rule["confirmation"]
    row = models.MeetingRule.objects.create(board=board, line=line, previous=rule["previous"],
        coordinator=person, evidence=rule["evidence"], minute=minute.strip(), minute_on=minute_on)
    row.refresh_from_db()
    return row


@transaction.atomic
def agree(lo, person, line, mark):
    rule = overview(lo, person)[line]
    row = rule["confirmation"]
    if (not row or row.coordinator_id == person.pk or not board_for(lo, person)[1]["trustee"]
            or rule["mark"] != mark or rule["agreement"]):
        raise Refused("A different trustee must check the current rule.")
    other = models.MeetingAgreement.objects.create(rule=row, trustee=person)
    other.refresh_from_db()
    return other
