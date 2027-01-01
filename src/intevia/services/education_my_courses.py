"""A person's own Course takings, read for them alone and without locks."""
from dataclasses import dataclass
from datetime import date
import logging
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import Error, IntegrityError, transaction

from core import models
from src.intevia.services import _record_names, education_release_reads as release_reads
from src.intevia.services import library_document_reads as library
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, active, head, people, require, standing
from src.intevia.services.education_taking_dates import civil_day, sc_taking_state, taking_states
from src.intevia.services.organism_command_support import _lock_registered_organism

_log = logging.getLogger(__name__)
UNCONFIRMED = "Organisation not confirmed"
PAST = "Past Course"
QUESTION = "What helped your learning most in this Course, and what would make it better?"
ANSWER_LIMIT = 4000
_OWN_ENDS = {"LEARNER": "", "DEPARTURE": "You left the organisation.", "WITHDRAWN": ""}


@dataclass(frozen=True)
class Card:
    taking: UUID
    organisation: str
    title: str
    status: str
    when: str
    day: date | None
    detail: str
    shown: bool
    state: object = None
    row: object = None
    starts: date | None = None  # The first day of a Course that has not started yet.
    public: bool = False


def _states(rows, at, alias):
    keys = [row.pk for row in rows]
    try:
        with transaction.atomic(using=alias):
            return dict(zip(keys, taking_states(keys, at, alias=alias)))
    except CourseRefused:
        found = {}
        for key in keys:  # one faulty record must not hide the others
            try:
                with transaction.atomic(using=alias):
                    found[key] = sc_taking_state(key, at, alias=alias)
            except CourseRefused:
                _log.warning("My Courses cannot show one enrolment. Its record needs review. Tell support.")
        return found


def _card(row, state, name, at=None):
    if state is None or name is None:
        title, mode = PAST, ""
    else:
        title = row.accepted_release.definition.course_name
        mode = "Self-led" if state.mode == "SELF_DELIVERED" else "Educator-led"
        mode = f"{mode} · Release {row.accepted_release.number}"
    group = name or UNCONFIRMED
    if state is None:
        return Card(row.pk, UNCONFIRMED, PAST, "Can’t be shown", "", None, "", False)
    if state.status == "LIVE":
        label = {"CLASS": "Last class day ·", "FIXED": "Final day ·"}.get(state.phase, "Expected end ·")
        # A class starts on its own calendar's day. A self-led Course starts when the learner enrols.
        ahead = at and state.planned_start and state.zone and civil_day(at, state.zone) < state.planned_start
        return Card(row.pk, group, title, "Live", label, state.prior_day, mode, True, state, row,
                    state.planned_start if ahead else None)
    if state.status == "WITHDRAWN":
        # The learner's own acts may be named. Anyone else's decision is never shown.
        return Card(row.pk, group, title, "Withdrawn", "Withdrew on", state.last_day,
                    _OWN_ENDS.get(state.cause, ""), True, state, row)
    return Card(row.pk, group, title, "Ended", "Last day enrolled ·", state.last_day, mode, True, state, row)


def my_takings(identity, *, only=None, alias="default"):
    """Every taking of this person, newest first, live ones first. No row is locked."""
    from core.demonstration import private_ids
    rows = models.CourseEnrolment.objects.using(alias).filter(learner=identity).exclude(
        membership__living_organism_id__in=private_ids(closed=True))
    if only is not None:
        rows = rows.filter(pk=only)
    rows = list(rows.select_related(
        "membership__living_organism", "accepted_release__definition", "accepted_release__placement__introduced_in__curriculum",
    ).order_by("-occurred_at", "pk"))
    if not rows:
        return []
    with transaction.atomic(using=alias):
        at = database_now(alias)
        names = {}
        for row in rows:
            host = row.accepted_release.placement.introduced_in.curriculum.organisation_id
            if row.membership.living_organism_id == host and row.membership.identity_id == identity.pk:
                if host not in names:
                    names[host] = _record_names.full_name_and_short_label(owner_id=host, cut=at)[0]
                names[row.pk] = names[host]
    states = _states(rows, at, alias)
    cards = [_card(row, states.get(row.pk), names.get(row.pk), at) for row in rows]
    return sorted(cards, key=lambda card: card.status != "Live")


def grouped(cards):
    """Organisations by name, each with its cards. The unconfirmed group is last."""
    groups = {}
    for card in cards:
        groups.setdefault(card.organisation, []).append(card)
    order = sorted(groups, key=lambda name: (name == UNCONFIRMED, name.casefold()))
    return [dict(label=name, count=len(groups[name]), cards=groups[name], anchor=f"courses-{n}")
            for n, name in enumerate(order, 1)]


def course_text(card, credential, alias="default"):
    """The exact release this learner accepted, by the release reader's own checks. None when it cannot be shown."""
    try:
        with transaction.atomic(using=alias):
            return release_reads._composition(card.row.accepted_release, credential, True)
    except (CourseRefused, ObjectDoesNotExist, ValueError, Error) as error:
        _log.warning("Course text withheld from its learner (%s). The personal record stays open.", type(error).__name__)
        return None


def signed_reading(card, credential, sessions=(), alias="default"):
    """The reading list fixed at enrolment, in its order. The Library decides which documents still open."""
    titles = {lesson["session"]: lesson["text"]["title"] for lesson in sessions}
    items = models.DeliveryReadingItem.objects.using(alias).filter(
        revision_id=card.row.reading_revision_id).select_related("session").order_by("position")
    found = []
    for item in items:
        doc = library.read_document(document_key=item.document_id, credential=credential,
                                    version_number=item.publication_number)
        where = titles.get(item.session.session_uuid, "One Session") if item.session_id else "Whole course"
        found.append(dict(level=item.level.title(), where=where, title=doc["title"] if doc else None,
                          key=item.document_id, number=item.publication_number))
    return found


