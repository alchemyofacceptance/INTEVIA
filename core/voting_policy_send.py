# The Board's voting Policy is sent to the Board from the check of its draft (direction 830). One press keeps the text, puts it on
# the record and asks the Board, in one transaction. What stops a send is said on the page before the press, with the way on.
import json
import logging
from hashlib import sha256
from uuid import uuid5

from django.contrib import messages
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse

from core import first_business, policy_add, voting_policy_advice
from src.intevia.services import bundled_ballots, cq, discussion, first_laws, library_policy, policy_proposals, policy_work, voting_policy
from src.intevia.services.organism_command_support import _lock_registered_organism

log = logging.getLogger(__name__)
NOT_SENT = "INTEVIA could not send this just now. Nothing was sent. Please try again."
MOVED_ON = "Something changed after you opened this page. Nothing was sent. Read the page as it is now."
SENT = "Sent to the Board. No rule has changed yet."
ASK_SUPPORT = "Ask Support to help with this."
# What the Policy's own words say of rules that this draft does not choose (migration 0560).
FIXED = (("preparation_days", 3, "Preparation"), ("clarity_days", 7, "Clarity"))


class Refused(Exception):
    pass


def _stop(*lines, url=None, label=None):
    return {"lines": list(lines), "url": url, "label": label}


def beside(today, step=None):
    # The rule in force beside each choice, as a draft keeps it when a step is saved.
    from core.voting_policy_pages import CORE, STEP_OF, words
    return {rule: {"words": words(rule, today.values), "clause": (today.clauses.get(rule) or {}).get("number", "")}
            for rule in CORE if step in (None, STEP_OF[rule])}


def _moved(org, today, draft):
    # A rule that changed since its step was saved, where the draft does not already say the same.
    from core.voting_policy_pages import LABELS, STEP_OF, TITLES, words
    found, now = [], beside(today)
    for rule, before in draft.began_with.items():
        if before != now.get(rule) and words(rule, draft.policy_values) != now[rule]["words"]:
            step = STEP_OF[rule]
            at = voting_policy.STEPS.index(step) + 1
            found.append(_stop(
                "A rule has changed since you saved this draft.",
                f"{LABELS[rule]}: {now[rule]['words'] or 'Your constitution’s own rule'}. It was: {before['words'] or 'none'}.",
                f"Look at Step {at} again and save it.",
                url=reverse("voting_policy_step", args=[org, step]) + "#" + rule, label=f"Step {at} · {TITLES[step]}"))
    if draft.policy_values.get("constitution", []) != today.constitution:
        found.append(_stop("Your constitution’s words on the Board’s votes have changed since you saved this draft.", "Look at Step 3 again and save it.",
                           url=reverse("voting_policy_step", args=[org, "count"]), label="Step 3 · The count"))
    return found


