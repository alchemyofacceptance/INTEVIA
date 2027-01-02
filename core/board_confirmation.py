"""The Board confirms, by one ordinary vote, what was entered from before INTEVIA. It changes no law."""
import json
import logging
from datetime import datetime
from uuid import UUID, uuid5

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from src.intevia.services import cq, discussion, discussion_posts, first_laws, library_policy, member_navigation
from src.intevia.services import person_names

log = logging.getLogger(__name__)
BUTTON = "Ask the Board to confirm"
HEADING = "Confirm what was entered from before INTEVIA"


def _thread(org, number):
    # Each asking has its own Topic, found again by its number. No table is kept: the Topic and its vote are the record.
    return uuid5(org, f"board-confirms:{number}")


def _day(stamp):
    if not isinstance(stamp, datetime):
        stamp = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    return f"{stamp.day} {stamp:%B %Y}"


def documents(org):
    """Give back a list of rows for the organisation with this public id, oldest entry first. The list is empty
    where there is none. Each row holds the first version's words, who entered it, its later versions and
    whether the Board is active."""
    # Every law in this organisation whose first version was entered as agreed before INTEVIA: recorded as the
    # organisation's own document, or as a Policy with the date it was agreed.
    return discussion._rows("""
        SELECT r.id, r.resource_id AS reference, b.binding_uuid AS binding, v.id AS version, v.content,
               e.recorded_at AS entered_at, __ENTERED_BY__ AS entered_by, m.origin, m.agreed_by, m.agreed_on,
               (SELECT array_agg(x.binding_uuid::text) FROM public.core_organismlawbinding x
                 WHERE x.resource_id=r.id) AS bindings,
               (SELECT jsonb_agg(jsonb_build_object('binding', x.binding_uuid, 'version', x.version_id,
                                                    'number', xv.version_number,
                                                    'content', xv.content) ORDER BY xv.version_number)
                  FROM public.core_organismlawbinding x
                  JOIN public.core_libraryresourceversion xv ON xv.id=x.version_id
                 WHERE x.resource_id=r.id) AS versions,
               (SELECT xv.content FROM public.core_organismlawbinding x
                  JOIN public.core_libraryresourceversion xv ON xv.id=x.version_id
                 WHERE x.resource_id=r.id ORDER BY xv.version_number DESC LIMIT 1) AS current_content,
               (SELECT max(xe.recorded_at) FROM public.core_organismlawbinding x
                  JOIN public.core_libraryresourceversion xv ON xv.id=x.version_id AND xv.version_number>1
                  JOIN public.core_livingorganismevent xe ON xe.id=x.adoption_event_id
                 WHERE x.resource_id=r.id) AS corrected_at,
               (SELECT c.circle_uuid FROM public.core_circle c
                 WHERE c.parent_organism_id=lo.id AND c.kind='GOVERNANCE' LIMIT 1) AS board,
               EXISTS(SELECT FROM public.core_circle c WHERE c.parent_organism_id=lo.id AND c.kind='GOVERNANCE'
                      AND c.state='ACTIVE') AS board_open
          FROM public.core_libpolicyversion m
          JOIN public.core_libraryresourceversion v ON v.id=m.version_id AND v.version_number=1
          JOIN public.core_libraryresource r ON r.id=v.resource_id
          JOIN public.core_organismlawbinding b ON b.version_id=v.id
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id
          JOIN public.core_livingorganism lo ON lo.id=m.organism_id
          JOIN public.core_identity i ON i.id=m.actor_id
          LEFT JOIN public.core_lawparticulars p ON p.resource_id=r.id
         WHERE lo.organism_id=%s AND (m.origin='OWN_DOCUMENT' OR p.agreed_on IS NOT NULL)
         ORDER BY e.recorded_at, r.id""".replace("__ENTERED_BY__", person_names.shown_name_sql("i.id")), [org])


# Said wherever a vote that was not on the words INTEVIA sent would otherwise read as a confirmation. The Board's
# review of the constitution says the same words, by the same rule (directions 153 and 209).
OTHER_WORDS = "The Board's vote was not on the words INTEVIA sent, so nothing is confirmed."
OTHER_WORDS_NOW = "The words put to the Board were changed after INTEVIA sent them, so that vote will confirm nothing."


