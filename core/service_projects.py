"""Service Projects: the engine. A Circle's shared work, made from a template, with a leader and a count.

A template says what a project is; the engine keeps it. The engine knows no template by name:
it reaches each one only through the `Template` class below, and every project stores the key
and version of the template that made it. A template is a small file of code that calls
`register()` when its module is loaded; TEMPLATE_MODULES below names the modules to load. INTERFACE.md in the return
for direction 135 box E1 lists the names another builder may rely on.

A project is started when it is first looked for: `look()` asks every template "is yours due
in this Circle?" and starts each due project once. Two people who look at the same moment make
one project, held by the unique constraint service_project_started_once.

Both tables are plain application data with no guard (rule KQ1). Whatever a project decides is
recorded where decisions are: in a vote, or in main's governed records.
"""
import hashlib
import json
from dataclasses import dataclass
from importlib import import_module
from uuid import uuid4, uuid5

from django.db import IntegrityError, transaction
from django.db.models import Q

from core import models

Status = models.ServiceProject.Status
ActivityStatus = models.ServiceProjectActivity.Status

# One sentence a paragraph (practice item 366).
WHAT_IT_IS = ("A Service Project is a piece of work a Circle shares out.",
              "It has a leader, a list of activities, and a count of how many are complete.")
NONE_YET = "No Service Project has started here yet."

#: The modules that hold templates, each loaded once before the first look. A new template adds its module here.
TEMPLATE_MODULES = ("core.service_project_review", "core.service_work")
#: The key of a project a person starts by hand (direction 142). INTEVIA starts every other kind itself.
PLAIN = "plain"


@dataclass(frozen=True)
class Step:
    """One activity a template asks for: its title and the one thing it is about."""

    title: str
    about_kind: str = ""
    about_id: int | None = None


@dataclass(frozen=True)
class Start:
    """A template's answer when a project of its kind is due in a Circle.

    `subject` is the one thing the project is about, in the template's own words, such as
    "constitution-import:42". With the Circle and the template's key it is the project's fixed
    name: the same subject is never started twice. Leave it empty where a Circle has one such
    project at most.
    """

    name: str
    description: str = ""
    subject: str = ""
    leader: models.Identity | None = None
    leader_office: str = ""
    activities: tuple[Step, ...] = ()


