"""The Birthing card on the organisation's home page: what the founder has done and what is still open."""

import logging

from django.db import transaction
from django.urls import get_script_prefix, reverse

from core import models
from core.founding import answers, constitution_import, constitution_words, governing_document, progress
from src.intevia.services import discussion, library_policy

log = logging.getLogger(__name__)
# "Replace link" belongs to the Apply link's own box. Its place on the card is kept under this name.
REPLACE_LINK_ROUTE = "application_link_replace"
_FLOOR_WORDS = {3: "three"}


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


def _line(steps):
    """The one line on the organisation's page: how many steps are done, and the next one."""
    done, following = sum(1 for _, ready in steps if ready), next((words for words, ready in steps if not ready), "")
    return f"{done} of {len(steps)} steps done" + (f" · next: {following[:1].lower() + following[1:]}" if following else "")


def _before_birth(organisation, name, journey):
    """The card of an organisation that is not born: the three steps as the record has them, and where the founder goes on.
    Nothing after the birth is offered. "Birthed" is said of a recorded birth alone."""
    presses = {"Conceived": "Conceive", "Germinated": "Germinate", "Birthed": "Birth"}
    ticks = [{"label": label if done else presses[label], "done": done} for label, done in journey["ticks"]]
    return {"name": name, "org": organisation.organism_id, "born": False, "ticks": ticks,
            "line": _line([(tick["label"], tick["done"]) for tick in ticks]),
            "continue_url": reverse("founding-continue", args=[organisation.organism_id])}


def read(request, org, name, *, finished=False):
    """The card's context for the founder, or None for anyone else. Once every step is done it is None too, unless
    "finished" asks for it: its page can still be opened from Organisation settings."""
    person = request.intevia_identity
    organisation = models.LivingOrganism.objects.filter(organism_id=org, founder_identity=person).first()
    from core.demonstration import room
    if organisation is None or room(organisation.pk):
        return None
    try:
        journey = progress.read(organisation)
        if journey["next"] != progress.BORN:
            return _before_birth(organisation, name, journey)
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
                cut = progress.database_now()
                seated = discussion._rows("""
                    SELECT count(DISTINCT p.seat_id) AS seated FROM public.core_circleparticipation p
                      JOIN public.core_organismmembership m ON m.id=p.membership_id
                     WHERE p.circle_id=%(board)s AND p.seat_id IS NOT NULL
                       AND p.effective_at<=%(cut)s AND p.recorded_at<=%(cut)s
                       AND public.disc_member_state(m.living_organism_id,m.identity_id,%(cut)s)='ACTIVE'
                       AND NOT EXISTS (SELECT FROM public.core_circleparticipationend e
                            WHERE e.participation_id=p.id AND e.effective_at<=%(cut)s AND e.recorded_at<=%(cut)s)
                    """, {"board": board.pk, "cut": cut})[0]["seated"]
                minimum = kept.smallest_board if kept else None
                board_open = board.state == "ACTIVE"
    except Exception as exc:
        # The home page stands without the card. Driver errors can contain private parameters.
        log.error("Birthing card unavailable. %s", type(exc).__name__)
        return None
    # An accepted application means applications were opened once. Closing them later does not undo the step,
    # so the card does not come back (direction 139, box 3).
    applications_done = bool(opened or accepted)
    if (not finished and not document_owed and not constitution_waiting and not constitution_owed and applications_done and accepted
            and (board is None or board_open)):
        return None
    # Where the organisation has recorded no smallest Board, INTEVIA's own floor is what is needed.
    enough = seated is not None and seated >= (minimum or progress.BOARD_FLOOR)
    steps = [("Conceived", True), ("Germinated", True), ("Birthed", True),
             *([(governing_document.BUTTON, False)] if document_owed else []),
             *([("Check and approve your constitution", False)] if constitution_waiting
               else [(constitution_words.BUTTON, False)] if constitution_owed else []),
             ("Open applications and share your Apply link", applications_done), ("Accept your first application", bool(accepted)),
             *([("Seat your Board", enough), ("Switch voting on and open the Board", board_open)] if board else [])]
    return {
        "name": name, "org": org, "line": _line(steps), "floor": _FLOOR_WORDS.get(progress.BOARD_FLOOR, progress.BOARD_FLOOR), "born": True,
        "ticks": [{"label": label, "done": done} for label, done in journey["ticks"]],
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
        "seated_enough": enough,
        "board_url": reverse("circle_page", args=[org, board.circle_uuid]) + "#trustees" if board else None,
    }
