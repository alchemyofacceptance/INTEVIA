"""The Service pages: the Service tab, a Circle's Service Projects, and one project with its count.

A project due in a Circle is started by the first of these pages that looks for it. The activity's
page is where a person takes an activity, fills its form, completes it or reopens it; every write is
the engine's (core/service_projects.py).
"""
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import object_discussion, models, paging, service_plan, service_projects, service_work, service_work_pages
from core.cache import personal_response
from src.intevia.services import member_navigation as navigation

ActivityStatus = service_projects.ActivityStatus
TAGS = {"NOT_STARTED": "neutral", "IN_PROGRESS": "neutral", "COMPLETE": "ok", "STOPPED": "neutral"}


def _unavailable(request):
    return render(request, "core/organisation_unavailable.html", status=404)


def _starts(request):
    # A page fetched ahead of time, or asked for by HEAD, starts nothing.
    from core.ui_views import is_prefetch
    return request.method == "GET" and not is_prefetch(request)


def _circles(page):
    found = {circle.circle_uuid: circle for circle in models.Circle.objects.filter(
        circle_uuid__in=[row["circle_uuid"] for row in page["circles"]])}
    return [(row, found[row["circle_uuid"]]) for row in page["circles"] if row["circle_uuid"] in found]


def _many(word):
    return word[:-1] + "ies" if word.endswith("y") else word + "s"


def _project_card(org, row, facts):
    single = facts.get("single")
    if single:
        state = facts["state"] if facts["state"] == service_projects.Status.STOPPED else single.status
        held = facts["leader"] if not facts["leader_left"] or state == ActivityStatus.COMPLETE else ""
        return facts | {
            "url": reverse("service_activity", args=[org, row["circle_uuid"], facts["uuid"], single.activity_uuid]),
            "state": state, "tag": TAGS.get(state, "neutral"),
            "status": "Stopped" if state == service_projects.Status.STOPPED else single.get_status_display(),
            "held_by": held,
        }
    done, every = facts["done"], facts["all"]
    word = facts["activity_word"]
    plural = word if every == 1 else _many(word)
    return facts | {
        "url": reverse("service_project", args=[org, row["circle_uuid"], facts["uuid"]]),
        "count": f"{done} of {every} {plural} complete" if every else "No activities yet",
        "led_by": "" if facts["leader_left"] else ", ".join(part for part in (facts["leader"], facts["leader_words"]) if part),
        "tag": TAGS.get(facts["state"], "neutral"),
    }


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def organisation(request, org):
    """The Service tab: every Circle this member can see, with the Service Projects they may open."""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, include_offices=False)
            groups, any_project = [], False
            admitted = _circles(page)
            circles = [circle for _, circle in admitted]
            shown = service_projects.shown_many(circles, request.intevia_identity, start=_starts(request))
            may_start = service_projects.may_start_any(circles, request.intevia_identity)
            for row, circle in admitted:
                found, waiting = shown[circle.pk]
                any_project = any_project or bool(found)
                groups.append({"circle": row, "url": reverse("service_circle", args=[org, row["circle_uuid"]]),
                               "projects": [_project_card(org, row, facts) for facts in found], "waiting": waiting})
    except navigation.NavigationUnavailable:
        return _unavailable(request)
    return render(request, "core/service_org.html", {
        "organisation": page["organisation"], "library_org": org, "groups": groups, "any_project": any_project,
        "activity_url": reverse("service_activity_where", args=[org]) if may_start else "",
        "new_url": reverse("service_new_where", args=[org]) if may_start else "",
        "what_it_is": service_projects.WHAT_IT_IS, "none_yet": service_projects.NONE_YET})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def circle(request, org, circle):
    """A Circle's Service Projects: in progress, then complete."""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found, waiting = service_projects.shown(owner, request.intevia_identity, start=_starts(request))
            may_start = service_projects.may_start(owner, request.intevia_identity)
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    cards = [_project_card(org, row, facts) for facts in found]
    complete = service_projects.Status.COMPLETE
    return render(request, "core/service_circle.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row,
        "open": [card for card in cards if card["state"] not in (complete, service_projects.Status.STOPPED)],
        "stopped": [card for card in cards if card["state"] == service_projects.Status.STOPPED],
        "done": [card for card in cards if card["state"] == complete],
        "activity_url": reverse("service_activity_new", args=[org, circle]) if may_start else "",
        "new_url": reverse("service_new", args=[org, circle]) if may_start else "",
        "waiting": waiting, "what_it_is": service_projects.WHAT_IT_IS, "none_yet": service_projects.NONE_YET})


