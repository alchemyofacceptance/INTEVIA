"""Calendar-day presentation of a Service Project's optional activity plan."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import models
from src.intevia.services.clock import database_now

DAY = timedelta(days=1)
ORDER = "The planned finish cannot be before the planned start."
BAD_DATE = "Write each day as a date, or leave it empty."
START = "Planned start"
FINISH = "Planned finish"


def parse_days(start, finish):
    try:
        a, b = (date.fromisoformat(v.strip()) if v.strip() else None for v in (start, finish))
    except (ValueError, AttributeError):
        raise ValueError(BAD_DATE) from None
    check_days(a, b)
    return a, b


def check_days(a, b):
    if any(v is not None and (not isinstance(v, date) or isinstance(v, datetime)) for v in (a, b)):
        raise ValueError(BAD_DATE)
    if a and b and b < a:
        raise ValueError(ORDER)
    return a, b


def inputs(data, prefix="", row=None):
    """Retain even invalid submitted words; absent old fields do not erase a plan."""
    result = {}
    for field in ("planned_start", "planned_finish"):
        key = prefix + field
        old = getattr(row, field, None)
        result[field] = data.get(key, old.isoformat() if old else "")
    return result | {"start_name": prefix+"planned_start", "finish_name": prefix+"planned_finish"}


def read_inputs(values):
    return parse_days(values.get("planned_start", ""), values.get("planned_finish", ""))


def plain_activities(text):
    """Older submitted forms still provide one literal name per line."""
    return [(raw.strip(), None, None) for raw in text.splitlines() if raw.strip()]


def new_rows(data, *, add=False):
    """Bounded server-side activity rows; names and dates survive another press."""
    if "activity_rows" not in data:
        names = data.get("activities", "").splitlines()
        raw = [{"title": title} for title in names if title.strip()] or [{}]
    else:
        count = data.get("activity_rows", "")
        count = min(60, max(1, int(count))) if count.isascii() and count.isdecimal() and len(count) <= 2 else 1
        raw = [{"title": data.get(f"a{n}_name", ""), **inputs(data, f"a{n}_")} for n in range(1, count+1)]
    if add and len(raw) < 60:
        raw.append({})
    return [dict(number=n, title=row.get("title", ""), plan={
        "planned_start": row.get("planned_start", ""), "planned_finish": row.get("planned_finish", ""),
        "start_name": f"a{n}_planned_start", "finish_name": f"a{n}_planned_finish",
    }, error="") for n, row in enumerate(raw, 1)]


def read_rows(rows):
    """Do not write a project if even one entered row is invalid."""
    result, valid = [], True
    for row in rows:
        title = row["title"].strip()
        try:
            start, finish = read_inputs(row["plan"])
            if not title and (start or finish):
                raise ValueError("Give this activity a name.")
            if len(title) > 300:
                raise ValueError("Use no more than 300 characters for the activity name.")
            if title:
                result.append((title, start, finish))
        except ValueError as error:
            row["error"] = str(error)
            valid = False
    return result if valid else None


def activity_days(row, zone):
    return [dict(label=label, day=day_words(day)) for label, day in (
        ("Planned start", row.planned_start), ("Planned finish", row.planned_finish),
        ("Started", local_day(row.started_at, zone)), ("Finished", local_day(row.ended_at, zone))
    ) if day]


def day_words(day):
    return f"{day.day} {day:%B %Y}"


def zone_for(project):
    return ZoneInfo(models.OrganisationClock.objects.filter(living_organism_id=project.living_organism_id)
                    .values_list("zone", flat=True).first() or "UTC")


def local_day(stamp, zone):
    return stamp.astimezone(zone).date() if stamp else None


def project_day(project):
    # Existing forms store a calendar date as 23:59 UTC; preserve that nominal date,
    # rather than shifting an already-entered deadline east of Greenwich.
    return project.due_at.astimezone(timezone.utc).date() if project.due_at else None


def _plural(n):
    return f"{n} day" + ("" if n == 1 else "s")


def _facts(row, today, due, zone, stopped=None):
    start, finish = row.planned_start, row.planned_finish
    began, ended = local_day(row.started_at, zone), local_day(row.ended_at, zone)
    complete = row.status == "COMPLETE"
    actual_end = ended if complete else min(today, stopped) if stopped else today
    late = bool(not complete and ((finish and (stopped or today) > finish) or
                 (not began and start and (stopped or today) > start)))
    spans = []
    if began and actual_end and actual_end >= began:
        # Closed calendar intervals; split at the first day AFTER each due day.
        bounds = {began.toordinal(), actual_end.toordinal()+1}
        for cut in (finish, due):
            if cut and began <= cut < actual_end:
                bounds.add(cut.toordinal()+1)
        bounds = sorted(bounds)
        for a, b in zip(bounds, bounds[1:]):
            colour = ("red" if due and a > due.toordinal() else "amber" if finish and a > finish.toordinal()
                      else "green" if complete else "purple")
            spans.append((a, b, colour, False))
        if not complete and not stopped and finish and finish > today:
            a, b = today.toordinal()+1, finish.toordinal()+1
            _outline(spans, a, b, due, False)
    elif not began and (start or finish):
        a, b = (start or finish).toordinal(), (finish or start).toordinal()+1
        _outline(spans, a, b, due, late)
    dates = []
    for label, day in (("Planned start", start), ("Planned finish", finish), ("Started", began), ("Finished", ended)):
        if day:
            dates.append(f"{label} {day_words(day)}")
    if complete:
        activity_miss = max(0, (ended-finish).days) if ended and finish else 0
        project_miss = max(0, (ended-due).days) if ended and due else 0
        if activity_miss:
            words = f"Done · {_plural(activity_miss)} late"
            if project_miss:
                overlap = min(project_miss, activity_miss)
                words += f", {overlap} of them after the project was due"
                if project_miss > overlap:
                    words += f" · {_plural(project_miss)} after the project was due in all"
        elif project_miss:
            words = f"Done · {_plural(project_miss)} after the project was due"
        elif finish and ended:
            words = "Done on time"
        else:
            words = "Done"
        ring = "red" if project_miss else "amber" if activity_miss else "green"
        counted = "after" if project_miss else "late" if activity_miss else "on_time" if finish and ended else "undated"
    elif late:
        missed = finish if finish and (stopped or today) > finish else start
        shown_day = day_words(missed) if missed.year != today.year else f"{missed.day} {missed:%B}"
        words = f"Late · was {'due' if missed == finish else 'to start'} {shown_day}"
        ring = counted = None
    else:
        words = "In progress" if began else "Not started"
        if not began and due and (finish or start) and (finish or start) > due:
            words += " · planned after the project is due"
        ring = counted = None
    if stopped and not complete:
        words = "Stopped · " + words
    if not complete and began and actual_end and due and actual_end > due:
        words += f" · {_plural((actual_end-due).days)} after the project was due"
    if not dates:
        words += " · No dates yet"
    return dict(spans=merge_spans(spans), words=words, days=" · ".join(dates), late=late, ring=ring, counted=counted)


def merge_spans(spans):
    """Same-colour contiguous spans are one piece; preserve every real cut."""
    merged = []
    for a, b, colour, outline in spans:
        if merged and merged[-1][1] == a and merged[-1][2:] == (colour, outline):
            merged[-1] = (merged[-1][0], b, colour, outline)
        else:
            merged.append((a, b, colour, outline))
    return merged


def _outline(out, a, b, due, late):
    if late:
        out.append((a,b,"amber",True))
    elif due and a > due.toordinal():
        out.append((a,b,"amber",True))
    elif due and a <= due.toordinal() < b-1:
        cut = due.toordinal()+1
        out.extend([(a,cut,"planned",True),(cut,b,"amber",True)])
    else:
        out.append((a,b,"planned",True))


def _percentage(num, denom):
    return round(100*num/denom, 6)


def scale(low, high):
    """At most six marks, date positions on the same inclusive-day axis."""
    span = high-low
    if span <= 6:
        marks = list(range(low, high))
    elif span <= 42:
        step = max(2, (span+4)//5) if span <= 14 else 7
        marks = list(range(low, high, step))
    else:
        first = date.fromordinal(low)
        step = max(1, ((date.fromordinal(high-1).year-first.year)*12 +
                       date.fromordinal(high-1).month-first.month + 5)//5)
        marks = [low]
        month = first.year*12+first.month-1+step
        while len(marks) < 6:
            year, m = divmod(month,12)
            if year > 9999:
                break
            tick = date(year,m+1,1).toordinal()
            if tick >= high:
                break
            marks.append(tick)
            month += step
    return [{"left": _percentage(x-low,span), "label": (
        date.fromordinal(x).strftime("%d %b") if span <= 42 else date.fromordinal(x).strftime("%b %y"))}
        for x in marks[:6]]


def make(project, activities, listed, paging, *, can_plan, zone=None, today=None):
    """All admitted rows determine the scale and ring; paging controls the rows drawn."""
    zone = zone or zone_for(project)
    today = today or local_day(database_now(), zone)
    due = project_day(project)
    stopped = local_day(project.stopped_at, zone)
    facts = [_facts(row,today,due,zone,stopped) for row in activities]
    has_dates = any(row.started_at or row.ended_at or row.planned_start or row.planned_finish for row in activities)
    ring = {key: sum(f["ring"]==key for f in facts) for key in ("green","amber","red")}
    counts = {k: sum(f["counted"]==k for f in facts) for k in ("on_time","late","after","undated")}
    segments, offset = [], 0
    for colour, count in ring.items():
        if count:
            arc = _percentage(count,len(facts))
            segments.append(dict(colour=colour,arc=arc,rest=100-arc,offset=-offset))
            offset += arc
    breakdown = " · ".join(f"{counts[k]} {label}" for k,label in (
        ("on_time","on time"),("late","late"),("after","after the project was due"),("undated","finished without a planned finish"))
        if counts[k]) if due or any(row.planned_start or row.planned_finish for row in activities) else ""
    late = sum(f["late"] for f in facts)
    note = ("This project is late" if due and (stopped or today)>due and project.status != "COMPLETE" else
            f"{late} {'activity is' if late==1 else 'activities are'} late" if late else "")
    ring_info = dict(plan_segments=segments, plan_words=breakdown, plan_note=note,
                     plan_note_tone="error" if note=="This project is late" else "warning", planned_ring=True)
    if not has_dates:
        return dict(show=False, can_plan=can_plan),ring_info
    spans = [s for f in facts for s in f["spans"]]
    bounds = [today.toordinal(),today.toordinal()+1]
    if due: bounds += [due.toordinal(), due.toordinal()+1]
    for a,b,_,_ in spans: bounds += [a,b]
    for activity in activities:
        for d in (activity.planned_start,activity.planned_finish,local_day(activity.started_at,zone),local_day(activity.ended_at,zone)):
            if d: bounds += [d.toordinal(),d.toordinal()+1]
    low,high = min(bounds),max(bounds)
    span = high-low
    first = paging["start"]
    rows = []
    for item,f in zip(listed[first:first+len(paging["rows"])],facts[first:first+len(paging["rows"])]):
        row = dict(item, **f)
        spans = f["spans"]
        row["bars"] = [dict(left=_percentage(a-low,span),width=_percentage(b-a,span),colour=c,dashed=o,
                           first=i == 0 or spans[i-1][1] != a,
                           last=i == len(spans)-1 or spans[i+1][0] != b)
                       for i,(a,b,c,o) in enumerate(spans)]
        rows.append(row)
    return dict(show=True, rows=rows,ticks=scale(low,high),today=_percentage(today.toordinal()+1-low,span),
                today_words=day_words(today),due=_percentage(due.toordinal()+1-low,span) if due else None,
                due_words=day_words(due) if due else "",can_plan=can_plan),ring_info
