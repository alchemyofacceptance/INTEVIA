from contextlib import nullcontext
import logging

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from src.intevia.services import discussion
from src.intevia.services.person_names import shown_name_sql

log = logging.getLogger(__name__)
SIZE = 10


def tell(kind, record):
    if not connection.in_atomic_block:
        log.warning("A notice needs the transaction of its act.")
        return
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"""
                INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at)
                SELECT recipient, %s, source, at FROM ({SOURCES[kind]}) event
                WHERE recipient IS NOT NULL AND (recipient<>actor OR %s='post_hidden')
                  AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=recipient)
                ON CONFLICT (recipient_id,kind,record_id) DO NOTHING
            """, [kind, record, kind])
    except Exception as exc:
        log.warning("Could not deliver a Home notice (%s).", type(exc).__name__)


def assigned(kind, record, recipient, actor, at):
    # The caller holds the project lock. Replace the delivery, so an old form
    # cannot acknowledge a later handoff of the same work to the same person.
    if recipient is None:
        return
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                DELETE FROM public.core_homenotice
                WHERE recipient_id=%s AND kind=%s AND record_id=%s
            """, [recipient.pk, kind, record])
            if recipient.pk != actor.pk:
                cursor.execute("""
                    INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at)
                    SELECT %s,%s,%s,%s WHERE NOT EXISTS (
                        SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)
                """, [recipient.pk, kind, record, at, recipient.pk])
    except Exception as exc:
        log.warning("Could not deliver a work assignment (%s).", type(exc).__name__)


SOURCES = {
    "post_hidden": """
        SELECT p.author_id recipient, e.id source, e.recorded_at at, a.actor_id actor
        FROM public.core_discpostact a
        JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
        JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
        JOIN public.core_discpost p ON p.post_uuid=(a.payload->>'post')::uuid
        WHERE e.id=%s AND b.circle_id IS NULL AND a.operation='HIDE'
          AND a.coordinator_hidden AND a.payload->>'as_coordinator'='true'
          AND nullif(a.payload->>'reason','') IS NOT NULL
    """,
    "no": """
        SELECT w.given_by_id recipient, s.id source, s.at, s.by_id actor
        FROM public.core_serviceworkstep s JOIN public.core_servicework w ON w.project_id=s.project_id
        WHERE s.id=%s AND s.kind='NO'
    """,
    "back": """
        SELECT CASE WHEN s.activity_id IS NULL THEN w.given_by_id
                    WHEN w.alone THEN coalesce(a.given_by_id,w.given_by_id)
                    ELSE a.given_by_id END recipient, s.id source, s.at, s.by_id actor
        FROM public.core_serviceworkstep s LEFT JOIN public.core_servicework w ON w.project_id=s.project_id
        LEFT JOIN public.core_serviceprojectactivity a ON a.id=s.activity_id
        WHERE s.id=%s AND s.kind='PUT_BACK' AND (w.id IS NOT NULL OR EXISTS (
            SELECT FROM public.core_serviceproject p WHERE p.id=s.project_id AND p.template_key='single-activity'))
    """,
    "law": """
        SELECT found_by_id recipient, id source, answered_at at, answered_by_id actor
        FROM public.core_serviceworkquestion WHERE id=%s AND answered_at IS NOT NULL
    """,
    "privacy": """
        SELECT p.actor_id recipient, a.ordinal source, a.effective_at at, a.actor_id actor
        FROM public.core_privacyofficeact a JOIN public.core_privacyofficeact p ON p.act_uuid=a.proposal_id
        WHERE a.act_uuid=%s AND a.operation='DECLINE' AND p.operation='PROPOSE'
    """,
    "join": """
        SELECT m.identity_id recipient, d.id source, d.recorded_at at, d.deciding_identity_id actor
        FROM public.core_circleadmissiondecision d JOIN public.core_circlejoinrequest q ON q.id=d.request_id
        JOIN public.core_organismmembership m ON m.id=q.membership_id
        WHERE d.id=%s AND d.outcome='DECLINE' AND q.initiated_by='CIRCLE_MEMBER'
    """,
    "seat": """
        SELECT o.offered_by_id recipient, o.id source, o.declined_at at, m.identity_id actor
        FROM public.core_boardseatoffer o JOIN public.core_organismmembership m ON m.id=o.membership_id
        WHERE o.id=%s AND o.declined_at IS NOT NULL AND o.withdrawn_by_id IS NULL
    """,
    "office": """
        SELECT e.actor_id recipient, c.id source, c.recorded_at at, c.actor_id actor
        FROM public.core_officeappointmentconsent c
        JOIN public.core_contextualroleassignmentstateevent e ON e.id=c.proposal_event_id
        WHERE c.id=%s AND c.action='DECLINE'
    """,
    # A nomination that carries no office record. Where it carries one, "office" tells of it.
    "stand": """
        SELECT n.actor_id recipient, e.id source, w.recorded_at at, w.actor_id actor
        FROM public.core_cqact w JOIN public.core_livingorganismevent e ON e.event_uuid=w.act_uuid
        JOIN public.core_cqact n ON n.act_uuid::text=w.request->>'nomination' AND n.operation='ELECT_NOMINATE'
        WHERE w.request->>'nomination'=%s::text AND w.operation='ELECT_WITHDRAW' AND n.facts->>'assignment' IS NULL AND n.facts->>'person'=(
            SELECT i.identity_id::text FROM public.core_identity i WHERE i.id=w.actor_id)
          AND NOT EXISTS (SELECT FROM public.core_cqact c WHERE c.operation='ELECT_CONSENT'
              AND c.request->>'nomination'=n.act_uuid::text)
    """,
    # The Circle's other Coordinators, when one of them turns requests to join off or on.
    "requests": """
        SELECT h.person recipient, e.id source, e.recorded_at at, e.actor_id actor
        FROM public.core_circlestateevent e CROSS JOIN LATERAL public.circle_holders(e.circle_id,e.effective_at,e.recorded_at) h
        WHERE e.id=%s AND e.action='SET_REQUESTS'
    """,
    "handover": """
        SELECT asked_by_id recipient, id source, ended_at at, asked_id actor
        FROM public.core_informationrequest WHERE id=%s AND ended_at IS NOT NULL
    """,
    "removal": """
        SELECT sender_id recipient, id source, public.intevia_clock_statement() at, 0 actor
        FROM public.core_supportrequest WHERE id=%s
    """,
}
# The declines that name a person or a Circle of one organisation: what is read, and where its page is.
_DECLINES = f"""
    SELECT 'join' AS kind, d.id AS record, NULL AS who, p.parent_organism_id AS living_organism_id, p.id AS circle_id, p.circle_uuid AS circle,
           NULL::uuid AS thread, NULL AS role
      FROM public.core_circleadmissiondecision d JOIN public.core_circlejoinrequest q ON q.id=d.request_id
      JOIN public.core_circle p ON p.id=q.circle_id
     WHERE n.kind='join' AND d.id=n.record_id
    UNION ALL
    SELECT 'seat', o.id, {shown_name_sql('m.identity_id')}, o.living_organism_id, p.id, p.circle_uuid, NULL, NULL
      FROM public.core_boardseatoffer o JOIN public.core_organismmembership m ON m.id=o.membership_id
      JOIN public.core_circle p ON p.parent_organism_id=o.living_organism_id AND p.kind='GOVERNANCE'
     WHERE n.kind='seat' AND o.id=n.record_id
    UNION ALL
    SELECT 'office', c.id, {shown_name_sql('c.actor_id')}, m.living_organism_id, p.id, p.circle_uuid,
           (SELECT t.thread_uuid FROM public.core_cqact t WHERE t.operation='ELECT_NOMINATE' AND t.organism_id=m.living_organism_id
             AND t.facts->>'assignment'=a.assignment_uuid::text ORDER BY t.ordinal LIMIT 1), r.code
      FROM public.core_officeappointmentconsent c JOIN public.core_contextualroleassignment a ON a.id=c.assignment_id
      JOIN public.core_organismmembership m ON m.id=a.membership_id
      JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
      LEFT JOIN public.core_circle p ON p.id=a.circle_id
     WHERE n.kind='office' AND c.id=n.record_id
    UNION ALL
    SELECT 'stand', e.id, {shown_name_sql('w.actor_id')}, w.organism_id, p.id, p.circle_uuid, w.thread_uuid, NULL
      FROM public.core_livingorganismevent e JOIN public.core_cqact w ON w.act_uuid=e.event_uuid
      JOIN public.core_discboard b ON b.board_uuid=w.board_uuid JOIN public.core_circle p ON p.id=b.circle_id
     WHERE n.kind='stand' AND e.id=n.record_id
    UNION ALL
    SELECT 'requests', e.id, CASE WHEN e.actor_id IS NOT NULL THEN {shown_name_sql('e.actor_id')} END, p.parent_organism_id, p.id, p.circle_uuid, NULL, e.evidence_reference
      FROM public.core_circlestateevent e JOIN public.core_circle p ON p.id=e.circle_id
     WHERE n.kind='requests' AND e.id=n.record_id
       AND EXISTS (SELECT FROM public.circle_holders(p.id,clock.cut,clock.cut) h WHERE h.person=n.recipient_id)