def _activity_rows(org, circle, project, rows=None):
    rows = list(project.activities.all()) if rows is None else rows
    template = service_projects.template_for(project)
    shown = service_projects.names([row.completed_by_id or row.holder_id for row in rows if row.status == ActivityStatus.COMPLETE])
    holders = service_projects.names([row.holder_id for row in rows if row.status != ActivityStatus.COMPLETE],
                                     organisation=project.living_organism_id)
    result = []
    for row in rows:
        if row.status == ActivityStatus.COMPLETE:
            who, when = shown.get(row.completed_by_id or row.holder_id, ""), row.ended_at
            line = " · ".join(part for part in (who, f"{when.day} {when:%B %Y}" if when else "") if part)
        elif row.holder_id:
            who = holders.get(row.holder_id, "a member")
            line = f"Held by {who}"
        else:
            who = "Nobody yet"
            line = "Nobody holds this yet"
        said = " · ".join(template.found(row)) if row.status == ActivityStatus.COMPLETE else ""
        result.append({"title": row.title, "holder": who or "A member", "found": said, "line": " · ".join(part for part in (line, said) if part),
                       "state": row.get_status_display(), "tag": TAGS.get(row.status, "neutral"),
                       "uuid": row.activity_uuid,
                       "url": reverse("service_activity", args=[org, circle, project.project_uuid, row.activity_uuid])})
    return result


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def project(request, org, circle, project):
    """One Service Project: what it is, how far it has got as a count, who takes part, and its activities."""
    return _project_page(request, org, circle, project)


def _project_page(request, org, circle, project, *, add_error=""):
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False, include_people=True)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found = service_projects.project(owner, project)
            if found is None or not service_projects.visible([found], request.intevia_identity):
                return found is None and service_work_pages.moved(request, org, owner, project) or _unavailable(request)
            facts = _project_card(org, row, service_projects.facts(found))
            from core import objective_work
            reason = objective_work.reason(request, org, found)
            work = service_work_pages.beside(request, org, found)
            if work and work["alone"]:
                return HttpResponseRedirect(service_work_pages.address(found, org))
            activity_models = list(found.activities.all())
            activities = _activity_rows(org, circle, found, activity_models)
            extra = list(service_projects.template_for(found).measures(found))
            closing = service_projects.template_for(found).closing(found, request.intevia_identity)
            can_correct = service_projects.may_correct(found, request.intevia_identity)
            can_add = service_projects.template_for(found).by_hand and found.status != service_projects.Status.STOPPED and (
                service_projects.leads(found, request.intevia_identity)
                or service_projects.may_start(owner, request.intevia_identity))
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    done, every, left = facts["done"], facts["all"], facts["left"]
    # The note is neutral until nothing is left, and only then green (direction 138).
    figures = [{"title": facts["count_title"], "value": str(done), "cap": str(every),
                "tone": "pending" if left else "success", "ring_tone": "answered" if left else "success",
                "note": f"{left} still {facts['left_word']}" if left else "Nothing is left to do",
                "percent": f"{facts['percent']}%", "arc": str(facts["percent"])}] if every else []
    activity_paging = paging.page_list(activities, request.GET, page_key="page", size_key="show", anchor="activities",
                                       label=_many(facts["activity_word"]))
    # Keep chart on exactly the same admitted slice as the list.
    plan, ring = service_plan.make(found, activity_models, activities, activity_paging, can_plan=can_add or can_correct)
    if figures:
        figures[0].update(ring)
    people = page.get("people") or {}
    talk = object_discussion.project(request, org, found)
    tab = "discussion" if not add_error and talk and request.GET.get("tab") == "discussion" else "project"
    project_url = reverse("service_project", args=[org, circle, project])
    return render(request, "core/service_project.html", {
        "talk": talk, "tab": tab, "project_url": project_url,
        "discussion_url": project_url + "?tab=discussion",
        "organisation": page["organisation"], "library_org": org, "circle": row, "project": facts, "work": work, "reason": reason,
        "instructions": [line.strip() for line in facts["instructions"].splitlines() if line.strip()],
        "figures": figures + extra,
        "people": sorted([*people.get("coordinators", []), *people.get("members", [])], key=str.casefold),
        "paging": activity_paging, "plan": plan,
        "plan_input": service_plan.inputs(request.POST if add_error and can_add else {}),
        "add_title": request.POST.get("title", "") if add_error and can_add else "",
        "add_error": add_error if can_add else "",
        "up_url": reverse("service_circle", args=[org, circle]), "closing": closing,
        "send_url": reverse("service_project_send", args=[org, circle, project]),
        "add_url": reverse("service_work_add" if work else "service_project_add", args=[org, circle, project]) if can_add else "",
        "correct_url": reverse("service_project_correct", args=[org, circle, project]) if can_correct else "",
        "add_key": request.POST.get("key", "") if add_error and can_add else uuid4(),
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])),
                   ("Service Projects", reverse("service_circle", args=[org, circle]))]}, status=400 if add_error else 200)