def rounds_of(threads):
    """Each time the Board was asked in these Topics, oldest first: when, how its vote ended if it has, and whether
    the words are still those INTEVIA sent.

    INTEVIA sent the first version of each Topic's words. A vote on any other version, or a vote in favour whose
    version cannot be read, is not the Board's answer to what INTEVIA asked: nothing is confirmed (direction 153).

    A question can also end with no vote: its author withdraws it, or the Board's Coordinator closes it. Main records
    no count then, so the act itself is read (direction 213): the question has ended, and nothing was confirmed."""
    rows = discussion._rows("""
        SELECT i.thread_uuid AS thread, min(i.effective_at) AS asked,
               coalesce((SELECT max(r.ordinal) FROM public.meeting_returns r WHERE r.thread_uuid=i.thread_uuid)>max(i.ordinal),false) AS returned,
               (SELECT max(v.version_number) FROM public.core_discpost p
                  JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid
                 WHERE p.thread_uuid=i.thread_uuid AND p.post_number=1) AS words,
               (SELECT jsonb_build_object('at', x.effective_at, 'carried', false, 'stopped', x.operation)
                  FROM public.core_cqact x WHERE x.thread_uuid=i.thread_uuid AND x.operation IN ('WITHDRAW','CLOSE')
                   AND NOT EXISTS(SELECT FROM public.meeting_returns r WHERE r.receipt=x.act_uuid)
                 ORDER BY x.effective_at LIMIT 1) AS stopped,
               (SELECT jsonb_build_object('at', x.effective_at, 'carried', public.cq3_qualified(x.facts->'count'->>'kind'),
                         'kind', x.facts->'count'->>'kind',
                         'voted', (SELECT v.version_number FROM public.core_cqact ballot
                              JOIN public.core_discpostversion v ON v.version_uuid=(ballot.facts->>'version')::uuid
                              JOIN public.core_discpost p ON p.post_uuid=v.post_uuid AND p.thread_uuid=x.thread_uuid
                                   AND p.post_number=1
                             WHERE ballot.act_uuid=(x.facts->>'ballot')::uuid AND ballot.thread_uuid=x.thread_uuid))
                  FROM public.core_cqact x WHERE x.thread_uuid=i.thread_uuid AND x.facts->'count'->>'kind' IS NOT NULL
                 ORDER BY x.effective_at LIMIT 1) AS result
          FROM public.core_cqact i WHERE i.operation='INITIATE' AND i.thread_uuid=ANY(%s)
         GROUP BY i.thread_uuid ORDER BY min(i.effective_at)""", [threads])
    for row in rows:
        result, stopped = (json.loads(one) if isinstance(one, str) else one for one in (row["result"], row.pop("stopped")))
        row["result"] = result = result if isinstance(result, dict) else stopped if isinstance(stopped, dict) else None
        if result and result.get("stopped"):
            row["altered"] = False
            continue
        voted = row["words"]
        if result:
            voted = result["voted"] or (None if result["carried"] else row["words"])
        row["altered"] = voted != 1
        if result and row["altered"]:
            result.update(carried=False, altered=True)
    return rows


def every_round(thread_of):
    """Every asking there is, however many. Each has the next number, so the first number with no asking ends them."""
    size = 16
    while True:
        rows = rounds_of([thread_of(number) for number in range(1, size + 1)])
        if len(rows) < size:
            return rows
        size *= 2


def askings(org):
    # Each time the Board was asked to confirm what was entered, each in its own Topic.
    return every_round(lambda number: _thread(org, number))


def _stamp(value):
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _versions(row):
    """Each version of a document that is law here, oldest first: its binding, its record number and its number."""
    found = row.get("versions")
    if isinstance(found, str):
        found = json.loads(found)
    return found or [{"binding": str(row["binding"]), "version": row["version"], "number": 1, "content": row["content"]}]


def lists(org):
    """What each asking listed: {the asking's Topic: {a version's record number: its document's}}.

    An asking made before lists were kept is not in it, and keeps its earlier reading."""
    from core import models
    found = {}
    for item in models.BoardConfirmationItem.objects.filter(living_organism__organism_id=org):
        found.setdefault(str(item.thread_uuid), {})[item.version_id] = item.resource_id
    return found


def _lists_it(row, asking, listed):
    # An asking speaks for the documents it listed. One made before lists were kept speaks for those entered before it.
    on_list = (listed or {}).get(str(asking["thread"]))
    return asking["asked"] > row["entered_at"] if on_list is None else row["id"] in on_list.values()


