"""Finding a Course to join and enrolling. The admission service decides every verdict."""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

from django.db.models import Exists, OuterRef
from django.urls import NoReverseMatch, reverse

from core import models as m
from core.education_classes import class_times, day, moment, titles
from core.education_pages import address
from core.my_courses import courses_url
from src.intevia.services import education_admission as admission, education_calendar as dates
from src.intevia.services import education_delivery_mode as mode, library_document_reads as library
from src.intevia.services import person_names
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope, head, require
from src.intevia.services.education_release_reads import _committed
from src.intevia.services.education_taking_dates import taking_states

CHIP = "Custom course evaluations come in INTEVIA v1.1."
_ORDINARY = {
    admission._FULL: ("This class is full", "Every place has been taken.", "If a place opens, you can enrol here."),
    admission._CLOSED: ("Enrolment has closed", "This Course is no longer taking new learners."),
    admission._LIVE: ("You already have a place on this Course", "Open it from your Courses."),
}
_FAILED = {admission._BUSY, admission._CONFLICT, admission._CHANGED, admission._READING, admission._REVIEW,
           admission._CONSENT}


def offered(p):
    return _committed(m.ScheduledCourse.objects.filter(
        starting_release__placement__introduced_in__curriculum__organisation=p.lo, opens_on__isnull=False,
    )).select_related("starting_release__definition", "starting_release__placement__introduced_in__curriculum")


def teaching_circle(p, run):
    current = head(run.starting_release.placement.introduced_in.curriculum)
    require(current)
    return current.owner, p.circles.get(str(current.owner.circle_uuid), {}).get("full_name", "a teaching Circle")


def listed(p, now):
    # No command lists what is on offer. These rows only become cards; enrolling is judged by the service.
    for run in offered(p).order_by("opens_on", "pk"):
        release = run.starting_release
        if m.CourseRemoval.objects.filter(placement=release.placement).exists():
            continue
        if run.delivery_mode == mode.LED:
            if run.ends_at is None or run.ends_at <= now:
                continue
        elif (m.CourseRelease.objects.filter(placement=release.placement, number__gt=release.number).exists()
              or (run.available_until and dates.opening(run.available_until + timedelta(days=1)) <= now)):
            continue
        yield run


def places_held(p, now):
    # This person's places that stand now, as (scheduled class, Course). A reading for the page. It decides nothing.
    own = dict(m.CourseEnrolment.objects.filter(learner=p.actor).values_list("pk", "delivery_id"))
    try:
        live = {state.taking for state in taking_states(list(own), now) if state.status == "LIVE"}
    except CourseRefused:
        # One place needs a person's review. Every place that has not ended is then taken as standing.
        live = set(m.CourseEnrolment.objects.filter(pk__in=own, ended_at__isnull=True).values_list("pk", flat=True))
    return set(m.CourseEnrolment.objects.filter(pk__in=live).values_list(
        "delivery_id", "delivery__starting_release__placement__course_id"))


def open_courses(p, now):
    # How many Courses this person could enrol on now: open, not full, and not one they have a place on already.
    # On a Circle's own page only that Circle's are counted.
    held, found = {course for _, course in places_held(p, now)}, set()
    for run in listed(p, now):
        course = run.starting_release.placement.course_id
        if (course not in held | found and dates.opening(run.opens_on) <= now and in_circle(p, run)
                and not admission.is_full(run, now) and takes(p, run)):
            found.add(course)
    return len(found)


def takes(p, run):
    # Would this Course's own enrolment page offer this person a place now? The same check, so that the count never
    # promises what the page refuses, such as a Course whose Circle has no Coordinator (direction 256).
    try:
        admission.check_place(scope=learner_scope(p), proposal=proposed(p, run, uuid4()))
    except CourseRefused:
        return False
    return True


def learner_scope(p):
    return LearnerScope(p.user, p.actor.identity_id, p.actor.access_epoch, p.org)


def proposed(p, run, request):
    # What a learner asks for on this Course's enrolment page, with its reading as it stands now.
    release = run.starting_release
    if run.delivery_mode == mode.LED:
        rows = m.DeliveryReading.objects.filter(delivery=run, personal=False)
        tip = rows.filter(~Exists(rows.filter(predecessor_id=OuterRef("pk")))).first()
        require(tip)
        reading = tip.pk
    else:
        reading = release.collection.reference
    return admission.Proposal(release.placement.course.course_id, release.reference, run.pk,
                              teaching_circle(p, run)[0].circle_uuid, reading, admission.CONSENT, request)


