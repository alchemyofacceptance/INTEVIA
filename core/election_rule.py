"""State the election rule a constitution already has, and check it in plain words.

The page asks only what the election engine can hold (migration 0184). Who votes and who
nominates are facts of the office, shown and never asked. The rule is filed under the
provision the office already cites, so one adoption is enough. Starting values, each
with the clause it came from, arrive as query values: a field name, and the same name
followed by "_from".
"""
import json
import logging
import re
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django import forms as django_forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core.cache import personal_response
from core.election_pages import NOMINATION, NOMINATION_DAYS, SECOND_ASKED
from src.intevia.services import _record_names, discussion, first_laws, library_policy, member_navigation

log = logging.getLogger(__name__)

SHARES = {"2/3": (2, 3, "two thirds"), "3/4": (3, 4, "three quarters"), "3/5": (3, 5, "three fifths")}
BASES = {"VOTES_CAST": "the votes cast", "PARTICIPANTS": "everyone who takes part, abstentions included",
         "ELIGIBLE": "everyone who may vote"}
VACANCIES = {"BY_ELECTION": "the Board holds a new election", "BOARD_CQ": "the Board chooses someone by a vote"}
OTHER_QUORUM = ("If the clause says something else, such as \"one third or two, whichever is greater\", "
                "INTEVIA cannot hold that yet. Leave the box above unticked and tell your Organisation Coordinator.")
# The four questions about counting. They are asked only where the office's own clause differs from how the
# organisation votes (direction 141, box 3); a rule that says nothing about counting follows the organisation's.
COUNTING = ("win", "base", "abstention", "quorum", "quorum_value")
DIFFERENT = ("different", "different_clause") + COUNTING
FOLLOWS = "The vote is counted by how your organisation votes."
NEEDS_CLAUSE = "Give the clause that says something different."
NEEDS_ANSWER = "Answer this from the clause."
COORDINATOR_ONLY = ("For now only an Organisation Coordinator can send a new Bylaw to the Board. "
                    "Nothing has been recorded. Ask your Organisation Coordinator to open this page.")
NOT_SENT = "We could not put this to the Board. Nothing was recorded. Please try again."
# Shown again, and not sent, where the page the press came from did not show the difference (direction 196, addition B).
LOOK_AGAIN = ("Your answers and what your constitution says are not the same. Read the difference below. "
              "Nothing was sent to the Board.")
CHANGED_SINCE = ("Something on this page changed since you read it, so nothing was sent to the Board. "
                 "Read the page again before you send it.")
# Who may record a holder appointed before INTEVIA: fixed by the Human Governor's rulings WC6 and WC7, and never
# asked on the form. The Organisation Coordinator records, the holder confirms, and an end date is always given.
RECOGNITION = {"authority": "office:LO_COORDINATOR", "term": "APPOINTMENT_RECORD"}
HELD_BEFORE = ("A holder appointed before INTEVIA is recorded by an Organisation Coordinator and confirmed by the "
               "holder, with the date the term ends.")


def offices(org):
    return discussion._rows("""
        SELECT d.role_uuid, d.code, d.nomination_policy, d.nomination_basis, d.appointing_body_reference AS body,
               (SELECT v.provision_reference FROM public.core_organismroledefinitionprovision v
                 WHERE v.definition_id=d.id AND v.relationship='OFFICE_BASIS' LIMIT 1) AS cited
          FROM public.core_organismroledefinition d
          JOIN public.core_livingorganism lo ON lo.id=d.living_organism_id
         WHERE lo.organism_id=%s AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM' AND d.active
           AND d.code<>'COORDINATOR' AND NOT starts_with(d.code,'INTEVIA_')
           AND NOT EXISTS (SELECT FROM public.core_organismroledefinition n WHERE n.supersedes_id=d.id)
         ORDER BY d.code""", [org])


def office_facts(row):
    route = row["nomination_policy"]
    if row["nomination_basis"] == "SILENT" and route in ("A", "B"):
        route = "C"
    body = (row["body"] or "").removeprefix("body:")
    return {"code": row["code"], "label": _record_names.office_label(row["code"]), "body": body,
            "who": "The Board" if body == "GOVERNANCE" else "The members",
            "nomination": NOMINATION.get(route, "Read the office record."), "cited": row["cited"]}