class Template:
    """What a template supplies. Subclass it, set `key`, and override what differs.

    The engine calls `due` and `waiting` when a Circle's Service Projects are looked for, and the
    rest when a project made by this template is shown or worked on. Every method has a plain
    answer here, so a template states only what is its own.
    """

    key = ""
    version = 1
    #: What this kind of project is called in a list, such as "Review of your constitution".
    label = ""

    def due(self, circle):
        """A `Start` if a project of this kind should exist in this Circle now, or None."""
        return None

    def waiting(self, circle):
        """One sentence saying what a project of this kind waits for in this Circle, or ""."""
        return ""

    def tells(self, circle, identity):
        """Whether this person is told what a project of this kind waits for in this Circle."""
        return True

    def may_see(self, project, identity):
        """Whether this person may open the project. The engine has already found them a place in the Circle."""
        return True

    def leader(self, project):
        """Who leads now: the named person, or None. A template whose leader holds an office reads the holder here."""
        return project.leader

    def leader_words(self, project):
        """How the leader is named on the page when no person leads, such as "The Chair". "" for none."""
        return ""

    def instructions(self, project):
        """The words at the head of the project's page: what the work is and how it is done."""
        return project.description

    def status_words(self, project):
        """Words for the project's state where the template knows more than the engine, or ""."""
        return ""

    #: The title of the count on the project's page, and the word for what is left to do.
    count_title = "Activities complete"
    left_word = "to do"
    #: What one activity is called in a list, such as "article".
    activity_word = "activity"

    def measures(self, project):
        """More figures for the project's page, each a dictionary as the measure card reads it: title, value, note, tone."""
        return ()

    # The next three are called by the activity's page (box E3). They are named here so that a
    # template written today needs no change when that page lands.

    def may_work(self, activity, identity):
        """Whether this person may take, or be handed, this activity: by default, anyone with a place in the Circle."""
        return has_place(activity.project.circle, identity)

    def may_reopen(self, activity, identity):
        """Whether this person may reopen a completed activity: by default, the project's leader."""
        return leads(activity.project, identity)

    #: Whether a person started it, and may add to it, correct it or stop it.
    by_hand = False
    #: Whether it is kept from the moment it starts, so that it can be stopped and never removed.
    kept = False
    #: Whether an activity given to somebody waits for them to start it or put it back.
    asks_first = False
    #: Whether an activity is free again once its holder has no place here.
    lapses = False

    def may_hand(self, project, identity):
        return leads(project, identity)

    def changed(self, project, kind, by, row=None, to=None):
        """Called by the engine inside each act, after it is recorded: TAKEN, BEGUN, GIVEN, PUT_BACK, FINISHED, REOPENED or STOPPED."""

    #: Whether the engine marks the project complete when its last activity is. A template whose
    #: project is closed some other way, such as by a vote, sets this false.
    closes_itself = True
    #: A template file drawn inside the activity's form in place of the plain fields, or "".
    form_template = ""

    def form_context(self, activity, form):
        """More values for `form_template`."""
        return {}

    def answers(self, activity, form):
        """What is kept in `activity.answers` from a valid form: by default its cleaned values."""
        return dict(form.cleaned_data)

    def found(self, activity):
        """Lines saying what a completed activity found, for its page and its project's list."""
        return ()

    def form(self, activity, data=None):
        """A Django form for the activity's answers, bound to `data` when given, or None for a plain activity."""
        return None

    def settle(self, project):
        """Called before a project is shown: bring its state up to date with anything decided elsewhere, such as a vote."""

    def closing(self, project, identity):
        """The last section of the project's page, where the work is closed some other way than by its last activity.

        None, or a dictionary: `heading`, `lines`, and either `button` with `ready` (the leader's press, sent
        to `send`) or `link_url` with `link_label`.
        """
        return None

    def send(self, project, credential, identity):
        """The press of `closing`'s button. Returns the address to go to, or raises Refused."""
        raise Refused("There is nothing to send. Nothing was changed.")

    def completed(self, project):
        """Called by the engine each time the last open activity of a project is marked complete."""


_templates = {}
_loaded = False


def register(template):
    """Make a template known to the engine. A key is registered once; loading a module twice is harmless."""
    if not template.key:
        raise ValueError("A Service Project template needs a key.")
    known = _templates.get(template.key)
    if known is not None and type(known) is not type(template):
        raise ValueError(f"Two Service Project templates share the key {template.key}.")
    _templates[template.key] = template
    return template


def templates():
    global _loaded
    if not _loaded:
        for name in TEMPLATE_MODULES:
            import_module(name)
        _loaded = True
    return tuple(_templates.values())


class _Retired(Template):
    """Stands behind a project whose template is no longer in the code, so that its page still opens."""


def template_for(project):
    templates()
    found = _templates.get(project.template_key)
    if found is None:
        found = _Retired()
        found.key = project.template_key
    return found


def _start(circle, template, start):
    named = {"circle": circle, "template_key": template.key, "subject": start.subject}
    try:
        with transaction.atomic():
            project = models.ServiceProject.objects.create(
                **named, living_organism_id=circle.parent_organism_id, template_version=template.version,
                name=start.name[:200], description=start.description, leader=start.leader,
                leader_office=start.leader_office)
            models.ServiceProjectActivity.objects.bulk_create([
                models.ServiceProjectActivity(project=project, position=position, title=step.title[:300],
                                              about_kind=step.about_kind, about_id=step.about_id)
                for position, step in enumerate(start.activities, start=1)])
            return project
    except IntegrityError:
        # Someone else looked at the same moment and theirs was kept. There is one project: read it.
        return models.ServiceProject.objects.get(**named)


def _look(circle, start):
    waiting = []
    started = set(models.ServiceProject.objects.filter(circle=circle).values_list("template_key", "subject"))
    for template in templates():
        due = template.due(circle)
        if due is None:
            # A project already here is not said to be waiting, whatever has changed since it started.
            words = "" if any(key == template.key for key, _ in started) else template.waiting(circle)
            if words:
                waiting.append((template, words))
        elif start and (template.key, due.subject) not in started:
            _start(circle, template, due)
    return projects(circle), waiting


