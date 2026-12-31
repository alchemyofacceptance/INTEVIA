"""Resolve current Curriculum authority inside the transaction that uses it."""

from dataclasses import asdict, dataclass
from uuid import UUID

from django.db import connections

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import _draft_snapshot
from src.intevia.services.circle_participation import LIVE_PLACES, coordinator_memberships
from src.intevia.services.clock import database_now
from src.intevia.services.education_course_authority import EducationCourseAuthorityDenied
from src.intevia.services.education_course_contract import EducationCourseAuthorityResponse
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism


class CourseRefused(EducationCourseAuthorityDenied):
    pass


def require(condition, message="Course unavailable."):
    if not condition:
        raise CourseRefused(message)


@dataclass(frozen=True)
class LearnerScope:
    credential: object
    identity: UUID
    epoch: int
    organisation: UUID


@dataclass(frozen=True)
class Scope(LearnerScope):
    circle: UUID


def active(alias, table, obj, at):
    with connections[alias].cursor() as cursor:
        cursor.execute("SELECT public.s015_fold_effective_state(%s,%s,%s,%s)",
                       [table, obj.pk, at, at])
        return cursor.fetchone()[0] == "ACTIVE"


def standing(alias, lo, actor, at):
    require(active(alias, "core_livingorganism", lo, at))
    member = models.OrganismMembership.objects.using(alias).filter(
        living_organism=lo, identity=actor, state="ACTIVE").first()
    require(member and active(alias, "core_organismmembership", member, at))
    return member


def people(alias, lo, circle, at, actor=None):
    with connections[alias].cursor() as cur:
        cur.execute(f"""WITH places AS ({LIVE_PLACES})
            SELECT participation_uuid FROM places WHERE circle_id=%(circle)s
              AND (%(anyone)s OR identity_id=%(person)s) LIMIT 1""",
                    dict(lo=lo.organism_id, at=at, known=at, circle=circle.pk,
                         anyone=actor is None, person=actor.pk if actor else 0))
        row = cur.fetchone()
        return row[0] if row else None


def own_circle_ids(alias, lo, circle_ids, at, actor):
    with connections[alias].cursor() as cur:
        cur.execute(f"""WITH places AS ({LIVE_PLACES})
            SELECT DISTINCT circle_id FROM places WHERE circle_id=ANY(%(circles)s)
              AND identity_id=%(person)s""",
                    dict(lo=lo.organism_id, at=at, known=at, circles=list(circle_ids), person=actor.pk))
        return {row[0] for row in cur.fetchall()}


def coordinated(alias, circle, at):
    """Whether this Circle counts as having a Coordinator, which its work on Courses needs. For any Circle: somebody
    is seated as its Coordinator. For a Board with nobody seated: somebody may act for it, its Chair or a stand-in
    (ruling XC3). Where somebody is seated on a Board, it does not ask whether anybody can act. It names nobody and
    gives nobody an office."""
    # A Board's Chair, or an Organisation Coordinator standing in, is its Coordinator with nobody seated (ruling XC3).
    if coordinator_memberships(alias, circle, at, at):
        return True
    if circle.kind != "GOVERNANCE":
        return False
    with connections[alias].cursor() as cursor:
        cursor.execute("""SELECT EXISTS (SELECT FROM public.core_circleparticipation p
                JOIN public.core_organismmembership m ON m.id=p.membership_id
                WHERE p.circle_id=%s
                  AND public.disc_office(m.living_organism_id,p.circle_id,m.identity_id,%s) IS NOT NULL)""",
                       [circle.pk, at])
        return cursor.fetchone()[0]


def operating(alias, lo, circle, at):
    """Refuses with CourseRefused unless the Circle belongs to this organisation, is active and counts as having a
    Coordinator (``coordinated``)."""
    require(circle.parent_organism_id == lo.pk and active(alias, "core_circle", circle, at))
    require(coordinated(alias, circle, at))