"""


def _visible_circle(column):
    # member_navigation._visible_births: probation needs a reachable category as well.
    return f"""
        EXISTS (SELECT FROM public.core_circlestateevent birth
                WHERE birth.circle_id={column} AND birth.sequence=1
                  AND birth.received_at<=cut AND birth.effective_at<=cut AND birth.recorded_at<=cut)
        AND (standing<>'PROBATIONARY' OR EXISTS (
            SELECT FROM public.core_discboard b JOIN public.disc_categories cat ON cat.board_uuid=b.board_uuid
            WHERE b.organism_id=p.living_organism_id AND b.circle_id={column}
              AND public.disc_audience(b.organism_id,b.circle_id,n.recipient_id,cat.access_level,cut)))
    """


def read(person, *, offset=0, limit=SIZE, notice=None, include_news=True):
    from src.intevia.services import cq_reads

    news = """
        UNION ALL
        SELECT NULL, a.published_at, 'announcement', NULL, NULL, NULL, NULL, NULL,
               (SELECT v.title FROM public.core_announcementversion v
                WHERE v.original_id=a.id ORDER BY v.revision DESC LIMIT 1), a.reference
        FROM public.core_platformannouncement a
        CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
        WHERE a.published_at<=clock.cut
          AND a.show_until>=(clock.cut AT TIME ZONE 'UTC')::date
          AND NOT EXISTS (SELECT FROM public.core_announcementopen o
                          WHERE o.recipient_id=%s AND o.original_id=a.id)
    """ if include_news and notice is None else ""
    scope, args = cq_reads.result_scope_query(person, None, None, None, work_notice=True)
    rows = discussion._rows(f"""
        SELECT n.id AS notice, n.happened_at AS at, n.kind, visible.*, NULL::uuid AS announcement
        FROM public.core_homenotice n
        CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
        CROSS JOIN LATERAL (
            SELECT {shown_name_sql('a.actor_id')} AS who,
                   NULL::uuid AS org, NULL::uuid AS circle, NULL::uuid AS project, NULL::uuid AS activity,
                   NULL AS title
            FROM public.core_privacyofficeact a
            JOIN public.core_livingorganism root ON root.id=a.root_id AND root.platform_root
            WHERE n.kind='privacy' AND a.ordinal=n.record_id
              AND EXISTS (SELECT FROM public.privacy_501_seats(root.id,'INTEVIA_FOUNDER_STEWARD',clock.cut) f
                          WHERE f.identity_id=n.recipient_id)
            UNION ALL
            SELECT NULL, org.organism_id, current_circle.circle_uuid,
                   p.project_uuid, activity.activity_uuid,
                   CASE WHEN n.kind='back' AND NOT w.alone AND s.activity_id IS NOT NULL
                        THEN activity.title ELSE p.name END
            FROM (SELECT 1) anchor
            LEFT JOIN public.core_serviceworkstep s ON n.kind IN ('no','back') AND s.id=n.record_id
            LEFT JOIN public.core_serviceworkquestion q ON n.kind='law' AND q.id=n.record_id AND q.answered_at IS NOT NULL
            LEFT JOIN public.core_serviceworklaw law ON law.id=q.law_id
            JOIN public.core_serviceproject p ON p.id=coalesce(s.project_id,law.project_id)
            LEFT JOIN public.core_servicework w ON w.project_id=p.id AND NOT w.replaced
            JOIN public.core_livingorganism org ON org.id=p.living_organism_id
            JOIN public.core_circle current_circle ON current_circle.id=p.circle_id
            JOIN public.core_organismmembership m ON m.living_organism_id=org.id AND m.identity_id=n.recipient_id
            CROSS JOIN LATERAL (SELECT public.disc_member_state(org.id,n.recipient_id,clock.cut) AS standing) state
            LEFT JOIN public.core_serviceprojectactivity activity ON activity.project_id=p.id
                  AND (w.alone OR activity.id=s.activity_id)
            WHERE n.kind IN ('no','back','law') AND standing IN ('ACTIVE','SUSPENDED','RESTRICTED','PROBATIONARY')
              AND (w.id IS NOT NULL OR (p.template_key='single-activity' AND n.kind='back' AND activity.id IS NOT NULL))
              AND {_visible_circle('p.circle_id')}
              AND (n.kind<>'no' OR ({_visible_circle('s.circle_id')}))
              AND (public.circle_place_at(p.circle_id,m.id,clock.cut,clock.cut) OR EXISTS ({scope}))
            UNION ALL
            SELECT p.who, org.organism_id, p.circle, p.thread, NULL, p.role
            FROM ({_DECLINES}) p JOIN public.core_livingorganism org ON org.id=p.living_organism_id
            CROSS JOIN LATERAL (SELECT public.disc_member_state(org.id,n.recipient_id,clock.cut) AS standing) state
            WHERE standing IN ('ACTIVE','SUSPENDED','RESTRICTED','PROBATIONARY')
              AND (p.circle_id IS NULL OR ({_visible_circle('p.circle_id')}))
            UNION ALL
            SELECT NULL, NULL, NULL, NULL, NULL, a.payload->>'reason'
            FROM public.core_discpostact a
            JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
            JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
            JOIN public.core_discpost p ON p.post_uuid=(a.payload->>'post')::uuid
            JOIN public.core_discthread t ON t.thread_uuid=p.thread_uuid
            JOIN public.disc_categories c ON c.category_uuid=t.category_uuid AND c.board_uuid=b.board_uuid
            WHERE n.kind='post_hidden' AND e.id=n.record_id AND p.author_id=n.recipient_id
              AND b.circle_id IS NULL AND a.operation='HIDE' AND a.coordinator_hidden
              AND a.payload->>'as_coordinator'='true'
              AND public.disc_read_audience(b.organism_id,b.circle_id,n.recipient_id,c.access_level,clock.cut)
            UNION ALL
            SELECT NULL, NULL, asked.request_uuid, NULL, NULL, NULL
            FROM public.core_supportrequest asked
            WHERE n.kind='removal' AND asked.id=n.record_id AND asked.sender_id=n.recipient_id
            UNION ALL
            SELECT {shown_name_sql('ask.asked_id')}, org.organism_id, NULL, doc.document_key, NULL, ask.outcome || ' ' || (
                   SELECT detail.title FROM public.lib_document_editions(doc.resource_id) e
                     JOIN public.core_librarydocumentversion detail ON detail.version_id=e.version_id ORDER BY e.number DESC LIMIT 1)
            FROM public.core_informationrequest ask JOIN public.core_librarydocument doc ON doc.resource_id=ask.document_id
            JOIN public.core_livingorganism org ON org.id=ask.living_organism_id
            WHERE n.kind='handover' AND ask.id=n.record_id
              AND public.information_request_here(org.id,n.recipient_id,clock.cut)
            LIMIT 1
        ) visible
        WHERE NOT EXISTS(SELECT FROM demo_room d JOIN core_livingorganism l ON l.id=d.org
          WHERE l.organism_id=visible.org AND (d.closed IS NOT NULL OR d.founder<>n.recipient_id))
          AND n.recipient_id=%s AND n.opened_at IS NULL AND (%s::bigint IS NULL OR n.id=%s)
        {news}
        ORDER BY at DESC, notice DESC, announcement DESC LIMIT %s OFFSET %s
    """, [*args, person.pk, notice, notice, *([person.pk] if news else []), limit, offset])
    for row in rows:
        if row["kind"] == "announcement":
            continue
        if row["kind"] == "post_hidden":
            row["reason"] = row["title"]
            row["title"] = "A post of yours was hidden in the Members’ discussion."
            row["url"] = reverse("shell")
            continue
        if row["kind"] == "privacy":
            row["title"] = row["who"] + " declined the office of Privacy Coordinator"
            row["url"] = reverse("privacy_office")
            continue
        if row["kind"] == "removal":
            row["title"] = "INTEVIA has answered your request to have your personal data removed"
            row["url"] = reverse("support_request", args=[row["circle"]])
            continue
        if row["kind"] == "handover":
            outcome, _, title = row["title"].partition(" ")
            row["title"] = (f"{row['who']} keeps the document “{title}”" if outcome == "KEPT"
                            else f"{row['who']} lets the organisation look after “{title}”")
            row["url"] = reverse("library_document", args=[row["project"]])
            continue
        if row["kind"] in ("join", "seat", "office", "stand", "requests"):
            _declined(row)
            continue
        prefix = {"no": "A Circle declined the work", "back": "Work was put back",
                  "law": "The Chair answered your question about a law behind the work"}
        row["title"] = f'{prefix[row["kind"]]} “{row["title"]}”'
        places = [row["org"], row["circle"], row["project"]]
        row["url"] = (reverse("service_activity", args=[*places, row["activity"]]) if row["activity"]
                      else reverse("service_project", args=places))
    return rows


def _declined(row):
    from core import models
    from core.organisation_leave import office_name
    from src.intevia.services import _record_names
    from src.intevia.services.clock import database_now

    # The name of a Circle is read as its own pages read it.
    with transaction.atomic():
        circle = models.Circle.objects.select_related("parent_organism").filter(circle_uuid=row["circle"]).first() if row["circle"] else None
        owner = models.LivingOrganism.objects.values_list("pk", flat=True).get(organism_id=row["org"])
        cut = database_now()
        whole = _record_names.full_name_and_short_label(owner_id=owner, cut=cut)[0]
        place = _record_names.full_name_and_short_label(owner_id=owner, cut=cut, circle=circle)[0] if circle else whole
    page = reverse("circle_page", args=[row["org"], row["circle"]]) if circle else reverse("organisation_home", args=[row["org"]])
    if row["kind"] == "join":
        row["title"], row["url"] = f"Your request to join {place} was declined", page + "#your-requests"
    elif row["kind"] == "requests":
        row["title"] = f"{row['who'] or 'The Board'} turned {'on' if row['title'] == 'requests:on' else 'off'} requests to join {place}"
        row["url"] = reverse("circle_settings", args=[row["org"], row["circle"]])
    elif row["kind"] == "seat":
        row["title"], row["url"] = f"{row['who']} declined a seat on the Board of {whole}", page + "#trustees"
    elif row["kind"] == "office":
        row["title"], row["url"] = f"{row['who']} declined the office of {office_name(row['title'], circle is not None)}, {place}", page
    else:
        row["title"], row["url"] = f"{row['who']} declined your nomination in {place}", page
    if row["project"]:
        # An election has its own Topic. The query carries it in the place of a project.
        row["url"] = reverse("discussion_topic", args=[row["org"], row["circle"], row["project"]]) + "#candidates"


def page(request, person, items, failed):
    try:
        number = min(100000000, max(1, int(getattr(request, "GET", {}).get("waiting", 1))))
    except (TypeError, ValueError):
        number = 1
    start = (number - 1) * SIZE
    # At most len(items) live answers can displace notices before this page.
    skip = max(0, start - len(items))
    try:
        bounds = dict(offset=skip, limit=start - skip + SIZE + 1)
        try:
            with transaction.atomic() if connection.in_atomic_block else nullcontext():
                notices = read(person, **bounds)
        except DatabaseError:
            failed = True
            notices = read(person, include_news=False, **bounds)
        items.extend(notices)
    except Exception as exc:
        log.warning("Home could not read notices (%s).", type(exc).__name__)
        failed = True
        skip = 0
    items.sort(key=lambda row: row["at"], reverse=True)
    start -= skip
    result = {"items": items[start:start + SIZE], "failed": failed}
    if number > 1:
        result["newer"] = number - 1 if result["items"] else 1
    if len(items) > start + SIZE:
        result["older"] = number + 1
    return {"answers": result}


@login_required
@require_POST
def open_notice(request, notice):
    person = getattr(request, "intevia_identity", None)
    if not person or person.credential_id != request.user.pk or notice > 2**63 - 1:
        return redirect("shell")
    with transaction.atomic():
        rows = read(person, notice=notice, limit=1)
        if not rows:
            return redirect("shell")
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.core_homenotice SET opened_at=public.intevia_clock_statement()
                WHERE id=%s AND recipient_id=%s AND opened_at IS NULL
            """, [notice, person.pk])
    return redirect(rows[0]["url"])
