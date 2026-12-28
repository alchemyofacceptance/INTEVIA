"""The Board corrects its own copied number: what the review's vote would put right (direction 162, ruling WQ1).

Where the Board's review marks a clause as copied wrongly, and that clause sets one of the Board's own voting
rules, the rule is read here from the right words. The review shows it before the Chair sends it, the vote says
it, and the vote carries it to main as a settings change (migration 0207). Main cannot read that the number is
what the right words say, so it is never typed by a person: it is read from the right words, here, and nowhere else.

Nothing here writes. core/service_project_review.py makes the one call that sends.
"""
import json
import logging
import re
from difflib import SequenceMatcher
from types import SimpleNamespace

from django.db import DatabaseError, IntegrityError, transaction

from core import models, voting_rules
from src.intevia.services import constitution_reader as reader, cq, discussion

log = logging.getLogger(__name__)
LINE = {"CQPT": "take_part", "CQPT_SHARE": "share", "CQT": "carried", "BASE": "base"}
KEY_OF = {"take_part": "quorum", "share": "quorum", "carried": "majority", "base": "majority"}
OPENED_WITH = "This vote is counted by the rule it opened with."
NOT_READ = "INTEVIA could not read a rule in the right words."
MEMBERS_NOW = ("Clause {clause} was copied wrongly. Its right words set a rule for your members, and not for the Board. "
               "This vote does not change how the Board's votes are counted.")
MEMBERS_OWN = ("Clause {clause} sets a rule for your members. This vote cannot change how it is counted: that rule is "
               "the members' to change. Votes of the members are still counted by the earlier words.")
CANNOT = ("Clause {clause} was copied wrongly, and INTEVIA cannot count by its right words: {why} "
          "The Board's votes are still counted by the earlier words.")
# Numbers alone change by this vote (direction 174): never what a rule is counted from, and never its kind.
NOT_A_NUMBER = ("Clause {clause} was copied wrongly in more than a number. This vote can put right a number, and not "
                "what a vote is counted from or the kind of rule. The Board's votes are still counted by the earlier words.")
NUMBERS = {"take_part": ("quorum_value", "waive_minimum"), "carried": ("numerator", "denominator"),
           # The share in "a number or a share, whichever is greater": its two numbers (migration 0241).
           "share": ("quorum_share_numerator", "quorum_share_denominator")}
SHARE_ROUNDING = ("Clause {clause} was copied wrongly in how its share is rounded. This vote can put right the numbers, "
                  "and not the rounding. The Board's votes are still counted by the earlier share.")
SHARE_ADDED = ("the right words give a number or a share, whichever is greater, where the copy gave a number alone. "
               "This vote cannot add the share.")
MAIN_REFUSED = ("INTEVIA could not carry the corrected voting rule with this vote, so the review was not sent. "
                "Nothing was recorded, and the Board's votes are still counted by the rule as it was copied. "
                "Ask INTEVIA Support.")


def _flat(words):
    return " ".join((words or "").split()).lower()


def _most_like(told, sentences):
    return max((sentence[:600] for sentence in sentences), default=None,
               key=lambda sentence: SequenceMatcher(None, told, _flat(sentence), autojunk=False).ratio())


