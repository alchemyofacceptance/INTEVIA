"""What a vote decides, in words, where its opening post holds INTEVIA's stored data (direction 375).

Some votes put their own record into the opening post. A person is shown a sentence instead. The reader goes by
the kind recorded on the vote, and changes only words that are that record: what a person wrote stays as written.
Nothing stored is changed.
"""

import json
import logging
import re
from datetime import datetime, timezone

from src.intevia.services import discussion, member_navigation
from src.intevia.services._record_names import office_label
from src.intevia.services.person_names import shown as person_name

UNREADABLE = "INTEVIA could not show what this vote decides."
# These attach words a person reads, not a record, so their posts are never rewritten.
WORDS_KINDS = ("LAW", "PUBLISH_POLICY", "RELEASE_POLICY", "PUBLISH_AND_ADOPT_POLICY", "BUNDLED_BALLOT", "GI")
log = logging.getLogger(__name__)


_ATTACHED = """SELECT a.request->'attachment' AS attachment,
                  CASE WHEN a.request#>>'{attachment,kind}'='LAW' THEN (SELECT count(*) FROM public.core_cqact b
                       WHERE b.organism_id=a.organism_id AND b.operation='INITIATE' AND b.ordinal<a.ordinal AND b.thread_uuid<>a.thread_uuid
                         AND b.request#>>'{attachment,spec,resource}'=a.request#>>'{attachment,spec,resource}') END AS before,
                  CASE WHEN c.kind='GOVERNANCE' THEN a.organism_id END AS own_board,
                  EXISTS (SELECT 1 FROM public.core_reviewrulevote r WHERE r.thread_uuid=a.thread_uuid) AS review
           FROM public.core_cqact a
           LEFT JOIN public.core_discboard b ON b.board_uuid=a.board_uuid AND b.organism_id=a.organism_id
           LEFT JOIN public.core_circle c ON c.id=b.circle_id
           WHERE a.thread_uuid=%s AND a.operation='INITIATE' AND a.request ? 'attachment'
           ORDER BY a.ordinal DESC LIMIT 1"""


def attached(thread):
    """The record attached to the latest vote started on this Topic, or None."""
    return _attached_from(discussion._rows(_ATTACHED, [thread]))


def attached_many(threads):
    # attached, for many Topics in one read.
    if not threads:
        return {}
    rows = discussion._rows_each(_ATTACHED, [discussion.Each("thread")], {"thread": ("uuid", list(threads))})
    return {str(row["each_thread"]): _attached_from([row]) for row in rows}


def _attached_from(rows):
    found = rows[0]["attachment"] if rows else None
    found = json.loads(found) if isinstance(found, str) else found
    if found and found.get("kind") == "COMMITTEE":
        # Only the Discussion where this motion was put can confer the Board exception.
        return dict(found, own_board=rows[0]["own_board"])
    if found and found.get("kind") == "LAW":
        return dict(found, before=rows[0]["before"], **({"review": True} if rows[0]["review"] else {}))
    if found and rows[0]["review"]:
        return dict(found, review=True)
    return found


def _said_beside(found):
    """Whether the recorded act is named beside a motion in other words.

    The Board's review of its constitution also puts the copy right, and its own opening says every part of what it
    decides (finding 410). The recorded change of a rule alone would be given as the whole.
    """
    return found.get("kind") in READERS and found["kind"] != "ELECTION" and not found.get("review")


def _data(found, text):
    """Compare the complete record. The template shortens quotations only after this read."""
    if not found or not isinstance(text, str) or found.get("kind") in WORDS_KINDS:
        return False
    if text == found.get("text"):
        return True
    try:
        read = json.loads(text)
        # JSON true and 1 are different even though Python compares them equal.
        return isinstance(read, dict) and json.dumps(read, sort_keys=True) == json.dumps(found.get("spec"), sort_keys=True)
    except (ValueError, RecursionError):
        return False


def _days(count):
    """A count of days in words: "1 day", "2 days"."""
    return f"{int(count)} day{'' if int(count) == 1 else 's'}"


