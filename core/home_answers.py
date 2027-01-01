import logging

from django.db.models import OuterRef, Subquery, Exists
from django.urls import reverse

from core.demonstration import private_ids
from core import home_notices, my_service, board_seats, meeting_agenda, models, service_projects, service_work
from src.intevia.services import _draft_snapshot, discussion, information_requests
from src.intevia.services._record_names import organisation_labels
from src.intevia.services.clock import database_now
from src.intevia.services.person_names import board_name_or_sql, shown_name_sql, vote_name_sql

log = logging.getLogger(__name__)


def _privacy(person):
    rows = discussion._rows("""
        SELECT p.actor_id, p.effective_at
          FROM public.core_livingorganism root
          JOIN public.core_privacyofficeact p ON p.act_uuid=public.privacy_501_pending(root.id)
          JOIN LATERAL public.privacy_501_seats(root.id,'INTEVIA_PRIVACY_COORDINATOR',public.intevia_clock_statement()) holder ON true
          JOIN public.core_organismmembership nominee ON nominee.id=p.nominee_id
         WHERE root.platform_root AND nominee.identity_id=%s
    """, [person.pk])
    if len(rows) != 1:
        return []
    names = service_projects.names([row["actor_id"] for row in rows])
    return [{"kind": "privacy", "by": names.get(row["actor_id"]) or "A member", "at": row["effective_at"],
             "url": reverse("privacy_office"),
             "title": "You have been asked to become the INTEVIA Privacy Coordinator"} for row in rows]


def _board(person, at):
    current_rule = models.GovernedRule.objects.filter(
        scope_kind="LIVING_ORGANISM", scope_organism_id=OuterRef("living_organism_id"),
        code="GOVERNANCE_CONSTITUTION").order_by("-version").values("rule_uuid")[:1]
    offers = list(models.BoardSeatOffer.objects.exclude(living_organism_id__in=private_ids(closed=True)).filter(
        membership__identity_id=person.pk, declined_at__isnull=True,
        seat_rule_uuid=Subquery(current_rule)).select_related("membership", "living_organism").order_by("offered_at", "pk"))
    # An offer outlives a membership. Somebody who left could not open its page.
    here = {row["id"] for row in discussion._rows("""
        SELECT m.id FROM public.core_organismmembership m WHERE m.id=ANY(%s)
           AND public.disc_member_state(m.living_organism_id,m.identity_id,%s) IN ('ACTIVE','PROBATIONARY','RESTRICTED','SUSPENDED')
    """, [[offer.membership_id for offer in offers], at])} if offers else set()
    offers = [offer for offer in offers if offer.membership_id in here]
    if not offers:
        return []
    organisations = {offer.living_organism_id for offer in offers}
    memberships = {offer.membership_id for offer in offers}
    circles = {}
    for org, pk in models.Circle.objects.filter(parent_organism_id__in=organisations, kind="GOVERNANCE").order_by("pk").values_list("parent_organism_id", "pk"):
        circles.setdefault(org, pk)
    ended = models.CircleParticipationEnd.objects.filter(participation_id=OuterRef("pk"), effective_at__lte=at)
    seated = set(models.CircleParticipation.objects.filter(
        circle_id__in=circles.values(), membership_id__in=memberships, seat_id__isnull=False
    ).annotate(ended=Exists(ended)).filter(ended=False).values_list("circle_id", "membership_id"))
    requests = list(models.CircleJoinRequest.objects.filter(
        circle_id__in=circles.values(), membership_id__in=memberships
    ).order_by("-pk").values("circle_id", "membership_id", "seat_rule_uuid", "seat_id", "recorded_at", "consent_reference"))
    labels = organisation_labels(owner_ids=organisations, cut=at)
    names = {row["id"]: row["name"] for row in discussion._rows(
        f"SELECT o.id, {board_name_or_sql('p.id', 'o.living_organism_id', shown_name_sql('p.id'))} AS name "
        "FROM public.core_boardseatoffer o JOIN public.core_identity p ON p.id=o.offered_by_id WHERE o.id=ANY(%s)",
        [[offer.pk for offer in offers]])}
    rows = []
    for offer in offers:
        circle = circles.get(offer.living_organism_id)
        if circle is None or (circle, offer.membership_id) in seated:
            continue
        key = board_seats._keys(offer, "REQUEST")["request_reference"]
        found = next((row for row in requests if row["circle_id"] == circle
            and row["membership_id"] == offer.membership_id and row["seat_rule_uuid"] == offer.seat_rule_uuid
            and row["seat_id"] == offer.seat_id and row["recorded_at"] >= offer.offered_at
            and (not row["consent_reference"].startswith("board-seat:") or row["consent_reference"] == key)), None)
        if found:
            continue
        rows.append({"kind": "board", "by": names.get(offer.pk) or "A member", "at": offer.offered_at,
            "url": reverse("board_seat_offer", args=[offer.living_organism.organism_id, offer.offer_uuid]),
            "title": "You have been offered a seat on the Board of " + labels[offer.living_organism_id][0]})
    return rows


