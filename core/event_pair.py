from datetime import time, timedelta
from uuid import UUID, uuid5

from django.shortcuts import redirect, render

from core import models as m
from src.intevia.services import education_calendar, person_names
from src.intevia.services.education_circle_authority import CourseRefused


def hold(request, ctx, form, actor, group, at, people, uid):
    from core import circle_events as events
    data = form.cleaned_data
    pair = request.POST.get("confirm_pair", request.POST.get("pair", "")).split(",")
    if len(pair) != 2 or any(len(t) != 5 for t in pair):
        return events.unavailable(request)
    try:
        dates = [education_calendar.civil(data["day"], time.fromisoformat(t), data["zone"]) for t in pair]
    except (ValueError, CourseRefused, OverflowError):
        return events.unavailable(request)
    if abs(dates[1] - dates[0]) < timedelta(minutes=data["minutes"]) or min(dates) <= at or data.get("every"):
        return events.unavailable(request)
    if "confirm_pair" not in request.POST:
        names = sorted(person_names.shown_names(people).items(), key=lambda item: item[1].casefold())
        carry = [(k, request.POST.get(k, "")) for k in form.fields if k != "time"]
        return render(request, "core/event_hold.html", dict(ctx, title=data["title"], day=data["day"],
                      zone=data["zone"], pair=pair, names=names, carry=carry, planner=actor.pk))
    hosts = [request.POST.get(k) for k in ("host1", "host2")]
    if not set(hosts) <= {str(p) for p in people}:
        return events.unavailable(request)
    fields = {k: data[k] for k in events.FIELDS if k != "starts_at"}
    first = events.make(actor, group, at, uid, dict(fields, starts_at=dates[0], host_id=hosts[0]))
    second = events.make(actor, group, at, str(uuid5(UUID(uid), "second")),
                         dict(fields, starts_at=dates[1], host_id=hosts[1], held_with=first))
    first.held_with = second
    first.save(update_fields=["held_with"])
    return redirect(events.url(first))


def other(item):
    return m.CircleEvent.objects.filter(pk=item.held_with_id, held_with_id=item.pk,
        living_organism_id=item.living_organism_id, circle_id=item.circle_id).exclude(changes__kind="cancelled").first()


def release(item, actor, at):
    locked = list(m.CircleEvent.objects.filter(pk__in=[item.pk, item.held_with_id]).order_by("pk").select_for_update())
    if len(locked) != 2:
        return False
    sibling = other(item)
    if sibling:
        yes = sibling.replies.filter(person=actor, coming=True)
        if sibling.starts_at <= at and yes.exists():
            return False
        yes.update(coming=False, at=at)
    return True