def _rule_words(values, part, who="people"):
    """Include the platform minimum where the rule on its own could require fewer people."""
    from core import voting_rules

    if part == "take_part" and values["quorum_form"] in ("ABSOLUTE", "PERCENT") and not values["quorum_value"]:
        raise ValueError("missing quorum")
    if part == "carried" and values["threshold"] == "FRACTION" and not (values["numerator"] and values["denominator"]):
        raise ValueError("missing fraction")
    if who == "trustees":
        # The Board needs three in office, not three answers, even for a percentage.
        if part == "base" and values["threshold_base"] == "ELIGIBLE":
            return "all trustees in office when voting closes"
        if part == "take_part" and values["quorum_form"] == "MAJORITY":
            return "more than half of all trustees in office when voting closes"
        if part == "take_part" and values["quorum_form"] == "PERCENT":
            return f"at least {values['quorum_value']}% of all trustees in office when voting closes"
    words = _after_colon(voting_rules.words(values, who)[part])
    if (part == "take_part" and not values.get("waive_minimum")
            and values["quorum_form"] in ("MAJORITY", "PERCENT")):
        words += ", with a minimum of 3 people"
    return words


def _clauses(spec, new, board):
    """Each rule that cites a clause and is new or changed, in the words of "How your organisation votes".

    The list sent replaces the list held. A rule that would leave the list with nothing in its place cannot be said
    here, so the whole is refused.
    """
    from core import voting_rules, voting_rules_page

    held = []
    if spec.get("predecessor"):
        rows = discussion._rows(
            """SELECT a.facts->'settings'->'provisions' AS held FROM public.core_cqact a
               JOIN public.core_livingorganism lo ON lo.id=a.organism_id
               WHERE a.act_uuid=%s AND a.operation='SETTINGS' AND lo.organism_id=%s""",
            [spec["predecessor"], spec["organism"]])
        held = rows[0]["held"]
        held = (json.loads(held) if isinstance(held, str) else held) or []
    bodies = {"LO": ("MEMBERS",), "ALL_BOARDS": ("BOARD", "MEMBERS", "CIRCLE")}
    if board:
        bodies[str(board)] = ("BOARD",)

    def place(law):
        """Where a rule sits: which setting, for which body."""
        return law["setting"], law["body"]

    if {place(law) for law in held} - {place(law) for law in new}:
        raise ValueError("a cited rule would be dropped")
    said = []
    for law in new:
        if law in held:
            continue
        if law.get("stage") != "VOTE" or law.get("decision") != "ALL_DECISIONS" or law["setting"] not in (
                *voting_rules_page.KEYS, "CQPT_SHARE"):
            raise ValueError("a cited rule of another kind")
        part = voting_rules_page.KEYS.get(law["setting"], "take_part")
        for body in bodies[law["body"]]:
            values = {**voting_rules.USUAL_VALUES, **dict.fromkeys(voting_rules.SHARE_KEYS)}
            for other in new:
                # A number and its share are two rules of one clause and are read together.
                if other["body"] == law["body"] and (voting_rules_page.KEYS.get(other["setting"]) == part
                                                     or part == "take_part" and other["setting"] == "CQPT_SHARE"):
                    values.update(other["value"])
            heading = "When a Circle votes in Discussion" if body == "CIRCLE" else voting_rules.HEADINGS[body][0]
            words = _rule_words(values, part, voting_rules.WHO.get(body, "people"))
            label = dict(voting_rules.LABELS)[part]
            pair = (f"{heading}, {label[:1].lower()}{label[1:]}: {words}.",
                    f"The rule comes from clause {law['provision']} of the constitution.")
            if pair not in said:
                said.append(pair)
    return [paragraph for pair in said for paragraph in pair]


def _after_colon(words):
    """The page's words as they follow a colon: a small first letter and no full stop. None of them begins with a name."""
    return words[:1].lower() + words[1:].rstrip(".")


