# What the Board sees of a proposed voting Policy, and what it decided (direction 830, box 2). The change comes first, then the
# advice, then the whole text by a link. Everything is read from the text that was kept when the draft was sent.
import logging
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core import board_seats, models, policy_add
from core.board_confirmation import _day, _stamp
from core.cache import personal_response
from core.voting_policy_advice import number
from src.intevia.services import cq, cq_reads, discussion, discussion_posts, member_navigation, settled_policy, voting_policy

log = logging.getLogger(__name__)
LIVE = ("PREPARATION", "PREPARATION_DUE", "CLARITY", "CLARITY_GATE", "RESPONSE_DUE", "VOTING", "VOTES_CAST")
NAME = "Board Policy"
NOT_SHOWN = "The words that the Board voted on are not shown to you."
NOT_VOTED_ON = "The proposed words are not shown to you."  # While the Board decides, and where it never voted.


def _low(words):
    return words[:1].lower() + words[1:] if words[:7] != "INTEVIA" else words


def sentences(changes, mood):
    # Each change in a sentence of its own. ``mood`` is "would", "now" or "still", and "was" or "stayed"
    # once the Board has adopted a later voting Policy.
    said = []
    for row in changes:
        new, old, label = row["new"], row["old"], row["label"].rstrip("?")
        if row["rule"] == "days":
            said.append({"would": f"Board votes in Discussion would last up to {new} instead of {old.split()[0]}.",
                         "now": f"Board votes in Discussion now last up to {new} instead of {old.split()[0]}.",
                         "was": f"Board votes in Discussion then lasted up to {new} instead of {old.split()[0]}.",
                         "stayed": f"Board votes in Discussion still lasted up to {old}.",
                         "still": f"Board votes in Discussion still last up to {old}."}[mood])
        elif mood in ("still", "stayed"):
            said.append(f"{label}: still {_low(old)}.")
        else:
            said.append(f"{label}: {_low(new)}, instead of {_low(old)}.")
    return said


def _ask(organisation, thread):
    return next((one for one in voting_policy.asked(organisation) if str(one["thread"]) == str(thread)), None)


def _law_of(organisation, one, text):
    # The law that this vote put in force, if it did: its page, its version, and whether it is in force now.
    rows = discussion._rows("""
        SELECT b.binding_uuid AS binding, v.version_number AS number, b.in_force_from AS since,
               public.l_visible_window(b,public.intevia_clock_statement(),public.intevia_clock_statement()) AS visible
          FROM public.core_organismlawbinding b JOIN public.core_libraryresourceversion v ON v.id=b.version_id
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id JOIN public.core_cqact i ON i.act_uuid=e.event_uuid
         WHERE b.organism_id=%s AND i.thread_uuid=%s AND v.content=%s LIMIT 1""", [organisation.pk, one["thread"], text.text])
    return rows[0] if rows else None


def _number(one, law):
    # A first version is version 1. A later one is the next of the law that it revises.
    if law:
        return law["number"]
    rows = discussion._rows("""SELECT v.version_number+1 AS number FROM public.core_policyproposalstart s
        JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id JOIN public.core_libraryresourceversion v ON v.id=h.text_basis_id
        WHERE s.thread_uuid=%s""", [one["thread"]])
    return rows[0]["number"] if rows else 1


def _count(changes):
    return {0: "No change of a rule", 1: "One proposed change"}.get(len(changes), f"{number(len(changes)).capitalize()} proposed changes")


def _state(one, law):
    if law:
        return f"In force since {_day(law['since'])}." if law["visible"] else f"No longer in force. The Board adopted it on {_day(law['since'])}."
    ended = one["ended"]
    if not ended:
        return "Proposed. Not in force."
    day = _day(_stamp(ended["at"]))
    if ended["how"] in ("WITHDRAW", "CLOSE"):
        return f"{'Withdrawn' if ended['how'] == 'WITHDRAW' else 'Closed without a vote'} on {day}. Not in force."
    return f"Carried on {day}, but not in force." if ended["carried"] else f"Not adopted on {day}."


