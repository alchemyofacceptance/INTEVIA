from calendar import monthrange
from datetime import date, timedelta
from uuid import uuid5, UUID
from zoneinfo import ZoneInfo

from django import forms

from core import models as m
from src.intevia.services.education_calendar import civil
from src.intevia.services.education_circle_authority import CourseRefused

STEPS = {"week": 7, "fortnight": 14, "four": 28}
NAMES = {"week": "Every week", "fortnight": "Every two weeks", "four": "Every four weeks", "month": "Every month"}


def nth(first, every, n):
    if every in STEPS:
        return first + timedelta(days=n * STEPS[every])
    year, month = divmod(first.month - 1 + n, 12)
    year += first.year
    return date(year, month + 1, min(first.day, monthrange(year, month + 1)[1]))


def schedule(day, clock, zone, every, times, last):
    if bool(times) == bool(last):
        raise forms.ValidationError("Choose either a number of events or a last day.")
    try:
        days = []
        for n in range(times or 27):
            current = nth(day, every, n)
            if last and current > last:
                break
            days.append(civil(current, clock, zone))
    except (OverflowError, ValueError, CourseRefused):
        raise forms.ValidationError("Choose a time that occurs once on every date in this repeat.")
    if not 2 <= len(days) <= 26 or days[-1].year >= 9999:
        raise forms.ValidationError("Choose between 2 and 26 events.")
    return days


def create(actor, group, at, uid, form):
    from core.circle_events import make, FIELDS
    d = form.cleaned_data
    row = m.CircleEventSeries.objects.create(
        living_organism_id=group.parent_organism_id, circle=group if group.pk else None, made_by=actor,
        every=d["every"], local_time=d["time"], zone=d["zone"], first_on=d["day"],
        last_on=d["last_on"], times=d["times"])
    for index, start in enumerate(d["dates"], 1):
        key = uid if index == 1 else str(uuid5(UUID(uid), str(index)))
        fields = {k: d[k] for k in FIELDS}
        fields.update(series=row, number=index, starts_at=start)
        event = make(actor, group, at, key, fields)
        if index == 1:
            first = event
    return first


def label(item, moved=False):
    s = item.series
    local = item.starts_at.astimezone(ZoneInfo(item.zone))
    text = NAMES[s.every]
    ending = f"until {s.last_on.day} {s.last_on:%B %Y}" if s.last_on else f"{s.times} events"
    if moved:
        # A change to one event gives it a day or a time that the others do not have.
        return f"{text} · {ending}"
    if s.every == "week":
        text = f"Every {local:%A}"
    return f"{text} at {local:%H:%M} in {item.zone.replace('_', ' ')} · {ending}"


def shift(item, zone):
    if not item.series_id or item.zone != item.series.zone:
        return ""
    s = item.series
    first = civil(s.first_on, s.local_time, s.zone)
    local, reader = ZoneInfo(item.zone), ZoneInfo(zone)
    def difference(instant, origin):
        return instant.astimezone(reader).utcoffset() - instant.astimezone(origin).utcoffset()
    delta = int((difference(item.starts_at, local) - difference(first, ZoneInfo(s.zone))).total_seconds() / 60)
    if not delta:
        return ""
    n = abs(delta)
    amount = "one hour" if n == 60 else f"{n} minutes" if n % 60 else f"{n//60} hours"
    return f"This week it starts {amount} {'later' if delta > 0 else 'earlier'} for you."


def remaining(item, at):
    return list(m.CircleEvent.objects.select_for_update().filter(
        series_id=item.series_id, circle_id=item.circle_id, living_organism_id=item.living_organism_id,
        number__gte=item.number, starts_at__gt=at).exclude(changes__kind="cancelled").order_by("number"))
