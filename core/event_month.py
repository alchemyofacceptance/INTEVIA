import logging
import re
from calendar import Calendar
from datetime import date, datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import (BigIntegerField, BooleanField, Case, DateTimeField, F, Func, OuterRef, Q, Subquery,
                              TextField, Value, When)
from django.db.models.functions import Cast, Least
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core import circle_events, event_hours, event_organisation as whole, guest_account, models as m
from core.cache import personal_response
from core.coordinator_waiting import _coordinators_many
from src.intevia.services import (_draft_snapshot, _record_names, discussion, education_my_courses,
                                  member_navigation as navigation)
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)
WORDS = {"event": "Event", "class": "Class", "board": "Board meeting"}
WEEK = event_hours.DAYS
SHOWN = 3
YEARS = range(2, 9999)  # The weeks at the edges of a month must be days that a computer can name.


def _call(function, *arguments, output):
    return Func(*arguments, function="public." + function, output_field=output)


def _text(value):
    return Cast(Value(value), TextField())


def _was_member(person, owner, moment):
    return _call("disc_member_state", owner, Cast(Value(person.pk), BigIntegerField()), moment, output=TextField())


def events(person, at, start, end):
    # The list shows an event until it begins or is cancelled. The month shows it afterwards to whoever was in its
    # audience at that moment and is in it now (visible_events asks for now).
    ended = m.CircleEventChange.objects.filter(event_id=OuterRef("pk"), kind="cancelled").order_by("id").values("at")[:1]
    moment = Least(F("starts_at"), Subquery(ended), Value(at), output_field=DateTimeField())
    owner = F("living_organism_id")
    circle = _call("disc_audience", owner, F("circle_id"), Cast(Value(person.pk), BigIntegerField()), _text("MEMBERS"),
                   moment, output=BooleanField())
    home = _call("s015_fold_effective_state", _text("core_livingorganism"), owner, moment, moment, output=TextField())
    items = list(circle_events.visible_events(person, at).filter(starts_at__gte=start, starts_at__lt=end).alias(
        in_circle=Case(When(circle_id__isnull=False, then=circle), default=False, output_field=BooleanField()),
        in_whole=Case(When(circle_id=None, then=_was_member(person, owner, moment)), output_field=TextField()),
        whole_state=Case(When(circle_id=None, then=home), output_field=TextField()),
    ).filter(Q(in_circle=True) | Q(in_whole="ACTIVE", whole_state="ACTIVE")))
    names = _record_names.organisation_labels(owner_ids={i.living_organism_id for i in items}, cut=at)
    return guest_account.month(person, at, start, end, {i.pk for i in items}) + [
        dict(at=i.starts_at, kind="event", title=i.title, url=circle_events.url(i), cancelled=i.cancelled,
             facts=["Online" if i.online else "In person", names[i.living_organism_id][0]]) for i in items]


def classes(person, at, start, end):
    cards = {c.row.delivery_id: c for c in reversed(education_my_courses.my_takings(person))
             if c.shown and c.row.membership.state == "ACTIVE"}
    if not cards:
        return []
    owner = Case(*(When(delivery_id=key, then=Value(c.row.membership.living_organism_id)) for key, c in cards.items()),
                 output_field=BigIntegerField())
    moment = Least(F("starts_at"), Value(at), output_field=DateTimeField())
    rows = []
    for slot in m.ScheduledClass.objects.filter(delivery_id__in=cards, starts_at__gte=start, starts_at__lt=end).alias(
            member=_was_member(person, owner, moment)).filter(member="ACTIVE").select_related("item"):
        card = cards[slot.delivery_id]
        past = slot.starts_at < at
        # A class that began before this person enrolled, or after their place ended, never stood in their list.
        if past and slot.starts_at < card.row.occurred_at:
            continue
        if card.status != "Live" and not (past and slot.starts_at < card.state.ends_at):
            continue
        rows.append(dict(at=slot.starts_at, kind="class", title=f"{card.title}, session {slot.item.position}",
                         url=reverse("my_course", args=[card.taking]), cancelled=False, facts=[card.organisation]))
    return rows


