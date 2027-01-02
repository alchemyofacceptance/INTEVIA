"""Requests to join a Circle, on or off: one entry in the Circle's own chain for each change (direction 743)."""

from uuid import uuid5

from django.db import connection, transaction
from django.urls import reverse

from core import models
from src.intevia.services import circle_applications, circle_commands, committee_refresh, discussion
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_participation import CircleAccessRefused
from src.intevia.services.person_names import shown_name_sql

ACTION, ON, OFF = "SET_REQUESTS", "requests:on", "requests:off"


def are_on(circle, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.circle_requests_on(%s,NULL,%s)", [circle, at])
        return cursor.fetchone()[0]


def office(circle, person, at):
    # The Circle Coordinator's own office, in a committee too. A Board has no such page.
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT CASE WHEN c.kind='GENERIC' THEN public.circle_current_office(c.id,%(p)s,%(t)s,%(t)s)
                        ELSE public.u4j_office(c.id,%(p)s,%(t)s,%(t)s) END
              FROM public.core_circle c WHERE c.id=%(c)s AND c.kind<>'GOVERNANCE'""", {"c": circle, "p": person, "t": at})
        return (cursor.fetchone() or [None])[0]


def standing(owner, at):
    # The organisation's Policy, who holds the power at this moment, and whether its Board can vote.
    with connection.cursor() as cursor:
        cursor.execute("""SELECT public.circle_requests_policy(%(o)s,%(t)s), public.circle_requests_decider(%(o)s,%(t)s),
                          public.circle_requests_board(%(o)s,%(t)s), (public.circle_requests_version(%(o)s,%(t)s)).act_uuid""",
                       {"o": owner, "t": at})
        return dict(zip(("policy", "decider", "board", "version"), cursor.fetchone()))


def ordinary(circle):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.circle_requests_ordinary(%s)", [circle])
        return cursor.fetchone()[0]


def newest(circle):
    return models.CircleStateEvent.objects.filter(circle=circle, action=ACTION).order_by("-sequence").values_list("event_uuid", flat=True).first()


def may_turn(circle, person, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.circle_requests_office(%s,%s,%s,%s)", [circle, person, at, at])
        return cursor.fetchone()[0]


def board(owner, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT c.circle_uuid FROM public.core_circle c WHERE c.id=public.cq3_board(%s,%s,%s)", [owner, at, at])
        return (cursor.fetchone() or [None])[0]


def is_organisation_coordinator(owner, person, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL", [owner, person, at, at])
        return cursor.fetchone()[0]


def on_the_board(owner, person, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.disc_audience(%s,public.cq3_board(%s,%s,%s),%s,'MEMBERS',%s)", [owner, owner, at, at, person, at])
        return bool(cursor.fetchone()[0])


def open_vote(owner, circle_uuid, kind="CIRCLE_REQUESTS"):
    # The Topic of a vote on this very question that has not ended.
    rows = discussion._rows("""
        SELECT i.thread_uuid FROM public.core_cqact i JOIN public.cq_phases h ON h.thread_uuid=i.thread_uuid
         WHERE i.organism_id=%s AND i.operation='INITIATE' AND i.request#>>'{attachment,kind}'=%s
           AND i.request#>>'{attachment,spec,circle}' IS NOT DISTINCT FROM %s AND h.phase IN ('PREPARATION','CLARITY','VOTING')
         ORDER BY i.ordinal DESC LIMIT 1""", [owner, kind, circle_uuid and str(circle_uuid)])
    return rows[0]["thread_uuid"] if rows else None


def put_to_board(*, credential, org, key, title, choice, predecessor, circle=None):
    from src.intevia.services import cq

    return put_attachment(credential=credential, org=org, key=key, title=title, attachment=cq.circle_requests_attachment(
        organism_uuid=org, predecessor=predecessor, choice=choice, circle_uuid=circle))


def put_attachment(*, credential, org, key, title, attachment):
    # Start the Board's Suggestion and put it forward, as every small decision of the Board begins. Returns the Topic's address.
    from src.intevia.services import cq, discussion_posts

    with transaction.atomic():
        actor, owner, at, state = navigation._admitted_scope(credential, org)
        place = board(owner, at) if state == "ACTIVE" and on_the_board(owner, actor.pk, at) else None
        if place is None:
            raise discussion.DiscussionUnavailable()
        route = {"credential": credential, "organism_uuid": org, "circle_uuid": place}
        discussion.ensure_board(**route, request_uuid=uuid5(key, "board"))
        category = next((row["category_uuid"] for row in discussion.board_categories(**route)["categories"]
                         if row["functional_code"] == "DISCUSSION" and row["can_start_topic"]), None)
        if category is None:
            raise discussion.DiscussionUnavailable()
        topic = discussion_posts.start_topic(**route, category_uuid=category, thread_uuid=uuid5(key, "topic"), post_uuid=uuid5(key, "post"),
                                             request_uuid=uuid5(key, "open"), topic_type="SUGGESTION", title=title[:90], markdown=attachment["text"])
        cq.put_forward(**route, thread_uuid=topic["thread"], version_uuid=topic["version"], request_uuid=key, attachment=attachment)
        return reverse("discussion_topic", args=[org, place, topic["thread"]])


def policy_path(owner, at):
    return discussion._rows(f"""
        SELECT i.facts->'domain_plan'->>'choice' AS choice, i.effective_at AS at, i.operation='IMPLEMENT' AS voted,
               {shown_name_sql('i.actor_id')} AS name
          FROM public.core_cqact i WHERE i.organism_id=%s AND i.operation IN ('IMPLEMENT','CIRCLE_REQUESTS')
           AND i.facts->'domain_plan'->>'domain'='CIRCLE_REQUESTS' AND i.facts->'domain_plan'->>'circle' IS NULL
           AND i.recorded_at<=%s ORDER BY i.ordinal DESC""", [owner, at])


def organisation_coordinators(owner, at):
    rows = discussion._rows(f"""
        SELECT {shown_name_sql('m.identity_id')} AS name FROM public.core_organismmembership m
         WHERE m.living_organism_id=%s AND public.circle_lo_office(m.living_organism_id,m.identity_id,%s,%s) IS NOT NULL
         ORDER BY m.id""", [owner, at, at])
    return [row["name"] for row in rows]


def path(circle, at):
    # Each change, newest first, with how many requests waited at that moment, and the Circle's birth last.
    return discussion._rows(f"""
        SELECT e.action, e.evidence_reference='{ON}' AS is_on, e.effective_at AS at,
               {shown_name_sql('e.enterer_identity_id')} AS name, e.actor_state='NONE' AS voted,
               (SELECT count(*) FROM public.core_circlejoinrequest q
                 WHERE e.action='{ACTION}' AND q.circle_id=e.circle_id AND q.initiated_by='CIRCLE_MEMBER' AND q.recorded_at<=e.recorded_at
                   AND NOT EXISTS (SELECT FROM public.core_circleadmissiondecision d WHERE d.request_id=q.id AND d.recorded_at<=e.recorded_at)
               ) AS waiting
          FROM public.core_circlestateevent e
         WHERE e.circle_id=%s AND e.recorded_at<=%s AND (e.action='{ACTION}' OR e.sequence=1)
         ORDER BY e.sequence DESC""", [circle, at])


def turn(*, credential, org, circle, on, anchor):
    # Turn requests on or off. Returns "done", or why not: "lost", "already", "stale" or "closed".
    from core import home_notices

    with committee_refresh.atomic(CircleAccessRefused):
        actor, owner, at, state = navigation._admitted_scope(credential, org)
        scope = circle_applications._scope(actor, owner, at, circle) if state == "ACTIVE" else None
        office = scope and may_turn(scope.circle, actor.pk, at)
        if not office:
            return "lost"
        ref = ON if on else OFF
        prior = models.CircleStateEvent.objects.filter(event_uuid=anchor).first()
        if prior is not None:
            same = (prior.circle_id, prior.actor_id, prior.action, prior.evidence_reference) == (scope.circle, actor.pk, ACTION, ref)
            return "done" if same and are_on(scope.circle, at) is on else "stale"
        if not scope.active:
            return "closed"
        if are_on(scope.circle, at) is on:
            return "already"
        row = models.Circle.objects.get(pk=scope.circle)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.circle_office_decision(%s,%s,%s,%s,%s)",
                           [office, circle, ACTION + ":" + ref, actor.pk, actor.pk])
            source, = cursor.fetchone()
        circle_commands.write_event("default", row, actor, ACTION, "ACTIVE", source, ref, anchor, at)
        home_notices.tell("requests", models.CircleStateEvent.objects.values_list("pk", flat=True).get(event_uuid=anchor))
        return "done"
