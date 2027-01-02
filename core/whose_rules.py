# Whose answers a vote of the Board was counted by: the rules that the Board confirmed, or the answers somebody gave before it did.
# Said on a result, in the minutes and beside the rules, for an organisation whose constitution was read from its file.
from django.urls import reverse

from core import models, rules_in_force
from core.founding import constitution_import, constitution_words
from src.intevia.services import discussion, person_names

CHECKED = ("take_part", "carried", "essentials")


def _day(stamp):
    from core import board_confirmation
    return board_confirmation._day(stamp)


def _and(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _motions(organisation):
    # Each vote that confirmed the constitution with its rules, oldest first: when it was carried, and the Board's rules it named.
    from core import board_confirmation
    copies = models.BoardConfirmationItem.objects.filter(
        living_organism=organisation, resource__resource_id=constitution_words.names(organisation.organism_id)["reference"])
    named = {}
    for item in models.RuleCheckItem.objects.filter(living_organism=organisation, body="BOARD", line__in=rules_in_force.FIELDS,
                                                    thread_uuid__in=copies.values("thread_uuid")):
        named.setdefault(item.thread_uuid, []).append(item.as_named)
    if not named:
        return []
    return [(board_confirmation._stamp(row["result"]["at"]), row["thread"], named[row["thread"]])
            for row in board_confirmation.rounds_of(list(named)) if row["result"] and row["result"]["carried"] and not row["altered"]]


def _as_confirmed(rule, lines):
    for line in lines:
        value = line["value"]
        if not isinstance(value, dict):
            return False
        for key, held in value.items():
            if key in rule and (bool(rule[key]) if key == "waive_minimum" else rule[key]) != held:
                return False
    return True


def policy_name(policy):
    from core import board_confirmation
    return f"the Board’s voting Policy, version {policy['version']}, adopted on {_day(board_confirmation._stamp(policy['adopted_at']))}"


def by_policy(policy):
    # The ballot keeps which Policy it was counted by, and whether a clause of the constitution set one of its rules.
    if policy.get("beside_clauses"):
        return f"Counted by the constitution where it sets a rule, and otherwise by {policy_name(policy)}."
    return f"Counted by {policy_name(policy)}."


class Reader:
    # One organisation's record, read once. Each result then asks nothing more of the database.
    def __init__(self, organisation, ballots):
        self.copy = constitution_import.approved(organisation) if organisation else None
        if self.copy is None:
            return
        self.motions = _motions(organisation)
        rows = discussion._rows("SELECT act_uuid, effective_at, facts->>'meeting' AS meeting FROM public.core_cqact WHERE act_uuid=ANY(%s::uuid[])",
                                [[str(one) for one in ballots]])
        self.opened = {str(row["act_uuid"]): row["effective_at"] for row in rows}
        self.at_meetings = {str(row["act_uuid"]) for row in rows if row["meeting"]}
        self.voted = [row["effective_at"] for row in discussion._rows(
            """SELECT effective_at FROM public.core_cqact WHERE organism_id=%s AND operation='SETTINGS'
               AND authority_source->>'kind'='CQ_RESULT'""", [organisation.pk])]
        self.checks = list(models.VotingRuleCheck.objects.filter(
            living_organism=organisation, body="BOARD", line__in=CHECKED, checked_by__isnull=False).order_by("pk"))
        self.names = person_names.shown_names([row.checked_by_id for row in self.checks])

    def say(self, record):
        policy = (record.get("rule") or {}).get("voting_policy")
        if policy and not record["rule"].get("constitution_confirmation"):
            return by_policy(policy)
        opened = self.copy and record.get("rule") and self.opened.get(str(record.get("ballot")))
        # A vote opened before there was a copy was counted by no answer about it.
        if not opened or opened < self.copy.approved_at:
            return ""
        if record["rule"].get("constitution_confirmation"):
            return "INTEVIA has a rule of its own for this vote: every trustee in office must vote for it."
        if str(record["ballot"]) in self.at_meetings:
            return ""  # A meeting counts by its own eight rules. What is known here is who answered for the rules of Discussion.
        last = next((one for one in reversed(self.motions) if one[0] <= opened), None)
        if last and _as_confirmed(record["rule"], last[2]):
            return f"Counted by the rules that the Board confirmed on {_day(last[0])}."
        if last:
            return ("Counted by the rules as they stood when voting opened. They are not all the rules that the Board confirmed on "
                    f"{_day(last[0])}.")
        said = {row.line: row.checked_by_id for row in self.checks if row.checked_at <= opened}
        names = sorted({self.names.get(person) for person in said.values()} - {None})
        if not names or any(at <= opened for at in self.voted):
            return "Counted by the rules as they stood when voting opened. The Board had not confirmed them."
        return f"Counted by the answers of {_and(names)}. The Board had not confirmed them when voting opened."


def of_result(organisation, record):
    return Reader(organisation, [record["ballot"]]).say(record) if record.get("ballot") else ""


def beside_the_rules(organisation, board_uuid):
    # For the page of the rules, while voting is on.
    if constitution_import.approved(organisation) is None or board_uuid is None:
        return None
    lines = [line for line in rules_in_force.read(organisation) if line["body"] == "BOARD"]
    confirmed = [line for line in lines if line["confirmed"]]
    motions = _motions(organisation)
    if not confirmed:
        names = sorted({name for name in rules_in_force.speakers([line for line in lines if line["source"] == "check"]).values() if name})
        first = f"The Board's votes are counted by the answers of {_and(names)}." if names else "The Board's votes are counted by the rules below."
        return {"title": "Your Board has not confirmed these rules", "kind": "warning",
                "lines": [first, "The rules are named in the vote that confirms your constitution. Every trustee in office must vote for it."]}
    day, thread, _ = motions[-1]
    said = {"title": f"Your Board confirmed these rules on {_day(day)}", "kind": "success", "lines": [],
            "url": reverse("discussion_topic", args=[organisation.organism_id, board_uuid, thread]) + "#vote", "label": "See the Board's vote"}
    left = [line["label"].rstrip("?") for line in lines if not line["confirmed"]]
    if left:
        said.update(title=f"Your Board confirmed some of these rules on {_day(day)}", kind="warning",
                    lines=["Not confirmed as they stand now:", *(one + "." for one in left)])
    return said


def closed_line(organisation, line, body="BOARD"):
    # Why somebody can no longer change this answer alone: the day on which the Board confirmed it as it stands, or "".
    if constitution_import.approved(organisation) is None:
        return ""
    found = next((one for one in rules_in_force.read(organisation) if (one["body"], one["line"]) == (body, line)), None)
    return _day(found["confirmed_at"]) if found and found["confirmed"] else ""
