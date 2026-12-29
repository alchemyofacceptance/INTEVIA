"""Election rules for your Board's offices: one page, one check, and one vote of the Board.

Every office with no election rule in force is listed. The answers are asked once and apply to each
office ticked. One Bylaw carries an entry for each office, which is main's own way of holding several
election rules in one law (its "elections" section is read entry by entry). An office that alone cites its
clause is filed under that clause's name. Offices one clause creates together are each filed under the
clause and the office, "14 · CHAIR", which main's citation test admits (migration 0184).
"""
import json
import logging
from uuid import UUID, uuid4

from django import forms as django_forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import board_offices, election_rule
from core import discussion_forms as forms
from core.cache import personal_response
from src.intevia.services import discussion, first_laws, library_policy, member_navigation

log = logging.getLogger(__name__)

TITLE = "Election of the Board's officers"
NONE_CHOSEN = "Tick at least one office."
APPLIES = "These answers apply to every office you tick."
ASKED = set(election_rule.ElectionRuleForm.base_fields) - {"clause", "office"} - set(election_rule.DIFFERENT)


def _listed(labels):
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


class ElectionRulesForm(election_rule.ElectionRuleForm):
    def __init__(self, *args, waiting=(), **kwargs):
        super().__init__(*args, known=waiting, **kwargs)
        del self.fields["clause"], self.fields["office"]
        self.waiting = list(waiting)
        self.fields["offices"] = django_forms.MultipleChoiceField(
            label="Which offices does this rule cover?", widget=django_forms.CheckboxSelectMultiple,
            choices=[(row["code"], f"{row['label']}, created by clause {row['cited']}") for row in waiting],
            initial=[row["code"] for row in waiting], error_messages={"required": NONE_CHOSEN}, help_text=APPLIES)
        self.order_fields(["offices"])

    def clean(self):
        data = super().clean()
        # disc_law_question orders the office codes with COLLATE "C", regardless of the site's locale.
        chosen = [row for row in self.waiting if row["code"] in (data.get("offices") or ())]
        data["chosen"] = sorted(chosen, key=lambda row: row["code"])
        return data


def entry_name(row, chosen):
    # The clause alone where one office cites it; the clause and the office where several do.
    shared = sum(1 for other in chosen if other["cited"] == row["cited"]) > 1
    return f"{row['cited']} · {row['code']}" if shared else row["cited"]


def bylaw(data):
    # One Bylaw, an entry for each office under the name it cites. One office gives the single form's own Bylaw.
    chosen = data["chosen"]
    parts = [election_rule.bylaw(data | {"clause": row["cited"]}, row, name=entry_name(row, chosen)) for row in chosen]
    if len(parts) == 1:
        return parts[0]
    joined = {"title": TITLE, "clause": ", ".join(dict.fromkeys(part["clause"] for part in parts))}
    for section in ("elections", "recognitions", "vacancies", "counting_clauses"):
        entries = {name: entry for part in parts for name, entry in part.get(section, {}).items()}
        if entries:
            joined[section] = entries
    return joined


def words(data):
    # The single rule's sentences, said once for every office covered.
    chosen = data["chosen"]
    lines = election_rule.words(data, chosen[0])
    if len(chosen) > 1:
        lines[0] = f"The Board elects each of these offices: {_listed([row['label'] for row in chosen])}."
        lines.insert(1, "Your constitution creates " + _listed(
            [f"the {row['label']} in clause {row['cited']}" for row in chosen]) + ".")
        if len({row["nomination"] for row in chosen}) > 1:
            # Each office keeps its own way in. The first office's was said for all of them (direction 347).
            lines[2:3] = [f"For the {row['label']}: {row['nomination']}" for row in chosen]
    return lines


def start(waiting, copy, read, kept):
    # A starting value is offered only where every waiting office's clause gives the same one.
    each = [board_offices.rule_values(row, copy, read) for row in waiting]
    initial, sources = {}, {}
    for name in ASKED:
        given = {values.get(name) for values in each}
        if len(given) == 1 and None not in given:
            initial[name] = given.pop()
            origin = {values.get(name + "_from") for values in each}
            if len(origin) == 1 and None not in origin:
                sources[name] = origin.pop()
    for name in ASKED:
        if name in kept:
            initial[name] = kept[name]
            sources.pop(name, None)
            if kept.get(name + "_from"):
                sources[name] = kept[name + "_from"][:20]
    return initial, sources