def _settings(spec, org, board=None, **_):
    """A change of the organisation's voting settings, one sentence a paragraph; raises where any part cannot be said."""
    from core import voting_rules
    from core.voting_rules_page import CHANGED

    changes = dict(spec["changes"])
    cited = _clauses(spec, changes.pop("provisions"), board) if "provisions" in changes else []
    said = []
    if "enabled" in changes:
        said.append("switch voting " + ("on" if changes.pop("enabled") else "off"))
    if "clarity_stage" in changes:
        said.append(("add" if changes.pop("clarity_stage") else "remove") + " the Clarity period before each vote")
    for key, words in (("preparation_days", "Preparation stays open for up to"),
                       ("clarity_days", "the Clarity period lasts up to"), ("vote_days", "a vote stays open for up to")):
        if key in changes:
            said.append(f"{words} {_days(changes.pop(key))}")
    if "reporting" in changes:
        report = {"NAMED": "results show who voted which way",
                  "TOTALS_ONLY": "results show totals only"}[changes.pop("reporting")]
        if spec.get("reporting_effective_from"):
            start = datetime.fromisoformat(spec["reporting_effective_from"].replace("Z", "+00:00"))
            if start.utcoffset() is None:
                raise ValueError("missing reporting offset")
            start = start.astimezone(timezone.utc)
            report = f"from {start.day} {start:%B %Y}, {start:%H:%M} UTC, {report}"
        said.append(report)
    values = voting_rules.USUAL_VALUES.copy()
    # A proposal is a patch. Complete each changed group from its own predecessor, never today's settings.
    groups = [part for part, keys in CHANGED.items() if any(k in changes for k in keys)]
    if spec.get("predecessor") and any(k not in changes for part in groups for k in CHANGED[part]):
        previous = discussion._rows(
            """SELECT a.facts->'settings' AS settings FROM public.core_cqact a
               JOIN public.core_livingorganism lo ON lo.id=a.organism_id
               WHERE a.act_uuid=%s AND a.operation='SETTINGS' AND lo.organism_id=%s""",
            [spec["predecessor"], spec["organism"]])[0]["settings"]
        previous = json.loads(previous) if isinstance(previous, str) else previous
        values.update({k: previous[k] for part in groups for k in CHANGED[part]})
    for part in groups:
        for key in CHANGED[part]:
            if key in changes:
                values[key] = changes.pop(key)
        label = dict(voting_rules.LABELS)[part].rstrip("?")
        if board and (part == "take_part" and values["quorum_form"] in ("MAJORITY", "PERCENT")
                      or part == "base" and values["threshold_base"] == "ELIGIBLE"):
            said.append(f"{label} for the Board in Discussion: {_rule_words(values, part, 'trustees')}")
            said.append(f"{label} for the members: {_rule_words(values, part, 'members')}")
        else:
            said.append(f"{label}: {_rule_words(values, part)}")
    # A part that cannot be put in words would leave a person voting on half a change, so nothing is said.
    if changes or not (said or cited):
        raise ValueError("settings not readable")
    if said:
        said[0] = said[0][:1].upper() + said[0][1:]
        cited = ["; ".join(said) + "."] + cited
    # One sentence a paragraph (ruling ADG). Every place that shows these words lays them out with linebreaks.
    return "\n\n".join([f"Change how {org} votes.", *cited])


def _reporting(spec, org, circle, **_):
    """What a Circle's vote results will show."""
    if spec["reporting"] == "INHERIT":
        article = "the " if re.search(r"\bCircle$", circle, re.IGNORECASE) else ""
        ending = "'" if circle.casefold().endswith("s") else "'s"
        return (f"Remove {article}{circle}{ending} own rule on what results show.\n\n"
                f"Its results then follow the setting of {org}, unless the constitution says otherwise.")
    return {"NAMED": f"Vote results in {circle} show who voted which way.",
            "TOTALS_ONLY": f"Vote results in {circle} show totals only."}[spec["reporting"]]


def _courses(spec, org, circle, **_):
    """Whether all members will see a Circle's released Courses."""
    return {"ON": f"Show the released Courses of {circle} to all members of {org}.",
            "OFF": f"Stop showing the released Courses of {circle} to all members of {org}."}[spec["choice"]]