def _corrected_fact(fact, parts):
    """The fact as the right words give it; the fact itself where no corrected part holds its sentence; None where
    the part was corrected and INTEVIA reads no such rule in the right words."""
    if not fact.confirmed:
        # The founder typed these words; they are not the copy's, so no correction of the copy changes them.
        return fact, False
    # The rule's own sentence, as the founder confirmed it, must stand inside the words marked as copied wrongly.
    # Main asks the same, by the same words (migration 0207): marking another clause of the article is not enough.
    told = _flat(fact.quote) or _flat(fact.found)
    part = next((part for part in parts if told and told in _flat(part.get("entered"))), None)
    if part is None:
        return fact, False
    right = part.get("right") or ""
    # A clause can say "quorum" twice and set it once, and can give two majorities. The corrected rule is the one of
    # this kind that is most like the rule the founder confirmed (direction 222), read whole (direction 237).
    if fact.key == "quorum":
        said = _most_like(told, list(reader.quorum_rules(right, fact.clause.heading)[0].values()) or [
            sentence for sentence in reader._sentences(right) if re.search(r"\bquorum\b", sentence, re.IGNORECASE)])
        found = said
    else:
        said = _most_like(told, reader.rules(right, "majority"))
        found = reader.majority_in(said) if said else None
    if not found or reader._CUT in said:  # Where a number ends is not sure, so no rule is read.
        return None, True
    return SimpleNamespace(pk=fact.pk, key=fact.key, label=fact.label, found=found, entered="", confirmed=True,
                           quote=said, clause=fact.clause), True


def right_reading(project):
    """The voting rules as the review's right words give them, and which (clause, kind of rule) a correction touched.

    Returns (reading, touched, unread, members). `touched` holds (clause number, "quorum" or "majority") for each rule
    whose sentence the review marked as copied wrongly; `unread` holds those INTEVIA reads no rule in; `members` holds
    those whose right words name the members and surely set a rule for them.
    """
    organisation = project.living_organism
    parts = {row.about_id: list(((row.answers or {}).get("clauses") or {}).values()) for row in project.activities.all()}
    facts, touched, unread = [], set(), set()
    for fact in voting_rules.answered(organisation):
        marked = parts.get(fact.clause_id) or []
        if fact.key not in ("quorum", "majority") or not marked:
            facts.append(fact)
            continue
        now, was_touched = _corrected_fact(fact, marked)
        if was_touched:
            touched.add((fact.clause.number, fact.key))
        if now is None:
            unread.add((fact.clause.number, fact.key))
        else:
            facts.append(now)
    # Whose rule each clause is comes from the one answer that every page reads: what was said at the check counts here too.
    # It was said beside the copied words. Where the right words surely speak of another body, the right words count.
    said = voting_rules.owners(organisation)[1]
    whose = dict(said["whose"])
    members = set()
    for fact in facts:
        body, sure = voting_rules._body(fact) if (fact.clause.number, fact.key) in touched else (None, False)
        if sure and body not in whose.get(fact.pk, ()):
            whose.pop(fact.pk, None)
        # The page says that the right words set a members' rule, so they must name the members: a heading is not enough.
        words = f"{fact.quote} {fact.found}" if sure and body == "MEMBERS" else ""
        if voting_rules._MEMBERS.search(words) or voting_rules._OF_MEMBERS.search(words):
            members.add((fact.clause.number, fact.key))
    return voting_rules.read(facts, {**said, "whose": whose}), touched, unread, members


def _said(line, new, old):
    # In the words a trustee would use. Two plain numbers are said as numbers.
    if line == "share":
        return (f"the share in the Board's quorum is counted as “{voting_rules.share_words(new)}” "
                f"and no longer as “{voting_rules.share_words(old)}”")
    if line == "take_part":
        if new.get("quorum_form") == old.get("quorum_form") == "ABSOLUTE":
            return f"the Board's quorum is counted as {new['quorum_value']} and no longer as {old['quorum_value']}"
        was, now = (voting_rules.take_part_words(dict(voting_rules.USUAL_VALUES, **value)) for value in (old, new))
        return f"the Board's quorum is counted as “{now}” and no longer as “{was}”"
    if line == "carried":
        was, now = (voting_rules.carried_words(dict(voting_rules.USUAL_VALUES, **value)) for value in (old, new))
        return f"what carries a Board vote is counted as “{now}” and no longer as “{was}”"
    was, now = (voting_rules.BASE_WORDS[value["threshold_base"]] for value in (old, new))
    return f"a Board vote is counted from “{now}” and no longer from “{was}”"