def own_steps(card, identity, alias="default"):
    """The learner's own acts on this taking, oldest first. Nobody else's decision is listed."""
    row, found = card.row, [(card.row.occurred_at, "You enrolled")]
    acts = ((models.PersonalExtension, "You moved your expected end to"),
            (models.PersonalFinalDate, "You chose your final day,"),
            (models.PersonalFinish, "You marked the Course finished"))
    for model, words in acts:
        for act in model.objects.using(alias).filter(taking=row, actor=identity):
            day = getattr(act, "chosen_on", None)
            found.append((act.occurred_at, f"{words} {day.day} {day:%B %Y}" if day else words))
    for act in models.CourseWithdrawal.objects.using(alias).filter(taking=row, actor=identity, cause__in=("LEARNER", "DEPARTURE")):
        found.append((act.occurred_at, "You withdrew" if act.cause == "LEARNER" else "You left the organisation"))
    return sorted(found)


def choices(card):
    """What the learner may ask for now, from the state the dates engine supplied. No date is worked out here."""
    state = card.state
    if state is None or state.status != "LIVE":
        return {}
    self_led, open_days = state.mode == "SELF_DELIVERED", state.earliest_on is not None
    return dict(move=self_led and state.phase == "EXPECTED" and open_days,
                final=self_led and state.phase == "NOTICE" and open_days, finish=self_led, withdraw=True)


class ReadersNotShown(CourseRefused):
    """The Circle whose members would read this answer is not the one the learner was shown."""


@dataclass(frozen=True)
class Readers:
    circle: UUID
    name: str


def _curriculum(card, alias):
    return models.CourseEnrolment.objects.using(alias).select_related(
        "accepted_release__placement__introduced_in__curriculum__organisation").get(
        pk=card.taking).accepted_release.placement.introduced_in.curriculum


def _owned(anchor, alias):
    """The version that says which Circle owns the Course now. None while a newer owner is still being recorded:
    an earlier owner is never used in its place."""
    current = head(anchor, alias)
    if current and release_reads._committed(anchor.versions.using(alias)).filter(pk=current.pk).exists():
        return current
    return None


def readers(card, alias="default"):
    """The Circle that owns this learner's Course now. Its members can read the answers (course_answers), so the
    learner is told its name before they write, and it travels with the answer they send."""
    with transaction.atomic(using=alias):
        anchor = _curriculum(card, alias)
        current = _owned(anchor, alias)
        require(current)
        return Readers(current.owner.circle_uuid, _record_names.full_name_and_short_label(
            owner_id=anchor.organisation_id, cut=database_now(alias), circle=current.owner)[0])


def my_answer(card, alias="default"):
    return models.CourseFeedback.objects.using(alias).filter(enrolment_id=card.taking).first()


def save_answer(card, answer, *, shown, alias="default"):
    """Keep the learner's one answer to the evaluation question. A second answer is refused; nothing is ever changed.

    ``shown`` is the Circle the learner's page named as able to read the answer. If another Circle owns the Course
    now, nothing is kept. A Course moves under the organisation's lock, so it cannot move between the two.
    """
    words = (answer or "").replace("\r\n", "\n").strip()
    require(card.status == "Ended", "You can answer once your Course has ended.")
    require(words, "Write your answer before you submit it.")
    require(len(words) <= ANSWER_LIMIT, f"Keep your answer to {ANSWER_LIMIT:,} characters or fewer.")
    try:
        with transaction.atomic(using=alias):
            anchor = _curriculum(card, alias)
            _lock_registered_organism(alias, anchor.organisation.organism_id)
            if my_answer(card, alias) is None:
                current = _owned(anchor, alias)
                if not current or str(current.owner.circle_uuid) != str(shown):
                    raise ReadersNotShown("Check who can read your answer, then submit it.")
            return models.CourseFeedback.objects.using(alias).create(
                enrolment_id=card.taking, answer=words, saved_at=database_now(alias))
    except IntegrityError:
        raise CourseRefused("You have already submitted your answer. It can’t be changed.") from None


def course_answers(identity, release, alias="default"):
    """What learners said of one release, newest first, for those who teach it: each answer's day and text, and no person."""
    with transaction.atomic(using=alias):
        row = models.CourseRelease.objects.using(alias).select_related(
            "definition", "placement__introduced_in__curriculum__organisation").filter(reference=release).first()
        require(row and identity is not None)
        anchor = row.placement.introduced_in.curriculum
        lo, at = anchor.organisation, database_now(alias)
        standing(alias, lo, identity, at)
        current = _owned(anchor, alias)
        require(current)
        circle = current.owner
        said = models.CourseFeedback.objects.using(alias).filter(enrolment__accepted_release=row)
        if not (circle.parent_organism_id == lo.pk and active(alias, "core_circle", circle, at)
                and people(alias, lo, circle, at, identity)):
            # An Educator reads only the classes they are appointed to.
            taught = models.DeliveryEducator.objects.using(alias).filter(educator=identity, delivery__starting_release=row)
            require(taught.exists())
            said = said.filter(enrolment__delivery__in=taught.values("delivery_id"))
        name = _record_names.full_name_and_short_label(owner_id=lo.pk, cut=at)[0]
        return dict(title=row.definition.course_name, number=row.number, organisation=name, organisation_key=lo.organism_id,
                    answers=list(said.order_by("-saved_at", "-pk").values_list("saved_at", "answer")))
