"""Edit the two governed application choices, and issue or replace a currently authorised Apply link."""

from urllib.parse import urlencode
from uuid import UUID, uuid4

from core import application_actions as actions
from core import application_entry as entry
from core import application_office as office
from core.cache import personal_response
from core.founding import press
from core.models import ApplyWelcome, LivingOrganism
from core.organism_contract import OrganismAction
from django.core import signing
from django.db import DatabaseError, InterfaceError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import get_script_prefix, reverse
from django.views.decorators.http import require_http_methods, require_POST
from src.intevia.services import organism_application_service as service
from src.intevia.services.cq_voting_state import voting_enabled
from src.intevia.services.organism_application_authority import _effective_version
from src.intevia.services.organism_application_reads import APPLY_LINK_ALREADY_REPLACED

_ACTION = OrganismAction.EFFECT_APPLICATION_SETTINGS
_COPIED = "Apply link copied."
_WAIT_TO_SHARE = "Wait until people can apply before sharing the link."
_REVIEW = "Review latest settings"
_UNKNOWN = ("We couldn’t confirm whether your choices took effect. "
            "Check the latest settings before saving again.")
_DRAFT = "Your choices were saved as a draft. They haven’t changed how people apply."
_VOTE = ("Your organisation changes these settings by vote. That vote isn’t available yet. "
         "You can’t open or close applications or change the directory choice here.")
_INHERITED = "These settings follow rules you can’t change here."
_UNSHOWN = ("We could not show the application settings. We could not check the records. "
            "Nothing was changed. Try again. If this continues, ask another Organisation Coordinator for help.")
_VOTING_UNKNOWN = "We could not check whether voting is on."
_LINK_FAILED = ("We could not create the Apply link. The link service is unavailable. Your settings have not "
                "changed. Try again later. If this continues, ask for help with INTEVIA.")
_KEY_MISSING = "APPLICATION_LINK_SIGNING_KEY is not configured."
_REPLACE = "Replace your Apply link"
_REPLACE_FAILED = "We could not replace the Apply link."
_REPLACE_UNKNOWN = "We could not confirm whether the Apply link was replaced."
_REPLACE_CHECK = "Check the latest settings before you share a link."
_REPLACED_CLOSED = "Applications are closed, so there is no link to share until you open them."
_REPLACED_ALREADY = "This Apply link has already been replaced."
_OUT_OF_DATE = "This page is out of date."
_OUT_OF_DATE_KEPT = "Nothing has changed."
_AFRESH = "Open this page again"
_NO_CHANGE = "This request made no change."
_STATUS = {
    "CLOSED": "Applications are closed.",
    "NOT_MANUAL": "These applications aren’t set up for an Organisation Coordinator to decide here.",
    "VOTING_UNKNOWN": _VOTING_UNKNOWN,
    "NO_COORDINATOR": "The organisation has no Organisation Coordinator.",
    "NO_COORDINATOR_SIGN_IN": "No Organisation Coordinator can sign in at the moment.",
    "VOTE_REQUIRED": "A vote is needed to decide applications. That vote isn’t available yet.",
    "INCOMPLETE": "Applications are open, but we could not confirm everything people need to apply.",
}


def _rule(lo, at):
    config = _effective_version("default", lo, OrganismAction.EFFECT_GOVERNANCE_CONFIGURATION, at, at)
    if config is None or config.inherit_portal_cq_settings is None or config.require_cq_to_change_lo_settings is None:
        return _VOTING_UNKNOWN
    if config.inherit_portal_cq_settings:
        return _INHERITED
    enabled = voting_enabled("default", lo.pk, at, at)
    if type(enabled) is not bool:
        return _VOTING_UNKNOWN
    return _VOTE if enabled and config.require_cq_to_change_lo_settings else ""


def _basis(version):
    return (version.version_uuid, version.applications_open, version.directory_listed) if version else (None, False, False)


def _snapshot(source, person, org):
    lo, current, at = source._coordinator_settings(org, person)
    rule = _rule(lo, at)
    if current and (current.automatic_acceptance is not False or current.processing_responsibility != "LO"):
        rule = rule or _STATUS["NOT_MANUAL"]
    status = source.read_application_availability(org, person)
    name = office.org_name(org)
    _, latest, _ = source._coordinator_settings(org, person)
    if _basis(current) != _basis(latest):
        raise DatabaseError("Settings changed during read")
    return _basis(current), status, rule, name


