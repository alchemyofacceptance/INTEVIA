"""Course dates for already authorised acceptances.

sc_taking_state and taking_states grant no access, take no row locks and
write nothing. Supply the owning connection and an aware INTEVIA Clock cut.
Do not expose the internal causes or any reading without independent checks.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.db import Error, connections
from django.utils.timezone import is_aware

from core import models
from .education_calendar import opening, zone_info
from .education_circle_authority import CourseRefused, require
from .education_delivery_mode import LED, SELF, availability, estimate


_log = logging.getLogger(__name__)
_UNKNOWN = "The Course dates need review."
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class LaunchPolicy:
    multiplier: int
    source: str


DEFAULT_POLICY = LaunchPolicy(3, "DEFAULT")


class UnclearTaking(CourseRefused):
    pass


def _review(error, *, history=False):
    cause = getattr(error, "__cause__", None)
    _log.warning("Course dates refused. Preserve the record for Governor review. %s %s",
                 type(error).__name__, getattr(getattr(cause, "diag", None), "constraint_name", None) or
                 (str(error) if isinstance(error, CourseRefused) else "invalid calendar or stored data"))
    # Only a known plan or calendar problem can be isolated during departure.
    constraint = getattr(getattr(cause, "diag", None), "constraint_name", None)
    if history and (isinstance(error, (CourseRefused, ValueError, OverflowError)) or
                    constraint in ("sc_date_cut", "sc_date_plan", "sc_date_class", "sc_date_personal")):
        raise UnclearTaking(_UNKNOWN) from None
    raise CourseRefused(_UNKNOWN) from None


def civil_day(at, zone):
    require(isinstance(at, datetime) and is_aware(at), "An aware Course clock reading is required.")
    return at.astimezone(zone_info(zone)).date()


def acceptance_dates(offer, release, at, *, policy=None):
    # For the locked admission writer. Policy is an authoritative input, never a form value.
    try:
        return _plan(offer, release, at, policy)
    except (CourseRefused, ValueError, OverflowError, TypeError) as error:
        _review(error)


def _plan(offer, release, at, policy):
    detail = release.definition.detail
    zone = offer.calendar_zone
    require(zone and detail.delivery_mode == offer.delivery_mode
            and offer.starting_release.placement_id == release.placement_id == detail.placement_id,
            "Release and calendar must agree.")
    day = civil_day(at, zone)
    days = estimate(detail.estimated_duration_days, required=offer.delivery_mode == SELF,
                    operation="Course enrolment")
    require(type(offer.opens_on) is date and at >= opening(offer.opens_on, zone), "Check enrolment opening.")
    fields = dict(calendar_zone=zone, recorded_at=at, accepted_on=day, duration_days=days)
    if offer.delivery_mode == SELF:
        availability(detail, offer.opens_on, offer.available_until, operation="Course launch")
        require(offer.available_until is None or day <= offer.available_until, "The Course offer has closed.")
        require(type(policy) is LaunchPolicy and type(policy.multiplier) is int
                and 1 <= policy.multiplier <= 2_147_483_647
                and type(policy.source) is str and policy.source.strip() and "\x00" not in policy.source
                and (policy.source != DEFAULT_POLICY.source or policy == DEFAULT_POLICY),
                "Check the adopted Course duration policy.")
        outer = day + timedelta(days=days * policy.multiplier)
        # Even a move to the last permitted day must leave the full notice and exclusive boundary.
        opening(outer + timedelta(days=28), zone)
        expected = day + timedelta(days=days)
        opening(expected + timedelta(days=28), zone)
        return fields | dict(original_expected=expected, outer_day=outer, multiplier=policy.multiplier,
                             policy_source=policy.source)
    require(offer.delivery_mode == LED and policy is None and type(offer.starts_on) is date
            and type(offer.ends_on) is date and offer.starts_on <= offer.ends_on
            and offer.starts_at == opening(offer.starts_on, zone)
            and offer.ends_at == opening(offer.ends_on + _DAY, zone)
            and day <= offer.ends_on, "Check the class calendar.")
    expected = offer.starts_on + timedelta(days=days) if days is not None else None
    return fields | dict(planned_start=offer.starts_on, scheduled_last=offer.ends_on,
                         original_expected=expected)


@dataclass(frozen=True)
class TakingState:
    taking: UUID
    mode: str
    zone: str | None
    release: UUID
    version: str
    accepted_on: date | None
    planned_start: date | None
    scheduled_last: date | None
    duration_days: int | None
    original_expected: date | None
    outer_day: date | None
    policy_source: str | None
    multiplier: int | None
    status: str
    phase: str
    expected_on: date | None
    final_on: date | None
    ends_at: datetime
    last_day: date | None
    cause: str | None
    boundary: str
    moves: int | None
    earliest_on: date | None
    latest_on: date | None
    actual_start: datetime | None
    actual_end: date | None
    end_observed: bool
    frozen_moves: int | None

    @property
    def prior_day(self):
        if self.phase == "CLASS":
            return self.scheduled_last
        return self.final_on if self.phase == "FIXED" else self.expected_on


# A single statement, including the event fold and knowledge of the end observation.
_READ = """
SELECT e.id, d.delivery_mode, e.calendar_zone, r.reference, v.lineage_reference,
       e.accepted_on, e.planned_start, e.scheduled_last, e.duration_days, e.original_expected,
       e.outer_day, e.policy_source, e.multiplier, s.*, o.id IS NOT NULL, o.move_count,
       d.opens_on, d.available_until
