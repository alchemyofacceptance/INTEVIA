import re
from datetime import timedelta

from django.db import connection, transaction

from core import event_hours, home_notices, models as m
from email_foundation import contracts, limits, mail
from src.intevia.services.clock import database_now

UNSENT = "INTEVIA cannot send this invitation. You can send the link yourself."
PROMISE = "We then keep a code made from your address, and not the address, so that we can keep that promise."


def fingerprint(address):
    from core.event_guests import code
    return code("refusal", address.strip().casefold())


def refuse(guest):
    if guest.email:
        m.GuestRefusal.objects.get_or_create(code=fingerprint(guest.email))
        m.EventGuest.objects.filter(email__iexact=guest.email).update(email="")
        guest.email = ""


def plain(words):
    return re.sub(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)\S+", "[link on the event page]", words)


def send(guest, now, change=None):
    from core.event_guests import code, link, names
    address = guest.email
    path = link(guest)
    if not address or not path or mail.off() or m.GuestRefusal.objects.filter(code=fingerprint(address)).exists():
        return False
    kind = "update" if change else "invite"
    until = now + timedelta(days=1)
    if not change and not limits.take(code("sender", str(guest.inviter_id)), 30, now, until):
        return False
    if not limits.take(code(kind, address.casefold()), 30 if change else 3, now, until):
        return False
    item = guest.event
    who = names(item, guest.inviter_id, now)
    sender = plain(who["sender"])
    if change:
        heading = "The event was cancelled" if change.kind == "cancelled" else "The event has changed"
        words = plain(change.reason)
    else:
        heading = f"{sender} invites you"
        words = plain(guest.words)
    given = sender if sender == "Former member" else sender.split()[0]
    stamp = event_hours.period(item.starts_at, item.minutes, item.zone)
    lines = [heading, "", words, "", plain(item.title), f"{stamp} in {item.zone}",
             "Online" if item.online else plain(item.place), "", "You do not need an account.",
             "Open your invitation", contracts.base_url()+path, "",
             f"INTEVIA is where {plain(who['group'])} plan and decide together.",
             f"{given} gave us your address for this event alone. We remove it 30 days after the event.",
             'Choose “Do not invite me by INTEVIA again” on the invitation page to stop further invitations.',
             PROMISE]
    mail.send(address, " ".join(heading.split()), "\n".join(lines))
    return True


def changed(step):
    for guest in step.event.guests.select_for_update().order_by("pk"):
        if guest.holder_id:
            home_notices.assigned("guest_update", guest.pk, guest.holder, step.by, step.at)
        if guest.email:
            send(guest, step.at, step)


def forget(rows):
    ids = list(rows.select_for_update().order_by("pk").values_list("pk", flat=True))
    if ids:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_homenotice WHERE kind='guest_update' AND record_id=ANY(%s)", [ids])
        m.EventGuest.objects.filter(pk__in=ids).delete()


@transaction.atomic
def sweep(event_id=None):
    now = database_now()
    rows = m.EventGuest.objects.filter(event__starts_at__lte=now-timedelta(days=30))
    if event_id is not None:
        rows = rows.filter(event_id=event_id)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT e.id FROM public.core_circleevent e
            WHERE e.starts_at + make_interval(mins => e.minutes) + interval '720 hours' <= %s
              AND (%s::bigint IS NULL OR e.id=%s)
              AND EXISTS (SELECT FROM public.core_eventguest g WHERE g.event_id=e.id)
            ORDER BY e.id FOR UPDATE OF e
        """, [now, event_id, event_id])
        due = [row[0] for row in cursor.fetchall()]
    if due:
        forget(rows.filter(event_id__in=due))