def participation(alias, lo, actor, circle, at):
    standing(alias, lo, actor, at)
    operating(alias, lo, circle, at)
    place = people(alias, lo, circle, at, actor)
    require(place)
    return f"circle:{circle.circle_uuid}:place:{place}"


def qualify(alias, lo, actor, circle):
    from .education_grant import delivery

    at = database_now(alias)
    proof = participation(alias, lo, actor, circle, at)
    bound = delivery(lo, circle, at, alias=alias)
    return f"{proof}:grant:{bound.reference.hex}:{bound.tier}"


def lock_remit(alias, lo):
    if not _draft_snapshot.active(alias):
        with connections[alias].cursor() as cursor:
            cursor.execute("SELECT reference FROM public.core_educationauthority "
                           "WHERE organisation_id=%s FOR UPDATE", [lo.pk])


def lock_organisation(scope, alias="default"):
    require(isinstance(scope, Scope) and type(scope.epoch) is int)
    require(getattr(scope.credential, "pk", None) is not None)
    require(all(type(k) is UUID for k in (scope.identity, scope.organisation, scope.circle)))
    return _lock_host(scope, alias)


def _lock_host(scope, alias):
    actor = _lock_actor(database_alias=alias, credential=scope.credential, unavailable=CourseRefused)
    require((actor.identity_id, actor.access_epoch) == (scope.identity, scope.epoch))
    # An unknown organisation is a refusal, not a lock error.
    require(models.LivingOrganism.objects.using(alias).filter(organism_id=scope.organisation).exists())
    _lock_registered_organism(alias, scope.organisation)
    lo = _draft_snapshot.rows(models.LivingOrganism.objects.using(alias)).filter(
        organism_id=scope.organisation).first()
    require(lo)
    lock_remit(alias, lo)
    return lo, actor


def _check_learner(scope):
    require(type(scope) is LearnerScope and type(scope.epoch) is int)
    require(getattr(scope.credential, "pk", None) is not None)
    require(type(scope.identity) is UUID and type(scope.organisation) is UUID)


def personal_date_scope(scope, alias, *, writing):
    _check_learner(scope)
    if writing:
        actor = _lock_actor(database_alias=alias, credential=scope.credential, unavailable=CourseRefused)
        require((actor.identity_id, actor.access_epoch) == (scope.identity, scope.epoch))
        # Protect standing against an organisation transition. No Education remit is exercised.
        with connections[alias].cursor() as cursor:
            cursor.execute("SELECT id FROM public.core_livingorganism WHERE organism_id=%s FOR SHARE",
                           [scope.organisation])
            require(cursor.fetchone())
    else:
        actor = models.Identity.objects.using(alias).filter(
            credential=scope.credential, credential__is_active=True, access_state=models.Identity.AccessState.ACTIVE,
            identity_id=scope.identity, access_epoch=scope.epoch).first()
        require(actor)
    lo = models.LivingOrganism.objects.using(alias).filter(organism_id=scope.organisation).first()
    require(lo)
    return lo, actor


def lock_scope(scope, alias="default", *, successor=None, learner=False):
    if learner:
        require(successor is None)
        # Admission may change shared capacity and policy use. Keep its registered lock.
        _check_learner(scope)
        lo, actor = _lock_host(scope, alias)
        return lo, actor, None
    lo, actor = lock_organisation(scope, alias)
    keys = [scope.circle]
    if successor is not None:
        require(type(successor) is UUID)
        keys.append(successor)
    locked = _draft_snapshot.rows(models.Circle.objects.using(alias)).filter(
        parent_organism=lo, circle_uuid__in=keys).order_by("pk")
    circle = {item.circle_uuid: item for item in locked}.get(scope.circle)
    require(circle)
    return lo, actor, circle


def head(anchor, alias="default"):
    return anchor.versions.using(alias).order_by("-number").first()


