"""Finding a Course to join and enrolling. The admission service decides every verdict."""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from django.db.models import Exists, OuterRef
from django.urls import NoReverseMatch, reverse

from core import models as m
from core.education_classes import day, moment, titles
from core.education_pages import address
from core.my_courses import courses_url
from src.intevia.services import education_admission as admission, education_calendar as dates
from src.intevia.services import education_delivery_mode as mode, library_document_reads as library
from src.intevia.services import person_names
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope, head, require
from src.intevia.services.education_release_reads import _committed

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


def join(p):
    require(not p.course and not p.group)
    p.cancel = address(p.org)
    now = database_now()
    for run in listed(p, now):
        _, circle = teaching_circle(p, run)
        early = now < dates.opening(run.opens_on)
        if run.delivery_mode == mode.LED:
            # The size of the class, not the places left: whether one is left is said on the Course's own page.
            places = (f"{run.seat_cap} {'place' if run.seat_cap == 1 else 'places'} in this class" if run.seat_cap
                      else "Unlimited places")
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
    return p.page("Courses you can join", "No Courses are open for enrolment in this organisation yet." if empty
                  else "Open a Course to check its dates and reading before you enrol.", back="Back to courses")


def onward(p, taking=None):
    if taking:
        try:
            return reverse("my_course", args=[taking])
        except NoReverseMatch:
            pass
    return address(p.org)


READING_CHANGED = ("The reading for this Course changed while you were on this page.", "Please check it, then enrol.")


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
    owner, circle = teaching_circle(p, run)
    name, led = release.definition.course_name, run.delivery_mode == mode.LED
    if led:
        rows = m.DeliveryReading.objects.filter(delivery=run, personal=False)
        tip = rows.filter(~Exists(rows.filter(predecessor_id=OuterRef("pk")))).first()
        require(tip)
        reading = tip.pk
    else:
        reading = release.collection.reference
    proposal = admission.Proposal(release.placement.course.course_id, release.reference, run.pk,
                                  owner.circle_uuid, reading, admission.CONSENT, p.ref)
    learner = LearnerScope(p.user, p.actor.identity_id, p.actor.access_epoch, p.org)
    values = p.form({}, "Enrol on this Course")
    changed, checked = False, None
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
            if checked is not None and seen(shown[0], checked.editions) == shown:
                taken = admission.take_place(scope=learner, proposal=asked, method=p.request.method,
                                             confirmed=True, csrf_checked=True)
                return p.done(onward(p, getattr(taken, "taking", None) or place_given(p)))
            # The list or a document's version is not what the page showed. Nobody is enrolled: the page comes
            # back with the reading as it is now, and the next press enrols on what it shows.
            changed = True
        checked = admission.check_place(scope=learner, proposal=proposal)
    except CourseRefused as exc:
        return verdict(p, run, name, str(exc))
    if isinstance(checked, admission.Repeat):
        return p.done(onward(p, checked.taking))
    if changed:
        p.notice(*READING_CHANGED)
    p.state["reading"] = seen(reading, checked.editions)
    p.card("How people learn", mode.LABELS[run.delivery_mode])
    plan = checked.dates
    if led:
        post = m.DeliveryEducator.objects.select_related("educator").filter(delivery=run).first()
        p.card("Educator", person_names.shown(post.educator) if post else "Member")
        p.card("Course starts", day(run.starts_on))
        p.card("Last day of the Course", day(run.ends_on))
        zone, names = dates.zone_info(run.class_zone or dates.BASIS), dict(titles(release))
        for index, item in enumerate(run.classes.order_by("item__position"), 1):
            start, end = item.starts_at.astimezone(zone), item.ends_at.astimezone(zone)
            p.card(names.get(item.item_id, "Session"),
                   f"{moment(start.date(), start.time())} to {moment(end.date(), end.time())}",
                   label=f"Class {index}", detail=f"Class times use {run.class_zone or dates.BASIS}")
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
