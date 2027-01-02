"""Where a founder is in Birthing: the three ticks, the last press and the page that comes next."""

import logging

from django.conf import settings
from django.urls import NoReverseMatch, reverse

from core import models
from src.intevia.services import organism_formation_service as formation
from src.intevia.services.clock import database_now
from src.intevia.services.cq_voting_state import voting_enabled

log = logging.getLogger(__name__)
# The Germinate and Birth pages are built in later boxes. Their routes are named here for the join.
GERMINATE_ROUTE = "founding-germinate"
BIRTH_ROUTE = "founding-birth"
FINISH_CONCEIVE, GERMINATE, BIRTH, BORN = "FINISH_CONCEIVE", "GERMINATE", "BIRTH", "BORN"
# What the coming-back page says of a step that was started and not finished.
ON_STEP = {FINISH_CONCEIVE: "step 1: Conceive", GERMINATE: "step 2: Germinate", BIRTH: "step 3: Birth"}
# The same step, as Home names what waits for the founder.
NEXT_STEP = {FINISH_CONCEIVE: "It is founded. Choose Continue to go on to step 2 of 3, Germinate.", GERMINATE: "Step 2 of 3, Germinate, is next.",
             BIRTH: "Step 3 of 3, Birth, is next."}
# The founder's own seat, where they are on the Board, is the first seat of the arrangement Germinate records.
FOUNDER_SEAT = "trustee-0"
BOARD_FLOOR = 3
LAST_PRESS = {FINISH_CONCEIVE: "Conceive this organisation", GERMINATE: "Conceive this organisation",
              BIRTH: "Germinate", BORN: "Birth this organisation"}


def import_open():
    # Whether a constitution can be read from its file here. Anything but a plain yes is shut (direction 294).
    return getattr(settings, "INTEVIA_CONSTITUTION_IMPORT_OPEN", False) is True


def voting_switch(organisation):
    # The voting switch as the record has it now: True, False, or None when the record does not say
    # or cannot be read. Opening the Board is another matter and is never read from this.
    try:
        at = database_now()
        return voting_enabled("default", organisation.pk, at, at)
    except RuntimeError:
        return None
    except Exception as exc:
        log.error("The voting switch could not be read. %s", type(exc).__name__)
        return None


def _address(route, organisation):
    try:
        return reverse(route, args=[organisation.organism_id])
    except NoReverseMatch:
        return None


def founders_seat_owed(kept):
    """Whether Germinate seats the founder. "No" and "not yet" seat nobody. With no answer, a row kept before the
    question or no row at all, the founder is seated as before (direction 313)."""
    return kept is None or kept.founder_on_board not in ("no", "not_yet")


def board_owed(organisation):
    """For a journey with a Board: what Germinate has still to record, in order. Empty when nothing is owed.

    The move to Birthing is ready as soon as governance is in force and a Board exists, with its
    founder's seat still empty. Germinate is finished only when the arrangement, the Board and the
    founder's own seat, in the first seat under that arrangement, are all on the record. A founder who
    said "no" or "not yet" is owed no seat, and the step is finished without one.
    """
    kept = models.FoundingAnswers.objects.filter(living_organism=organisation).first()
    rule = models.GovernedRule.objects.filter(
        scope_kind="LIVING_ORGANISM", scope_organism=organisation, code="GOVERNANCE_CONSTITUTION").first()
    circle = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
    wanted = (rule is not None or circle is not None
              or (kept is not None and kept.smallest_board is not None and kept.smallest_board >= BOARD_FLOOR)
              or models.LOGovernanceConfigurationVersion.objects.filter(
                  living_organism=organisation, governance_enabled=True).exists())
    if not wanted:
        return []
    owed = []
    if rule is None:
        owed.append("arrangement")
    if circle is None:
        owed.append("Board")
    if founders_seat_owed(kept) and (rule is None or circle is None or not models.CircleParticipation.objects.filter(
            circle=circle, seat_id=FOUNDER_SEAT, seat_rule_uuid=rule.rule_uuid,
            membership__identity_id=organisation.founder_identity_id).exists()):
        owed.append("founder's seat")
    return owed