class Plan:
    """What a press would do now: what stops it, by which road it goes, and what the person is told before it."""

    def __init__(self, request, org, organisation, today, draft, text, values):
        self.org, self.organisation, self.today, self.draft, self.text, self.values = org, organisation, today, draft, text, values
        self.user = request.user
        self.asked = voting_policy.asked(organisation)
        self.tries = sum(1 for one in self.asked if one["ended"])
        self.law = voting_policy.law_now(organisation)
        self.seat = policy_add.board_place(request.user, org)
        self.stops = self._stops(request)
        # A first version that the Board did not adopt is put to it again as the same law, where the words are the same.
        self.again = None if self.law or not text else next(
            (row for row in first_laws.proposed(org) if row["content"] == text and row["lost"]), None)
        self.authors = self._authors(request) if self.law else []
        self.last = next((one for one in reversed(self.asked) if one["ended"] and not one["ended"]["carried"] and self._words(one) == text), None)
        self.basis = sha256(json.dumps([text, today.values, today.part, self.tries, str((self.law or {}).get("version")), [row["id"] for row in self.authors],
                                        bool(self.seat)], sort_keys=True).encode()).hexdigest()

    def _words(self, one):
        from core import models
        return models.VotingPolicyText.objects.values_list("text", flat=True).get(text_uuid=one["text"])

    def _authors(self, request):
        carried = discussion._rows("SELECT author_ids FROM public.core_libpolicyversion WHERE version_id=%s", [self.law["version"]])[0]["author_ids"]
        me = request.intevia_identity.pk
        return policy_work.contributor_rows(sorted({*carried, me}), carried, me)

    def _stops(self, request):
        from core.voting_policy_pages import CANNOT
        org, today, found = self.org, self.today, []
        if not self.text:
            found.append(_stop(CANNOT, ASK_SUPPORT))
        for key, said, label in FIXED:
            if today.settings.get(key) != said and not (key == "clarity_days" and self.values["clarity"] == "off"):
                found.append(_stop(f"In your organisation {label} lasts up to {today.settings.get(key)} days.",
                                   f"The words of this Policy say {said} days, and INTEVIA cannot write another number yet.", ASK_SUPPORT))
        if today.settings.get("coordinator_initiation"):
            found.append(_stop("In your organisation the Board’s Coordinator can also put a Suggestion forward.",
                               "The words of this Policy say that only its author can, and INTEVIA cannot write another rule yet.", ASK_SUPPORT))
        place = policy_add.standing(request.user, org)
        circle = discussion._rows("""SELECT c.circle_uuid AS circle, public.c500_recovery_state(lo.id) AS state FROM public.core_circle c
            JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id WHERE lo.organism_id=%s AND c.kind='GOVERNANCE'""", [org])[0]
        board = {"url": reverse("circle_page", args=[org, circle["circle"]]), "label": "Go to your Board"}
        if circle["state"] is None or circle["state"] in ("ENDED", "PAUSED"):
            found.append(_stop("This organisation is restoring its Coordinator." if circle["state"] == "PAUSED" else "This organisation has closed.",
                               "The Board cannot be asked now. Your draft is kept."))
            return found
        if not (place and place["open"]):
            found.append(_stop("Your Board is not open, so it cannot decide.", "Open your Board first. Your draft is kept.", **board))
            return found
        if not today.on:
            found.append(_stop("Voting is not switched on for your organisation.", "Switch it on first. Your draft is kept.",
                               url=reverse("voting_rules", args=[org]), label="How your organisation votes"))
            return found
        if today.size < 3:
            found.append(_stop(f"Your Board has {voting_policy_advice.number(today.size)} trustee{'' if today.size == 1 else 's'} in office.",
                               "It needs at least three to decide. Your draft is kept.", **board))
        live = next((one for one in reversed(self.asked) if not one["ended"]), None)
        if live:
            found.append(_stop("This draft is with the Board." if self._words(live) == self.text else "The Board is already deciding on a voting Policy.",
                               "Its vote must end before the Board can be asked again.",
                               url=reverse("discussion_topic", args=[org, live["circle"], live["thread"]]) + "#vote", label="Go to the Board’s vote"))
            return found
        held = first_business.standing(self.organisation)
        if held:
            way = first_business.link(org)
            found.append(_stop(first_business.HELD, "Your draft is kept.", url=way and way[0], label=way and way[1]))
        if today.adopted and today.adopted["state"] == "IN_FORCE" and self.law and self.text and self.text == self._in_force():
            found.append(_stop("Your Board has adopted these words already, and its votes follow them.", "To change a rule, open its step.",
                               url=reverse("voting_policy", args=[org]), label="Open the three steps"))
            return found
        found += _moved(org, today, self.draft)
        if self.law and not policy_proposals.current_basis(self.organisation.pk, self.law):
            found.append(_stop("Another version of this Policy is being prepared in the Library.", "The Board can have one next version at a time.", ASK_SUPPORT))
        if self.law and not self.seat:
            found.append(_stop("Your Board already has a voting Policy, and only a trustee can put its next version to the Board.",
                               "You have no seat on the Board.", "An Organisation Coordinator who is a trustee can open this draft and send it. Your draft is kept.", **board))
        elif not self.seat and not policy_add.asking_place(request.user, org):
            found.append(_stop("You cannot put a Suggestion to your Board now.", ASK_SUPPORT))
        return found

    def _in_force(self):
        return discussion._rows("SELECT content FROM public.core_libraryresourceversion WHERE id=%s", [self.law["version"]])[0]["content"]


