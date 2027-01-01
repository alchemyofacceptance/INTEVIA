"""A trustee's request to the Board about one Chair appointment, not a seat."""
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, transaction
from django.http import HttpResponseNotFound
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import chair_appointment, models, outside_meeting
from core.cache import personal_response
from core.ui_views import is_prefetch
from src.intevia.services import chair_appointment_vote, cq, discussion, member_navigation
from src.intevia.services.person_names import shown_name_sql

SALT = "chair-appointment-board-vote"
TITLE = "End an appointment as Chair"
RULE_UNRESOLVED = ("Your constitution comes first. INTEVIA cannot establish from its checked record that the ordinary "
                   "Board vote in Discussion is the way to end this appointment. No vote will be started here.")
STALE = "This appointment has changed since you opened the page. No vote was started by this request."
REFUSED = "The Board's vote could not be started. No appointment was ended by this request."


def _read(credential, org, office):
    """Held organisation lock, admitted current trustee, current exact appointments."""
    actor, owner, cut = chair_appointment._scope(credential, org, office)
    boards = discussion._rows("""
        SELECT c.id,c.circle_uuid,public.chair_end_default(%s,%s) AS default_rule,
          public.cq_settings_at(%s,%s)->>'enabled'='true' AS enabled
        FROM public.core_circle c
        WHERE c.parent_organism_id=%s AND c.kind='GOVERNANCE' AND c.state='ACTIVE'
          AND public.disc_board_place_ok(%s,c.id,%s,%s)
          AND public.board_seated(c.id,%s)>=public.board_smallest(%s,%s)
    """, [owner, cut, owner, cut, owner, owner, actor.pk, cut, cut, owner, cut])
    if len(boards) != 1 or not boards[0]["enabled"]:
        raise member_navigation.NavigationUnavailable()
    board = boards[0]
    appointments = discussion._rows(f"""
        SELECT a.id AS assignment,a.assignment_uuid AS appointment,h.id AS head_id,h.event_uuid AS head,
             {shown_name_sql('m.identity_id')} AS name, public.chair_end_words(a.id) AS words
        FROM public.board_chairs(%s,%s,%s) held
        JOIN public.core_contextualroleassignment a ON a.assignment_uuid=held.office
        JOIN public.core_contextualroleassignmentstateevent h ON h.id=a.head_state_event_id
        JOIN public.core_organismmembership m ON m.id=a.membership_id
        WHERE h.resulting_state='ACTIVE'
        ORDER BY a.assignment_uuid
    """, [owner, board["id"], cut])
    return actor, owner, board, appointments


def offers(credential, org, office):
    """Only a seated active trustee may ask; the page reads constitutional priority."""
    try:
        with transaction.atomic():
            _, _, _, appointments = _read(credential, org, office)
            if outside_meeting.meeting_only(org):
                return []
    except (member_navigation.NavigationUnavailable, DatabaseError):
        return []
    return [{"name": row["name"], "url": reverse("chair_end_vote", args=(org, office, row["appointment"]))}
            for row in appointments]


def _token(actor, org, office, appointment, head):
    return signing.dumps({"actor": actor.pk, "epoch": actor.access_epoch, "org": str(org),
                          "office": str(office), "appointment": str(appointment), "head": str(head),
                          "thread": str(uuid4())}, salt=SALT)


def _checked(request, actor, org, office, appointment):
    try:
        values = request.POST.getlist("command")
        if len(values) != 1:
            return None
        token = signing.loads(values[0], salt=SALT)
        if (token["actor"], token["epoch"], token["org"], token["office"], token["appointment"]) != (
                actor.pk, actor.access_epoch, str(org), str(office), str(appointment)):
            return None
        UUID(token["head"])
        UUID(token["thread"])
        return token
    except (signing.BadSignature, KeyError, ValueError, TypeError):
        return None


def _clauses(owner):
    """Show every checked clause, not a guessed selection of removal words."""
    reading = models.ConstitutionImport.objects.filter(
        living_organism_id=owner, approved_at__isnull=False).order_by("-approved_at", "-pk").first()
    return list(reading.clauses.filter(checked=True, left_out_note="").order_by("position").values(
        "number", "heading", "words")) if reading else []


