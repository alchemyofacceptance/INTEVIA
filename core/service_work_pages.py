"""The pages of work made from a decision: the form that starts it, and what its own pages add to SERVICE's."""
import hashlib
import json
from datetime import date, datetime, time, timezone
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, service_plan, service_projects, service_work, service_work_law, vote_words
from core.cache import personal_response
from core.service_projects import ActivityStatus, Refused
from core.text_editor_field import TextEditorField, UnusableEditorText
from src.intevia.services import cq_reads, discussion, discussion_posts, library_laws
from src.intevia.services import member_navigation as navigation
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1

Step = models.ServiceWorkStep.Kind


def address(project, org=None):
    """Where a piece of work is read: its one activity's page, or the project's."""
    places = [org or project.living_organism.organism_id, project.circle.circle_uuid, project.project_uuid]
    if project.template_key == service_projects.SINGLE or getattr(service_work.on(project), "alone", False):
        return reverse("service_activity", args=[*places, project.activities.get().activity_uuid])
    return reverse("service_project", args=places)


def discussion_address(project, org=None):
    """The object's discussion, staying on the activity page where work stands alone."""
    here = address(project, org)
    page = reverse("service_project", args=[org or project.living_organism.organism_id,
                                           project.circle.circle_uuid, project.project_uuid])
    return here + "?tab=discussion" if here == page else here


def after(project, org, up):
    """Where a finished activity leads: its own page where it stands alone, else its project's list."""
    if project.template_key == service_projects.SINGLE or getattr(service_work.on(project), "alone", False):
        return address(project, org)
    return up + "#activities"


def decision(credential, org, board, thread, result):
    """The vote that work comes from, as this reader may read it, or None. One refusal covers every reason."""
    scope = dict(credential=credential, organism_uuid=org, circle_uuid=board.circle_uuid, thread_uuid=thread)
    try:
        record = cq_reads.result_post(**scope, result_uuid=result, governance_only=True, detail=True)
    except discussion.DiscussionUnavailable:
        return None
    found = vote_words.attached(thread)
    vote_words.put_on_result(record, found, credential, org)
    try:
        title = discussion_posts.read_thread(**scope)["topic"]["title"]
    except discussion.DiscussionUnavailable:
        title = None
    return {"url": reverse("discussion_result", args=[org, board.circle_uuid, thread, result]),
            "title": vote_words.title(found, title) if title else "",
            "wording": record.get("decision_sentence") or record.get("wording") or "",
            "grammar": "plain" if record.get("decision_sentence") else record.get("wording_grammar", "plain"),
            "body": record["deciding_body"]["full_name"], "at": record["effective_at"]}


def on_decision(request, org, circle, thread, result, *, seat_late=False):
    """"The work" on a vote's own page, or None where there is nothing that this reader may be told."""
    board = models.Circle.objects.select_related("parent_organism").filter(
        circle_uuid=circle, parent_organism__organism_id=org, kind="GOVERNANCE").first()
    me = request.intevia_identity
    if board is None or not service_work.carried(board, thread, result):
        return None
    project = service_work.current(result)
    if seat_late and project is None:
        return None
    begin = not seat_late and service_work.may_begin(board, thread, result, me)
    start = {"url": reverse("service_work_start", args=[org, circle, thread, result]), "label": "Start the work"}
    if project is None:
        lines = ["No work has started from this decision yet."]
        return {"lines": [*lines, "You can start it, because you are a trustee."], **start} if begin else {"lines": lines}
    card = card_of(request, org, project)
    if card is None:
        return {"lines": ["Work has started from this decision."]} if begin else None
    if project.status == service_projects.Status.STOPPED and begin:
        return {"lines": ["This work was stopped.", "You can start it again, because you are a trustee."],
                "projects": [card], **start}
    return {"lines": [], "projects": [card]}


def card_of(request, org, project):
    """The card of one project, for a reader who may open it, or None."""
    from core.service_pages import _project_card
    try:
        page = navigation.member_navigation(credential=request.user, organism_uuid=org,
                                            circle_uuid=project.circle.circle_uuid, include_offices=False)
    except navigation.NavigationUnavailable:
        return None
    if not service_projects.visible([project], request.intevia_identity):
        return None
    return _project_card(org, page["selected_circle"], service_projects.facts(project))


def commitments(request, org, board, motions):
    """The work that came from a meeting's own votes, and the carried votes that have none, as this reader may open them."""
    from core.service_pages import TAGS
    found, bare, me, places = [], [], request.intevia_identity, None
    for motion in motions:
        result = motion["vote"].get("result")
        if not result or not result["carried"] or not service_work.carried(board, result["thread"], result["uuid"]):
            continue
        project = service_work.current(result["uuid"])
        if project is None:
            begin = service_work.may_begin(board, result["thread"], result["uuid"], me)
            bare.append({"title": motion["title"], "wording": result["wording"], "grammar": result["grammar"], "vote_url": result["url"],
                         "url": reverse("service_work_start", args=[org, board.circle_uuid, result["thread"], result["uuid"]]) if begin else ""})
            continue
        card = card_of(request, org, project)
        if card is None:
            continue
        work = service_work.on(project)
        places = _circle_names(request, org) if places is None and work.asked_id else places
        name = places.get(work.asked.circle_uuid) if work.asked_id else ""
        who = (f"Waiting for an answer from {name}" if name
               else "Waiting for an answer" if work.asked_id else card["led_by"] or "Nobody holds this now")
        found.append({"name": project.name, "who": who, "due": project.due_at, "vote": motion["title"], "url": address(project, org),
                      "state": project.get_status_display(), "tag": TAGS.get(project.status, "neutral")})
    return {"commitments": found, "unstarted": bare}