def read(organisation, at=None):
    # The phase is the record's own. Germinate is done when its choice of governance is in force
    # and, where the journey has a Board, nothing of the Board is still owed (board_owed).
    # The ticks, Continue and the Birth page all read this one answer.
    at = at or database_now()
    state = formation.OrganismPhaseAdvanceService(clock=database_now).assess_readiness(
        formation.PhaseReadinessQuery(living_organism_uuid=organisation.organism_id, from_phase="GERMINATING",
                                      to_phase="BIRTHING", effective_at=at, evaluated_at=at))
    phase = state.current_phase
    # Born is the dated birth event, as the Birth service itself reads it. The phase alone stays
    # "Birthing" before and after the birth, so it cannot say.
    born = models.LivingOrganismEvent.objects.filter(
        living_organism=organisation, action="BIRTHING", effective_at__lte=at, received_at__lte=at,
        recorded_at__lte=at).exists()
    if born:
        step = BORN
    elif phase == "CONCEIVING":
        step = FINISH_CONCEIVE
    elif phase == "GERMINATING":
        step = BIRTH if state.ready and not board_owed(organisation) else GERMINATE
    else:
        # A Birth that moved the phase and stopped before the birth itself is still at step 3.
        step = BIRTH
    details = models.LOFoundingContentVersion.objects.filter(living_organism=organisation).order_by("version").first()
    route = {GERMINATE: GERMINATE_ROUTE, BIRTH: BIRTH_ROUTE}.get(step)
    return {
        "organism_uuid": organisation.organism_id, "name": details.name if details else "", "phase": phase,
        "next": step, "last_press": LAST_PRESS[step], "on_step": ON_STEP.get(step, ""),
        "next_url": _address(route, organisation) if route else None,
        "ticks": [("Conceived", True), ("Germinated", step in (BIRTH, BORN)), ("Birthed", step == BORN)],
    }


def _conceived_on_the_page(person):
    # The Conceive page's own founding leaves the founder a receipt whose reference begins "birth:".
    # An operator's command leaves another ("alpha-trustee:", "dec-school:"), and its organisation owes
    # these pages no step. INTEVIA's own organisation is the one exception (_intevias_own).
    found = set()
    receipts = models.OrganismCommandReceipt.objects.filter(
        actor=person, action="FOUND_LIVING_ORGANISM", request_reference__startswith="birth:")
    for payload in receipts.values_list("result_payload", flat=True):
        if type(payload) is dict and payload.get("living_organism_uuid"):
            found.add(str(payload["living_organism_uuid"]))
    return found


def _intevias_own(person):
    # INTEVIA's own organisation is founded by an operator's command (found_intevia) and stands at step 1
    # until its founder walks these pages, as every founder does (direction 164). Listed for its founder alone.
    return {str(organism) for organism in models.LivingOrganism.objects.filter(
        founder_identity=person, platform_root=True).values_list("organism_id", flat=True)}


def unfinished(person, at=None):
    # For Home: every organisation this person conceived on the page that is not yet born, oldest first.
    ours = _conceived_on_the_page(person) | _intevias_own(person)
    if not ours:
        return []
    at = at or database_now()
    rows = []
    # A born organisation owes no step, so its journey is not read for Home.
    born = set(models.LivingOrganismEvent.objects.filter(
        living_organism__founder_identity=person, action="BIRTHING").values_list("living_organism_id", flat=True))
    from core.demonstration import private_ids
    for organisation in models.LivingOrganism.objects.filter(founder_identity=person).exclude(
            pk__in=private_ids(closed=True)).order_by("pk"):
        if str(organisation.organism_id) not in ours or organisation.pk in born:
            continue
        journey = read(organisation, at)
        if journey["next"] != BORN:
            rows.append(dict(journey, url=reverse("founding-continue", args=[organisation.organism_id]),
                             label="Continue birthing " + journey["name"], waits=NEXT_STEP[journey["next"]]))
    return rows


def copies_to_check(person):
    if not import_open():
        return []  # Nobody can check a copy now, so Home asks nobody to.
    # For Home: each constitution of this founder that INTEVIA has read and nobody has approved yet, before Birth or after it.
    names = {}
    for held in models.LOFoundingContentVersion.objects.filter(
            living_organism__founder_identity=person).order_by("-version").values_list("living_organism_id", "name"):
        names[held[0]] = held[1]
    from core.demonstration import private_ids
    rows = models.ConstitutionImport.objects.exclude(living_organism_id__in=private_ids(closed=True)).filter(
        living_organism__founder_identity=person, approved_at__isnull=True, set_aside_at__isnull=True).order_by("pk")
    return [{"url": reverse("founding-constitution-list", args=[row.living_organism.organism_id]),
             "label": "Check the constitution of " + names.get(row.living_organism_id, "your organisation"),
             "waits": "INTEVIA has read it, and it waits for you to check and approve it."}
            for row in rows.select_related("living_organism")]


def home_links(person):
    # Home stands without the links. Driver errors can contain private parameters.
    try:
        return unfinished(person) + copies_to_check(person)
    except Exception as exc:
        log.error("Continue birthing links unavailable. %s", type(exc).__name__)
        return []
