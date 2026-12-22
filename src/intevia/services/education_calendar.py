"""Civil days and complete Educator-led calendars. No host time or implicit DST choice."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import connection

from .education_circle_authority import CourseRefused, require

# C1-125 has no regional organisation setting yet. Keep this on every commitment.
BASIS = "UTC"
_INVALID = "Choose a valid calendar date."
_ZONE = "Choose a valid named time zone or UTC."
_MISSING = "Enter one class for every Session in Release order."


@dataclass(frozen=True)
class ClassTime:
    item: int  # the released item, not the reusable Session
    starts_on: date
    start_time: time
    ends_on: date
    end_time: time
    start_offset: int | None = None  # seconds east of UTC, only needed in a fold
    end_offset: int | None = None


@dataclass(frozen=True)
class Calendar:
    opens_on: date
    starts_on: date
    ends_on: date
    classes: tuple[ClassTime, ...]
    zone: str | None = None  # None means the displayed UTC default


@dataclass(frozen=True)
class Window:
    opens_at: datetime
    starts_at: datetime
    ends_at: datetime
    intervals: tuple[tuple[int, datetime, datetime], ...]

    def open_at(self, at):
        return self.opens_at <= at < self.ends_at


def zone_info(name):
    require(type(name) is str and name and "\x00" not in name, _ZONE)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise CourseRefused(_ZONE) from None


def check_zone(zone, *, optional=False):
    if optional and zone is None:
        return
    require(type(zone) is str and zone and "\x00" not in zone, _ZONE)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT public.sc_utc_alias(tz.name),
                   (tz.name='UTC' OR tz.name ~ '^[A-Z][A-Za-z_]+(/[A-Za-z0-9_+-]+)+$')
              FROM (VALUES (%s::text)) AS tz(name)
            """,
            [zone],
        )
        alias, valid = cursor.fetchone()
    require(alias is not True, "That is UTC. Choose UTC.")
    require(alias is False and valid, _ZONE)
    zone_info(zone)


def occurrences(day, clock, zone):
    require(type(day) is date and type(clock) is time and clock.tzinfo is None, _INVALID)
    basis = zone_info(zone)
    local = datetime.combine(day, clock)
    possible = {}
    try:
        for fold in (0, 1):
            wall = local.replace(tzinfo=basis, fold=fold)
            instant = wall.astimezone(UTC)
            if instant.astimezone(basis).replace(tzinfo=None) == local:
                possible[instant] = int(wall.utcoffset().total_seconds())
    except OverflowError:
        raise CourseRefused(_INVALID) from None
    return tuple(sorted(possible.items()))


def civil(day, clock, zone, offset=None):
    require(offset is None or type(offset) is int, "Check the time offset.")
    possible = [instant for instant, seconds in occurrences(day, clock, zone)
                if offset is None or seconds == offset]
    require(possible, "Choose a valid local time and offset for this date.")
    require(len(possible) == 1, "This time occurs twice. Choose the first or second time.")
    return possible[0]


def opening(day, basis=BASIS):
    return civil(day, time.min, basis)


def seat_limit(value):
    require(value is None or (type(value) is int and 0 < value <= 2147483647),
            "Enter a whole number of places above zero or leave it blank.")


def window(calendar, items, basis=BASIS):
    require(type(calendar) is Calendar, "Enter the enrolment opening date, start date and end date.")
    first, start, last = calendar.opens_on, calendar.starts_on, calendar.ends_on
    require(all(type(day) is date for day in (first, start, last)) and last < date.max, _INVALID)
    require(max(first, start) <= last,
            "Choose an end date on or after both the start date and the enrolment opening date.")
    opens, begins, ends = (opening(day, basis) for day in (first, start, last + timedelta(days=1)))
    require(max(opens, begins) < ends, _INVALID)
    rows = calendar.classes
    require(type(rows) is tuple and items and len(rows) == len(items), _MISSING)
    zone = BASIS if calendar.zone is None else calendar.zone
    spans = []
    for position, (item, row) in enumerate(zip(items, rows, strict=True), 1):
        require(type(row) is ClassTime and type(row.item) is int and row.item == item, _MISSING)
        require(None not in (row.starts_on, row.start_time, row.ends_on, row.end_time),
                f"Enter the start and end times for class {position}.")
        left = civil(row.starts_on, row.start_time, zone, row.start_offset)
        right = civil(row.ends_on, row.end_time, zone, row.end_offset)
        require(left < right, f"Choose an end after the start for class {position}.")
        require(begins <= left and right < ends,
                f"Class {position} must start and finish within the Course dates.")
        spans.append((item, left, right))
    return Window(opens, begins, ends, tuple(spans))


def warning(zone):
    if zone is None or zone == BASIS:
        return ""
    return "During Beta you can choose a time zone other than UTC. After Beta this will need a subscription."
