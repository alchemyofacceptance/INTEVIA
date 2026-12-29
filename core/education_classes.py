"""Teaching pages for one release: offers to teach, scheduling a class and its dates."""

import hashlib
import json
import re
import zoneinfo
from dataclasses import asdict
from uuid import UUID

from django.contrib import messages
from django.db import Error, transaction
from django.urls import reverse

from core import education_access as access, education_forms as f, models as m
from core.coordinator_waiting import TEACH, _name, claims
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


def clock(at):
    # Hours and minutes. A class stored with seconds before direction 239 still shows them.
    return f"{at:%H:%M:%S}" if at.second else f"{at:%H:%M}"


def moment(on, at):
    return f"{day(on)}, {clock(at)}"


def class_times(run):
    # Each class of a scheduled Course, in order: its release item, its first and last moment on the class's own
    # clock, and the name of that clock.
    name = run.class_zone or dates.BASIS
    zone = dates.zone_info(name)
    return [(item.item_id, item.starts_at.astimezone(zone), item.ends_at.astimezone(zone), name)
            for item in run.classes.order_by("item__position")]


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
    waits = [o.reference for o in listed or () if o.educator != p.actor.identity_id] if coordinator else []
    owner = m.Circle.objects.get(parent_organism=p.lo, circle_uuid=p.scope.circle) if waits else None
    held = claims(TEACH, waits, person=p.actor.pk, org=p.org, circle=owner.pk, circle_uuid=owner.circle_uuid,
                  at=database_now()) if waits else {}
    for offer in listed or ():
        own = offer.educator == p.actor.identity_id
        p.card((offer.name or "Member") + (" (you)" if own else ""), "Has offered to teach this Course",
               detail=f"Class times in {offer.zone or dates.BASIS}", label="Offer to teach",
               waits=True, anchor=f"offer-{offer.reference}", claim=held.get(offer.reference),
               decline=p.url("decline-offer", release=row.reference, interest=offer.reference)
               if offer.reference in waits else None,
               choose=p.url("schedule", release=row.reference, educator=offer.educator, interest=offer.reference)
               if coordinator else None)
    runs = _committed(m.ScheduledCourse.objects.filter(starting_release=row, delivery_mode=mode.LED)).order_by(
        "starts_at", "pk")
    for run in runs:
        post = m.DeliveryEducator.objects.select_related("educator").filter(delivery=run).first()
        own = bool(post and post.educator_id == p.actor.pk)
        name = person_names.shown(post.educator) + (" (you)" if own else "") if post else "No Educator"
        places = f"{run.seat_cap} {'place' if run.seat_cap == 1 else 'places'}" if run.seat_cap else "Unlimited places"
        opens = f"Enrolment opens {day(run.opens_on)}" if run.opens_on else "No opening date"
        where = dict(release=row.reference, delivery=run.pk)
        p.card(class_heading(run), "Educator · " + name, p.url("class", **where) if own or coordinator else None,
               detail=f"{opens} · {places}", label="Scheduled class", anchor=f"class-{run.pk}",
               presses=[("Edit this class", p.url("edit-class", **where), "secondary")] if own or coordinator else ())
    if listed is not None:
        if coordinator:
            p.button("Schedule a class", p.url("appoint", release=row.reference), "primary")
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
                  help="Choose makes that person the Educator of a new class." if coordinator and listed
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


def decline(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED and access.can_release(p))
    chosen = next((o for o in offers(p, row) if o.reference == UUID(p.q["interest"])
                   and o.educator != p.actor.identity_id), None)
    if not chosen:
        p.notice("This offer is no longer waiting", "Somebody has answered it, or it was taken back.")
        return p.page("Not this time", back="Back to teaching and classes")
    name = chosen.name or "Member"
    values = p.form({}, "Not this time")
    if values is not None:
        try:
            ask(sched.decline_offer, scope=p.scope, course=p.key, release=row.reference,
                reference=chosen.reference, csrf_checked=True)
        except CourseRefused as exc:
            p.notice("We couldn’t close this offer", plain(exc), "Nothing was changed.", tone="error")
            return p.page("Not this time")
        return p.done(p.cancel)
    return p.page("Not this time", f"{p.title} · Release {row.number}",
                  introduction=f"This closes {name}’s offer to teach. INTEVIA tells {name} on their Home that it was "
                               "not taken up this time, and that they can offer again.")