def lock_placed_authority(alias, actor, course_id, *, writing=False):
    # S014 has locked the actor. Take the organisation mutex before its Course row.
    placement = models.CoursePlacement.objects.using(alias).select_related(
        "introduced_in__curriculum__organisation").filter(course__course_id=course_id).first()
    if not placement:
        return None
    anchor = placement.introduced_in.curriculum
    lo = anchor.organisation
    _lock_registered_organism(alias, lo.organism_id)
    if writing:
        lock_remit(alias, lo)
        initial = head(anchor, alias)
        require(initial)
        _draft_snapshot.rows(models.Circle.objects.using(alias)).get(pk=initial.owner_id)
        _draft_snapshot.rows(models.Curriculum.objects.using(alias)).get(pk=anchor.pk)
        _draft_snapshot.rows(models.CoursePlacement.objects.using(alias)).get(pk=placement.pk)
    revision = head(anchor, alias)
    if not revision or not revision.entries.using(alias).filter(placement=placement).exists():
        from src.intevia.services.education_course_service import EducationCourseNotFound
        raise EducationCourseNotFound("course not found")
    if writing:
        require(revision.pk == initial.pk)
        proof = qualify(alias, lo, actor, revision.owner)
    else:
        proof = participation(alias, lo, actor, revision.owner, database_now(alias))
    return lo, revision.owner, proof, writing


def checked_result(alias, actor, placed, result):
    if placed is not None:
        lo, circle, proof, writing = placed
        fresh = (qualify(alias, lo, actor, circle) if writing else
                 participation(alias, lo, actor, circle, database_now(alias)))
        require(fresh == proof)
    return result


def check_locked_placement(alias, root, expected):
    # A first save can commit between discovery and the Course lock. Never take
    # the organisation mutex in reverse order or fall back to creator authority.
    if root is not None and expected is None:
        require(not models.CoursePlacement.objects.using(alias).filter(course=root).exists())


def removal_instant(placement, alias="default"):
    models.Course.objects.using(alias).select_for_update().get(pk=placement.course_id)
    return database_now(alias)


@dataclass(frozen=True)
class DefinitionAuthority:
    lo: object
    actor: object
    circle: object
    revision: object
    target: str
    action: object
    key: str
    digest: str

    def evaluate_course_definition(self, request):
        require(request.database_alias == "default" and request.action == self.action
                and request.target_fingerprint == self.target
                and request.request_reference == request.idempotency_key == self.key
                and (request.actor_pk, request.actor_identity_id, request.actor_access_epoch)
                == (self.actor.pk, self.actor.identity_id, self.actor.access_epoch))
        require(self.revision.owner_id == self.circle.pk
                and head(self.revision.curriculum).pk == self.revision.pk)
        proof = qualify("default", self.lo, self.actor, self.circle)
        return EducationCourseAuthorityResponse(**asdict(request), authority_reference=f"{proof}:{self.revision.lineage_reference}:{self.digest}")


def settings_route(lo, actor, *, presenting=False):
    from src.intevia.services.cq_voting_state import voting_enabled
    from src.intevia.services.organism_application_service import _effective_gateway_version

    at = database_now()
    member = standing("default", lo, actor, at)
    config = _effective_gateway_version("default", lo, OrganismAction.EFFECT_GOVERNANCE_CONFIGURATION, at)
    require(config and config.living_organism_id == lo.pk)
    required = False
    if voting_enabled("default", lo.pk, at, at):
        require(config.inherit_portal_cq_settings is False and config.require_cq_to_change_lo_settings is not None)
        required = config.require_cq_to_change_lo_settings
        if required and presenting:
            return True, f"settings:{config.version_uuid}:presenter:{member.membership_uuid}"
    with connections["default"].cursor() as cur:
        cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [lo.pk, actor.pk, at, at])
        office = cur.fetchone()[0]
    require(office is not None)
    return required, f"settings:{config.version_uuid}:office:{office}"


def unmanaged(lo, circle):
    at = database_now()
    require(circle.parent_organism_id == lo.pk)
    with connections["default"].cursor() as cur:
        cur.execute("SELECT public.s015_fold_effective_state('core_circle',%s,%s,%s)", [circle.pk, at, at])
        state = cur.fetchone()[0]
    return state == "CLOSED" or (state is not None and not people("default", lo, circle, at))
