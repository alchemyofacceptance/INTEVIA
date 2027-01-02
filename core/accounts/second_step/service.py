"""Second-step commands. No HTTP or login here.

Pass an Identity from trusted authentication or a bound session, never a submitted
identity. The server session keeps the returned handle or session tag. A refusal
is a result, so a wrong attempt commits before the caller handles it.

Contract for the pages. Ten misses in 15 minutes block the person, and each
block is twice the last, up to a day. While blocked the owner is refused too.
The password-recovery page must call clear_block after a recovery by email,
or an owner under attack stays out. The removal command calls erase.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hmac
from uuid import UUID, uuid4

from django.contrib.auth.hashers import check_password
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction
from django.views.decorators.debug import sensitive_variables

from core.accounts.address import is_address_confirmed
from core.accounts.common import refused
from core.models import Identity, SecondStep, SecondStepRecoveryCode, SecondStepTransition
from email_foundation.service import is_severed
from src.intevia.services.clock import database_now
from . import codes, vault

WINDOW = timedelta(minutes=15)
LIFETIME = timedelta(minutes=5)
# Scan, confirm and save ten codes. Sign-in keeps five minutes.
SETUP_LIFETIME = timedelta(minutes=15)
LONGEST_BLOCK = timedelta(hours=24)
MOST_LOCKS = 7  # 15 minutes doubled seven times passes a day.
# Between the operator's request and its completion, so the owner's inbox has a day to object.
RESET_WAIT = timedelta(hours=24)
Event = SecondStepTransition.Event


@dataclass(frozen=True)
class Result:
    reason: str = ""
    handle: UUID | None = field(default=None, repr=False)
    session_tag: UUID | None = field(default=None, repr=False)
    secret: bytes | None = field(default=None, repr=False)
    recovery_codes: tuple = field(default=(), repr=False)
    remaining: int | None = None
    # After a reset is completed: whether there was a confirmed address to send the notice to.
    told: bool | None = None

    @property
    def ok(self):
        return not self.reason

    def __bool__(self):
        return self.ok


def _deny(reason):
    refused("second_step_" + reason)
    return Result(reason=reason)


def _locked(identity, *, change=False):
    # Serialize even the first enrolment, when no SecondStep exists yet.
    person = Identity.objects.select_for_update().select_related("credential").filter(
        identity_id=identity.identity_id, credential_id=identity.credential_id,
        access_epoch=identity.access_epoch, credential__is_active=True,
    ).first()
    states = {Identity.AccessState.ACTIVE}
    if not change:
        states.add(Identity.AccessState.RESTRICTED)
    if not person or person.access_state not in states or is_severed(person):
        return None, None
    return person, SecondStep.objects.select_for_update().filter(identity=person).first()


def _record(person, event, now):
    # Use the existing chain and the database record-time trigger. No free text
    # or user input enters the record, even for a consumed recovery code.
    prior = person.access_transitions.order_by("occurred_at", "pk").last()
    SecondStepTransition.objects.create(
        identity=person, requesting_actor=person, action=event,
        prior_state=person.access_state, resulting_state=person.access_state,
        previous_transition=prior, technical_executor="second-step-service",
        authority_reference="operator-reset:confirmed-inbox-and-24-hours" if event == Event.RESET
        else "self-service:password-and-recovery" if event == Event.RECOVERY
        else "self-service:password-and-authenticator" if event == Event.ENABLE
        else "self-service:verified-session-and-password",
        evidence_reference="second-step:" + event.value,
        reason_category=SecondStepTransition.ReasonCategory.SECURITY,
        correlation_id=uuid4(), occurred_at=now, effective_at=now, received_at=now,
    )


def _blocked(row, now):
    return row.blocked_until is not None and now < row.blocked_until


def _miss(row, now, reason, *, setup=False, person=None, notice=None):
    # Sliding window across handles and both kinds of sign-in proof.
    row.misses = [s for s in row.misses if datetime.fromisoformat(s) > now - WINDOW]
    row.misses.append(now.isoformat())
    if setup:
        row.pending_misses += 1
        if row.pending_misses >= 5:
            _discard_change(row)
            reason = "password_required"
    else:
        row.challenge_misses += 1
        if row.challenge_misses >= 5:
            row.challenge = None
            reason = "password_required"
    if len(row.misses) >= 10:
        # Each lock doubles the block, from 15 minutes up to a day. A good code,
        # or a password recovered through the confirmed inbox, starts again.
        row.blocked_until = now + min(WINDOW * 2 ** row.locks, LONGEST_BLOCK)
        row.locks = min(row.locks + 1, MOST_LOCKS)
        row.challenge = None
        _discard_change(row)
        reason = "lock_started"
    row.save()
    if reason == "lock_started" and notice is not None:
        # One email for each pause. The pause stands even if no email can be sent.
        try:
            with transaction.atomic():
                notice(person, now)
        except Exception as error:
            refused("second_step_pause_notice_" + type(error).__name__)
    return _deny(reason)


def _discard_change(row):
    row.pending = row.pending_epoch = row.pending_until = None
    row.pending_sealed = row.pending_version = row.pending_step = None
    row.pending_misses, row.pending_digests = 0, []


def _current(row, tag):
    return (row is not None and row.sealed is not None and isinstance(tag, UUID)
            and hmac.compare_digest(row.session_tag.bytes, tag.bytes))


def _valid(handle, expected, epoch, person, until, now):
    return (isinstance(handle, UUID) and handle == expected and epoch == person.access_epoch
            and until is not None and now < until)


def _issue(row):
    values = codes.recovery_codes()
    row.pending_digests = [codes.recovery_digest(value) for value in values]
    return values


@sensitive_variables()
@transaction.atomic(durable=True)
def begin(identity, password, *, session_tag=None, replace_codes=False):
    # Start enrolment, a phone replacement or a fresh set of recovery codes.
    person, row = _locked(identity, change=True)
    if person is None or not check_password(password, person.credential.password):
        return _deny("holder_or_password")
    active = row is not None and row.sealed is not None
    if active and not _current(row, session_tag):
        return _deny("verified_session_required")
    if not active and (replace_codes or session_tag is not None):
        return _deny("not_enabled")
    if not active and not is_address_confirmed(person):
        return _deny("confirmed_address_required")
    row = row or SecondStep(identity=person)
    now = database_now()
    if _blocked(row, now):
        return _deny("locked")
    _discard_change(row)
    row.pending, row.pending_epoch, row.pending_until = uuid4(), person.access_epoch, now + SETUP_LIFETIME
    if replace_codes:
        result = Result(handle=row.pending, recovery_codes=_issue(row))
    else:
        secret = codes.new_secret()
        try:
            sealed = vault.seal(person.identity_id, secret)
        except ImproperlyConfigured:
            return _deny("key_unavailable")
        row.pending_version, row.pending_sealed = sealed.version, sealed.payload
        result = Result(handle=row.pending, secret=secret)
    row.save()
    return result


@sensitive_variables()
@transaction.atomic(durable=True)
def confirm(identity, handle, submitted, *, notice=None):
    # Confirm the pending phone. On first setup show codes once and wait for Finish.
    person, row = _locked(identity, change=True)
    now = database_now()
    if row is None or not _valid(handle, row.pending, row.pending_epoch, person, row.pending_until, now):
        return _deny("change_expired")
    if _blocked(row, now):
        return _deny("locked")
    if row.pending_step is not None or row.pending_sealed is None:
        return _deny("no_pending_phone")
    try:
        secret = vault.open_secret(person.identity_id, vault.Sealed(row.pending_version, row.pending_sealed))
    except (vault.CannotOpen, ImproperlyConfigured):
        return _deny("pending_secret_unavailable")
    step = codes.matching_step(secret, submitted, now)
    if step is None:
        return _miss(row, now, "wrong_code", setup=True, person=person, notice=notice)
    if row.sealed is not None:
        _activate(row, step)
        row.save()
        _record(person, Event.PHONE, now)
        return Result(session_tag=row.session_tag)
    row.pending_step = step
    values = _issue(row)
    row.save()
    return Result(recovery_codes=values)


@sensitive_variables()
@transaction.atomic(durable=True)
def pending_secret(identity, handle):
    # Show the unconfirmed phone's secret again, to the same person and handle, while set-up is open.
    person, row = _locked(identity, change=True)
    now = database_now()
    if (row is None or not _valid(handle, row.pending, row.pending_epoch, person, row.pending_until, now)
            or row.pending_sealed is None or row.pending_step is not None):
        return _deny("change_expired")
    try:
        secret = vault.open_secret(person.identity_id, vault.Sealed(row.pending_version, row.pending_sealed))
    except (vault.CannotOpen, ImproperlyConfigured):
        return _deny("pending_secret_unavailable")
    return Result(handle=handle, secret=secret)


def _activate(row, step):
    row.sealed, row.key_version = row.pending_sealed, row.pending_version
    row.last_step, row.session_tag, row.challenge = step, uuid4(), None
    _discard_change(row)


def _these_codes(row, shown):
    # The ten codes a page says it showed are exactly the ten issued for this change, each once.
    digests = [codes.recovery_digest(value) for value in shown] if isinstance(shown, (list, tuple)) else []
    return (len(digests) == 10 and None not in digests and len(row.pending_digests) == 10
            and sorted(digests) == sorted(row.pending_digests))


@sensitive_variables()
@transaction.atomic(durable=True)
def shown_codes_are_current(identity, handle, shown):
    # Before a page shows codes again: the change is live, and these are its ten codes.
    person, row = _locked(identity, change=True)
    return bool(row is not None and _valid(handle, row.pending, row.pending_epoch, person, row.pending_until,
                                           database_now()) and _these_codes(row, shown))


@transaction.atomic(durable=True)
def cancel(identity, handle):
    # The person's own Cancel: drop the pending change this handle names, and nothing else.
    person, row = _locked(identity, change=True)
    if row is None or not isinstance(handle, UUID) or row.pending != handle:
        return False
    _discard_change(row)
    row.save()
    return True


@sensitive_variables()
@transaction.atomic(durable=True)
def finish(identity, handle, *, saved, shown=None, notice=None):
    # Commit the ten new digests only after acknowledgement. Never redisplay them.
    #
    # notice(person, now), if given, runs inside this transaction when it is first
    # turned on. If it raises, nothing is turned on.
    person, row = _locked(identity, change=True)
    now = database_now()
    if row is None or not _valid(handle, row.pending, row.pending_epoch, person, row.pending_until, now):
        return _deny("change_expired")
    if _blocked(row, now):
        return _deny("locked")
    if saved is not True or len(row.pending_digests) != 10:
        return _deny("codes_not_saved")
    if shown is not None and not _these_codes(row, shown):
        # The page acknowledged other codes than the ones this change issued.
        return _deny("codes_not_these")
    enrolling = row.sealed is None
    if enrolling and (row.pending_step is None or not is_address_confirmed(person)):
        return _deny("confirmation_required")
    row.recovery_codes.all().delete()
    SecondStepRecoveryCode.objects.bulk_create(
        [SecondStepRecoveryCode(owner=row, digest=d) for d in row.pending_digests]
    )
    if enrolling:
        _activate(row, row.pending_step)
    else:
        _discard_change(row)
        row.challenge = None
    row.save()
    _record(person, Event.ENABLE if enrolling else Event.CODES, now)
    if enrolling and notice is not None:
        notice(person, now)
    return Result(session_tag=row.session_tag, remaining=10)


@sensitive_variables()
@transaction.atomic(durable=True)
def start_sign_in(identity, password):
    # Issue a five-minute, single-use handle, without creating a signed-in session.
    person, row = _locked(identity)
    if person is None or not check_password(password, person.credential.password):
        return _deny("holder_or_password")
    if row is None or row.sealed is None:
        return _deny("not_enabled")
    now = database_now()
    if _blocked(row, now):
        return _deny("locked")
    row.challenge, row.challenge_epoch = uuid4(), person.access_epoch
    row.challenge_until, row.challenge_misses = now + LIFETIME, 0
    row.save()
    return Result(handle=row.challenge)


def check(identity, handle, submitted, *, notice=None):
    return _verify(identity, handle, submitted, recovery=False, notice=notice)


def use_recovery_code(identity, handle, submitted, *, notice=None):
    return _verify(identity, handle, submitted, recovery=True, notice=notice)


@sensitive_variables()
@transaction.atomic(durable=True)
def _verify(identity, handle, submitted, *, recovery, notice=None):
    person, row = _locked(identity)
    if row is None or row.sealed is None:
        return _deny("not_enabled_or_stale")
    now = database_now()
    if _blocked(row, now):
        return _deny("locked")
    if not _valid(handle, row.challenge, row.challenge_epoch, person, row.challenge_until, now):
        return _deny("sign_in_expired")
    if recovery:
        digest = codes.recovery_digest(submitted)
        if digest is None or not row.recovery_codes.filter(digest=digest).delete()[0]:
            return _miss(row, now, "invalid_recovery", person=person, notice=notice)
        _record(person, Event.RECOVERY, now)
    else:
        try:
            secret = vault.open_secret(person.identity_id, vault.Sealed(row.key_version, row.sealed))
        except (vault.CannotOpen, ImproperlyConfigured):
            return _deny("authenticator_unavailable")
        step = codes.matching_step(secret, submitted, now)
        if step is None:
            return _miss(row, now, "wrong_code", person=person, notice=notice)
        if step <= row.last_step:
            return _miss(row, now, "code_already_used", person=person, notice=notice)
        row.last_step = step
    # A good code starts the count again: the misses before it no longer count toward a block.
    # It also cancels an operator's reset that is waiting: the owner has a way in.
    row.challenge, row.misses, row.locks, row.reset_requested_at = None, [], 0, None
    row.save()
    return Result(session_tag=row.session_tag, remaining=row.recovery_codes.count())


@transaction.atomic(durable=True)
def request_reset(identity, *, notice):
    # The operator's first part. The notice is the caller's; the command withdraws the request if it is not sent.
    person, row = _locked(identity)
    if person is None:
        return _deny("holder_unavailable")
    if row is None or row.sealed is None:
        return _deny("not_enabled")
    if not is_address_confirmed(person):
        return _deny("confirmed_address_required")
    if row.reset_requested_at is not None:
        return _deny("reset_already_requested")
    now = database_now()
    row.reset_requested_at = now
    row.save(update_fields=["reset_requested_at"])
    notice(person, now)
    return Result()


@transaction.atomic(durable=True)
def complete_reset(identity, *, notice):
    # The operator's second part, a day later. Removes two-factor authentication and nothing else.
    person, row = _locked(identity)
    if person is None:
        return _deny("holder_unavailable")
    if row is None or row.sealed is None:
        return _deny("not_enabled")
    if row.reset_requested_at is None:
        return _deny("reset_not_requested")
    now = database_now()
    if now < row.reset_requested_at + RESET_WAIT:
        return _deny("reset_waiting")
    row.delete()
    _record(person, Event.RESET, now)
    told = False
    try:
        with transaction.atomic():
            told = notice(person, now) is not None
    except Exception as error:
        refused("second_step_reset_notice_" + type(error).__name__)
    return Result(told=told)


def cancel_waiting_reset(identity):
    # A newly confirmed address ends a waiting reset: the wait was promised to the old inbox, and the
    # new one has had no warning. A fresh request warns the new inbox and starts the 24 hours again.
    # Runs inside the caller's transaction.
    return bool(SecondStep.objects.filter(identity=identity, reset_requested_at__isnull=False)
                .update(reset_requested_at=None))


@transaction.atomic
def clear_block(identity_id):
    # Only after a password recovered through the confirmed inbox.
    #
    # The owner of an account under attack is blocked with the attacker. Proof of
    # the inbox ends the block and the doubling. It opens no sign-in: the next one
    # still needs the new password and a code. The caller has already committed
    # the new password, so this takes the state row alone.
    row = SecondStep.objects.select_for_update().filter(identity__identity_id=identity_id).first()
    if row is None:
        return False
    row.blocked_until, row.misses, row.locks, row.challenge = None, [], 0, None
    row.save(update_fields=["blocked_until", "misses", "locks", "challenge"])
    return True


@transaction.atomic
def erase(identity):
    # For the removal of a person's data only. No password, whatever office is held.
    #
    # Deletes the authenticator state and every recovery digest. Writes no record:
    # the removal command records itself, and the five earlier entries hold no
    # personal text. May run inside the caller's transaction.
    #
    # This ends no session. The caller, the removal of the person's data, must end
    # every session of the person itself in the same act, and prove in its own test
    # that none survives.
    Identity.objects.select_for_update().filter(pk=identity.pk).first()
    return bool(SecondStep.objects.filter(identity_id=identity.pk).delete()[0])


def required(person, now):
    # An Organisation Coordinator holds the office even when standing is disputed.
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (
                SELECT FROM public.core_organismmembership m
                CROSS JOIN LATERAL public.c2_seat_facts(m.living_organism_id, %s, %s) f
                WHERE m.identity_id = %s AND f.membership_id = m.id
                  AND f.role_scope = 'LIVING_ORGANISM' AND f.role_code = 'COORDINATOR'
                  AND NOT EXISTS (SELECT FROM public.demo_room d WHERE d.org=m.living_organism_id)
            )
        """, [now, now, person.pk])
        return cursor.fetchone()[0]


@sensitive_variables()
@transaction.atomic(durable=True)
def turn_off(identity, password, *, session_tag):
    person, row = _locked(identity, change=True)
    if not _current(row, session_tag) or not check_password(password, person.credential.password):
        return _deny("verified_session_and_password_required")
    now = database_now()
    if required(person, now):
        return _deny("coordinator_requires_second_step")
    row.delete()
    _record(person, Event.DISABLE, now)
    return Result()
