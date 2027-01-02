"""Organisation selection and member Circle pages."""
import logging
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, InterfaceError, connection, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core import application_entry, circle_join, circle_recovery, circle_settings, models, organisation_chips
from core.cache import personal_response
from core.organisation_recovery import coordinator as organisation_recovery, restored_notice, vacancy_notice
from core.organisation_leave import leave as organisation_leave, office_name
from core.organisation_assistance import failed_settings_read, settings_read_method_refusal
from core.ui_views import landing_page
from src.intevia.services import _record_names
from src.intevia.services import care_assistance, circle_commands, circle_participation, circle_requests, member_navigation as navigation
from src.intevia.services import organism_coverage as coverage
from src.intevia.services.organism_membership_service import OrganismMembershipReader
from src.intevia.services import person_names
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)


def _memberships(request):
    rows = OrganismMembershipReader().list_own_memberships(request.intevia_identity)
    return [row.organism_id for row in rows]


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
        chips, unread = organisation_chips.read(request.intevia_identity, memberships, route="organisation_home")
        if len(chips) == 1 and not unread:
            return redirect("organisation_home", org=chips[0]["organism_uuid"])
        if not chips:
            return application_entry.failed_memberships(request, navigation.NavigationUnavailable())
        return render(request, "core/organisation_chooser.html", {
            "organisation_chips": chips, "chips_unread": organisation_chips.UNREAD if unread else "",
            "application_entry_status": application_entry.access_status(request),
        })
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)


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


