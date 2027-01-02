from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import (event_choices, event_hours as hours, event_organisation as whole, event_pair,
                  event_planner, event_series, models as m, one_press)
from core.cache import personal_response
from core.coordinator_waiting import _coordinators
from core.education_classes import zones
from src.intevia.services import (_record_names, contribution_authority, discussion, discussion_posts,
                                  education_calendar, event_service, member_navigation as navigation, person_names)
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused


class Plan(forms.Form):
    key = forms.CharField(widget=forms.HiddenInput)
    title = forms.CharField(label="Event name", max_length=90)
    words = forms.CharField(label="A few words about the event", max_length=2000, required=False,
                            widget=forms.Textarea(attrs={"rows": 3}))
    day = forms.DateField(widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    time = forms.TimeField(widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    zone = forms.ChoiceField(label="Time zone", choices=zones)
    minutes = forms.TypedChoiceField(label="Length", coerce=int, choices=[
        (n, f"{n} minutes" if n < 120 else f"{n//60} hours") for n in m.CIRCLE_LENGTHS])
    where = forms.ChoiceField(label="Where", choices=[("online", "Online"), ("place", "In person")])
    call_link = forms.URLField(label="Link to the call",
                               help_text="Use the link your organisation provides.", max_length=1000, required=False,
                               assume_scheme="https", widget=forms.URLInput(attrs={"data-shown-when": "where=online"}))
    place = forms.CharField(label="Place", max_length=500, required=False,
                            widget=forms.TextInput(attrs={"data-shown-when": "where=place"}))

    def leave_out(self, d, *names):
        # The choice before it decides: what stands in a field that the choice hides is not read, and refuses nothing.
        for name in names:
            self._errors.pop(name, None)
            d[name] = self.fields[name].empty_value if hasattr(self.fields[name], "empty_value") else None

    def clean(self):
        d = super().clean()
        if d.get("time") and "day" in d and "zone" in d:
            try:
                d["starts_at"] = education_calendar.civil(d["day"], d["time"], d["zone"])
                if d["starts_at"].year >= 9999:
                    self.add_error("day", "Choose an earlier day.")
            except CourseRefused:
                self.add_error("time", "Choose a time that occurs once in this time zone.")
        d["online"] = d.get("where") == "online"
        if "where" in d:
            self.leave_out(d, "place" if d["online"] else "call_link")
        if d["online"]:
            if "call_link" not in self._errors and not d["call_link"].startswith("https://"):
                self.add_error("call_link", "Give an https:// link.")
        elif "where" in d and "place" not in self._errors and not d["place"]:
            self.add_error("place", "Give a place.")
        return d


class Schedule(Plan):
    every = forms.ChoiceField(label="Repeats", required=False,
                              choices=[("", "Does not repeat"), *event_series.NAMES.items()])
    ends = forms.ChoiceField(label="Ends", required=False,
                             choices=[("times", "After a number of events"), ("last_on", "On a date")],
                             widget=forms.Select(attrs={"data-shown-when": "every"}))
    times = forms.IntegerField(label="Number of events", required=False, min_value=2, max_value=26,
                               help_text="From 2 to 26.", widget=forms.NumberInput(attrs={"data-shown-when": "every ends=times"}))
    last_on = forms.DateField(label="Last day", required=False, widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date", "data-shown-when": "every ends=last_on"}))

    def clean(self):
        d = super().clean()
        if "every" in d and not d["every"]:
            self.leave_out(d, "times", "last_on")
        elif d.get("ends"):
            self.leave_out(d, "last_on" if d["ends"] == "times" else "times")
            if d["ends"] not in self._errors and not d.get(d["ends"]):
                self.add_error(d["ends"], "Give the number of events." if d["ends"] == "times" else "Give the last day.")
        if d.get("every") and "starts_at" in d and not self.errors:
            d["dates"] = event_series.schedule(d["day"], d["time"], d["zone"], d["every"], d["times"], d["last_on"])
        return d


class Change(Plan):
    reason = forms.CharField(label="Why is this changing?", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))


class Cancel(forms.Form):
    key = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(label="Why is the event cancelled?", max_length=500,
                             widget=forms.Textarea(attrs={"rows": 3}))


def members(at, *, circle=None, person=None):
    # The discussion's member audience requires a continuing place, not just a visible Circle.
    return discussion._rows("""
        SELECT DISTINCT m.identity_id AS person, p.circle_id AS circle
        FROM public.core_circleparticipation p
        JOIN public.core_organismmembership m ON m.id=p.membership_id
        JOIN public.core_circle c ON c.id=p.circle_id AND c.parent_organism_id=m.living_organism_id
        WHERE c.kind <> 'GOVERNANCE'
          AND (%(circle)s::bigint IS NULL OR p.circle_id=%(circle)s)
          AND (%(person)s::bigint IS NULL OR m.identity_id=%(person)s)
          AND public.disc_audience(c.parent_organism_id,c.id,m.identity_id,'MEMBERS',%(at)s)
        """, dict(at=at, circle=circle, person=person))


def scope(request, org, circle):
    actor, owner, at, state = navigation._admitted_scope(request.user, org)
    if circle is None:
        return whole.admit(actor, owner, at)
    group = m.Circle.objects.filter(parent_organism_id=owner, circle_uuid=circle).first()
    if not group or group.pk not in navigation.visible_circles(owner, actor.pk, at, state):
        raise navigation.NavigationUnavailable()
    people = {r["person"] for r in members(at, circle=group.pk)}
    if actor.pk not in people:
        raise navigation.NavigationUnavailable()
    manage = state == "ACTIVE" and actor.pk in _coordinators(group.pk, at)
    return actor, group, at, people, manage


def url(item):
    if item.circle_id is None:
        return reverse("organisation_event", args=[item.living_organism.organism_id, item.event_uuid])
    return reverse("circle_event", args=[item.living_organism.organism_id, item.circle.circle_uuid, item.event_uuid])


def when(item, pair):
    if not item.starts_at:
        return f"Answer by {item.answer_by.day} {item.answer_by:%B %Y} ({item.zone})"
    return hours.display(item.starts_at, item.minutes, item.living_organism_id, pair)


def panel(request, org, circle):
    try:
        with transaction.atomic():
            actor, group, at, people, manage = scope(request, org, circle)
            cancelled = m.CircleEventChange.objects.filter(event_id=OuterRef("pk"), kind="cancelled")
            items = m.CircleEvent.objects.filter(circle_id=group.pk, living_organism_id=group.parent_organism_id).annotate(
                cancelled=Exists(cancelled))
            pair = hours.clocks(actor, [group.parent_organism_id])
            rows = [dict(title=i.title, stamp=when(i, pair), uid=i.event_uuid, cancelled=i.cancelled)
                    for i in items.order_by("starts_at", "pk")]
            return dict(rows=rows, manage=manage)
    except navigation.NavigationUnavailable:
        return None


class Planning(contribution_authority.ContributionAuthority):
    def __init__(self, actor, group, name):
        self.actor, self.group, self.name = actor, group, name

    def evaluate(self, *, identity, action, target, timestamp):
        named = target if isinstance(target, str) else target.event_id
        if (identity.pk != self.actor.credential_id or named != self.name
                or action not in ("create_event", "publish_event", "activate_event")
                or not (self.actor.pk in _coordinators(self.group.pk, timestamp) if self.group.pk else
                        whole.coordinator(self.group.parent_organism_id, self.actor.pk, timestamp))):
            raise contribution_authority.NotAuthorised("Check the Circle office.")
        return self.actor, self.name


FIELDS = ("title", "words", "starts_at", "minutes", "zone", "online", "call_link", "place")


def make(actor, group, at, uid, data):
    name = "circle-event:" + uid
    writer = event_service.EventService(authority=Planning(actor, group, name))
    root = writer.create_event(identity=actor.credential, event_id=name, title="Circle event", evidence_reference=name)
    for action in ("publish_event", "activate_event"):
        writer.transition_event(identity=actor.credential, event_id=name, command=action)
    item = m.CircleEvent.objects.create(event=root, event_uuid=uid, circle_id=group.pk, made_by=actor,
                                        living_organism_id=group.parent_organism_id, **data)
    if not group.pk or item.held_with_id:
        if item.held_with_id:
            item.thread_uuid = item.held_with.thread_uuid
            item.save(update_fields=["thread_uuid"])
        item.changes.create(by=actor, kind="made", at=at)
        return item
    args = dict(credential=actor.credential, organism_uuid=group.parent_organism.organism_id,
                circle_uuid=group.circle_uuid)
    categories = discussion.board_categories(**args)["categories"]
    category = next((c for c in categories if c["functional_code"] == "DISCUSSION"), None)
    if not category:
        raise discussion.DiscussionUnavailable()
    item.thread_uuid = uuid4()
    discussion_posts.start_topic(**args, category_uuid=category["category_uuid"], thread_uuid=item.thread_uuid,
                                 post_uuid=uuid4(), request_uuid=uuid4(), title=item.title,
                                 markdown=f"Talk about the event here. [Open the event]({url(item)})")
    item.save(update_fields=["thread_uuid"])
    item.changes.create(by=actor, kind="made", at=at)
    return item


def tell(step, recipients):
    with connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at)
            SELECT who,%s,%s,%s FROM unnest(%s::bigint[]) AS who
            WHERE NOT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=who)
            ON CONFLICT (recipient_id,kind,record_id) DO NOTHING
        """, ["event_"+step.kind, step.pk, step.at, list(recipients)])


def cancellation_counts(item, people, at):
    def count(items):
        ids = list(items.values_list("pk", flat=True))
        members = m.CircleEventReply.objects.filter(event_id__in=ids, coming=True, person_id__in=people)
        return dict(members=members.values("person_id").distinct().count(),
                    guests=m.EventGuest.objects.filter(event_id__in=ids).count())

    items = m.CircleEvent.objects.filter(pk=item.pk)
    result = {"one": count(items)}
    if item.series_id:
        rest = m.CircleEvent.objects.filter(
            series_id=item.series_id, circle_id=item.circle_id, living_organism_id=item.living_organism_id,
            number__gte=item.number, starts_at__gt=at).exclude(changes__kind="cancelled")
        result["remaining"] = count(rest)
    return result


def revise(request, context, item, actor, people, key, cancel):
    initial = {k: getattr(item, k) for k in FIELDS}
    local = item.starts_at.astimezone(ZoneInfo(item.zone))
    initial.update(day=local.date(), time=local.time(), key=key, where="online" if item.online else "place")
    post = request.method == "POST"
    form = (Cancel if cancel else Change)(request.POST if post else None, initial=initial)
    if post and form.is_valid():
        data = form.cleaned_data
        at = database_now()
        if item.starts_at <= at:
            return unavailable(request)
        if not cancel and data["starts_at"] <= at:
            form.add_error("day", "Choose a time in the future.")
        elif not cancel and all(getattr(item, k) == data[k] for k in FIELDS):
            form.add_error(None, "Change a detail before saving.")
        else:
            targets = [item]
            if item.series_id and request.POST.get("span") == "remaining":
                targets = event_series.remaining(item, at)
            old_day = local.date()
            updates = []
            for target in targets:
                new = {k: data[k] for k in FIELDS} if not cancel else {}
                if not cancel and target.pk != item.pk:
                    diff = target.starts_at.astimezone(ZoneInfo(target.zone)).date() - old_day
                    try:
                        new["starts_at"] = education_calendar.civil(data["day"] + diff, data["time"], data["zone"])
                        if new["starts_at"] <= at or new["starts_at"].year >= 9999:
                            raise ValueError()
                    except (CourseRefused, OverflowError, ValueError):
                        form.add_error("time", "Choose a time that works on every remaining day.")
                        break
                updates.append((target, new))
            else:
                from core import guest_delivery
                from core import cancelled_event_email
                cancelled_steps = []
                for target, new in updates:
                    before = {k: getattr(target, k) for k in FIELDS}
                    before["starts_at"] = target.starts_at.isoformat()
                    recipients = people
                    if cancel:
                        recipients = people.intersection(target.replies.filter(coming=True).values_list("person_id", flat=True))
                    else:
                        for field in FIELDS:
                            setattr(target, field, new[field])
                        target.save(update_fields=FIELDS)
                    step = target.changes.create(by=actor, kind="cancelled" if cancel else "changed", reason=data["reason"],
                                                 at=at, before=before)
                    tell(step, recipients)
                    guest_delivery.changed(step)
                    if cancel:
                        cancelled_steps.append((step, recipients))
                if cancel:
                    cancelled_event_email.enqueue(cancelled_steps, remaining=bool(item.series_id and request.POST.get("span") == "remaining"))
                return redirect(url(item))
    if cancel:
        from core import cancelled_event_email
        context = dict(context, cancellation_counts=cancellation_counts(item, people, database_now()),
                       cancellation_email_on=cancelled_event_email.on())
    return render(request, "core/circle_event_form.html",
                  dict(context, form=form, back=url(item), editing=True, cancelling=cancel, item=item,
                       heading="Cancel the event" if cancel else "Change the event"), status=400 if post else 200)


def path_rows(steps, names, owner, pair):
    lines = []
    for step in steps:
        sentences = []
        if step.before:
            old = step.before
            previous = hours.display(datetime.fromisoformat(old["starts_at"]), old["minutes"], owner, pair)
            sentences.append(f'Before the change: {old["title"]}, {previous} · {old["place"] or "Online"}.')
        if step.reason:
            sentences.append("Reason: " + step.reason)
        lines.append(dict(at=step.at, strong=f"{names[step.by_id]} {step.kind} the event", sentences=sentences))
    return lines


def unavailable(request):
    return render(request, "core/organisation_unavailable.html", status=404)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def page(request, org, circle=None, event=None, action="view"):
    try:
        # Members answer at the same moment. The event's row orders their answers, and refuses nobody.
        if request.method == "POST" and not (event and action == "view"):
            with one_press.hold(f"circle-event:{circle or org}"):
                return admitted(request, org, circle, event, action)
        return admitted(request, org, circle, event, action)
    except signing.BadSignature:
        # The event changed after the person opened it. Show it as it is now: nothing was recorded.
        return redirect(request.path) if event and action == "view" else unavailable(request)
    except (discussion.DiscussionRefused, navigation.NavigationUnavailable, contribution_authority.NotAuthorised):
        return unavailable(request)
    except one_press.Taken:
        return render(request, "core/organisation_unavailable.html", status=409)


@transaction.atomic
def admitted(request, org, circle, event, action):
    actor, group, at, people, manage = scope(request, org, circle)
    post = request.method == "POST"
    owner = group.parent_organism_id
    pair = hours.clocks(actor, [owner])
    back = reverse("circle_page", args=[org, circle]) if circle else reverse("organisation_home", args=[org])
    context = dict(back=back, manage=manage, total=len(people), library_org=org,
                   organisation_name=_record_names.full_name_and_short_label(owner_id=owner, cut=at)[1],
                   whole=not circle,
                   group_name=_record_names.full_name_and_short_label(owner_id=owner, cut=at, circle=group if circle else None)[0])
    item = None
    if event:
        found = m.CircleEvent.objects.filter(circle_id=group.pk, living_organism_id=owner)
        if post:
            # Both events of a pair, always in one order, so that two answers never wait for each other.
            list(found.filter(Q(event_uuid=event) | Q(held_with__event_uuid=event)).order_by("pk")
                 .select_for_update(of=("self",)))
        item = found.filter(event_uuid=event).first()
        if not item:
            return unavailable(request)
    steps = list(item.changes.order_by("-id")) if item else []
    version = steps[0].pk if steps else None
    cancelled = next((s for s in steps if s.kind == "cancelled"), None)
    if item and not item.starts_at and action != "view":
        return unavailable(request)
    changeable = item and item.starts_at and not cancelled and item.starts_at > at
    salt = f"circle-events:{org}:{actor.pk}:{circle}:{event}:{version}:{action}"
    uid = signing.loads(request.POST.get("key", ""), salt=salt, max_age=86400) if post else str(uuid4())
    key = signing.dumps(uid, salt=salt)
    if not item:
        if not manage:
            return unavailable(request)
        data = request.POST.copy() if post else None
        checking = post and any(k in data for k in ("find", "pick", "ask", "offer", "pair", "confirm_pair"))
        if post and ("use" in data or "revise" in data):
            initial = {k: data.get(k, "") for k in Schedule.base_fields}
            initial.update(time=data.get("use", ""), key=key)
            return render(request, "core/circle_event_form.html", dict(context, form=Schedule(initial=initial)))
        form = Schedule(data, initial=dict(key=key, zone=pair[0], minutes=60))
        if checking:
            form.fields["time"].required = False
            if form.is_valid() and 2 <= form.cleaned_data["day"].year <= 9998:
                if "pair" in data or "confirm_pair" in data:
                    existing = m.CircleEvent.objects.filter(event_uuid=uid, living_organism_id=owner, circle_id=group.pk,
                                                           made_by=actor).first()
                    if existing:
                        return redirect(url(existing))
                    return event_pair.hold(request, context, form, actor, group, at, people, uid)
                if "ask" in data or "offer" in data:
                    existing = m.CircleEvent.objects.filter(event_uuid=uid, circle_id=group.pk, made_by=actor).first()
                    if existing:
                        return redirect(url(existing))
                    if not form.cleaned_data.get("every"):
                        return event_choices.offer(request, context, form, at, people, group, actor, uid)
                    form.add_error("every", "Offer times for a single event.")
                else:
                    return event_planner.choose(request, context, form, people, at)
            if not form.errors:
                form.add_error("day", "Choose another day.")
        elif post and form.is_valid():
            data = {k: form.cleaned_data[k] for k in FIELDS}
            existing = m.CircleEvent.objects.filter(event_uuid=uid, circle_id=group.pk, made_by=actor).first()
            if existing:
                return redirect(url(existing))
            if data["starts_at"] <= database_now():
                form.add_error("day", "Choose a time in the future.")
            else:
                if form.cleaned_data.get("every"):
                    return redirect(url(event_series.create(actor, group, at, uid, form)))
                return redirect(url(make(actor, group, at, uid, data)))
        return render(request, "core/circle_event_form.html", dict(context, form=form), status=400 if post else 200)
    if circle is None and action == "view" and not post:
        from core.object_discussion import section
        context["talk"] = section(request, org, None, "event", item.event_uuid)
    if not item.starts_at:
        return event_choices.choose(request, item, key, actor, people, at, pair, context)
    if action != "view":
        if not manage or not changeable:
            return unavailable(request)
        return revise(request, context, item, actor, people, key, action == "cancel")
    if post and cancelled:
        return unavailable(request)
    if post:
        answer = request.POST.get("answer")
        now = database_now()
        if answer not in ("yes", "no") or item.starts_at <= now:
            return unavailable(request)
        if item.held_with_id and answer == "yes" and not event_pair.release(item, actor, now):
            return unavailable(request)
        targets = [item]
        if item.series_id and request.POST.get("span") == "remaining":
            targets = event_series.remaining(item, now)
        for target in targets:
            target.replies.update_or_create(person=actor, defaults=dict(coming=answer == "yes", at=now))
        return redirect(url(item))
    replies = dict(item.replies.filter(person_id__in=people).values_list("person_id", "coming"))
    names = person_names.shown_names([item.made_by_id, *replies, *(s.by_id for s in steps)])
    moved = any(s.kind == "changed" for s in steps)
    if item.host_id:
        context["host"] = person_names.shown_name(item.host_id)
    if item.held_with_id:
        sibling = event_pair.other(item)
        if sibling:
            context.update(other_url=url(sibling), other_time=when(sibling, pair))
    from core import cancelled_event_email
    return render(request, "core/circle_event.html", dict(
        context, item=item, key=key, stamp=when(item, pair), shift=event_series.shift(item, pair[0]),
        cancellation_email_on=cancelled_event_email.on(),
        cancellation_has_guests=bool(cancelled and m.EventGuest.objects.filter(event=item).exists()),
        repeat=event_series.label(item, moved) if item.series_id else None,
        weekday=None if moved else item.starts_at.astimezone(ZoneInfo(item.zone)).strftime("%A"), planner=names[item.made_by_id], open=changeable,
        path=path_rows(steps, names, owner, pair), cancelled=cancelled, circle=group.circle_uuid,
        coming=sorted(names[p] for p in replies if replies[p]), answer=replies.get(actor.pk),
        declined=sorted(names[p] for p in replies if not replies[p]) if manage else []))


def visible_events(person, at):
    circles = {r["circle"] for r in members(at, person=person.pk)}
    cancelled = m.CircleEventChange.objects.filter(event_id=OuterRef("pk"), kind="cancelled")
    replied = m.CircleEventReply.objects.filter(event_id=OuterRef("pk"), person=person)
    from core.demonstration import private_ids
    return m.CircleEvent.objects.exclude(living_organism_id__in=private_ids()).filter(
        Q(circle_id__in=circles, living_organism_id=F("circle__parent_organism_id")) |
        Q(circle_id=None, living_organism_id__in=[r["owner"] for r in whole.audience(at, person=person.pk)])
    ).select_related("living_organism", "circle", "series").annotate(
        cancelled=Exists(cancelled), answered=Exists(replied)).order_by("starts_at", "pk")


def waiting(person, at):
    alerts = discussion._rows("""
        SELECT n.id, s.event_id, s.kind, s.reason
        FROM public.core_homenotice n
        JOIN public.core_circleeventchange s ON s.id=n.record_id AND n.kind='event_'||s.kind
        WHERE n.recipient_id=%s AND n.opened_at IS NULL AND n.kind IN ('event_changed','event_cancelled','event_settled')
        ORDER BY n.happened_at DESC,n.id DESC
    """, [person.pk])
    from core import event_guests
    ids = [a["event_id"] for a in alerts]
    ids.extend(m.EventGuest.objects.filter(inviter=person, unread=True).values_list("event_id", flat=True))
    items = {i.pk: i for i in visible_events(person, at).filter(
        Q(pk__in=ids) | Q(starts_at__gt=at, answered=False, cancelled=False) | Q(starts_at=None))}
    names = _record_names.organisation_labels(owner_ids={i.living_organism_id for i in items.values()}, cut=at)
    labels = dict(m.CircleBirthDescription.objects.filter(
        circle_id__in={i.circle_id for i in items.values()}, effective_at__lte=at, recorded_at__lte=at
    ).values_list("circle_id", "name"))

    pair = hours.clocks(person, names)
    def line(item, title, notice=None, reason=None):
        label = "Whole organisation" if not item.circle_id else labels.get(item.circle_id) or _record_names._CIRCLE_NAMES.get(item.circle.kind, ("Circle",))[0]
        return dict(title=title, url=url(item), notice=notice, reason=reason, stamp=when(item, pair),
                    shift=event_series.shift(item, pair[0]),
                    organisation=names[item.living_organism_id][0], group=label)

    rows = []
    paired = {i.held_with_id for i in items.values() if i.held_with_id}
    chosen = set(m.CircleEventReply.objects.filter(
        event_id__in=paired, person=person, coming=True
    ).exclude(event__changes__kind="cancelled").values_list("event_id", flat=True))
    for item in items.values():
        if item.answered or item.cancelled or not item.starts_at or item.starts_at <= at:
            continue
        if item.held_with_id in chosen:
            continue
        question = "will you come?"
        if item.host_id == person.pk:
            question = "you are the host. Will you come?"
        rows.append(line(item, f"{item.title}: {question}"))
    for item in items.values():
        if item.starts_at or item.cancelled or not item.options.filter(starts_at__gt=at).exists():
            continue
        answers = set(item.choices.values_list("person_id", flat=True))
        late = event_choices.closed(item, at)
        if not late and person.pk not in answers:
            rows.append(line(item, f"{item.title}: which times suit you?"))
        else:
            manages = (person.pk in _coordinators(item.circle_id, at) if item.circle_id else
                       whole.coordinator(item.living_organism_id, person.pk, at))
            if manages:
                invited = members(at, circle=item.circle_id) if item.circle_id else whole.audience(at, owner=item.living_organism_id)
                if late or {r["person"] for r in invited} <= answers:
                    rows.append(line(item, "Choose the time for " + item.title))
    rows.extend(event_guests.waiting(person, at, items))
    for alert in alerts:
        item = items.get(alert["event_id"])
        if item:
            if alert["kind"] == "settled":
                coming = item.replies.filter(person=person, coming=True).exists()
                note = "You are down as coming" if coming else "The time is settled"
                rows.append(line(item, f"{item.title} · {note}", alert["id"]))
                continue
            if alert["kind"] == "changed" and item.cancelled:
                continue
            verb = "was cancelled" if alert["kind"] == "cancelled" else "has changed"
            rows.append(line(item, f"{item.title} {verb}", alert["id"], alert["reason"]))
    return rows


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
@transaction.atomic
def open_news(request, notice):
    person = getattr(request, "intevia_identity", None)
    if not person or person.credential_id != request.user.pk or notice >= 2**63:
        return unavailable(request)
    row = next((r for r in waiting(person, database_now()) if r.get("notice") == notice), None)
    if not row:
        return unavailable(request)
    with connection.cursor() as cursor:
        cursor.execute("""UPDATE public.core_homenotice SET opened_at=public.intevia_clock_statement()
                          WHERE id=%s AND recipient_id=%s AND opened_at IS NULL""", [notice, person.pk])
    return redirect(row["url"])