def _accepted(person, at):
    # For the Organisation Coordinator: somebody accepted a seat, and is no trustee until it is confirmed. While Birth's own
    # offers stand nobody else says so.
    rows = []
    for organisation in models.LivingOrganism.objects.exclude(pk__in=private_ids(closed=True)).filter(
            pk__in=models.OrganismMembership.objects.filter(identity=person).values("living_organism_id")).filter(
            pk__in=models.BoardSeatOffer.objects.filter(declined_at__isnull=True).values("living_organism_id")):
        board = board_seats._board(organisation)
        if board is None or not board_seats._coordinator(organisation, person):
            continue
        taken = [(offer, request) for offer, request in board_seats._open_offers(organisation, board) if request is not None]
        if not taken:
            continue
        name = organisation_labels(owner_ids={organisation.pk}, cut=at)[organisation.pk][0]
        names = service_projects.names([offer.membership.identity_id for offer, _ in taken])
        rows += [{"kind": "seat-accepted", "at": request.recorded_at, "organisation": name, "line": "They are a trustee once you confirm it.",
                  "url": reverse("circle_page", args=[organisation.organism_id, board["circle"].circle_uuid]) + "#trustees",
                  "title": f"{names.get(offer.membership.identity_id) or 'A member'} accepted a seat on your Board"} for offer, request in taken]
    return rows


