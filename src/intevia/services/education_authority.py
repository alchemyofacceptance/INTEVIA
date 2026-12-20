"""Record who may deliver Courses and check how many Course places a release or schedule uses."""
import json
from dataclasses import dataclass
from uuid import UUID

from django.db import IntegrityError, connection, connections, transaction

from core import models
from src.intevia.services import _draft_snapshot, circle_commands
from src.intevia.services.circle_participation import people_in_places
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import (
    CourseRefused, Scope, lock_organisation, operating, require, standing,
)


@dataclass(frozen=True)
class Proposal:
    chair: UUID
    purpose: str
    power: str = "DELIVERY"
    forming: bool = False
    prior_delivery: UUID | None = None
    prior_settings: UUID | None = None


@dataclass(frozen=True)
class DecisionPreview:
    actor: UUID
    epoch: int
    words: str
    snapshot: str
    office: UUID | None
    chair_office: UUID | None
    places: int
    warning: str
    refusal: str


@dataclass(frozen=True)
class Receipt:
    decision: UUID
    version: int


_REFRESH = "The decision has changed. Check the latest details before confirming."
_SUBSCRIBE = "Open Organisation settings to review your subscription."


def _one(sql, args):
    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchone()


def _read(lo, at, alias="default"):
    with connections[alias].cursor() as cursor:
        cursor.execute("SELECT public.education_current(%s,%s,%s)::text", [lo.pk, at, at])
        raw, = cursor.fetchone()
    require(raw, "We can’t confirm who decides these settings. Changes are paused.")
    return json.loads(raw)


def _admit(scope):
    lo, actor = lock_organisation(scope)
    circle = _draft_snapshot.rows(models.Circle.objects.all()).filter(
        parent_organism=lo, circle_uuid=scope.circle).first()
    at = database_now()
    standing("default", lo, actor, at)
    return lo, actor, circle, at


@transaction.atomic
def current(scope: Scope):
    lo, _, _, at = _admit(scope)
    return _read(lo, at)


def _shape(scope, proposal):
    require(type(proposal) is Proposal and type(proposal.chair) is UUID
            and type(proposal.forming) is bool and type(proposal.purpose) is str
            and proposal.purpose == proposal.purpose.strip() and 0 < len(proposal.purpose) <= 240
            and proposal.purpose.isprintable()
            and proposal.power in ("DELIVERY", "SETTINGS", "BOTH", "DEFAULT", "RECLAIM")
            and all(key is None or type(key) is UUID for key in
                    (proposal.prior_settings, proposal.prior_delivery)),
            "Check the Circle, Coordinator, scope and reason.")
    return [scope.circle, proposal.chair, proposal.power, proposal.purpose,
            proposal.forming, proposal.prior_delivery, proposal.prior_settings]


def _wording(scope, proposal):
    words, = _one("SELECT public.education_motion(%s,%s,%s,%s,%s,%s,%s,%s)",
                  [scope.organisation, *_shape(scope, proposal)])
    return words


def _preview(scope, proposal, lo, actor, circle, at):
    words = _wording(scope, proposal)
    state = _read(lo, at)
    route = state["authority"]["route"]
    chair_office = office = None
    if proposal.forming:
        require(not circle and proposal.chair == scope.identity and route != "BOARD",
                "The proposed Coordinator must open the new Circle.")
    else:
        require(circle)
        operating("default", lo, circle, at)
        row = _one("""SELECT (public.disc_office(%s,%s,i.id,%s)->>'reference')::uuid
                      FROM public.core_identity i WHERE i.identity_id=%s""",
                   [lo.pk, circle.pk, at, proposal.chair])
        require(row and row[0], "Choose a current Coordinator of this Circle.")
        chair_office = row[0]
    if route == "COORDINATOR":
        office, = _one("SELECT public.circle_lo_office(%s,%s,%s,%s)", [lo.pk, actor.pk, at, at])
        require(office, "Ask the Organisation Coordinator to make this decision.")
    grants = state["grants"]
    taking = proposal.power in ("DELIVERY", "BOTH")
    previous = {UUID(g["decision"]) for g in grants.values()}
    if proposal.prior_delivery:
        require(taking and proposal.prior_delivery in previous, _REFRESH)
    if taking and str(scope.circle) in grants:
        require(proposal.prior_delivery == UUID(grants[str(scope.circle)]["decision"]),
                "This Circle already has permission to deliver Courses.")
    if route != "BOARD":
        require(proposal.power == "DELIVERY", "This decision belongs to the Board.")
    if proposal.power in ("SETTINGS", "BOTH", "RECLAIM"):
        require(state["settings"].get("decision") ==
                (str(proposal.prior_settings) if proposal.prior_settings else None), _REFRESH)
    else:
        require(proposal.prior_settings is None, _REFRESH)
    if proposal.power in ("DEFAULT", "RECLAIM"):
        require(str(scope.circle) == state["authority"].get("holder"), _REFRESH)
    places = len(grants) + int(taking) - int(proposal.prior_delivery is not None)
    tier = state["package"]["tier"]
    warning = refusal = ""
    if taking and tier == "FREE" and proposal.prior_delivery and str(scope.circle) in grants:
        places = 1
    if taking and places > 1:
        if tier == "FREE":
            refusal = "The free plan covers one delivering Circle. " + _SUBSCRIBE
        elif tier == "BETA" and places > len(grants):
            warning = (f"This would authorise {places} delivering Circles. The free plan covers one. "
                       "Additional Circles are included during Beta.")
    return DecisionPreview(scope.identity, scope.epoch, words, json.dumps(state, sort_keys=True),
                           office, chair_office, places, warning, refusal)