FROM public.core_courseenrolment e
JOIN public.core_scheduledcourse d ON d.id=e.delivery_id
JOIN public.core_courserelease r ON r.id=e.accepted_release_id
JOIN public.core_courseversion v ON v.id=r.definition_id
CROSS JOIN LATERAL public.sc_taking_state(e, %s) s
LEFT JOIN public.core_coursedateobservation o ON o.taking_id=e.id AND o.endpoint='END'
    AND o.recorded_at<=%s AND o.effective_at<=%s
WHERE e.id=ANY(%s::uuid[])
"""


def taking_states(takings, as_of, *, alias="default"):
    try:
        ids = tuple(takings)
        require(all(type(k) is UUID for k in ids), "Check the Course taking references.")
        require(isinstance(as_of, datetime) and is_aware(as_of), "An aware Course clock reading is required.")
        if not ids:
            return ()
        with connections[alias].cursor() as cursor:
            cursor.execute(_READ, [as_of, as_of, as_of, list(ids)])
            rows = cursor.fetchall()
        by_id = {}
        for row in rows:
            state = TakingState(*row[:-2])
            if state.phase != "HISTORY":
                if state.mode == SELF:
                    detail = SimpleNamespace(delivery_mode=SELF, estimated_duration_days=state.duration_days)
                    availability(detail, *row[-2:], operation="Course taking read")
                if state.boundary == "DATED":
                    require(opening(state.last_day + _DAY, state.zone) == state.ends_at,
                            "The Course end is not a unique midnight.")
                if state.end_observed:
                    require(state.status != "LIVE" and state.frozen_moves == state.moves,
                            "The end observation conflicts with the Course history.")
            by_id[state.taking] = state
        require(set(by_id) == set(ids), "Course taking missing.")
        return tuple(by_id[k] for k in ids)
    except (CourseRefused, Error, TypeError, ValueError, OverflowError) as error:
        _review(error, history=True)


def sc_taking_state(taking, as_of, *, alias="default"):
    return taking_states((taking,), as_of, alias=alias)[0]


def _endpoint(state, start):
    planned = state.planned_start if start else state.original_expected
    instant = state.actual_start if start else state.ends_at
    day = civil_day(instant, state.zone) if start else state.last_day
    actual = day if start else state.actual_end
    absent = None
    if actual is None:
        absent = "BEFORE_TEACHING"
    elif planned is None:
        absent = "NO_PLANNED_START" if start else "NO_ESTIMATE"
    return dict(
        effective_at=instant, effective_on=day, calendar_zone=state.zone,
        release_reference=state.release, definition_reference=state.version,
        planned_on=planned, actual_on=actual, absent_reason=absent,
        variance_days=None if absent else (actual - planned).days,
        cause=("LAUNCH" if state.mode == SELF else "TEACHING") if start else state.cause,
        boundary="INSTANT" if start else state.boundary,
        withdrawn=not start and state.status == "WITHDRAWN",
        teaching_started=state.actual_start is not None, move_count=None if start else state.moves,
    )


def measurements(state):
    if state.phase == "HISTORY":
        return {}
    due = {}
    if state.actual_start is not None:
        due["START"] = _endpoint(state, True)
    if state.status != "LIVE":
        due["END"] = _endpoint(state, False)
    return due


def _record_due(state, at, alias):
    # Caller holds the learner and taking, or owns the new acceptance in admission.
    rows = models.CourseDateObservation.objects.using(alias).filter(taking_id=state.taking)
    prior = {row.endpoint: row for row in rows}
    due = measurements(state)
    require(prior.keys() <= due.keys(), "Unexpected Course observation. Ask for a review.")
    for key, fields in due.items():
        if key in prior:
            require(all(getattr(prior[key], k) == v for k, v in fields.items()),
                    "Course observation differs. Ask for a review.")
        else:
            rows.create(taking_id=state.taking, endpoint=key, recorded_at=at, **fields)
    return len(due) - len(prior)