def compare(project, held):
    """Against main's settings as they stand: what the vote would change, what it cannot, and the provisions to send.

    Only a clause the review marked is looked at, and only the rule whose own sentence was corrected. A change is
    one of the Board's own clauses with a new value. Everything else is kept exactly as it is held, in its place.
    """
    reading, touched, unread, members = right_reading(project)
    board = str(project.circle.circle_uuid)
    sent, changes, cannot = [], [], []
    for law in held:
        line = LINE.get(law.get("setting"))
        clause = law.get("provision")
        sent.append(law)
        if (line is None or law.get("stage") != "VOTE" or law.get("decision") != "ALL_DECISIONS"
                or (clause, KEY_OF[line]) not in touched):
            continue
        body = "BOARD" if law.get("body") == board else "MEMBERS" if law.get("body") == "LO" else None
        entry = reading["found"].get((body, line)) if body else None
        if entry is not None and entry["clause"] == clause and entry["value"] == law.get("value"):
            continue
        if body == "MEMBERS":
            cannot.append({"clause": clause, "words": MEMBERS_OWN.format(clause=clause)})
        elif (entry is not None and entry["clause"] == clause and body == "BOARD" and line == "share"
                and entry["value"]["quorum_share_rounding"] != law["value"]["quorum_share_rounding"]):
            cannot.append({"clause": clause, "words": SHARE_ROUNDING.format(clause=clause)})
        elif entry is not None and entry["clause"] == clause and body == "BOARD" and (
                line not in NUMBERS or {key: value for key, value in entry["value"].items() if key not in NUMBERS[line]}
                != {key: value for key, value in law["value"].items() if key not in NUMBERS[line]}):
            cannot.append({"clause": clause, "words": NOT_A_NUMBER.format(clause=clause)})
        elif entry is not None and entry["clause"] == clause and body == "BOARD":
            sent[-1] = dict(law, value=entry["value"])
            changes.append({"clause": clause, "line": line, "words": _said(line, entry["value"], law["value"])})
        elif body == "BOARD" and (clause, KEY_OF[line]) in members:
            cannot.append({"clause": clause, "words": MEMBERS_NOW.format(clause=clause)})
        else:
            why = next((gap["why"] for gap in reading["gaps"] if gap["clause"] == clause and gap["line"] == line),
                       NOT_READ if (clause, KEY_OF[line]) in unread else voting_rules.GAP_UNREAD)
            cannot.append({"clause": clause, "words": CANNOT.format(clause=clause, why=why)})
    share = reading["found"].get(("BOARD", "share"))
    if share is not None and (share["clause"], "quorum") in touched and not any(
            law.get("setting") == "CQPT_SHARE" and law.get("provision") == share["clause"] and law.get("body") == board
            for law in held):
        cannot.append({"clause": share["clause"], "words": CANNOT.format(clause=share["clause"], why=SHARE_ADDED)})
    return {"provisions": sent, "changes": changes, "cannot": cannot}


def _main_takes(organisation, board_circle, attachment):
    """Main's own plan for this change in this Board's vote, asked and not written. True where main would take it."""
    try:
        with transaction.atomic():
            rows = discussion._rows(
                """SELECT public.cq4_plan(b.organism_id,b.board_uuid,%s::jsonb,public.intevia_clock_statement()) AS plan
                   FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
                   WHERE b.organism_id=%s AND c.circle_uuid=%s""",
                [json.dumps(attachment, default=str), organisation.pk, board_circle])
    except (IntegrityError, DatabaseError) as refused:
        log.warning("Main's plan for the corrected rule could not be asked. %s", type(refused).__name__)
        return False
    plan = rows[0]["plan"] if rows else None
    plan = json.loads(plan) if isinstance(plan, str) else plan
    return bool(plan) and plan.get("route") == "CQ_BOARD_COPY" and "reason" not in plan


class MainRefused(Exception):
    """Main would not take the corrected rule in the review's own vote. The whole sending is undone."""


