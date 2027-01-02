import hashlib
import re
import secrets
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from core import event_hours
from core.accounts.address import confirmed_record
from core.cache import personal_response
from core.models import WaitingEmail
from email_foundation import contracts, mail
from src.intevia.services.clock import database_now

Often = WaitingEmail.Often
HELP = {
    Often.SOON: "We gather new items for 15 minutes and write at most twice in 24 hours.",
    Often.DAY: "At 09:00 when something new waits.",
    Often.WEEK: "On Monday at 09:00 when something new waits.",
    Often.NEVER: "You can always see what waits on Home.",
}
SAVED = {
    Often.SOON: "INTEVIA will write to you as things happen.",
    Often.DAY: "INTEVIA will write to you once a day, when something new waits.",
    Often.WEEK: "INTEVIA will write to you on Mondays, when something new waits.",
    Often.NEVER: "INTEVIA will not write to you when work waits.",
}
CODE = re.compile(r"[0-9a-f]{64}")


def on():
    return settings.INTEVIA_WAITING_EMAIL is True and not mail.off()


def code(row):
    return salted_hmac("waiting-email.stop", row.seed, algorithm="sha256").hexdigest()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def new_code(row):
    row.seed = secrets.token_hex(32)
    row.digest = digest(code(row))


def standing(person):
    row = WaitingEmail.objects.filter(person=person).first() if on() else None
    return {"often": row.get_often_display(), "chosen": row.chosen} if row else None


def next_look(often, now, zone):
    # The next 09:00 of the person's own clock. An hour that a clock skips is passed over, and one it repeats counts once.
    if often in (Often.SOON, Often.NEVER):
        return now if often == Often.SOON else None
    basis = ZoneInfo(zone)
    day = now.astimezone(basis).date()
    while True:
        at = datetime.combine(day, time(9), tzinfo=basis).astimezone(timezone.utc)
        if at > now and (often == Often.DAY or day.weekday() == 0):
            return at
        day += timedelta(days=1)


def choose(person, often, now):
    # The caller holds the person's row.
    row = WaitingEmail.objects.select_for_update().filter(person=person).first()
    if row is None:
        row = WaitingEmail(person=person, often=Often.NEVER, revision=0)
        new_code(row)
    elif row.often == Often.NEVER and often != Often.NEVER:
        new_code(row)  # A fresh start. An email from before the stop cannot stop this one.
    row.often, row.chosen, row.revision = often, now, row.revision + 1
    row.zone = event_hours.own_zone(person)
    row.look, row.gathering, row.held = next_look(often, now, row.zone), None, None
    row.save()


def new_address(person):
    # Whoever reads the old inbox can no longer press for this person.
    row = WaitingEmail.objects.select_for_update().filter(person=person).first()
    if row:
        new_code(row)
        row.revision += 1
        row.held = None
        row.save(update_fields=["seed", "digest", "revision", "held"])


@sensitive_variables()
def stop(value):
    with transaction.atomic():
        row = WaitingEmail.objects.select_for_update().filter(digest=digest(value)).first()
        if row is None:
            return False
        if row.often != Often.NEVER:
            WaitingEmail.objects.filter(pk=row.pk).update(often=Often.NEVER, chosen=database_now(), look=None, gathering=None, held=None,
                                                          revision=F("revision") + 1)
        return True


class Choice(forms.Form):
    often = forms.ChoiceField(choices=Often.choices, error_messages={"required": "Choose how often we shall write.",
                                                                    "invalid_choice": "Choose one of the four."})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def choice(request):
    from core import cancelled_event_email as cancellations
    person = request.intevia_identity
    if not (on() or cancellations.on()) or person is None:
        raise Http404
    address = confirmed_record(person)
    cancellation_press = request.method == "POST" and "cancellation_choice" in request.POST
    form = Choice(request.POST if request.method == "POST" and not cancellation_press else None)
    status = 200
    if cancellation_press and address is not None:
        value = request.POST.get("cancellation_choice")
        if not cancellations.on() or value not in ("yes", "no"):
            raise Http404
        with transaction.atomic():
            held = event_hours.active(person, request.user)
            if held is None:
                return redirect("login")
            cancellations.choose(held, value == "yes")
        messages.success(request, "Your choice about cancelled events was saved.")
        return redirect("waiting_email")
    if request.method == "POST" and not cancellation_press and address is not None:
        if not on():
            raise Http404
        if form.is_valid():
            with transaction.atomic():
                held = event_hours.active(person, request.user)
                if held is None:
                    return redirect("login")
                choose(held, form.cleaned_data["often"], database_now())
            messages.success(request, SAVED[form.cleaned_data["often"]])
            return redirect("f0-you")
        status = 400
    chosen = WaitingEmail.objects.filter(person=person).values_list("often", flat=True).first() or Often.NEVER
    return render(request, "core/waiting_email.html", {
        "form": form, "address": address, "zone": event_hours.own_zone(person), "notice": contracts.privacy_notice_url(),
        "work_email_on": on(), "cancellation_email_on": cancellations.on(),
        "cancellation_enabled": not cancellations.Choice.objects.filter(person=person, enabled=False).exists(),
        "choices": [(value, label, HELP[value], value == chosen) for value, label in Often.choices]}, status=status)


# No session and no form token is asked: the code is the right to stop, and a mail program that stops for its reader has neither.
@csrf_exempt
@personal_response
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def stop_page(request, value=""):
    state = "ask"
    if request.method == "POST":
        found = CODE.findall(value or request.POST.get("code", "")[:2000])
        state = "stopped" if found and stop(found[-1]) else "unknown"
    response = render(request, "core/waiting_email_stop.html", {"state": state, "value": value, "home": reverse("shell")})
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response