def read(org, thread):
    """A Topic's voting Policy: what was asked, the kept text, and the law it became. None for every other Topic."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    one = _ask(organisation, thread) if organisation else None
    if one is None:
        return None
    text = models.VotingPolicyText.objects.get(text_uuid=one["text"])
    law = _law_of(organisation, one, text)
    changes = text.compared_with.get("changes", [])
    changed = {row["rule"] for row in changes}
    # The advice on the changes first. Advice on a rule that stays is given too: the Board adopts the whole Policy.
    advice = sorted(text.advice, key=lambda row: row["rule"] not in changed)
    return {"organisation": organisation, "ask": one, "text": text, "law": law, "changes": changes, "advice": advice, "number": _number(one, law),
            "state": _state(one, law), "counts": bool(law) and _counts(organisation, law)}


def _counts(organisation, law):
    # Whether the Board's votes do follow it. A law whose words INTEVIA no longer writes is on the record and counts for nothing.
    now = voting_policy.adopted(organisation)
    return not law["visible"] or bool(now and now["state"] == "IN_FORCE" and str(now["binding"]) == str(law["binding"]))


def _later(found):
    # Whether the Board adopted another voting Policy after this vote. What this vote left is then no longer what holds.
    if found["law"]:
        return not found["law"]["visible"]
    now = found["ask"]["ended"] and voting_policy.adopted(found["organisation"])
    return bool(now) and _stamp(now["adopted_at"]) > _stamp(found["ask"]["ended"]["at"])


def _then(found):
    # A page of a vote is read long after it. So it says which day it speaks of, and where the rules of today stand.
    return f"So it was when this Suggestion ended, on {_day(_stamp(found['ask']['ended']['at']))}. “How your organisation votes” shows the rules of today."


def on_topic(request, org, circle, thread, context):
    """Lay the change, the advice and the sender's own part over the Topic's page, where the Topic asks for a voting Policy."""
    found = read(org, thread)
    if found is None:
        return
    # A sender without a seat has no vote card, so the stage is read here.
    held = discussion._rows("SELECT phase FROM public.cq_phases WHERE thread_uuid=%s", [thread])
    phase = held[0]["phase"] if held else None
    mine = found["organisation"] and discussion._rows("""SELECT 1 FROM public.core_cqact a JOIN public.core_identity i ON i.id=a.actor_id
        WHERE a.thread_uuid=%s AND a.operation='INITIATE' AND i.credential_id=%s LIMIT 1""", [thread, request.user.pk])
    live = not found["ask"]["ended"]
    seated = bool(mine) and policy_add.board_place(request.user, org) is not None
    later = not live and _later(found)
    lines = sentences(found["changes"], "would" if live else ("was" if later else "now") if found["counts"] else "stayed" if later else "still")
    hidden = not _may_read(request, org, circle, thread, found)
    if hidden:
        # The words of a later version stay with those who may read its vote, and after a lost vote what was voted on.
        voted = not live and found["ask"]["ended"]["how"] not in ("WITHDRAW", "CLOSE")
        lines, found["advice"] = [NOT_SHOWN if voted else NOT_VOTED_ON], []
    context["voting_policy"] = {
        "heading": ("A proposed next version" if hidden else _count(found["changes"])) if live else "What took effect" if found["counts"] else
                   "What stayed in force" if later else "What stays in force", "then": "" if live else _then(found),
        "lines": lines or (["This Policy makes today’s rules the Board’s own. No rule changes."] if live else
                           ["The rules are now the Board’s own. No rule changed."] if found["counts"] else ["No rule changed."]),
        "advice": found["advice"], "whole_advice": live and phase != "VOTING", "live": live, "state": found["state"], "number": found["number"],
        "text_url": "" if hidden else reverse("voting_policy_text", args=[org, thread]), "rules_url": reverse("voting_rules", args=[org]),
        "sent": bool(mine) and live and phase == "PREPARATION", "sent_at": _stamp(found["ask"]["at"]), "seated": seated,
        "withdraw_url": reverse("voting_policy_withdraw", args=[org, circle, thread]) if seated and phase == "PREPARATION" else "",
        "phase": phase, "has_vote": bool(context.get("vote")), "own_rules": phase == "VOTING" and bool(found["changes"])}
    if context.get("vote") and phase != "PREPARATION":
        # Nobody edits these words, and in Clarity the card has then nothing else to say of them.
        context["vote"]["editable_wording"] = False
    # Its words are changed through the draft alone, so no other words are offered here.
    context.pop("instrument", None)
    context.pop("alternative_url", None)
    for post in context["posts"]:
        if post.get("result_url"):
            post["voting_policy"] = context["voting_policy"]


def on_result(request, org, circle, thread, context):
    """The result's own first words: adopted, not adopted, or carried with nothing put in force. The last never reads as the first."""
    found = read(org, thread)
    if found is None:
        return
    law, ended, later = found["law"], found["ask"]["ended"] or {}, _later(found)
    drafts = board_seats._coordinator(found["organisation"], getattr(request, "intevia_identity", None))
    said = {"number": found["number"], "advice": found["advice"], "text_url": reverse("voting_policy_text", args=[org, thread]),
            "rules_url": reverse("voting_rules", args=[org]), "law_url": None, "drafts": drafts}
    if law and found["counts"]:
        said.update(kind="adopted", title="The Board adopted its voting Policy", heading="What took effect",
                    lines=sentences(found["changes"], "was" if later else "now") or ["The rules are now the Board’s own. No rule changed."],
                    more=[f"Version {law['number']} took effect on {_day(law['since'])}.", "A Suggestion that had already begun keeps the rules it started with.",
                          "The members’ rules did not change."],
                    law_url=reverse("organisation_law_version", args=[org, law["binding"], law["number"]]))
    else:
        carried = bool(ended.get("carried"))
        said.update(kind="nothing" if carried else "lost",
                    title="The vote was carried, but nothing came into force" if carried else "The Board did not adopt this voting Policy",
                    heading="What stayed in force" if later else "What stays in force", lines=sentences(found["changes"], "stayed" if later else "still"),
                    more=(["The vote was carried, but what it was about had changed before it ended."] if carried and not law else
                          ["The Policy is on the record, but INTEVIA does not count the Board’s votes by it."] if carried else []) +
                    ["This Policy did not come into force." if not law else "No vote follows it.",
                     "The rules stayed as they were that day." if later else "All the existing rules continue to apply."])
        if not _may_read(request, org, circle, thread, found):
            said.update(lines=[NOT_SHOWN], advice=[], text_url="")
        if drafts:
            draft = voting_policy.draft(found["organisation"])
            said.update(check_url=reverse("voting_policy_check", args=[org]) if draft else "", start_url=reverse("voting_policy", args=[org]))
    said["more"] += [_then(found)] if ended else []
    context["voting_policy"] = said
    context.pop("suggest_url", None)
    # What stands above says what a settled Policy's own card would, so the Topic keeps its links here.
    context["settlement"] = context["voted_instrument"] = context["work"] = None
    context["no_action"] = None


