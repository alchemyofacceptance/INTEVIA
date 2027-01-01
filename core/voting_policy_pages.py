# Draft the Board's voting Policy: the start, three steps and the check (direction 803, the piece P2 of return 794). Nothing
# here changes a rule. The check sends the draft to the Board (direction 830, core/voting_policy_send.py). A sentence of the Policy is always cut from the text that the database writes.
import json
import logging
import re

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import board_seats, models, outside_meeting, voting_policy_advice, voting_policy_send, voting_rules, voting_rules_page
from core.cache import personal_response
from core.voting_policy_advice import number
from src.intevia.services import constitution_reader, cq, discussion, member_navigation, policy_proposals, voting_policy

log = logging.getLogger(__name__)
TITLES = {"before": "Before the vote", "vote": "The vote", "count": "The count"}
SAYS = {"before": "Say how trustees agree on the wording.", "vote": "Say how trustees vote, and for how long.",
        "count": "Say what it takes for a proposal to be carried."}
STEP_OF = {"clarity": "before", "clear": "before", "days": "vote", "abstain": "vote", "total": "count", "carried": "count", "take_part": "count"}
LABELS = {"clarity": "Clarity", "clear": "Who must be clear", "days": "How long a vote lasts", "abstain": "May a trustee abstain",
          "total": "Who counts in the total", "carried": "What counts as carried", "take_part": "How many must take part"}
CHOICES = {
    "clarity": (("on", "On"), ("off", "Off")),
    "clear": (("answers", "Everyone who answers"), ("all", "Every trustee"), ("percent", "A percentage")),
    "abstain": (("no", "No"), ("yes", "Yes")),
    "total": (("all", "All trustees at the close"), ("cast", "Only the votes cast"), ("part", "Only those taking part")),
    "carried": (("half", "More than half"), ("three_fifths", "Three fifths"), ("two_thirds", "Two thirds"), ("three_quarters", "Three quarters"),
                ("everyone", "Everyone"), ("percent", "Another percentage"))}
TOTAL = {"all": "All trustees in office when the vote closes", "cast": "Only the votes cast", "part": "Only those taking part"}
DEFAULT = "INTEVIA’s default"
OWN = "Your organisation’s own choice"
NO_CLAUSE = "INTEVIA found no clause that sets this."
WRONG = {"days": "Give a whole number of days, from 1 to 28.", "clear_percent": "Give a whole number from 51 to 99.",
         "carried_percent": "Give a whole number from 51 to 99."}
CANNOT = "Your constitution sets a voting rule that this Policy cannot hold yet. The draft cannot be finished here."
NO_CHANGE = ("A Board can adopt its voting Policy without changing a rule.",
             "The rules then become its own, and stay if INTEVIA’s defaults change.")
CORE = ("clarity", "clear", "days", "abstain", "total", "carried")
FRACTIONS = {(3, 5): "three_fifths", (2, 3): "two_thirds", (3, 4): "three_quarters", (1, 1): "everyone"}


