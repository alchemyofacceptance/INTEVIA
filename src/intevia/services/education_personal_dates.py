"""Own-taking changes and next-action observations. Views use education_taking_dates instead."""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from django.db import Error, connections, transaction
from django.db.models import Exists, OuterRef

from core import models
from .clock import database_now
from .education_circle_authority import CourseRefused, personal_date_scope, require, standing
from .education_taking_dates import (
    TakingState, UnclearTaking, _record_due, civil_day, sc_taking_state, taking_states,
)
from .education_calendar import opening
from .education_delivery_mode import SELF


_log = logging.getLogger(__name__)
_UNAVAILABLE = "Course unavailable."
_STALE = "The Course dates have changed. Check them again."
_CONFLICT = "This request already records a different change."
_ACTIONS = (models.PersonalExtension, models.PersonalFinalDate, models.PersonalFinish, models.CourseWithdrawal)
_BATCH = 32


@dataclass(frozen=True)
class DateReceipt:
    event: UUID
    occurred_at: datetime
    current: TakingState


def _require_read_committed(alias):
    with connections[alias].cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        require(cursor.fetchone()[0] == "read committed", "Start a fresh Course transaction.")


def _scope(scope, alias, *, writing=True):
    _require_read_committed(alias)
    host, actor = personal_date_scope(scope, alias, writing=writing)
    member = standing(alias, host, actor, database_now(alias))
    return host, actor, member


def _own(host, actor, alias):
    return models.CourseEnrolment.objects.using(alias).filter(
        learner=actor, accepted_release__placement__introduced_in__curriculum__organisation=host)


def _target(host, actor, member, taking, alias):
    row = _own(host, actor, alias).filter(pk=taking, membership=member).select_for_update(
        no_key=True, of=("self",)).first()
    require(row)
    return row


def _review(taking, error):
    _log.warning("Course taking %s needs Governor review. %s", taking, error)


def _due(rows, at, alias):
    # A page normally needs one state query. Retry separately outside any failed transaction.
    try:
        states = taking_states([pk for pk, _ in rows], at, alias=alias)
    except CourseRefused:
        if len(rows) == 1:
            _review(rows[0][0], "The Course dates need review.")
            return
        for row in rows:
            yield from _due([row], at, alias)
        return
    for state, (_, started) in zip(states, rows):
        if state.status != "LIVE" or (state.actual_start is not None and not started):
            yield state.taking


def _observe(scope, taking, alias):
    # One taking per transaction. Another action may have won since discovery.
    with transaction.atomic(using=alias):
        host, actor, member = _scope(scope, alias)
        _target(host, actor, member, taking, alias)
        at = database_now(alias)
        require(standing(alias, host, actor, at).pk == member.pk)
        try:
            with transaction.atomic(using=alias):
                state = sc_taking_state(taking, at, alias=alias)
                return _record_due(state, at, alias)
        except CourseRefused as error:
            # Only a local date or observation refusal is isolated. Loss of standing propagates.
            _review(taking, error)
            return 0


def _reconcile(scope, alias):
    require(connections[alias].get_autocommit(), "Start the Education action outside a transaction.")
    after = None
    written = 0
    while True:
        host, actor, member = _scope(scope, alias, writing=False)
        seen = models.CourseDateObservation.objects.using(alias).filter(taking_id=OuterRef("pk"))
        pending = _own(host, actor, alias).filter(membership=member, recorded_at__isnull=False).filter(
            ~Exists(seen.filter(endpoint="END")))
        if after is not None:
            pending = pending.filter(pk__gt=after)
        rows = list(pending.order_by("pk").values_list("pk", Exists(seen.filter(endpoint="START")))[:_BATCH])
        for taking in _due(rows, database_now(alias), alias):
            written += _observe(scope, taking, alias)
        if len(rows) < _BATCH:
            return written
        after = rows[-1][0]


def _prior(actor, key, alias):
    records = []
    for model in _ACTIONS:
        record = model.objects.using(alias).filter(actor=actor, request=key).first()
        if record:
            records.append(record)
    enrolments = models.CourseEnrolment.objects.using(alias)
    require(len(records) <= 1 and not enrolments.filter(end_actor=actor, end_request=key).exists()
            and not enrolments.filter(learner=actor, request=key).exists()
            and not enrolments.filter(actor=actor, request=key).exists(), _CONFLICT)
    return records[0] if records else None


