"""F0 placeholders and catalogue; never a source of product authority."""
import json
import re
from pathlib import Path
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods
from core import cancelled_event_email, my_courses, my_service, organisation_people, waiting_email
from core.cache import personal_response
from core.models import Identity
from core.ui import DOMAINS, participation

PAGES = {
    "explore": ("Explore", "Explore the spaces open to you", "You can see which events are available to you."),
    "organisation": ("Organisation", "Organisation", ("There's no organisation to open with this account. "
                      "You can see which events are available to you.")),
    "history": ("History", "Your record history", "Your records are not gathered here yet. Open an Event to read your registration or attendance history."),
}

@personal_response
@require_GET
def placeholder(request, section):
    if section not in PAGES:
        raise Http404
    return landing_page(request, section)


def landing_page(request, section):
    from core import application_entry

    title, heading, message = PAGES[section]
    discovery = section in ("organisation", "explore")
    status = None
    if discovery and request.user.is_authenticated:
        status = application_entry.access_status(request)
        if section == "explore":
            heading = title
    elif discovery:
        message = "Sign in to see the organisations and events available to you."
    return render(request, "core/ui_placeholder.html", {
        "title": title, "heading": heading, "message": message,
        "message_lines": (["Your records are not gathered here yet.", "Open an Event to read your registration or attendance history." if request.user.is_authenticated else "Sign in to read your registration or attendance history."]
                          if section == "history" else ["There's no organisation to open with this account.",
                          "You can see which events are available to you."] if section == "organisation" and request.user.is_authenticated else None), "section": section, "discovery": discovery,
        "application_entry_status": status,
        "emails": (waiting_email.standing(request.intevia_identity)
                   if section == "history" and request.user.is_authenticated and request.intevia_identity else None),
    })

def is_prefetch(request):
    # Either purpose header can mark a speculative request, including prefetch;prerender.
    return any(
        "prefetch" in re.split(r"[;,\s]+", request.headers.get(header, "").casefold())
        for header in ("Sec-Purpose", "Purpose")
    )


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def office_page(request, org, office):
    """Render one office read for the credential bound by the session middleware."""
    from src.intevia.services.care_assistance import SettingRefused
    from src.intevia.services.office_record import office_record

    prefetch = is_prefetch(request)
    try:
        page = office_record(credential=request.user, organism_uuid=org, office_definition_uuid=office,
                             present_care=request.method == "GET" and not prefetch, include_adoption=True,
                             include_care_history=True)
    except SettingRefused as exc:
        if exc.code != "CARE_SETTING_UNAVAILABLE":
            raise
        from core.discussion_pages import _back_organisation
        return render(request, "core/office_unavailable.html",
                      {"back_organisation": _back_organisation(request.user, org)}, status=404)
    organisation_url = board_url = start_topic_url = office_board = None
    facts = page["office"]
    if facts.get("organisation_short_label"):
        from src.intevia.services import member_navigation
        try:
            destinations = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
        except member_navigation.NavigationUnavailable:
            pass  # A readable office does not itself grant a directory destination.
        else:
            organisation_url = reverse("organisation_home", args=(destinations["organisation"]["organism_uuid"],))
            board = next((c for c in destinations["circles"] if c["kind"] == "GOVERNANCE"), None)
            if board:
                office_board = board["circle_uuid"]
                if facts.get("board_short_label"):
                    board_url = reverse("circle_page", args=(org, office_board))
                pin = facts.get("current_definition") or facts.get("requested_definition")
                if pin and any(row["office_definition_uuid"] == pin for row in destinations["board_offices"]):
                    from core.discussion_forms import office_start_url
                    start_topic_url = office_start_url(request.user, org, office_board, pin)
    vacancy = None
    if any(term["state"] == "vacant" for term in page["tenure"]):
        from core.election_pages import office_vacancy
        vacancy = office_vacancy(request.user, org, office, facts, office_board, bool(start_topic_url))
    appointed_before = ""
    try:
        # The office page stands without this sentence if its read fails.
        from core import office_holders
        from src.intevia.services.clock import database_now
        holding = next((term for term in page["tenure"] if term["state"] == "ongoing"), {})
        appointed_before = office_holders.shown(org, [office, facts.get("current_definition")],
                                                holding.get("holder_name"), database_now().date())
    except Exception as exc:
        import logging
        logging.getLogger(__name__).error("Office holder sentence unavailable. %s", type(exc).__name__)
    from core import vote_words
    from core import chair_appointment, chair_end_vote
    ask_to_end = chair_end_vote.offers(request.user, org, facts["current_definition"]) if (
        facts.get("code") == "CHAIR" and facts.get("current_definition")) else []
    step_down = chair_appointment.offers(request.user, org, facts["current_definition"]) if (
        facts.get("code") == "CHAIR" and facts.get("current_definition")) else []
    topics = page.get("topics") or []
    vote_words.retitle(topics, thread="thread_link")
    titles = {topic["thread_link"]: topic["title"] for topic in topics}
    for entry in page.get("history") or []:
        # The timeline names a Topic in its row's label too.
        if entry.get("kind") == "topic" and entry.get("source_link") in titles:
            entry["label"] = "Topic started: " + titles[entry["source_link"]]
    return render(request, "core/office_page.html", {
        "library_org": org, "office_org": org, "office_board": office_board, "start_topic_url": start_topic_url,
        "vacancy": vacancy, "appointed_before": appointed_before, "step_down": step_down, "ask_to_end": ask_to_end,
        "organisation_url": organisation_url, "board_url": board_url,
        "record": page,
    })


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "POST"])
def you(request):
    """The page You, with its tabs. A press saves the colour mode: 400 where it is not one of the choices, and
    403 where the person's session or account has changed since they signed in."""
    tab = request.GET.get("tab") if request.method == "GET" else None
    context = {
        "you_tab": tab if tab in ("organisation", "service", "library", "education") else "you",
        "colour_choices": Identity.ColourMode.choices, "waiting_email": waiting_email.on(),
        "emails_on": waiting_email.on() or cancelled_event_email.on(),
    }
    if context["you_tab"] == "service":
        context["work"] = my_service.listing(request)
    elif context["you_tab"] == "education":
        context["my_courses"] = my_courses.listing(request)
        context["support_told"] = getattr(request, "support_told", ())
    elif context["you_tab"] == "organisation":
        context.update(organisation_people.own_tab(request))
    if request.method == "POST":
        submitted = request.POST.getlist("colour_mode")
        if len(submitted) != 1 or submitted[0] not in Identity.ColourMode.values:
            context["appearance_error"] = "Choose one of the three colour modes."
            return render(request, "core/you.html", context, status=400)

        identity = request.intevia_identity
        saved = Identity.objects.filter(
            pk=identity.pk, credential=request.user, access_epoch=identity.access_epoch,
            access_state=Identity.AccessState.ACTIVE,
        ).update(colour_mode=submitted[0])
        if not saved:
            context["appearance_error"] = "Your session has changed. Sign in again to save your appearance."
            return render(request, "core/you.html", context, status=403)
        return redirect("f0-you")
    return render(request, "core/you.html", context)