def _plain_form():
    from django import forms
    return forms.Form


def _when(text):
    from datetime import datetime
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _day(when):
    return f"{when.day} {when:%B %Y}" if when else ""


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def activity(request, org, circle, project, activity):
    """One activity: take it or be handed it, fill its form, mark it complete, reopen it."""
    me = request.intevia_identity
    refusal, status = "", 200
    try:
        with transaction.atomic():
            if request.method == "POST":
                from core import library_public_service
                from src.intevia.services import library_public
                try:
                    library_public_service.lock_review_homes(request, org, circle, project, activity)
                except library_public.Refused:
                    return _unavailable(request)
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found = service_projects.project(owner, project)
            if found is None or not service_projects.visible([found], me):
                return (service_work_pages.own_words(request) or found is None and service_work_pages.moved(request, org, owner, project)
                        or _unavailable(request))
            one = service_projects.activity(found, activity)
            if one is None:
                return service_work_pages.own_words(request) or _unavailable(request)
            if found.template_key == "library-public":
                from core.library_public_pages import review
                return review(request, one)
            template = service_projects.template_for(found)
            here = reverse("service_activity", args=[org, circle, project, activity])
            up = reverse("service_project", args=[org, circle, project])
            form, recovery = None, ""
            if request.method == "POST":
                # A button inside a template's own form may carry no "do": it saves, and the form reads the rest.
                do = request.POST.get("do", "") or "keep"
                try:
                    if do == "take":
                        service_projects.take(one, me)
                    elif do == "begin":
                        service_projects.begin(one, me)
                    elif do == "back":
                        service_projects.put_back(one, me)
                    elif do == "hand":
                        to = models.Identity.objects.filter(
                            pk=request.POST.get("to") if str(request.POST.get("to", "")).isdigit() else None,
                            pk__in=[person for person, _ in service_projects.people(owner)]).first()
                        if to is None:
                            raise service_projects.Refused("Choose who to hand this to.")
                        service_projects.hand(one, to, me)
                    elif do == "reopen":
                        service_projects.reopen(one, me)
                    elif do in ("keep", "complete"):
                        form, sent = template.form(one, request.POST) or _plain_form()(request.POST), request.POST.get("shown", "")
                        # Saving keeps whatever is there; completing needs the form to be whole.
                        if do == "keep":
                            form.is_valid()
                            service_projects.keep(one, me, template.answers(one, form), shown=sent)
                        elif form.is_valid():
                            service_projects.complete(one, me, template.answers(one, form), shown=sent)
                            return HttpResponseRedirect(service_work_pages.after(found, org, up))
                        elif sent != service_projects.mark(one):
                            raise service_projects.Changed(service_projects.CHANGED)
                        else:
                            raise service_projects.Refused(
                                " ".join(form.non_field_errors()) or "Something is missing. Nothing was marked complete.")
                    else:
                        raise service_projects.Refused("That could not be done. Nothing was changed.")
                    return HttpResponseRedirect(here)
                except service_projects.Refused as said:
                    refusal, status = str(said), 409
                    one = service_projects.activity(found, activity)
                    if found.template_key in (service_work.DECISION, service_projects.SINGLE) and do in ("keep", "complete"):
                        if form is not None:
                            recovery = service_work_pages.recovery_words(form["did"].data)
                    if isinstance(said, service_projects.Changed):
                        form = None  # The latest work is shown, not the old page's.
            stopped = found.status == service_projects.Status.STOPPED
            extra = service_work_pages.beside(request, org, found, one)
            free = one.holder_id is None or bool(extra and extra["lapsed"])
            held = one.holder_id == me.pk and one.status == ActivityStatus.IN_PROGRESS and not stopped
            mine = held and template.may_work(one, me)
            open_ = one.status != ActivityStatus.COMPLETE
            # A page drawn again with what was typed keeps the mark it came with. Any other shows the work as it is now.
            work = request.POST.get("shown", "") if form is not None else service_projects.mark(one)
            if mine and form is None:
                form = template.form(one)
            shown = service_projects.names(
                [one.holder_id, one.completed_by_id, *(past.get("completed_by") for past in one.earlier)])
            zone = service_plan.zone_for(found)  # One finish has one day on this page, and it is the day that the plan counts by.
            context = {
                "organisation": page["organisation"], "library_org": org, "circle": row,
                "project": service_projects.facts(found), "activity": one, "action": here, "up_url": up,
                "refusal": refusal, "shown": work, "held": held, "mine": mine,
                "activity_days": service_plan.activity_days(one, zone),
                "work_recovery": recovery,
                "form": form if mine else None,
                "form_template": template.form_template if mine else "",
                "holder": (shown if not open_ else service_projects.names(
                    [one.holder_id], organisation=owner.parent_organism_id)).get(one.holder_id, ""), "state": one.get_status_display(),
                "tag": TAGS.get(one.status, "neutral"),
                "completed_by": shown.get(one.completed_by_id, ""), "completed_on": _day(service_plan.local_day(one.ended_at, zone)),
                "found": template.found(one) if not open_ else (),
                "stopped": stopped,
                "work": extra,
                "can_take": open_ and not stopped and free and template.may_work(one, me),
                "hand_to": [(person, name) for person, name in service_projects.people(owner)
                            if person != one.holder_id] if template.may_hand(found, me) and not stopped and open_ else [],
                "can_reopen": not open_ and not stopped and template.may_reopen(one, me),
                "earlier": [{"by": shown.get(past.get("completed_by"), ""), "on": _day(service_plan.local_day(_when(past.get("completed_at")), zone)),
                             "did": (past.get("answers") or {}).get("did", "") if extra else "",
                             "found": template.found(_Past(one, past))} for past in reversed(one.earlier)],
                "word": template.activity_word, "back": "Back to the project",
                "correct_url": reverse("service_project_correct", args=[org, circle, project])
                if extra and extra["alone"] and service_projects.may_correct(found, me) else "",
                "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                           (row["short_label"], reverse("circle_page", args=[org, circle])),
                           ("Service Projects", reverse("service_circle", args=[org, circle])),
                           (found.name, up)]}
            if extra and extra["alone"] and not extra.get("single"):
                context["talk"] = object_discussion.project(request, org, found)
            if extra and extra["alone"]:
                context["crumbs"].pop()
                context["up_url"], context["back"] = ((extra["decision"]["url"], "Back to the vote") if extra["decision"]
                                                      else (context["crumbs"][-1][1], "Back to Service Projects"))
            if found.template_key == service_projects.SINGLE:
                context["crumbs"][-1] = ("Service", context["up_url"])
                context["back"] = "Back to Service"
                if context["correct_url"]:
                    extra["removable"] = not service_projects.taken(found)
                if stopped:
                    context.update(state="Stopped", held=False)
                    extra.update(given=False, waiting=False, lapsed=False)
            if mine:
                context.update(template.form_context(one, form))
    except (navigation.NavigationUnavailable, IndexError):
        return service_work_pages.own_words(request) or _unavailable(request)
    return render(request, "core/service_activity.html", context, status=status)