class ElectionRuleForm(django_forms.Form):
    clause = django_forms.CharField(max_length=20, label="Clause number in your constitution",
                                    help_text="As it is printed, such as 12.3.")
    office = django_forms.ChoiceField(label="Which office does this clause fill?")
    different = django_forms.BooleanField(
        required=False, label="This office's clause says something different",
        help_text="Tick this only if the clause gives this office its own way of counting. Then answer the questions below.")
    different_clause = django_forms.CharField(required=False, max_length=20, label="Which clause says so?",
                                              help_text="As it is printed, such as 12.3.")
    win = django_forms.ChoiceField(
        required=False, label="What counts as winning?", widget=django_forms.RadioSelect, initial="MAJORITY",
        choices=[("MAJORITY", "More than half")] + [(key, "At least " + words) for key, (_, _, words) in SHARES.items()])
    base = django_forms.ChoiceField(required=False, label="Counted from", initial="VOTES_CAST",
                                    choices=[(key, words[0].upper() + words[1:]) for key, words in BASES.items()])
    abstention = django_forms.ChoiceField(required=False, label="May a voter abstain?", widget=django_forms.RadioSelect,
                                          choices=[("yes", "Yes"), ("no", "No")], initial="yes",
                                          help_text="If the leading candidates tie, nobody is elected.")
    quorum = django_forms.ChoiceField(
        required=False, label="How many must take part?", widget=django_forms.RadioSelect, initial="MAJORITY", help_text=OTHER_QUORUM,
        choices=[("MAJORITY", "More than half of those who may vote"), ("ABSOLUTE", "At least a number of people"),
                 ("PERCENT", "At least a percentage of those who may vote")])
    quorum_value = django_forms.IntegerField(required=False, min_value=1, label="That number or percentage",
                                             help_text="A number of people is 3 or more. A percentage is 51 to 100.")
    term_length = django_forms.IntegerField(required=False, min_value=1, label="How long is a term?",
                                            help_text="Leave this empty if your constitution sets no end.")
    term_unit = django_forms.ChoiceField(label="Counted in", choices=[("years", "Years"), ("months", "Months")],
                                         initial="years")
    notice_days = django_forms.IntegerField(
        required=False, min_value=0, max_value=999, label="How many days of notice does an election need?",
        help_text="Members are told when the election is called. Voting opens once this many days have passed. "
                  "Leave this empty if your constitution asks for none.")
    second = django_forms.ChoiceField(
        required=False, label="Does a nomination need a second trustee to support it?", widget=django_forms.RadioSelect,
        choices=[("no", "No"), ("yes", "Yes")], initial="no", help_text="No, unless your rules say so.")
    nomination_days = django_forms.IntegerField(
        required=False, min_value=1, max_value=999, initial=7, label="How many days do nominations stay open?",
        help_text="Seven, unless your rules give another number. Nominations can be closed sooner.")
    vacancy = django_forms.ChoiceField(
        label="If the office falls empty, how is it filled?", widget=django_forms.RadioSelect, initial="BY_ELECTION",
        choices=[(key, words[0].upper() + words[1:]) for key, words in VACANCIES.items()])

    def __init__(self, *args, known=(), sources=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["office"].choices = [(row["code"], row["label"]) for row in known]
        for name, clause in (sources or {}).items():
            field = self.fields[name]
            field.help_text = (f"INTEVIA read this from clause {clause}. Check it against your constitution. "
                               + field.help_text).strip()

    def usual(self):
        return [field for field in self if field.name not in DIFFERENT]

    def differing(self):
        return [self[name] for name in DIFFERENT]

    def clean(self):
        data = super().clean()
        if not data.get("different"):
            # Nothing about counting is taken from an unticked form, whatever was sent with it.
            data.update(different_clause="", win="", base="", abstention="", quorum="", quorum_value=None)
            for name in COUNTING:
                self.errors.pop(name, None)
        else:
            if not (data.get("different_clause") or "").strip():
                self.add_error("different_clause", NEEDS_CLAUSE)
            for name in ("win", "base", "abstention", "quorum"):
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, NEEDS_ANSWER)
        kind, value = data.get("quorum"), data.get("quorum_value")
        if kind == "ABSOLUTE" and (value is None or value < 3):
            self.add_error("quorum_value", "Give a number of people, 3 or more.")
        if kind == "PERCENT" and (value is None or not 51 <= value <= 100):
            self.add_error("quorum_value", "Give a percentage from 51 to 100.")
        length = data.get("term_length")
        if length and length * (12 if data.get("term_unit") == "years" else 1) > 999:
            self.add_error("term_length", "INTEVIA holds a term of up to 83 years.")
        return data