def look(circle):
    """Start every project now due in this Circle, once each, and say what the others wait for.

    Returns (projects, waiting): the Circle's projects, oldest first, and one sentence for each
    template that has nothing here yet but will. Safe to call on every page view.
    """
    found, waiting = _look(circle, True)
    return found, [words for _, words in waiting]


def shown(circle, identity, *, start=True):
    """What one person sees in a Circle: (facts for each project they may open, what the others wait for).

    With `start` false nothing is started: for a page fetched ahead of time, or a HEAD request.
    """
    found, waiting = _look(circle, start)
    return ([facts(one) for one in visible(found, identity)],
            [words for template, words in waiting if template.tells(circle, identity)])


def names(people, *, organisation=None):
    """The name INTEVIA shows for each person, by identity id, read now (src/intevia/services/person_names.py)."""
    from src.intevia.services import discussion
    from src.intevia.services.person_names import membership_label_sql, shown_name_sql

    people = sorted({person for person in people if person})
    if not people:
        return {}
    if organisation is not None:
        return {row["id"]: row["name"] for row in discussion._rows(
            f"""SELECT i.id, {membership_label_sql('i.id', 'm.id')} AS name FROM public.core_identity i
                LEFT JOIN public.core_organismmembership m
                  ON m.identity_id=i.id AND m.living_organism_id=%s WHERE i.id=ANY(%s)""", [organisation, people])}
    return {row["id"]: row["name"] for row in discussion._rows(
        f"SELECT i.id, {shown_name_sql('i.id')} AS name FROM public.core_identity i WHERE i.id = ANY(%s)", [people])}


def projects(circle):
    return list(models.ServiceProject.objects.filter(circle=circle).select_related("leader", "circle"))


def project(circle, project_uuid):
    """One project of this Circle, or None. A project is always read through its Circle."""
    return (models.ServiceProject.objects.filter(circle=circle, project_uuid=project_uuid)
            .select_related("leader", "circle").first())


def visible(found, identity):
    """Of these projects, the ones this person may open."""
    return [one for one in found if template_for(one).may_see(one, identity)]


def count(project):
    """(complete, all): how many of the project's activities are complete, of how many."""
    states = list(project.activities.values_list("status", flat=True))
    return sum(1 for state in states if state == ActivityStatus.COMPLETE), len(states)


def leader(project):
    """The person who leads now, or None. Read each time, so a new holder of an office leads at once."""
    return template_for(project).leader(project)


def facts(project):
    """What a list or a page shows for a project: plain values, ready for a template."""
    template = template_for(project)
    template.settle(project)
    done, every = count(project)
    person = template.leader(project)
    gone = person is not None and not has_place(project.circle, person)
    return {
        "project": project, "uuid": project.project_uuid, "name": project.name,
        "kind": template.label, "instructions": template.instructions(project),
        "leader": names([person.pk], organisation=project.living_organism_id).get(person.pk, "") if person is not None else "",
        "leader_words": template.leader_words(project),
        "leader_left": gone,
        "done": done, "all": every, "left": every - done,
        "percent": round(100 * done / every) if every else 0,
        "status": template.status_words(project) or project.get_status_display(),
        "count_title": template.count_title, "left_word": template.left_word, "activity_word": template.activity_word,
        "started_by": "INTEVIA" if project.created_by_id is None else names([project.created_by_id]).get(project.created_by_id, ""),
        "state": project.status,
        "started_at": project.started_at, "ended_at": project.ended_at, "due_at": project.due_at,
        "stopped_at": project.stopped_at, "stopped_why": project.stopped_why,
        "stopped_by": names([project.stopped_by_id]).get(project.stopped_by_id, "") if project.stopped_by_id else "",
        "created_at": project.created_at,
    }


# What a person does to one activity (box E3). Each act is one conditional UPDATE, so two people
# pressing at the same moment cannot both win: the second finds no row to change and is told why.

class Refused(Exception):
    """An act on an activity that cannot be done, with the sentence to show the person."""