def meetings(person, at, start, end):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        return []
    rows = discussion._rows("""
        WITH boards AS MATERIALIZED (
            SELECT c.id,c.parent_organism_id FROM public.core_circle c
            JOIN public.core_identity i ON i.id=%(person)s JOIN public.auth_user u ON u.id=i.credential_id
            WHERE c.kind='GOVERNANCE' AND i.access_state='active' AND u.is_active
              AND public.meeting_trustee(c.id,i.id,%(at)s))
        SELECT b.parent_organism_id AS owner, lo.organism_id AS org, m.meeting_uuid AS uid, m.starts_at, m.title,
               coalesce(z.closed_at<m.starts_at,false) AS cancelled
        FROM boards b JOIN public.core_livingorganism lo ON lo.id=b.parent_organism_id
        JOIN public.core_boardmeeting m ON m.board_id=b.id
        LEFT JOIN LATERAL (SELECT min(c.closed_at) AS closed_at FROM public.core_boardmeetingclose c
                           WHERE c.meeting_id=m.id AND c.closed_at<=%(at)s) z ON true
        WHERE NOT EXISTS (SELECT FROM demo_room d WHERE d.org=lo.id)
          AND m.starts_at>=%(start)s AND m.starts_at<%(end)s
          AND public.meeting_trustee(b.id,%(person)s,least(m.starts_at,z.closed_at,%(at)s))
    """, dict(person=person.pk, at=at, start=start, end=end))
    names = _record_names.organisation_labels(owner_ids={r["owner"] for r in rows}, cut=at)
    return [dict(at=r["starts_at"], kind="board", title=r["title"], cancelled=r["cancelled"],
                 url=reverse("board_meeting", args=[r["org"], r["uid"]]), facts=[names[r["owner"]][0]]) for r in rows]


def named(value):
    # "2027-01" names a month. Whatever names no real month gives None.
    found = re.fullmatch(r"([0-9]{4})-(0[1-9]|1[0-2])", value or "")
    return date(int(found[1]), int(found[2]), 1) if found and int(found[1]) in YEARS else None


def _place(day, chosen, keep):
    address = f"{reverse('event-list')}?month={day.year:04d}-{day.month:02d}"
    return address + (f"&day={day.day}" if chosen else "") + (f"&{keep}" if keep else "") + ("#day" if chosen else "")


def _spoken(rows):
    counts = [(sum(r["kind"] == kind and not r["cancelled"] for r in rows), word) for kind, word in WORDS.items()]
    counts.append((sum(r["cancelled"] for r in rows), "cancelled"))
    return ", ".join(f"{n} {word if n == 1 or word == 'cancelled' else word + ('es' if word == 'Class' else 's')}"
                     for n, word in counts if n)