def _nominations(person, at):
    rows = discussion._rows(f"""
        SELECT n.effective_at AS at, lo.id AS owner_id, lo.organism_id AS organisation,
               circle.circle_uuid AS circle, n.thread_uuid AS thread,
               plan.value->>'place' AS place,
               {vote_name_sql('n.actor_id', 'n.organism_id', 'n.board_uuid')} AS nominated_by
          FROM public.core_identity reader
          JOIN public.auth_user account ON account.id=reader.credential_id AND account.is_active
          JOIN public.core_cqact n ON n.facts->>'person'=reader.identity_id::text AND n.operation='ELECT_NOMINATE'
          JOIN public.core_cqact called ON called.thread_uuid=n.thread_uuid AND called.board_uuid=n.board_uuid
               AND called.organism_id=n.organism_id AND called.operation='INITIATE'
               AND called.request->'attachment'->>'kind'='ELECTION'
          JOIN public.cq_phases phase ON phase.thread_uuid=n.thread_uuid AND phase.phase='PREPARATION' AND phase.deadline>%s
          JOIN public.core_discboard board ON board.board_uuid=n.board_uuid AND board.organism_id=n.organism_id
          JOIN public.core_livingorganism lo ON lo.id=board.organism_id
          JOIN public.core_circle circle ON circle.id=board.circle_id
          JOIN public.core_discthread topic ON topic.thread_uuid=n.thread_uuid
          JOIN public.disc_categories cat ON cat.category_uuid=topic.category_uuid AND cat.board_uuid=board.board_uuid
          JOIN public.discp_posts first ON first.thread_uuid=topic.thread_uuid AND first.post_number=1
          CROSS JOIN LATERAL (SELECT public.elect_plan(called.organism_id,called.board_uuid,
              called.request->'attachment',%s) AS value) plan
         WHERE NOT EXISTS(SELECT FROM demo_room d WHERE d.org=lo.id AND d.closed IS NOT NULL)
           AND reader.id=%s AND reader.credential_id=%s AND reader.access_state='active'
           AND n.actor_id<>reader.id AND NOT coalesce((n.facts->>'self_consent')::boolean,false)
           AND plan.value->>'type'='OFFICE' AND plan.value->>'place' IS NOT NULL
           AND public.disc_audience(board.organism_id,board.circle_id,reader.id,cat.access_level,%s)
           AND (public.disc_read_audience(board.organism_id,board.circle_id,reader.id,cat.access_level,%s)
                OR (circle.kind='GOVERNANCE' AND cat.access_level<>'COORDINATORS'
                    AND EXISTS(SELECT FROM public.core_cqact progress WHERE progress.thread_uuid=topic.thread_uuid
                        AND progress.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))
                    AND public.disc_audience(board.organism_id,NULL,reader.id,'MEMBERS',%s)))
           AND ((NOT first.coordinator_hidden AND (NOT first.author_hidden OR EXISTS(
                    SELECT FROM public.core_cqact progress WHERE progress.thread_uuid=topic.thread_uuid
                     AND progress.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))))
                OR public.disc_office(board.organism_id,board.circle_id,reader.id,%s) IS NOT NULL)
           AND NOT EXISTS (SELECT FROM public.core_cqact answer WHERE answer.thread_uuid=n.thread_uuid
                AND answer.operation IN ('ELECT_CONSENT','ELECT_WITHDRAW')
                AND answer.request->>'nomination'=n.act_uuid::text)
           AND NOT EXISTS (
                SELECT FROM public.core_contextualroleassignment assignment
                 WHERE assignment.assignment_uuid::text=n.facts->>'assignment'
                   AND ((SELECT count(*) FROM public.core_cqact used WHERE used.organism_id=n.organism_id
                         AND used.operation IN ('ELECT_NOMINATE','ELECT_CONSENT')
                         AND used.facts->>'assignment'=assignment.assignment_uuid::text)>1
                        OR (SELECT consent.action FROM public.core_officeappointmentconsent consent
                             WHERE consent.assignment_id=assignment.id AND greatest(consent.effective_at,consent.recorded_at)<=%s
                             ORDER BY consent.ordinal DESC LIMIT 1) IN ('DECLINE','WITHDRAW')))
        ORDER BY n.effective_at DESC,n.ordinal DESC
    """, [at, at, person.pk, person.credential_id, at, at, at, at, at])
    labels = organisation_labels(owner_ids={row["owner_id"] for row in rows}, cut=at) if rows else {}
    return [{"kind": "nomination", "by": row["nominated_by"] or "A member", "at": row["at"],
             "title": "You have been nominated as " + row["place"].replace("_", " ").title() + " of " + labels[row["owner_id"]][0],
             "url": reverse("discussion_topic", args=[row["organisation"], row["circle"], row["thread"]]) + "#candidates"}
            for row in rows]


def _reasons(person, at):
    from src.intevia.services import collective_voice
    return [{"kind": "reasons", "by": "The Board", "at": row["at"],
             "url": reverse("decision_reasons", args=(row["org"], row["circle"], row["thread"], row["result"])),
             "title": f"Record the reasons for {row['title']}"} for row in collective_voice.waiting_for(person.pk)]


def _look_again(person, at):
    from src.intevia.services import collective_voice
    from datetime import datetime, time, timezone
    return [{"kind": "look-again", "by": "The Board", "at": datetime.combine(row["again_on"], time.min, tzinfo=timezone.utc),
             "url": reverse("discussion_result", args=(row["org"], row["circle"], row["thread"], row["result"])) + "#look-again",
             "date_only": True, "title": f"Look again at {row['title']}"} for row in collective_voice.look_again_waiting_for(person.pk)]


def home_rows(request):
    from core import objective_pages, objective_vote
    person = getattr(request, "intevia_identity", None)
    if not person or not getattr(person, "pk", None) or getattr(person, "credential_id", None) != request.user.pk:
        return {"answers": {"items": [], "failed": False}}
    from src.intevia.services import library_public
    items, failed = [], False
    for reader in (_privacy, _board, _accepted, _nominations, _reasons, _look_again, service_work.waiting, my_service.waiting, information_requests.waiting, meeting_agenda.home_rows, objective_pages.waiting, objective_vote.waiting, library_public.waiting):
        try:
            with _draft_snapshot.home_read():
                rows = reader(person) if reader is _privacy else reader(person, database_now())
                items.extend(rows)
        except Exception as exc:
            log.warning("Home could not read questions awaiting an answer. %s", type(exc).__name__)
            failed = True
    return home_notices.page(request, person, items, failed)