def in_circle(p, run):
    return not p.circle or str(teaching_circle(p, run)[0].circle_uuid) == p.circle


def join(p):
    require(not p.course and not p.group)
    p.cancel = address(p.org, circle=p.circle)
    now = database_now()
    held = {delivery for delivery, _ in places_held(p, now)}
    for run in listed(p, now):
        if not in_circle(p, run):
            continue
        _, circle = teaching_circle(p, run)
        early = now < dates.opening(run.opens_on)
        if run.delivery_mode == mode.LED:
            # The size of the class, not the places left. A class with no place left says so here (direction 232).
            # It is a reading only: the admission service still judges every enrolment.
            places = ("You have a place in this class" if run.pk in held
                      else "Unlimited places" if not run.seat_cap
                      else "This class is full" if admission.is_full(run, now)
                      else f"{run.seat_cap} {'place' if run.seat_cap == 1 else 'places'} in this class")
            facts = f"Educator-led · Starts {day(run.starts_on)} · {places}"
        else:
            facts = "Self-led · " + (f"Available until {day(run.available_until)}" if run.available_until
                                     else "No closing date")
        p.card(run.starting_release.definition.course_name,
               ("Enrolment opens on " if early else "Enrolment opened on ") + day(run.opens_on),
               p.url("enrol", offer=run.pk), detail=facts, label=circle)
    empty = not p.context["cards"]
    p.paginate("cards", "courses")
    p.context["grid"] = True
    return p.page("Courses you can join", f"No Courses are open for enrolment in this {'Circle' if p.circle else 'organisation'} yet." if empty
                  else "Open a Course to check its dates and reading before you enrol.", back="Back to courses")


def onward(p, taking=None):
    if taking:
        try:
            return reverse("my_course", args=[taking])
        except NoReverseMatch:
            pass
    return address(p.org)


READING_CHANGED = ("The reading for this Course changed while you were on this page.", "Please check it, then enrol.")


CLASS_CHANGED = ("This class changed while you were on this page.", "Please check its dates, then enrol.")
BOTH_CHANGED = ("This class and its reading changed while you were on this page.",
                "Please check the dates and the reading, then enrol.")
CLASS_UNSEEN = ("Please check this class once more.", "INTEVIA was updated after you opened this page. Check the dates, then enrol.")
BOTH_UNSEEN = (CLASS_UNSEEN[0], "INTEVIA was updated after you opened this page. The reading has changed too. "
               "Check the dates and the reading, then enrol.")


def terms(run):
    # What a learner accepts of a class: its days and its class times. A signed ticket carries it with the page.
    return [str(run.starts_on), str(run.ends_on), run.class_zone] + [
        [start.isoformat(), end.isoformat()] for _, start, end, _ in class_times(run)] if run.delivery_mode == mode.LED else None


def seen(reading, editions):
    """The reading a page shows, as its signed ticket carries it: the list's revision and each document's version."""
    return [str(reading), [[str(key), number] for key, number in editions]]


def place_given(p):
    """The place this very press has already been given, if it has. A second press opens it."""
    return m.CourseEnrolment.objects.filter(learner=p.actor, request=p.ref).values_list("pk", flat=True).first()


def verdict(p, run, name, message):
    given = place_given(p) if message in _FAILED and p.data is not None else None
    if given:
        # A place stands for this press. Never "Nothing was saved" (direction 202).
        return p.done(onward(p, given))
    p.context.pop("form", None)
    p.context["save"] = None
    if message == admission._EARLY:
        p.notice("Enrolment opens on " + day(run.opens_on), "You can enrol from that day.", "Dates use UTC.")
    elif message in _ORDINARY:
        p.notice(*_ORDINARY[message])
    elif message in _FAILED:
        p.notice("We couldn’t enrol you", message, "Nothing was saved.", tone="error")
    else:
        p.notice("This Course is unavailable", "You can’t enrol on it at the moment.",
                 "Go back to see the Courses you can join.")
    if message == admission._LIVE:
        p.button("My Courses", courses_url(), "primary")
    return p.page(name, back="Back to Courses you can join")