# The form.

def _editor(label, rows=4):
    field = TextEditorField(required=False)
    field.widget.attrs.update({"rows": rows, "aria-label": label, "dir": "auto"})
    return field


def _words(value, name, errors):
    if isinstance(value, UnusableEditorText):
        errors[name] = value.message
        return ""
    return (value or "").strip()


def _box(name, value, label):
    return _editor(label).widget.render(name, value, attrs={"id": "text-" + name})


def recovery_words(value):
    if isinstance(value, UnusableEditorText):
        return value.received or value.words
    return value or ""


def own_words(request):
    """The person's own typed words, for a form of this work that cannot be taken any more, or None where they typed none.

    It is made from what they sent and from nothing else, so it says nothing about the work."""
    data = request.POST
    editor = lambda name: recovery_words(_editor("").widget.value_from_datadict(data, request.FILES, name))
    fields = []
    if "did" in data:
        fields.append(("What was done", editor("did")))
    if "about" in data:
        fields += [("Name", data.get("name", "")), ("What it is for", editor("about")), ("Deadline", data.get("due", ""))]
        for field in data:
            if field[:1] == "a" and field.endswith("_name") and field[1:-5].isdigit():
                fields += [("Activity name", data[field]), ("Activity words", editor(field[:-5] + "_text"))]
    if "words" in data and "about" not in data:
        fields += [("Name", data.get("name", "")), ("What to do", editor("words"))]
    if "work" in data:
        fields.append(("Your reason", data.get("why", "")))
    if request.method != "POST" or not any(words.strip() for _, words in fields):
        return None
    return render(request, "core/service_work_refused.html", {"fields": fields}, status=404)


def _recovery_start(request):
    from core.service_pages import _unavailable
    if request.method != "POST":
        return _unavailable(request)
    entered = Entered(request, "")
    fields = [("Name", entered.name), ("What needs doing", recovery_words(entered.about)), ("Deadline", entered.due)]
    for n, row in enumerate(entered.rows, start=1):
        fields.extend([(f"Activity {n} name", row["name"]), (f"Activity {n} words", recovery_words(row["words"]))])
    return render(request, "core/service_work_refused.html", {"fields": fields}, status=404)


