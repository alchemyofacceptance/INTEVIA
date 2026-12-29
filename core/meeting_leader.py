"""Succession belongs to this meeting alone. PostgreSQL supplies the shared answer."""
from django.db import transaction

from core import board_meetings as meetings, meeting_rules as rules, models
from src.intevia.services.clock import database_now


def ensure_order(m, lo):
    """Called under the organisation and meeting locks, including on the first read after upgrade."""
    if meetings._phase(m, database_now()) == "CLOSED":
        return
    source = rules.sources(lo)
    current = rules._current(m.board, source)
    terms = {}
    for line in ("lead", "quorum", "casting"):
        row = current[line]
        agreed = row["agreement"]
        # Silence without an imported copy permits gathering and choosing a leader.
        # This does not confirm the terms of a vote.
        known = bool(agreed) or ("reading" not in source and row["usual"])
        terms[line] = dict(agreement=agreed.pk if agreed else None, value=row["value"] if known else None)
    mark = rules.digest(source)
    last = models.MeetingOrder.objects.filter(meeting=m).order_by("-pk").first()
    if not last or (last.source, last.terms) != (mark, terms):
        models.MeetingOrder.objects.create(meeting=m, source=mark, terms=terms)


def _selection(m, person, t=None):
    t = t or database_now()
    phase = meetings._phase(m, t)
    if phase == "CLOSED":
        end = meetings.snapshot(m, person)
        return dict(state="CLOSED", leader=end["leader"], phase=phase, mark=None)
    now = meetings._one("public.meeting_selection(%s,%s)", m.pk, t)
    now.setdefault("leader", None)
    now["phase"] = phase
    now["mark"] = rules.digest([m.pk, now])
    now["can_propose"] = phase == "OPEN" and now["state"] in ("AVAILABLE", "NOT_CHOSEN") and (
        person.pk in now["basis"]["people"])
    now["can_answer"] = phase == "OPEN" and now["state"] == "ASKING" and (
        person.pk in now["basis"]["people"] and not models.MeetingAnswer.objects.filter(
            nomination_id=now["choice"], trustee=person).exists())
    return now


@transaction.atomic
def status(meeting, person):
    """For the page. Omit the internal record of superseding events."""
    return meetings.snapshot(meeting, person)["selection"]


def at(m, person, t, present):
    """Use the very same cut as the attendance list."""
    now = _selection(m, person, t)
    now.pop("basis", None)
    now["present"] = present
    if now["state"] in ("UNCLEAR", "QUORUM_UNCLEAR", "CONFLICT"):
        now["warning"] = "The Board must check who may lead before a vote can start."
    return now


@transaction.atomic
def propose(meeting, person, nominee, mark):
    m = meetings._locked(meeting, person)
    now = _selection(m, person)
    if not now.get("can_propose") or now["mark"] != mark or nominee.pk not in now["basis"]["people"]:
        raise rules.Refused("Only a trustee present can put a present trustee forward when a choice is needed.")
    row = models.MeetingNomination.objects.create(meeting=m, proposer=person, nominee=nominee, basis=now["basis"])
    row.refresh_from_db()
    return row


@transaction.atomic
def answer(meeting, person, choice, yes):
    m = meetings._locked(meeting, person)
    now = _selection(m, person)
    if not now.get("can_answer") or now["choice"] != choice or type(yes) is not bool:
        raise rules.Refused("This choice has ended, changed or already received your answer.")
    row = models.MeetingAnswer.objects.create(nomination_id=choice, trustee=person, yes=yes)
    row.refresh_from_db()
    return row