@transaction.atomic
def prepare_decision(scope, proposal):
    return _preview(scope, proposal, *_admit(scope))


def _record(scope, proposal, request, preview, source):
    lo, actor, circle, at = _admit(scope)
    args = [lo.pk, actor.pk, scope.epoch, request, *_shape(scope, proposal), source]
    prior = _one("""SELECT reference,ordinal,organisation_id,actor_id,actor_epoch,request,target,chair,
                           scope,purpose,forming,prior_delivery,prior_settings,source_act
                    FROM public.core_educationdecision WHERE actor_id=%s AND request=%s""",
                 [actor.pk, request])
    if prior:
        require(list(prior[2:]) == args, "This request was used for a different decision.")
        return Receipt(*prior[:2])
    fresh = _preview(scope, proposal, lo, actor, circle, at)
    require(fresh == preview, _REFRESH)
    require(not fresh.refusal, fresh.refusal)
    state = json.loads(fresh.snapshot)
    route = state["authority"]["route"]
    if route == "MEMBERS":
        row = _one("SELECT public.education_members(%s,%s,%s,%s) IS NOT NULL",
                   [lo.pk, source, fresh.words, at])
        require(row[0], "A carried membership vote must approve this exact proposal.")
    elif route == "BOARD" and proposal.power in ("DELIVERY", "BOTH", "SETTINGS"):
        row = _one("SELECT public.education_board(%s,%s,%s,%s,%s,%s,%s) IS NOT NULL",
                   [lo.pk, state["authority"]["board"], source, circle.pk,
                    fresh.chair_office, fresh.words, at])
        require(row[0], "A live Board Policy must name this Circle, Coordinator and power.")
    elif proposal.power != "RECLAIM":
        require(source is None, _REFRESH)
    with connection.cursor() as cursor:
        cursor.execute("""INSERT INTO public.core_educationauthority(organisation_id)
                          SELECT %s WHERE NOT EXISTS (SELECT FROM public.core_educationauthority
                                                      WHERE organisation_id=%s)""", [lo.pk, lo.pk])
        cursor.execute("""INSERT INTO public.core_educationdecision
            (organisation_id,actor_id,actor_epoch,request,target,chair,scope,purpose,
             forming,prior_delivery,prior_settings,source_act,preview)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING reference,ordinal""",
                       [*args, fresh.snapshot])
        receipt = Receipt(*cursor.fetchone())
    if proposal.forming:
        circle_commands.form(credential=scope.credential, organism_uuid=scope.organisation,
                             circle_uuid=scope.circle, kind="GENERIC",
                             purpose=proposal.purpose, request_uuid=request)
    return receipt


def decide(scope, proposal, *, request, preview, source=None):
    require(not _draft_snapshot.active() and type(request) is UUID
            and type(preview) is DecisionPreview and (source is None or type(source) is UUID))
    try:
        with transaction.atomic():
            return _record(scope, proposal, request, preview, source)
    except IntegrityError as error:
        if getattr(error.__cause__, "sqlstate", None) not in ("23505", "23514", "23503"):
            raise
        raise CourseRefused("The Education decision could not be confirmed. Check its source and scope.") from None


@dataclass(frozen=True)
class Places:
    curriculum: UUID
    head: str
    course: UUID
    action: str
    evidence: str
    used: int
    proposed: int
    warning: str
    refusal: str