def _save(request, org, basis):
    data = request.POST
    switches = ("opened", "listed")
    if any(data.getlist(k + "_off") != ["0"] or data.getlist(k) not in ([], ["1"]) for k in switches):
        actions.log.warning("Application settings refused. Missing or malformed choices.")
        return ("refusal", service._SETTINGS_INVALID, "Check both choices"), None
    fields = ("opened_off", "listed_off", *(k for k in switches if k in data))
    key = actions.confirmed(request, "settings", org, *basis, fields=fields)
    if not key:
        return ("refusal", service._SETTINGS_CHANGED, _REVIEW), None
    choices = tuple(k in data for k in switches)
    gateway = actions.gateway()
    draft = None
    try:
        command = service.GatewayDraftCommand(
            **actions.command_fields(request, key), living_organism_id=org, action=_ACTION,
            fields={"applications_open": choices[0], "directory_listed": choices[1],
                    "expected_settings_uuid": str(basis[0]) if basis[0] else None})
        draft = gateway.save_gateway_draft(command)
        if not isinstance(draft.version_uuid, UUID):
            actions.log.warning("Application settings draft could not be located.")
            return ("warning", _UNKNOWN, _REVIEW), None
        gateway.effect_gateway_version(service.EffectGatewayVersionCommand(
            **actions.command_fields(request, key + "-effect"), living_organism_id=org, action=_ACTION,
            version_uuid=draft.version_uuid, settings_choices=choices))
        return None, (draft.version_uuid, *choices)
    except actions.REFUSALS as exc:
        actions.log.warning("Application settings refused. %s", type(exc).__name__)
        if draft is not None:
            return ("warning", _DRAFT, _REVIEW), None
        if str(exc) == service._SETTINGS_INVALID:
            return ("refusal", service._SETTINGS_INVALID, "Check both choices"), None
        if "version" in str(exc).lower():
            return ("refusal", service._SETTINGS_CHANGED, _REVIEW), None
        return ("refusal", "We could not save these application settings. We could not confirm permission. "
                "This request made no change. Check the latest settings. If this continues, ask another "
                "Organisation Coordinator.", _REVIEW), None
    except Exception as exc:
        actions.log.warning("Application settings result unknown. %s", type(exc).__name__)
        return ("warning", _UNKNOWN, _REVIEW), None


def _availability(status, opened, listed):
    if status == "READY":
        return ("People can apply from the directory or with your Apply link." if listed else
                "People can apply with your Apply link. The organisation isn’t shown in the directory.")
    text = _STATUS[status]
    if status == "CLOSED" and listed:
        text += " Your directory choice is saved. The organisation won’t appear while applications are closed."
    if opened:
        text += " People can’t apply with this link at the moment."
    return text


def _copy_intent(request, org, basis):
    # The Copy Apply link form's binding, or None while applications are closed and no link is offered.
    if not basis[1]:
        return None
    path = reverse("application_link", args=[org]).removeprefix(get_script_prefix()[:-1])
    return actions.intent(request, "link", org, *basis, path_info=path)


def _parents(org, name):
    return [(name, reverse("organisation_home", args=[org])),
            ("Organisation settings", reverse("organisation_settings", args=[org]))]


def offered(request, org):
    status = entry.access_status(request)
    if status == 503:
        raise DatabaseError("Could not check the applications account.")
    if status != 200:
        return False
    try:
        office.reader()._coordinator_settings(org, request.intevia_identity)
        return True
    except service.S015ApplicationRefused as exc:
        actions.log.warning("Application settings entry withheld. %s", type(exc).__name__)
        return False


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def settings(request, org):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    if request.method != "POST":
        return _settings(request, org)
    # The person's present office is read before the hold, so someone with no office here is refused as on
    # any other day and never holds the organisation. Everything is read again inside the hold.
    try:
        _snapshot(office.reader(), request.intevia_identity, org)
    except service.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError, RuntimeError, ValueError) as exc:
        actions.log.warning("Application settings unavailable. %s", type(exc).__name__)
        return actions.message(request, "Applications to join", _parents(org, "Organisation"), _UNSHOWN,
                               "Try again", request.path, status=503)
    try:
        # Birthing shares this hold. It is taken before the settings this change rests on are read,
        # and kept until the change's last commit, so no change joins a birth its founder did not confirm.
        with press.hold_by_id(org):
            return _settings(request, org)
    except press.Taken:
        actions.log.warning("Application settings refused. Another change holds this organisation. Nothing was saved.")
        return actions.message(request, "Applications to join", _parents(org, "Organisation"),
                               press.BUSY_ELSEWHERE, _REVIEW, request.path, status=409)