def _requests(spec, org, circle, **_):
    # Requests to join one Circle, or who opens and closes them for every Circle.
    if circle:
        return {"ON": f"Turn requests to join {circle} on.\n\nMembers of {org} can then ask to join it.",
                "OFF": f"Turn requests to join {circle} off.\n\nRequests that already wait are still answered."}[spec["choice"]]
    who = {"CIRCLE": "Each Circle decides for itself.", "BOARD": "The Board decides, for every Circle.",
           "COORDINATOR": "The Organisation Coordinator decides, for every Circle.",
           "BOTH": "The Board or the Organisation Coordinator decides, for every Circle."}[spec["choice"]]
    return f"Change who opens and closes requests to join a Circle in {org}.\n\n{who}"


def _stand_down(spec, org, **_):
    """That the Board is to be stood down, and when."""
    when = spec["effective_at"]
    if when == "AT_RESULT":
        return f"Stand down the Board of {org} as soon as the result is recorded."
    day = datetime.fromisoformat(when.replace("Z", "+00:00"))
    return f"Stand down the Board of {org} on {day.day} {day:%B %Y}."


def _restore(spec, org, **_):
    """That a stood-down Board is to be restored."""
    return f"Restore the Board of {org}, which was stood down."


def _person(identity, own_board):
    """The name a reader is shown for this person."""
    rows = discussion._rows("SELECT id FROM public.core_identity WHERE identity_id=%s", [identity])
    return person_name(rows[0]["id"], board=own_board)


def _committee(spec, org, circles, own_board=None, **_):
    """A committee's act in words; raises for an act it does not know."""
    rows = discussion._rows(
        """SELECT c.circle_uuid FROM public.cmt_mandates m JOIN public.core_circle c ON c.id=m.circle_id
           WHERE m.binding=%s LIMIT 1""", [spec["mandate"]])
    name, act = circles[rows[0]["circle_uuid"]], spec["act"]
    area = str(spec.get("area", "")).replace("_", " ")
    if act in ("INVESTIGATE", "REPORT"):
        finding = spec["finding"]
        if not isinstance(finding, str) or not finding.strip():
            raise ValueError("no readable finding")
        verb = "looks into" if act == "INVESTIGATE" else "reports on"
        return f"{name} {verb} {area}: {finding}"
    if act == "RECOMMEND":
        from src.intevia.services.library_laws import law_heading
        version = discussion._rows("SELECT content FROM public.core_libraryresourceversion WHERE id=%s",
                                   [int(spec["version"])])
        title, _body = law_heading(version[0]["content"])
        if not title:
            raise ValueError("no title")
        return f"{name} recommends “{title}” on {area}."
    if act == "COMPLETE_TASK":
        return f"Record that {name} has finished its task: {spec['task']}"
    if act == "FILL_CHAIR":
        return f"Make {_person(spec['person'], own_board)} the Chair of {name}."
    if act == "NAME_ADMIN":
        return f"Name {_person(spec['administrator'], own_board)} to run the contested election that {name} holds."
    if act == "BIND_WORK":
        return f"Put one piece of the work of {name} in the care of its Chair."
    if act == "REASSIGN_WORK":
        holder = discussion._rows(
            """SELECT who.identity_id FROM public.core_contextualroleassignment a
               JOIN public.core_organismmembership m ON m.id=a.membership_id
               JOIN public.core_identity who ON who.id=m.identity_id WHERE a.assignment_uuid=%s""", [spec["office"]])
        return f"Give one piece of the work of {name} to {_person(holder[0]['identity_id'], own_board)}."
    raise ValueError("unknown act")


def _election(spec, **_):
    """The office an election decides."""
    return "Who holds the office of " + office_name(spec["place"]) + "."


def _office(spec, org, **_):
    """The office the Board would add, and the clause that creates it."""
    return (f"Add the office of {office_name(spec['code'])} to the Board of {org}.\n\n"
            f"Clause {spec['clause']} of the constitution creates it.\n\n"
            "If the Board agrees, an Organisation Coordinator adds it. The Board elects the person later.")


