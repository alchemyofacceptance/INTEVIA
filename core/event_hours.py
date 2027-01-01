import logging
from datetime import timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models as m
from core.cache import personal_response
from core.education_classes import zones
from src.intevia.services import _record_names, discussion, member_navigation as navigation

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@lru_cache(maxsize=1)
def known():
    return available_timezones()


def checked(name):
    # A zone is UTC or names a place. The machine's own zone names none, and is refused.
    return name if name and len(name) <= 80 and name in known() and (name == "UTC" or "/" in name) else ""


def own_zone(person):
    row = m.PersonHours.objects.filter(identity=person).values_list("zone", "browser_zone").first()
    return (checked(row[0]) or checked(row[1]) if row else "") or "UTC"


def clock_words(moment, zone, now):
    # "15:20 in Europe/Paris", with the day where it is not today for this reader or not the day in UTC.
    # core/static/core/release.js says the same words.
    local = moment.astimezone(ZoneInfo(zone))
    another = local.date() != moment.astimezone(ZoneInfo("UTC")).date() or local.date() != now.astimezone(ZoneInfo(zone)).date()
    day = f" on {local:%A} {local.day} {local:%B}" if another else ""
    return f"{local:%H:%M}{day} " + ("UTC" if zone == "UTC" else "in " + zone.replace("_", " "))


def clocks(person, owners):
    return own_zone(person), dict(m.OrganisationClock.objects.filter(
        living_organism_id__in=set(owners)).values_list("living_organism_id", "zone"))


def period(start, minutes, zone):
    basis = ZoneInfo(zone)
    a = start.astimezone(basis)
    day = f"{a:%A} {a.day} {a:%B %Y}, "
    if minutes is None:
        return day + a.strftime("%H:%M %Z")
    b = (start + timedelta(minutes=minutes)).astimezone(basis)
    end = "%H:%M" if a.date() == b.date() else "%A %d %B %Y, %H:%M"
    first = a.strftime("%H:%M %Z" if a.utcoffset() != b.utcoffset() else "%H:%M")
    return f"{day}{first} to {b.strftime(end)} {b:%Z}"


def display(start, minutes, owner, pair):
    zone, local = pair
    line = period(start, minutes, zone) + " your time"
    if owner in local:
        line += " (Organisation’s local time " + period(start, minutes, local[owner]) + ")"
    return line


def active(person, user):
    return m.Identity.objects.select_for_update().filter(
        pk=person.pk, credential=user, access_epoch=person.access_epoch, access_state=m.Identity.AccessState.ACTIVE
    ).first()


def remember_browser(request, person):
    try:
        zone = checked(request.POST.get("browser_zone", ""))
        with transaction.atomic():
            if active(person, request.user):
                if zone:
                    m.PersonHours.objects.update_or_create(identity=person, defaults=dict(browser_zone=zone))
                else:
                    m.PersonHours.objects.filter(identity=person).update(browser_zone="")
    except Exception as error:
        logging.getLogger(__name__).warning("Browser clock unavailable at sign-in (%s)", type(error).__name__)


def zone_choices():
    return [("", "Use my browser’s time zone"), *zones()]


def clock_field(label):
    return forms.TimeField(label=label, required=False,
                           widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))


class Hours(forms.Form):
    zone = forms.ChoiceField(label="Your time zone", choices=zone_choices, required=False)
    every_day = forms.BooleanField(label="The same hours every day", required=False)
    from_time = clock_field("From")
    to_time = clock_field("To")

    def __init__(self, post, row):
        initial = dict(zone=row.zone, every_day=row.every_day, from_time=row.from_time, to_time=row.to_time)
        super().__init__(post, initial=initial)
        self.week = []
        for day in DAYS:
            a, b = day+"_from", day+"_to"
            self.fields[a], self.fields[b] = clock_field("From"), clock_field("To")
            self.initial[a], self.initial[b] = row.days.get(day, ("", ""))
            self.week.append((day, self[a], self[b]))

    def clean(self):
        d = super().clean()
        days = {}
        same = d.get("every_day")
        for day in (("",) if same else DAYS):
            a, b = (day+"_from", day+"_to") if day else ("from_time", "to_time")
            start, end = d.get(a), d.get(b)
            if day and not start and not end:
                continue
            if not start or not end or start >= end:
                self.add_error(b, "Give a start and a later finish on the same day.")
            elif day:
                days[day] = [start.strftime("%H:%M"), end.strftime("%H:%M")]
        if not same and not days:
            self.add_error(None, "Give your usual hours for at least one day.")
        d["days"] = days
        return d


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def hours(request):
    person = request.intevia_identity
    post = request.method == "POST"
    if post and not active(person, request.user):
        return render(request, "core/organisation_unavailable.html", status=404)
    row = m.PersonHours.objects.filter(identity=person).first() or m.PersonHours(identity=person)
    form = Hours(request.POST if post else None, row)
    if post and form.is_valid():
        d = form.cleaned_data
        row.zone, row.every_day, row.days = d["zone"], d["every_day"], d["days"]
        if row.every_day:
            row.from_time, row.to_time = d["from_time"], d["to_time"]
        else:
            row.from_time, row.to_time = "08:00", "21:00"
        row.save()
        messages.success(request, "Your hours are saved.")
        return redirect("event_hours")
    return render(request, "core/event_hours.html", dict(form=form, browser=row.browser_zone),
                  status=400 if post else 200)


class Convention(forms.Form):
    zone = forms.ChoiceField(label="Organisation time", choices=lambda: [("", "Global"), *zones()], required=False)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def convention(request, org):
    try:
        actor, owner, at, state = navigation._admitted_scope(request.user, org)
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", status=404)
    if state != "ACTIVE" or not discussion._rows(
            "SELECT 1 WHERE public.disc_office(%s,NULL,%s,%s) IS NOT NULL", [owner, actor.pk, at]):
        return render(request, "core/organisation_unavailable.html", status=404)
    rows = m.OrganisationClock.objects.filter(living_organism_id=owner)
    post = request.method == "POST"
    form = Convention(request.POST if post else None, initial=dict(zone=rows.values_list("zone", flat=True).first()))
    if post and form.is_valid():
        zone = form.cleaned_data["zone"]
        if zone:
            m.OrganisationClock.objects.update_or_create(living_organism_id=owner, defaults=dict(zone=zone))
        else:
            rows.delete()
        messages.success(request, "The organisation’s time is saved.")
        return redirect(reverse("organisation_settings", args=[org]) + "?tab=events")
    name = _record_names.full_name_and_short_label(owner_id=owner, cut=at)[1]
    return render(request, "core/event_clock.html", dict(form=form, library_org=org, name=name), status=400 if post else 200)
