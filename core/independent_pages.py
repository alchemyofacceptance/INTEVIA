"""One trustee may continue their own words or start a separate personal Suggestion."""
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.discussion_forms import _envelope, issue_form, reader_help
from core.law_pages import _unavailable, policy_display_parts, split_policy_heading
from core.policy_pages import FormInput, _PRIVATE_UNCHANGED, _form_page, _draft_fields, _one, _speculative
from core.policy_suggestions import _wording, refusal
from src.intevia.services import cq, discussion, discussion_posts, independent_suggestions as independent
from src.intevia.services import policy_proposals, policy_work


def present(row, credential, org, circle):
    if row["show_words"]:
        row["writers"] = policy_work.contributor_rows(row["credits"],[],None)
        if row["purpose"]=="POLICY":
            row["clauses"] = policy_display_parts(credential,org,row["wording"])
    if row["alternative"]:
        try:
            source = discussion_posts.read_thread(credential=credential,organism_uuid=org,circle_uuid=circle,
                                                  thread_uuid=row["source_child"])
        except discussion.DiscussionUnavailable:
            pass
        else:
            if source["posts"] and not source["posts"][0].get("hidden"):
                row["source_url"] = reverse("discussion_topic",args=(org,circle,row["source_child"]))
    if row["own"] and row["eligible"] and row["is_current"] and not row["phase"]:
        from core import outside_meeting
        row["outside"] = outside_meeting.summary(outside_meeting.latest(org))
        row["outside_url"] = outside_meeting.link(org)
    return row


def commands(request,row,org,circle,thread):
    if not row["eligible"] or not row["is_current"]:
        return
    if row["own"] and not row["phase"] and (row.get("outside") or {}).get("answer") != "NO":
        row["forward"] = issue_form(request,"independent_forward",org,circle,thread=thread,version=row["version"])
    if not row["alternative"]:
        if not row["own"] and row["show_words"]:
            row["copy_review"] = issue_form(request,"independent_copy",org,circle,thread=thread,version=row["version"])
        row["change_url"] = reverse("independent_action",args=(org,circle,thread,"change"))


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET","HEAD","POST"])
@transaction.atomic
def action(request, org, circle, thread, operation):
    return _form_page(request, _action, org, circle, thread, operation)


def _action(request, org, circle, thread, operation, *, submitted):
    back = reverse("discussion_topic",args=(org,circle,thread))
    subject = "decision"
    try:
        scope = dict(credential=request.user,organism_uuid=org,circle_uuid=circle,thread_uuid=thread)
        if operation not in ("forward","copy","change") or (not submitted and operation!="change"):
            raise discussion.DiscussionUnavailable()
        actor,board = policy_proposals._admit(request.user,org,circle,thread,None)
        row = independent.read(actor,board,thread)
        if not row or not row["eligible"]:
            raise discussion.DiscussionUnavailable()
        subject = "Policy" if row["purpose"] == "POLICY" else "decision"
        if not row["is_current"]:
            raise policy_proposals.ProposalRefused("The Policy has changed. Open its current version to start a revision.")
        op = "independent_"+operation
        ctx = None
        if operation=="change":
            if row["alternative"]:
                raise discussion.DiscussionUnavailable()
            policy = row["purpose"]=="POLICY"
            base = row["wording"] if row["show_words"] else row["adopted_words"]
            contributors = row["credits"] if row["show_words"] else row["adopted_credits"]
            ctx = dict(back=back,policy=policy,independent=True,from_law=not row["show_words"],
                       words=_one(request.POST,"words") if submitted else base,
                       fields=_draft_fields(split_policy_heading(base)[1],request.POST if submitted else None) if policy else [],
                       authors=policy_work.contributor_rows(set(contributors)|{actor.pk},contributors,actor.pk),
                       declaration=policy_proposals.DECLARATION)
        if not submitted:
            ctx["review"] = issue_form(request,op,org,circle,thread=thread,version=row["version"],
                                       confirmation={"from_law":ctx["from_law"]})
            return render(request, "core/bundle_edit.html", dict(ctx, library_org=org))
        token = _one(request.POST,"review")
        env = _envelope(request,token,op,org,circle,thread)
        if _speculative(request):
            raise discussion.DiscussionRefused(code="form")
        args = dict(**scope,version=UUID(env["version"]),request_uuid=UUID(env["request"]))
        if operation=="forward":
            independent.put_forward(**args)
            target = thread
        elif operation=="copy":
            target = independent.suggest(**args)
        else:
            if env.get("confirmation")!={"from_law":ctx["from_law"]}:
                raise policy_proposals.ProposalRefused("The wording available to you has changed. Open the form again.")
            try:
                words = _wording(base,ctx["fields"]) if ctx["policy"] else ctx["words"]
                target = independent.suggest(**args,changed_words=words,affirm=_one(request.POST,"affirm")=="yes",
                                              from_law=ctx["from_law"])
            except (FormInput,policy_proposals.ProposalRefused) as exc:
                ctx.update(review=token, help_text=reader_help(request, "Policy" if policy else "decision"))
                if isinstance(exc, FormInput):
                    ctx["error"] = str(exc)
                else:
                    ctx.update(proposal_refusal=str(exc), effect="This request recorded no Suggestion.")
                return render(request,"core/bundle_edit.html",ctx,status=400)
        response = redirect("discussion_topic",org=org,circle=circle,thread=target)
        response.status_code=303
        return response
    except (policy_proposals.ProposalRefused,cq.CQRefused) as exc:
        return refusal(request,back,str(exc),409,"This request recorded no new vote.", subject=subject)
    except (discussion.DiscussionUnavailable,discussion.DiscussionRefused):
        return _PRIVATE_UNCHANGED
    except DatabaseError:
        return refusal(request,back,"The request could not be confirmed.",503,"Check the Topic before trying again.")

def settlement_card(request, org, circle, thread, result, effect):
    """Build links only from the admitted version and, for row 08, today's trustee grant."""
    if not effect:
        return None
    card = dict(effect)
    if card.get("applied") is False:
        card["help_text"] = reader_help(request, "Policy", {"board_org": org, "board_circle": circle})
    law = card.get("law")
    if law:
        card["law_url"] = reverse("organisation_law_version", args=(org, law["binding"], law["number"]))
    if card.get("late_nomination") and independent.restart_available(request.user, thread, result):
        card["restart_url"] = reverse("restart_payment", args=(org, circle, thread, result))
        card["command"] = issue_form(request, "restart_payment", org, circle, thread=thread, confirmation=str(result))
    return card


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def restart_payment(request, org, circle, thread, result):
    back = reverse("discussion_result", args=(org, circle, thread, result))
    try:
        token = _envelope(request, _one(request.POST, "command"), "restart_payment", org, circle, thread)
        if token.get("confirmation") != str(result) or _speculative(request):
            raise discussion.DiscussionRefused(code="form")
        child = independent.restart_payment(credential=request.user, organism_uuid=org, circle_uuid=circle,
            thread_uuid=thread, result_uuid=result, request_uuid=UUID(token["request"]))
    except (discussion.DiscussionUnavailable, discussion.DiscussionRefused, FormInput):
        return _unavailable(request, refused_submission=True)
    except policy_proposals.ProposalRefused as exc:
        return refusal(request, back, str(exc), 409, subject="decision")
    except DatabaseError:
        return refusal(request, back, "The request could not be confirmed.", 503, "Check your Board discussion before trying again.")
    response = redirect("discussion_topic", org=org, circle=circle, thread=child)
    response.status_code = 303
    return response
