import hashlib
import secrets
from datetime import timedelta
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from core import circle_events as events, event_calendar, event_hours, models as m
from core.cache import personal_response
from core import guest_account, guest_delivery
from src.intevia.services import _record_names, member_navigation, person_names
from src.intevia.services.clock import database_now


def private(view):
    @personal_response
    @wraps(view)
    def call(*args, **kwargs):
        response = view(*args, **kwargs)
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        return response
    return call


def code(purpose, value):
    return salted_hmac("event-guest."+purpose, value, algorithm="sha256").hexdigest()


def token(guest):
    return code("link", f"{guest.event_id}:{guest.seed}")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def link(guest):
    value = token(guest)
    if secrets.compare_digest(digest(value), guest.digest):
        return reverse("guest_page")+"#"+value
    return ""


def expired(item, now):
    return now >= item.starts_at + timedelta(minutes=item.minutes, days=30)


def names(item, inviter, now):
    args = dict(owner_id=item.living_organism_id, cut=now)
    return dict(organisation=_record_names.full_name_and_short_label(**args)[0],
                group=_record_names.full_name_and_short_label(**args, circle=item.circle)[0],
                sender=person_names.shown_names([inviter])[inviter])


class Invitation(forms.Form):
    name = forms.CharField(label="Their name", max_length=90)
    email = forms.EmailField(label="Their email address, if you want INTEVIA to send it", required=False,
                             help_text="Leave it empty to send the link yourself.")
    words = forms.CharField(label="A few words from you", max_length=600, required=False,
                            widget=forms.Textarea(attrs={"rows": 3}))


@private
@sensitive_post_parameters()
@login_required(login_url="login")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def manage(request, org, circle, event):
    try:
        actor, group, at, _, allowed = events.scope(request, org, circle)
    except member_navigation.NavigationUnavailable:
        return events.unavailable(request)
    if not allowed:
        return events.unavailable(request)
    item = m.CircleEvent.objects.select_for_update().filter(circle=group, event_uuid=event,
                                                           living_organism_id=group.parent_organism_id).first()
    now = database_now()
    if not item or not item.starts_at:
        return events.unavailable(request)
    if expired(item, now):
        guest_delivery.sweep(item.pk)
        return events.unavailable(request)
    latest = item.changes.order_by("-id").first()
    opened = now < item.starts_at and latest.kind != "cancelled"
    post = request.method == "POST"
    action = request.POST.get("action")
    if post and action in ("withdraw", "seen"):
        number = request.POST.get("guest", "")
        if not number.isascii() or not number.isdecimal() or len(number) > 18:
            return events.unavailable(request)
        row = item.guests.filter(pk=number)
        if action == "withdraw":
            guest_delivery.forget(row)
        else:
            answer = row.filter(inviter=actor, unread=True).first()
            if answer and answer.answered.isoformat() == request.POST.get("answered"):
                row.update(unread=False)
        return redirect(request.path)
    form = Invitation(request.POST if post else None, label_suffix="")
    context = dict(form=form, item=item, back=events.url(item), opened=opened, **names(item, actor.pk, at))
    if post and action != "edit" and form.is_valid():
        data = form.cleaned_data
        count = m.GuestCount.objects.filter(event=item).values_list("invited", flat=True).first() or 0
        salt = f"guest-preview:{actor.pk}:{item.pk}:{latest.pk}:{count}"
        if not opened:
            return events.unavailable(request)
        if item.guests.count() >= 10:
            form.add_error(None, "You can invite up to ten guests to this event.")
        elif action == "preview":
            context.update(preview=data, preview_time=event_hours.period(item.starts_at, item.minutes, item.zone),
                           proof=signing.dumps([data, secrets.token_hex(32)], salt=salt))
        elif action == "invite":
            guest_delivery.sweep()
            try:
                previous, seed = signing.loads(request.POST.get("proof", ""), salt=salt, max_age=1800)
            except signing.BadSignature:
                previous = None
            if previous != data:
                form.add_error(None, "Please preview the invitation again.")
            elif item.guests.filter(seed=seed).exists():
                return redirect(request.path)
            else:
                guest = m.EventGuest(event=item, inviter=actor, invited=now, seed=seed, **data)
                guest.digest = digest(token(guest))
                if guest.email:
                    if guest_delivery.send(guest, now):
                        messages.success(request, "The invitation is ready to send by email.")
                    else:
                        guest.email = ""
                        messages.warning(request, guest_delivery.UNSENT)
                else:
                    messages.success(request, "The invitation is ready to copy.")
                guest.save()
                m.GuestCount.objects.update_or_create(event=item, defaults={"invited": count+1})
                return redirect(request.path)
    cards = []
    for row in item.guests.order_by("pk"):
        path = link(row)
        cards.append(dict(row=row, first=row.name.split()[0], url=request.build_absolute_uri(path) if path else ""))
    return render(request, "core/guest_manage.html", dict(context, cards=cards),
                  status=400 if post and action != "edit" and form.errors else 200)