def _topic(org, board, thread):
    return reverse("discussion_topic", args=(org, board["circle_uuid"], thread))


def _running(assignment):
    rows = discussion._rows("""
        SELECT s.thread_uuid AS thread FROM public.core_chairappointmentvote s
        JOIN public.cq_phases h ON h.thread_uuid=s.thread_uuid
        WHERE s.assignment_id=%s AND h.phase IN ('PREPARATION','CLARITY','VOTING')
        ORDER BY s.thread_uuid LIMIT 1
    """, [assignment])
    return rows[0]["thread"] if rows else None


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def page(request, org, office, appointment):
    context = {"office_url": reverse("office_page", args=(org, office)), "library_org": org}
    try:
        with transaction.atomic():
            actor, owner, board, appointments = _read(request.user, org, office)
            context["organisation"] = member_navigation._organisation_name(org, owner, discussion._rows(
                "SELECT public.intevia_clock_statement() AS cut")[0]["cut"])
            target = next((row for row in appointments if row["appointment"] == appointment), None)
            posting = request.method == "POST"
            if posting:
                token = _checked(request, actor, org, office, appointment)
                if token is None or is_prefetch(request):
                    return HttpResponseNotFound("This appointment is unavailable.")
            elif target is None:
                return HttpResponseNotFound("This appointment is unavailable.")
            context.update(target=target, clauses=_clauses(owner), rule_unresolved=not board["default_rule"],
                           rule_message=RULE_UNRESOLVED)
            if not posting:
                if board["default_rule"]:
                    context["command"] = _token(actor, org, office, appointment, target["head"])
                    existing = _running(target["assignment"])
                    if existing:
                        context["running"] = _topic(org, board, existing)
                    elif outside_meeting.meeting_only(org):
                        context["problem"] = outside_meeting.only_words()
                return render(request, "core/chair_end_vote.html", context)
        # The composite command owns its outer transaction; it re-admits and
        # re-reads the target and governing record under the organisation lock.
        board, thread = chair_appointment_vote.ask_board(credential=request.user, org=org,
            office=office, appointment=appointment, token=token)
        return redirect(_topic(org, board, thread))
    except chair_appointment_vote.AppointmentChanged:
        return render(request, "core/chair_end_vote.html", context | {"problem": STALE}, status=409)
    except chair_appointment_vote.ConstitutionUnresolved:
        if context.get("rule_unresolved"):
            return render(request, "core/chair_end_vote.html", context, status=409)
        return render(request, "core/chair_end_vote.html", context | {"problem": RULE_UNRESOLVED}, status=409)
    except (member_navigation.NavigationUnavailable, discussion.DiscussionUnavailable):
        return HttpResponseNotFound("This appointment is unavailable.")
    except cq.CQRefused as exc:
        problem = outside_meeting.only_words() if exc.code == "CQ_MEETING_ONLY" else REFUSED
        return render(request, "core/chair_end_vote.html", context | {"problem": problem}, status=409)
    except (DatabaseError, discussion.DiscussionRefused):
        return render(request, "core/chair_end_vote.html", context | {"problem": REFUSED}, status=409)


NOTES = {
    "ENDED": "The Chair's appointment ended when the Board's decision was recorded. Their trustee seat and membership were not ended.",
    "UNCHANGED": "This vote did not end the Chair's appointment.",
    "APPOINTMENT_CHANGED": "The appointment had already changed or ended when the Board's decision was recorded. No further appointment was ended.",
    "CONSTITUTION_UNRESOLVED": "The constitution's rule could not be established when the Board's decision was recorded. No appointment was ended.",
    "WORDS_CHANGED": "The wording voted on did not match this appointment. No appointment was ended.",
}


def result_note(outcome):
    """Render only the note carried by an already admitted result."""
    if outcome not in NOTES:
        return None
    return {"text": NOTES[outcome], "kind": "success" if outcome == "ENDED" else "info"}