def _care(spec, org, **_):
    """Whether CARE helps in the organisation."""
    return {"ON": f"Turn CARE assistance on in {org}.\n\nThe Organisation Coordinator can still turn it off at once.",
            "OFF": f"Turn CARE assistance off in {org}.\n\nOnly the Board's vote can then turn it on again."}[spec["choice"]]


READERS = {"SETTINGS": _settings, "CIRCLE_REPORTING": _reporting, "CIRCLE_COURSE_VISIBILITY": _courses,
           "CIRCLE_REQUESTS": _requests, "BOARD_OFFICE": _office, "CARE_ASSISTANCE": _care,
           "BOARD_STAND_DOWN": _stand_down, "BOARD_RESTORE": _restore, "COMMITTEE": _committee,
           "ELECTION": _election}


def office_name(place):
    """The office's own name from its code: "trustee-1" is a place of the office Trustee."""
    name = office_label(re.sub(r"-\d+$", "", place)).strip() if isinstance(place, str) else ""
    if not any(letter.isalpha() for letter in name):
        raise ValueError("no readable office")
    return name


def sentence(found, credential, org):
    """The recorded vote in words for this reader, or UNREADABLE where it cannot be put in words."""
    try:
        spec, reader = found["spec"], READERS[found["kind"]]
        if reader is _election:
            return reader(spec)
        nav = member_navigation.member_navigation(credential=credential, organism_uuid=org, include_offices=False)
        circles = {row["circle_uuid"]: row["full_name"] for row in nav["circles"]}
        circle = circles[next(key for key in circles if str(key) == str(spec["circle"]))] if "circle" in spec else None
        board = next((row["circle_uuid"] for row in nav["circles"] if row["kind"] == "GOVERNANCE"), None)
        return reader(spec, org=nav["organisation"]["full_name"], circle=circle, circles=circles, board=board,
                      own_board=found.get("own_board"))
    except Exception as exc:  # Whatever cannot be read is said plainly; the data is never shown.
        log.warning("A vote's record could not be put in words. %s", type(exc).__name__)
        return UNREADABLE


# The line that INTEVIA puts first where a law is asked about again (first_laws.AGAIN). The database holds the kept words to
# this form (0304), so they stay, and a person reads them in the order that says what was withdrawn (direction 843).
_PUT_AGAIN = re.compile(r"(Not adopted|Withdrawn|Closed without a vote) on (\d{1,2} [A-Z][a-z]+ \d{4})\.(?: Not in force\.)? "
                        r"It is put to the Board again, with the same words\.(?=\n\n|\Z)")
_ENDED = {"Not adopted": "ended on {day}, and the Board did not adopt it.", "Withdrawn": "was withdrawn on {day}.",
          "Closed without a vote": "was closed without a vote on {day}."}


def _put_again(found, text):
    line = _PUT_AGAIN.match(text) if found and found.get("kind") == "LAW" and isinstance(text, str) else None
    if line is None:
        return text
    law = {"POLICY": "Policy", "BYLAW": "Bylaw"}.get((found.get("spec") or {}).get("law_class"), "law")
    which = "first Suggestion" if found.get("before") == 1 else "Suggestion before this one"
    return (f"This {law} is put to the Board again, with the same words. "
            f"The {which} {_ENDED[line[1]].format(day=line[2])}{text[line.end():]}")


def shown(found, text, credential, org):
    """The sentence in place of words that are the vote's record; a person's words come back as written."""
    if found and found.get("kind") == "LAW":
        return _put_again(found, text)
    return sentence(found, credential, org) if _data(found, text) else text


_CODE_TITLE = re.compile(r"Elect to ([A-Za-z0-9_-]+)")