def months(data):
    return (data["term_length"] or 0) * (12 if data["term_unit"] == "years" else 1)


def bylaw(data, office, name=None):
    """The exact wording the Board would adopt: one provision, filed under the name the office cites."""
    rule = {"type": "OFFICE", "place": office["code"], "body": office["body"]}
    if data.get("different"):
        counting = {"threshold_base": data["base"], "abstention": data["abstention"] == "yes", "tie": "NOT_QUALIFIED",
                    "quorum_form": data["quorum"]}
        if data["win"] == "MAJORITY":
            counting["threshold"] = "MAJORITY"
        else:
            counting.update(threshold="FRACTION", numerator=SHARES[data["win"]][0], denominator=SHARES[data["win"]][1])
        if data["quorum"] != "MAJORITY":
            counting["quorum_value"] = data["quorum_value"]
        rule["counting"] = counting
    if months(data):
        rule["term"] = {"months": months(data)}
    if data["notice_days"]:
        rule["notice_days"] = data["notice_days"]
    if data.get("second") == "yes":
        rule["second"] = True
    if data.get("nomination_days") and data["nomination_days"] != NOMINATION_DAYS:
        rule["nomination_days"] = data["nomination_days"]
    name = name or office["cited"] or data["clause"]
    made = {"title": "Election of the " + office["label"], "clause": data["clause"], "elections": {name: rule},
            "recognitions": {name: {"type": "OFFICE", "place": office["code"], **RECOGNITION}},
            "vacancies": {name: {"type": "OFFICE", "place": office["code"], "route": data["vacancy"],
                                 "authority": "GOVERNANCE"}}}
    if data.get("different"):
        # The clause that gives this office its own way of counting is kept in what the Board adopts, beside the
        # rule and not inside it: main refuses an unknown key inside a rule (migration 0184), and reads the law's
        # sections by name (elections, recognitions, vacancies), so this one is a citation for a person to read.
        made["counting_clauses"] = {name: data["different_clause"].strip()}
    return made


def clause_of(copy, number):
    """The approved copy's clause a printed number belongs to: "12.3" is clause 12.3, or the article 12 that holds it."""
    number = (number or "").strip()
    while copy is not None and number:
        rows = list(copy.clauses.filter(number=number, left_out_note="")[:2])
        if rows:
            return rows[0] if len(rows) == 1 else None
        shorter = re.sub(r"\s*(?:\.\w+|\([^()]*\))\.?$", "", number)
        if shorter == number:
            return None
        number = shorter
    return None


def _said_in(organisation, clause, body, right):
    """What a person has already said one clause's rules are: their check of it, or their answered facts of it.

    Only a person's word is given, and only where it is one word: two different answers about the same thing in
    one clause, or a clause the Board has corrected since, give nothing. Nothing is read from the clause here.
    """
    from core import voting_rules
    from core.founding import constitution_words
    from src.intevia.services import constitution_reader as reader

    checks = {line: row for (whose, line), row in voting_rules.checked(organisation).items()
              if whose == body and row.clause_id == clause.pk}
    answers = {"term": set(), "carried": set(), "base": set(), "take_part": set()}
    for fact in [] if clause.pk in right else [row for row in voting_rules.answered(organisation) if row.clause_id == clause.pk]:
        value = (fact.found if fact.confirmed else fact.entered).strip()
        if fact.key == "term" and constitution_words._TERM.search(value):
            length, unit = constitution_words._TERM.search(value).groups()
            answers["term"].add(int(reader._count(length) or 0) * (12 if unit.lower() == "year" else 1))
        elif fact.key == "majority" and not voting_rules._SPECIAL.search(f"{clause.heading} {fact.quote}"):
            whole = voting_rules._whole(fact, value)
            # The answer the person confirmed is what counts here, whether or not INTEVIA follows its whole sentence:
            # a difference is only said, and the whole clause stands beside it.
            setting = voting_rules._majority(whole)[0]
            base = voting_rules._base(whole)[0]
            if setting:
                answers["carried"].add((setting["threshold"], setting["numerator"], setting["denominator"]))
            if base:
                answers["base"].add(base)
        elif fact.key == "quorum":
            setting = voting_rules._quorum(value)[0]
            if setting:
                share = setting.get("share") or {}
                answers["take_part"].add((setting["quorum_form"], setting["quorum_value"],
                                          *(share.get(key) for key in voting_rules.SHARE_KEYS)))
    said = {key: next(iter(values)) for key, values in answers.items() if len(values) == 1 and next(iter(values))}
    if "carried" in checks:
        rule = checks["carried"].rule
        said.update(carried=(rule["threshold"], rule["numerator"], rule["denominator"]), base=rule["threshold_base"])
        if "abstention" in rule:
            said["abstain"] = rule["abstention"]
    if "take_part" in checks:
        rule = checks["take_part"].rule
        said["take_part"] = (rule["quorum_form"], rule["quorum_value"], *(rule.get(key) for key in voting_rules.SHARE_KEYS))
    return said


