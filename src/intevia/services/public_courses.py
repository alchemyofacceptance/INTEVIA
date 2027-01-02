"""A deliberately separate public Education audience, never a membership credential."""
from django.db import connection, transaction
from django.db.models import Subquery
from django.core.exceptions import ObjectDoesNotExist

from core import models
from src.intevia.services import education_release_reads as releases, library_public
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, head, require
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from src.intevia.services.text_display import _Links, _blocks, teaching_text


def _public_admit(home, credential, readings, fields, *, formatted=False):
    """Use the anonymous Library door even for a Founder or a signed-in learner."""
    allowed = set()
    def check(key, number):
        if (key, number) not in allowed:
            if not any(library_public.visitor_rows(key=key, number=number)):
                document = models.LibraryDocument.objects.filter(document_key=key, organisation=home).first()
                words = library_public.published(document, number, database_now()) if document else None
                title = words["title"] + " — " if words else ""
                raise CourseRefused(f"Document {title}{key} is not public." + (f" Edition {number}." if number else ""))
            allowed.add((key, number))
    for item in readings:
        check(item["document"], None)
        item.pop("declarations", None)
    for values in fields:
        split = None
        for name, source in values.items():
            decisions = {}
            links = _Links(public=False, decisions=decisions, teaching=True)
            for _ in _blocks(source.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff"), links):
                pass
            require(not any(x is None for x in decisions.values()), "A document link is not available.")
            for key, number in links.targets - {(None, None)}:
                check(key, number)
            if formatted and name == "teaching_text":
                from .board_course_source import split_act
                split = split_act(source)
            if formatted and name != "title":
                # "None" is the authoring form's required no-submission sentinel.
                # Only the public lesson projection hides empty optional sections;
                # the original sealed source and member reader remain unchanged.
                optional = name in {"objective", "sequence_context", "materials",
                                    "source_references", "evidence_expected"}
                values[name] = ("" if optional and source.strip().casefold().rstrip(".") in ("", "none")
                                else teaching_text(source, allowed))
        if split:
            values["teaching_text"], values["demo_act"], values["lesson_ending"] = (
                teaching_text(part, allowed) for part in split)
    return tuple(readings)


def composition(row, *, formatted=False):
    detail = row.definition.detail
    require(row.placement.introduced_in.curriculum.organisation.platform_root
            and detail.delivery_mode == "SELF_DELIVERED" and detail.educator_id is None
            and detail.estimated_duration_days and detail.estimated_duration_days > 0,
            "Only an independent Course of INTEVIA can be opened to everyone.")
    result = releases._composition(row, None, formatted, admit=_public_admit)
    result["text"].pop("audience", None)
    return result


def _actor(credential):
    return _lock_actor(database_alias="default", credential=credential, unavailable=CourseRefused)


def _root_lock():
    root = library_public.root()
    _lock_registered_organism("default", root.organism_id)
    return root


def _offer_context(credential, reference, *, preparing=False):
    actor = _actor(credential)
    root = _root_lock()
    at = database_now()
    require(library_public.founder(actor, root, at))
    query = models.CourseRelease.objects.filter(reference=reference)
    row = releases._committed(query).first()
    if row is None and preparing:
        # A Founder may prepare the rules on their own newly sealed release
        # before the sealing transaction commits. No public opening/read can
        # use this path; the prepared rules and release commit together.
        row = query.filter(actor=actor).first()
    require(row is not None)
    place = row.placement
    anchor = place.introduced_in.curriculum
    current = head(anchor)
    require(anchor.organisation_id == root.pk and current and
            releases._committed(current.entries.all()).filter(placement=place).exists())
    composition(row)
    return actor, at, row


@transaction.atomic
def prepare_steps(*, credential, reference, steps):
    actor, at, row = _offer_context(credential, reference, preparing=True)
    _fix_steps(row, actor, at, steps)


@transaction.atomic
def open_offer(*, credential, reference, steps=None):
    actor, at, row = _offer_context(credential, reference)
    place = row.placement
    _fix_steps(row, actor, at, steps)
    prior = models.PublicCourseOffer.objects.filter(placement=place, closed_at__isnull=True).first()
    if prior:
        require(prior.release_id == row.pk, "Close the current invitation before opening another version.")
        return prior
    # A lesson that asks for a constitution read from its file cannot be done where that reading is shut (direction 871).
    from core.founding.progress import import_open
    require(import_open() or "constitution_imported" not in rules_for(row).values(),
            "INTEVIA cannot read a constitution from its file on this site yet, and a lesson asks for it. "
            "Open that first.")
    return models.PublicCourseOffer.objects.create(release=row, placement=place, opened_by=actor, opened_at=at)


@transaction.atomic
def close_offer(*, credential, offer):
    actor = _actor(credential)
    root = _root_lock()
    at = database_now()
    require(library_public.founder(actor, root, at))
    row = models.PublicCourseOffer.objects.filter(pk=offer).first()
    require(row is not None)
    if not row.closed_at:
        row.closed_at, row.closed_by = at, actor
        row.save(update_fields=("closed_at", "closed_by"))
    return row


def continuing_taking(learner, release):
    """A live or finished taking stays bound to the release, not to an invitation."""
    return models.PublicCourseTaking.objects.filter(offer__release=release, learner=learner).exclude(
        end_kind="LEFT").order_by("-begun_at", "-pk").first()


@transaction.atomic
def take(*, credential, offer):
    actor = _actor(credential)
    _root_lock()
    row = releases._committed(models.PublicCourseOffer.objects).filter(pk=offer).first()
    require(row is not None)
    existing = continuing_taking(actor, row.release)
    if existing:
        return existing
    require(row.closed_at is None, "This Course is no longer open to new learners.")
    composition(row.release)
    return models.PublicCourseTaking.objects.create(offer=row, learner=actor, begun_at=database_now())


@transaction.atomic
def public_read(offer, *, formatted=False):
    row = releases._committed(models.PublicCourseOffer.objects).filter(pk=offer, closed_at__isnull=True).first()
    if row is None:
        return None
    try:
        return composition(row.release, formatted=formatted)
    except (CourseRefused, ObjectDoesNotExist, ValueError):
        return None


@transaction.atomic
def owned(*, credential, taking):
    actor = _actor(credential)
    row = models.PublicCourseTaking.objects.filter(pk=taking, learner=actor).first()
    require(row is not None)
    return row


NOTICE = "INTEVIA will see your name, the days you begin and finish, and which lessons you complete, but never what you write or decide in your demonstration organisation."


def public_list():
    found = []
    for offer in releases._committed(models.PublicCourseOffer.objects).filter(closed_at__isnull=True).order_by("-opened_at"):
        data = public_read(offer.pk)
        if data:
            found.append((offer, data))
    return found


@transaction.atomic
def taking_text(row, *, formatted=False):
    try:
        return composition(row.offer.release, formatted=formatted)
    except (CourseRefused, ObjectDoesNotExist, ValueError):
        return None


@transaction.atomic
def leave(*, credential, taking):
    actor = _actor(credential)
    row = models.PublicCourseTaking.objects.select_for_update(no_key=True).filter(pk=taking, learner=actor).first()
    require(row is not None)
    if row.ended_at is None:
        row.ended_at, row.end_kind = database_now(), "LEFT"
        row.save(update_fields=("ended_at", "end_kind"))
    return row


def _finish(row):
    if row.progress.count() == row.offer.release.size and not row.ended_at:
        row.ended_at, row.end_kind = database_now(), "FINISHED"
        row.save(update_fields=("ended_at", "end_kind"))


@transaction.atomic
def mark_done(*, credential, taking, position):
    from datetime import UTC
    actor = _actor(credential)
    row = models.PublicCourseTaking.objects.select_for_update(no_key=True).filter(pk=taking, learner=actor).first()
    require(row is not None)
    lesson = row.offer.release.items.filter(position=position).first()
    require(lesson is not None)
    if row.progress.filter(lesson=lesson).exists():
        return row
    require(not models.PublicCourseLessonRule.objects.filter(lesson=lesson).exists(),
            "This lesson is completed by doing the step in your demonstration.")
    require(row.ended_at is None, "This Course has ended.")
    composition(row.offer.release)
    at = database_now()
    models.PublicCourseProgress.objects.create(taking=row, lesson=lesson, done_on=at.astimezone(UTC).date(),
                                               recorded_at=at, method="OWN_MARK")
    _finish(row)
    return row


# Exact names from the 839 step contract (direction 851). Each entry is the
# learner's instruction, the dated learner sentence stem, and the report stem.
STEP_WORDS = {
    "started": ("Give your demonstration organisation a name, and say what it is for.",
                "You started your demonstration", "Started their demonstration"),
    "constitution_imported": ("Import the constitution of your demonstration organisation.",
                "You imported your constitution", "Imported their constitution"),
    "board_seated": ("Seat the trustees on your demonstration Board.",
                "You seated your Board", "Seated their Board"),
    "rules_confirmed": ("Confirm the rules for your demonstration Board.",
                "You confirmed your Board's rules", "Confirmed their Board's rules"),
    "chair_elected": ("Elect a Chair for your demonstration Board.",
                "You elected your Chair", "Elected their Chair"),
    "decision_carried": ("Carry a decision in your demonstration organisation.",
                "You carried a decision", "Carried a decision"),
    "decision_lost": ("Hold a vote in which a decision is not carried.",
                "You held a vote in which a decision was not carried", "Held a vote in which a decision was not carried"),
    "project_started": ("Start a project in your demonstration organisation.",
                "You started a project", "Started a project"),
}
STEP_LABELS = {key: words[0] for key, words in STEP_WORDS.items()}


def rules_for(release):
    return {rule.lesson.position: rule.step for rule in
            models.PublicCourseLessonRule.objects.filter(lesson__release=release).select_related("lesson")}


def _fix_steps(release, actor, at, steps):
    existing = rules_for(release)
    if steps is None:
        return
    require(isinstance(steps, dict) and all(type(n) is int and 1 <= n <= release.size and
            step in STEP_LABELS for n, step in steps.items()), "Choose a named demonstration step.")
    if models.PublicCourseOffer.objects.filter(release=release).exists():
        require(existing == steps, "The learning steps stay with this release. Prepare a new release to change them.")
        return
    require(not existing or existing == steps, "The learning steps stay with this release.")
    if not existing:
        for item in release.items.filter(position__in=steps):
            models.PublicCourseLessonRule.objects.create(lesson=item, step=steps[item.position],
                                                          named_by=actor, named_at=at)


def demonstration_steps_pending_join(person):
    """Internal reader for the authenticated learner, shared with demonstration.

    This accepts no request learner ID; only the server-resolved actor.
    """
    from core.demo_steps import steps_for
    return {step: day for step, day in steps_for(person).items() if day is not None}


@transaction.atomic
def refresh_steps(*, credential, taking):
    from datetime import UTC
    actor = _actor(credential)
    row = models.PublicCourseTaking.objects.select_for_update(no_key=True).filter(pk=taking, learner=actor).first()
    require(row is not None)
    if row.ended_at:
        return row
    # The proof is about the exact sealed lesson rule, not current Library
    # visibility. Keep receipts true even if a reading has been withdrawn.
    rules = list(models.PublicCourseLessonRule.objects.filter(lesson__release=row.offer.release).select_related("lesson"))
    if not rules:
        return row
    at = database_now()
    found = demonstration_steps_pending_join(actor)
    for rule in rules:
        day = found.get(rule.step)
        if day is not None and day <= at.astimezone(UTC).date() and not row.progress.filter(lesson=rule.lesson).exists():
            # The database independently asks the same adapter for this exact person's named step.
            models.PublicCourseProgress.objects.create(taking=row, lesson=rule.lesson,
                done_on=day, recorded_at=at, method="DOING")
    _finish(row)
    return row


def lesson_progress(row):
    """Only scoped taking receipts; never query a demonstration to display history."""
    return {item.lesson.position: item for item in row.progress.select_related("lesson")}


@transaction.atomic
def report_allowed(credential, reference):
    from src.intevia.services.education_delivery_mode import office
    from src.intevia.services.education_grant import delivery
    try:
        actor = _actor(credential)
        root = _root_lock()
        row = releases._committed(models.CourseRelease.objects).filter(reference=reference).first()
        if not row:
            return False
        place = row.placement
        anchor = place.introduced_in.curriculum
        if anchor.organisation_id != root.pk:
            return False
        at = database_now()
        if library_public.founder(actor, root, at):
            return True
        current = head(anchor)
        require(current and releases._committed(current.entries.all()).filter(placement=place).exists())
        delivery(root, current.owner, at).matches(anchor)
        office("default", place, actor, current.owner, at)
        return True
    except (CourseRefused, library_public.Refused, ObjectDoesNotExist):
        return False


@transaction.atomic
def report(*, credential, reference, query=None):
    from datetime import UTC
    from src.intevia.services.person_names import shown, FORMER_MEMBER, UNNAMED_MEMBER
    require(report_allowed(credential, reference))
    release = models.CourseRelease.objects.get(reference=reference)
    rules = rules_for(release)
    required = set(rules)
    records = []
    all_takings = models.PublicCourseTaking.objects.filter(offer__release=release)
    newest = all_takings.order_by("learner_id", "-begun_at", "-pk").distinct("learner_id").values("pk")
    takings = all_takings.filter(pk__in=Subquery(newest)).order_by("-begun_at", "-pk")
    learners = takings.count()
    paging = None
    if query is not None:
        from core.paging import page_list
        # Count and page before resolving names or lesson histories.
        paging = page_list(range(takings.count()), query, page_key="people_page",
                           size_key="people_size", anchor="people", label="people")
        start = paging["start"]
        takings = takings[start:start + len(paging["rows"])]
    for row in takings:
        witnesses = lesson_progress(row)
        doing = {pos for pos, mark in witnesses.items() if mark.method == "DOING"}
        finished = row.ended_at.astimezone(UTC).date() if row.end_kind == "FINISHED" else None
        name = shown(row.learner_id)
        if name == FORMER_MEMBER:
            name = "Former learner (name removed)"
        elif name == UNNAMED_MEMBER:
            name = "Learner"
        records.append(dict(name=name, begun=row.begun_at.astimezone(UTC).date(),
            ended=row.ended_at.astimezone(UTC).date() if row.ended_at else None,
            finished=finished, left=row.end_kind == "LEFT", total=release.size,
            marks=[dict(position=position, day=mark.done_on, method=mark.method,
                        words=STEP_WORDS[rules[position]][2] if mark.method == "DOING" and position in rules
                        else "Marked it done")
                   for position, mark in sorted(witnesses.items())],
            worked=finished if required and required.issubset(doing) else None))
    if paging is not None:
        paging["rows"] = records
    return dict(title=release.definition.course_name, number=release.number, learners=learners,
                records=records, paging=paging)


@transaction.atomic
def progress_for(*, credential, course, check=True):
    """One person's four progress facts, with no demonstration or other learner identifier."""
    actor = _actor(credential)
    row = models.PublicCourseTaking.objects.filter(learner=actor,
        offer__placement__course__course_id=course).order_by("-begun_at", "-pk").first()
    if row is None:
        offer = models.PublicCourseOffer.objects.filter(placement__course__course_id=course,
                                                       closed_at__isnull=True).first()
        data = public_read(offer.pk) if offer else None
        return dict(begun=False, total=len(data["sessions"]) if data else 0, done=0, next=None)
    if check:
        row = refresh_steps(credential=credential, taking=row.pk)
    return progress_of(row)


def progress_of(row):
    """Read the four facts of one already admitted taking and its exact release."""
    marked = set(lesson_progress(row))
    total = row.offer.release.size
    next_one = next((position for position in range(1,total+1) if position not in marked), None) if not row.ended_at else None
    return dict(begun=True, total=total, done=len(marked), next=next_one)
