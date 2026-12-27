"""Germinate's answers about the governing document, kept as plain data until Birth records them."""

import logging
from datetime import date

from django.db import IntegrityError, transaction

from core.models import FoundingAnswers, LivingOrganism, LivingOrganismEvent
from src.intevia.services import library_policy

log = logging.getLogger(__name__)
TITLE = "Give the title of your governing document."
DATE = "Give its date."
WHOLE = "Enter a whole number."
AGREED = "Say who agreed it. If nobody knows, choose “We do not know”."
ON_WHICH = "Say whether you are on the Board: yes, no or not yet."
RESOLUTION = "Name the resolution in 300 characters or fewer."
ALREADY = "Different answers are already kept for this organisation. Nothing has changed."
# "Are you yourself on that Board?" (direction 313). "Not yet" seats nobody, as "no" does, and is another fact.
ON_BOARD = ("yes", "no", "not_yet")
NOT_FOUNDER = "Only the founder can save these answers. Nothing has changed."
NOT_GERMINATING = "These answers can be saved only at step 2, Germinate. Nothing has changed."


class AnswersRefused(Exception):
    pass


def _refuse(words):
    log.warning("Founding answers refused. %s", words)
    raise AnswersRefused(words)


def _whole(value):
    if type(value) is not int or value < 1 or value > 32767:
        _refuse(WHOLE)
    return value


def kept(organisation):
    """The trusted read, for code that has already established whose organisation this is."""
    return FoundingAnswers.objects.filter(living_organism=organisation).first()


def kept_for(person, organisation):
    """The read a page uses: the answers are shown to the founder and to nobody else."""
    if person is None or organisation.founder_identity_id != person.pk:
        return None
    return kept(organisation)


def unanswered(organisation):
    # Answers kept before Germinate asked who agreed the document. The founder is asked at Birth, or when they
    # record the document; INTEVIA never answers for them.
    row = kept(organisation)
    return row is not None and row.agreed_by == ""


def say_who_agreed(person, organisation, agreed_by):
    # The one answer a kept row can still gain, once. Every other kept answer stays as it was given.
    if organisation.founder_identity_id != person.pk:
        _refuse(NOT_FOUNDER)
    if agreed_by not in library_policy.AGREED_BY:
        _refuse(AGREED)
    FoundingAnswers.objects.filter(living_organism=organisation, agreed_by="").update(agreed_by=agreed_by)


def _germinating(organisation):
    # The phase as main reads it: the newest phase move's evidence names it; a birth ends the journey.
    events = LivingOrganismEvent.objects.filter(living_organism=organisation)
    if events.filter(action="BIRTHING").exists():
        return False
    newest = events.filter(action="PHASE_ADVANCE").order_by(
        "-effective_at", "-occurred_at", "-received_at", "-recorded_at", "-sequence", "-event_uuid",
    ).values_list("evidence_reference", flat=True).first()
    return newest is not None and newest.rsplit(":", 1)[-1].split("->", 1)[-1] == "GERMINATING"


def keep(person, organisation, *, title, adopted_on, smallest_board=None, board_seats=None, agreed_by="",
         agreed_resolution="", founder_on_board=""):
    if organisation.founder_identity_id != person.pk:
        _refuse(NOT_FOUNDER)
    if agreed_by and agreed_by not in library_policy.AGREED_BY:
        _refuse(AGREED)
    title = (title or "").strip() if isinstance(title, str) else ""
    if not title or len(title) > 200:
        _refuse(TITLE)
    if type(adopted_on) is not date:
        _refuse(DATE)
    if (smallest_board is None) != (board_seats is None):
        _refuse(WHOLE)
    if smallest_board is not None:
        _whole(smallest_board)
        if _whole(board_seats) < smallest_board:
            _refuse(f"Seats must be at least {smallest_board}.")
    if founder_on_board and (founder_on_board not in ON_BOARD or board_seats is None):
        _refuse(ON_WHICH)
    agreed_resolution = (agreed_resolution or "").strip()
    if len(agreed_resolution) > 300:
        _refuse(RESOLUTION)
    wanted = dict(document_title=title, document_date=adopted_on, smallest_board=smallest_board,
                  board_seats=board_seats, agreed_by=agreed_by, agreed_resolution=agreed_resolution,
                  founder_on_board=founder_on_board)
    try:
        with transaction.atomic():
            # The founder and the phase are read again under the organisation's own lock.
            locked = LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
            if locked.founder_identity_id != person.pk:
                _refuse(NOT_FOUNDER)
            if not _germinating(locked):
                _refuse(NOT_GERMINATING)
            row, created = FoundingAnswers.objects.get_or_create(living_organism=locked, defaults=wanted)
    except IntegrityError:
        row, created = kept(organisation), False
    if row is None or any(getattr(row, field) != value for field, value in wanted.items()):
        # A second save never replaces the first silently.
        _refuse(ALREADY)
    return row, created