def _now():
    from src.intevia.services.clock import database_now
    return database_now()


def has_place(circle, identity):
    """Whether this person has a place in the Circle now, by main's own reader of places."""
    from src.intevia.services import discussion
    if identity is None or getattr(identity, "pk", None) is None:
        return False
    return bool(discussion._rows("""
        SELECT 1 FROM public.core_organismmembership m
         WHERE m.living_organism_id=%s AND m.identity_id=%s
           AND public.circle_place_at(%s, m.id, public.intevia_clock_statement(), public.intevia_clock_statement())""",
                                 [circle.parent_organism_id, identity.pk, circle.pk]))


def people(circle):
    """Everyone with a place in the Circle now, as (identity id, shown name), by name."""
    from src.intevia.services import discussion
    from src.intevia.services.person_names import membership_label_sql
    rows = discussion._rows(f"""
        SELECT m.identity_id AS id, {membership_label_sql('m.identity_id', 'm.id')} AS name FROM public.core_organismmembership m
         WHERE m.living_organism_id=%s
           AND public.circle_place_at(%s, m.id, public.intevia_clock_statement(), public.intevia_clock_statement())""",
                            [circle.parent_organism_id, circle.pk])
    return sorted(((row["id"], row["name"]) for row in rows), key=lambda row: row[1].casefold())


def leads(project, identity):
    """Whether this person leads the project now. Somebody with no place in the Circle leads nothing there."""
    person = leader(project)
    return (person is not None and identity is not None and person.pk == getattr(identity, "pk", None)
            and has_place(project.circle, identity))


def activity(project, activity_uuid):
    return project.activities.filter(activity_uuid=activity_uuid).select_related("holder", "project__circle").first()


def _held_by(row):
    row.refresh_from_db()
    if row.status == ActivityStatus.COMPLETE:
        return "This is already complete."
    if row.holder_id:
        return f"{names([row.holder_id], organisation=row.project.living_organism_id).get(row.holder_id, 'Someone else')} holds this now."
    return "This could not be done. Nothing was changed."


def _running(row):
    """The project's row is held first, so a stop, a completion and every other act take turns (direction 213)."""
    locked = lock(row.project)
    if locked.status == Status.STOPPED:
        raise Refused("This Service Project has been stopped. Nothing was changed.")
    if locked.template_key == "decision":
        row.refresh_from_db()
        row.project = locked


def _begun(project, at):
    models.ServiceProject.objects.filter(pk=project.pk, status=Status.NOT_STARTED).update(
        status=Status.IN_PROGRESS, started_at=at)


@transaction.atomic
def take(row, identity):
    """The person takes an activity nobody holds. If someone else took it first, Refused says who."""
    _running(row)
    if not template_for(row.project).may_work(row, identity):
        raise Refused("You cannot take this. Nothing was changed.")
    at = _now()
    template, free = template_for(row.project), Q(holder__isnull=True)
    if template.lapses and row.holder_id and not has_place(row.project.circle, row.holder):
        free |= Q(holder_id=row.holder_id)
    took = models.ServiceProjectActivity.objects.filter(free, pk=row.pk).exclude(
        status=ActivityStatus.COMPLETE).update(holder=identity, status=ActivityStatus.IN_PROGRESS, started_at=at,
                                               given_by=None, given_at=None, modified_at=at)
    if not took:
        raise Refused(_held_by(row))
    _begun(row.project, at)
    template.changed(row.project, "TAKEN", identity, row)


@transaction.atomic
def hand(row, to, by):
    """The project's leader hands an activity that is not complete to someone who may hold it."""
    _running(row)
    template = template_for(row.project)
    if not template.may_hand(row.project, by):
        raise Refused("Only the person who leads this work can hand it to someone. Nothing was changed.")
    if not template_for(row.project).may_work(row, to):
        raise Refused("That person cannot hold this. Nothing was changed.")
    at = _now()
    waits = template.asks_first and to.pk != by.pk
    handed = models.ServiceProjectActivity.objects.filter(pk=row.pk).exclude(status=ActivityStatus.COMPLETE).update(
        holder=to, status=ActivityStatus.NOT_STARTED if waits else ActivityStatus.IN_PROGRESS,
        started_at=None if waits else at, given_by=by if waits else None, given_at=at if waits else None, modified_at=at)
    if not handed:
        raise Refused(_held_by(row))
    if not waits:
        _begun(row.project, at)
    template.changed(row.project, "GIVEN", by, row, to)


