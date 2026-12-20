"""Check the delivery mode, the chosen Educator and who may release the Course."""
from uuid import UUID

from django.db import connections

from .circle_participation import LIVE_PLACES
from .clock import database_now
from .education_circle_authority import head, require
from .education_grant import delivery


LED = "EDUCATOR_LED"
SELF = "SELF_DELIVERED"
LABELS = {LED: "Educator-led", SELF: "Self-led"}
CHOOSE = "Choose a current member of this Circle."
OFFICE = "Ask your Circle Coordinator to release this Course."
MODE = "Choose Educator-led or Self-led before release."
REMOVE = "Remove the Educator for a self-led Course."


def candidates(lo, circle, at, *, alias="default", person=None):
    # Tie the active projection to the very membership that holds the place.
    with connections[alias].cursor() as cursor:
        cursor.execute(f"""
            WITH places AS ({LIVE_PLACES})
            SELECT DISTINCT i.id, i.identity_id, i.display_name, p.participation_uuid
            FROM places p
            JOIN core_organismmembership m ON m.id=p.membership_id AND m.state='ACTIVE'
            JOIN core_identity i ON i.id=p.identity_id AND i.access_state='active'
            JOIN auth_user u ON u.id=i.credential_id AND u.is_active
            WHERE p.circle_id=%(circle)s AND (%(all)s OR i.identity_id=%(person)s)
              AND public.s015_fold_effective_state('core_circle',p.circle_id,%(at)s,%(known)s)='ACTIVE'
              AND public.s015_fold_effective_state('core_livingorganism',m.living_organism_id,%(at)s,%(known)s)='ACTIVE'
            ORDER BY i.display_name, i.id, p.participation_uuid
        """, dict(lo=lo.organism_id, circle=circle.pk, at=at, known=at,
                  all=person is None, person=person))
        return cursor.fetchall()


def choice(lo, circle, mode, person, at, *, alias="default", release=False):
    require(type(mode) is str and (mode in LABELS or (mode == "" and not release)), MODE)
    if person is None:
        require(not release or mode != LED, CHOOSE)
        return None, None
    require(mode != SELF, REMOVE)
    require(mode == LED, MODE)
    require(type(person) is UUID, CHOOSE)
    rows = candidates(lo, circle, at, alias=alias, person=person)
    require(len(rows) == 1, CHOOSE)
    return rows[0][0], rows[0][3]


def office(alias, place, actor, circle, at):
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT public.edu_clear_office(%s,%s,%s),
                   public.disc_office(%s,%s,%s,%s)->>'reference'
        """, [place.pk, actor.pk, at, circle.parent_organism_id, circle.pk, actor.pk, at])
        owning, seat = cursor.fetchone()
    require(owning == circle.circle_uuid and seat, OFFICE)
    return seat


def release_context(alias, place, actor, detail):
    anchor = place.introduced_in.curriculum
    lo = anchor.organisation
    current = head(anchor, alias)
    require(current and current.entries.using(alias).filter(placement=place).exists())
    circle = current.owner
    at = database_now(alias)
    bound = delivery(lo, circle, at, alias=alias)
    bound.matches(anchor)
    seat = office(alias, place, actor, circle, at)
    person = detail.educator.identity_id if detail.educator_id else None
    pk, participation = choice(lo, circle, detail.delivery_mode, person, at, alias=alias, release=True)
    require(pk == detail.educator_id and detail.placement_id == place.pk, CHOOSE)
    return (bound.reference, circle.circle_uuid, seat, detail.delivery_mode,
            person, participation, detail.payload_fingerprint)
