from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import application_entry, home_notices, paging
from src.intevia.services import cq_reads, discussion, information_requests
from src.intevia.services._record_names import _CIRCLE_NAMES, organisation_labels
from src.intevia.services.clock import database_now
from src.intevia.services.person_names import membership_label_sql, shown_name_sql


def _work(person, at, *, gifts=False):
    # Read only existing work. The engine's facts() can settle a project.
    scope, args = cq_reads.result_scope_query(person, None, None, None, work_notice=True)
    return discussion._rows(f"""
        WITH reader AS (SELECT %s::bigint recipient_id, %s::timestamptz cut),
        mine AS (
            SELECT p.id project_id, NULL::bigint activity_id
              FROM public.core_serviceproject p CROSS JOIN reader n
             WHERE p.template_key<>'single-activity' AND (p.leader_id=n.recipient_id OR p.leader_office='CHAIR')
            UNION ALL
            SELECT a.project_id, a.id FROM public.core_serviceprojectactivity a CROSS JOIN reader n
             WHERE a.holder_id=n.recipient_id OR a.completed_by_id=n.recipient_id
        )
        SELECT p.living_organism_id owner, org.organism_id org, c.circle_uuid circle, c.kind,
               birth.name circle_name, p.project_uuid project, p.name project_name, p.due_at due,
               a.activity_uuid activity, coalesce(a.status,p.status) status, (p.template_key='single-activity' OR coalesce(w.alone,false)) alone,
               CASE WHEN w.alone OR a.id IS NULL THEN p.name ELSE a.title END title,
               CASE WHEN a.id IS NULL THEN p.ended_at ELSE a.ended_at END ended,
               counts.done, counts.total,
               CASE WHEN lead.identity_id<>n.recipient_id AND public.circle_place_at(c.id,lead.id,cut,cut)
                    THEN {membership_label_sql('lead.identity_id','lead.id')} END leader,
               CASE WHEN gift.id IS NOT NULL THEN {shown_name_sql('gift.by_id')} END giver,
               CASE WHEN delivery.id IS NOT NULL THEN 'notice-' || delivery.id
                    WHEN seen.id IS NULL THEN source.token END gift,
               coalesce(delivery.happened_at, source.at) at, delivery.id delivery,
               source.kind opening_kind, source.record opening_record
          FROM mine JOIN public.core_serviceproject p ON p.id=mine.project_id
          CROSS JOIN reader n
          JOIN public.core_livingorganism org ON org.id=p.living_organism_id
          AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=org.id AND d.closed IS NOT NULL)
          JOIN public.core_circle c ON c.id=p.circle_id AND c.parent_organism_id=org.id
          JOIN public.core_organismmembership m ON m.living_organism_id=org.id AND m.identity_id=n.recipient_id
          LEFT JOIN public.core_circlebirthdescription birth ON birth.circle_id=c.id
               AND birth.effective_at<=cut AND birth.recorded_at<=cut
          LEFT JOIN public.core_servicework w ON w.project_id=p.id
          LEFT JOIN public.core_serviceprojectactivity a ON a.id=mine.activity_id
          LEFT JOIN public.core_contextualroleassignment chair ON p.leader_office='CHAIR'
               AND chair.id=public.cmt_board_chair(org.id,coalesce(p.ended_at,cut),cut)
          LEFT JOIN public.core_organismmembership lead ON lead.living_organism_id=org.id
               AND (CASE WHEN p.leader_office='CHAIR' THEN lead.id=chair.membership_id
                         ELSE lead.identity_id=p.leader_id END)
          CROSS JOIN LATERAL (
              SELECT public.disc_member_state(org.id,n.recipient_id,cut) standing,
                     public.circle_place_at(c.id,m.id,cut,cut) present
          ) access
          LEFT JOIN LATERAL (
              SELECT count(*) total, count(*) FILTER (WHERE child.status='COMPLETE') done
              FROM public.core_serviceprojectactivity child WHERE child.project_id=p.id
          ) counts ON a.id IS NULL
          LEFT JOIN LATERAL (
              SELECT s.id,s.by_id,s.at FROM public.core_serviceworkstep s
              WHERE s.project_id=p.id AND s.kind='GIVEN' AND s.to_id=n.recipient_id
                AND (w.alone OR s.activity_id IS NOT DISTINCT FROM a.id)
              ORDER BY s.id DESC LIMIT 1
          ) gift ON (w.id IS NOT NULL OR p.template_key='single-activity') AND p.status IN ('NOT_STARTED','IN_PROGRESS') AND
              ((a.id IS NULL AND w.answered_at IS NULL) OR a.status='NOT_STARTED')
          -- Ordinary deliveries belong only to the current, still open assignment.
          LEFT JOIN public.core_homenotice delivery ON w.id IS NULL AND delivery.recipient_id=n.recipient_id
               AND delivery.opened_at IS NULL AND p.status IN ('NOT_STARTED','IN_PROGRESS')
               AND ((a.id IS NULL AND p.leader_id=n.recipient_id AND delivery.kind='lead'
                     AND delivery.record_id=p.id)
                    OR (delivery.kind='activity' AND delivery.record_id=a.id
                        AND a.status='IN_PROGRESS' AND delivery.happened_at=a.started_at))
          -- A decision step or an appointment already identifies the handoff.
          -- The Chair can change without any write to the review project.
          LEFT JOIN LATERAL (
              SELECT gift.id::text token, 'given' kind, gift.id record, gift.at WHERE gift.id IS NOT NULL
              UNION ALL
              SELECT 'chair-' || chair.id || '-' || p.id, 'chair-' || chair.id, p.id,
                     greatest(p.created_at,chair.current_state_effective_at)
              WHERE chair.id IS NOT NULL AND a.id IS NULL AND p.status IN ('NOT_STARTED','IN_PROGRESS')
          ) source ON true
          LEFT JOIN public.core_homenotice seen ON seen.recipient_id=n.recipient_id
               AND seen.kind=source.kind AND seen.record_id=source.record AND seen.opened_at IS NOT NULL
         WHERE standing IN ('ACTIVE','SUSPENDED','RESTRICTED','PROBATIONARY')
           AND {home_notices._visible_circle('p.circle_id')}
           AND (present OR (p.template_key='decision' AND EXISTS ({scope}))
                OR p.template_key NOT IN ('decision','constitution-review'))
           AND (p.status IN ('COMPLETE','STOPPED') OR a.status='COMPLETE' OR present)
           AND ((a.id IS NULL AND NOT coalesce(w.alone,false) AND lead.identity_id=n.recipient_id)
                OR (a.status='COMPLETE' AND a.completed_by_id=n.recipient_id)
                OR (a.status IN ('IN_PROGRESS','NOT_STARTED') AND p.status IN ('IN_PROGRESS','NOT_STARTED')
                    AND a.holder_id=n.recipient_id))
           AND (NOT %s OR delivery.id IS NOT NULL OR (source.token IS NOT NULL AND seen.id IS NULL))
         ORDER BY p.id,a.id
    """, [person.pk, at, *args, gifts])