class _Past:
    """An activity as it stood at an earlier completion, for a template's `found`."""

    def __init__(self, activity, past):
        self.__dict__.update(activity.__dict__)
        self.project, self.answers = activity.project, past.get("answers") or {}
        self.status = ActivityStatus.COMPLETE


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def send(request, org, circle, project):
    """The leader's press that closes a project some other way than by its last activity, such as sending it to a vote."""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found = service_projects.project(owner, project)
            if found is None or not service_projects.visible([found], request.intevia_identity):
                return _unavailable(request)
            try:
                return HttpResponseRedirect(service_projects.template_for(found).send(
                    found, request.user, request.intevia_identity))
            except service_projects.Refused as refused:
                # Why nothing was sent, said to the person who pressed (directions 182 and 213).
                messages.error(request, _why(found, request.intevia_identity, refused))
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    return HttpResponseRedirect(reverse("service_project", args=[org, circle, project]))


def _why(project, identity, refused):
    """The real reason a project could not be sent: main's own sentence where main refused, or what still stands in the way."""
    from core import discussion_forms
    from src.intevia.services import cq, discussion
    cause = refused.__cause__
    if isinstance(cause, cq.CQRefused):
        return f"{cause} Nothing was recorded."
    if isinstance(cause, discussion.DiscussionRefused) and cause.code in discussion_forms.REASONS:
        return f"{discussion_forms.REASONS[cause.code][1]} Nothing was recorded."
    if cause is not None or getattr(refused, "say", False):
        return str(refused)
    if not service_projects.leads(project, identity):
        return "Only the person who leads this work can send it. Nothing was recorded."
    done, every = service_projects.count(project)
    if done != every:
        word = service_projects.template_for(project).activity_word
        left = every - done
        return f"{left} {word if left == 1 else _many(word)} {'is' if left == 1 else 'are'} still to be done. Nothing was recorded."
    said = service_projects.template_for(project).closing(project, identity) or {}
    return " ".join([*said.get("lines", [])[:1], "Nothing was recorded."]) if not said.get("button") else str(refused)