class Entered:
    """What the form holds: what was typed, or how it opens. It is drawn from here each time, so nothing typed is lost."""

    def __init__(self, request, title):
        self.sent = request.method == "POST"
        data = self.data = request.POST
        me = str(request.intevia_identity.pk)
        self.do = data.get("do", "") if self.sent else ""
        self.name = data.get("name", "") if self.sent else title
        self.about = _editor("").widget.value_from_datadict(data, request.FILES, "about") if self.sent else ""
        self.leader = data.get("leader", me) if self.sent else me
        self.due = data.get("due", "") if self.sent else ""
        self.several = data.get("kind") == "several"
        raw_count = data.get("rows", "")
        count = max(1, min(int(raw_count), 60)) if raw_count.isdigit() and len(raw_count) <= 2 else 1
        self.rows = [{"name": data.get(f"a{n}_name", ""),
                      "words": _editor("").widget.value_from_datadict(data, request.FILES, f"a{n}_text") or ""}
                     for n in range(1, count + 1)]
        for n, row in enumerate(self.rows, 1):
            row.update(service_plan.inputs(data, f"a{n}_"))
        if self.do == "add" and len(self.rows) < 60:
            self.rows.append({"name": "", "words": "", **service_plan.inputs({})})
        elif self.do.startswith("drop:") and self.do[5:].isdigit() and 0 < int(self.do[5:]) <= len(self.rows):
            del self.rows[int(self.do[5:]) - 1]
        self.errors = {}

    def day(self):
        if not self.due.strip():
            return None
        try:
            chosen = date.fromisoformat(self.due.strip())
        except ValueError:
            self.errors["due"] = "Write the day as a date, or leave it empty."
            return None
        if chosen < service_projects._now().date():
            self.errors["due"] = "This day has passed. Choose a later one, or leave it empty."
        return datetime.combine(chosen, time(23, 59), tzinfo=timezone.utc)

    def begin(self, board, thread, result, me, laws, whose):
        """Start the work, or fill `errors` and return None."""
        name, due = self.name.strip(), self.day()
        about = _words(self.about, "about", self.errors)
        if not name:
            self.errors["name"] = "Give the work a name."
        elif len(name) > 200:
            self.errors["name"] = "Use at most 200 characters for the name."
        leader_id = next((person for person, _ in service_work.trustees(board) if str(person) == self.leader), None)
        leader = models.Identity.objects.filter(pk=leader_id).first() if leader_id is not None else None
        if whose.wrong:
            self.errors["whose"] = "This committee or Circle cannot be asked now. Choose again."
        if leader is None and whose.circle is None:
            self.errors["leader"] = "Choose who does it."
        activities = self._activities() if self.several else None
        if laws.gone:
            self.errors["laws"] = service_work_law.GONE
        elif self.several and not laws.bindings:
            self.errors["laws"] = service_work_law.ONE_LAW
        if self.errors:
            return None
        project = service_work.start(board, thread, result, me, name=name, about=about, leader=leader, due_at=due,
                                     activities=activities, laws=laws.bindings, circle=whose.circle, objective=self.data.get("objective"), plans=self.plans if self.several else None)
        stored, work = list(project.activities.values_list("title", "description")), service_work.on(project)
        # Work that a Circle was asked to do is the same work after its yes, when somebody there leads it.
        same = (whose.circle.pk in (project.circle_id, work.asked_id) if whose.circle
                else project.circle_id == board.pk and work.asked_id is None and project.leader_id == leader.pk)
        if (not same or project.created_by_id != me.pk or project.name != name
                or project.due_at != due or project.description != (about if self.several else "")
                or work.alone == self.several
                or stored != (activities if self.several else [(name, about)])
                or (self.several and list(project.activities.values_list("planned_start", "planned_finish")) != self.plans)
                or set(project.laws.values_list("binding_uuid", flat=True)) != set(laws.bindings)):
            raise Refused("Work from this decision already exists. Your words were not recorded and are still here.")
        return project

    def _activities(self):
        found = []
        self.plans = []
        for number, row in enumerate(self.rows, start=1):
            words, title = _words(row["words"], f"a{number}", self.errors), row["name"].strip()
            if words and not title:
                self.errors[f"a{number}"] = "Give this activity a name."
            if len(title) > 300:
                self.errors[f"a{number}"] = "Use at most 300 characters for this name."
            try:
                plan = service_plan.read_inputs(row)
            except ValueError as error:
                self.errors[f"a{number}"] = str(error)
                plan = (None, None)
            if not title and any(plan):
                self.errors[f"a{number}"] = "Give this activity a name."
            if title:
                found.append((title, words))
                self.plans.append(plan)
        if not found and "a1" not in self.errors:
            self.errors["rows"] = "A project has at least one activity. Give one a name."
        return found


class Whose:
    """"Whose work is it?": the Board, or a committee or Circle that this reader may see and that somebody answers for.

    Up to four of them are drawn as choices, five to nine as a list, and ten or more are found by name."""

    def __init__(self, request, org, board):
        data = request.POST
        page = navigation.member_navigation(credential=request.user, organism_uuid=org, include_offices=False)
        seen = {str(row["circle_uuid"]): row["full_name"] for row in page["circles"]}
        answers = {circle: people for circle, people in service_work.bodies(board.parent_organism).items()
                   if str(circle.circle_uuid) in seen}
        named = service_projects.names([person for people in answers.values() for person in people], organisation=board.parent_organism_id)
        rows = sorted(({"value": str(circle.circle_uuid), "name": seen[str(circle.circle_uuid)], "circle": circle,
                        "answers": " or ".join(sorted((named.get(person) or "a member" for person in people), key=str.casefold))}
                       for circle, people in answers.items()),
                      key=lambda one: one["name"].casefold())
        self.value = data.get("whose", "")
        chosen = next((one for one in rows if one["value"] == self.value), None)
        self.wrong, self.circle, self.answers = bool(self.value and chosen is None), chosen and chosen["circle"], chosen
        self.any, self.search, self.listed = bool(rows), len(rows) >= 10, 5 <= len(rows) < 10
        self.words, self.said = " ".join(data.get("whose_words", "").split())[:200], ""
        if self.search:
            wanted = self.words.casefold().split()
            match = [one for one in rows if wanted and all(word in one["name"].casefold() for word in wanted)]
            if wanted:
                self.said = f"{len(match)} of {len(rows)} match “{self.words}”."
            rows = [one for one in rows if one in match or one is chosen]
        self.rows = rows


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def start(request, org, circle, thread, result):
    from core.service_pages import _circles, _unavailable
    me, refusal = request.intevia_identity, ""
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                include_offices=False)
            row, board = _circles(page | {"circles": [page["selected_circle"]]})[0]
            if not service_work.may_begin(board, thread, result, me):
                return _recovery_start(request)
            project = service_work.current(result)
            if project is not None and project.status != service_projects.Status.STOPPED and request.method != "POST":
                return HttpResponseRedirect(address(project, org))
            vote = decision(request.user, org, board, thread, result)
            if vote is None:
                return _recovery_start(request)
            entered = Entered(request, vote["title"] if service_work.everybody_reads(thread) else "")
            laws = service_work_law.Chosen(request, org, result, entered.do)
            whose = Whose(request, org, board)
            from core.objective_work import choices
            intentions = choices(request, org, whose.circle or board) if entered.several else None
            if entered.sent and entered.do == "start":
                try:
                    made = entered.begin(board, thread, result, me, laws, whose)
                    if made is not None:
                        return HttpResponseRedirect(address(made, org))
                    refusal = "Something needs another look. Nothing has been started, and what you typed is still here."
                except Refused as said:
                    refusal = str(said)
            context = {
                "laws": laws, "whose": whose, "intentions": intentions,
                "about": _box("about", entered.about, "What it is for" if entered.several else "What to do"),
                "rows": [{"number": n, "name": one["name"], "error": entered.errors.get(f"a{n}"),
                          "words": recovery_words(one["words"]),
                          "plan": service_plan.inputs(one, "") | {"start_name": f"a{n}_planned_start", "finish_name": f"a{n}_planned_finish"},
                          "encoding": ("invalid" if one["words"].received else "not-ready") if isinstance(one["words"], UnusableEditorText) else "",
                          "box": _box(f"a{n}_text", one["words"], "What to do")} for n, one in enumerate(entered.rows, start=1)],
                "leaders": [(str(person), name) for person, name in service_work.trustees(board)]}
            context["leader_missing"] = not any(person == entered.leader for person, _ in context["leaders"])
    except (navigation.NavigationUnavailable, library_laws.LawReadUnavailable, IndexError):
        return _recovery_start(request)
    return render(request, "core/service_start.html", context | {
        "organisation": page["organisation"], "library_org": org, "circle": row, "decision": vote, "entered": entered,
        "errors": entered.errors, "refusal": refusal, "up_url": vote["url"], "me": str(me.pk),
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])), ("Vote result", vote["url"])]},
        status=400 if refusal else 200)