def _departure_notices(person, organisation, at):
    """Use the admitted home read's organisation lock and time for both audiences."""
    lo = models.LivingOrganism.objects.get(organism_id=organisation["organism_uuid"])
    name = organisation["full_name"]
    current = coverage.assess("default", lo, at, at)
    if current.coordinator_vacancy:
        return vacancy_notice(lo, name, at)
    if not current.coordinators:
        return {}
    notices = restored_notice(lo, at)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT public.disc_office(%s,NULL,%s,%s) IS NOT NULL AND EXISTS (
                SELECT FROM public.core_organismmembership
                WHERE living_organism_id=%s AND identity_id=%s AND id=ANY(%s))
        """, [lo.pk, person.pk, at, lo.pk, person.pk, list(current.coordinators)])
        if not cursor.fetchone()[0]:
            return notices
        # The organisation writer shares the command. Circle endings identify
        # their membership event directly. Never resolve a severed identity.
        cursor.execute("""
            WITH departures AS (
                SELECT e.*, m.identity_id FROM public.core_organismmembershiptransition e
                JOIN public.core_organismmembership m ON m.id=e.membership_id
                WHERE m.living_organism_id=%(lo)s AND e.actor_id=m.identity_id
                  AND e.resulting_state='ENDED' AND e.effective_at<=%(at)s
                  AND e.effective_at>%(start)s AND e.recorded_at<=%(at)s
            ), ended AS (
                SELECT d.id, r.code, a.circle_id, r.scope FROM departures d
                JOIN public.core_contextualroleassignment a ON a.membership_id=d.membership_id
                JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
                JOIN public.core_contextualroleassignmentstateevent ev ON ev.assignment_id=a.id
                  AND ev.action='END' AND ev.resulting_state='ENDED' AND ev.recorded_at<=%(at)s
                  AND ((a.circle_id IS NULL AND ev.request_reference=d.request_reference
                        AND ev.idempotency_key=d.idempotency_key AND ev.payload_fingerprint=d.payload_fingerprint)
                       OR (a.circle_id IS NOT NULL AND ev.evidence_reference='lo-leave:'||d.event_uuid))
                -- A closed Circle has no office to fill. A dormant Circle's office is still vacant.
                WHERE a.circle_id IS NULL
                   OR public.circle_effective_state(a.circle_id,%(at)s,%(at)s) IS DISTINCT FROM 'CLOSED'
            ), held AS (
                SELECT s.role_scope, s.role_code, a.circle_id
                FROM public.c2_seat_facts(%(lo)s,%(at)s,%(at)s) s
                JOIN public.core_contextualroleassignment a ON a.id=s.assignment_id
            )
            SELECT d.id, d.effective_at, __LEFT_NAME__, x.code, x.circle_id
              FROM departures d
              LEFT JOIN public.core_identityresolution n ON n.identity_id=d.identity_id
                AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z
                                WHERE z.identity_id=d.identity_id)
              LEFT JOIN ended x ON x.id=d.id AND NOT EXISTS (
                SELECT FROM held h WHERE h.role_scope=x.scope AND h.role_code=x.code
                  AND h.circle_id IS NOT DISTINCT FROM x.circle_id)
             ORDER BY d.recorded_at DESC, d.id DESC, x.code, x.circle_id
        """.replace("__LEFT_NAME__", person_names.former_or_sql("d.identity_id", "n.display_name")), {"lo": lo.pk, "at": at, "start": at - timedelta(days=14)})
        departures, circle_names = {}, {}
        for key, effective, display, code, circle in cursor.fetchall():
            person_name = (display or "").strip() or "A member"
            stamp = timezone.localtime(effective)
            sentence = f"{person_name} left {name} on {stamp.day} {stamp:%B %Y}."
            _, offices, places = departures.setdefault(key, (sentence, [], {}))
            if code:
                label = office_name(code, circle is not None)
                if circle is not None:
                    # Name the Circle as the leaving page does, so two Circles' vacancies stay two.
                    if circle not in circle_names:
                        row = models.Circle.objects.get(pk=circle)
                        full, short = _record_names.full_name_and_short_label(owner_id=lo.pk, cut=at, circle=row)
                        circle_names[circle] = (short if row.kind == "GOVERNANCE" else full, row.circle_uuid,
                                                circle_recovery.can_be_filled(row, at))
                    label += f" ({circle_names[circle][0]})"
                    # Name the office always. Lead to the Circle only where its page has a way on.
                    if circle_names[circle][2]:
                        places[circle_names[circle][0]] = circle_names[circle][1]
                offices.append(label)
    notices["departures"] = [
        {"message": line + (" Vacant: " + ", ".join(dict.fromkeys(labels)) + "." if labels else ""),
         "circles": [{"name": label, "url": reverse("circle_page", args=[organisation["organism_uuid"], place])}
                     for label, place in places.items()]}
        for line, labels, places in departures.values()
    ]
    return notices


def _member_page(request, org, circle=None, tab="organisation"):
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
            notices = {}
            if circle is None and tab == "organisation" and page.get("evaluated_at") is not None:
                try:
                    # A failed notice read must not take the home page down with it.
                    with transaction.atomic():
                        notices = _departure_notices(request.intevia_identity, page["organisation"],
                                                     page["evaluated_at"])
                except Exception as exc:
                    # Driver errors can contain private parameters.
                    log.error("Home notices unavailable. %s", type(exc).__name__)
                    notices = {}
            selected = page.get("selected_circle")
            status = _status(request.user, org, selected) if selected else None
            applications = circle_join.present(request, org, circle, page.get("applications"), saved) if circle else {}
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", status=404)

    owner = page["organisation"]
    context = {"organisation": owner, "library_org": org}
    from core.objective_pages import offered
    context["has_objectives"] = offered(org)
    if circle is None and tab == "circles":
        context.update(circles=page["circles"], show_circle_birth=page.get("show_circle_birth", False))
        return render(request, "core/organisation_circles.html", context)
    if circle is None:
        from core import circle_events
        context["organisation_events"] = circle_events.panel(request, org, None)
        context.update(notices)
        try:
            with transaction.atomic():
                from core import board_seats
                context["seat_offer"] = board_seats.waiting(request, org)
                context["seat_terms"] = board_seats.term_notices(request, org)
        except Exception as exc:
            log.error("Seat offer notice unavailable. %s", type(exc).__name__)
        try:
            # Every member is told while INTEVIA Support can look at this organisation's pages. The home stands without it.
            from core import models as records
            from core import support_look
            from django.urls import reverse
            looked = records.LivingOrganism.objects.get(organism_id=org)
            if support_look.ever(looked):
                context["support_looked_url"] = reverse("organisation_support_looks", args=[org])
                if support_look.is_coordinator(request.intevia_identity, looked):
                    from core import law_flag
                    context["flags_read"] = law_flag.open_for_coordinators(looked)
            context["support_looks"] = [
                support_look.notice(look) | {"pages_url": reverse("organisation_support_looks", args=[org])}
                for look in support_look.open_for(looked)]
        except Exception as exc:
            log.error("Let Support look notice unavailable. %s", type(exc).__name__)
        context.update(application_entry_status=application_entry.access_status(request),
                       circles=page["circles"], show_settings=page.get("show_settings", False),
                       show_circle_birth=page.get("show_circle_birth", False))
        if context["application_entry_status"] == 200:
            from core import application_office
            from core.founding import card

            context["birthing"] = card.read(request, org, owner["full_name"])
            from core import voting_policy_pages
            context["voting_policy"] = voting_policy_pages.offered(request, models.LivingOrganism.objects.filter(organism_id=org).first())

            # "Your work" is read in its transaction and the page is drawn after it has ended (C1-1590), but for a
            # notice shown once. Reading it takes its receipt, so that page is drawn before the receipt is kept: a
            # page that fails to draw keeps the notice for the next visit (U4CF-F2-03).
            with transaction.atomic():
                context["work"] = application_office.home(request, org, owner["full_name"])
                if (context["work"] or {}).get("notice"):
                    return render(request, "core/organisation_home.html", context)
        return render(request, "core/organisation_home.html", context)
    if selected["kind"] == "GOVERNANCE":
        context["board_offices"] = page["board_offices"]
        from core import corrected_clauses
        context["board_corrected"] = corrected_clauses.size_and_term(org)
        try:
            # The Board page stands without this: every vacant office then shows Nominate, as before.
            with transaction.atomic():
                from core import board_offices
                context["board_offices"], context["board_offices_named"] = board_offices.for_board_page(
                    request.user, org, page["board_offices"])
                context["board_offices_voting_on"] = board_offices.voting_on(org)
        except Exception as exc:
            log.error("Board office steps unavailable. %s", type(exc).__name__)
        try:
            # One line: who is the Board's Coordinator now, and why. The Board page stands without it.
            with transaction.atomic():
                from core import election_pages
                context["boards_coordinator"] = election_pages.boards_coordinator(
                    request.user, org, selected["circle_uuid"])
        except Exception as exc:
            log.error("The Board's Coordinator could not be read. %s", type(exc).__name__)
        try:
            # The Board page stands without this link if its read fails.
            with transaction.atomic():
                from core import minutes_pages
                context["minutes_url"] = minutes_pages.link(request.user, org)
                from core import board_meeting_pages
                context["meetings_url"] = board_meeting_pages.link(request, org)
        except Exception as exc:
            log.error("The link to the minutes could not be read. %s", type(exc).__name__)
        try:
            # The Board page stands without this card if its read fails.
            with transaction.atomic():
                from core import board_seats
                context["board_seats"] = board_seats.panel(request, org)
        except Exception as exc:
            log.error("Board seats unavailable. %s", type(exc).__name__)
    if selected["kind"] in circle_recovery._KINDS:
        try:
            # The Circle's page stands without this card if its read fails.
            context["circle_office"] = circle_recovery.card(request, org, circle)
        except Exception as exc:
            log.error("Circle Coordinator card unavailable. %s", type(exc).__name__)
        if context.get("circle_office") and context["circle_office"]["vacant"]:
            # The card says it with its date, so the operating status is not said twice.
            status = None
    # Every Circle links to its discussion once it has one and this reader may read it.
    context["discussion_available"] = page.get("discussion_available", False)
    context["discussion_topic_count"] = page.get("discussion_topic_count")
    context["discussion_can_start"] = page.get("discussion_can_start", False)
    context["discussion_latest"] = page.get("discussion_latest")
    if context["discussion_latest"]:
        from core import vote_words
        vote_words.retitle([context["discussion_latest"]])

    # A Circle Coordinator's way to the settings, and whom a member asks while requests to join are off.
    context["circle_settings"] = circle_settings.offered(request.intevia_identity, org, circle, page.get("evaluated_at"))
    if (page.get("applications") or {}).get("off"):
        context["join_off"] = circle_settings.whom(selected, page.get("people") or {}, org, page["evaluated_at"])

    description = selected["description"]
    text = description["text"] if description else ""
    excerpt = _excerpt(text) if description and description["source"] == "birth_purpose" else ""
    context.update(circle=selected, status=status, description=text, excerpt=excerpt,
                   people=page.get("people"), activity=page.get("activity"), **applications)
    try:
        # The Circle's page stands without this card if its read fails.
        from core import announcements
        context["news_team"] = announcements.office(request.intevia_identity, org, circle, announcements.database_now())
    except Exception as exc:
        log.error("Announcements card unavailable. %s", type(exc).__name__)
    from core import circle_events
    context["events"] = circle_events.panel(request, org, circle)
    return render(request, "core/circle_page.html", context)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def home(request, org):
    try:
        return _member_page(request, org)
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)


def _ownership_offered(request, org):
    """Offer the same ownership route that the Education page checks on entry."""
    from src.intevia.services import education_circle_authority as authority

    person = getattr(request, "intevia_identity", None)
    if person is None:
        return False
    lo = models.LivingOrganism.objects.filter(organism_id=org).first()
    if lo is None:
        return False
    try:
        authority.settings_route(lo, person, presenting=True)
    except authority.CourseRefused:
        return False
    return True


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def circles(request, org):
    """The tab "Circles": the list, and "Create Circle" for whoever may."""
    try:
        return _member_page(request, org, tab="circles")
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)


def _birthing(request, org, name):
    """The whole Birthing card for whoever has it, when every step is done too. None for anybody else."""
    from core.founding import card

    return card.read(request, org, name, finished=True) if getattr(request, "intevia_identity", None) and application_entry.access_status(request) == 200 else None


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def setting_up(request, org):
    """The page behind the line "Setting up": the Birthing card with each of its presses."""
    try:
        with transaction.atomic():
            owner = navigation.member_organisation_name(credential=request.user, organism_uuid=org)
        found = _birthing(request, org, owner["full_name"])
    except navigation.NavigationUnavailable:
        found = None
    except (DatabaseError, InterfaceError) as exc:
        return application_entry.failed_memberships(request, exc)
    if found is None:
        log.warning("Setting up refused. Not this person's organisation, or its steps could not be read.")
        return render(request, "core/organisation_unavailable.html", status=404)
    return render(request, "core/organisation_setting_up.html", {"organisation": owner, "library_org": org, "birthing": found,
                                                                    "from_settings": request.GET.get("from") == "settings"})


def _who_decides(request, org, can_change):
    # What is true of this organisation now, from the services that decide: whether its Board can vote, and who sits on it.
    person = getattr(request, "intevia_identity", None)
    if person is None:
        return []
    owner = models.LivingOrganism.objects.values_list("pk", flat=True).get(organism_id=org)
    at = database_now()
    voting = circle_requests.standing(owner, at)["board"]
    if voting:
        lines = ["The Board decides some of these settings by vote.", "The Organisation Coordinator decides others."]
    elif circle_requests.board(owner, at) is None and not models.Circle.objects.filter(
            parent_organism_id=owner, kind="GOVERNANCE").exclude(state="CLOSED").exists():
        # A Board Circle that is formed and not yet active is a Board that cannot vote yet (direction 791).
        lines = ["The Organisation Coordinator decides, while there is no Board."]
    else:
        lines = ["The Organisation Coordinator decides, until the Board can vote."]
    if not can_change and not (voting and circle_requests.on_the_board(owner, person.pk, at)):
        lines.append("You can read the settings here.")
    return lines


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
            deciding = care_assistance.deciding(**scope)
    except (care_assistance.SettingRefused, navigation.NavigationUnavailable):
        return render(request, "core/organisation_unavailable.html", status=404)
    except (DatabaseError, InterfaceError):
        return failed_settings_read(request)
    from core import application_settings

    try:
        # The last read and the drawing give the page's own refusal too, and not a plain server error (C1-1590).
        context = {"organisation": owner, "setting": setting,
                   "application_settings_offered": not getattr(request, "demonstration_key", None) and application_settings.offered(request, org),
                   "ownership_offered": _ownership_offered(request, org)}
        from core.objective_pages import offered
        context["has_objectives"] = offered(org)
        from src.intevia.services import library_public
        # INTEVIA's own organisation alone has this switch.
        context["public_library_switch"] = library_public.switch_offered(request, org)
        context["setting_up"] = not getattr(request, "demonstration_key", None) and _birthing(request, org, owner["full_name"]) is not None
        # The tabs of the bar, in its order, and each only for whoever has a setting in it (capture AQJ).
        address = reverse("organisation_settings", args=[org])
        held = {"organisation": True, "library": context["public_library_switch"], "education": context["ownership_offered"],
                "events": setting["can_change"], "service": context["has_objectives"] is not False}
        context["tabs"] = [{"key": key, "label": key.capitalize(), "url": address + (f"?tab={key}" if key != "organisation" else "")}
                           for key, there in held.items() if there]
        tab = context["tab"] = request.GET.get("tab", "organisation")
        if not held.get(tab):
            return render(request, "core/organisation_unavailable.html", status=404)
        if tab == "organisation":
            context["deciding"] = _who_decides(request, org, setting["can_change"])
            from core import outside_meeting
            context["care"] = deciding | {"meeting_only": outside_meeting.only_words() if deciding["board"] and outside_meeting.meeting_only(org) else ""}
        if setting["can_change"] or deciding["seated"]:
            context["request_uuid"] = uuid4()
        return render(request, "core/organisation_settings.html", dict(context, library_org=org))
    except (DatabaseError, InterfaceError):
        return failed_settings_read(request)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def circle_page(request, org, circle):
    try:
        return _member_page(request, org, circle)
    except (DatabaseError, InterfaceError):
        # Do not identify a queue or assume rollback when the access read itself failed.
        return circle_join.failure(request, "unknown" if "join_result" in request.GET else "unavailable", 503)