def _asked_in(row, rounds, listed=None):
    # The asking that speaks for a document now: one still with the Board, or one the Board carried. It speaks for
    # what it listed, by its exact version. An asking made before lists were kept covers the documents entered
    # before it, as it always did. An asking the Board did not carry, or that ended with no vote, stops covering
    # what it listed: the Board can be asked again (direction 213). An asking whose words were changed asked the
    # Board something else: it covers nothing (direction 209).
    for asking in rounds:
        if asking.get("altered") or not _lists_it(row, asking, listed) or (
                asking["result"] and not asking["result"]["carried"]):
            continue
        return asking
    return None


def meeting_notice(asking):
    """Only a question waiting on a meeting or ended for that reason needs a different link."""
    from core import outside_meeting
    if not asking:
        return ""
    result = asking["result"]
    if result is None:
        return outside_meeting.question_notice(asking["thread"])
    return outside_meeting.NO_BALLOT if result.get("kind") == "NO_DECISION_MEETING_ONLY" else ""


def ended_words(result):
    """One sentence for a question that has ended and confirmed nothing: withdrawn, closed, not carried or undecided."""
    day, kind = _day(result["at"]), result.get("kind") or ""
    if result.get("stopped") == "WITHDRAW":
        return f"The question was withdrawn on {day}, before the Board voted."
    if result.get("stopped"):
        return f"The question was closed on {day}, without a vote."
    if kind == "NO_DECISION_MEETING_ONLY":
        from core import outside_meeting
        return outside_meeting.NO_BALLOT
    if kind == "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION":
        return f"Too few trustees took part in the vote that ended on {day}, so nothing was decided."
    if kind and not kind.startswith("NOT_QUALIFIED_"):
        return f"The question ended on {day} with no decision."
    return "The Board did not confirm this."


def waiting(org):
    """The documents no asking covers yet, where the Board is open."""
    rounds, listed = askings(org), lists(org)
    ready = listed[str(prepared(org)["thread"])].values() if prepared(org) else ()
    return [row for row in documents(org) if row["board_open"] and _asked_in(row, rounds, listed) is None and row["id"] not in ready]


def prepared(org):
    # The question of a Board that decides only at meetings, written and not yet taken to one. Changed words confirm nothing.
    rows = discussion._rows("""
        SELECT d.thread_uuid AS thread, p.version_uuid AS version, b.organism_id
          FROM public.discp_threads d JOIN public.core_discboard b ON b.board_uuid=d.board_uuid
          JOIN public.discp_posts p ON p.thread_uuid=d.thread_uuid AND p.post_number=1
          JOIN public.core_discpostversion v ON v.version_uuid=p.version_uuid AND v.version_number=1
          JOIN public.core_livingorganism lo ON lo.id=b.organism_id AND lo.organism_id=%s
         WHERE NOT d.closed AND NOT p.author_hidden AND NOT p.coordinator_hidden
           AND EXISTS(SELECT FROM public.core_boardconfirmationitem i WHERE i.thread_uuid=d.thread_uuid)
           AND NOT EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=d.thread_uuid AND a.operation='INITIATE')
         ORDER BY d.thread_uuid LIMIT 1""", [org])
    return rows[0] if rows else None


def _next_thread(org):
    number, used = len(askings(org)) + 1, lists(org)
    while str(_thread(org, number)) in used:
        number += 1
    return _thread(org, number)


def _constitution_waits(org, rows, rounds, listed):
    # Whether the next asking holds the constitution itself. Every trustee in office must then vote for it.
    from core.founding import constitution_words
    reference = constitution_words.names(org)["reference"]
    return any(row["reference"] == reference and _asked_in(row, rounds, listed) is None for row in rows)


def may_ask(credential, org):
    from core import outside_meeting, policy_add, voting_rules
    place = policy_add.standing(credential, org)
    return bool(place and place["open"] and policy_add.asking_place(credential, org)
                and (voting_rules.meetings_open() or not outside_meeting.meeting_only(org)))