@personal_response
@require_GET
def domain(request, scope, domain):
    if scope not in {"you","organisation"} or domain not in DOMAINS:
        raise Http404
    if scope == "you" and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("login"))
    if scope == "organisation" and domain == "events":
        return redirect("event-list")
    words = {
        "library": ("There is no Library to open from this page.", "Open your Library", "library_entry"),
        "education": ("There are no courses listed on this page.", "Explore Education", "education_home"),
        "events": ("Your Events are listed on the Events page.", "Open Events", "event-list"),
        "service": ("Service Projects are listed in your organisations.", "Open Organisations", "f0-organisation"),
        "discussion": ("Discussions are listed in your organisations.", "Open Organisations", "f0-organisation"),
    }
    message, label, route = words[domain]
    return render(request,"core/ui_placeholder.html",{
        "title":DOMAINS[domain],"heading":DOMAINS[domain],
        "message":message, "action_label":label, "action_url":reverse(route),
        "section":scope,"domain_placeholder":True,
    })

class CatalogueForm(forms.Form):
    display_name = forms.CharField(label="Your name",help_text="A fictional example; nothing is saved.")

@personal_response
@require_GET
def catalogue(request):
    if not settings.INTEVIA_DESIGN_CATALOGUE:
        raise Http404
    clean=CatalogueForm(initial={"display_name":"Alex Morgan"},prefix="clean")
    invalid=CatalogueForm({"invalid-display_name":"Alex Morgan"},prefix="invalid")
    invalid.is_valid();invalid.add_error("display_name","Example refusal: choose a different display name. Your entry is kept.")
    members=[{"name":name,"role":"Member","answer":state} for name,state in (
        ("Alexandra Morgan-Sinclair","consented"),("Amina Mokoena","declined"),("Wei-Lin Chen","abstained"),
        ("Santiago Fernández de la Cruz","pending"),("Harper O’Neill","consented"),("Lena Svensson","pending"),
        ("Oliver Adeyemi","consented"),("Nora van der Meer","pending"),("Elliot Patel","consented"),
        ("Rafael Costa","pending"))]
    reference=json.loads((Path(__file__).parent/"static/core/theme-reference.json").read_text())
    return render(request,"core/catalogue.html",{
        "clean_form":clean,"invalid_form":invalid,"variants":["primary","secondary","success","danger"],
        "votes":[participation(members[:9]),participation(members),participation(counts={"consented":42,"declined":18,"abstained":10,"pending":50},anonymous=True),participation([])],
        "reference":reference, "catalogue_domains": True, "refusal_preview": request.GET.get("example") == "refusal",
    })