# "New Service Project" (direction 142, ruling WE2).

def _sentences(text):
    """What a project is for, one sentence to a line, as its page shows it."""
    return "\n".join(part.strip() for part in text.replace("\r", "").replace(". ", ".\n").split("\n") if part.strip())


def _new_form(people, data=None):
    from django import forms

    class NewProject(forms.Form):
        name = forms.CharField(max_length=200, label="Name", help_text="A few words, such as “Move the paper minutes into the Library”.")
        description = forms.CharField(
            label="What it is for", widget=forms.Textarea(attrs={"rows": 4}),
            help_text="Say it in plain words. Each sentence is shown on its own line.")
        leader = forms.ChoiceField(label="Who leads it?", choices=[(str(person), name) for person, name in people],
                                   help_text="The leader hands out the activities and can reopen one.")
        due = forms.DateField(required=False, label="Deadline, if there is one",
                              widget=forms.DateInput(attrs={"type": "date"}), help_text="Leave this empty for no deadline.")
        activities = forms.CharField(
            required=False, label="Its activities", widget=forms.Textarea(attrs={"rows": 5}),
            help_text="One to a line. You can add more afterwards.")
        key = forms.UUIDField(widget=forms.HiddenInput)

        def clean_activities(self):
            try:
                return service_plan.plain_activities(self.cleaned_data["activities"])
            except ValueError as error:
                raise forms.ValidationError(str(error)) from None

    return NewProject(data, initial={"key": uuid4()}, label_suffix="")


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def new(request, org, circle):
    """The form that starts a Service Project in one Circle. A person who may not start one is shown no form."""
    from datetime import datetime, time, timezone
    me = request.intevia_identity
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            if not service_projects.may_start(owner, me):
                return _unavailable(request)
            people = service_projects.people(owner)
            from core import objective_work
            intentions = objective_work.choices(request, org, owner)
            finding = bool(intentions and ("find_objective" in request.POST or "turn" in request.POST))
            adding = request.method == "POST" and request.POST.get("do") == "add_activity"
            rows = service_plan.new_rows(request.POST, add=adding and not finding)
            form = _new_form(people, request.POST if request.method == "POST" and not finding and not adding else None)
            # The old field is accepted for already-open forms, not shown in the new form.
            del form.fields["activities"]
            if finding or adding:
                form.initial.update({key: request.POST.get(key, "") for key in form.fields})
            if request.method != "POST":
                form.fields["leader"].initial = str(me.pk)
            refusal = ""
            if request.method == "POST" and not finding and not adding:
                activities = service_plan.read_rows(rows)
            else:
                activities = None
            if request.method == "POST" and not finding and not adding and form.is_valid() and activities is not None:
                said = form.cleaned_data
                words = _sentences(said["description"])
                try:
                    made = service_projects.start_plain(
                        owner, me, objective=request.POST.get("objective"), key=said["key"], name=said["name"].strip(), description=words,
                        leader=models.Identity.objects.filter(pk=int(said["leader"])).first(),
                        due_at=datetime.combine(said["due"], time(23, 59), tzinfo=timezone.utc) if said["due"] else None,
                        activities=activities)
                    return HttpResponseRedirect(reverse("service_project", args=[org, circle, made.project_uuid]))
                except service_projects.Refused as said_no:
                    refusal = str(said_no)
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    return render(request, "core/service_new.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "form": form, "refusal": refusal, "intentions": intentions, "activity_rows": rows,
        "action": reverse("service_new", args=[org, circle]), "up_url": reverse("service_circle", args=[org, circle]),
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])),
                   ("Service Projects", reverse("service_circle", args=[org, circle]))]},
        status=400 if request.method == "POST" and not finding and not adding else 200)  # A POST that reaches here was not accepted.


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def new_where(request, org, single=False):
    """From the organisation's Service page: which Circle is the new project for? With one Circle, straight to its form."""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, include_offices=False)
            suffix = ""
            available = _circles(page)
            if not single and request.GET.get("objective"):
                from core import objective_work
                from src.intevia.services import library_laws
                try:
                    data = objective_work.read.catalogue(request.user, org)
                except library_laws.LawReadUnavailable:
                    return _unavailable(request)
                key = request.GET["objective"]
                available = [(r, c) for r, c in available if key in objective_work.eligible(data, c)]
                suffix = "?objective=" + key
            mine = [row for row, circle in available if service_projects.may_start(circle, request.intevia_identity)]
    except navigation.NavigationUnavailable:
        return _unavailable(request)
    if not mine:
        return _unavailable(request)
    route = "service_activity_new" if single else "service_new"
    if len(mine) == 1:
        return HttpResponseRedirect(reverse(route, args=[org, mine[0]["circle_uuid"]]) + suffix)
    return render(request, "core/service_new_where.html", {
        "organisation": page["organisation"], "library_org": org, "up_url": reverse("service_org", args=[org]),
        "heading": "New Service Activity" if single else "New Service Project", "circles": [(row, reverse(route, args=[org, row["circle_uuid"]]) + suffix) for row in mine]})


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def add(request, org, circle, project):
    """One more activity for a project a person started."""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found = service_projects.project(owner, project)
            title = request.POST.get("title", "").strip()
            if found is None or not service_projects.visible([found], request.intevia_identity):
                return _unavailable(request)
            if title:
                try:
                    start, finish = service_plan.read_inputs(service_plan.inputs(request.POST))
                    service_projects.add_activity(found, request.intevia_identity, title, key=request.POST.get("key"),
                                                  planned_start=start, planned_finish=finish)
                except ValueError as error:
                    # The project page is redrawn only for somebody allowed to add.
                    if not service_projects.template_for(found).by_hand or found.status == service_projects.Status.STOPPED or not (
                        service_projects.leads(found, request.intevia_identity) or service_projects.may_start(owner, request.intevia_identity)
                    ):
                        return _unavailable(request)
                    return _project_page(request, org, circle, project, add_error=str(error))
                except service_projects.Refused:
                    return _unavailable(request)
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    return HttpResponseRedirect(reverse("service_project", args=[org, circle, project]) + "#activities")