def status(org, binding, coordinator):
    """What a document's page says about the Board's confirmation, or None where there is nothing to say.

    ``coordinator`` is called only where the button could show: whether this reader may ask the Board.
    """
    rows = documents(org)
    row = next((one for one in rows if str(binding) in (one.get("bindings") or [str(one["binding"])])), None)
    if row is None:
        return None
    listed, rounds = lists(org), askings(org)
    asking = _asked_in(row, rounds, listed)
    name = row["entered_by"] or "a former member"
    ready = prepared(org) if asking is None else None
    if ready and row["id"] in listed[str(ready["thread"])].values():
        return {"line": f"Entered by {name}. The question is ready. Whoever leads a Board meeting takes it up there.",
                "url": reverse("discussion_topic", args=(org, row["board"], ready["thread"])), "link": "See the question",
                "question_only": True}
    if asking is None:
        ask = {"ask_url": reverse("board_confirmation_ask", args=[org]) if row["board_open"] and coordinator() else "",
               "button": BUTTON, "everybody": _constitution_waits(org, rows, rounds, listed)}
        last = next((one for one in reversed(rounds) if _lists_it(row, one, listed)), None)
        ended = last and last["result"]
        corrected = row.get("corrected_at")
        # A correction the Board has carried since is newer than the vote before it, and is said below instead.
        if last is not None and (last.get("altered") or not (corrected and corrected > _stamp(ended["at"]))):
            on_list = listed.get(str(last["thread"])) or {}
            versions = _versions(row)
            here = next((one for one in versions if str(one["binding"]) == str(binding)), None)
            put = next((one for one in reversed(versions) if one["version"] in on_list), None)
            said = ((OTHER_WORDS if ended else OTHER_WORDS_NOW) if last.get("altered") else
                    f"The Board did not confirm version {put['number']} of this document."
                    if here and put and here["version"] != put["version"] else ended_words(ended))
            question_only = bool(meeting_notice(last))
            return ask | {"line": said if said == "The Board did not confirm this." else f"Entered by {name}. {said}",
                          "url": reverse("discussion_topic", args=(org, row["board"], last["thread"])) + "#vote",
                          "link": "See the question" if question_only else "See the Board's vote",
                          "question_only": question_only}
        if not row["board_open"]:
            return None
        mended = f" Replaced by the Board's vote on {_day(row['corrected_at'])}." if row.get("corrected_at") else ""
        return ask | {"line": f"Entered by {name}.{mended} Not yet confirmed by the Board."}
    link = reverse("discussion_topic", args=(org, row["board"], asking["thread"])) + "#vote"
    result = asking["result"]
    notice = meeting_notice(asking)
    label = "See the question" if notice else "See the Board's vote"
    on_list = listed.get(str(asking["thread"]))
    if on_list is not None:
        # The vote speaks for the version it listed, and for no other version of this document.
        versions = _versions(row)
        here = next((one for one in versions if str(one["binding"]) == str(binding)), None)
        asked = next((one for one in reversed(versions) if one["version"] in on_list), None)
        if here is not None and asked is not None and here["version"] != asked["version"]:
            words = ("The Board has been asked to confirm version {n} of this document, and not this version."
                     if result is None else
                     "The Board confirmed version {n} of this document on {day}. It did not confirm this version.")
            line = words.format(n=asked["number"], day=_day(result["at"]) if result else "")
            return {"line": f"{line} {notice}" if notice else line,
                    "url": link, "link": label, "question_only": bool(notice)}
    if result is None:
        line = f"Entered by {name}. The Board has been asked to confirm it."
        return {"line": f"{line} {notice}" if notice else line, "url": link,
                "link": label, "question_only": bool(notice)}
    return {"line": f"Confirmed by the Board on {_day(result['at'])}.", "url": link, "link": "See the Board's vote"}


def wrong_here(org, binding, suggest_url):
    # The way to put a wrong entry right, on the current page of a Policy entered from before INTEVIA.
    if not suggest_url or not any(str(binding) in (row.get("bindings") or [str(row["binding"])]) for row in documents(org)):
        return None
    from core import outside_meeting
    return {"copy_wrong_url": suggest_url,
            "meeting_only": outside_meeting.only_words() if outside_meeting.meeting_only(org) else ""}