def _address(row):
    places = [row["org"], row["circle"], row["project"]]
    if row["activity"]:
        return reverse("service_activity", args=[*places, row["activity"]])
    return reverse("service_project", args=places)


def waiting(person, at):
    return [{"kind": "given", "organism_uuid":row["org"], "gift": row["gift"], "at": row["at"], "url": _address(row),
             "title": ("You have been given this work: " if row["activity"] else
                       "You have been given this work to lead: ") + row["title"]}
            for row in _work(person, at, gifts=True)]


@login_required
@require_POST
def open_given(request, step):
    person = getattr(request, "intevia_identity", None)
    if not person or person.credential_id != request.user.pk:
        return redirect("shell")
    with transaction.atomic(), connection.cursor() as cursor:
        at = database_now()
        row = next((r for r in _work(person, at, gifts=True) if r["gift"] == step), None)
        if not row:
            return redirect("shell")
        if row["delivery"]:
            cursor.execute("""
                UPDATE public.core_homenotice SET opened_at=%s
                WHERE id=%s AND recipient_id=%s AND opened_at IS NULL
            """, [at, row["delivery"], person.pk])
        else:
            cursor.execute("""
                INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at,opened_at)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
            """, [person.pk, row["opening_kind"], row["opening_record"], row["at"], at])
    return redirect(_address(row))