def _apply(model, *, scope, taking, request, prior_phase, prior_day, chosen_on, shortening_confirmed, alias):
    require(type(taking) is UUID and type(request) is UUID)
    require(type(prior_day) is date and type(prior_phase) is str, _STALE)
    require(type(shortening_confirmed) is bool, "Check the shortening confirmation.")
    require(model in _ACTIONS[:3])
    if model is not models.PersonalFinish:
        require(type(chosen_on) is date, "Choose a whole calendar day.")
    with transaction.atomic(using=alias):
        host, actor, member = _scope(scope, alias)
        row = _target(host, actor, member, taking, alias)
        prior = _prior(actor, request, alias)
        at = database_now(alias)
        require(standing(alias, host, actor, at).pk == member.pk)
        try:
            state = sc_taking_state(taking, at, alias=alias)
            _record_due(state, at, alias)
        except CourseRefused as error:
            _review(taking, error)
            raise
        require(state.mode == SELF and state.phase != "HISTORY", _UNAVAILABLE)
        if prior:
            require(type(prior) is model and prior.taking_id == taking and prior.membership_id == member.pk
                    and (prior.prior_phase, prior.prior_day) == (prior_phase, prior_day)
                    and getattr(prior, "chosen_on", None) == chosen_on
                    and getattr(prior, "shortening_confirmed", False) == shortening_confirmed, _CONFLICT)
            return DateReceipt(prior.pk, prior.occurred_at, sc_taking_state(taking, at, alias=alias))

        require(state.status == "LIVE", "This Course has ended.")
        require((state.phase, state.prior_day) == (prior_phase, prior_day), _STALE)
        values = dict(taking=row, actor=actor, membership=member, request=request,
                      decision_on=civil_day(at, state.zone),
                      prior_phase=prior_phase, prior_day=prior_day)
        if model is not models.PersonalFinish:
            final = model is models.PersonalFinalDate
            if final:
                require(state.phase == "NOTICE", "You can choose a final date only during notice, once.")
            else:
                require(state.phase == "EXPECTED", "You can move the expected date only before notice starts.")
            require(state.earliest_on is not None,
                    "No date is left to choose. Keep your current dates or finish now.")
            first, last = state.earliest_on, state.latest_on
            require(chosen_on >= first, f"Choose {first.day} {first:%B %Y} or a later date.")
            require(chosen_on <= last, f"Choose {last.day} {last:%B %Y} or an earlier date.")
            opening(chosen_on + timedelta(days=1 if final else 28), state.zone)
            values["chosen_on"] = chosen_on
            if final:
                require(chosen_on >= state.final_on or shortening_confirmed,
                        "Confirm that this date ends access sooner.")
                values.update(earliest_on=state.earliest_on, latest_on=state.latest_on,
                              shortening_confirmed=shortening_confirmed)
        event = model.objects.using(alias).create(**values)
        # The insert guard alone supplies both timestamps, after waiting for the learner.
        event.refresh_from_db(using=alias, fields=["occurred_at"])
        current = sc_taking_state(taking, event.occurred_at, alias=alias)
        _record_due(current, event.occurred_at, alias)
        later = database_now(alias)
        require(standing(alias, host, actor, later).pk == member.pk)
        require(civil_day(later, state.zone) == values["decision_on"], _STALE)
        return DateReceipt(event.pk, event.occurred_at, sc_taking_state(taking, later, alias=alias))


def _record_departure_due(state, at, alias):
    # Roll back only this observation attempt. Keep any withdrawal outside its savepoint.
    try:
        with transaction.atomic(using=alias):
            _record_due(state, at, alias)
    except CourseRefused as error:
        _review(state.taking, error)


def _withdraw_departing_places(member, transition, alias):
    # Departure already owns the learner and organisation. The membership just ended.
    require(connections[alias].in_atomic_block and transition.membership_id == member.pk
            and transition.resulting_state == "ENDED")
    _require_read_committed(alias)
    rows = _own(member.living_organism_id, member.identity_id, alias).filter(membership=member)
    for row in rows.order_by("pk").select_for_update(no_key=True, of=("self",)):
        request = uuid5(transition.event_uuid, f"course-withdrawal:{row.pk}")
        try:
            _withdraw_locked(row=row, request=request, cause="DEPARTURE", alias=alias)
        except CourseRefused as error:
            _log.warning("Departure failed at Course taking %s. %s", row.pk, error)
            raise


