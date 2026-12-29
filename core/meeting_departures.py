"""A second trustee must confirm a lost connection before presence changes."""
from datetime import timedelta

from django.db import DatabaseError, transaction

from core import board_meetings as meetings, models
from core.meeting_rules import Refused

Step = models.MeetingDeparture
NOTICE = "Something has changed at this meeting."
NONE = "Nobody here can confirm this departure."
TENURE = "After the officers we use continuous Board service recorded here, then the earliest recorded seat."
PENDING = ("REPORT", "NEXT")


def at(m, person, t, roster):
    rows = list(Step.objects.filter(arrival__meeting=m).select_related("arrival", "asked").order_by("pk"))
    reports, latest = {}, {}
    for row in rows:
        latest[row.arrival_id] = row
        if row.action == "REPORT":
            reports[row.arrival_id] = row
    pending, back = [], None
    here = set(roster["arrivals"])
    for key, row in latest.items():
        if row.action == "YES" and row.arrival.identity_id == person.pk:
            if not models.BoardMeetingHere.objects.filter(meeting=m, identity=person, pk__gt=key).exists():
                back = row.pk
        if row.action not in PENDING or key not in here:
            continue
        first = reports[key]
        asked = row.asked_id in here and row.asked.identity_id == person.pk
        after = first.recorded + timedelta(minutes=1)
        move = row.asked_id not in here or t >= row.recorded + timedelta(minutes=2)
        next_id = meetings._one("public.meeting_next_witness(%s,%s,%s,%s,%s)",
                                m.pk, row.arrival.identity_id, first.actor_id, first.pk, t) if move else None
        pending.append(dict(invitation=row.pk, arrival=key, subject=row.arrival.identity_id, by=first.actor_id,
                            reason=first.reason, reported=first.recorded, asked=row.asked.identity_id,
                            confirm_from=after, can_yes=asked and t >= after, can_no=asked,
                            can_here=person.pk == row.arrival.identity_id,
                            can_next=bool(next_id and person.pk == first.actor_id and person.pk in roster["present"]),
                            message=NONE if move and not next_id else ""))
    return dict(revision=rows[-1].pk if rows else None, pending=pending, back=back, tenure=TENURE, notice=NOTICE)


def _write(m, person, arrival, action, previous=None, reason=""):
    try:
        with transaction.atomic():
            row = Step.objects.create(arrival_id=arrival, actor=person, previous_id=previous,
                                      action=action, reason=reason)
            row.refresh_from_db()
            return row
    except DatabaseError as error:
        if str(error).splitlines()[:1] == [NONE]:
            raise Refused(NONE) from None
        raise Refused("Check who is here, who was asked and when they can answer.") from None


@transaction.atomic
def report(meeting, person, arrival, reason):
    m = meetings._locked(meeting, person)
    meetings._open(m)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 240 or not reason.isprintable():
        raise Refused("Give the reason in one line of up to 240 characters.")
    if not models.BoardMeetingHere.objects.filter(meeting=m, pk=arrival).exists():
        raise Refused(meetings.CHANGED)
    return _write(m, person, arrival, "REPORT", reason=reason.strip())


@transaction.atomic
def _reply(meeting, person, invitation, action):
    m = meetings._locked(meeting, person)
    meetings._open(m)
    previous = Step.objects.filter(pk=invitation, arrival__meeting=m).first()
    if not previous:
        raise Refused(meetings.CHANGED)
    return _write(m, person, previous.arrival_id, action, previous.pk)


def answer(meeting, person, invitation, yes):
    if type(yes) is not bool:
        raise Refused("Choose Yes or No.")
    return _reply(meeting, person, invitation, "YES" if yes else "NO")


def still_here(meeting, person, invitation):
    return _reply(meeting, person, invitation, "HERE")


def ask_next(meeting, person, invitation):
    return _reply(meeting, person, invitation, "NEXT")


def back(meeting, person, departure):
    return _reply(meeting, person, departure, "BACK")
