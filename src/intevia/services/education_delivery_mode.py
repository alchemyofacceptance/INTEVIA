"""Check the delivery mode, the chosen Educator and who may release the Course."""
import logging
from datetime import date
from uuid import UUID

from django.db import connections

from .circle_participation import LIVE_PLACES
from .clock import database_now
from .education_circle_authority import head, require
from .education_grant import delivery
from .person_names import membership_label_sql


_POSTGRES_INTEGER_MAX = 2_147_483_647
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
            SELECT DISTINCT i.id, i.identity_id, {membership_label_sql("i.id", "m.id")} AS name, p.participation_uuid
            FROM places p
            JOIN core_organismmembership m ON m.id=p.membership_id AND m.state='ACTIVE'
            JOIN core_identity i ON i.id=p.identity_id AND i.access_state='active'
            JOIN auth_user u ON u.id=i.credential_id AND u.is_active
            WHERE p.circle_id=%(circle)s AND (%(all)s OR i.identity_id=%(person)s)
              AND public.s015_fold_effective_state('core_circle',p.circle_id,%(at)s,%(known)s)='ACTIVE'
              AND public.s015_fold_effective_state('core_livingorganism',m.living_organism_id,%(at)s,%(known)s)='ACTIVE'
            ORDER BY name, i.id, p.participation_uuid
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


def check_offer(condition, cause, *, operation="Course offer"):
    if not condition:
        logging.getLogger(__name__).warning("%s refused: %s", operation, cause)
        require(False, cause)


def estimate(days, *, required=False, operation="Course estimate"):
    check_offer((days is None and not required) or (type(days) is int and 0 < days <= _POSTGRES_INTEGER_MAX),
                "Enter the estimated duration in whole days above zero.", operation=operation)
    return days


def availability(detail, opens_on, available_until, *, operation="Course release"):
    own = detail.delivery_mode == SELF
    days = estimate(detail.estimated_duration_days, required=own, operation=operation)
    if own:
        check_offer(type(opens_on) is date, "Enter the date enrolment opens.", operation=operation)
        check_offer(available_until is None or
                    (type(available_until) is date and opens_on <= available_until),
                    "Choose an available-until date on or after enrolment opens.", operation=operation)
        latest_start = available_until or opens_on
        check_offer(days < (date.max - latest_start).days, "Choose a duration that fits the calendar.",
                    operation=operation)
    else:
        check_offer(opens_on is None and available_until is None, "Set class dates when scheduling.", operation=operation)
    return (days, opens_on.isoformat() if opens_on else None,
            available_until.isoformat() if available_until else None)