# What the work's own pages show beside SERVICE's.

class Done(forms.Form):
    did = TextEditorField(label="What was done", error_messages={
        "required": "Write down what was done. Then mark it complete."})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["did"].widget.attrs.update({"rows": 4, "aria-label": "What was done", "dir": "auto"})


def _law_steps(project, questions, who, row):
    """Each change that INTEVIA found and each answer, for the path. With `row`, those found there."""
    for one in questions:
        asked, title = one["question"], one["was"]["title"]
        if row is not None and asked.activity_id != row.pk:
            continue
        yield asked.found_at, {
            "at": asked.found_at, "strong": f"INTEVIA found that a law had {'changed' if one['now'] else 'ended'}: {title}",
            "sentences": [f"{who(asked.found_by_id)} was {'finishing' if asked.finishing else 'starting'} “{asked.activity.title}”.",
                          "The Chair of the Board was asked whether it matters."],
            "link": {"url": (one["now"] or one["was"])["url"], "words": f"Read version {(one['now'] or one['was'])['version']}"}}
        if asked.answered_at:
            yield asked.answered_at, {
                "at": asked.answered_at, "strong": f"The Board's Chair answered: the change {'matters' if asked.matters else 'does not matter'}",
                "sentences": [f"{who(asked.answered_by_id)} answered.", f"The reason given: {asked.why}"]}


def _circle_names(request, org):
    """The full name of each Circle that this reader may see."""
    try:
        page = navigation.member_navigation(credential=request.user, organism_uuid=org, include_offices=False)
    except navigation.NavigationUnavailable:
        return {}
    return {row["circle_uuid"]: row["full_name"] for row in page["circles"]}


def path(request, org, project, work, vote, row=None, questions=()):
    """What happened to the work, the newest first. With `row`, what happened to that activity alone."""
    steps = project.steps.select_related("activity", "circle", "by")
    steps = [one for one in steps if row is None or work.alone or one.activity_id == row.pk]
    names = service_projects.names([person for one in steps for person in (one.by_id, one.to_id)]
                                   + [person for one in questions for person in (one["question"].found_by_id, one["question"].answered_by_id)])
    who = lambda person: names.get(person) or "Former member"
    rows, places = [], _circle_names(request, org) if any(one.circle_id for one in steps) else {}
    for one in steps:
        place = places.get(one.circle.circle_uuid) if one.circle_id else ""
        if one.circle_id and not place:
            continue  # A Circle that this reader may not see is not named, and neither is its answer.
        title = f"“{one.activity.title}”" if one.activity_id and not work.alone and row is None else ""
        strong, sentence = {
            Step.STARTED: ("Work started", f"{who(one.by_id)} started it for the Board."),
            Step.GIVEN: ("given" if title else "Work given", f"{who(one.by_id)} gave it to {who(one.to_id)}."),
            Step.TAKEN: ("taken" if title else "Work taken", f"{who(one.by_id)} took it."),
            Step.BEGUN: ("begun" if title else "Work begun", f"{who(one.by_id)} began it."),
            Step.PUT_BACK: ("put back" if title else "Work put back", f"{who(one.by_id)} put it back."),
            Step.FINISHED: ("finished" if title else "Work finished", f"{who(one.by_id)} finished it."),
            Step.REOPENED: ("opened again" if title else "Work opened again", f"{who(one.by_id)} opened it again."),
            Step.ASKED: ("A Circle was asked", f"{who(one.by_id)} asked this Circle to do it: {place}."),
            Step.YES: ("The answer was yes", f"{who(one.by_id)} answered for this Circle: {place}."),
            Step.NO: ("The answer was no", f"{who(one.by_id)} answered for this Circle: {place}."),
            Step.STOPPED: ("Work stopped", f"{who(one.by_id)} stopped it."),
        }[one.kind]
        entry = {"at": one.at, "strong": f"{title} {strong}".strip(), "sentences": [sentence]}
        if one.kind == Step.STOPPED:
            entry["sentences"].append(f"The reason given: {project.stopped_why}")
        if title:
            entry["link"] = {"words": "Open this activity", "url": reverse("service_activity", args=[
                org, project.circle.circle_uuid, project.project_uuid, one.activity.activity_uuid])}
        rows.append((one.at, one.pk, entry))
    rows += [(at, steps[-1].pk + 1 if steps else 0, entry) for at, entry in _law_steps(project, questions, who, None if work.alone else row)]
    rows = [entry for _, _, entry in sorted(rows, key=lambda found: found[:2], reverse=True)]
    if vote and (row is None or work.alone):
        rows.append({"at": vote["at"], "strong": "The Board decided", "sentences": ["The vote carried."],
                     "link": {"url": vote["url"], "words": "See the vote"}})
    return rows