def _claims(request, at):
    # The same current engagement, live claim and processing office as the application queue.
    if application_entry.access_status(request) != 200:
        return []
    rows = discussion._rows(f"""
        SELECT org.id owner, org.organism_id org, a.application_uuid ref,
               {shown_name_sql('a.applicant_id')} applicant, claim.completion_due_at due
        FROM public.core_csaassignment claim
        JOIN public.core_organismmembership m ON m.id=claim.assignee_membership_id
        JOIN public.core_application a ON a.id=claim.application_id AND a.living_organism_id=m.living_organism_id
        JOIN public.core_livingorganism org ON org.id=a.living_organism_id
        JOIN public.core_loapplicationsettingsversion basis ON basis.id=a.settings_version_id
        JOIN public.core_applicationengagement pin ON pin.application_id=a.id AND pin.engagement_ordinal=1
        CROSS JOIN (SELECT %s::timestamptz cut) clock
        JOIN LATERAL (SELECT route,engagement_reference FROM public.core_applicationengagement e
                      WHERE e.application_id=a.id AND e.effective_at<=cut AND e.recorded_at<=cut
                      ORDER BY engagement_ordinal DESC LIMIT 1) head ON true
        WHERE m.identity_id=%s AND m.state='ACTIVE' AND m.identity_id<>a.applicant_id
          AND basis.processing_responsibility='LO' AND NOT basis.automatic_acceptance
          AND head.route='LO_CSA' AND head.engagement_reference=claim.assignment_uuid::text
          AND a.effective_at<=cut AND a.recorded_at<=cut AND a.answer IS NOT NULL
          AND claim.effective_at<=cut AND claim.recorded_at<=cut AND claim.completion_due_at IS NOT NULL
          AND NOT EXISTS (SELECT FROM public.core_applicationdecision d WHERE d.application_id=a.id)
          AND NOT EXISTS (SELECT FROM public.core_applicationwithdrawal x WHERE x.application_id=a.id)
          AND NOT EXISTS (SELECT FROM public.core_csaassignmentend x WHERE x.assignment_id=claim.id
                          AND x.effective_at<=cut AND x.recorded_at<=cut)
          AND public.s015_fold_effective_state('core_livingorganism',org.id,cut,cut)<>'CLOSED'
          AND public.c3_pin_valid(a.id,pin.settings_basis,pin.deciding_party_id)
          AND public.c3_act_problem(claim,cut,cut) IS NULL
          AND EXISTS (SELECT FROM public.core_contextualroleassignment seat
                      JOIN public.core_organismroledefinition role ON role.id=seat.role_definition_id
                      WHERE seat.membership_id=m.id AND role.code='COORDINATOR' AND role.scope='LIVING_ORGANISM'
                        AND public.elect_office_effective(seat.id,cut,cut))
        ORDER BY a.id
    """, [at, request.intevia_identity.pk])
    return [dict(row, title="Application to join from " + row["applicant"], status="IN_PROGRESS",
                 activity=row["ref"], url=reverse("office_application", args=[row["org"], row["ref"]]))
            for row in rows]


def _active_key(row):
    return row["status"] != "NOT_STARTED", row["due"] is None, row["due"], row["title"].casefold()


@transaction.atomic
def listing(request):
    person = request.intevia_identity
    if person.credential_id != request.user.pk:
        return None
    at = database_now()
    rows = _work(person, at)
    for row in rows:
        row["url"] = _address(row)
        row["place"] = _CIRCLE_NAMES.get(row["kind"], (None, row["circle_name"] or "Circle"))[1]
    rows.extend(_claims(request, at))
    labels = organisation_labels(owner_ids={r["owner"] for r in rows}, cut=at)

    for row in rows:
        row["organisation"] = labels[row["owner"]][0]
        if row.get("giver"):
            row["status"] = "NOT_STARTED"
    return dict(pages(rows, request.GET), asked=information_requests.waiting(person, at))


def pages(rows, query):
    completed = query.get("show") == "completed"
    groups = {(done, activity): [] for done in (True, False) for activity in (True, False)}
    for row in rows:
        done = row["status"] in ("COMPLETE", "STOPPED")
        groups[done, bool(row["activity"])].append(row)

    def section(activity, key, label):
        cards = groups[completed, activity]
        if completed:
            cards.sort(key=lambda r: (r["ended"] is not None, r["ended"]), reverse=True)
        elif activity:
            cards.sort(key=_active_key)
        else:
            cards.sort(key=lambda r: (r["due"] is None, r["due"], r["title"].casefold()))
        page = paging.page_list(cards, query, page_key=key + "_page", size_key=key + "_size",
                                anchor=key, label=label)
        return page if completed else dict(page, back="Previous", on="Next")

    return {"completed": completed,
            "projects": section(False, "projects", "Service Projects"),
            "activities": section(True, "activities", "service activities"),
            "other_projects": len(groups[not completed, False]),
            "other_activities": len(groups[not completed, True])}