def _admitted(request, org, circle, thread):
    page = discussion_posts.read_thread(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    if page["topic"]["title"] is None or not page["posts"] or page["posts"][0].get("markdown") is None:
        raise discussion.DiscussionUnavailable()
    return page


def _may_read(request, org, circle, thread, found):
    # A first version is published, and every member reads it under Organisation laws. The words of a later version are read by
    # whoever reads its vote while the Board decides, and after a lost vote by those who may read what was voted on.
    if found["ask"]["reference"] or found["law"]:
        return True
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    if not found["ask"]["ended"]:
        return (cq.board_topic_vote(**scope) or {}).get("held_words") is not None
    try:
        with transaction.atomic():
            page = discussion_posts.read_thread(**scope)
            record = cq_reads.result_post(**scope, result_uuid=UUID(str(found["ask"]["ended"]["act"])), governance_only=True, detail=True)
            return settled_policy.voted_wording(request.user, org, circle, thread, record, page).get("policy") is not None
    except (discussion.DiscussionUnavailable, KeyError):
        return False


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def text(request, org, thread):
    """The whole text that a vote is about, with its state at the top: proposed, in force since a day, or not adopted on a day."""
    try:
        owner = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
        found = read(org, thread)
        if found is None:
            raise discussion.DiscussionUnavailable()
        circle = found["ask"]["circle"]
        _admitted(request, org, circle, thread)
        if not _may_read(request, org, circle, thread, found):
            raise discussion.DiscussionUnavailable()
    except (member_navigation.NavigationUnavailable, discussion.DiscussionUnavailable):
        return render(request, "core/organisation_unavailable.html", status=404)
    except DatabaseError as error:
        log.error("The text of a voting Policy could not be read. %s", type(error).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    title, about, *blocks = [block.split("\n") for block in found["text"].text.split("\n\n")]
    law = found["law"]
    return render(request, "core/voting_policy_text.html", {
        "organisation": owner, "library_org": org, "catalogue_domains": True, "title": title[0], "about": about, "number": found["number"],
        "blocks": [{"heading": block[0], "lines": block[1:]} for block in blocks], "state": found["state"], "live": not found["ask"]["ended"],
        "in_force": bool(law and law["visible"]), "rules_url": reverse("voting_rules", args=[org]),
        "law_url": reverse("organisation_law_version", args=[org, law["binding"], law["number"]]) if law else "",
        "vote_url": reverse("discussion_topic", args=[org, circle, thread])})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def withdraw(request, org, circle, thread):
    """During Preparation the trustee who sent the voting Policy can take it back. From Clarity on, the vote's own card offers it."""
    back = reverse("discussion_topic", args=[org, circle, thread])
    try:
        owner = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
        found, page = read(org, thread), _admitted(request, org, circle, thread)
        context = {"vote": cq.board_topic_vote(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread), "posts": []}
        on_topic(request, org, circle, thread, context)
        if found is None or str(found["ask"]["circle"]) != str(circle):
            raise discussion.DiscussionUnavailable()
    except (member_navigation.NavigationUnavailable, discussion.DiscussionUnavailable):
        return render(request, "core/organisation_unavailable.html", {"refused_submission": request.method == "POST"}, status=404)
    problem, status = "", 200
    may = bool(context["voting_policy"]["withdraw_url"])
    if request.method == "POST":
        try:
            key = UUID(request.POST.get("key", ""))
            cq.withdraw(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread, request_uuid=key)
        except (ValueError, IntegrityError, DatabaseError, discussion.DiscussionRefused, discussion.DiscussionUnavailable) as refused:
            log.warning("The voting Policy was not withdrawn. %s", type(refused).__name__)
            problem, status = "INTEVIA did not withdraw it. Nothing was changed. Open the Suggestion to see where it stands.", 409
        else:
            messages.success(request, "The Suggestion is withdrawn. No rule has changed. Your draft is kept.")
            from core.voting_policy_send import _went
            return _went(org, circle, thread)
    return render(request, "core/voting_policy_withdraw.html", {
        "organisation": owner, "library_org": org, "catalogue_domains": True, "topic": page["topic"]["title"], "back": back, "may": may,
        "key": uuid4(), "problem": problem}, status=status)


def steps(organisation):
    """For "The path here" of "How your organisation votes": each voting Policy that the Board adopted, with the advice that stood there."""
    found = []
    for one in voting_policy.asked(organisation):
        text = models.VotingPolicyText.objects.get(text_uuid=one["text"])
        law = _law_of(organisation, one, text)
        if law:
            changes = text.compared_with.get("changes", [])
            found.append({"title": f"{NAME} · Version {law['number']}", "date": law["since"], "line": "By the Board’s vote",
                          "sentences": sentences(changes, "now" if law["visible"] else "was") or ["The rules became the Board’s own. No rule changed."],
                          "advice": [line for row in text.advice for line in row["lines"]],
                          "url": reverse("organisation_law_version", args=[organisation.organism_id, law["binding"], law["number"]])})
    return found