def permitted(project, attachment):
    """Ask main's own plan for this change, after the note of the sending is kept and in the same transaction.

    Raises MainRefused where main says no or cannot be asked. The caller's transaction then undoes the note, the
    Topic and the vote together, so no review is sent promising a rule that main would not write.
    """
    if attachment and not _main_takes(project.living_organism, str(project.circle.circle_uuid), attachment):
        raise MainRefused(MAIN_REFUSED)


def proposal(project, credential):
    """What the review's vote would carry: the lines to show and say, and main's attachment where there is one.

    `lines` are shown before the Chair sends and are written into the vote. `attachment` is None where nothing
    changes. It compares and promises nothing of main: see `permitted`.
    """
    nothing = {"lines": [], "attachment": None, "changes": []}
    try:
        organisation = project.living_organism
        current = cq.settings(credential=credential, organism_uuid=organisation.organism_id)
        held = current["settings"].get("provisions", [])
        found = compare(project, held)
        lines, attachment = list(dict.fromkeys(row["words"] for row in found["cannot"])), None
        if found["changes"]:
            attachment = cq.settings_attachment(
                organism_uuid=str(organisation.organism_id),
                predecessor=str(current["version"]) if current["version"] else None,
                changes={"provisions": found["provisions"]})
            # A preview: what the vote would carry. Main is not asked here. It can only say yes once the note of
            # the sending is kept (migration 0207), so it is asked by `permitted`, after `record_sending`.
            lines = [f"If this carries, {change['words']} (clause {change['clause']})." for change in found["changes"]
                     ] + _whole_clauses(project, found["changes"]) + [OPENED_WITH] + lines
        return {"lines": lines, "attachment": attachment, "changes": found["changes"] if attachment else []}
    except Exception as exc:
        # The review is still sent. Nothing is promised, and the amber card stays, because nothing is carried.
        log.error("The corrected voting rules could not be read. %s", type(exc).__name__)
        return nothing


def _whole_clauses(project, changes):
    # The rule is shown beside the whole clause as it would read once corrected (direction 196, point 7): the
    # Board's vote is the check of that rule, so the Board reads every sentence of the clause, not one.
    _, marked = voting_rules.review_marks(project.living_organism, carried=False)
    numbers = {change["clause"] for change in changes}
    return [f"Clause {clause.number} would then read, whole: “{voting_rules.corrected_words(clause, marked[clause.pk])}”"
            for clause in models.ConstitutionClause.objects.filter(pk__in=marked).order_by("position")
            if clause.number in numbers]


def record_sending(project, thread_uuid, attachment):
    """Keep which Topic is the review's own vote and the exact change it carries, in the Topic's own transaction.

    Main reads this note (migration 0207). It is how main knows a vote is the review's own: a Board's vote may
    carry a corrected number only where it is this Topic's vote and this very change.
    """
    if not attachment:
        return
    patch = {key: value for key, value in attachment["spec"].items() if key != "organism"}
    models.ReviewRuleVote.objects.create(project=project, thread_uuid=thread_uuid, patch=patch)


def still_differs(organisation_uuid):
    """Clause numbers whose corrected rule main does not yet count by. None where it cannot be told: the card stays."""
    try:
        from core import service_project_review
        project = models.ServiceProject.objects.filter(
            living_organism__organism_id=organisation_uuid,
            template_key=service_project_review.ConstitutionReview.key).select_related(
            "circle", "living_organism").order_by("-pk").first()
        if project is None:
            return None
        held = discussion._rows("SELECT public.cq_settings(%s) AS settings", [project.living_organism_id])[0]["settings"]
        held = json.loads(held) if isinstance(held, str) else held
        found = compare(project, held.get("provisions", []))
        return {row["clause"] for row in found["changes"] + found["cannot"]}
    except Exception as exc:
        log.error("Whether a corrected rule is counted by could not be read. %s", type(exc).__name__)
        return None