def _law_notices(org, project, work, me, questions):
    """The amber notices: a change that waits for the Chair, and one that the Chair says matters."""
    if not questions:
        return []
    chair = service_work_law.chair(work.board)
    names = service_projects.names([chair, *(one["question"].answered_by_id for one in questions)])
    found = []
    for one in questions:
        asked = one["question"]
        if asked.matters is False or (asked.matters is None and project.status in service_work_law.ENDED):
            continue
        since = asked.now_from and f"{asked.now_from.astimezone(timezone.utc):%d %B %Y}".lstrip("0")
        links = [(one["was"]["url"], f"Version {one['was']['version']}, " + (
            "in force when the work started" if one["first"] else "in force before"))]
        links.append((one["now"]["url"], f"Version {one['now']['version']}, in force since {since}") if one["now"] else None)
        if asked.matters:
            after = [f"{names.get(asked.answered_by_id) or 'A former member'} answered for the Board that the change matters.",
                     f"The reason given: {asked.why}"]
        else:
            after = [f"INTEVIA has asked {names[chair]}, the Chair of the Board, whether the change matters."
                     if names.get(chair) else "The Board has no Chair now. INTEVIA asks the next one whether the change matters.",
                     "INTEVIA has stopped nothing. The work can go on.", "It is complete only when the question is answered."]
        found.append({"heading": "A law behind this work has " + ("changed" if one["now"] else "ended"),
                      "lines": [f"This work rests on this law: {one['was']['title']}."]
                      + ([] if one["now"] else ["Nothing has taken its place."]),
                      "links": [link for link in links if link], "after": after,
                      "answer": service_work._question(project, asked) if asked.matters is None and chair == me.pk and service_work_law.may_answer(work.board, me) else ""})
    return found


def _differ(credential, was, now):
    """The clauses of two versions that are not the same, for the two cards. All of them where no clause is numbered."""
    from core.law_pages import law_display_parts
    both = []
    for law in (was, now):
        heading, rest = library_laws.law_heading(law["row"]["content"])
        words = library_laws.words_for_reading(law["row"]) or (rest if heading == law["title"] else law["row"]["content"])
        both.append(law_display_parts(credential, law["row"]["issuer"], words))
    old, new = both
    return [part for part in old if part not in new], [part for part in new if part not in old]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def answer(request, org, circle, project, question):
    """"Does this change matter?", for the Chair of the Board alone. It stands with the Board, whoever does the work."""
    from core.service_pages import _circles, _unavailable
    me, sent = request.intevia_identity, request.method == "POST"
    def refused():
        return render(request, "core/service_work_refused.html",
                      {"fields": [("Your reason", request.POST.get("why", ""))]}, status=404) if sent else _unavailable(request)
    try:
        with transaction.atomic():
            page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle, include_offices=False)
            row, board = _circles(page | {"circles": [page["selected_circle"]]})[0]
            found = models.ServiceProject.objects.select_related("circle", "living_organism").filter(
                project_uuid=project, work__board=board).first()
            if found is None or not service_work_law.may_answer(board, me) or not service_projects.visible([found], me):
                return refused()
            one = next((one for one in service_work_law.Reader(request, org).questions(found)
                        if one["question"].pk == question), None)
            if one is None:
                return refused()
            asked = one["question"]
            up = address(found, org) if card_of(request, org, found) else reverse("shell")
            closed = bool(asked.answered_at or found.status in service_work_law.ENDED)
            if closed and not sent:
                return HttpResponseRedirect(up)
            choice, why, errors = request.POST.get("matters", ""), request.POST.get("why", ""), {}
            if closed:
                errors["why"] = "This question is no longer waiting for an answer. Your words were not recorded."
            if sent and not closed:
                if choice not in ("yes", "no"):
                    errors["matters"] = "Choose one of the two answers."
                if not why.strip():
                    errors["why"] = "Say why in a few words."
                if not errors:
                    try:
                        service_work_law.answer(asked, me, choice == "yes", why)
                    except Refused as said:
                        errors["why"] = str(said)
                    else:
                        return HttpResponseRedirect(up)
            old, new = _differ(request.user, one["was"], one["now"]) if one["now"] else ([], [])
            finder = service_projects.names([asked.found_by_id]).get(asked.found_by_id) or "A former member"
    except (navigation.NavigationUnavailable, IndexError):
        return refused()
    lines = [f"This work rests on this law: {one['was']['title']}.",
             f"{finder} was {'finishing' if asked.finishing else 'starting'} “{asked.activity.title}” when INTEVIA found the change."]
    if one["now"]:
        lines.append("Each card shows only the clauses that differ." if old or new else "The words of the two versions are the same.")
    else:
        lines.append("The law has ended, and nothing has taken its place.")
    versions = [one["was"] | {"when": "In force when the work started" if one["first"] else "In force before", "parts": old}]
    if one["now"]:
        versions.append(one["now"] | {"when": "In force since " + f"{asked.now_from.astimezone(timezone.utc):%d %B %Y}".lstrip("0"), "parts": new})
    return render(request, "core/service_law_answer.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "project_name": found.name, "up_url": up,
        "lines": lines, "versions": versions, "choice": choice, "why": why, "errors": errors,
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])),
                   ("Service Projects", reverse("service_circle", args=[org, circle])), (found.name, up)]},
        status=400 if errors else 200)


