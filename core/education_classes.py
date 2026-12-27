"""Teaching pages for one release: offers to teach, scheduling a class and its dates."""

import hashlib
import json
import re
import zoneinfo
from dataclasses import asdict
from uuid import UUID

from django.db import Error, transaction
from django.urls import reverse

from core import education_access as access, education_forms as f, models as m
from core.education_pages import ERRORS
from src.intevia.services import education_calendar as dates, education_delivery_mode as mode
from src.intevia.services import education_scheduling as sched
from src.intevia.services import person_names
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, require
from src.intevia.services.education_release_reads import _committed

_AREAS = re.compile(
    r"^(Africa|America|Antarctica|Asia|Atlantic|Australia|Europe|Indian|Pacific)/[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)?$")
_BETA_ZONE = dates.warning("Europe/London")
_UNSURE = "We couldn’t do that. Check the page and try again."


def zones():
    names = sorted(name for name in zoneinfo.available_timezones() if _AREAS.match(name))
    return [(dates.BASIS, dates.BASIS), *((name, name.replace("_", " ")) for name in names)]


def day(value):
    return f"{value.day} {value:%b %Y}"


def moment(on, at):
    return f"{day(on)}, {at:%H:%M}"


def quiet(form):
    # The time zone and its Beta sentence are said once, beside the Educator, not under every time.
    for name, field in form.fields.items():
        if name.endswith("_time"):
            field.help_text = ""