def corrected(org, binding):
    """Give back {"line": ...} with one sentence for the page of a later version. None where the binding is not
    of a later version, or its document is not among those that ``documents`` gives for this organisation."""
    # On a later version of a document entered from before INTEVIA: who wrote it and when the Board carried it.
    rows = discussion._rows("""
        SELECT v.version_number, e.recorded_at AS carried_at,
               (SELECT __CORRECTED_BY__ FROM public.core_identity a WHERE a.id=m.author_ids[1]) AS corrected_by
          FROM public.core_organismlawbinding b
          JOIN public.core_libraryresourceversion v ON v.id=b.version_id AND v.version_number>1
          JOIN public.core_libpolicyversion m ON m.version_id=v.id
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id
         WHERE b.binding_uuid=%s""".replace("__CORRECTED_BY__", person_names.shown_name_sql("a.id")), [binding])
    if not rows or not any(str(binding) in (row.get("bindings") or []) for row in documents(org)):
        return None
    row = rows[0]
    return {"line": f"This version replaces what was first entered. Written by {row['corrected_by'] or 'a former member'}. "
                    f"The Board carried it on {_day(row['carried_at'])}. Version 1, as first entered, stays on the record."}


def _title(content):
    return first_laws.title(content).lstrip("# ").strip()


def _listed(rows, organisation, org):
    """One line for each document, as it stands now, with a link to it.

    The constitution's two records carry one title and are one line. Two Policies with one title are two documents
    and two lines, told apart by the day each was entered. A document the Board has corrected is listed and linked
    in the corrected version, with a link to the version first entered, which stays on the record."""
    from core.founding import constitution_words
    # The constitution is held as two records: its words, and the Article that holds the Board's size.
    constitution = {str(constitution_words.names(org)["binding"]), str(constitution_words.rule_binding(org))}
    found, constitution_listed = [], False
    for row in rows:
        title = _title(row.get("current_content") or row["content"])
        own = library_policy.recorded_as_own(row["version"], organisation)
        if constitution & {str(one["binding"]) for one in _versions(row)}:
            if constitution_listed:
                continue
            constitution_listed = True
        found.append((row, title, own))
    count = {}
    for _, title, _ in found:
        count[title] = count.get(title, 0) + 1
    lines = []
    for row, title, own in found:
        versions = _versions(row)
        now, first = versions[-1], versions[0]
        line = f"- {title}"  # A Topic's words are plain text, so no mark is written round a title.
        if count[title] > 1:
            line += f", entered on {_day(row['entered_at'])}"
        line += ". " + (own["facts"] if own else first_laws.line(row["id"]))
        if now["number"] > 1:
            line += (f" This is version {now['number']}, as the Board corrected it on {_day(row['corrected_at'])}."
                     " Version 1, as first entered, stays on the record.")
        lines.append(line)
    return lines


# The words of a Topic stay as they were written, and the Board's answer can change before it votes (direction 836).
AT_A_MEETING = ("When INTEVIA wrote this, your trustees decided only at a meeting. While that is so, whoever leads a Board "
                "meeting takes this Topic up there, and the trustees vote there. If that has changed, they vote here.")
RULE_HEADING = "Confirm our constitution and the rules INTEVIA counts by"


BODY_WORDS = {"BOARD": "Your Board", "MEMBERS": "Your members", "MEETING": "Your Board's meetings"}


def _summary(lines):
    from core import voting_rules
    text = ["This one vote also confirms the rules below for ordinary votes in Discussion"
            + (" and at Board meetings." if any(line["body"] == "MEETING" for line in lines) else "."),
            "The answers, the clauses and who gave each answer are part of this motion."]
    body = None
    for line in lines:
        if line["body"] != body:
            body = line["body"]
            text.extend(["", BODY_WORDS[body]])
        joiner = " " if line["label"].endswith("?") else " — "
        text.append("- " + line["label"] + joiner + line["words"].rstrip(".") + ".")
    return "\n".join(text)


def _credit(line, names):
    from core.rules_in_force import UNKNOWN
    source = line["source"]
    if source == "unknown":
        return UNKNOWN + " who gave this answer."
    if source == "default":
        return "INTEVIA’s usual rule."
    if source == "correction":
        return "From the Board’s correction."
    if source == "meeting":
        first, second = names.get(line["by"]), names.get(line["agreed_by"])
        return (f"Checked by {first} and {second}. A meeting can vote by it." if first and second else
                "Two people check this rule before a meeting can vote by it.")
    if source == "policy":
        return "From the Board’s voting Policy, adopted on " + _day(line["at"]) + "."
    if source == "vote":
        return "From a vote on " + _day(line["at"]) + "."
    name = names.get(line["by"])
    if not name or not line["at"]:
        return UNKNOWN + " who gave this answer."
    if source == "usual":
        return f"Your constitution does not say. INTEVIA's usual rule, chosen by {name} on {_day(line['at'])}."
    return f"Said by {name} on {_day(line['at'])}."