def _withdraw_locked(*, row, request, cause, alias):
    # Caller owns the transaction, learner, organisation and exact taking locks.
    # Departure can use the same writer after ending this row's membership.
    require(connections[alias].in_atomic_block and cause in ("LEARNER", "DEPARTURE"))
    at = database_now(alias)
    if cause == "DEPARTURE":
        # A bad history can abort a PostgreSQL statement. Isolate the read alone.
        try:
            with transaction.atomic(using=alias):
                state = sc_taking_state(row.pk, at, alias=alias)
        except UnclearTaking as error:
            _review(row.pk, error)
            return None
        if state.status in ("ENDED", "WITHDRAWN"):
            # This member may never have another Education action to catch these up.
            _record_departure_due(state, at, alias)
            return None
        prior = _prior(row.learner_id, request, alias)
    else:
        prior = _prior(row.learner_id, request, alias)
        try:
            state = sc_taking_state(row.pk, at, alias=alias)
        except CourseRefused as error:
            _review(row.pk, error)
            raise
    if prior:
        require(isinstance(prior, models.CourseWithdrawal) and prior.taking_id == row.pk
                and prior.membership_id == row.membership_id and prior.cause == cause, _CONFLICT)
        require(state.status == "WITHDRAWN" and state.ends_at == prior.occurred_at
                and state.cause == cause, "The Course dates need review.")
        return DateReceipt(prior.pk, prior.occurred_at, state)

    require(state.status == "LIVE", "This Course has ended.")
    try:
        # Roll back just the insert before checking a midnight crossed inside the guard.
        with transaction.atomic(using=alias):
            event = models.CourseWithdrawal.objects.using(alias).create(
                taking=row, actor_id=row.learner_id, membership_id=row.membership_id,
                cause=cause, request=request, decision_on=civil_day(at, state.zone),
                prior_phase=state.phase, prior_day=state.prior_day)
    except Error as error:
        constraint = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
        if constraint in ("sc_date_midnight", "sc_date_stale"):
            _log.warning("Course withdrawal insert refused for taking %s (%s).", row.pk, constraint)
            later = database_now(alias)
            if cause == "DEPARTURE":
                now = sc_taking_state(row.pk, later, alias=alias)
                if now.status == "ENDED" and now.boundary == "DATED" and now.ends_at == state.ends_at:
                    _record_departure_due(now, later, alias)
                    return None
                raise CourseRefused(_STALE) from None
            if later >= state.ends_at:
                raise CourseRefused("This Course has ended.") from None
        raise

    event.refresh_from_db(using=alias, fields=["occurred_at"])
    current = sc_taking_state(row.pk, event.occurred_at, alias=alias)
    if cause == "DEPARTURE":
        _record_departure_due(current, event.occurred_at, alias)
    else:
        _record_due(current, event.occurred_at, alias)
    return DateReceipt(event.pk, event.occurred_at, sc_taking_state(row.pk, event.occurred_at, alias=alias))


def _withdraw(*, scope, taking, request, alias):
    require(type(taking) is UUID and type(request) is UUID)
    with transaction.atomic(using=alias):
        host, actor, member = _scope(scope, alias)
        row = _target(host, actor, member, taking, alias)
        require(standing(alias, host, actor, database_now(alias)).pk == member.pk)
        result = _withdraw_locked(row=row, request=request, cause="LEARNER", alias=alias)
        require(standing(alias, host, actor, database_now(alias)).pk == member.pk)
        return result


def _command(model, *, scope, csrf_checked, alias, confirmed=True, **kwargs):
    try:
        require(csrf_checked is True, "Confirm this Education action again.")
        if model is models.CourseWithdrawal:
            # Refusals and replays must not catch up unrelated observations.
            require(confirmed is True, "Confirm ending this taking now.")
            return _withdraw(scope=scope, alias=alias, **kwargs)
        count = _reconcile(scope, alias)
        if model is None:
            return count
        require(confirmed is True, "Confirm ending this taking now.")
        return _apply(model, scope=scope, alias=alias, **kwargs)
    except CourseRefused as error:
        _log.warning("Course date action refused. %s", str(error) or "Check your current authority.")
        raise
    except (Error, ValueError, OverflowError, TypeError) as error:
        cause = error.__cause__
        constraint = getattr(getattr(cause, "diag", None), "constraint_name", None)
        if constraint in ("sc_date_midnight", "sc_date_stale"):
            _log.warning("Course date action refused (%s). %s", constraint, _STALE)
            raise CourseRefused(_STALE) from None
        _log.error("Course date action failed [%s] %s state=%s constraint=%s. Check the dates and try again.",
                   uuid4(), type(error).__name__, getattr(cause, "sqlstate", None),
                   constraint)
        raise CourseRefused("Could not check the Course dates. Please try again.") from None


def observe_education_action(*, scope, csrf_checked, alias="default"):
    return _command(None, scope=scope, csrf_checked=csrf_checked, alias=alias)


def move_expected(*, scope, taking, request, prior_phase, prior_day, chosen_on, csrf_checked, alias="default"):
    return _command(models.PersonalExtension, scope=scope, taking=taking, request=request, alias=alias,
                    prior_phase=prior_phase, prior_day=prior_day, chosen_on=chosen_on,
                    shortening_confirmed=False, csrf_checked=csrf_checked)


def choose_final(*, scope, taking, request, prior_phase, prior_day, chosen_on,
                 csrf_checked, shortening_confirmed=False, alias="default"):
    return _command(models.PersonalFinalDate, scope=scope, taking=taking, request=request, alias=alias,
                    prior_phase=prior_phase, prior_day=prior_day, chosen_on=chosen_on,
                    shortening_confirmed=shortening_confirmed, csrf_checked=csrf_checked)


def mark_finished(*, scope, taking, request, prior_phase, prior_day, confirmed, csrf_checked, alias="default"):
    return _command(models.PersonalFinish, scope=scope, taking=taking, request=request, alias=alias,
                    prior_phase=prior_phase, prior_day=prior_day, chosen_on=None, confirmed=confirmed,
                    shortening_confirmed=False, csrf_checked=csrf_checked)


def withdraw(*, scope, taking, request, confirmed, csrf_checked, alias="default"):
    return _command(models.CourseWithdrawal, scope=scope, taking=taking, request=request,
                    confirmed=confirmed, csrf_checked=csrf_checked, alias=alias)