@transaction.atomic
def begin(row, identity):
    """The person an activity was given to starts it."""
    _running(row)
    if not template_for(row.project).may_work(row, identity):
        raise Refused(NO_PLACE)
    at = _now()
    if not models.ServiceProjectActivity.objects.filter(
            pk=row.pk, holder=identity, status=ActivityStatus.NOT_STARTED).update(
                status=ActivityStatus.IN_PROGRESS, started_at=at, modified_at=at):
        raise Refused(_held_by(row))
    _begun(row.project, at)
    template_for(row.project).changed(row.project, "BEGUN", identity, row)


def _mine(row, identity):
    if not template_for(row.project).may_work(row, identity):
        raise Refused(NO_PLACE)
    return models.ServiceProjectActivity.objects.filter(pk=row.pk, holder=identity, status=ActivityStatus.IN_PROGRESS)


NO_PLACE = "You no longer have a place in this Circle, so you cannot change this. Nothing was changed."


@transaction.atomic
def put_back(row, identity):
    """The holder gives up an activity that is not complete. What they saved stays with it, for whoever takes it next."""
    _running(row)
    back = models.ServiceProjectActivity.objects.filter(
        pk=row.pk, holder=identity).exclude(status=ActivityStatus.COMPLETE).update(
            holder=None, status=ActivityStatus.NOT_STARTED, started_at=None, modified_at=_now())
    if not back:
        raise Refused("You do not hold this now, so there is nothing to put back.")
    template_for(row.project).changed(row.project, "PUT_BACK", identity, row)


class Changed(Refused):
    """The activity is not as the page showed it, so the page is drawn again with the latest work."""


CHANGED = ("This has changed since the page you pressed was shown, so nothing you sent was saved. "
           "The latest work is below. Read it, then save again.")


def mark(row):
    """What a page shows of an activity's work, as one value: the page sends it back with the press."""
    kept = json.dumps([row.modified_at.isoformat(), row.holder_id, row.status, row.answers], sort_keys=True)
    return hashlib.sha256(kept.encode()).hexdigest()[:24]


def _as_shown(row, shown, answers=None):
    """Only on the work the page showed (commission 214). Called with the project's row held, so nothing moves after it.
    A second press of the same Save, with the same answers, is no change and is let through."""
    now = models.ServiceProjectActivity.objects.get(pk=row.pk)
    if shown != mark(now) and (answers is None or answers != now.answers):
        raise Changed(CHANGED)


@transaction.atomic
def keep(row, identity, answers, *, shown=None):
    """The holder saves their answers without completing. A page says what it showed; a caller with no page does not."""
    _running(row)
    if shown is not None:
        _as_shown(row, shown, answers)
    if not _mine(row, identity).update(answers=answers, modified_at=_now()):
        raise Refused("Only the person who holds this can change it. Nothing was changed.")


@transaction.atomic
def complete(row, identity, answers, *, shown=None):
    """The holder marks the activity complete. The project's state follows."""
    _running(row)
    if shown is not None:
        _as_shown(row, shown)
    at = _now()
    if not _mine(row, identity).update(answers=answers, status=ActivityStatus.COMPLETE, ended_at=at,
                                       completed_by=identity, modified_at=at):
        raise Refused("Only the person who holds this can complete it. Nothing was changed.")
    project = row.project
    template_for(project).changed(project, "FINISHED", identity, row)
    if not project.activities.exclude(status=ActivityStatus.COMPLETE).exists():
        template = template_for(project)
        if template.closes_itself:
            models.ServiceProject.objects.filter(pk=project.pk).exclude(status__in=(Status.COMPLETE, Status.STOPPED)).update(
                status=Status.COMPLETE, ended_at=at, completed_how=models.ServiceProject.CompletedBy.PERSON,
                completed_by=identity)
        template.completed(project)