def unavailable(request):
    return render(request, "core/guest_page.html", {}, status=404)


@private
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def page(request, calendar=False, mine=None):
    if mine is not None:
        person = getattr(request, "intevia_identity", None)
        if not person or person.credential_id != request.user.pk or mine >= 2**63:
            return unavailable(request)
        held = m.EventGuest.objects.filter(pk=mine, holder=person).first()
        if not held:
            return unavailable(request)
        value = token(held)
    elif request.method != "POST":
        if calendar:
            return unavailable(request)
        return render(request, "core/guest_page.html", dict(landing=True))
    else:
        value = request.POST.get("key", "").rsplit("#", 1)[-1].strip()
    if len(value) != 64:
        return unavailable(request)
    rows = m.EventGuest.objects.filter(digest=digest(value))
    event_id = rows.values_list("event_id", flat=True).first()
    if not event_id:
        return unavailable(request)
    post = request.method == "POST"
    items = m.CircleEvent.objects
    if post:
        items = items.select_for_update()
        rows = rows.select_for_update()
    item = items.get(pk=event_id)
    guest = rows.filter(event=item).first()
    now = database_now()
    if expired(item, now):
        guest_delivery.sweep(item.pk)
        return unavailable(request)
    if not guest or (mine is not None and guest.holder_id != person.pk) or not secrets.compare_digest(token(guest).encode(), value.encode()):
        return unavailable(request)
    latest = item.changes.order_by("-id").first()
    cancelled = latest.kind == "cancelled"
    opened = not cancelled and now < item.starts_at
    if calendar:
        if cancelled or not post:
            return unavailable(request)
        return event_calendar.calendar_file(item, now)
    declined_mail = False
    if "stop" in request.POST:
        guest_delivery.refuse(guest)
        declined_mail = True
    elif "join" in request.POST:
        if not guest_account.available(request, guest):
            return unavailable(request)
        return guest_account.start(request, guest)
    elif mine and "update" in request.POST:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE public.core_homenotice SET opened_at=%s
                WHERE kind='guest_update' AND recipient_id=%s AND record_id=%s AND id::text=%s AND opened_at IS NULL""",
                           [now, person.pk, mine, request.POST["update"]])
    elif "answer" in request.POST:
        answer = request.POST.get("answer")
        if answer not in ("yes", "no"):
            return unavailable(request)
        coming = answer == "yes"
        # Changed, cancelled or started since the guest opened it: nothing is recorded, and the page shows it as it is now.
        if opened and request.POST.get("version") == str(latest.pk) and guest.coming != coming:
            guest.coming, guest.answered, guest.unread = coming, now, True
            guest.save(update_fields=["coming", "answered", "unread"])
    local = m.OrganisationClock.objects.filter(living_organism_id=item.living_organism_id).first()
    zone = local.zone if local else item.zone
    return render(request, "core/guest_page.html", dict(
        guest=guest, first=guest.name.split()[0], item=item, latest=latest, cancelled=cancelled,
        opened=opened, utc=event_hours.period(item.starts_at, item.minutes, "UTC"),
        local=event_hours.period(item.starts_at, item.minutes, zone), zone=zone,
        key=value, declined_mail=declined_mail, promise=guest_delivery.PROMISE,
        joining=guest_account.available(request, guest), **names(item, guest.inviter_id, now)))


def waiting(person, at, events_by_id):
    rows = guest_account.rows(person, at)
    from core.coordinator_waiting import _coordinators_many
    answers = list(m.EventGuest.objects.filter(inviter=person, unread=True, event_id__in=events_by_id))
    offices = _coordinators_many({events_by_id[g.event_id].circle_id for g in answers}, at)
    for guest in answers:
        item = events_by_id[guest.event_id]
        if expired(item, at) or person.pk not in offices[item.circle_id]:
            continue
        result = "is coming" if guest.coming else "is not coming"
        rows.append(dict(title=f"{guest.name} {result} to {item.title}", guest=guest,
                         url=reverse("guest_manage", args=[item.living_organism.organism_id,
                                                          item.circle.circle_uuid, item.event_uuid])))
    return rows