def _welcome(org, listed):
    saved = ApplyWelcome.objects.filter(living_organism__organism_id=org).first()
    if saved is None:
        return listed, "", None
    return saved.visible, saved.why, saved.revision


@transaction.atomic
def _save_welcome(request, org, source, person):
    # The outer settings hold serialises this with changes of the directory choice.
    lo = LivingOrganism.objects.select_for_update().get(organism_id=org)
    basis, _, rule, _ = _snapshot(source, person, org)
    if rule:
        return "refusal", rule, _REVIEW
    _, _, revision = _welcome(org, basis[2])
    data = request.POST
    fields = ["welcome_off", "why"]
    if "visible" in data:
        fields.append("visible")
    if (data.getlist("welcome_off") != ["0"] or data.getlist("visible") not in ([], ["1"])
            or not actions.confirmed(request, "welcome", org, *basis, revision, fields=fields)):
        return "refusal", _OUT_OF_DATE + " " + _OUT_OF_DATE_KEPT, _REVIEW
    text = data["why"]
    if len(text) > 255 or len(text.splitlines()) > 1 or any(
            ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in text):
        return "refusal", "Write why your organisation exists on one line of up to 255 characters.", None
    ApplyWelcome.objects.update_or_create(living_organism=lo, defaults={
        "visible": "visible" in data, "why": text.strip(), "revision": uuid4(),
    })
    return "success", "Apply page saved.", None


def _settings(request, org):
    person = request.intevia_identity
    source = office.reader()
    banner = expected = None
    attempted = False
    try:
        basis, state, rule, name = _snapshot(source, person, org)
        if request.method == "POST":
            if rule:
                actions.log.warning("Application settings refused. Read-only route. %s", rule)
                banner = ("refusal", rule, _REVIEW)
            elif "welcome_off" in request.POST:
                attempted = True
                banner = _save_welcome(request, org, source, person)
            else:
                attempted = True
                banner, expected = _save(request, org, basis)
                basis, state, rule, name = _snapshot(source, person, org)
                if expected:
                    if basis == expected:
                        banner = ("success", "Application settings saved.", None)
                    else:
                        actions.log.warning("Application settings effect no longer current.")
                        banner = ("warning", _UNKNOWN, _REVIEW)
        visible, why, revision = _welcome(org, basis[2])
    except service.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError, RuntimeError, ValueError) as exc:
        actions.log.warning("Application settings unavailable. %s", type(exc).__name__)
        text = _UNKNOWN if attempted else _UNSHOWN
        return actions.message(request, "Applications to join", _parents(org, "Organisation"), text,
                               _REVIEW if attempted else "Try again", request.path,
                               kind="warning" if attempted else "refusal", status=503)
    _, opened, listed = basis
    copy_intent = _copy_intent(request, org, basis) if state == "READY" else None
    if rule == _VOTING_UNKNOWN:
        actions.log.warning("Application settings withheld. Voting status unavailable.")
    context = {
        "heading": "Applications to join", "ancestors": _parents(org, name),
        "visible": visible, "why": why,
        "welcome_intent": actions.intent(request, "welcome", org, *basis, revision) if not rule else None,
        "org": org, "opened": opened, "listed": listed, "rule": rule, "banner": banner,
        "wait_to_share": _WAIT_TO_SHARE, "availability": _availability(state, opened, listed), "review": request.path,
        "cancel": reverse("organisation_settings", args=[org]),
        "intent": actions.intent(request, "settings", org, *basis) if not rule else None,
        "copy_intent": copy_intent, "replace": reverse("application_link_replace", args=[org]),
    }
    return render(request, "core/application_settings.html", context,
                  status=409 if banner and banner[0] == "refusal" else 200)