def _lower(sentence):
    return sentence[:1].lower() + sentence[1:].rstrip(".")


_SMALL = ("", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _term_words(number):
    if not number:
        return "no end to the term"
    count, one, many = (number // 12, "year", "years") if number % 12 == 0 else (number, "month", "months")
    return _count(_SMALL[count] if count < len(_SMALL) else count, one, many) if count != 1 else f"one {one}"


def _counted_by(data, follows):
    """The whole rule the election would be counted by, in main's own values: the form's, or the organisation's."""
    if not data.get("different"):
        return follows
    share = (None, None) if data["win"] == "MAJORITY" else SHARES[data["win"]][:2]
    return {"threshold": "MAJORITY" if data["win"] == "MAJORITY" else "FRACTION", "numerator": share[0], "denominator": share[1],
            "threshold_base": data["base"], "abstention": data["abstention"] == "yes", "quorum_form": data["quorum"],
            "quorum_value": data["quorum_value"] if data["quorum"] != "MAJORITY" else None}


def counting_differences(clause, said, counted, own):
    """Where the whole rule an election is counted by is not what a person has said its clause is.

    One comparison for an office with its own way of counting (``own``) and for one that follows the organisation's
    votes, by everything main counts by: the share, what it is counted from, who must take part, and abstaining
    (direction 206).
    """
    from core import voting_rules

    if not counted:
        return []
    keys = {"carried": ("threshold", "numerator", "denominator"), "base": ("threshold_base",),
            "take_part": ("quorum_form", "quorum_value", *voting_rules.SHARE_KEYS), "abstain": ("abstention",)}
    word = {"carried": lambda rule: _lower(voting_rules.carried_words(rule)),
            "base": lambda rule: BASES[rule["threshold_base"]],
            "take_part": lambda rule: _lower(voting_rules.take_part_words(rule)),
            "abstain": lambda rule: "a voter may abstain" if rule["abstention"] else "the ballot offers no abstention"}
    rule = {}
    for part, values in said.items():
        if part in keys:
            rule.update(zip(keys[part], values if isinstance(values, tuple) else (values,)))
    lines = []
    for part in voting_rules.rules_differ(rule, counted):
        says, put = word[part](rule), word[part](counted)
        put = f"You have put {put}." if own else f"This election would follow how your organisation votes: {put}."
        lines.append(f"Your clause {clause.number} says " + {
            "carried": says, "base": f"the vote is counted from {says}", "take_part": f"{says} must take part", "abstain": says}[part]
            + ". " + put)
    return lines


def beside(org, data, rows, follows=None):
    """For a check page: each cited clause's own words, and where an answer differs from what a person has said.

    ``rows`` are (office, clause number) pairs. Returns (clauses, differences). A difference is one plain
    sentence. ``follows`` is how an election with no counting of its own is counted, for each body
    (voting_rules_page.election_counts). No difference is ever a statement that the two agree: where INTEVIA cannot tell, it says nothing,
    and the clause's words are there to read (direction 196, addition B).
    """
    from core import models, voting_rules
    from core.founding import constitution_import

    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    _, right = voting_rules.review_marks(organisation) if copy else (None, {})
    counting = (data.get("different_clause") or "").strip() if data.get("different") else ""
    shown, differs = {}, []

    def show(number, what):
        clause = clause_of(copy, number)
        entry = shown.setdefault(clause.pk if clause else f"unknown {number}", {
            "number": clause.number if clause else number, "what": [],
            "words": voting_rules.corrected_words(clause, right.get(clause.pk)) if clause else ""})
        if what not in entry["what"]:
            entry["what"].append(what)
        return clause

    for office, number in rows:
        clause = show(number, f"The {office['label']}")
        cited = clause_of(copy, office["cited"])
        if cited is not None and (clause is None or cited.pk != clause.pk):
            show(office["cited"], f"The {office['label']}, as the office cites it")
        body = "BOARD" if office["body"] == "GOVERNANCE" else "MEMBERS"
        said = _said_in(organisation, clause, body, right) if clause else {}
        if said.get("term") and said["term"] != months(data):
            differs.append(f"Your clause {clause.number} says {_term_words(said['term'])}. "
                           f"You have put {_term_words(months(data))}.")
        if not counting:
            # The office follows how the organisation votes, and its own clause was said to be something else.
            differs += counting_differences(clause, said, _counted_by(data, (follows or {}).get(body)), own=False)
    if counting:
        clause = show(counting, "How the vote is counted")
        body = "BOARD" if all(office["body"] == "GOVERNANCE" for office, _ in rows) else "MEMBERS"
        said = _said_in(organisation, clause, body, right) if clause else {}
        differs += counting_differences(clause, said, _counted_by(data, None), own=True)
    return list(shown.values()), list(dict.fromkeys(differs))


def shown_mark(context):
    """A mark of what the check page showed: the clauses, each difference, the rule, and the counting it follows.

    It is made every time, with a difference or without one, so a press sends only what was read (direction 213).
    """
    counted = [(line["label"], line["words"]) for line in context["follows_lines"]]
    clauses = [(clause["number"], clause["what"], clause["words"]) for clause in context["beside"]]
    return sha256(repr((context["differs"], context["recorded"], context["lines"], clauses, counted)).encode()).hexdigest()[:24]


def topic_words(lines, differs):
    """The Topic the Board reads: each difference first, as the check page showed it, then the rule.

    The page speaks to the person who filled it in; the Topic speaks to the Board: "This proposal says three years."
    """
    return "\n\n".join([*(line.replace(" You have put ", " This proposal says ") for line in differs), *lines])


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


def words(data, office):
    """The rule as sentences, in the order a trustee would read a clause."""
    if data.get("different"):
        share = "more than half" if data["win"] == "MAJORITY" else "at least " + SHARES[data["win"]][2]
        quorum = {"MAJORITY": "More than half of those who may vote must take part.",
                  "ABSOLUTE": f"At least {data['quorum_value']} people must take part.",
                  "PERCENT": f"At least {data['quorum_value']}% of those who may vote must take part."}[data["quorum"]]
        counted = [f"Clause {data['different_clause'].strip()} gives this office its own way of counting.",
                   f"The winner needs {share} of {BASES[data['base']]}.",
                   "A voter may abstain." if data["abstention"] == "yes" else "The ballot offers no abstention.",
                   "If the leading candidates tie, nobody is elected.", quorum]
    else:
        counted = [FOLLOWS, "If the leading candidates tie, nobody is elected."]
    length, notice = months(data), data["notice_days"]
    if length and length % 12 == 0:
        term = f"A term lasts {_count(length // 12, 'year', 'years')}, from the day the result is declared."
    elif length:
        term = f"A term lasts {_count(length, 'month', 'months')}, from the day the result is declared."
    else:
        term = "Your constitution sets no end to the term."
    return [
        f"{office['who']} elects the {office['label']}.",
        office["nomination"],
        SECOND_ASKED if data.get("second") == "yes" else "A nomination needs no second.",
        f"Nominations stay open {_count(data.get('nomination_days') or NOMINATION_DAYS, 'day', 'days')}, unless they are closed sooner.",
        *counted,
        term,
        (f"An election needs {_count(notice, 'day', 'days')} of notice. Voting opens that long after the election is called."
         if notice else "Your constitution asks for no notice of an election."),
        f"If the office falls empty, {VACANCIES[data['vacancy']]}.",
        HELD_BEFORE,
    ]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def rule(request, org):
    try:
        directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
        board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
        from core import outside_meeting, policy_add
        if board is None or policy_add.asking_place(request.user, org) is None:
            raise discussion.DiscussionUnavailable()
        known = [office_facts(row) for row in offices(org)]
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=request.method == "POST")
    laws = reverse("organisation_laws", args=(org,))
    context = {"organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
               "laws": laws, "action": reverse("election_rule", args=(org,)), "offices": known,
               "key": request.POST.get("key") or uuid4()}
    context["meeting_only"] = outside_meeting.MEETING_ONLY if outside_meeting.meeting_only(org) else ""
    if not known:
        # The starting values go with the person to the offices page and come back with them (owed row C1-1753).
        from core import board_offices
        kept = board_offices.carried(request.GET)
        context["offices_url"] = reverse("board_offices", args=(org,)) + ("?" + urlencode(kept) if kept else "")
        return render(request, "core/election_rule.html", context, status=409)
    posting = request.method == "POST"
    if posting:
        form = ElectionRuleForm(request.POST, known=known)
    else:
        # Counting is no longer started from the clause: the organisation's own rules hold it (direction 141).
        names = [name for name in ElectionRuleForm.base_fields if name in request.GET and name not in DIFFERENT]
        form = ElectionRuleForm(initial={name: request.GET[name] for name in names}, known=known,
                                sources={name: request.GET[name + "_from"][:20] for name in names
                                         if request.GET.get(name + "_from")})
    context["form"] = form
    from core import voting_rules_page
    context["voting_lines"], context["voting_url"] = voting_rules_page.for_election(request.user, org, board["circle_uuid"])
    if posting and request.POST.get("do") in ("check", "vote") and form.is_valid():
        office = next(row for row in known if row["code"] == form.cleaned_data["office"])
        wording = bylaw(form.cleaned_data, office)
        context.update(checking=True, office=office, lines=words(form.cleaned_data, office),
                       clause=form.cleaned_data["clause"], title=wording["title"],
                       recorded=json.dumps(wording, ensure_ascii=False, sort_keys=True))
        beside_it, differs = beside(org, form.cleaned_data, [(office, form.cleaned_data["clause"])],
                                    voting_rules_page.election_counts(request.user, org, board["circle_uuid"]))
        context.update(beside=beside_it, differs=differs,
                       follows_lines=[] if form.cleaned_data.get("different") else context["voting_lines"] or [])
        context["shown"] = shown_mark(context)
        place = policy_add.standing(request.user, org)
        can_send = bool(place and place["open"] and not context["meeting_only"])
        context.update(can_send=can_send, no_vote=context["meeting_only"] or ("" if can_send else COORDINATOR_ONLY))
        if request.POST.get("do") == "vote" and request.POST.get("shown") != context["shown"]:
            context["problem"] = LOOK_AGAIN if differs else CHANGED_SINCE
            return render(request, "core/election_rule.html", context, status=409)
        if request.POST.get("do") == "vote" and can_send:
            try:
                key = UUID(request.POST.get("key", ""))
                from core import board_offices
                with transaction.atomic():
                    discussion._actor(request.user)
                    discussion._lock_registered_organism("default", org)
                    # Both rule pages share the same turn. A group may have put this office before the Board
                    # while this individual check was open, or another individual check may have done so.
                    pending = next((law for law in first_laws.proposed(org) if law["at_vote"]
                                    and board_offices._names_office(law["content"], office["code"])), None)
                    if pending:
                        if (pending["reference"] != first_laws.reference("BYLAW", key)
                                or pending["content"] != context["recorded"]):
                            context["problem"] = CHANGED_SINCE
                            context["can_send"] = False
                            return render(request, "core/election_rule.html", context, status=409)
                        thread = pending["vote"]["thread"]
                    else:
                        thread = first_laws.send(
                            credential=request.user, organism_uuid=org, circle_uuid=board["circle_uuid"],
                            category_uuid=policy_add.asking_place(request.user, org)[1], key=key, law_class="BYLAW",
                            content=context["recorded"], heading=("Adopt: " + wording["title"])[:90],
                            markdown=topic_words(context["lines"], differs))
            except (ValueError, TypeError, IntegrityError, DatabaseError, library_policy.PolicyRefused,
                    discussion.DiscussionRefused, discussion.DiscussionUnavailable) as refused:
                log.warning("Election rule not sent. %s", type(refused).__name__)
                context["problem"] = NOT_SENT
                return render(request, "core/election_rule.html", context, status=409)
            response = HttpResponseRedirect(reverse("discussion_topic", args=(org, board["circle_uuid"], thread)) + "#vote")
            response.status_code = 303
            return response
    return render(request, "core/election_rule.html", context, status=400 if posting and form.errors else 200)