@transaction.atomic
def reopen(row, identity):
    """A completed activity is opened again. What was found before is kept in `earlier`, and stays in the form."""
    _running(row)
    row.refresh_from_db()
    if not template_for(row.project).may_reopen(row, identity):
        raise Refused("Only the person who leads this work can reopen it. Nothing was changed.")
    at = _now()
    before = {"answers": row.answers, "completed_by": row.completed_by_id,
              "completed_at": row.ended_at.isoformat() if row.ended_at else None,
              "reopened_by": identity.pk, "reopened_at": at.isoformat()}
    opened = models.ServiceProjectActivity.objects.filter(pk=row.pk, status=ActivityStatus.COMPLETE).update(
        status=ActivityStatus.IN_PROGRESS, ended_at=None, completed_by=None, earlier=[*row.earlier, before],
        modified_at=at)
    if not opened:
        raise Refused("This is not complete, so there is nothing to reopen.")
    models.ServiceProject.objects.filter(pk=row.project_id, status=Status.COMPLETE).update(
        status=Status.IN_PROGRESS, ended_at=None, completed_how="", completed_by=None)
    template_for(row.project).changed(row.project, "REOPENED", identity, row)


def lock(project):
    """Hold the project's row until the transaction ends, so acts on one project take turns (direction 153)."""
    if not transaction.get_connection().in_atomic_block:
        raise Refused("This could not be done just now. Nothing was changed.")
    return models.ServiceProject.objects.select_for_update().get(pk=project.pk)


# A project a person starts by hand: "New Service Project" (direction 142, ruling WE2).

def may_start(circle, identity):
    """Whether this person may start a Service Project in this Circle, by SERVICE's own rule for creating work.

    The rule is main's (src/intevia/services/service_work_authority.py, the decision for CREATE), read at
    source and asked here as one query for each kind of body:

    - an ordinary Circle (`_officer_basis`): an active member with a place there who holds its office, the
      Circle Coordinator, while the Circle is active;
    - a committee, which is a Circle with a mandate (`_reserved_decision`, `_COMMITTEE_CHAIR`): the committee's
      Chair, with a place there, while the mandate is live and the Chair's office is in effect;
    - the Board (`_reserved_decision`, `_BOARD_CHAIR`): its Chair, while the Board is open.

    SERVICE admits no other kind of Circle (`service_work_scope.resolve_circle` requires GENERIC or
    GOVERNANCE), so for the Finance and Operations Circles the rule is his own (ruling WL2, direction 153):
    their Circle Coordinator, found by the special Circles' own rule, `u4j_office`. The Application Circle has no button, because an
    application is a CSA and not a project (WL3).
    """
    return getattr(identity, "pk", None) is not None and bool(starters(circle, identity))


