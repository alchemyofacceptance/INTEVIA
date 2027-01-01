import hashlib
import logging
import os
import secrets
import threading
import time
from datetime import timedelta

from django.db import connection, transaction
from django.urls import reverse
from django.utils.crypto import salted_hmac

from core import event_hours, event_organisation, guest_delivery, models as m
from core.accounts.address import confirmed_record
from email_foundation import contracts, limits, mail
from email_foundation.models import AddressRecord
from src.intevia.services.clock import database_now

log = logging.getLogger("intevia.cancelled_event_email")
Choice = m.CancelledEventEmailChoice
Job = m.CancelledEventEmail
WAKE, ROUND, PACE = 30, 240, 1
PER_PERSON, ALL = 30, 100


def on():
    return not mail.off()


def code(row):
    return salted_hmac("cancelled-event-email.stop", row.seed, algorithm="sha256").hexdigest()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fresh(row):
    row.seed = secrets.token_hex(32)
    row.digest = digest(code(row))


def choice_locked(person):
    row = Choice.objects.select_for_update().filter(person=person).first()
    if row is None:
        row = Choice(person=person)
        fresh(row)
        row.save(force_insert=True)
    return row


def choose(person, enabled):
    # Caller holds the Identity lock.
    row = choice_locked(person)
    if enabled and not row.enabled:
        fresh(row)
    row.enabled = enabled
    if not enabled:
        row.last_stopped = database_now()
    row.save()
    if not enabled:
        Job.objects.filter(person=person, outcome="pending").update(outcome="skipped")


def new_address(person):
    row = Choice.objects.select_for_update().filter(person=person).first()
    if row:
        fresh(row)
        row.save(update_fields=["seed", "digest"])


def stop(value):
    # Same lock order as a signed-in choice and a change of inbox.
    with transaction.atomic():
        person_id = Choice.objects.filter(digest=digest(value)).values_list("person_id", flat=True).first()
        if person_id is None:
            return False
        person = m.Identity.objects.select_for_update(no_key=True).filter(pk=person_id).first()
        if person is None or not Choice.objects.filter(person=person, digest=digest(value)).exists():
            return False
        choose(person, False)
        return True


def enqueue(steps, remaining=False):
    # One entry per recipient in this act, choosing their first accepted date.
    # Written in the same transaction as the cancellation and Home notice.
    if not on():
        return
    first = {}
    for step, recipients in steps:
        for person_id in recipients - {step.by_id}:
            first.setdefault(person_id, step)
    confirmed = AddressRecord.objects.filter(identity_id__in=first, verified_at__isnull=False).exclude(
        verified_address="").values_list("identity_id", flat=True)
    stopped = set(Choice.objects.filter(person_id__in=first, enabled=False).values_list("person_id", flat=True))
    Job.objects.bulk_create([
        Job(person_id=person_id, step=first[person_id], remaining=remaining, due=first[person_id].at)
        for person_id in confirmed if person_id not in stopped
    ], ignore_conflicts=True)