def waiting_offices(credential, org):
    # The offices that still need a rule: none in force, and none before the Board now.
    copy, read = board_offices.said(org)
    proposed = first_laws.proposed(org)
    rows = []
    for row in election_rule.offices(org):
        facts = election_rule.office_facts(row)
        needs = board_offices.step(credential, org, row, proposed, "")
        if needs and needs.get("label") == board_offices.STATE_RULE and facts["body"] == "GOVERNANCE" and facts["cited"]:
            rows.append(facts | {"cited": facts["cited"]})
    return rows, copy, read


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def rules(request, org):
    posting = request.method == "POST"
    try:
        directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
        board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
        from core import outside_meeting, policy_add
        if board is None or policy_add.asking_place(request.user, org) is None:
            raise discussion.DiscussionUnavailable()
        with transaction.atomic():
            waiting, copy, read = waiting_offices(request.user, org)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return forms._unavailable(request, org, refused_submission=posting)
    offices_url = reverse("board_offices", args=(org,))
    context = {"organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
               "offices_url": offices_url, "action": reverse("election_rules", args=(org,)), "waiting": waiting,
               "key": request.POST.get("key") or uuid4()}
    context["meeting_only"] = outside_meeting.MEETING_ONLY if outside_meeting.meeting_only(org) else ""
    if not waiting:
        return render(request, "core/election_rules.html", context, status=409 if posting else 200)
    if posting:
        form = ElectionRulesForm(request.POST, waiting=waiting)
    else:
        initial, sources = start(waiting, copy, read, board_offices.carried(request.GET))
        form = ElectionRulesForm(initial=initial, waiting=waiting, sources=sources)
    context["form"] = form
    from core import corrected_clauses
    corrected = corrected_clauses.read(org)
    context["corrected_offices"] = [dict(found, label=row["label"]) for row in waiting
                                    for found in [corrected_clauses.note(corrected, row["cited"])] if found]
    from core import voting_rules_page
    context["voting_lines"], context["voting_url"] = voting_rules_page.for_election(request.user, org, board["circle_uuid"])
    if posting and request.POST.get("do") in ("check", "vote") and form.is_valid():
        data = form.cleaned_data
        wording = bylaw(data)
        context.update(checking=True, lines=words(data), title=wording["title"], covered=data["chosen"],
                       recorded=json.dumps(wording, ensure_ascii=False, sort_keys=True))
        beside_it, differs = election_rule.beside(org, data, [(row, row["cited"]) for row in data["chosen"]],
                                                  voting_rules_page.election_counts(request.user, org, board["circle_uuid"]))
        context.update(beside=beside_it, differs=differs,
                       follows_lines=[] if data.get("different") else context["voting_lines"] or [])
        context["shown"] = election_rule.shown_mark(context)
        place = policy_add.standing(request.user, org)
        can_send = bool(place and place["open"] and not context["meeting_only"])
        context.update(can_send=can_send, no_vote=context["meeting_only"] or ("" if can_send else election_rule.COORDINATOR_ONLY))
        if request.POST.get("do") == "vote" and request.POST.get("shown") != context["shown"]:
            context["problem"] = election_rule.LOOK_AGAIN if differs else election_rule.CHANGED_SINCE
            return render(request, "core/election_rules.html", context, status=409)
        if request.POST.get("do") == "vote" and can_send:
            try:
                key = UUID(request.POST.get("key", ""))
                with transaction.atomic():
                    # The check page may have waited beside another Coordinator's press.
                    # Re-read the selected waiting offices under the same turn as the send.
                    discussion._actor(request.user)
                    discussion._lock_registered_organism("default", org)
                    fresh, _, _ = waiting_offices(request.user, org)
                    now = {row["code"]: row for row in fresh}
                    if any(now.get(row["code"]) != row for row in data["chosen"]):
                        # Another press of this same page may have sent these very words. Then the person goes to that vote.
                        mine = next((law for law in first_laws.proposed(org, first_laws.reference("BYLAW", key))
                                     if law["at_vote"] and law["content"] == context["recorded"]), None)
                        if mine is None:
                            context["problem"] = election_rule.CHANGED_SINCE
                            context["can_send"] = False
                            return render(request, "core/election_rules.html", context, status=409)
                        thread = mine["vote"]["thread"]
                    else:
                        asking = policy_add.asking_place(request.user, org)
                        if not asking or asking[0] != board["circle_uuid"]:
                            raise discussion.DiscussionUnavailable()
                        thread = first_laws.send(
                            credential=request.user, organism_uuid=org, circle_uuid=board["circle_uuid"],
                            category_uuid=asking[1], key=key,
                            law_class="BYLAW", content=context["recorded"], heading=("Adopt: " + wording["title"])[:90],
                            markdown=election_rule.topic_words(context["lines"], differs))
            except (ValueError, TypeError, IntegrityError, DatabaseError, library_policy.PolicyRefused,
                    discussion.DiscussionRefused, discussion.DiscussionUnavailable) as refused:
                log.warning("Election rules not sent. %s", type(refused).__name__)
                context["problem"] = election_rule.NOT_SENT
                return render(request, "core/election_rules.html", context, status=409)
            response = HttpResponseRedirect(reverse("discussion_topic", args=(org, board["circle_uuid"], thread)) + "#vote")
            response.status_code = 303
            return response
    return render(request, "core/election_rules.html", context, status=400 if posting and form.errors else 200)