def starters(circle, identity=None):
    """The identity ids of whoever may start work here now, by the rule of `may_start`. With `identity`, that person's or none."""
    from src.intevia.services import discussion
    now, person = "public.intevia_clock_statement()", identity.pk if identity is not None else None
    owner, place = circle.parent_organism_id, circle.pk
    whose = "(%s::bigint IS NULL OR m.identity_id=%s)"
    if circle.kind == "GOVERNANCE":
        rows = discussion._rows(f"""
            SELECT m.identity_id AS person FROM public.core_contextualroleassignment a
              JOIN public.core_organismmembership m ON m.id=a.membership_id
             WHERE a.id=public.cmt_board_chair(%s, {now}, {now}) AND a.circle_id IS NULL AND {whose}
               AND public.cq3_board(%s, {now}, {now})=%s""", [owner, person, person, owner, place])
        return [row["person"] for row in rows]
    if circle.kind in ("FINANCE", "OPERATIONS"):
        # The special Circles have their own rule for who coordinates them, main's `u4j_office` (migration 0146).
        # `circle_current_office` is the ordinary Circle's rule and answers nothing for them (direction 167).
        rows = discussion._rows(f"""
            SELECT m.identity_id AS person FROM public.core_organismmembership m
             WHERE m.living_organism_id=%s AND {whose} AND public.u4j_office(%s, m.identity_id, {now}, {now}) IS NOT NULL""",
                                [owner, person, person, place])
        return [row["person"] for row in rows]
    if circle.kind != "GENERIC":
        return []
    member = f"""m.living_organism_id=%s AND {whose}
           AND public.s015_fold_effective_state('core_livingorganism', m.living_organism_id, {now}, {now})='ACTIVE'
           AND public.s015_fold_effective_state('core_organismmembership', m.id, {now}, {now})='ACTIVE'"""
    if discussion._rows(
            "SELECT 1 FROM public.cmt_mandates c WHERE c.organism_id=%s AND c.circle_id=%s LIMIT 1", [owner, place]):
        rows = discussion._rows(f"""
            SELECT m.identity_id AS person FROM public.core_organismmembership m
              JOIN public.cmt_current(%s, {now}, {now}) c ON c.organism_id=m.living_organism_id AND c.circle_id=%s
              JOIN public.core_contextualroleassignment a ON a.id=public.cmt_chair_at(c.binding, {now}, {now})
             WHERE {member}
               AND a.membership_id=m.id AND a.circle_id=c.circle_id
               AND public.cmt_live(c.binding, {now}, {now})
               AND public.elect_office_effective(a.id, {now}, {now})
               AND public.circle_place_at(c.circle_id, a.membership_id, {now}, {now})""",
                                [place, place, owner, person, person])
        return [row["person"] for row in rows]
    rows = discussion._rows(f"""
        SELECT m.identity_id AS person FROM public.core_organismmembership m
         WHERE {member}
           AND public.circle_effective_state(%s, {now}, {now})='ACTIVE'
           AND public.circle_place_at(%s, m.id, {now}, {now})
           AND public.circle_current_office(%s, m.identity_id, {now}, {now}) IS NOT NULL
         ORDER BY m.id""", [owner, person, person, place, place, place])
    return [row["person"] for row in rows]


class Plain(Template):
    """A project a person started. It is never due of itself, and it is complete when its last activity is."""

    key = PLAIN
    label = "Service Project"
    by_hand = True


register(Plain())


def start_plain(circle, identity, *, key, name, description, leader, due_at, activities=()):
    """Start a project by hand. `key` is the form's own, so a form sent twice makes one project."""
    if not may_start(circle, identity):
        raise Refused("You cannot start a Service Project here. Nothing was recorded.")
    if leader is not None and not has_place(circle, leader):
        raise Refused("The person who leads it must have a place in this Circle. Nothing was recorded.")
    named = {"circle": circle, "template_key": PLAIN, "subject": str(key)}
    try:
        with transaction.atomic():
            project = models.ServiceProject.objects.create(
                **named, living_organism_id=circle.parent_organism_id, template_version=Plain.version, name=name[:200],
                description=description, leader=leader, due_at=due_at, created_by=identity)
            models.ServiceProjectActivity.objects.bulk_create([
                models.ServiceProjectActivity(project=project, position=position, title=title[:300])
                for position, title in enumerate(activities, start=1)])
            return project
    except IntegrityError:
        return models.ServiceProject.objects.get(**named)


@transaction.atomic
def add_activity(project, identity, title, key=None, description=""):
    """The leader, or whoever may start work here, adds one activity to a project a person started.

    `key` is the form's own, so the same form sent twice adds one activity. The activity's own fixed id is made
    from it.
    """
    if not template_for(project).by_hand or not (leads(project, identity) or may_start(project.circle, identity)):
        raise Refused("Only the person who leads this work can add to it. Nothing was changed.")
    locked = models.ServiceProject.objects.select_for_update().get(pk=project.pk)
    if locked.status == Status.STOPPED:
        raise Refused("This Service Project has been stopped. Nothing was changed.")
    if locked.template_key == "decision":
        from core import service_work
        if not service_work.may_add(locked, identity):
            raise Refused("You cannot add an activity to this work now. Nothing was changed.")
    made = uuid5(locked.project_uuid, f"{key}:{title[:300]}") if key else uuid4()
    if locked.activities.filter(activity_uuid=made).exists():
        return
    last = locked.activities.order_by("-position").values_list("position", flat=True).first() or 0
    models.ServiceProjectActivity.objects.create(project=locked, activity_uuid=made, position=last + 1, title=title[:300], description=description)
    models.ServiceProject.objects.filter(pk=project.pk, status=Status.COMPLETE).update(
        status=Status.IN_PROGRESS, ended_at=None, completed_how="", completed_by=None)


