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
                WHERE recipient IS NOT NULL AND recipient<>actor
                  AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=recipient)
                ON CONFLICT (recipient_id,kind,record_id) DO NOTHING
            """, [kind, record])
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
}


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
            LIMIT 1
        ) visible
        WHERE n.recipient_id=%s AND n.opened_at IS NULL AND (%s::bigint IS NULL OR n.id=%s)
        {news}
        ORDER BY at DESC, notice DESC, announcement DESC LIMIT %s OFFSET %s
    """, [*args, person.pk, notice, notice, *([person.pk] if news else []), limit, offset])
    for row in rows:
        if row["kind"] == "announcement":
            continue
        if row["kind"] == "privacy":
            row["title"] = row["who"] + " declined the office of Privacy Coordinator"
            row["url"] = reverse("privacy_office")
            continue
        prefix = {"no": "A Circle declined the work", "back": "Work was put back",
                  "law": "The Chair answered your question about a law behind the work"}
        row["title"] = f'{prefix[row["kind"]]} “{row["title"]}”'
        places = [row["org"], row["circle"], row["project"]]
        row["url"] = (reverse("service_activity", args=[*places, row["activity"]]) if row["activity"]
                      else reverse("service_project", args=places))
    return rows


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