def _choices(line, names):
    from core import voting_rules
    for choice in line["choices"]:
        who = names.get(choice["by"])
        credit = f"Said by {who} on {_day(choice['at'])}." if who and choice["at"] else "INTEVIA cannot say who chose this."
        if choice["kind"] == "rounding":
            yield "Rounding — " + voting_rules.ROUNDINGS[choice["value"]] + ". " + credit
        else:
            yield "Whose rule — " + voting_rules.BODIES[choice["value"]] + ". " + credit


def _rule_panel(org, thread):
    from core import essential_answers, models, rules_in_force, voting_rules
    items = list(models.RuleCheckItem.objects.filter(
        living_organism__organism_id=org, thread_uuid=thread).select_related("living_organism"))
    if not items:
        return None
    rounds = rounds_of([thread])
    # A question that waits for a meeting has no round yet.
    asking = rounds[0] if rounds else dict(altered=_reworded(thread), result=None)
    lines = [item.as_named for item in items]
    names = rules_in_force.speakers(lines)
    current = {(r["body"], r["line"]): rules_in_force.named(r)
               for r in rules_in_force.read(items[0].living_organism) + rules_in_force.at_meetings(items[0].living_organism)}
    shown = []
    for item in items:
        line = item.as_named
        now = current.pop((item.body, item.line), None)
        changed = not rules_in_force.same(now, line)
        shown.append(dict(line, heading=BODY_WORDS[item.body], changed=changed,
                          credit=_credit(line, names), details=list(_choices(line, names)),
                          given=essential_answers.CHOICES.get(line.get("answer"))))
    result = asking["result"]
    return dict(lines=shown, changed=bool(current) or any(s["changed"] for s in shown),
                altered=asking["altered"], ended=bool(result),
                carried=bool(result and result["carried"]), day=_day(result["at"]) if result else "")


def panel(org, thread):
    """The documents one asking listed, each with a link to the exact version listed: what that vote confirms.

    A Topic's own words are plain text and carry no link, so the links are drawn here, from the list kept with the
    asking. None for a Topic that is no asking, or an asking made before lists were kept."""
    on_list = lists(org).get(str(thread))
    if not on_list:
        return None
    from core.founding.constitution_words import rule_binding
    rows, shown, titles = documents(org), [], {}
    for row in rows:
        versions = _versions(row)
        asked = next((one for one in versions if one["version"] in on_list), None)
        if asked is None:
            continue
        title = _title(asked["content"])  # The listed version's own title, whichever version it is.
        if str(rule_binding(UUID(str(org)))) in {str(one["binding"]) for one in versions}:
            title += ": the size of the Board"
        titles[title] = titles.get(title, 0) + 1
        address = lambda one: reverse("organisation_law_version", args=[org, one["binding"], one["number"]])
        shown.append({"title": title, "entered": _stamp(row["entered_at"]), "version": asked["number"], "url": address(asked),
                      "first_url": address(versions[0]) if asked["number"] > 1 else ""})
    for one in shown:
        one["same_title"] = titles[one["title"]] > 1
    if shown:
        motion = _rule_panel(org, thread)
        if motion:
            shown[0]["motion"] = motion
    return shown or None


def _reworded(thread):
    return bool(discussion._rows("""SELECT 1 FROM public.core_discpost p JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid
        WHERE p.thread_uuid=%s AND p.post_number=1 AND v.version_number>1 LIMIT 1""", [thread]))


def confirms_nothing(thread):
    """Why an asking's vote confirms no document, in one sentence, or "" where it still can: its words were changed
    after INTEVIA sent them, or the question ended with no vote."""
    rounds = rounds_of([thread])
    if not rounds and _reworded(thread):
        return "The words of this Topic were changed after INTEVIA sent them."
    for row in rounds:
        if row["altered"]:
            return "The words of this Topic were changed after INTEVIA sent them."
        if row["result"] and (row["result"].get("stopped") or meeting_notice(row)):
            return ended_words(row["result"])
    return ""


