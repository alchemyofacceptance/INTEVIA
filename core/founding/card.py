"""The Birthing card on the organisation's home page: what the founder has done and what is still open."""

import logging

from django.db import transaction
from django.urls import get_script_prefix, reverse

from core import models
from core.founding import answers, constitution_import, constitution_words, governing_document
from src.intevia.services import library_policy

log = logging.getLogger(__name__)
# "Replace link" belongs to the Apply link's own box. Its place on the card is kept under this name.
REPLACE_LINK_ROUTE = "application_link_replace"


def _apply_link(request, org):
    """Whether applications are open, and the signed intent the existing "Copy Apply link" press needs."""
    from core import application_actions as actions, application_office as office, application_settings as settings

    _, current, _ = office.reader()._coordinator_settings(org, request.intevia_identity)
    basis = settings._basis(current)
    if not basis[1]:
        return False, None
    path = reverse("application_link", args=[org]).removeprefix(get_script_prefix()[:-1])
    return True, actions.intent(request, "link", org, *basis, path_info=path)


def _replace_link_url(org):
    from django.urls import NoReverseMatch

    try:
        return reverse(REPLACE_LINK_ROUTE, args=[org])
    except NoReverseMatch:
        return None


def read(request, org, name):
    """The card's context for the founder, or None for anyone else and once every step is done."""
    person = request.intevia_identity
    organisation = models.LivingOrganism.objects.filter(organism_id=org, founder_identity=person).first()
    if organisation is None:
        return None
    try:
        with transaction.atomic():
            kept = answers.kept_for(person, organisation)
            document_owed = governing_document.owed(request.user, organisation)
            if not document_owed:
                # Read, and on the record: what an earlier press could not confirm is now known.
                governing_document.carry_unconfirmed(request, organisation, False)
            constitution_waiting = constitution_import.waits(organisation)
            constitution_kept = constitution_import.kept_shut(organisation)
            constitution_owed = not constitution_waiting and constitution_words.owed(request.user, organisation)
            opened, intent = _apply_link(request, org)
            accepted = models.ApplicationDecision.objects.filter(
                application__living_organism=organisation, outcome="ACCEPT").count()
            board = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
            seated = minimum = None
            board_open = False
            if board:
                ended = models.CircleParticipationEnd.objects.filter(participation__circle=board)
                seated = models.CircleParticipation.objects.filter(circle=board, seat_id__isnull=False).exclude(
                    pk__in=ended.values("participation_id")).count()
                minimum = kept.smallest_board if kept else None
                board_open = board.state == "ACTIVE"
    except Exception as exc:
        # The home page stands without the card. Driver errors can contain private parameters.
        log.error("Birthing card unavailable. %s", type(exc).__name__)
        return None
    # An accepted application means applications were opened once. Closing them later does not undo the step,
    # so the card does not come back (direction 139, box 3).
    applications_done = bool(opened or accepted)
    if (not document_owed and not constitution_waiting and not constitution_owed and applications_done and accepted
            and (board is None or board_open)):
        return None
    return {
        "name": name, "org": org, "ticks": ["Conceived", "Germinated", "Birthed"],
        "document_owed": document_owed, "document_button": governing_document.BUTTON,
        "document_not_recorded": governing_document.NOT_RECORDED,
        # The same note in the session that the Continue page reads, so Home agrees with Birth (direction 166).
        "document_unconfirmed": (document_owed and governing_document.carried_unconfirmed(request, organisation)
                                 and governing_document.STILL_UNCONFIRMED),
        "ask_agreed": document_owed and answers.unanswered(organisation),
        "agreed_choices": list(library_policy.AGREED_BY.items()), "declaration": library_policy.OWN_DOCUMENT,
        "constitution_waiting": constitution_waiting and constitution_import.WAITING,
        "constitution_check_url": reverse("founding-constitution-list", args=[org]),
        "constitution_kept": constitution_kept,
        "constitution_owed": constitution_owed, "constitution_button": constitution_words.BUTTON,
        "constitution_not_recorded": constitution_words.NOT_RECORDED,
        "applications_open": opened, "applications_done": applications_done, "copy_intent": intent,
        "settings_url": reverse("application_settings", args=[org]), "replace_link_url": _replace_link_url(org),
        "accepted": accepted,
        "accepted_words": "1 application accepted" if accepted == 1 else f"{accepted} applications accepted",
        "board": board is not None, "board_open": board_open, "seated": seated, "minimum": minimum,
        "seated_enough": bool(minimum and seated is not None and seated >= minimum),
        "board_url": reverse("circle_page", args=[org, board.circle_uuid]) + "#trustees" if board else None,
    }
