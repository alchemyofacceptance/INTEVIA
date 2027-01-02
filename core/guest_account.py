import secrets
from django.db import connection
from django.db.models import Exists, OuterRef, Q, Subquery
from django.shortcuts import redirect
from django.urls import reverse

from core import event_hours, models as m
from core.accounts.common import joining_open
from src.intevia.services import _record_names
from src.intevia.services.clock import database_now


def available(request, guest):
    return not guest.holder_id and not request.user.is_authenticated and joining_open()


def start(request, guest):
    handle = secrets.token_urlsafe(24)
    entries = request.session.get("guest_joins", {})
    request.session["guest_joins"] = {**dict(list(entries.items())[-7:]), handle: guest.digest}
    return redirect(reverse("account-join")+"?guest="+handle)


def selected(request):
    return request.session.get("guest_joins", {}).get(request.GET.get("guest"))


def attach(person, reference):
    from core.event_guests import expired, link
    if reference:
        row = m.EventGuest.objects.select_for_update().filter(digest=reference, holder=None).first()
        if row and link(row) and not expired(row.event, database_now()):
            row.holder = person
            row.save(update_fields=["holder"])


def month(person, at, start, end, own):
    # For the calendar's month: also what is past or cancelled, while the invitation lasts (30 days after the event).
    from core.event_guests import expired, link
    cancelled = m.CircleEventChange.objects.filter(event_id=OuterRef("event_id"), kind="cancelled")
    joined = person.credential.date_joined
    guests = [g for g in m.EventGuest.objects.filter(
        holder=person, event__starts_at__gte=start, event__starts_at__lt=end).exclude(event_id__in=own).select_related(
        "event").annotate(cancelled_at=Subquery(cancelled.order_by("id").values("at")[:1]))
        # Before they had an account there was no list to stand in.
        if not expired(g.event, at) and link(g) and min(g.event.starts_at, g.cancelled_at or at, at) >= joined]
    labels = _record_names.organisation_labels(owner_ids={g.event.living_organism_id for g in guests}, cut=at)
    return [dict(at=g.event.starts_at, kind="event", title=g.event.title, url=reverse("guest_mine", args=[g.pk]),
                 cancelled=g.cancelled_at is not None,
                 facts=["As a guest", "Online" if g.event.online else "In person", labels[g.event.living_organism_id][0]])
            for g in guests]


def rows(person, at, calendar=False):
    from core.event_guests import expired, link
    cancelled = m.CircleEventChange.objects.filter(event_id=OuterRef("event_id"), kind="cancelled")
    guests = m.EventGuest.objects.filter(holder=person).select_related("event").annotate(cancelled=Exists(cancelled))
    news = {}
    if calendar:
        guests = guests.filter(cancelled=False, event__starts_at__gt=at)
    else:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT record_id,id FROM public.core_homenotice
                WHERE recipient_id=%s AND kind='guest_update' AND opened_at IS NULL""", [person.pk])
            news = dict(cursor.fetchall())
    guests = [g for g in guests if not expired(g.event, at) and link(g)]
    if guests:
        from core import circle_events
        own = circle_events.visible_events(person, at).filter(pk__in=[g.event_id for g in guests])
        # A cancellation tells the members who said yes. Whoever said yes as a guest alone hears it as a guest.
        told = m.CircleEventReply.objects.filter(event_id=OuterRef("pk"), person=person, coming=True)
        own = set(own.filter(Q(cancelled=False) | Exists(told)).values_list("pk", flat=True))
        guests = [g for g in guests if g.event_id not in own]
    if not guests:
        return []
    labels = _record_names.organisation_labels(owner_ids={g.event.living_organism_id for g in guests}, cut=at)
    clocks = event_hours.clocks(person, labels)
    result = []
    for guest in guests:
        item = guest.event
        url = reverse("guest_mine", args=[guest.pk])
        stamp = event_hours.display(item.starts_at, item.minutes, item.living_organism_id, clocks)
        details = dict(url=url, stamp=stamp, organisation=labels[item.living_organism_id][0])
        if calendar:
            result.append(dict(details, at=item.starts_at, title=item.title, kind="As a guest",
                               line={True:"You said yes", False:"You said no", None:"You have not answered"}[guest.coming]))
        elif guest.pk in news:
            verb = "was cancelled" if guest.cancelled else "has changed"
            result.append(dict(details, title=f"{item.title} {verb}", group="As a guest", update=news[guest.pk]))
        elif guest.coming is None and item.starts_at > at and not guest.cancelled:
            result.append(dict(details, title=f"{item.title}: will you come?", group="As a guest"))
    return result
