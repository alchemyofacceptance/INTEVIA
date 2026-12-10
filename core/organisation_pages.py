"""Organisation selection and member Circle pages."""
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import application_entry, circle_join
from core.cache import personal_response
from core.organisation_assistance import failed_settings_read, settings_read_method_refusal
from core.ui_views import landing_page
from src.intevia.services import care_assistance, circle_commands, circle_participation, member_navigation as navigation
from src.intevia.services.organism_membership_service import OrganismMembershipReader


def _memberships(request):
    rows = OrganismMembershipReader().list_own_memberships(request.intevia_identity)
    return [row.organism_id for row in rows]


def _chips(credential, memberships, selected=None):
    result = []
    for org in memberships:
        if selected and org == selected["organism_uuid"]:
            result.append(selected)
            continue
        try:
            result.append(navigation.member_organisation_name(credential=credential, organism_uuid=org))
        except navigation.NavigationUnavailable:
            # Membership can end between the list and the independent label read.
            continue
    return result


@personal_response
@require_http_methods(["GET", "HEAD"])
def entry(request):
    if "resume_application" in request.GET:
        return application_entry.resume(request)
    if not request.user.is_authenticated:
        return landing_page(request, "organisation")
    try:
        memberships = _memberships(request)
        if not memberships:
            return landing_page(request, "organisation")
        if len(memberships) == 1:
            return redirect("organisation_home", org=memberships[0])
        chips = _chips(request.user, memberships)
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)
    if len(chips) == 1:
        return redirect("organisation_home", org=chips[0]["organism_uuid"])
    if not chips:
        return application_entry.failed_memberships(request, navigation.NavigationUnavailable())
    return render(request, "core/organisation_chooser.html", {
        "organisation_chips": chips, "application_entry_status": application_entry.access_status(request),
    })


def _status(credential, org, circle):
    if circle["kind"] != "GENERIC":
        return None
    try:
        detail = circle_commands.operating_status_detail(
            credential=credential, organism_uuid=org, circle_uuid=circle["circle_uuid"], participants_only=True,
        )
    except circle_participation.CircleAccessRefused:
        return None
    return {"state": detail["state"].replace("_", " ").capitalize(), "deadline": detail["deadline"]}


def _excerpt(text):
    if len(text) <= 120:
        return ""
    # Reserve one character for the ellipsis. Preserve a complete last word when possible.
    prefix = text[:119]
    if not text[119].isspace() and not prefix[-1].isspace():
        words = prefix.rsplit(None, 1)
        if len(words) == 2:
            prefix = words[0]
    return prefix.rstrip() + "…"


def _member_page(request, org, circle=None):
    try:
        saved = circle_join.receipt(request, org, circle) if circle else None
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": True}, status=404)
    memberships = _memberships(request)
    if org not in memberships:
        return render(request, "core/organisation_unavailable.html", status=404)
    try:
        # Keep this owner's lock across the directory, participation and status reads.
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_discussion=circle is not None, include_settings_link=circle is None,
                                                include_applications=circle is not None, include_people=circle is not None,
                                                include_activity=circle is not None)
            selected = page.get("selected_circle")
            status = _status(request.user, org, selected) if selected else None
            applications = circle_join.present(request, org, circle, page.get("applications"), saved) if circle else {}
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", status=404)

    owner = page["organisation"]
    context = {"organisation": owner, "library_org": org, "organisation_chips": _chips(request.user, memberships, owner)}
    if circle is None:
        context.update(application_entry_status=application_entry.access_status(request),
                       circles=page["circles"], show_settings=page.get("show_settings", False),
                       show_circle_birth=page.get("show_circle_birth", False))
        if context["application_entry_status"] == 200:
            from core import application_office

            with transaction.atomic():
                context["work"] = application_office.home(request, org, owner["full_name"])
                return render(request, "core/organisation_home.html", context)
        return render(request, "core/organisation_home.html", context)
    if selected["kind"] == "GOVERNANCE":
        context["board_offices"] = page["board_offices"]
        context["discussion_available"] = page.get("discussion_available", False)
        context["discussion_topic_count"] = page.get("discussion_topic_count")
    description = selected["description"]
    text = description["text"] if description else ""
    excerpt = _excerpt(text) if description and description["source"] == "birth_purpose" else ""
    context.update(circle=selected, status=status, description=text, excerpt=excerpt,
                   people=page.get("people"), activity=page.get("activity"), **applications)
    return render(request, "core/circle_page.html", context)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def home(request, org):
    try:
        return _member_page(request, org)
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)


@personal_response
@login_required(login_url="login")
def organisation_settings(request, org):
    """Show the CARE choice and its released attribution to an admitted member."""
    if request.method not in ("GET", "HEAD"):
        return settings_read_method_refusal(request)

    scope = {"credential": request.user, "organism_uuid": org}
    try:
        with transaction.atomic():
            setting = care_assistance.read_organisation_assistance(**scope)
            owner = navigation.member_organisation_name(**scope)
    except (care_assistance.SettingRefused, navigation.NavigationUnavailable):
        return render(request, "core/organisation_unavailable.html", status=404)
    except DatabaseError:
        return failed_settings_read(request)
    from core import application_settings

    context = {"organisation": owner, "setting": setting,
               "application_settings_offered": application_settings.offered(request, org)}
    if setting["can_change"]:
        context["request_uuid"] = uuid4()
    return render(request, "core/organisation_settings.html", dict(context, library_org=org))


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def circle_page(request, org, circle):
    try:
        return _member_page(request, org, circle)
    except (DatabaseError, InterfaceError):
        # Do not identify a queue or assume rollback when the access read itself failed.
        return circle_join.failure(request, "unknown" if "join_result" in request.GET else "unavailable", 503)