@personal_response
@require_POST
def link(request, org):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    source = office.reader()
    person = request.intevia_identity
    back = reverse("application_settings", args=[org])
    ajax = request.headers.get("Accept") == "application/json"
    try:
        _, current, _ = source._coordinator_settings(org, person)
        token = source.application_link(org, person)
        _, latest, _ = source._coordinator_settings(org, person)
        if not latest or not latest.applications_open:
            reason = "Applications are now closed. No link was copied."
        elif not token or _basis(current) != _basis(latest) or not actions.confirmed(
                request, "link", org, *_basis(latest)):
            reason = service._SETTINGS_CHANGED
        elif source.read_application_availability(org, person) != "READY":
            reason = _WAIT_TO_SHARE
        else:
            url = request.build_absolute_uri(reverse("organisation_apply", kwargs={"token": token}))
            if ajax:
                return JsonResponse({"link": url, "message": _COPIED})
            return actions.message(
                request, "Apply link", _parents(org, "Organisation"),
                "Your Apply link is ready. Use “Share Apply link” to send it by email.",
                "Share Apply link", "mailto:?" + urlencode({"body": url}), kind="success", status=200,
                effect="To copy the link instead, turn on scripts in your browser and try again.",
            )
    except service.S015ApplicationRefused as exc:
        if str(exc) != _KEY_MISSING:
            return office.denied(request)
        reason = _LINK_FAILED
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Apply link read failed. %s", type(exc).__name__)
        reason = _LINK_FAILED
    actions.log.warning("Apply link refused. %s", reason)
    if ajax:
        return JsonResponse({"message": reason, "review": back}, status=409)
    return actions.message(request, "Apply link", _parents(org, "Organisation"), reason,
                           "Try again" if reason == _LINK_FAILED else _REVIEW, back)


def _drawn_with(request, org):
    # The link's serial that this session's own page was drawn with. None where the form is not this session's.
    try:
        _, place, serial = signing.loads(request.POST.get("intent", ""), salt=actions._salt(request, "replace-link"))
    except (signing.BadSignature, ValueError, TypeError):
        return None
    return serial if place == str(org) else None


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def replace_link(request, org):
    # The Organisation Coordinator alone, at once, whether or not the organisation decides by vote,
    # and whether applications are open or closed (capture TU5).
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    source = office.reader()
    person = request.intevia_identity
    back = reverse("application_settings", args=[org])
    try:
        source._coordinator_settings(org, person)
        serial = source._apply_link_serial_of(org)
        name = office.org_name(org)
    except service.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Apply link replacement page unavailable. %s", type(exc).__name__)
        return actions.message(request, _REPLACE, _parents(org, "Organisation"),
                               "We could not show this page.", "Try again", request.path, status=503,
                               effect="Opening it changed nothing.")
    parents = [*_parents(org, name), ("Applications to join", back)]
    page = {"heading": _REPLACE, "ancestors": parents, "org": org, "review": back}
    if request.method != "POST":
        return render(request, "core/application_link_replace.html", {
            **page, "intent": actions.intent(request, "replace-link", org, serial), "cancel": back})

    def already():
        return actions.message(request, _REPLACE, parents, _REPLACED_ALREADY, _REVIEW, back, effect=_NO_CHANGE)

    if not actions.confirmed(request, "replace-link", org, serial):
        # A stale page, a second press, or a form from another session. Nothing is written.
        actions.log.warning("Apply link not replaced. The page is out of date.")
        if _drawn_with(request, org) not in (None, str(serial)):
            # This session's own page, drawn for a link that has since been replaced.
            return already()
        return actions.message(request, _REPLACE, parents, _OUT_OF_DATE, _AFRESH, request.path, effect=_OUT_OF_DATE_KEPT)
    try:
        token = source.replace_application_link(org, person, expected=serial)
        _, latest, _ = source._coordinator_settings(org, person)
    except service.S015ApplicationRefused as exc:
        if str(exc) == APPLY_LINK_ALREADY_REPLACED:
            return already()
        if str(exc) != _KEY_MISSING:
            return office.denied(request)
        actions.log.warning("Apply link not replaced. The link service is unavailable.")
        return actions.message(request, _REPLACE, parents, _REPLACE_FAILED, "Try again", request.path,
                               status=503, effect=_OUT_OF_DATE_KEPT)
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Apply link replacement result unknown. %s", type(exc).__name__)
        return actions.message(request, _REPLACE, parents, _REPLACE_UNKNOWN, _REVIEW, back, kind="warning",
                               status=503, effect=_REPLACE_CHECK)
    copy_intent = None
    guidance = _REPLACED_CLOSED
    if latest and latest.applications_open:
        guidance = _WAIT_TO_SHARE
        try:
            if token and source.read_application_availability(org, person) == "READY":
                copy_intent = _copy_intent(request, org, _basis(latest))
                guidance = None
        except (service.S015ApplicationRefused, DatabaseError, InterfaceError) as exc:
            actions.log.warning("Apply link replaced, availability unknown. %s", type(exc).__name__)
    return render(request, "core/application_link_replace.html", {
        **page, "done": True, "copy_intent": copy_intent, "closed": guidance})