def enrol(p):
    """Draw the page to enrol on one offered Course, or enrol the reader on their confirmed press.

    The press counts only for the reading that the page showed. Where that has changed, nobody is enrolled and
    the page comes back with a notice. A repeated press goes on to the place it was given before. A refusal by
    the admission service is shown by ``verdict``. A document that the reader cannot open is counted and not
    named."""
    require(not p.course and not p.group)
    p.cancel = address(p.org, "join")
    run = offered(p).get(pk=UUID(p.q["offer"]))
    release = run.starting_release
    _, circle = teaching_circle(p, run)
    name, led = release.definition.course_name, run.delivery_mode == mode.LED
    proposal, learner = proposed(p, run, p.ref), learner_scope(p)
    reading = proposal.reading
    values = p.form({}, "Enrol on this Course")
    checked = None
    try:
        if values is not None:
            # The press is judged against the reading the page showed, carried in its signed ticket, and never
            # against a list read afresh at the press (direction 202).
            shown = p.state.get("reading")
            asked = replace(proposal, reading=UUID(shown[0])) if shown else None
            try:
                checked = admission.check_place(scope=learner, proposal=asked) if asked else None
            except CourseRefused as exc:
                if str(exc) != admission._CHANGED or shown[0] == str(reading):
                    raise
            if isinstance(checked, admission.Repeat):
                return p.done(onward(p, checked.taking))
            # A class can be edited until somebody enrols (direction 242), so its days are compared as well. The
            # check above holds the class's own lock, and an edit waits for it: what is compared is what is taken.
            # A page opened before that carries no class at all. It is shown once more, like a class that changed.
            moved = checked is not None and p.state.get("class") != terms(checked.run)
            if checked is not None and not moved and seen(shown[0], checked.editions) == shown:
                taken = admission.take_place(scope=learner, proposal=asked, method=p.request.method,
                                             confirmed=True, csrf_checked=True)
                return p.done(onward(p, getattr(taken, "taking", None) or place_given(p)))
            # The class, the list or a document's version is not what the page showed. Nobody is enrolled: the page
            # comes back with all of it as it is now, and the next press enrols on what it shows.
        checked = admission.check_place(scope=learner, proposal=proposal)
    except CourseRefused as exc:
        return verdict(p, run, name, str(exc))
    if isinstance(checked, admission.Repeat):
        return p.done(onward(p, checked.taking))
    run = checked.run
    now_read, now_class = seen(reading, checked.editions), terms(run)
    if values is not None:
        # Both are compared with what the page showed, so that a change of one never hides the other (direction 269).
        read, moved = p.state.get("reading") != now_read, p.state.get("class") != now_class
        if moved and "class" in p.state:
            p.notice(*(BOTH_CHANGED if read else CLASS_CHANGED))
        elif moved:
            p.notice(*(BOTH_UNSEEN if read else CLASS_UNSEEN))
        else:
            p.notice(*READING_CHANGED)
    p.state["class"] = now_class
    p.state["reading"] = now_read
    p.card("How people learn", mode.LABELS[run.delivery_mode])
    plan = checked.dates
    if led:
        post = m.DeliveryEducator.objects.select_related("educator").filter(delivery=run).first()
        p.card("Educator", person_names.shown(post.educator) if post else "Member")
        p.card("Course starts", day(run.starts_on))
        p.card("Last day of the Course", day(run.ends_on))
        names = dict(titles(release))
        for index, (item, start, end, zone) in enumerate(class_times(run), 1):
            p.card(names.get(item, "Session"),
                   f"{moment(start.date(), start.time())} to {moment(end.date(), end.time())}",
                   label=f"Class {index}", detail=f"Class times use {zone}")
        p.card("Places", f"{run.seat_cap} in this class" if run.seat_cap else "Unlimited")
    else:
        p.card("Estimated duration in days", str(plan["duration_days"]))
        p.card("Expected finish if you start today", day(plan["original_expected"]),
               detail=f"Latest finish {day(plan['outer_day'])} · Dates use UTC")
    shown = 0
    unshown = 0
    for key, number in checked.editions:
        document = library.read_document(document_key=key, credential=p.user, version_number=number)
        if document:
            shown += 1
            p.card(document["title"], f"Version {number}", reverse("library_document_version", args=[key, number]),
                   label=f"Reading {shown}")
        else:
            unshown += 1
    if unshown:
        p.card("One document is not shown" if unshown == 1 else f"{unshown} documents are not shown",
               f"You can’t open {'it' if unshown == 1 else 'them'} now.", label="Reading")
    if not checked.editions:
        p.card("Reading", "This Course has no reading list.")
    p.card("What you agree to", admission.CONSENT, chip=CHIP)
    p.context["grid"] = True
    return p.page(name, "Offered by " + circle, introduction="Check the Course, its dates and its reading. "
                  "Then press Enrol on this Course.", help="Enrolling records that you agree to the sentence above.")


ENROLMENT = {"join": join, "enrol": enrol}