def seal(record):
    text = json.dumps(asdict(record), default=str, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def plain(exc):
    # Show the scheduling service's own sentence. Never a driver message or an empty refusal.
    text = str(exc)
    return text if text and text != "Course unavailable." and len(text) < 160 else _UNSURE


def ask(command, **arguments):
    # Run one supplied command inside its own savepoint, so a refusal leaves nothing behind.
    try:
        with transaction.atomic():
            return command(**arguments)
    except sched.SchedulingUnavailable as exc:
        raise Error(str(exc)) from None


def released(p):
    row = _committed(m.CourseRelease.objects.filter(placement=p.place)).get(reference=UUID(p.q["release"]))
    p.cancel = p.url("teaching", release=row.reference)
    return row, row.definition.detail


def titles(row):
    return [(item.pk, item.version.body.title) for item in row.items.order_by("position")]


def offers(p, row):
    return ask(sched.teaching_interests, scope=p.scope, course=p.key, release=row.reference)


def teaching(p):
    """Draw the page "Teaching and classes" for one release. It changes nothing.

    A self-led release shows whether a learner can take it alone. One with no way of learning chosen says so and
    shows no classes. A led one shows its scheduled classes, and the offers to teach and the buttons for them
    where offers can be read for this release. Only somebody who may release the Course gets a link on each
    offer. An unknown release raises."""
    row, detail = released(p)
    p.cancel = p.url("release", release=row.reference)
    led = detail.delivery_mode == mode.LED
    p.card("How people learn", mode.LABELS.get(detail.delivery_mode, "Decide later"))
    p.card("Estimated duration in days",
           str(detail.estimated_duration_days) if detail.estimated_duration_days is not None else "No estimate")
    p.button("What learners said", reverse("course_answers", args=[row.reference]))
    if detail.delivery_mode == mode.SELF:
        try:
            sched.qualify_schedule(p.scope, p.key)
            alone = sched.current_availability(p.place, row.reference)
        except CourseRefused as exc:
            alone = None
            p.notice("Check the Course dates", plain(exc), tone="error")
        if alone:
            p.card("Can a learner take it alone?", "Yes. Learners start when they choose.",
                   detail=f"Enrolment opens {day(alone.opens_on)} · " + (
                       f"Available until {day(alone.available_until)}" if alone.available_until
                       else "No closing date") + " · Dates use UTC")
        else:
            p.card("Can a learner take it alone?", "Not on this release.",
                   detail="Only the newest release of a self-led Course is open to learners.")
        return p.page("Teaching and classes", f"{p.title} · Release {row.number}", back="Back to release")
    p.card("Can a learner take it alone?", "No. An Educator leads each class." if led
           else "Not yet. Choose how people learn, then release the Course again.")
    if not led:
        return p.page("Teaching and classes", f"{p.title} · Release {row.number}", back="Back to release")
    coordinator = access.can_release(p)
    try:
        listed = offers(p, row)
    except CourseRefused as exc:
        p.notice("Teaching offers are closed for this release", plain(exc))
        listed = None
    mine = next((o for o in listed or () if o.educator == p.actor.identity_id), None)
    for offer in listed or ():
        own = offer.educator == p.actor.identity_id
        p.card((offer.name or "Member") + (" (you)" if own else ""), "Has offered to teach this Course",
               detail=f"Class times in {offer.zone or dates.BASIS}", label="Offer to teach",
               tick=p.url("schedule", release=row.reference, educator=offer.educator, interest=offer.reference)
               if coordinator else None)
    runs = _committed(m.ScheduledCourse.objects.filter(starting_release=row, delivery_mode=mode.LED)).order_by(
        "starts_at", "pk")
    for run in runs:
        post = m.DeliveryEducator.objects.select_related("educator").filter(delivery=run).first()
        own = bool(post and post.educator_id == p.actor.pk)
        name = person_names.shown(post.educator) + (" (you)" if own else "") if post else "No Educator"
        places = f"{run.seat_cap} places" if run.seat_cap else "Unlimited places"
        opens = f"Enrolment opens {day(run.opens_on)}" if run.opens_on else "No opening date"
        p.card(run.cohort_ref or (f"Class starting {day(run.starts_on)}" if run.starts_on else "Class"),
               "Educator · " + name, p.url("class", release=row.reference, delivery=run.pk) if own else None,
               detail=f"{opens} · {places}", label="Scheduled class", anchor=f"class-{run.pk}")
    if listed is not None:
        if coordinator:
            p.button("Choose an Educator", p.url("appoint", release=row.reference), "primary")
        elif detail.educator_id == p.actor.pk:
            p.button("Schedule a class", p.url("schedule", release=row.reference,
                                                educator=p.actor.identity_id), "primary")
        if mine:
            p.button("Take back my offer", p.url("withdraw-offer", release=row.reference), "danger")
        else:
            p.button("Offer to teach", p.url("offer", release=row.reference),
                     "secondary" if coordinator or detail.educator_id == p.actor.pk else "primary")
    p.context["grid"] = True
    return p.page("Teaching and classes", f"{p.title} · Release {row.number}", back="Back to release",
                  help="A tick chooses that person as the Educator for a new class." if coordinator and listed
                  else "")


def offer(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED)
    values = p.form(dict(zone=f.choice(
        "Class time zone", zones(), initial=dates.BASIS)), "Offer to teach")
    p.context["form"].fields["zone"].help_text = "Your class times will use this time zone. " + _BETA_ZONE
    if values is not None:
        zone = None if values["zone"] == dates.BASIS else values["zone"]
        try:
            ask(sched.offer_to_teach, scope=p.scope, course=p.key, release=row.reference, request=p.ref,
                csrf_checked=True, zone=zone)
        except CourseRefused as exc:
            p.notice("We couldn’t record your offer", plain(exc), "Nothing was saved.", tone="error")
            return p.page("Offer to teach")
        return p.done(p.cancel)
    return p.page("Offer to teach", f"{p.title} · Release {row.number}",
                  introduction="Your Circle Coordinator sees your offer and can schedule a class with you.")


def withdraw(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED)
    mine = next((o for o in offers(p, row) if o.educator == p.actor.identity_id), None)
    if not mine:
        return p.done(p.cancel)
    values = p.form({}, "Take back my offer", danger=True)
    if values is not None:
        try:
            ask(sched.retract_interest, scope=p.scope, course=p.key, release=row.reference,
                reference=mine.reference, csrf_checked=True)
        except CourseRefused as exc:
            p.notice("We couldn’t take back your offer", plain(exc), "Nothing was changed.", tone="error")
            return p.page("Take back your offer to teach")
        return p.done(p.cancel)
    return p.page("Take back your offer to teach", f"{p.title} · Release {row.number}",
                  introduction="Your Circle Coordinator will no longer see your offer. You can offer again later.")


def appoint(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED and access.can_release(p))
    for key, name in access.educator_names(p):
        p.card(name, "Member of " + p.provider,
               tick=p.url("schedule", release=row.reference, educator=key))
    p.paginate("cards", "members")
    p.context["grid"] = True
    return p.page("Choose an Educator", f"{p.title} · Release {row.number}", back="Back to teaching and classes",
                  help="Someone who offered to teach is chosen from Teaching and classes, so their time zone is kept.")


def class_zone(p, row, educator):
    values = p.form(dict(zone=f.choice("Class time zone", zones(), initial=dates.BASIS)), "Continue")
    p.context["form"].fields["zone"].help_text = "Class times will use this time zone. " + _BETA_ZONE
    if values is not None:
        return p.done(p.url("schedule", release=row.reference, educator=educator, zone=values["zone"]))
    return p.page("Choose the class time zone", f"{p.title} · Release {row.number}")


def review(p, calendar, names, zone, cap=None, label=None):
    p.card("Enrolment opens", day(calendar.opens_on), detail="Dates use UTC")
    p.card("Course starts", day(calendar.starts_on))
    p.card("Last day of the Course", day(calendar.ends_on))
    if cap is not False:
        p.card("Number of places", str(cap) if cap else "Unlimited")
    for index, row in enumerate(calendar.classes, 1):
        p.card(names.get(row.item, "Session"),
               f"{moment(row.starts_on, row.start_time)} to {moment(row.ends_on, row.end_time)}",
               label=f"Class {index}", detail=f"Class times use {zone or dates.BASIS}")
    if label:
        p.card("Class name", label)


def schedule(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED)
    educator = UUID(p.q["educator"])
    interest = UUID(p.q["interest"]) if p.q.get("interest") else None
    name = dict(access.educator_names(p)).get(str(educator))
    require(name, mode.CHOOSE)
    if interest:
        chosen = next((o for o in offers(p, row) if o.reference == interest and o.educator == educator), None)
        require(chosen, "This offer is no longer current.")
        zone = chosen.zone
    elif educator == p.actor.identity_id:
        if "zone" not in p.q:
            return class_zone(p, row, educator)
        zone = None if p.q["zone"] == dates.BASIS else p.q["zone"]
    else:
        zone = None
    sessions = titles(row)
    form = f.LedCalendarForm(p.data, sessions=sessions, zone=zone)
    form.fields["cohort"] = f.words("Class name (optional)", maximum=90,
                                    help="A short name to tell classes apart, such as Spring evening class.")
    quiet(form)
    p.context.update(form=form, save="Review schedule")
    p.card("Educator", name, detail=f"Class times use {zone or dates.BASIS}." + (" " + _BETA_ZONE if zone else ""))
    lead = f"{p.title} · Release {row.number}"
    if p.data is not None and p.action in ("save", "confirm"):
        if not form.is_valid():
            for line in form.non_field_errors():
                p.notice("Check the class dates", line, tone="error")
            p.context["error"] = ERRORS[3]
            return p.page("Schedule a class", lead)
        data = form.cleaned_data
        label = (data.get("cohort") or "").strip() or None
        plan = sched.Schedule(course=p.key, delivery_mode=mode.LED, release_policy="PINNED", educator=educator,
                              calendar=data["calendar"], seat_cap=data.get("seat_cap"), cohort_ref=label,
                              interest=interest)
        try:
            fresh = ask(sched.prepare_schedule, scope=p.scope, plan=plan)
            require(fresh.release == row.reference, sched._STALE)
            require(not fresh.places.refusal, fresh.places.refusal)
            if p.action == "confirm" and p.state.get("seal") == seal(fresh):
                done = ask(sched.schedule_course, scope=p.scope, offer=fresh, request=p.ref,
                           confirmed=True, csrf_checked=True)
                return p.done(p.cancel + f"#class-{done.delivery}")
        except CourseRefused as exc:
            p.state.pop("seal", None)
            p.notice("We couldn’t schedule this class", plain(exc), "Nothing was saved.", tone="error")
            return p.page("Schedule a class", lead)
        if p.action == "confirm":
            p.notice("The schedule changed while you were checking it", "Check it again before you save.")
        p.state["seal"] = seal(fresh)
        p.context["cards"] = []
        p.card("Educator", name)
        review(p, data["calendar"], dict(sessions), zone, data.get("seat_cap"), label)
        if fresh.places.warning:
            p.notice("Course places during Beta", fresh.places.warning)
        p.context.update(confirm=True, save="Schedule this class", fields_hidden=True)
        return p.page("Check the class schedule", "Learners can enrol from the opening date. "
                      "The Educator can change the dates until enrolment opens.")
    return p.page("Schedule a class", lead)


def calendar_view(p):
    return ask(sched.read_calendar, scope=p.scope, delivery=UUID(p.q["delivery"]))


def klass(p):
    row, _ = released(p)
    try:
        view = calendar_view(p)
    except CourseRefused as exc:
        p.notice("You can’t open these class dates", plain(exc), tone="error")
        return p.page("Class dates", f"{p.title} · Release {row.number}", back="Back to teaching and classes")
    zone = view.calendar.zone
    p.card("Educator", (p.actor.display_name or "Member") + " (you)")
    review(p, view.calendar, dict(titles(row)), zone, view.seat_cap)
    if zone and zone != dates.BASIS:
        p.notice("Class time zone during Beta", _BETA_ZONE)
    if database_now() < view.window.opens_at:
        p.button("Change dates", p.url("class-dates", release=row.reference, delivery=view.delivery), "primary")
        note = "You can change the dates until enrolment opens. The time zone and the number of places stay as scheduled."
    else:
        note = "Enrolment has opened. The Course dates can no longer be changed."
    return p.page("Class dates", f"{p.title} · Release {row.number}", back="Back to teaching and classes", help=note)


def redate(p):
    row, _ = released(p)
    p.cancel = p.url("class", release=row.reference, delivery=p.q["delivery"])
    try:
        view = calendar_view(p)
    except CourseRefused as exc:
        p.notice("You can’t change these class dates", plain(exc), tone="error")
        return p.page("Change class dates", back="Back to class dates")
    sessions, zone = titles(row), view.calendar.zone
    if zone == dates.BASIS:
        zone = None
    initial = dict(opens_on=view.calendar.opens_on, starts_on=view.calendar.starts_on, ends_on=view.calendar.ends_on)
    for item in view.calendar.classes:
        for side, on, at, offset in (("start", item.starts_on, item.start_time, item.start_offset),
                                     ("end", item.ends_on, item.end_time, item.end_offset)):
            initial.update({f"class_{item.item}_{side}_day": on, f"class_{item.item}_{side}_time": at,
                            f"class_{item.item}_{side}_offset": offset})
    changed = p.data is not None and p.state.get("seen") != seal(view)
    form = f.LedCalendarForm(None if changed else p.data, sessions=sessions, zone=zone, editing=True, initial=initial)
    quiet(form)
    p.context.update(form=form, save="Review dates")
    p.card("Class time zone", zone or dates.BASIS, detail=_BETA_ZONE if zone else "")
    p.state["seen"] = seal(view)
    if changed:
        p.notice("The dates have changed", "Check them and try again.")
        return p.page("Change class dates", f"{p.title} · Release {row.number}")
    if p.data is not None and p.action in ("save", "confirm"):
        if not form.is_valid():
            for line in form.non_field_errors():
                p.notice("Check the class dates", line, tone="error")
            p.context["error"] = ERRORS[3]
            return p.page("Change class dates")
        calendar = form.cleaned_data["calendar"]
        if p.action == "confirm":
            try:
                ask(sched.replace_calendar, scope=p.scope, delivery=view.delivery, previous=view,
                    calendar=calendar, confirmed=True, csrf_checked=True)
            except CourseRefused as exc:
                p.notice("We couldn’t change the dates", plain(exc), "Nothing was changed.", tone="error")
                return p.page("Change class dates")
            return p.done(p.cancel)
        p.context["cards"] = []
        review(p, calendar, dict(sessions), zone, False)
        p.context.update(confirm=True, save="Save new dates", fields_hidden=True)
        return p.page("Check the new dates", "The time zone and the number of places stay as scheduled.")
    return p.page("Change class dates", f"{p.title} · Release {row.number}")


CLASSES = {"teaching": teaching, "offer": offer, "withdraw-offer": withdraw, "appoint": appoint,
           "schedule": schedule, "class": klass, "class-dates": redate}
