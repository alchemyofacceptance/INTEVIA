import logging
import re
import unicodedata
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import HttpResponse
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_safe

from core import event_series, circle_events as events, event_hours as hours, models as m
from core.cache import personal_response
from src.intevia.services import _draft_snapshot, _record_names, discussion, education_my_courses, member_navigation
from src.intevia.services.clock import database_now


def circles(person, at):
    answers = m.CircleEventReply.objects.filter(person=person, event_id=OuterRef("pk"))
    items = list(events.visible_events(person, at).filter(starts_at__gte=at, cancelled=False)
                 .annotate(coming=Subquery(answers.values("coming")[:1])))
    names = _record_names.organisation_labels(owner_ids={i.living_organism_id for i in items}, cut=at)
    pair = hours.clocks(person, names)
    labels = {True: "You said yes", False: "You said no", None: "You have not answered"}
    from core import guest_account
    return guest_account.rows(person, at, calendar=True) + [dict(at=i.starts_at, kind="Circle event" if i.circle_id else "Organisation event", title=i.title, url=events.url(i), stamp=events.when(i, pair),
                 organisation=names[i.living_organism_id][0], shift=event_series.shift(i, pair[0]), line=labels[i.coming]) for i in items]


def classes(person, at):
    cards = {c.row.delivery_id: c for c in education_my_courses.my_takings(person)
             if c.shown and c.status == "Live" and c.row.membership.state == "ACTIVE"}
    pair = hours.clocks(person, (c.row.membership.living_organism_id for c in cards.values()))
    rows = []
    for slot in m.ScheduledClass.objects.filter(delivery_id__in=cards, starts_at__gte=at).select_related(
            "item", "delivery"):
        card = cards[slot.delivery_id]
        duration = (slot.ends_at - slot.starts_at).total_seconds() / 60
        rows.append(dict(at=slot.starts_at, kind="Class", title=f"{card.title}, session {slot.item.position}",
                         url=reverse("my_course", args=[card.taking]), organisation=card.organisation,
                         stamp=hours.display(slot.starts_at, duration, card.row.membership.living_organism_id, pair),
                         line="You are enrolled"))
    return rows


def meetings(person, at):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        return []
    rows = discussion._rows("""
        WITH boards AS MATERIALIZED (
            SELECT c.id,c.parent_organism_id FROM public.core_circle c
            JOIN public.core_identity i ON i.id=%(person)s JOIN public.auth_user u ON u.id=i.credential_id
            WHERE c.kind='GOVERNANCE' AND i.access_state='active' AND u.is_active
              AND public.meeting_trustee(c.id,i.id,%(at)s))
        SELECT b.parent_organism_id AS owner, lo.organism_id AS org, m.meeting_uuid AS uid,
               m.starts_at, m.zone, m.title
        FROM boards b JOIN public.core_livingorganism lo ON lo.id=b.parent_organism_id
        JOIN public.core_boardmeeting m ON m.board_id=b.id
        WHERE NOT EXISTS (SELECT FROM demo_room d WHERE d.org=lo.id)
          AND m.starts_at>=%(at)s AND public.meeting_phase(m.id,%(at)s)<>'CLOSED'
    """, dict(person=person.pk, at=at))
    names = _record_names.organisation_labels(owner_ids={r["owner"] for r in rows}, cut=at)
    pair = hours.clocks(person, names)
    return [dict(at=r["starts_at"], kind="Board meeting", title=r["title"],
                 url=reverse("board_meeting", args=[r["org"], r["uid"]]), organisation=names[r["owner"]][0],
                 stamp=hours.display(r["starts_at"], None, r["owner"], pair),
                 line="The Board") for r in rows]


def calendar(person, limit=None):
    rows, failed = [], False
    for read in (circles, classes, meetings):
        try:
            with _draft_snapshot.home_read():
                found = read(person, database_now())
            rows.extend(found)
        except Exception as exc:
            logging.getLogger(__name__).warning("Calendar source %s unavailable (%s)", read.__name__, type(exc).__name__)
            failed = True
    rows.sort(key=lambda r: (r["at"], r["url"]))
    return dict(rows=rows[:limit], failed=failed)


def escape(value):
    return value.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def fold(line):
    parts = [b""]
    for char in line:
        data = char.encode()
        if len(parts[-1]) + len(data) > 75:
            parts.append(b" ")
        parts[-1] += data
    return b"\r\n".join(parts)


def observances(item):
    # This is a single occurrence. Include the initial offset and any transition during it.
    zone = ZoneInfo(item.zone)
    t = item.starts_at - timedelta(days=1)
    end = item.starts_at + timedelta(minutes=item.minutes)
    before = t.astimezone(zone)
    while t <= end:
        local = t.astimezone(zone)
        if t == item.starts_at - timedelta(days=1) or local.utcoffset() != before.utcoffset():
            kind = "DAYLIGHT" if local.dst() else "STANDARD"
            onset = t.astimezone(timezone(before.utcoffset()))
            yield from (f"BEGIN:{kind}", f"DTSTART:{onset:%Y%m%dT%H%M%S}",
                        f"TZOFFSETFROM:{before:%z}", f"TZOFFSETTO:{local:%z}", f"END:{kind}")
        before = local
        t += timedelta(minutes=1)


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def download(request, org, event, circle=None):
    try:
        _, group, at, _, _ = events.scope(request, org, circle)
    except member_navigation.NavigationUnavailable:
        return events.unavailable(request)
    item = m.CircleEvent.objects.filter(circle_id=group.pk, event_uuid=event, living_organism_id=group.parent_organism_id
                                       ).exclude(changes__kind="cancelled").first()
    if not item or not item.starts_at:
        return events.unavailable(request)
    return calendar_file(item, at, request.build_absolute_uri(events.url(item)))


# Windows keeps these names for itself, also with an ending after them.
_WINDOWS = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])\s*(\.|$)", re.IGNORECASE)


def file_name(title, day):
    # The event's name and its day. Signs that a computer refuses in a name of a file, and those nobody can see, become a space.
    words = "".join(" " if c in '<>:"/\\|?*' or unicodedata.category(c)[0] in "CZ" else c for c in title)
    words = " ".join(words.split()).strip(". ").encode()[:160].decode(errors="ignore").strip(". ")
    if not words or _WINDOWS.match(words):
        words = f"Event {words}".strip()
    return f"{words} {day.day} {day:%b %Y}.ics"


def calendar_file(item, at, page=None):
    event = item.event_uuid
    local = item.starts_at.astimezone(ZoneInfo(item.zone))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//INTEVIA//Circle events//EN", "CALSCALE:GREGORIAN",
             "BEGIN:VTIMEZONE", "TZID:"+item.zone, *observances(item), "END:VTIMEZONE", "BEGIN:VEVENT",
             f"UID:{event}@intevia", f"DTSTAMP:{at:%Y%m%dT%H%M%SZ}", f"SEQUENCE:{item.changes.count()-1}",
             f"DTSTART;TZID={item.zone}:{local:%Y%m%dT%H%M%S}", f"DURATION:PT{item.minutes}M",
             "SUMMARY:"+escape(item.title), *(["URL:"+page] if page else []),
             "END:VEVENT", "END:VCALENDAR"]
    result = HttpResponse(b"\r\n".join(map(fold, lines))+b"\r\n", content_type="text/calendar; charset=utf-8")
    result["Content-Disposition"] = content_disposition_header(True, file_name(item.title, local))
    return result