def _asking(request, org, project, work, me):
    """The committee or Circle that was asked, for the person who answers there and for whoever waits; and who may ask one."""
    lead_url = reverse("service_work_lead", args=[org, project.circle.circle_uuid, project.project_uuid])
    found = {"lead_url": lead_url, "asking": None, "ask_to": []}
    if work.asked is not None and project.status not in service_work_law.ENDED:
        name = _circle_names(request, org).get(work.asked.circle_uuid, "")
        found["asking"] = {"name": name, "mine": bool(name) and service_projects.may_start(work.asked, me),
                           "by": service_projects.names([work.given_by_id]).get(work.given_by_id) or "A former member"}
    elif service_work.may_ask(project, me):
        names = _circle_names(request, org)
        found["ask_to"] = sorted(((str(circle.circle_uuid), names[circle.circle_uuid])
                                  for circle in service_work.bodies(project.living_organism) if circle.circle_uuid in names),
                                 key=lambda one: one[1].casefold())
    return found


def _people(project, work, me):
    """Who leads and who takes part, and what this reader may do about the lead."""
    others = [person for row in project.activities.all() for person in (row.holder_id, row.completed_by_id)
              if person and person != project.leader_id]
    names = service_projects.names([project.leader_id, work.given_by_id, *others], organisation=project.living_organism_id)
    open_, gone = project.status not in (service_projects.Status.COMPLETE, service_projects.Status.STOPPED), service_work.leaderless(project)
    here = open_ and not work.asked_id and service_projects.has_place(project.circle, me)
    mine = here and not gone and project.leader_id == me.pk
    return {"primary": names.get(project.leader_id, "") or ("A former member" if project.leader_id else ""), "gone": gone,
            "secondary": sorted({names.get(person) or "A former member" for person in others}, key=str.casefold),
            "lead_given": mine and work.answered_at is None, "lead_mine": mine and work.answered_at is not None,
            "lead_waiting": open_ and not gone and work.answered_at is None and not mine,
            "lead_giver": names.get(work.given_by_id) or "A former member", "lead_free": here and gone,
            "lead_to": [(person, name) for person, name in service_projects.people(project.circle) if person != project.leader_id]
            if open_ and service_work.template().may_hand(project, me) and service_projects.has_place(project.circle, me) else []}


def beside(request, org, project, row=None):
    """The decision, the path and the state of the lead, for a project's page or an activity's. None for other projects."""
    me = request.intevia_identity
    single = project.template_key == service_projects.SINGLE
    if single:
        found = {"alone": True, "single": True, "decision": None, "markdown": SIMPLE_MARKDOWN_1}
    elif project.template_key == service_work.DECISION:
        work = service_work.on(project)
        vote = decision(request.user, org, work.board, work.thread_uuid, work.result_uuid)
        reads = service_work_law.Reader(request, org)
        questions, kept = reads.questions(project), reads.kept(project) if row is None or work.alone else []
        if vote:
            vote["laws"] = kept
        found = {"alone": work.alone, "decision": vote if row is None or work.alone else None, "markdown": SIMPLE_MARKDOWN_1,
                 "path": path(request, org, project, work, vote, row, questions), "laws": kept, "law_notices": _law_notices(
                     org, project, work, me, questions),
                 "leaderless": service_work.leaderless(project)}
        found.update(_asking(request, org, project, work, me))
        if row is None and not work.alone:
            found.update(_people(project, work, me))
    else:
        return None
    if row is not None:
        holder = row.holder if service_projects.has_place(project.circle, row.holder) else None
        given = row.status == ActivityStatus.NOT_STARTED and row.holder_id is not None
        names = service_projects.names([row.given_by_id], organisation=project.living_organism_id)
        found.update(
            todo=row.description, lapsed=row.holder_id is not None and holder is None and row.status != ActivityStatus.COMPLETE,
            given=given and row.holder_id == me.pk and holder is not None, waiting=given and holder is not None,
            giver=names.get(row.given_by_id, "") or "A former member",
            did=(row.answers or {}).get("did", "") if row.status == ActivityStatus.COMPLETE else "",
            reopener="Whoever can start work here" if single else ("The Chair of the Board" if project.circle.kind == "GOVERNANCE" else "The Chair or Coordinator here")
            if work.alone else "")
    return found