def letter(job, row):
    from core.circle_events import url
    item = job.step.event
    who = guest_delivery.plain(guest_delivery_names(item, job.step))
    zone = event_hours.own_zone(row.person)
    stamp = event_hours.period(item.starts_at, item.minutes, zone)
    heading = "The event was cancelled"
    lines = [guest_delivery.plain(item.title), f"{stamp} in {zone.replace('_', ' ')} (your time).",
             f"Organised by {who}.", "You said you would come."]
    if job.remaining:
        lines.append("This event and the remaining dates in its series have been cancelled.")
    else:
        lines.append("This event has been cancelled.")
    site, value = contracts.base_url(), code(row)
    lines += ["You can read why on the event page.", site + url(item)]
    return dict(subject=heading, title=heading, body="\n\n".join(lines), button="Open the event",
                last=("Stop these emails", site + reverse("cancelled_event_email_stop") + "#" + value),
                headers={"List-Unsubscribe": "<" + site + reverse("cancelled_event_email_unsubscribe", args=[value]) + ">",
                         "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


def guest_delivery_names(item, step):
    from core.event_guests import names
    labels = names(item, step.by_id, step.at)
    return labels["organisation"] if not item.circle_id else f'{labels["group"]}, {labels["organisation"]}'


def eligible(job, person, now):
    from core.circle_events import members
    item = job.step.event
    if not event_organisation.audience(now, owner=item.living_organism_id, person=person.pk):
        return False
    return item.circle_id is None or bool(members(now, circle=item.circle_id, person=person.pk))


def reserve(pk, now):
    # Commit the uncertain outcome before touching a mail backend. A lost
    # process cannot send the same letter again; a definite refusal can retry.
    with transaction.atomic():
        person_id = Job.objects.filter(pk=pk, outcome="pending").values_list("person_id", flat=True).first()
        if person_id is None:
            return None
        person = m.Identity.objects.select_for_update(no_key=True).filter(pk=person_id).first()
        job = Job.objects.select_for_update().filter(pk=pk, outcome="pending", due__lte=now).first()
        if not job or not person:
            return None
        address = confirmed_record(person)
        row = choice_locked(person) if address else None
        if (job.step.event.starts_at <= now or not on() or not row or not row.enabled or
                (row.last_stopped and job.step.at <= row.last_stopped) or not eligible(job, person, now)):
            job.outcome = "skipped"
            job.save(update_fields=["outcome"])
            return None
        if not limits.take("cancel-event-email.all", ALL, now, now + timedelta(days=1)) or not limits.take(
                salted_hmac("cancel-event-email.limit", str(person.pk), algorithm="sha256").hexdigest(), PER_PERSON, now, now + timedelta(days=1)):
            job.due = now + timedelta(hours=1)
            job.save(update_fields=["due"])
            return None
        words = letter(job, row)
        job.outcome = mail.UNCERTAIN
        job.save(update_fields=["outcome"])
        return person.pk, row.digest, address.verified_address, words


def hand_over(pk, person_id, revision, address, words):
    # A stop, a new address and a removal each need the choice's row, so none can finish in the middle of it. The person's
    # own row stays free: every page that they open needs it, and a slow mail server must hold none of them (direction 837).
    with transaction.atomic():
        person = m.Identity.objects.filter(pk=person_id).first()
        row = Choice.objects.select_for_update().filter(person_id=person_id, enabled=True, digest=revision).first()
        record = confirmed_record(person) if person else None
        job = Job.objects.select_for_update().filter(pk=pk, outcome=mail.UNCERTAIN).first()
        if not job:
            return None
        now = database_now()
        if (job.step.event.starts_at <= now or not on() or not row or not record
                or record.verified_address != address or not eligible(job, person, now)):
            job.outcome = "skipped"
        else:
            job.outcome = mail.hand_over(address, **words)
            if job.outcome == mail.REFUSED:
                job.outcome = "pending"
                job.due = database_now() + timedelta(hours=1)
        job.save(update_fields=["outcome", "due"])
        return job.outcome


def allowed():
    from intevia.fly_health import cleared
    if not on() or os.environ.get("INTEVIA_MODE") != "live":
        return False
    with connection.cursor() as cursor:
        return cleared(cursor)


def send_round(stopping):
    if not allowed():
        return 0
    began, sent = time.monotonic(), 0
    while not stopping.is_set() and time.monotonic() - began < ROUND:
        now = database_now()
        pk = Job.objects.filter(outcome="pending", due__lte=now).order_by("due", "pk").values_list("pk", flat=True).first()
        if pk is None:
            break
        try:
            ready = reserve(pk, now)
            if ready:
                sent += hand_over(pk, *ready) == mail.ACCEPTED
                stopping.wait(PACE)
        except Exception as error:
            log.error("A cancelled event email could not be prepared or handed over (%s).", type(error).__name__)
            Job.objects.filter(pk=pk, outcome="pending").update(due=now + timedelta(hours=1))
    return sent


def _keep_looking(stopping):
    while not stopping.wait(WAKE):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout='2s'; SET statement_timeout='10s'; SET idle_in_transaction_session_timeout='30s'")
            send_round(stopping)
        except Exception as error:
            log.error("A round of cancelled event emails did not finish (%s).", type(error).__name__)
        finally:
            connection.close()


def start():
    if not on() or os.environ.get("INTEVIA_MODE") != "live":
        return None
    stopping = threading.Event()
    thread = threading.Thread(target=_keep_looking, args=(stopping,), name="cancelled-event-email", daemon=True)
    thread.start()
    return stopping, thread
