"""CARE on or off, from the settings page: the Organisation Coordinator's command, and a trustee's request to the Board."""
import logging
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.csrf import csrf_failure as django_csrf_failure

from core.accounts.common import csrf_refusal as account_refusal, is_account_form
from core.cache import personal_response
from core.founding import press
from core.ui_views import is_prefetch, you

log = logging.getLogger(__name__)


# What happened, why, effect, next action, and who can help.
_REFUSALS = {
    "CARE_SETTING_AUTHORITY": (
        403, "Your choice was refused.", "Only the Organisation Coordinator can change this setting.",
        "This request left the setting unchanged.", "Return to organisation settings to see the current choice.",
        "If you need a change, contact an Organisation Coordinator.",
    ),
    "CARE_SETTING_VOTE": (
        409, "Your choice was refused.", "The Board decides by its vote whether CARE assistance is turned on.",
        "This request left the setting unchanged.", "Return to organisation settings, where a trustee can ask the Board.",
        "Any trustee can put it to the Board.",
    ),
    "CARE_SETTING_INPUT": (
        400, "Your choice could not be recorded.", "The form needs a valid choice and its original references.",
        "This request left the setting unchanged.", "Reopen organisation settings and choose On or Off.",
        "If a fresh form fails, ask INTEVIA Support.",
    ),
    "CARE_SETTING_PREDECESSOR": (
        409, "Your choice could not be recorded.", "The organisation made another choice after you opened the form.",
        "This request left that choice in place.", "Reload the current choice and decide again.",
        "The Organisation Coordinator can submit a fresh choice.",
    ),
    "CARE_SETTING_REPLAY": (
        409, "Your choice could not be recorded.", "This form reference has already been used for a different action.",
        "This request left the setting unchanged.", "Reopen the form before trying again.",
        "Ask INTEVIA Support if a fresh form has the same problem.",
    ),
    "read_failed": (
        503, "Organisation settings could not be shown.", "The setting could not be read.",
        "This page offers no change.", "Try opening organisation settings again.", "If this continues, ask INTEVIA Support.",
    ),
    "csrf": (
        403, "The form could not be submitted.", "Its security check did not pass.",
        "This request saved nothing.", "Reopen the page and submit a fresh form.",
        "Ask INTEVIA Support if the new form is refused.",
    ),
    "method": (
        405, "This request could not be used.", "This address accepts a different kind of request.",
        "This request saved nothing.", "Open the page and use its links or form.",
        "Ask INTEVIA Support if a link keeps bringing you here.",
    ),
    "speculative": (
        400, "This request could not be used.", "A preview cannot submit a choice.",
        "This request saved nothing.", "Open organisation settings and choose On or Off.",
        "Ask INTEVIA Support if a fresh form is refused.",
    ),
    "busy": (
        409, "Your choice could not be recorded.", "INTEVIA is still working on another change for this organisation.",
        "Your change was not saved.", "Go back to see what was saved, then try again.",
        "Ask INTEVIA Support if this continues.",
    ),
    "unknown": (
        503, "Your change could not be confirmed.", "The service could not return the result.",
        "The current choice must be checked.", "Reopen organisation settings and check the current choice before submitting again.",
        "Ask INTEVIA Support if the outcome is still unclear.",
    ),
}


def _refusal(request, code, next_url=None, choice=None):
    status, title, why, effect, action, help_text = _REFUSALS[code]
    if not next_url:
        match = getattr(request, "resolver_match", None)
        account = match and match.func is you
        next_url = reverse("shell" if account else "f0-organisation")
        action = "Back to home" if account else "Your organisations in INTEVIA"
    return render(request, "core/action_refusal.html", {
        "title": title, "why": why, "effect": effect, "action": action, "help_text": help_text, "next_url": next_url,
        "choice": choice,
    }, status=status)


def failed_settings_read(request):
    match = request.resolver_match
    org = match.kwargs.get("org") if match else None
    next_url = reverse("organisation_settings", args=(org,)) if org is not None else None
    return _refusal(request, "read_failed", next_url=next_url)


@login_required(login_url="login")
def settings_read_method_refusal(request):
    """Refuse an unsupported method on the settings read before opening any record."""
    response = _refusal(request, "method")
    response["Allow"] = "GET, HEAD"
    return response