def month(person, asked, chosen, keep=""):
    try:
        with _draft_snapshot.home_read():
            now, name = database_now(), event_hours.own_zone(person)
    except Exception as exc:
        log.warning("Calendar clock unavailable (%s)", type(exc).__name__)
        return dict(failed=True)
    zone = ZoneInfo(name)
    today = now.astimezone(zone).date()
    first = named(asked) or today.replace(day=1)
    weeks = Calendar().monthdatescalendar(first.year, first.month)
    # One day more at each side, whatever the zone. The reader's own clock then decides the day.
    start = datetime.combine(weeks[0][0] - timedelta(days=1), datetime.min.time(), timezone.utc)
    end = datetime.combine(weeks[-1][-1] + timedelta(days=2), datetime.min.time(), timezone.utc)
    found, failed = {}, False
    for read in (events, classes, meetings):
        try:
            with _draft_snapshot.home_read():
                rows = read(person, database_now(), start, end)
        except Exception as exc:
            log.warning("Calendar month source %s unavailable (%s)", read.__name__, type(exc).__name__)
            failed = True
            continue
        for row in rows:
            local = row["at"].astimezone(zone)
            found.setdefault(local.date(), []).append(dict(row, clock=f"{local:%H:%M}", word=WORDS[row["kind"]]))
    for rows in found.values():
        rows.sort(key=lambda r: (r["at"], r["url"]))
    inside = [day for week in weeks for day in week if day.month == first.month]
    day = next((d for d in inside if chosen and str(d.day) == chosen), None)
    opened = day is not None
    if day is None:
        day = today if today in inside else next((d for d in inside if d in found), None)
    grid = []
    for week in weeks:
        cells = []
        for d in week:
            rows = found.get(d, [])
            cells.append(dict(day=d, rows=rows[:SHOWN], more=len(rows) - SHOWN if len(rows) > SHOWN else 0,
                              dots=rows[:SHOWN], outside=d.month != first.month, today=d == today, chosen=d == day,
                              url=_place(d, True, keep),
                              words=", ".join(filter(None, [f"{d:%A} {d.day} {d:%B}", "today" if d == today else "", _spoken(rows)]))))
        grid.append(cells)
    before, after = first - timedelta(days=1), inside[-1] + timedelta(days=1)
    return dict(first=first, weeks=grid, week=WEEK, failed=failed, words=WORDS.values(), zone=name.replace("_", " "),
                before=_place(before, False, keep), after=_place(after, False, keep), day=day, opened=opened,
                before_name=before, after_name=after, rows=found.get(day, []), empty=not any(d in found for d in inside))


def planning(request, person):
    # Where this person may plan an event. `scope` decides, as it does when the form opens: ask it only where they hold an office.
    places = []
    at = database_now()
    for owner in {r["owner"] for r in whole.audience(at, person=person.pk)}:
        if whole.coordinator(owner, person.pk, at):
            places.append((owner, None))
    mine = {r["circle"] for r in circle_events.members(at, person=person.pk)}
    held = {circle for circle, holders in _coordinators_many(mine, at).items() if person.pk in holders}
    places.extend((c.parent_organism_id, c) for c in m.Circle.objects.filter(pk__in=held))
    orgs = m.LivingOrganism.objects.in_bulk({owner for owner, _ in places})
    rows = []
    for owner, circle in places:
        org = orgs[owner].organism_id
        try:
            if not circle_events.scope(request, org, circle and circle.circle_uuid)[4]:
                continue
        except navigation.NavigationUnavailable:
            continue
        name = _record_names.full_name_and_short_label(owner_id=owner, cut=at)[0]
        if circle:
            rows.append(dict(name=_record_names.full_name_and_short_label(owner_id=owner, cut=at, circle=circle)[0], under=name,
                             url=reverse("circle_event_plan", args=[org, circle.circle_uuid])))
        else:
            rows.append(dict(name=name, under="The whole organisation", url=reverse("organisation_event_plan", args=[org])))
    return sorted(rows, key=lambda r: ((r["under"] if r["under"] != "The whole organisation" else r["name"]).casefold(),
                                       r["under"] != "The whole organisation", r["name"].casefold()))


def plan_address(request, keep=""):
    try:
        with _draft_snapshot.home_read():
            places = planning(request, request.intevia_identity)
    except Exception as exc:
        log.warning("The places to plan an event could not be read (%s)", type(exc).__name__)
        return ""
    if len(places) > 1:
        return reverse("event-calendar-plan") + (f"?{keep}" if keep else "")
    return places[0]["url"] if places else ""


def kept(request):
    # The organisation that the person came from stays in every address of this page.
    try:
        return f"org={UUID(request.GET['org'])}"
    except (KeyError, ValueError):
        return ""


@personal_response
@login_required(login_url="login")
@require_safe
def plan(request):
    try:
        with _draft_snapshot.home_read():
            places = planning(request, request.intevia_identity)
    except Exception as exc:
        log.warning("The places to plan an event could not be read (%s)", type(exc).__name__)
        return render(request, "core/event_plan_where.html", dict(failed=True), status=503)
    if not places:
        return circle_events.unavailable(request)
    if len(places) == 1:
        return redirect(places[0]["url"])
    return render(request, "core/event_plan_where.html", dict(places=places))