def lost_words(ended):
    # How the last vote on these same words ended.
    from core.board_confirmation import _day, _stamp
    day = _day(_stamp(ended["at"]))
    if ended["how"] in ("WITHDRAW", "CLOSE"):
        return f"These words were put to the Board and {'withdrawn' if ended['how'] == 'WITHDRAW' else 'closed without a vote'} on {day}."
    return f"The Board did not adopt these words on {day}."


def _threads(key):
    # The Topic that a press with this key made, by either road.
    return uuid5(key, "thread"), uuid5(key, "policy-topic")


def _put(plan, key, rows):
    # The text is kept, and the same letters are put to the Board. The database finds the Policy by its words.
    changed, advice = rows
    row = voting_policy.write(plan.organisation, plan.values | ({"constitution": plan.today.constitution} if plan.today.constitution else {}),
                              advice=advice, compared_with={"size": plan.today.size, "changes": changed})
    if row.text != plan.text:
        raise Refused()
    scope = {"credential": plan.user, "organism_uuid": plan.org}
    if plan.law:
        place = scope | {"circle_uuid": plan.seat[0]}
        made = first_laws.title(row.text)
        thread = policy_proposals.start_revision(
            title=f"Adopt: {made}", **place, binding=plan.law["binding"], head=plan.law["version"], text_basis=plan.law["version"], origin_kind="POLICY",
            request_uuid=key, wording=row.text, author_ids=[one["id"] for one in plan.authors], affirm=True)
        _, board = policy_proposals._admit(plan.user, plan.org, plan.seat[0], thread, None)
        opening = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [thread])[0]["version_uuid"]
        cq.put_forward(**place, thread_uuid=thread, version_uuid=opening, request_uuid=uuid5(key, "vote"), attachment=bundled_ballots.mandate(board, thread))
        return plan.seat[0], thread
    circle, category = plan.seat or policy_add.asking_place(plan.user, plan.org)
    if plan.again:
        reference, line = plan.again["reference"], f"{plan.again['label']} {first_laws.AGAIN}"
    else:
        version = first_laws.draft(**scope, key=key, law_class="POLICY", family="GOVERNANCE", content=row.text)
        first_laws.publish(**scope, key=key, version=version)
        reference, line = version.resource.resource_id, None
    made = first_laws.question(plan.org, reference)
    return circle, first_laws.put(**scope, circle_uuid=circle, category_uuid=category, key=key, reference=reference, law_class="POLICY", content=row.text,
                                  heading=made["title"], markdown=line or made["words"])


def _went(org, circle, thread):
    response = HttpResponseRedirect(reverse("discussion_topic", args=[org, circle, thread]))
    response.status_code = 303
    return response


def press(request, org, prepare):
    """One press. It returns where the vote is, or why nothing was sent. ``prepare`` reads the page again under the lock."""
    def count(name):
        held = request.POST.get(name, "")
        return int(held) if held.isascii() and held.isdigit() and len(held) < 10 else -1
    try:
        with transaction.atomic():
            # The person first and then the organisation, as every Board ask does. Two presses take turns here.
            discussion._actor(request.user)
            _lock_registered_organism("default", org)
            plan, rows = prepare()
            if plan is None:
                return None, MOVED_ON
            # The same key for every press of one page, whoever presses: the draft, its count of saves, and the votes that ended.
            key = uuid5(plan.draft.send_key, f"{count('seen')}:{count('tries')}")
            there = next((one for one in plan.asked if one["thread"] in _threads(key)), None)
            if there:
                return _went(org, there["circle"], there["thread"]), ""
            if plan.stops or request.POST.get("basis") != plan.basis or count("seen") != plan.draft.saves or count("tries") != plan.tries:
                return None, MOVED_ON
            circle, thread = _put(plan, key, rows)
    except (Refused, IntegrityError, DatabaseError, discussion.DiscussionRefused, discussion.DiscussionUnavailable, library_policy.PolicyRefused,
            policy_proposals.ProposalRefused, voting_policy.PolicyRefused) as refused:
        log.warning("The voting Policy was not sent. %s %s", type(refused).__name__, getattr(refused, "code", ""))
        return None, NOT_SENT
    messages.success(request, SENT)
    return _went(org, circle, thread), ""