def open_vote(credential, org, board):
    """Open main's own Topic in the Board's discussion, listing every waiting document, with an ordinary vote.

    ``board`` is the Board's Circle and the category a Topic may start in. Returns the Topic, the one that is there
    where every document is before the Board already, or None where nothing waits and nothing was asked. Main decides
    who may start the Topic and put it to the vote.

    What waits, the number of the asking, the question and its list are one transaction with the organisation's turn,
    so two presses at once cannot put the same documents to the Board twice (direction 347).
    """
    from core import models
    from src.intevia.services.clock import database_now
    with transaction.atomic():
        discussion._actor(credential)  # Actor before organisation, as in the law and Topic commands.
        owner = models.LivingOrganism.objects.select_for_update().get(organism_id=org)
        from core import outside_meeting, voting_rules
        at_meeting, ready = voting_rules.meetings_open() and outside_meeting.meeting_only(org), prepared(org)
        if ready:
            if not outside_meeting.meeting_only(org):  # The Board may decide outside a meeting after all.
                cq.put_forward(credential=credential, organism_uuid=org, circle_uuid=board[0], thread_uuid=ready["thread"],
                               version_uuid=ready["version"], request_uuid=uuid5(ready["thread"], "vote"))
            return ready["thread"]
        rows, asked = waiting(org), askings(org)
        if not rows:
            there = next((one for one in reversed(asked) if not one["altered"] and (
                one["result"] is None or one["result"]["carried"])), None)
            return there and UUID(str(there["thread"]))
        thread = _next_thread(org)
        name = member_navigation.member_organisation_name(credential=credential, organism_uuid=org)["full_name"]
        from core.founding import constitution_words
        reference = constitution_words.names(org)["reference"]
        markdown = "\n".join([
            "These documents were agreed before this organisation used INTEVIA, and were entered here as shown.",
            "", *_listed(rows, name, org), "",
            "A vote in favour confirms that each was entered correctly. It changes no law: they are in force already.",
            "", "It confirms the documents listed here, in the versions linked below, and no other.",
        ])
        lines = []
        if any(row["reference"] == reference for row in rows):
            from core import rules_in_force
            try:
                with voting_rules.taking_turns(owner):
                    lines = [rules_in_force.named(line) for line in rules_in_force.read(owner) + rules_in_force.at_meetings(owner)]
            except voting_rules.TurnTaken:
                raise discussion.DiscussionRefused(code="DISC_POST_INPUT")
            markdown += "\n\nEvery trustee in office when voting closes must vote in favour to confirm the constitution."
            markdown += " The same vote confirms the rules named here. They stand or fall together.\n\n" + _summary(lines)
        if at_meeting:
            markdown += "\n\n" + AT_A_MEETING
        scope = dict(credential=credential, organism_uuid=org, circle_uuid=board[0], thread_uuid=thread)
        topic = discussion_posts.start_topic(
            **scope, category_uuid=board[1], post_uuid=uuid5(thread, "post"), request_uuid=uuid5(thread, "topic"),
            title=RULE_HEADING if lines else HEADING, markdown=markdown, topic_type="SUGGESTION")
        if not at_meeting:
            cq.put_forward(**scope, version_uuid=topic["version"], request_uuid=uuid5(thread, "vote"))
        # What went into this asking, by exact version: the vote confirms these and no other.
        at = database_now()
        models.BoardConfirmationItem.objects.bulk_create([
            models.BoardConfirmationItem(thread_uuid=thread, living_organism=owner, resource_id=row["id"],
                                         version_id=_versions(row)[-1]["version"], at=at) for row in rows])
        if lines:
            models.RuleCheckItem.objects.bulk_create([
                models.RuleCheckItem(thread_uuid=thread, living_organism=owner, at=at, body=line["body"],
                                     line=line["line"], check_row_id=line["check"], as_named=line)
                for line in lines])
    return thread


@login_required(login_url="login")
@require_http_methods(["POST"])
def ask(request, org):
    """One press by the Organisation Coordinator."""
    from core import policy_add
    place = policy_add.standing(request.user, org)
    board = policy_add.asking_place(request.user, org) if place and place["open"] else None
    try:
        thread = open_vote(request.user, org, board) if board else None
    except (IntegrityError, DatabaseError, discussion.DiscussionRefused, discussion.DiscussionUnavailable, library_policy.PolicyRefused,
            member_navigation.NavigationUnavailable) as refused:
        log.warning("Board not asked to confirm. %s", type(refused).__name__)
        thread = None
    if thread is None:
        from core import outside_meeting
        if board and outside_meeting.meeting_only(org):
            return forms.refusal(request, "CQ_MEETING_ONLY")
        return forms._unavailable(request, org, refused_submission=True)
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, board[0], thread)) + "#vote")
    response.status_code = 303
    return response