def retitle(rows, key="title", thread="thread_uuid"):
    """Read the titles of a list through `title`, with one query for the whole list and none where no title needs it."""
    coded = [row for row in rows if _CODE_TITLE.fullmatch(row.get(key) or "")]
    if not coded:
        return
    found = {}
    for row in discussion._rows(
            """SELECT DISTINCT ON (thread_uuid) thread_uuid, request->'attachment' AS attachment FROM public.core_cqact
               WHERE thread_uuid=ANY(%s::uuid[]) AND operation='INITIATE' AND request ? 'attachment'
               ORDER BY thread_uuid, ordinal DESC""", [[str(row[thread]) for row in coded]]):
        held = row["attachment"]
        found[str(row["thread_uuid"])] = json.loads(held) if isinstance(held, str) else held
    for row in coded:
        row[key] = title(found.get(str(row[thread])), row[key])


def title(found, text):
    """An election titled by the office's code reads as a sentence. The recorded title is not changed."""
    match = _CODE_TITLE.fullmatch(text or "")
    if not match or not found or found.get("kind") != "ELECTION":
        return text
    try:
        name = office_name(found["spec"]["place"])
    except (KeyError, TypeError, ValueError):
        return UNREADABLE
    return f"Elect {article(name)} {name}"


def article(name):
    """The word before a name: "an" before a vowel letter, otherwise "a"."""
    return "an" if name[:1].lower() in "aeiou" else "a"


def put_on_result(record, found, credential, org):
    """Keep separate motion wording intact and name the recorded action beside it."""
    if not found or record.get("wording") is None:
        return
    record["wording"] = _put_again(found, record["wording"])
    if _data(found, record["wording"]):
        record["wording"] = sentence(found, credential, org)
    elif _said_beside(found):
        record["decision_sentence"] = sentence(found, credential, org)


# A change that the vote itself makes, or allows, and that could no longer be made when voting ended.
CHANGED_NOTHING = ("This vote was carried, but it changed nothing. What it was about had changed before the vote ended. "
                   "Look at what stands now, and ask the Board again if it is still needed.")


def changed_nothing(record, found):
    """One sentence for a carried vote on a setting or a Board office that took no effect, or ""."""
    from src.intevia.services import cq
    carried = (record.get("count") or {}).get("kind") == "QUALIFIED"
    return CHANGED_NOTHING if (carried and record.get("disposition") == "NO_EFFECT" and found
                               and found.get("kind") in cq.PREPARED_ON_THE_PAGE) else ""


def put_on_topic(context, found, credential, org):
    """Lay the words over the Topic page's own copies, after the page has decided what may be done."""
    if not found:
        return
    for post in context["posts"]:
        if post.get("post_type") == "GROUP_GAZE" and not post.get("hidden") and changed_nothing(post, found):
            post["markdown"] += "\n\n" + CHANGED_NOTHING
    vote = context.get("vote")
    opening = next((post for post in context["posts"] if post.get("post_number") == 1), None)
    if opening and opening.get("markdown") is not None:
        if _data(found, opening["markdown"]):
            if vote:
                vote["editable_wording"] = False
        elif _said_beside(found):
            # A Circle may show the Topic without a Board voting panel.
            context["decision_sentence"] = sentence(found, credential, org)
    for post in context["posts"]:
        if post.get("post_number") == 1 and post.get("markdown"):
            post["markdown"] = shown(found, post["markdown"], credential, org)
        if post.get("quoted_opening") and post.get("quoted_markdown"):
            post["quoted_markdown"] = shown(found, post["quoted_markdown"], credential, org)
    context["topic"]["title"] = title(found, context["topic"]["title"])
    if vote and vote.get("markdown"):
        vote["markdown"] = shown(found, vote["markdown"], credential, org)
    if vote and found.get("kind") == "ELECTION" and vote.get("wording_heading") == "What this election decides":
        # The card says what is decided, whatever the opening post says about nominations.
        vote["markdown"] = sentence(found, credential, org)


def fixed_by_record(thread, text):
    """Whether nobody edits these opening words: an election's, or words that are the vote's record itself."""
    found = attached(thread)
    return bool(found) and (found.get("kind") == "ELECTION" or _data(found, text))
