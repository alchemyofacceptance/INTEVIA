"""The page a founder comes back to: what is done, and the step that is next."""

import logging
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import models
from core.cache import personal_response
from src.intevia.services import library_policy
from core.founding import (answers, birth, conceive, constitution_import, constitution_words, entry, germinate,
                           governing_document, press, progress)

log = logging.getLogger(__name__)
_SALT = "founding.continue"
_STOPPED = "founding_conceive_stopped"


STALE = "This page was open too long or in another session. Nothing has changed. Press Continue again."

def _unavailable(request, cause):
    log.warning("Continue birthing refused. %s", cause)
    return render(request, "core/organisation_unavailable.html",
                  {"refused_submission": request.method == "POST"}, status=404)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def continue_birthing(request, org):
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        return _unavailable(request, "Not this person's organisation.")
    if request.method != "POST":
        return _open(request, org, organisation)
    try:
        # One press at a time for one organisation. Everything below is read after the hold is taken.
        with press.hold(organisation):
            return _open(request, org, organisation)
    except press.Taken:
        return press.busy(request, "Continue birthing")


def _can_open(request, organisation):
    # The same two questions that the organisation's own page asks before it opens (finding 82).
    from core.organisation_pages import _memberships
    from src.intevia.services import member_navigation
    try:
        if organisation.organism_id not in _memberships(request):
            return False
        member_navigation.member_organisation_name(credential=request.user, organism_uuid=organisation.organism_id)
        return True
    except member_navigation.NavigationUnavailable:
        return False
    except Exception as exc:
        log.error("Continue birthing could not read who can open the organisation. %s", type(exc).__name__)
        return False


def _open(request, org, organisation):
    try:
        journey = progress.read(organisation)
        stranded = (germinate.stranded_words(organisation, journey["name"])
                    if journey["next"] == progress.GERMINATE else "")
    except Exception as exc:
        log.error("Continue birthing could not read the organisation's phase. %s", type(exc).__name__)
        return render(request, "core/founding/continue.html", {
            "error": "We could not open this page. Nothing has changed. Please try again."}, status=503)
    if request.method == "POST":
        try:
            binding, key = signing.loads(request.POST.get("command", ""), salt=_SALT, max_age=6 * 3600)
            if binding != [conceive._scope(request), str(org)] or type(key) is not str:
                raise ValueError("another session")
        except (signing.BadSignature, ValueError, TypeError):
            # The organisation is here and is this person's. The page is opened afresh with the other steps' words.
            log.warning("Continue birthing refused. Confirmation missing, old or from another session.")
            messages.warning(request, STALE)
            return redirect("founding-continue", org=org)
        if journey["next"] == progress.FINISH_CONCEIVE:
            try:
                conceive.germinating(request, organisation.organism_id, key)
            except Exception as exc:
                log.error("Continue birthing could not finish Conceive. %s", type(exc).__name__)
                messages.warning(request, conceive.HALF + " Choose Continue to finish it.")
                request.session[_STOPPED] = str(org)
        elif stranded:
            # Finishing would fail again, or seat a Board the record has switched off. Nothing is tried.
            log.warning("Continue birthing refused. The saved answers and the choice of governance on the record "
                        "do not agree. Nothing recorded.")
        elif journey["next"] == progress.GERMINATE and germinate.resumable(organisation):
            try:
                germinate.finish(request, organisation, key)
            except Exception as exc:
                log.error("Continue birthing could not finish Germinate. %s", type(exc).__name__)
                messages.warning(request, germinate.HALF)
        elif journey["next"] == progress.BIRTH and birth.unfinished(request, organisation):
            if entry.unmet(request.intevia_identity, request.path):
                # The Birth page says what is needed and brings the founder back.
                return redirect("founding-birth", org=org)
            # The agreement is compared with the terms in force again before anything is resumed.
            # So are the choices: a record that holds others sends the founder back to choose again.
            if birth.complete(request, organisation, key, birth.unfinished(request, organisation)) in (
                    "terms", "differs"):
                return redirect("founding-birth", org=org)
        return redirect("founding-continue", org=org)
    command = None
    if journey["next"] == progress.GERMINATE and germinate.resumable(organisation) and not stranded:
        journey["last_press"] = "Germinate"
        command = signing.dumps([[conceive._scope(request), str(org)], uuid4().hex], salt=_SALT)
    stopped_effect = "Nothing is lost. Choose Continue to finish it."
    if journey["next"] == progress.BIRTH and birth.unfinished(request, organisation):
        journey["last_press"] = "Birth this organisation"
        stopped_effect = birth.STOPPED_EFFECT
        command = signing.dumps([[conceive._scope(request), str(org)], uuid4().hex], salt=_SALT)
    if journey["next"] == progress.FINISH_CONCEIVE:
        command = signing.dumps([[conceive._scope(request), str(org)], uuid4().hex], salt=_SALT)
    document_owed = False
    if journey["next"] == progress.BORN:
        try:
            document_owed = governing_document.owed(request.user, organisation)
            if not document_owed:
                # Read, and on the record: what an earlier press could not confirm is now known.
                governing_document.carry_unconfirmed(request, organisation, False)
        except Exception as exc:
            # Say nothing false: without the read, the page does not claim the document is recorded or missing.
            log.error("Continue birthing could not read the governing document. %s", type(exc).__name__)
    # The constitution's copy: still to check and approve after Germinate, or approved and not recorded at Birth.
    copy_waiting = journey["next"] in (progress.BIRTH, progress.BORN) and constitution_import.waits(organisation)
    copy_owed = False
    if journey["next"] == progress.BORN and not copy_waiting:
        try:
            copy_owed = constitution_words.owed(request.user, organisation)
        except Exception as exc:
            log.error("Continue birthing could not read the constitution's words. %s", type(exc).__name__)
    shown = {}
    if stranded:
        # An earlier press may have left "Choose Continue to finish it". This page offers no Continue, so that
        # message is read here and not shown; any other message is.
        shown["messages"] = [note for note in messages.get_messages(request) if "Choose Continue" not in note.message]
    return render(request, "core/founding/continue.html", {
        **shown,
        "copy_waiting": copy_waiting and constitution_import.WAITING, "copy_owed": copy_owed,
        "copy_kept": "" if copy_owed else constitution_import.kept_shut(organisation),
        "ask_agreed": document_owed and answers.unanswered(organisation),
        "agreed_choices": list(library_policy.AGREED_BY.items()), "declaration": library_policy.OWN_DOCUMENT,
        "copy_not_recorded": constitution_words.NOT_RECORDED, "copy_button": constitution_words.BUTTON,
        "journey": journey, "command": command, "document_owed": document_owed, "stopped_effect": stopped_effect,
        "stranded": stranded, "can_open": journey["next"] == progress.BORN and _can_open(request, organisation),
        # INTEVIA's own organisation is founded by its command, and its founder comes here to finish step 1. Nothing
        # has failed, unless a press on this page did.
        "just_founded": (journey["next"] == progress.FINISH_CONCEIVE and organisation.platform_root
                         and request.session.get(_STOPPED) != str(org)),
        "document_unconfirmed": (document_owed and governing_document.carried_unconfirmed(request, organisation)
                                 and governing_document.STILL_UNCONFIRMED),
        "document_not_recorded": governing_document.NOT_RECORDED, "document_button": governing_document.BUTTON})
