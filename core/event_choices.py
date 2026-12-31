from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.db import transaction
from django.shortcuts import redirect, render

from core import event_hours, event_planner, models as m
from src.intevia.services import education_calendar, person_names
from src.intevia.services.education_circle_authority import CourseRefused

POSITIONS = ("first", "second", "third")


def slot(label):
    return forms.CharField(label=label, widget=forms.TextInput(attrs={"type": "datetime-local"}))


class Offer(forms.Form):
    first = slot("First time")
    second = slot("Second time")
    third = slot("Third time")
    until = forms.DateField(label="Answer by", widget=forms.DateInput(attrs={"type": "date"}))


def offer(request, context, form, at, people, group, actor, uid):
    from core import circle_events as events
    d = form.cleaned_data
    post = "offer" in request.POST
    initial = {}
    if not post:
        best = event_planner.suggestions(d["day"], d["zone"], d["minutes"], people, at)["best"]
        initial = {k: f'{d["day"]}T{row["value"]}' for k, row in zip(POSITIONS, best)}
        initial["until"] = (d["day"] - timedelta(days=1)).isoformat()
    options = Offer(request.POST if post else None, initial=initial)
    if options.is_valid():
        values = options.cleaned_data
        try:
            local = [datetime.strptime(values[k], "%Y-%m-%dT%H:%M") for k in POSITIONS]
            dates = [education_calendar.civil(t.date(), t.time(), d["zone"]) for t in local]
            if len(set(dates)) != 3 or max(dates).year >= 9999:
                raise ValueError
        except (ValueError, OverflowError, CourseRefused):
            options.add_error(None, "Give three different dates and times that each occur once.")
        else:
            if not at.astimezone(ZoneInfo(d["zone"])).date() <= values["until"] < min(local).date():
                options.add_error("until", "Allow at least today for answers and finish before the first event day.")
            else:
                data = {k: d[k] for k in events.FIELDS if k != "starts_at"}
                item = events.make(actor, group, at, uid, dict(data, starts_at=None, answer_by=values["until"]))
                for number, date in enumerate(dates, 1):
                    item.options.create(position=number, starts_at=date)
                return redirect(events.url(item))
    carry = [(k, request.POST.get(k, "")) for k in form.fields if k != "time"]
    return render(request, "core/event_offer.html", dict(context, carry=carry, title=d["title"],
                  zone=d["zone"], form=options), status=400 if post else 200)


def closed(item, at):
    return at.astimezone(ZoneInfo(item.zone)).date() > item.answer_by


def choose(request, item, key, actor, people, at, pair, context):
    from core import circle_events as events
    options = list(item.options.order_by("position"))
    replies = {r.person_id: r for r in item.choices.filter(person_id__in=people)}
    late = closed(item, at)
    settle = context["manage"] and (late or people <= replies.keys())
    own = replies.get(actor.pk)
    if request.method == "POST":
        if "settle" in request.POST:
            picked = next((r for r in options if str(r.position) == request.POST["settle"]), None)
            if not settle or not picked or picked.starts_at <= at:
                return events.unavailable(request)
            item.starts_at = picked.starts_at
            item.save(update_fields=["starts_at"])
            for person, reply in replies.items():
                if str(picked.position) in reply.suits:
                    item.replies.create(person_id=person, at=at, coming=True, from_choice=True)
            step = item.changes.create(kind="settled", by=actor, at=at)
            events.tell(step, people)
        else:
            marks = set(request.POST.getlist("suits"))
            words = request.POST.get("words", "").strip()
            if (late or len(words) > 500 or not marks or
                    (marks != {"none"} and not marks <= {"1", "2", "3"})):
                return events.unavailable(request)
            item.choices.update_or_create(person=actor, defaults={
                "suits": "" if "none" in marks else "".join(sorted(marks)), "words": words, "at": at})
        return redirect(events.url(item))
    row = m.PersonHours.objects.filter(identity=actor).first()
    spans = event_planner.busy([actor.pk], min(o.starts_at for o in options),
                               max(o.starts_at for o in options) + timedelta(minutes=item.minutes))
    names = person_names.shown_names([item.made_by_id, *replies] if context["manage"] else [item.made_by_id])
    for o in options:
        o.stamp = event_hours.display(o.starts_at, item.minutes, item.living_organism_id, pair)
        o.label = event_planner.rating(row, o.starts_at, item.minutes)
        o.clash = event_planner.overlaps(spans[actor.pk], o.starts_at, item.minutes)
        o.selected = own and str(o.position) in own.suits
        o.past = o.starts_at <= at
        if context["manage"]:
            o.voters = [names[k] for k, r in replies.items() if str(o.position) in r.suits]
    notes = [(names[k], r.words, bool(r.suits)) for k, r in replies.items()
             if context["manage"] and (r.words or not r.suits)]
    return render(request, "core/event_choice.html", dict(context, item=item, options=options, key=key,
                  own=own, planner=names[item.made_by_id], notes=notes, late=late, settle=settle, count=len(replies)))