def _consequence(tier, action, used, proposed):
    if tier in ("SUBSCRIBER", "ROOT"):
        return "", ""
    adding = proposed > used
    if adding and proposed > 3 and tier == "FREE":
        return "", "The free plan covers three Course places per curriculum. " + _SUBSCRIBE
    if adding and proposed > 3 and tier == "BETA":
        verb = "Releasing this Course" if action == "RELEASE" else "Scheduling this run"
        place = "a fourth place" if proposed == 4 else f"place {proposed}"
        return (f"{verb} would use {place}. The free plan covers three. "
                "Additional places are included during Beta."), ""
    return "", ""


def _facts(query, *columns):
    from src.intevia.services.education_release_reads import _committed

    rows = list(_committed(query).order_by("pk").values_list(*columns))
    require(len(rows) == query.count(), "Finish the previous change before checking places.")
    return rows


def project_locked(lo, actor, circle, anchor, course, action, at, *, alias="default"):
    require(action in ("RELEASE", "EDUCATOR_LED", "SELF_DELIVERED") and type(course) is UUID)
    require(circle and anchor and anchor.organisation_id == lo.pk)
    standing(alias, lo, actor, at)
    operating(alias, lo, circle, at)
    require(actor.identity_id in people_in_places(alias, lo, [circle.circle_uuid], at, at))
    from .education_grant import delivery
    state = _read(lo, at, alias)
    delivery(lo, circle, at, alias=alias, state=state).matches(anchor)
    versions = models.CurriculumVersion.objects.using(alias).filter(curriculum=anchor)
    latest = versions.order_by("-number").first()
    require(latest and latest.owner_id == circle.pk, "Check the Circle and curriculum.")
    require(_facts(versions.filter(pk=latest.pk), "id"))
    entries = models.CurriculumCourse.objects.using(alias).filter(revision=latest)
    places = dict(_facts(entries, "placement_id", "placement__course__course_id"))
    require(len(places) == latest.course_count and course in places.values(), _REFRESH)
    require(not models.CourseRemoval.objects.using(alias).filter(placement_id__in=places).exists(), _REFRESH)
    # Rebuild usage from the current list of stable Course identities. Do not
    # bound release or run history by the current revision or the last removal.
    releases = models.CourseRelease.objects.using(alias).filter(placement__course__course_id__in=places.values(),
        placement__introduced_in__curriculum=anchor)
    history = dict(_facts(releases, "id", "placement__course__course_id"))
    runs = models.ScheduledCourse.objects.using(alias).filter(starting_release_id__in=history, delivery_mode="EDUCATOR_LED")
    led = _facts(runs, "id", "starting_release_id")
    counts = dict.fromkeys(history.values(), 0)
    for _, release in led:
        counts[history[release]] += 1
    used = sum(max(1, value) for value in counts.values())
    if action == "RELEASE":
        extra = int(course not in counts)
    else:
        require(course in counts, "Release this Course before scheduling it.")
        extra = int(action == "EDUCATOR_LED" and counts[course] >= 1)
    tier = state["package"]["tier"]
    warning, refusal = _consequence(tier, action, used, used + extra)
    proof = json.dumps([state, str(actor.identity_id), actor.access_epoch, str(circle.circle_uuid),
                        sorted(history), sorted((str(key), n) for key, n in counts.items())
                        if action == "EDUCATOR_LED" else None], sort_keys=True)
    return Places(anchor.curriculum_uuid, latest.lineage_reference, course, action, proof,
                  used, used + extra, warning, refusal)


@transaction.atomic
def preview_places(scope, *, curriculum, course, action):
    require(type(curriculum) is UUID)
    lo, actor, circle, _ = _admit(scope)
    anchor = _draft_snapshot.rows(models.Curriculum.objects.all()).filter(
        organisation=lo, curriculum_uuid=curriculum).first()
    at = database_now()
    standing("default", lo, actor, at)
    return project_locked(lo, actor, circle, anchor, course, action, at)


def confirm_places(scope, *, curriculum, course, action, preview):
    # The caller owns the transaction, checks its own receipt first and writes
    # before leaving it. A quota check never issues a transferable reservation.
    require(connection.in_atomic_block and not _draft_snapshot.active())
    fresh = preview_places(scope, curriculum=curriculum, course=course, action=action)
    require(type(preview) is Places and fresh == preview, _REFRESH)
    require(not fresh.refusal, fresh.refusal)
    return fresh