def _correction_mark(project, activities):
    # Cover only the values this form can replace, in a stable order.
    fields = [project.name, project.description, project.due_at.isoformat() if project.due_at else None,
              sorted((row.pk, row.title, row.description, str(row.planned_start), str(row.planned_finish)) for row in activities)]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def correct(request, org, page, row, owner, project):
    """Put right work made from a decision. Who holds it is changed on its own page, and the decision never."""
    single = project.template_key == service_projects.SINGLE
    alone = single or service_work.on(project).alone
    me = request.intevia_identity
    here = [org, owner.circle_uuid, project.project_uuid]
    up, data, sent = address(project, org), request.POST, request.method == "POST"
    if sent:
        # The caller's transaction holds this lock through the save.
        project = service_projects.lock(project)
        if project.circle_id != owner.pk or not service_projects.may_correct(project, me):
            return own_words(request) or HttpResponseRedirect(up)
    rows = [] if alone else list(project.activities.exclude(status=ActivityStatus.COMPLETE))
    only = project.activities.get() if alone else None
    shown = _correction_mark(project, [only] if alone else rows)
    stale = sent and data.get("shown") != shown
    recovery = []
    name = data.get("name", "") if sent else project.name
    about = (_editor("").widget.value_from_datadict(data, request.FILES, "about") if sent
             else only.description if alone else project.description)
    due = data.get("due", "") if sent else project.due_at.date().isoformat() if project.due_at else ""
    entries = [{"row": one, "field": f"a{one.pk}",
                "name": data.get(f"a{one.pk}_name", one.title) if sent else one.title,
                "words": _editor("").widget.value_from_datadict(data, request.FILES, f"a{one.pk}_text") if sent else one.description}
               for one in rows]
    for entry in entries:
        entry["plan"] = service_plan.inputs(data if sent else {}, entry["field"] + "_", entry["row"])
    errors, refusal, when = {}, "", project.due_at
    if sent:
        words = _words(about, "about", errors)
        if not name.strip():
            errors["name"] = "Give the work a name."
        elif len(name.strip()) > 200:
            errors["name"] = "Use at most 200 characters for the name."
        try:
            when = datetime.combine(date.fromisoformat(due.strip()), time(23, 59), tzinfo=timezone.utc) if due.strip() else None
        except ValueError:
            errors["due"] = "Write the day as a date, or leave it empty."
        descriptions = {one["row"].pk: _words(one["words"], one["field"], errors) for one in entries}
        titles = {one["row"].pk: one["name"] for one in entries}
        plans = {}
        for entry in entries:
            try:
                plans[entry["row"].pk] = service_plan.read_inputs(entry["plan"])
            except ValueError as error:
                errors[entry["field"]] = str(error)
        for entry in entries:
            if len(entry["name"].strip()) > 300:
                errors[entry["field"]] = "Use at most 300 characters for this name."
        if alone:
            if only.status != ActivityStatus.COMPLETE:
                titles, descriptions = {only.pk: name}, {only.pk: words}
            elif name.strip() != only.title or words != only.description:
                errors["name"] = "This activity has been completed. Its recorded name and words cannot be changed."
        else:
            for closed in project.activities.filter(status=ActivityStatus.COMPLETE):
                field = f"a{closed.pk}"
                if any(field + suffix in data for suffix in ("_name","_text","_planned_start","_planned_finish")):
                    recovery.extend([(f"Activity {closed.position} name", data.get(field + "_name", "")),
                                     (f"Activity {closed.position} words", recovery_words(_editor("").widget.value_from_datadict(data, request.FILES, field + "_text"))),
                                     (f"Activity {closed.position} planned start", data.get(field + "_planned_start", "")),
                                     (f"Activity {closed.position} planned finish", data.get(field + "_planned_finish", ""))])
            if recovery:
                errors["rows"] = "An activity was completed while this form was open. Its submitted words are below."
        refusal = "Something needs another look. Nothing was changed, and what you typed is still here." if errors else ""
        if stale:
            refusal = "This form is out of date. Nothing was saved. Copy your words below and open the work again."
        elif not errors:
            try:
                service_projects.correct(project, me, name=name.strip(), description="" if alone else words,
                                         leader=service_projects.UNCHANGED, due_at=when, titles=titles, descriptions=descriptions, plans=plans)
                return HttpResponseRedirect(up)
            except Refused as said:
                refusal = str(said)
                closed_ids = set(project.activities.filter(status=ActivityStatus.COMPLETE).values_list("pk", flat=True))
                for entry in entries:
                    if entry["row"].pk in closed_ids:
                        recovery.extend([(f"Activity {entry['row'].position} name", entry["name"]),
                                         (f"Activity {entry['row'].position} words", recovery_words(entry["words"]))])
                entries = [entry for entry in entries if entry["row"].pk not in closed_ids]
    return render(request, "core/service_work_correct.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "name": project.name, "alone": alone,
        "single": single, "removable": single and not service_projects.taken(project),
        "shown": shown, "stale": stale,
        "typed": name, "about": _box("about", about, "What to do" if alone else "What it is for"), "due": due,
        "entries": [one | {"box": _box(one["field"] + "_text", one["words"], "What to do"),
                           "error": errors.get(one["field"])} for one in entries],
        "recovery": recovery, "errors": errors, "refusal": refusal, "up_url": up, "action": reverse("service_project_correct", args=here),
        "remove_url": reverse("service_project_remove", args=here),
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=here[:2])),
                   ("Service" if single else "Service Projects", reverse("service_circle", args=here[:2])), (project.name, up)]},
        status=400 if refusal else 200)