# Correct, remove or stop a project a person started (direction 146, ruling WH1).

def _own(request, org, circle, project):
    """The page's place and the project, for a person who may correct it; otherwise None."""
    page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle, include_offices=False)
    row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
    found = service_projects.project(owner, project)
    if found is None or not service_projects.may_correct(found, request.intevia_identity):
        return None
    return page, row, owner, found


def _project_crumbs(page, row, org, circle, found):
    single = found.template_key == service_projects.SINGLE
    return [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
            (row["short_label"], reverse("circle_page", args=[org, circle])),
            ("Service" if single else "Service Projects", reverse("service_circle", args=[org, circle])),
            (found.name, service_work_pages.address(found, org) if single else reverse("service_project", args=[org, circle, found.project_uuid]))]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def correct(request, org, circle, project):
    """Put right a project's name, what it is for, its leader, its deadline, and any activity nobody has completed."""
    from datetime import datetime, time, timezone
    try:
        with transaction.atomic():
            mine = _own(request, org, circle, project)
            if mine is None:
                return service_work_pages.own_words(request) or _unavailable(request)
            page, row, owner, found = mine
            if found.template_key in (service_work.DECISION, service_projects.SINGLE):
                return service_work_pages.correct(request, org, page, row, owner, found)
            up = reverse("service_project", args=[org, circle, project])
            rows = list(found.activities.exclude(status=ActivityStatus.COMPLETE))
            posted = request.method == "POST"
            people = service_projects.people(owner)
            form = _new_form(people, request.POST if posted else None)
            del form.fields["activities"], form.fields["key"]
            # Where the leader has no place here now, nobody is chosen until the person chooses, and the page says so.
            leader_now = str(found.leader_id or "")
            if leader_now not in {str(person) for person, _ in people}:
                gone = service_projects.names([found.leader_id], organisation=owner.parent_organism_id).get(found.leader_id, "The leader") if leader_now else ""
                form.fields["leader"].choices = [
                    ("", "Choose who leads it"),
                    *form.fields["leader"].choices]
                form.fields["leader"].help_text = (f"{gone} has no place in this Circle now." if gone else "Nobody leads this yet.") \
                    + " Until you choose someone, nobody new leads it."
                form.fields["leader"].required, leader_now = False, ""
            if not posted:
                form.initial.update(name=found.name, description=found.description.replace("\n", " "),
                                    leader=leader_now, due=found.due_at.date() if found.due_at else None)
            titles = {one.pk: (request.POST.get(f"title_{one.pk}", one.title) if posted else one.title) for one in rows}
            plans = {}
            plan_rows = {one.pk: service_plan.inputs(request.POST if posted else {}, f"a{one.pk}_", one) for one in rows}
            refusal = ""
            if posted and form.is_valid():
                try:
                    plans = {pk: service_plan.read_inputs(values) for pk, values in plan_rows.items()}
                except ValueError as error:
                    refusal = str(error)
            if posted and not refusal and form.is_valid():
                said = form.cleaned_data
                try:
                    service_projects.correct(
                        found, request.intevia_identity, name=said["name"].strip(), description=_sentences(said["description"]),
                        # The person the page showed as leading changes nobody. Only another choice does.
                        leader=service_projects.UNCHANGED if said["leader"] == request.POST.get("leader_was", "")
                        else models.Identity.objects.filter(pk=int(said["leader"])).first() if said["leader"] else None,
                        due_at=datetime.combine(said["due"], time(23, 59), tzinfo=timezone.utc) if said["due"] else None,
                        titles=titles, plans=plans)
                    return HttpResponseRedirect(up)
                except service_projects.Refused as said_no:
                    refusal = str(said_no)
            taken = service_projects.taken(found)
    except (navigation.NavigationUnavailable, IndexError):
        return service_work_pages.own_words(request) or _unavailable(request)
    return render(request, "core/service_correct.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "form": form, "refusal": refusal,
        "leader_was": request.POST.get("leader_was", "") if posted else leader_now, "name": found.name, "activities": [(one, titles[one.pk], plan_rows[one.pk]) for one in rows], "taken": taken,
        "action": reverse("service_project_correct", args=[org, circle, project]), "up_url": up,
        "remove_url": reverse("service_project_remove", args=[org, circle, project]),
        "crumbs": _project_crumbs(page, row, org, circle, found)}, status=400 if posted else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def remove(request, org, circle, project):
    """The second asking. A project nobody has worked on is removed; one that has been worked on is stopped, with a reason."""
    try:
        with transaction.atomic():
            mine = _own(request, org, circle, project)
            if mine is None:
                return service_work_pages.own_words(request) or _unavailable(request)
            page, row, owner, found = mine
            taken, refusal, why = service_projects.taken(found), "", request.POST.get("why", "").strip()
            if request.method == "POST":
                try:
                    if taken:
                        service_projects.stop(found, request.intevia_identity, why)
                        if found.template_key == service_projects.SINGLE:
                            return HttpResponseRedirect(service_work_pages.address(found, org))
                        return HttpResponseRedirect(reverse("service_project", args=[org, circle, project]))
                    service_projects.remove(found, request.intevia_identity)
                    return HttpResponseRedirect(reverse("service_circle", args=[org, circle]))
                except service_projects.Refused as said_no:
                    refusal = str(said_no)
            done, every = service_projects.count(found)
    except (navigation.NavigationUnavailable, IndexError):
        return service_work_pages.own_words(request) or _unavailable(request)
    return render(request, "core/service_remove.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "name": found.name, "taken": taken,
        "single": found.template_key == service_projects.SINGLE,
        "again": found.template_key == service_work.DECISION, "refusal": refusal, "why": why, "done": done, "all": every,
        "action": reverse("service_project_remove", args=[org, circle, project]),
        "up_url": reverse("service_project_correct", args=[org, circle, project]),
        "crumbs": _project_crumbs(page, row, org, circle, found)}, status=400 if request.method == "POST" else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def new_activity(request, org, circle):
    from datetime import datetime, time, timezone
    from django import forms
    from core.text_editor_field import TextEditorField

    class ActivityForm(forms.Form):
        key = forms.UUIDField(widget=forms.HiddenInput)
        name = forms.CharField(label="What needs doing?", max_length=200)
        description = TextEditorField(label="A few more words (optional)", required=False)
        holder = forms.ChoiceField(label="Who does it?")
        due = forms.DateField(label="Deadline (optional)", required=False, widget=forms.DateInput(attrs={"type": "date"}))

    me, refusal = request.intevia_identity, ""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
            if not service_projects.may_start(owner, me):
                return _unavailable(request)
            form = ActivityForm(request.POST if request.method == "POST" else None,
                                initial={"key": uuid4(), "holder": str(me.pk)}, label_suffix="")
            form.fields["description"].widget.attrs.update({"rows": 4, "aria-label": "A few more words", "dir": "auto"})
            form.fields["holder"].choices = [("any", "Anyone in the Circle can take it"), *service_projects.people(owner)]
            if form.is_valid():
                fields = form.cleaned_data
                who, due = fields["holder"], fields["due"]
                try:
                    made = service_projects.start_activity(
                        owner, me, key=fields["key"], name=fields["name"], description=fields["description"].strip(),
                        holder=None if who == "any" else models.Identity.objects.get(pk=who),
                        due_at=datetime.combine(due, time(23, 59), tzinfo=timezone.utc) if due else None)
                    return HttpResponseRedirect(service_work_pages.address(made, org))
                except service_projects.Refused as error:
                    refusal = str(error)
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)
    return render(request, "core/service_new_activity.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "form": form, "refusal": refusal,
        "up_url": reverse("service_circle", args=[org, circle]),
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])),
                   ("Service", reverse("service_circle", args=[org, circle]))]},
        status=400 if request.method == "POST" else 200)