# Correct, remove or stop a project a person started (direction 146, ruling WH1).

def may_correct(project, identity):
    """Whether this person may correct, remove or stop this project: its leader, or whoever may start work in its Circle.

    Only a project a person started, and not one that has been stopped. The Board's review is INTEVIA's own.
    """
    return (template_for(project).by_hand and project.status != Status.STOPPED
            and (leads(project, identity) or may_start(project.circle, identity)))


def taken(project):
    """Whether work was done here: an activity is held or complete, or was put back with something kept in it."""
    return template_for(project).kept or project.activities.filter(holder__isnull=False).exists() or project.activities.exclude(
        status=ActivityStatus.NOT_STARTED, answers={}, earlier=[]).exists()


#: The leader as it stands when the correction is recorded. A form that chose nobody new changes nobody.
UNCHANGED = object()


@transaction.atomic
def correct(project, identity, *, name, description, leader, due_at, titles, descriptions=None):
    """Put right the name, what it is for, the leader, the deadline, and the title of any activity nobody has completed.

    `titles` maps an activity's id to its new title. A completed activity's title is left as it was completed.
    """
    locked = models.ServiceProject.objects.select_for_update().get(pk=project.pk)
    if not may_correct(locked, identity):
        raise Refused("You cannot correct this Service Project. Nothing was changed.")
    if locked.template_key == "decision":
        submitted = set(titles) | set(descriptions or {})
        still_open = set(locked.activities.exclude(status=ActivityStatus.COMPLETE).values_list("pk", flat=True))
        if submitted - still_open:
            raise Refused("An activity was completed while this form was open. Nothing was changed.")
        if leader is not UNCHANGED and leader != locked.leader:
            raise Refused("Change who holds the work on its own page. Nothing was changed.")
    if leader is UNCHANGED:
        leader = locked.leader
    elif leader is not None and not has_place(locked.circle, leader):
        raise Refused("The person who leads it must have a place in this Circle. Nothing was changed.")
    models.ServiceProject.objects.filter(pk=locked.pk).update(
        name=name[:200], description=description, leader=leader, due_at=due_at)
    at = _now()
    for row in locked.activities.exclude(status=ActivityStatus.COMPLETE):
        if descriptions is not None and row.pk in descriptions and descriptions[row.pk] != row.description:
            models.ServiceProjectActivity.objects.filter(pk=row.pk).exclude(status=ActivityStatus.COMPLETE).update(
                description=descriptions[row.pk], modified_at=at)
        title = (titles.get(row.pk) or "").strip()
        if title and title != row.title:
            models.ServiceProjectActivity.objects.filter(pk=row.pk).exclude(status=ActivityStatus.COMPLETE).update(
                title=title[:300], modified_at=at)


@transaction.atomic
def remove(project, identity):
    """Remove a project nobody has taken an activity of. Once someone has, it can only be stopped."""
    locked = models.ServiceProject.objects.select_for_update().get(pk=project.pk)
    if not may_correct(locked, identity):
        raise Refused("You cannot remove this Service Project. Nothing was changed.")
    if taken(locked):
        raise Refused("Someone has taken an activity of this Service Project, so it cannot be removed. It can be stopped.")
    locked.activities.all().delete()
    locked.delete()


@transaction.atomic
def stop(project, identity, why):
    """Stop a project work was done under. It stays in the list as Stopped, with who stopped it and why."""
    why = (why or "").strip()
    if not why:
        raise Refused("Say in a few words why it is stopped. Nothing was changed.")
    locked = models.ServiceProject.objects.select_for_update().get(pk=project.pk)
    if not may_correct(locked, identity):
        raise Refused("You cannot stop this Service Project. Nothing was changed.")
    at = _now()
    models.ServiceProject.objects.filter(pk=locked.pk).exclude(status=Status.STOPPED).update(
        status=Status.STOPPED, stopped_at=at, stopped_by=identity, stopped_why=why, ended_at=at)
    template_for(locked).changed(locked, "STOPPED", identity)