def _as_values(rules):
    # The rules that a vote is counted by, as the choices of the Policy. A share that is no choice of the lists is left out.
    clear = rules["cdpt_percent"]
    values = {"clarity": "on" if rules["clarity_stage"] else "off", "days": rules["vote_days"], "abstain": bool(rules["abstention"]),
              "total": {"ELIGIBLE": "all", "VOTES_CAST": "cast", "PARTICIPANTS": "part"}[rules["threshold_base"]]}
    if rules["clarity_stage"]:
        values.update({"clear": "answers"} if clear is None else {"clear": "all"} if clear == 100 else {"clear": "percent", "clear_percent": clear})
    top, bottom = rules["numerator"], rules["denominator"]
    if rules["threshold"] == "MAJORITY":
        values["carried"] = "half"
    elif top and bottom:
        share = next((name for (a, b), name in FRACTIONS.items() if a * bottom == top * b), None)
        if share:
            values["carried"] = share
        elif 50 * bottom < 100 * top and 100 * top % bottom == 0:
            values.update(carried="percent", carried_percent=100 * top // bottom)
    return values


def _part_words(rules, size):
    # AGF: this rule shows only where it says something.
    form, held = rules["quorum_form"], rules.get("quorum_value")
    if form == "NO_FLOOR":
        return ""
    if form == "MAJORITY":
        return "More than half of all trustees"
    if rules.get("quorum_share_denominator"):
        return voting_rules.take_part_words(rules, "trustees", size if size >= 3 else None).rstrip(".")
    return f"{number(held).capitalize()} trustees" if form == "ABSOLUTE" else f"{held}% of all trustees"


def _part_effect(rules, values, size):
    # AGJ: what a number of trustees who must take part does, where the votes for alone would not meet it.
    form, held = rules["quorum_form"], rules.get("quorum_value")
    if form not in ("ABSOLUTE", "PERCENT") or size < 3 or "carried" not in values or values["total"] != "all":
        return []
    must = voting_rules.needed(rules, size) if rules.get("quorum_share_denominator") else held if form == "ABSOLUTE" else -(-size * held // 100)
    votes = voting_policy_advice.needed(size, values)
    if not votes < must <= size:
        return []
    return [f"{number(must).capitalize()} trustees must take part.",
            f"If {number(size - votes)} stay{'s' if size - votes == 1 else ''} silent, {number(votes)} votes for are not enough."]


class Today:
    # The Board's rules as they stand, where each comes from, and INTEVIA's defaults.
    def __init__(self, request, organisation, board):
        org, seen = organisation.organism_id, cq.settings(credential=request.user, organism_uuid=organisation.organism_id)
        self.on, settings = bool(seen["settings"].get("enabled")), seen["settings"]
        if not self.on:
            settings = voting_rules.as_switched_on(organisation, board, settings)
        self.settings, named = settings, voting_rules_page._named_rules(organisation, seen["version"])
        self.size = voting_rules_page._trustees(organisation)
        self.rules = settings | voting_rules.main_counts_by(settings, "BOARD", board, named)
        self.adopted = voting_policy.adopted(organisation) if self.on else None
        if self.adopted and self.adopted["state"] == "IN_FORCE":
            clauses = [law for law in settings.get("provisions", []) if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS"
                       and law.get("body") in ("ALL_BOARDS", str(board))]
            self.rules = self.rules | voting_policy.over(self.rules, clauses, self.adopted)
        self.values, self.part = _as_values(self.rules), _part_words(self.rules, self.size)
        usual = discussion._rows("SELECT settings FROM public.cq_platform_defaults")[0]["settings"]
        usual = json.loads(usual) if isinstance(usual, str) else usual
        self.default = _as_values(usual | voting_rules.main_counts_by(usual, "BOARD", board, {}))
        links = voting_rules_page._law_links(request.user, org)
        self.clauses, cited = {}, []
        for law in settings.get("provisions", []):
            if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS" and law.get("body") in ("ALL_BOARDS", str(board)):
                found = {"number": law["provision"], "url": None, "binding": links.get(str(law.get("binding")))}
                cited.append(law["provision"])
                for key, part in (("total", "base"), ("carried", "carried"), ("abstain", "abstain"), ("take_part", "take_part")):
                    if set(voting_rules.COUNTED[part]) & set(law["value"]):
                        self.clauses[key] = found
        # Whether a trustee may abstain can rest on a clause that INTEVIA keeps beside the answer, and not among the settings. The
        # count leaves such an answer to the constitution (0650), so the draft does too.
        from core import essential_answers
        approved = voting_rules_page.constitution_import.approved(organisation)
        said = essential_answers.answers(organisation, approved) if approved else {}
        spoken = (said.get("sources") or {}).get("abstain") if said.get("abstain") in ("YES", "NO") else None
        if spoken and "abstain" not in self.clauses:
            row = approved.clauses.filter(pk__in=spoken).order_by("position").first()
            if row is not None:
                self.clauses["abstain"] = {"number": row.number, "url": None, "binding": None}
        self.outside = outside_meeting.latest(org)
        self.named, self.silent = named, voting_rules.silent(organisation)
        constitution = voting_rules.constitution(organisation)
        self.read = constitution == voting_rules.READ
        self.no_constitution = constitution == voting_rules.NO_CONSTITUTION
        copy = approved
        kept = {row.number: row for row in copy.clauses.filter(left_out_note="").order_by("position")} if copy else {}
        from core.founding import constitution_words
        law = links.get(str(constitution_words.names(org)["binding"]))
        self.places = {clause.number: f"{law}#clause-{mark}" for mark, clause in constitution_words._kept(copy)} if copy and law else {}
        for found in self.clauses.values():
            found["url"] = self.places.get(found["number"]) or found["binding"]
        ties = [row for row in essential_answers.casting(list(kept.values()), essential_answers.answers(organisation, copy)) if not row["meeting"]] if copy else []
        # Only a clause that denies a casting vote is the source of "The Chair has no casting vote". One that gives it is named apart.
        self.tie = next(({"number": row["number"], "url": self.link(row["number"]), "denied": row["answer"] == constitution_reader.NOBODY_CASTS}
                         for row in ties if row["answer"] or row["where"]), None)
        first = [self.outside.clause_number] if self.outside and self.outside.rule["answer"] == "YES" else []
        numbers = dict.fromkeys(first + cited + ([self.tie["number"]] if self.tie else []))
        self.constitution = [found for each in numbers if (found := self._said(each, kept.get(each)))][:12]

    def link(self, clause):
        return self.places.get(clause)

    def _said(self, clause, row):
        # The clause's own sentences, as the text holds them: one to a line. A clause too long for the text is left out whole.
        words = row.words if row is not None else self.outside.clause_words if self.outside and self.outside.clause_number == clause else ""
        lines = [" ".join(line.split()) for line in re.split(r"(?<=[.;:])\s+|\n+", words) if line.strip()]
        if not lines or len(lines) > 12 or any(len(line) > 300 for line in lines) or len(f"clause {clause}") > 60:
            return None
        return {"where": f"clause {clause}", "lines": lines}

    def source(self, rule):
        if rule in self.clauses:
            return {"clause": self.clauses[rule]}
        if self.adopted and self.adopted["state"] == "IN_FORCE" and not (rule == "abstain" and "abstention" not in self.adopted["rules"]):
            return {"source_words": voting_rules_page._from_policy(self.adopted).rstrip(".")}
        row = (self.named or {}).get({"total": "base"}.get(rule, rule))
        if row:
            return {"source_words": voting_rules_page._source(row)}
        if self.values.get(rule) == self.default.get(rule):
            return {"source_words": DEFAULT}
        return {"source_words": OWN}

    def no_clause(self, rule):
        # Said only of a rule that a person checked and found no clause for.
        return self.read and rule not in self.clauses and ("BOARD", {"total": "base"}.get(rule, rule)) in self.silent


def words(rule, values):
    if rule not in values:
        return ""
    held = values[rule]
    if rule == "days":
        return "1 day" if held == 1 else f"{held} days"
    if rule == "abstain":
        return "Yes" if held else "No"
    if rule == "total":
        return TOTAL[held]
    if held == "percent":
        return f"{values[rule + '_percent']}%" + (" of all trustees" if rule == "clear" else "")
    return dict(CHOICES[rule])[held]


def whole(today, stored):
    # Today's rules, with what the draft has chosen laid over them. A rule that a clause sets is never the draft's to change.
    values = {key: value for key, value in today.values.items()}
    for rule in CORE:
        if rule in stored and rule not in today.clauses:
            values.pop(rule + "_percent", None)
            values[rule] = stored[rule]
            if stored[rule] == "percent" and rule + "_percent" in stored:
                values[rule + "_percent"] = stored[rule + "_percent"]
    if values["clarity"] == "off":
        values.pop("clear", None)
        values.pop("clear_percent", None)
    else:
        values.setdefault("clear", "answers")
    if "take_part" in today.clauses:
        values["take_part"] = "constitution"  # The count follows the clause, so the text gives no number of its own.
    return values


def cut(values, today):
    # The one text, cut by its own headings: what a page shows of the Policy is what the Board would adopt.
    try:
        text = voting_policy.text(values | ({"constitution": today.constitution} if today.constitution else {}))
    except voting_policy.PolicyRefused:
        return "", {}
    parts = {}
    for block in text.split("\n\n"):
        heading, *lines = block.split("\n")
        parts[heading] = lines
    return text, parts


def _share(value):
    return int(value) if re.fullmatch(r"[1-9][0-9]", value or "") and 51 <= int(value) <= 99 else None


def _sent(step, data, today):
    # What this step's form says: the choices, and what is wrong with a number.
    found, wrong = {}, {}
    for rule in (rule for rule in CORE if STEP_OF[rule] == step and rule not in today.clauses):
        held = data.get(rule)
        if rule == "days":
            if re.fullmatch(r"[1-9][0-9]?", held or "") and int(held) <= 28:
                found["days"] = int(held)
            else:
                wrong["days"] = WRONG["days"]
        elif held not in dict(CHOICES[rule]):
            if rule != "clear" or data.get("clarity") != "off":
                wrong[rule] = "Choose one."
        elif rule == "abstain":
            found["abstain"] = held == "yes"
        elif rule != "clear" or data.get("clarity") != "off":
            found[rule] = held
            if held == "percent":
                share = _share(data.get(rule + "_percent"))
                if share is None:
                    wrong[rule + "_percent"] = WRONG[rule + "_percent"]
                else:
                    found[rule + "_percent"] = share
    return found, wrong


def _open(request, org):
    # The organisation, its Board and today's rules, for one of its Organisation Coordinators alone.
    scope = {"credential": request.user, "organism_uuid": org}
    with transaction.atomic():
        owner = member_navigation.member_organisation_name(**scope)
        organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
        circles = member_navigation.member_navigation(**scope)["circles"]
        board = next((row["circle_uuid"] for row in circles if row["kind"] == "GOVERNANCE"), None)
        if organisation is None or board is None or not board_seats._coordinator(organisation, request.intevia_identity):
            raise member_navigation.NavigationUnavailable()
        return owner, organisation, Today(request, organisation, board), voting_policy.draft(organisation)


def guarded(view):
    @personal_response
    @login_required(login_url="login")
    @require_http_methods(["GET", "HEAD", "POST"])
    def shown(request, org, **kwargs):
        posting = request.method == "POST"
        try:
            return view(request, org, **kwargs)
        except (member_navigation.NavigationUnavailable, discussion.DiscussionUnavailable):
            return render(request, "core/organisation_unavailable.html", {"refused_submission": posting}, status=404)
        except DatabaseError as error:
            log.error("The draft of the voting Policy could not be read. %s", type(error).__name__)
            return render(request, "core/organisation_unavailable.html", {"refused_submission": posting}, status=503)
    return shown


def _go(name, org, **kwargs):
    response = HttpResponseRedirect(reverse(name, kwargs={"org": org, **kwargs}))
    response.status_code = 303
    return response


def _base(owner, org, title):
    return {"organisation": owner, "library_org": org, "catalogue_domains": True, "title": title,
            "rules_url": reverse("voting_rules", args=[org]), "start_url": reverse("voting_policy", args=[org])}


def _next(done):
    return next((step for step in voting_policy.STEPS if step not in done), None)


@guarded
def start(request, org):
    owner, _, today, draft = _open(request, org)
    done = draft.steps if draft else []
    then = _next(done)
    steps = [{"number": at, "title": TITLES[step], "done": step in done, "url": reverse("voting_policy_step", args=[org, step])}
             for at, step in enumerate(voting_policy.STEPS, start=1)]
    clause = next((row for row in today.constitution if today.outside and row["where"] == f"clause {today.outside.clause_number}"), None)
    return render(request, "core/voting_policy_start.html", _base(owner, org, "Draft the Board’s voting Policy") | {
        "steps": steps, "then": steps[voting_policy.STEPS.index(then)] if then else None, "begun": bool(draft),
        "check_url": reverse("voting_policy_check", args=[org]), "clause": clause, "law_url": today.link(today.outside.clause_number) if clause else None,
        "no_constitution": today.no_constitution,
        "meeting_only": outside_meeting.only_words() if outside_meeting.meeting_only(org) else ""})


def _card(rule, today, values, chosen, parts, wrong):
    fixed = rule in today.clauses
    card = {"rule": rule, "label": LABELS[rule], "today": words(rule, today.values) or "Your constitution’s own rule", "default": words(rule, today.default) or "None",
            "clause": today.clauses.get(rule), "no_clause": today.no_clause(rule), "chosen": chosen.get(rule),
            "percent": chosen.get(rule + "_percent") or "", "wrong": wrong.get(rule), "wrong_percent": wrong.get(rule + "_percent"),
            "options": CHOICES.get(rule, ()), "hand": "" if fixed or not (today.named or {}).get({"total": "base"}.get(rule, rule)) else today.source(rule)["source_words"],
            "beside": None if fixed or wrong else voting_policy_advice.beside(rule, values, today.size) if rule in values or rule == "clear" else None}
    clarity, vote, count = (parts.get(heading, []) for heading in ("Clarity", "The vote", "The count"))
    card["lines"] = {"clarity": clarity if values["clarity"] == "off" else [], "clear": clarity[1:], "days": vote[1:2], "abstain": [],
                     "total": count[1:2] + [line for line in count if line.startswith("A trustee with a conflict")], "carried": []}[rule]
    return card


@guarded
def step(request, org, step):
    owner, organisation, today, draft = _open(request, org)
    if outside_meeting.meeting_only(org) or step not in TITLES:
        return _go("voting_policy", org)
    stored = {key: value for key, value in (draft.policy_values if draft else {}).items() if key != "constitution"}
    asked, wrong, problem, seen, status = {}, {}, "", draft.saves if draft else 0, 200
    looking = request.method != "POST" and "look" in request.GET
    if request.method == "POST" or looking:
        asked, wrong = _sent(step, request.POST if request.method == "POST" else request.GET, today)
    if step == "before" and asked.get("clarity") == "off":
        stored.pop("clear", None)
        stored.pop("clear_percent", None)
    values = whole(today, stored | asked if not wrong else stored)
    if request.method == "POST" and wrong:
        status = 400
    elif request.method == "POST":
        done = [*(draft.steps if draft else []), step]
        own = {rule for rule in CORE if STEP_OF[rule] in done}
        kept = {key: value for key, value in values.items() if key.removesuffix("_percent") in own}
        if today.constitution:
            kept["constitution"] = today.constitution
        try:
            count = request.POST.get("seen", "")
            row = voting_policy.save(organisation, request.intevia_identity, kept, steps=done,
                                     seen=int(count) if re.fullmatch(r"[0-9]{1,9}", count) else -1, began_with=voting_policy_send.beside(today, step))
        except voting_policy.PolicyRefused as refused:
            log.warning("The draft of the voting Policy was not saved. %s", refused.code)
            problem, status = refused.cause, 409
            values = whole(today, stored)
        else:
            at = voting_policy.STEPS.index(step)
            if _next(row.steps) is None:
                return _go("voting_policy_check", org)
            return _go("voting_policy_step", org, step=_next(row.steps) if at == 2 else voting_policy.STEPS[at + 1])
    _, parts = cut(values, today)
    typed = request.POST if request.method == "POST" and not problem else request.GET if looking else {}
    chosen = {key: value for key, value in values.items()}
    chosen["abstain"] = "yes" if values["abstain"] else "no"
    chosen.update({key: typed[key] for key in typed if key.removesuffix("_percent") in CORE and key.removesuffix("_percent") not in today.clauses})
    rules = [rule for rule in CORE if STEP_OF[rule] == step]
    cards = [_card(rule, today, values, chosen, parts, wrong) for rule in rules]
    for card in cards:
        card["hidden"] = card["rule"] == "clear" and chosen.get("clarity") == "off"
    part = None
    if step == "count":
        clause, lines = today.clauses.get("take_part"), [line for line in parts.get("The count", []) if line.endswith("must take part.")]
        if clause or values["total"] != "all":
            must = voting_policy_advice.most(today.size)
            part = {"label": LABELS["take_part"], "today": today.part or "No separate rule", "clause": clause, "lines": [] if clause else lines,
                    "fact": _part_effect(today.rules, values, today.size) if clause else
                    [f"With {number(today.size)} trustees, {number(must)} must take part."] if today.size >= 3 else []}
        elif today.part and not clause:
            part = {"label": LABELS["take_part"], "today": today.part, "clause": None, "lines": [], "draft": "No separate rule",
                    "fact": _part_effect(today.rules, today.values, today.size)}
    at = voting_policy.STEPS.index(step)
    return render(request, "core/voting_policy_step.html", _base(owner, org, "Rules for the Board’s votes in Discussion") | {
        "number": at + 1, "step_title": TITLES[step], "says": SAYS[step], "step": step, "cards": cards, "part": part, "problem": problem,
        "wrong": bool(wrong) and not looking, "seen": seen, "back_url": reverse("voting_policy", args=[org])}, status=status)


def changes(today, values):
    # Each rule that the draft would change, by the words for it, and no other. How many must take part follows the total.
    found = []
    for rule in CORE:
        if rule == "clear" and "clear" not in values:
            continue
        old, new = words(rule, today.values), words(rule, values)
        if old != new and rule not in today.clauses and not (rule == "clear" and "clear" not in today.values):
            found.append({"rule": rule, "label": LABELS[rule], "new": new, "old": old, "words": f"{new}, instead of {str(today.values[rule]) if rule == 'days' else old[:1].lower() + old[1:]}"})
    then = "" if values["total"] == "all" else "More than half of all trustees"
    if "take_part" not in today.clauses and then != today.part:
        found.append({"rule": "take_part", "label": LABELS["take_part"], "new": then or "No separate rule", "old": today.part or "No separate rule",
                      "words": f"{then or 'No separate rule'}, instead of {(today.part or 'No separate rule')[:1].lower() + (today.part or 'No separate rule')[1:]}"})
    return found


def _reading(request, org):
    # The check as it stands: its draft, the whole text, each change with its advice, and what a press would do.
    owner, organisation, today, draft = _open(request, org)
    if draft is None or _next(draft.steps) or outside_meeting.meeting_only(org):
        return None
    values = whole(today, draft.policy_values)
    text, _ = cut(values, today)
    changed, advice = changes(today, values), voting_policy_advice.given(values, today.size)
    plan = voting_policy_send.Plan(request, org, organisation, today, draft, text, values)
    return owner, organisation, today, values, text, changed, advice, plan


def _prepared(request, org):
    # The same reading for a press, and what is kept with the text: the changes as the page showed them, and the advice against them.
    read = _reading(request, org)
    if read is None:
        return None, None
    *_, changed, advice, plan = read
    return plan, ([{key: row[key] for key in ("rule", "label", "old", "new")} for row in changed],
                  [{"rule": rule, "label": LABELS[rule], "lines": lines} for rule, lines in advice.items()])


def _carries(values, size):
    # What it takes for the vote on this draft to be carried, by the rules of today.
    if values["carried"] != "everyone":
        return voting_policy_advice.beside("carried", values, size)["lines"]
    if values["total"] == "all":
        return ["All trustees must vote for it."]
    return ["Everyone who votes must vote for it." if values["total"] == "cast" else "Everyone who takes part must vote for it.",
            "One vote against stops it." if values["total"] == "cast" or not values["abstain"] else "One vote against stops it, and so does one abstention."]


@guarded
def check(request, org):
    problem = ""
    if request.method == "POST":
        went, problem = voting_policy_send.press(request, org, lambda: _prepared(request, org))
        if went:
            return went
    read = _reading(request, org)
    if read is None:
        return _go("voting_policy", org)
    owner, organisation, today, values, text, changed, advice, plan = read
    for row in changed:
        row["advice"] = advice.get(row["rule"], [])
    moved = {row["rule"] for row in changed}
    same = []
    for rule in CORE:
        if rule in moved or rule == "clear" and "clear" not in values:
            continue
        fact = voting_policy_advice.beside(rule, values, today.size)
        same.append({"rule": rule, "label": LABELS[rule], "words": words(rule, values) or "Your constitution’s own rule", **today.source(rule),
                     "fact": fact["lines"] if fact and not fact["advice"] and rule == "carried" else [], "advice": advice.get(rule, [])})
    if "take_part" not in moved and (today.part or values["total"] != "all"):
        same.append({"rule": "take_part", "label": LABELS["take_part"], "words": today.part, **today.source("take_part"), "advice": [],
                     "fact": _part_effect(today.rules, values, today.size)})
    for row in (*changed, *same):
        row["step_number"], row["step_title"] = voting_policy.STEPS.index(STEP_OF[row["rule"]]) + 1, TITLES[STEP_OF[row["rule"]]]
        row["url"] = reverse("voting_policy_step", args=[org, STEP_OF[row["rule"]]]) + "#" + row["rule"]
    settings, usual = today.settings, cq_defaults()
    own = lambda key: DEFAULT if settings.get(key) == usual.get(key) else OWN
    denied = bool(today.tie and today.tie["denied"])
    fixed = [{"label": "Who puts a Suggestion forward", "words": "Its author, or the Board’s Coordinator" if settings.get("coordinator_initiation") else "Only its author", "source": own("coordinator_initiation")},
             {"label": "Preparation", "words": f"Up to {settings['preparation_days']} days", "source": own("preparation_days")},
             *([{"label": "How long Clarity lasts", "words": f"{settings['clarity_days']} days", "source": own("clarity_days")}] if values["clarity"] == "on" else []),
             {"label": "If the vote is tied", "words": "The Suggestion does not pass.", "source": DEFAULT,
              "clause": today.tie if denied else None, "more": "The Chair has no casting vote." if denied or not today.tie else
              f"In Discussion nobody has a casting vote. Clause {today.tie['number']} of your constitution speaks of one."}]
    count = len(changed)
    voted = bool(discussion._rows("""SELECT 1 FROM public.core_cqact a WHERE a.organism_id=%s AND a.operation='SETTLE'
                                     AND public.cq_board_vote(a.board_uuid,a.thread_uuid) LIMIT 1""", [organisation.pk]))
    decide = ["Your Board already votes, so it will use today’s rules to decide whether to adopt this Policy." if voted else
              "Your Board has not voted in INTEVIA yet. It will use today’s rules to decide whether to adopt this Policy.",
              "The Board votes on the whole Policy" + (", and not only on the one change." if count == 1 else ", and not only on the changes." if count else ".")]
    if today.size >= 3 and "carried" in today.values:
        decide += _carries(today.values, today.size)
    decide.append(f"This vote lasts up to {words('days', today.values)}.")
    before = ["The trustees will see the Suggestion in the Board’s discussion."]
    before += (["The Policy in force stays as it is until the Board adopts the next version."] if plan.law else
               ["Members can read the proposed Policy under Organisation laws."])
    before += ["Once you send it, its words cannot be edited.", "You can withdraw it until voting opens." if plan.seat else
               "You have no seat on the Board, so you cannot withdraw it after you send it."]
    before.append("No rule changes unless the Board adopts it.")
    lost = plan.last and plan.last["ended"]
    title, about, *blocks = [block.split("\n") for block in text.split("\n\n")] if text else [[""], []]
    return render(request, "core/voting_policy_check.html", _base(owner, org, "Check your draft") | {
        "changed": changed, "same": same, "fixed": fixed, "decide": decide, "no_change": NO_CHANGE, "problem": problem, "stops": plan.stops, "before": before, "plan": plan,
        "check_url": reverse("voting_policy_check", args=[org]), "declares": policy_proposals.DECLARATION if plan.law else "",
        "lost": voting_policy_send.lost_words(lost) if lost and not plan.stops else "",
        "count": "No change in this draft" if not count else "One change in this draft" if count == 1 else f"{number(count).capitalize()} changes in this draft",
        "text": [{"heading": title[0], "lines": about}, *({"heading": block[0], "lines": block[1:]} for block in blocks)] if text else []}, status=409 if problem else 200)


def instead(request, org, reference):
    # The Board's voting Policy is changed through its draft and by no other form: INTEVIA counts only by words that it writes
    # itself. For any other law, None. The way is the draft for an Organisation Coordinator, and for others who drafts it.
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    law = voting_policy.law_now(organisation) if organisation else None
    if law is None or law["reference"] != reference:
        return None
    mine = board_seats._coordinator(organisation, getattr(request, "intevia_identity", None))
    return {"lines": ["INTEVIA writes the words of this Policy from the rules that your Board chooses.",
                      "You can draft a change, and the Board decides by vote." if mine else
                      "An Organisation Coordinator can draft a change, and the Board decides by vote."],
            "url": reverse("voting_policy" if mine else "voting_rules", args=[org]),
            "label": "Draft a change to this Policy" if mine else "How your organisation votes", "drafts": mine}


def cq_defaults():
    usual = discussion._rows("SELECT settings FROM public.cq_platform_defaults")[0]["settings"]
    return json.loads(usual) if isinstance(usual, str) else usual


def offered(request, organisation):
    # For an Organisation Coordinator of an organisation with a Board: the way in to the draft, or None.
    if organisation is None or not board_seats._coordinator(organisation, getattr(request, "intevia_identity", None)):
        return None
    if not models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").exclude(state="CLOSED").exists():
        return None
    draft = voting_policy.draft(organisation)
    return {"url": reverse("voting_policy", args=[organisation.organism_id]), "begun": draft is not None,
            "label": "Continue the Board’s voting Policy" if draft else "Draft the Board’s voting Policy"}