def appoint(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED and access.can_release(p))
    for key, name in access.educator_names(p):
        p.card(name, "Member of " + p.provider,
               tick=p.url("schedule", release=row.reference, educator=key))
    p.paginate("cards", "members")
    p.context["grid"] = True
    return p.page("Choose an Educator", f"{p.title} · Release {row.number}", back="Back to teaching and classes",
                  introduction="This is the first step of scheduling a class. The dates and the number of places come next.",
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


def class_made(p, delivery):
    # The class that this form has already made. A form pressed twice, sent again or opened again leads there, and
    # nothing is made or changed a second time (direction 269).
    messages.info(p.request, "This class is already scheduled. Nothing more was saved.")
    return p.done(p.cancel + f"#class-{delivery}")


def offer_gone(p, row, interest, educator):
    # The offer was answered, taken back or ended while a Coordinator filled in the form. They read what happened, and
    # what they typed stays on the page. It cannot be saved here: the offer is what this form was for (direction 256).
    offer = m.CourseTeachingInterest.objects.select_related("actor", "declined_by", "appointment").filter(
        pk=interest, release=row, actor__identity_id=educator).first()
    require(offer and access.coordinates(p), "This offer is no longer current.")
    if offer.appointment_id and offer.appointment.actor_id == p.actor.pk and p.data is None:
        return class_made(p, offer.appointment.delivery_id)
    name, newest = _name(offer.actor), p.latest
    again = newest.number > row.number
    led = newest.definition.detail.delivery_mode == mode.LED
    lines, made = [], None
    if offer.declined_by_id:
        who = "You" if offer.declined_by_id == p.actor.pk else _name(offer.declined_by)
        title = f"{who} answered this offer “Not this time”"
    elif offer.appointment_id:
        title = f"{name} has already been chosen from this offer"
        made = m.ScheduledCourse.objects.get(pk=offer.appointment.delivery_id)
        lines.append(f"The class is scheduled: {class_heading(made)}.")
    elif offer.closed_at:
        title = f"{name} took this offer back"
    elif again:
        title = "This Course was released again"
        lines.append(f"{name}’s offer was for release {row.number}, so it has ended.")
    else:
        title = f"{name}’s place in this Circle has changed since this offer"
    if p.data is not None:
        lines.append("Nothing that you typed here was saved." if made else "No class was made from this form.")
        zone = None if offer.class_zone == dates.BASIS else offer.class_zone
        form = f.LedCalendarForm(p.data, sessions=titles(row), zone=zone)
        form.fields["cohort"] = f.class_name()
        quiet(form)
        form._errors = {}  # Nothing here is being checked for saving, so no field is marked as wrong.
        p.context["form"] = form
        lines.append("What you typed is still here, so that you can copy it. It can’t be saved with this offer.")
    if made:
        p.button("Open the class", p.url("class", release=row.reference, delivery=made.pk), "primary")
    if not led:
        lines.append(f"Release {newest.number} is not led by an Educator, so no class can be scheduled for it.")
    elif str(educator) in dict(access.educator_names(p)):
        lines.append(f"You can still choose {name} for {'another' if made else 'a'} class, from “Schedule a class”.")
        if p.data is not None and zone and offer.actor_id != p.actor.pk:
            lines.append(f"The times here use {zone}. The new form uses {dates.BASIS}, so change each time as you copy it.")
    p.notice(title, *lines)
    p.context["save"] = None
    if led:
        p.button("Schedule a class", p.url("appoint", release=newest.reference))
    return p.page("This offer is no longer waiting", f"{p.title} · Release {row.number}", back="Back to teaching and classes")


def schedule(p):
    row, detail = released(p)
    require(detail.delivery_mode == mode.LED)
    if p.data is not None:
        made = m.ScheduledCourse.objects.filter(actor=p.actor, request=p.ref, starting_release=row).first()
        if made:
            return class_made(p, made.pk)
    educator = UUID(p.q["educator"])
    interest = UUID(p.q["interest"]) if p.q.get("interest") else None
    if interest:
        try:
            waits = offers(p, row)
        except CourseRefused:
            # The Course was released again while the form was open. It is told like every other end of an offer.
            require(p.latest and p.latest.number > row.number, "This offer is no longer current.")
            waits = ()
        chosen = next((o for o in waits if o.reference == interest and o.educator == educator), None)
        if not chosen:
            return offer_gone(p, row, interest, educator)
    name = dict(access.educator_names(p)).get(str(educator))
    require(name, mode.CHOOSE)
    if interest:
        zone = chosen.zone
    elif educator == p.actor.identity_id:
        if "zone" not in p.q:
            return class_zone(p, row, educator)
        zone = None if p.q["zone"] == dates.BASIS else p.q["zone"]
    else:
        zone = None
    sessions = titles(row)
    form = f.LedCalendarForm(p.data, sessions=sessions, zone=zone)
    form.fields["cohort"] = f.class_name()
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
        coordinates = educator != p.actor.identity_id
        return p.page("Check the class schedule", "Learners can enrol from the opening date. "
                      "Until somebody enrols, you and the Educator can still change everything." if coordinates else
                      "Learners can enrol from the opening date. Until somebody enrols, you can still change everything.")
    return p.page("Schedule a class", lead)


def calendar_view(p):
    return ask(sched.read_calendar, scope=p.scope, delivery=UUID(p.q["delivery"]))


def class_heading(run):
    return run.cohort_ref or (f"Class starting {day(run.starts_on)}" if run.starts_on else "Class")


def class_words(view, names):
    # The class as two people would compare it, line by line: what an edit can change, and the places taken.
    calendar = view.calendar
    return [["Class name", view.cohort_ref or "None"],
            ["Number of places", str(view.seat_cap) if view.seat_cap else "Unlimited"],
            ["Places taken", str(view.taken)],
            ["Class time zone", calendar.zone],
            ["Enrolment opens", day(calendar.opens_on)],
            ["Course starts", day(calendar.starts_on)],
            ["Last day of the Course", day(calendar.ends_on)],
            *([f"Class {index} · {names.get(row.item, 'Session')}",
               f"{moment(row.starts_on, row.start_time)} to {moment(row.ends_on, row.end_time)}"]
              for index, row in enumerate(calendar.classes, 1))]


def taken_words(view):
    return f"{view.taken} {'place is' if view.taken == 1 else 'places are'} taken."


def klass(p):
    row, _ = released(p)
    try:
        view = calendar_view(p)
    except CourseRefused as exc:
        p.notice("You can’t open this class", plain(exc), tone="error")
        return p.page("Scheduled class", f"{p.title} · Release {row.number}", back="Back to teaching and classes")
    zone = view.calendar.zone
    post = m.DeliveryEducator.objects.select_related("educator").get(delivery=view.delivery)
    p.card("Educator", person_names.shown(post.educator) + (" (you)" if post.educator_id == p.actor.pk else ""))
    review(p, view.calendar, dict(titles(row)), zone, view.seat_cap, view.cohort_ref)
    p.card("Places taken", str(view.taken))
    if zone and zone != dates.BASIS:
        p.notice("Class time zone during Beta", _BETA_ZONE)
    p.button("Edit this class", p.url("edit-class", release=row.reference, delivery=view.delivery), "primary")
    note = (_BOOKED if view.booked else "Nobody has enrolled yet, so everything here can be changed.")
    return p.page("Scheduled class", f"{p.title} · Release {row.number}", back="Back to teaching and classes", help=note)


_BOOKED = ("Somebody has enrolled, so the dates, the class times and the time zone stay as they accepted them. "
           "The name and the number of places can still be changed.")


def stored(view):
    # The class as its form shows it.
    calendar = view.calendar
    initial = dict(cohort=view.cohort_ref, seat_cap=view.seat_cap, zone=calendar.zone, opens_on=calendar.opens_on,
                   starts_on=calendar.starts_on, ends_on=calendar.ends_on)
    for item in calendar.classes:
        for side, on, at, offset in (("start", item.starts_on, item.start_time, item.start_offset),
                                     ("end", item.ends_on, item.end_time, item.end_offset)):
            initial.update({f"class_{item.item}_{side}_day": on, f"class_{item.item}_{side}_time": at,
                            f"class_{item.item}_{side}_offset": offset})
    return initial


def edit_form(p, view, sessions):
    initial = stored(view)
    if view.booked:
        return f.BookedClassForm(p.data, initial=initial)
    # The times are read on the clock chosen on this form, so the zone is taken from it first.
    zone = p.data.get("zone", dates.BASIS) if p.data is not None else view.calendar.zone
    form = f.LedCalendarForm(p.data, sessions=sessions, zone=None if zone == dates.BASIS else zone, initial=initial)
    listed = zones()
    if view.calendar.zone not in dict(listed):
        listed.append((view.calendar.zone, view.calendar.zone))
    form.fields.update(cohort=f.class_name(), zone=f.choice("Class time zone", listed))
    form.fields["zone"].help_text = "Class times use this time zone. " + _BETA_ZONE
    form.order_fields(["cohort", "seat_cap", "opens_on", "starts_on", "ends_on", "zone"])
    quiet(form)
    return form


def edit_class(p):
    row, _ = released(p)
    title, lead = "Edit this class", f"{p.title} · Release {row.number}"
    p.cancel = p.url("class", release=row.reference, delivery=p.q["delivery"])
    try:
        view = calendar_view(p)
    except CourseRefused as exc:
        p.notice("You can’t edit this class", plain(exc), tone="error")
        return p.page(title, lead, back="Back to the class")
    sessions = titles(row)
    names = dict(sessions)
    now, seen = class_words(view, names), p.state.get("seen")
    p.state["seen"] = now
    form = edit_form(p, view, sessions)
    p.context.update(form=form, save="Save" if view.booked else "Review the class")
    if view.taken:
        p.card("Places taken", str(view.taken))
    note = _BOOKED if view.booked else ""
    if p.data is not None and seen != now:
        # Somebody saved the class, or enrolled, after this page was opened. Say what, keep what was typed, save nothing.
        old = dict(seen or ())
        p.notice("This class changed while you were on this page",
                 *(f"{name}: {value}" + (f" (it was {old[name]})" if name in old else "")
                   for name, value in now if old.get(name) != value),
                 *([_BOOKED] if view.booked else []),
                 "Nothing you typed has been saved. It is still on the form. Check it, then save.")
        return p.page(title, lead, help=note)
    if p.data is not None and p.action in ("save", "confirm"):
        if not form.is_valid():
            for line in form.non_field_errors():
                p.notice("Check the class dates", line, tone="error")
            p.context["error"] = ERRORS[3]
            return p.page(title, lead, help=note)
        data = form.cleaned_data
        calendar = view.calendar if view.booked else data["calendar"]
        cap, label = data.get("seat_cap"), (data.get("cohort") or "").strip() or None
        if cap is not None and cap < view.taken:
            form.add_error("seat_cap", f"{taken_words(view)} Choose {view.taken} or more.")
            p.context["error"] = ERRORS[3]
            return p.page(title, lead, help=note)
        if view.booked or p.action == "confirm":
            try:
                ask(sched.edit_class, scope=p.scope, delivery=view.delivery, previous=view, calendar=calendar,
                    seat_cap=cap, cohort_ref=label, confirmed=True, csrf_checked=True)
            except CourseRefused as exc:
                p.notice("We couldn’t change this class", plain(exc), "Nothing was changed.", tone="error")
                return p.page(title, lead, help=note)
            return p.done(p.cancel)
        p.context["cards"] = []
        review(p, calendar, names, calendar.zone, cap, label)
        p.context.update(confirm=True, save="Save this class", fields_hidden=True)
        return p.page("Check the class", "This is how the class will stand when you save it.")
    return p.page(title, lead, help=note)


CLASSES = {"teaching": teaching, "offer": offer, "withdraw-offer": withdraw, "decline-offer": decline, "appoint": appoint,
           "schedule": schedule, "class": klass, "edit-class": edit_class}