def csrf_failure(request, reason=""):
    from core.organisation_pages import organisation_settings

    match = request.resolver_match
    # An unsafe method on the settings read has no form or token to validate.
    if match and match.func is organisation_settings and request.method not in ("GET", "HEAD"):
        return settings_read_method_refusal(request)
    # Personal form failures use the five-part refusal. Cache policy belongs to the middleware.
    if match and (match.url_name in ("discussion_start", "discussion_reply", "discussion_put_forward",
                                     "discussion_edit", "discussion_prepare", "discussion_confirm_clarity",
                                     "discussion_answer", "discussion_record_result")
                  or (match.url_name or "").startswith("discussion_clarity_")):
        from core.discussion_forms import refusal
        return refusal(request, "csrf")
    if match and match.url_name == "circle_join":
        from core.circle_join import failure
        return failure(request, "csrf", 403)
    if match and match.url_name == "circle_birth":
        from core.circle_birth import csrf_refusal
        return csrf_refusal(request)
    if match and match.url_name in ("policy_suggestion", "result_policy_suggestion", "alternative_policy_suggestion", "withdraw_policy_suggestion"):
        from core.policy_suggestions import refusal
        back = None if match.url_name == "withdraw_policy_suggestion" else request.get_full_path()
        return refusal(request, back, "The form’s security check did not pass.", 403)
    if match and match.url_name in ("policy_revise", "policy_draft_receipt"):
        from core.policy_pages import csrf_refusal
        return csrf_refusal(request)
    if match and match.func in (you, change_assistance):
        return _refusal(request, "csrf")
    if match and is_account_form(match.url_name):
        return account_refusal(request)
    return django_csrf_failure(request, reason=reason)


@personal_response
@login_required(login_url="login")
def change_assistance(request, org):
    from src.intevia.services import care_assistance as care

    settings_url = reverse("organisation_settings", args=(org,))
    if request.method != "POST":
        response = _refusal(request, "method", settings_url)
        response["Allow"] = "POST"
        return response
    if is_prefetch(request):
        return _refusal(request, "speculative", settings_url)
    if "ask" in request.POST:
        return _ask(request, org, care, settings_url)
    # The person's present authority is read before the hold, so someone who may not change this setting is
    # refused as on any other day and never holds the organisation. Everything is read again inside the hold.
    refused = _change(request, org, care, settings_url, held=False)
    if refused is not None:
        return refused
    try:
        # Birthing shares this hold. It is taken before the setting this change rests on is read, and kept
        # until the command has answered, so no change joins a birth its founder did not confirm.
        with press.hold_by_id(org):
            return _change(request, org, care, settings_url, held=True)
    except press.Taken:
        log.warning("CARE assistance change refused. Another change holds this organisation. Nothing was saved.")
        return _refusal(request, "busy", settings_url)


def _ask(request, org, care, settings_url):
    """A trustee puts the change to the Board. Nothing changes until the vote carries."""
    from src.intevia.services import cq, discussion, member_navigation

    try:
        choice = {"on": "ON", "off": "OFF"}[request.POST.get("enabled")]
        prior, key = request.POST.get("predecessor"), UUID(request.POST.get("request_uuid", ""))
        predecessor = UUID(prior) if prior else None
    except (KeyError, ValueError):
        return _refusal(request, "CARE_SETTING_INPUT", settings_url)
    try:
        return redirect(care.ask_the_board(credential=request.user, organism_uuid=org, choice=choice,
                                           predecessor=predecessor, request_uuid=key))
    except cq.CQRefused as refused:
        log.warning("CARE was not put to the Board. %s", refused.code)
        # Each of these is one of main's own sentences, such as the wait for the Board's first vote.
        messages.warning(request, f"{refused} Nothing was changed.")
    except (discussion.DiscussionRefused, discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable) as refused:
        log.warning("CARE was not put to the Board. %s", type(refused).__name__)
        messages.warning(request, "You cannot put this to the Board now. Nothing was changed.")
    except DatabaseError:
        return _refusal(request, "unknown", settings_url)
    return redirect(settings_url)


def _change(request, org, care, settings_url, held):
    retained = None
    try:
        # The admission read finishes its own transaction before the durable command.
        try:
            setting = care.read_organisation_assistance(credential=request.user, organism_uuid=org)
        except DatabaseError:
            return failed_settings_read(request)
        try:
            choice, = request.POST.getlist("enabled")
            if choice not in ("on", "off"):
                raise ValueError
            if setting["can_change"]:
                retained = choice.title()
            prior, = request.POST.getlist("predecessor")
            key, = request.POST.getlist("request_uuid")
            predecessor = UUID(prior) if prior else None
            request_uuid = UUID(key)
        except ValueError:
            raise care.SettingRefused("CARE_SETTING_INPUT") from None
        if not held:
            if not setting["can_change"]:
                # The refusal the command itself gives to a person with no office.
                raise care.SettingRefused("CARE_SETTING_AUTHORITY")
            return None
        receipt = care.set_assistance(credential=request.user, organism_uuid=org, enabled=choice == "on",
                                      predecessor=predecessor, request_uuid=request_uuid)
    except care.SettingRefused as exc:
        if exc.code == "CARE_SETTING_UNAVAILABLE":
            return render(request, "core/organisation_unavailable.html", {"refused_submission": True}, status=404)
        return _refusal(request, exc.code, settings_url, retained if exc.code in (
            "CARE_SETTING_INPUT", "CARE_SETTING_PREDECESSOR", "CARE_SETTING_REPLAY"
        ) else None)
    except DatabaseError:
        return _refusal(request, "unknown", settings_url)

    if receipt["status"] in ("already on", "already off"):
        messages.info(request, f'Assistance is {receipt["status"]}.')
    return redirect(settings_url)
