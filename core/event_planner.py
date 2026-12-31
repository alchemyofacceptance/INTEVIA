from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from itertools import combinations
from functools import lru_cache
from zoneinfo import ZoneInfo

from django.db.models import F
from django.shortcuts import render

from core import event_hours as hours, models as m
from src.intevia.services import education_calendar
from src.intevia.services.education_circle_authority import CourseRefused

REGIONS = ("Americas", "Europe, Africa and the Middle East", "Asia and the Pacific")
UNKNOWN = "Zone not known"


@lru_cache(maxsize=2048)
def region(zone, year):
    basis = ZoneInfo(zone)
    offset = min(datetime(year, month, 15, tzinfo=basis).utcoffset() for month in (1, 7))
    return REGIONS[0 if offset <= timedelta(hours=-2) else 1 if offset < timedelta(hours=4.5) else 2]


def zone_of(row):
    return (hours.checked(row.zone) or hours.checked(row.browser_zone)) if row else ""


def rating(row, start, minutes):
    basis = ZoneInfo(zone_of(row) or "UTC")
    here = start.astimezone(basis)
    finish = (start + timedelta(minutes=minutes)).astimezone(basis)
    if not row:
        bounds = time(8), time(21)
    elif row.every_day:
        bounds = row.from_time, row.to_time
    else:
        bounds = tuple(time.fromisoformat(v) for v in row.days.get(hours.DAYS[here.weekday()], []))
    if bounds and here.date() == finish.date() and here.time() >= bounds[0] and finish.time() <= bounds[1]:
        return "In your usual hours"
    if here.hour < 6 or here.hour >= 23:
        return "In the night for you"
    return "Early for you" if here.time() < (bounds[0] if bounds else time(8)) else "Outside your usual hours"


def busy(people, start, end):
    spans = defaultdict(list)
    replies = m.CircleEventReply.objects.filter(
        coming=True, person_id__in=people, event__starts_at__lt=end,
        event__starts_at__gte=start - timedelta(days=1)
    ).exclude(event__changes__kind="cancelled")
    for person, at, duration in replies.values_list("person_id", "event__starts_at", "event__minutes"):
        spans[person].append((at, at + timedelta(minutes=duration)))
    classes = m.CourseEnrolment.objects.filter(
        learner_id__in=people, ended_at__isnull=True, membership__state="ACTIVE",
        membership__identity_id=F("learner_id"), delivery__classes__starts_at__lt=end,
        delivery__classes__ends_at__gt=start)
    for person, a, b in classes.values_list("learner_id", "delivery__classes__starts_at", "delivery__classes__ends_at"):
        spans[person].append((a, b))
    return spans


def overlaps(spans, start, minutes):
    return any(a < start + timedelta(minutes=minutes) and b > start for a, b in spans)


def counts(people, profiles, spans, start, minutes):
    totals = Counter()
    parts = defaultdict(Counter)
    inside = set()
    for person in people:
        row = profiles.get(person)
        zone = zone_of(row)
        area = region(zone, start.year) if zone else UNKNOWN
        label = rating(row, start, minutes)
        state = "inside" if label == "In your usual hours" else "night" if label == "In the night for you" else "outside"
        clash = overlaps(spans.get(person, ()), start, minutes)
        if state == "inside":
            inside.add(person)
        for group in (totals, parts[area]):
            group[state] += 1
            group["total"] += 1
            group["clashes"] += int(clash)
    rows = [dict(parts[name], name=name) for name in (*REGIONS, UNKNOWN) if name in parts]
    return dict(totals, parts=rows), inside


def suggestions(day, zone, minutes, people, at, selected=""):
    profiles = {r.identity_id: r for r in m.PersonHours.objects.filter(identity_id__in=people)}
    base = datetime.combine(day, time.min, tzinfo=timezone.utc)
    spans = busy(people, base - timedelta(days=1), base + timedelta(days=3))
    strip, groups = [], {}
    for hour in range(24):
        slot = dict(hour=f"{hour:02}", value=f"{hour:02}:00")
        strip.append(slot)
        try:
            start = education_calendar.civil(day, time(hour), zone)
        except CourseRefused:
            continue
        row, inside = counts(people, profiles, spans, start, minutes)
        groups[hour] = (inside, start)
        slot.update(row, available=start > at, inside=len(inside), night=row.get("night", 0),
                    outside=row.get("outside", 0), shade="most" if len(inside)*4 >= len(people)*3
                    else "some" if len(inside)*2 >= len(people) else "few")
    ranked = sorted((r for r in strip if r.get("available")),
                    key=lambda r: (-r["inside"], r["night"], r["clashes"], r["hour"]))
    for row in ranked[:3]:
        row["segments"] = [k for k in ("inside", "outside", "night") for _ in range(row[k])]
    focus = next((r for r in ranked if r["value"] == selected), ranked[0] if ranked else None)
    twin = None
    score = (-1, 0)
    if ranked and ranked[0]["inside"] < len(people):
        for a, b in combinations(ranked, 2):
            first, t1 = groups[int(a["hour"])]
            second, t2 = groups[int(b["hour"])]
            candidate = (len(first | second), -a["clashes"] - b["clashes"])
            if abs(t1-t2) >= timedelta(minutes=minutes) and candidate > score:
                score = candidate
                twin = dict(first=a["value"], second=b["value"], total=score[0])
    return dict(twin=twin, strip=strip, best=ranked[:3], focus=focus, assumed=len(people) - len(profiles),
                ask=len(profiles)*2 < len(people), day=day,
                imperfect=bool(ranked and ranked[0]["inside"] < len(people)))


def choose(request, context, form, people, at):
    data = form.cleaned_data
    result = suggestions(data["day"], data["zone"], data["minutes"], people, at, request.POST.get("pick"))
    carry = [(k, request.POST.get(k, "")) for k in form.fields if k != "time"]
    return render(request, "core/event_planner.html", dict(context, single=not data.get("every"), carry=carry, title=data["title"], **result))
