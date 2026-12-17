"""Edit one authored part of a Board proposal, retaining the other version."""
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.discussion_forms import issue_form, _envelope, reader_help
from core.law_pages import split_policy_heading
from core.policy_pages import FormInput, _PRIVATE_UNCHANGED, _form_page, _draft_fields, _one, _speculative
from core.policy_suggestions import _wording, refusal
from src.intevia.services import bundled_ballots as bundles, discussion, policy_proposals as proposals, policy_work


def _quote_payment(wording):
    words = wording.rstrip()
    stop = "" if words.endswith((".", "!", "?", "…")) else "."
    return f"“{words}”{stop}"


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def edit(request, org, circle, thread, purpose):
    return _form_page(request, _edit, org, circle, thread, purpose)


def _edit(request, org, circle, thread, purpose, *, submitted):
    back = reverse("discussion_topic", args=(org, circle, thread))
    try:
        actor, board = proposals._admit(request.user, org, circle, thread, None)
        pair = bundles.current(actor, board, thread)
        if (purpose not in ("policy","payment") or not pair or not pair["editable"]
                or not pair["own_"+purpose] or bundles.division(thread)):
            raise discussion.DiscussionUnavailable()
        policy = purpose == "policy"
        words = pair[purpose+"_words"]
        fields = _draft_fields(split_policy_heading(words)[1], request.POST if submitted else None) if policy else []
        ctx = dict(back=back,policy=policy,fields=fields,words=_one(request.POST,"words") if submitted else words,
                   declaration=proposals.DECLARATION,ordinal=pair["ordinal"],
                   authors=policy_work.contributor_rows(pair["author_ids"],[],actor.pk) if policy else [])
        op = "edit_bundle_" + purpose
        if submitted:
            ctx["review"] = _one(request.POST,"review")
            token = _envelope(request,ctx["review"],op,org,circle,thread)
            if _speculative(request):
                raise discussion.DiscussionRefused(code="form")
            try:
                changed = _wording(words,fields) if policy else ctx["words"]
                bundles.edit(credential=request.user,organism_uuid=org,circle_uuid=circle,thread_uuid=thread,
                    purpose=purpose.upper(),predecessor=UUID(token["version"]),request_uuid=UUID(token["request"]),
                    wording=changed,affirm=_one(request.POST,"affirm")=="yes")
            except FormInput as exc:
                ctx["error"] = str(exc)
                ctx["help_text"] = reader_help(request, "Policy" if policy else "decision")
            else:
                response=redirect(back);response.status_code=303
                response._draft_saved = True
                return response
        else:
            request._draft_revision = str(pair["pair"])
            ctx["review"]=issue_form(request,op,org,circle,thread=thread,version=pair["pair"])
        if not ctx.get("error"):
            ctx["library_org"] = org
        return render(request,"core/bundle_edit.html",ctx,status=400 if ctx.get("error") else 200)
    except (discussion.DiscussionUnavailable,discussion.DiscussionRefused):
        return _PRIVATE_UNCHANGED
    except proposals.ProposalRefused as exc:
        return refusal(request,back,str(exc),409,"This request recorded no changed part.",
                       subject="decision" if purpose == "payment" else "Policy")
    except DatabaseError:
        return refusal(request,back,"The change could not be confirmed.",503,"Check the Topic before trying again.")


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET","HEAD","POST"])
@transaction.atomic
def split(request, org, circle, thread):
    return _form_page(request, _split, org, circle, thread)


def _split(request, org, circle, thread, *, submitted):
    back=reverse("discussion_topic",args=(org,circle,thread))
    try:
        actor,board=proposals._admit(request.user,org,circle,thread,None)
        pair=bundles.current(actor,board,thread)
        if submitted:
            env=_envelope(request,_one(request.POST,"review"),"split_pair",org,circle,thread)
            if _speculative(request):
                raise discussion.DiscussionRefused(code="form")
            bundles.divide(credential=request.user,organism_uuid=org,circle_uuid=circle,thread_uuid=thread,
                           pair=UUID(env["version"]),request_uuid=UUID(env["request"]))
            response=redirect(back)
            response.status_code=303
            return response
        if not pair or not bundles.can_split(thread,actor):
            raise discussion.DiscussionUnavailable()
        token=issue_form(request,"split_pair",org,circle,thread=thread,version=pair["pair"])
        return render(request, "core/bundle_split.html", dict(
            library_org=org, back=back, review=token, quoted_payment=_quote_payment(pair["payment_words"]),
        ))
    except (discussion.DiscussionUnavailable,discussion.DiscussionRefused):
        return _PRIVATE_UNCHANGED
    except proposals.ProposalRefused as exc:
        return refusal(request,back,str(exc),409,"This request recorded no division.", subject="decision")
    except DatabaseError:
        return refusal(request,back,"The division could not be confirmed.",503,"Check the Topic before trying again.")