def moved(request, org, board, project):
    """Where work of this Board is read since a committee or a Circle said yes, for somebody with the old address, or None."""
    found = models.ServiceProject.objects.select_related("circle", "living_organism").filter(
        project_uuid=project, work__board=board).exclude(circle=board).first()
    return HttpResponseRedirect(address(found, org)) if found and card_of(request, org, found) else None


def _found(request, org, circle, project):
    """The page's place and the work, for a reader who may open it, or None."""
    from core.service_pages import _circles
    page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle, include_offices=False)
    row, owner = _circles(page | {"circles": [page["selected_circle"]]})[0]
    found = service_projects.project(owner, project)
    if (found is None or found.template_key != service_work.DECISION
            or not service_projects.visible([found], request.intevia_identity)):
        return None
    return page, row, owner, found


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def lead(request, org, circle, project):
    from core.service_pages import _unavailable
    me, do = request.intevia_identity, request.POST.get("do", "")
    try:
        with transaction.atomic():
            here = _found(request, org, circle, project)
            if here is None:
                return _unavailable(request)
            try:
                if do == "give":
                    to = request.POST.get("to", "")
                    service_work.lead_give(here[3], me, models.Identity.objects.filter(pk=int(to)).first() if to.isdigit() else None)
                elif do == "ask":
                    chosen = next((one for one in service_work.bodies(here[3].living_organism)
                                   if str(one.circle_uuid) == request.POST.get("to")
                                   and one.circle_uuid in _circle_names(request, org)), None)
                    service_work.ask(here[3], me, chosen)
                elif do in ("yes", "no"):
                    service_work.say(here[3], me, do == "yes")
                elif do in ("take", "begin", "back"):
                    {"take": service_work.lead_take, "begin": service_work.lead_begin, "back": service_work.lead_back}[do](here[3], me)
            except Refused as said:
                messages.error(request, str(said))
            here[3].refresh_from_db()
            if not service_projects.visible([here[3]], me):
                # Somebody who may not open the vote and said no has nothing more to read here.
                return HttpResponseRedirect(reverse("shell"))
            return HttpResponseRedirect(address(here[3], org))
    except (navigation.NavigationUnavailable, IndexError):
        return _unavailable(request)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def add(request, org, circle, project):
    """One more activity for a project made from a decision."""
    from core.service_pages import _unavailable
    me, sent = request.intevia_identity, request.method == "POST"
    try:
        with transaction.atomic():
            here = _found(request, org, circle, project)
            if here is None or not service_work.may_add(here[3], me):
                return own_words(request) or _unavailable(request)
            page, row, owner, found = here
            name = request.POST.get("name", "")
            typed = _editor("").widget.value_from_datadict(request.POST, request.FILES, "words") if sent else ""
            key, errors, refusal = request.POST.get("key") or uuid4(), {}, ""
            plan = service_plan.inputs(request.POST)
            if sent:
                words = _words(typed, "words", errors)
                if not name.strip():
                    errors["name"] = "Give this activity a name."
                elif len(name.strip()) > 300:
                    errors["name"] = "Use at most 300 characters for this name."
                try:
                    start, finish = service_plan.read_inputs(plan)
                except ValueError as error:
                    errors["plan"] = str(error)
                if not errors:
                    try:
                        service_projects.add_activity(found, me, name.strip(), key=key, description=words,
                                                      planned_start=start, planned_finish=finish)
                        return HttpResponseRedirect(address(found, org) + "#activities")
                    except Refused as said:
                        refusal = str(said)
    except (navigation.NavigationUnavailable, IndexError):
        return own_words(request) or _unavailable(request)
    up = address(found, org)
    return render(request, "core/service_work_add.html", {
        "organisation": page["organisation"], "library_org": org, "circle": row, "name": found.name, "typed": name, "key": key,
        "box": _box("words", typed, "What to do"), "plan": plan, "errors": errors, "refusal": refusal, "up_url": up,
        "crumbs": [(page["organisation"]["short_label"], reverse("organisation_home", args=[org])),
                   (row["short_label"], reverse("circle_page", args=[org, circle])),
                   ("Service Projects", reverse("service_circle", args=[org, circle])), (found.name, up)]},
        status=400 if sent else 200)
