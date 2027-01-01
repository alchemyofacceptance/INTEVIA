"""Work made from a decision: SERVICE's second template (direction 588).

Any trustee starts it from a vote of the Board that carried. A person holds it. One activity on its own is a project
with one activity, shown as one page, so both keep their decision, their laws and their path by the same code.
The database has the last word on who may start it and from which vote (migration 0372).
"""
from django.db import IntegrityError, transaction

from core import models, service_projects, service_work_law
from core.service_projects import ActivityStatus, Refused, Status
from src.intevia.services import cq_reads, discussion
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1

DECISION = "decision"
Step = models.ServiceWorkStep.Kind
#: The Board's offices in the order that people read them (capture ALI).
OFFICES = (("CHAIR", "Chair"), ("VICE_CHAIR", "Vice-Chair"), ("TREASURER", "Treasurer"), ("SECRETARY", "Secretary"))
CARRIED = ("LAW", "PUBLISH_POLICY", "PUBLISH_AND_ADOPT_POLICY", "BUNDLED_BALLOT")
ASKED = "A committee or a Circle has been asked to do this work, and has not answered yet. Nothing was changed."
NOT_HERE = "Work cannot be started from this vote. Nothing was recorded."


def may_open(credential_holder, board, thread):
    """Whether this person may open the result: the rule of the result's own page, asked without its words."""
    query, args = cq_reads.result_scope_query(
        credential_holder, board.parent_organism.organism_id, board.circle_uuid, thread)
    return bool(discussion._rows(query, args))


def on(project):
    return models.ServiceWork.objects.select_related("board__parent_organism", "asked", "given_by").filter(project=project).first()


def visible_many(projects, identity, places):
    if not projects:
        return set()
    work = {row.project_id: row for row in models.ServiceWork.objects.filter(
        project_id__in=[p.pk for p in projects]).select_related("board__parent_organism", "asked")}
    allowed = set()
    pending = []
    # Keep the result's precise admission query, without returning its words.
    for project in projects:
        row = work[project.pk]
        if (project.circle_id, identity.pk) in places:
            allowed.add(project.pk)
        else:
            pending.append((project, row))
    if pending:
        queries, args = [], []
        for project, row in pending:
            query, params = cq_reads.result_scope_query(
                identity, row.board.parent_organism.organism_id, row.board.circle_uuid, row.thread_uuid)
            queries.append(f"SELECT %s::bigint AS project_id WHERE EXISTS ({query})")
            args.extend([project.pk, *params])
        allowed.update(row["project_id"] for row in discussion._rows(" UNION ALL ".join(queries), args))
    remaining = [(p, row.asked) for p, row in pending if p.pk not in allowed and row.asked_id]
    circles = {c.pk: c for _, c in remaining}
    generic = service_projects._generic_starters([c for c in circles.values() if c.kind == "GENERIC"], identity)
    starts = {c.pk for c in circles.values() if
              (bool(generic.get(c.pk)) if c.kind == "GENERIC" else service_projects.may_start(c, identity))}
    allowed.update(p.pk for p, c in remaining if c.pk in starts)
    return allowed


def step(project, kind, by, *, row=None, to=None, circle=None):
    event = models.ServiceWorkStep.objects.create(
        project=project, activity=row, kind=kind, by=by, to=to, circle=circle, at=service_projects._now())
    if kind in (Step.NO, Step.PUT_BACK):
        from core.home_notices import tell
        tell("no" if kind == Step.NO else "back", event.pk)


def leaderless(project):
    """Nobody leads it now: nobody was chosen, the leader put it back, or the leader has no place in this body any more."""
    return not service_projects.has_place(project.circle, project.leader)


def chooses(project, identity):
    """Who INTEVIA asks to choose somebody when nobody leads. This is the one place that says so.

    Carmian's ruling (ALM1): the Chair of the Board, or in a committee or a Circle that has the work, its Chair or
    Coordinator. Anybody with a place there may take it meanwhile.
    """
    if project.status in (Status.COMPLETE, Status.STOPPED) or not leaderless(project):
        return False
    work = on(project)
    if work.asked_id:
        # Its answer comes first, unless nobody there can give one any more.
        return not service_projects.starters(work.asked) and service_projects.may_start(project.circle, identity)
    if work.alone and project.activities.filter(status=ActivityStatus.COMPLETE).exists():
        return False
    if service_projects.has_place(project.circle, work.given_by) and identity.pk == work.given_by_id:
        # The form promises whoever asked a committee or a Circle that they hear of a no. The Chair is asked as well.
        last = project.steps.filter(kind__in=(Step.PUT_BACK, Step.NO, Step.GIVEN, Step.TAKEN)).last()
        if last and last.kind == Step.NO:
            return True
    return service_projects.may_start(project.circle, identity)


class FromDecision(service_projects.WrittenActivity):
    key = DECISION
    label = "Work from a decision"
    by_hand = kept = asks_first = lapses = True
    closes_itself = False

    def may_see(self, project, identity):
        work = on(project)
        return (may_open(identity, work.board, work.thread_uuid) or service_projects.has_place(project.circle, identity)
                or work.asked is not None and service_projects.may_start(work.asked, identity))

    def may_hand(self, project, identity):
        work = on(project)
        if work.asked_id:
            # Whoever asked, or the Chair of the Board, may stop waiting and give it to somebody on the Board.
            return service_projects.has_place(project.circle, identity) and (
                identity.pk == work.given_by_id or service_projects.may_start(project.circle, identity))
        return (service_projects.leads(project, identity) or service_projects.may_start(project.circle, identity)
                or chooses(project, identity))

    def may_reopen(self, activity, identity):
        started = service_projects.may_start(activity.project.circle, identity)
        return started or (not on(activity.project).alone and service_projects.leads(activity.project, identity))

    def changed(self, project, kind, by, row=None, to=None):
        asked = on(project).asked_id
        if asked and kind in ("TAKEN", "GIVEN", "BEGUN") and not (kind == "GIVEN" and on(project).alone):
            raise Refused(ASKED)
        if asked:
            models.ServiceWork.objects.filter(project=project).update(asked=None)
        step(project, kind, by, row=row, to=to)
        if row is not None and (kind in ("TAKEN", "BEGUN", "FINISHED") or kind == "GIVEN" and by.pk == to.pk):
            service_work_law.check(project, row, by, finishing=kind == "FINISHED")
        work = on(project)
        if not work.alone or kind not in ("TAKEN", "BEGUN", "GIVEN", "PUT_BACK"):
            return
        # One activity on its own: whoever holds it leads it.
        holder = {"TAKEN": by, "BEGUN": by, "GIVEN": to, "PUT_BACK": None}[kind]
        models.ServiceProject.objects.filter(pk=project.pk).update(leader=holder)
        now = service_projects._now()
        if kind == "GIVEN":
            models.ServiceWork.objects.filter(pk=work.pk).update(given_by=by, given_at=now,
                                                                 answered_at=now if by.pk == to.pk else None)
        elif kind != "PUT_BACK":
            models.ServiceWork.objects.filter(pk=work.pk).update(answered_at=now)

    def completed(self, project):
        close(project)

service_projects.register(FromDecision())


def close(project):
    """The project is complete when nothing is left to do and no question about a changed law is open."""
    if project.activities.exclude(status=ActivityStatus.COMPLETE).exists() or service_work_law.open_questions(project).exists():
        return
    last = project.activities.order_by("-ended_at").first()
    models.ServiceProject.objects.filter(pk=project.pk).exclude(status__in=(Status.COMPLETE, Status.STOPPED)).update(
        status=Status.COMPLETE, ended_at=service_projects._now(),
        completed_how=models.ServiceProject.CompletedBy.PERSON, completed_by=last.completed_by)


def carried(board, thread, result):
    """Whether this is a vote of this Board that carried, whose doing is left to people. The database asks the same."""
    return bool(discussion._rows("""
        SELECT 1 FROM public.core_cqact r
          JOIN public.core_discboard b ON b.board_uuid=r.board_uuid AND b.organism_id=r.organism_id
          JOIN public.core_circle c ON c.id=b.circle_id AND c.kind='GOVERNANCE'
         WHERE r.act_uuid=%s AND r.thread_uuid=%s AND c.id=%s AND r.operation='SETTLE'
           AND r.facts#>>'{count,kind}'='QUALIFIED' AND coalesce(r.facts->>'event_kind','DECISION')='DECISION'
           AND coalesce(r.facts->>'disposition','APPLIED')='APPLIED' AND NOT coalesce((r.facts->>'restart')::boolean,false)
           AND NOT EXISTS(SELECT FROM public.core_cqact i WHERE i.thread_uuid=r.thread_uuid AND i.board_uuid=r.board_uuid
               AND i.operation='INITIATE' AND i.request ? 'attachment'
               AND NOT coalesce(i.request#>>'{attachment,kind}','')=ANY(%s))""", [result, thread, board.pk, list(CARRIED)]))


def trustee_now(board, identity):
    return service_projects.has_place(board, identity) and bool(discussion._rows(
        "SELECT 1 WHERE public.board_can_act(%s,%s,%s,public.intevia_clock_statement())",
        [board.parent_organism_id, board.pk, identity.pk]))


def may_begin(board, thread, result, identity):
    """The one road that any trustee has: from a carried vote of their own Board, and from nothing else."""
    if not (board.kind == "GOVERNANCE" and trustee_now(board, identity)
            and carried(board, thread, result) and may_open(identity, board, thread)):
        return False
    from core import board_seats
    from uuid import UUID
    key = UUID(str(result))
    return not board_seats._seat_vote_states(
        board.parent_organism, [{"result": key}]).get(key, (False, None))[1]


def current(result):
    """The work of this decision, or None. Work that was stopped and started again is not counted."""
    work = models.ServiceWork.objects.select_related("project__circle", "project__leader").filter(
        result_uuid=result, replaced=False).first()
    return work and work.project


def everybody_reads(thread):
    """Whether every member may read this Topic. Only then is its title offered as the name of the work."""
    return bool(discussion._rows("""SELECT 1 FROM public.core_discthread t JOIN public.disc_categories c USING(category_uuid)
        JOIN public.discp_posts first ON first.thread_uuid=t.thread_uuid AND first.post_number=1
        WHERE t.thread_uuid=%s AND c.access_level<>'COORDINATORS' AND NOT first.coordinator_hidden""", [thread]))


def trustees(board):
    """The Board for a list: the officers in their order with their office, then the other trustees by name."""
    offices = {}
    for row in discussion._rows("""
            SELECT m.identity_id AS person, f.role_code AS code
              FROM public.c2_seat_facts(%s,public.intevia_clock_statement(),public.intevia_clock_statement()) f
              JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id AND a.circle_id IS NULL
              JOIN public.core_organismmembership m ON m.id=f.membership_id
             WHERE f.standing<>'REFUSED' AND f.role_code=ANY(%s)""",
                                [board.parent_organism_id, [code for code, _ in OFFICES]]):
        offices.setdefault(row["person"], []).append(row["code"])
    order = [code for code, _ in OFFICES]
    words = dict(OFFICES)

    def place(row):
        held = sorted(offices.get(row[0], ()), key=order.index)
        return (order.index(held[0]) if held else len(order), row[1].casefold())

    return [(person, ", ".join([name, *(words[code] for code in sorted(offices.get(person, ()), key=order.index))]))
            for person, name in sorted(service_projects.people(board), key=place)]


def _place(project, to, by):
    """Give the lead, or the one activity, at the start."""
    now = service_projects._now()
    work, mine = on(project), to.pk == by.pk
    models.ServiceProject.objects.filter(pk=project.pk).update(leader=to)
    models.ServiceWork.objects.filter(pk=work.pk).update(given_by=by, given_at=now, answered_at=now if mine else None)
    if work.alone:
        project.activities.update(
            holder=to, status=ActivityStatus.IN_PROGRESS if mine else ActivityStatus.NOT_STARTED,
            started_at=now if mine else None, given_by=None if mine else by, given_at=None if mine else now, modified_at=now)
        if mine:
            service_projects._begun(project, now)
    step(project, Step.TAKEN if mine else Step.GIVEN, by, to=None if mine else to)


def _lead(project, identity):
    """The work, held for one act on its lead. Work of one activity is led by whoever holds that activity."""
    locked = service_projects.lock(project)
    if locked.status in (Status.COMPLETE, Status.STOPPED):
        raise Refused("This work has ended. Nothing was changed.")
    if not service_projects.has_place(locked.circle, identity):
        raise Refused(service_projects.NO_PLACE)
    work = on(locked)
    if work.alone:
        raise Refused("This could not be done. Nothing was changed.")
    return locked, work


def _led(project, leader, **changes):
    models.ServiceProject.objects.filter(pk=project.pk).update(leader=leader)
    models.ServiceWork.objects.filter(project=project).update(**changes)


@transaction.atomic
def lead_take(project, identity):
    project, work = _lead(project, identity)
    if work.asked_id or not leaderless(project):
        raise Refused("Somebody leads this work now. Nothing was changed.")
    _led(project, identity, given_by=identity, given_at=service_projects._now(), answered_at=service_projects._now())
    step(project, Step.TAKEN, identity)


@transaction.atomic
def lead_begin(project, identity):
    project, work = _lead(project, identity)
    if project.leader_id != identity.pk or work.answered_at is not None:
        raise Refused("This is not waiting for you now. Nothing was changed.")
    _led(project, identity, answered_at=service_projects._now())
    step(project, Step.BEGUN, identity)


@transaction.atomic
def lead_back(project, identity):
    project, work = _lead(project, identity)
    if project.leader_id != identity.pk:
        raise Refused("You do not lead this now, so there is nothing to put back.")
    _led(project, None)
    step(project, Step.PUT_BACK, identity)


@transaction.atomic
def lead_give(project, identity, to):
    project, work = _lead(project, identity)
    if not template().may_hand(project, identity):
        raise Refused("Only the person who leads this work can give it to somebody. Nothing was changed.")
    if to is None or not service_projects.has_place(project.circle, to):
        raise Refused("Choose somebody who has a place here now. Nothing was changed.")
    now, mine = service_projects._now(), to.pk == identity.pk
    _led(project, to, given_by=identity, given_at=now, answered_at=now if mine else None, asked=None)
    step(project, Step.TAKEN if mine else Step.GIVEN, identity, to=None if mine else to)


# Work that a committee or a Circle is asked to do.

def bodies(organisation):
    """The committees and Circles that can be asked now, as {circle: whoever may answer}. One with nobody to say yes
    is left out."""
    found = {}
    for circle in models.Circle.objects.select_related("parent_organism").filter(
            parent_organism=organisation, kind__in=("GENERIC", "FINANCE", "OPERATIONS")):
        answers = service_projects.starters(circle)
        if answers:
            found[circle] = answers
    return found


def may_ask(project, identity):
    """Whether this person may ask a committee or a Circle now: nobody leads, nothing is under way, and they may choose."""
    work = on(project)
    return (project.circle_id == work.board_id and not work.asked_id and project.status not in (Status.COMPLETE, Status.STOPPED)
            and leaderless(project)
            and not project.activities.exclude(status=ActivityStatus.NOT_STARTED).exists()
            and trustee_now(work.board, identity))


def _ask(project, circle, by):
    now = service_projects._now()
    models.ServiceProject.objects.filter(pk=project.pk).update(leader=None)
    project.activities.exclude(status=ActivityStatus.COMPLETE).update(
        holder=None, given_by=None, given_at=None, status=ActivityStatus.NOT_STARTED, started_at=None, modified_at=now)
    models.ServiceWork.objects.filter(project=project).update(asked=circle, given_by=by, given_at=now, answered_at=None)
    step(project, Step.ASKED, by, circle=circle)
    if service_projects.may_start(circle, by):
        say(project, by, True)  # Whoever asks is the person who answers there.


@transaction.atomic
def ask(project, identity, circle):
    project = service_projects.lock(project)
    if not may_ask(project, identity):
        raise Refused("This work cannot be given to a committee or a Circle now. Nothing was changed.")
    if circle is None or not service_projects.starters(circle):
        raise Refused(NOBODY_THERE)
    _ask(project, circle, identity)


NOBODY_THERE = "This committee or Circle has nobody who can say yes now. Choose again."


@transaction.atomic
def say(project, identity, yes):
    """The Chair or Coordinator of the body that was asked says yes or no. On a yes the work moves there, and they hold it."""
    project = service_projects.lock(project)
    work = on(project)
    if project.status in (Status.COMPLETE, Status.STOPPED) or work.asked is None \
            or not service_projects.may_start(work.asked, identity):
        raise Refused("This is not waiting for your answer now. Nothing was changed.")
    now, there = service_projects._now(), work.asked
    if not yes:
        models.ServiceWork.objects.filter(pk=work.pk).update(asked=None)
        step(project, Step.NO, identity, circle=there)
        return
    models.ServiceProject.objects.filter(pk=project.pk).update(circle=there, leader=identity)
    models.ServiceWork.objects.filter(pk=work.pk).update(asked=None, answered_at=now)
    step(project, Step.YES, identity, circle=there)
    if work.alone:
        project.activities.update(holder=identity, status=ActivityStatus.IN_PROGRESS, started_at=now, modified_at=now)
        service_projects._begun(project, now)
        service_work_law.check(project, project.activities.get(), identity, finishing=False)


def may_add(project, identity):
    return (project.status != Status.STOPPED and not on(project).alone
            and (service_projects.leads(project, identity) or service_projects.may_start(project.circle, identity)))


def template():
    return service_projects._templates[DECISION]


def start(board, thread, result, identity, *, name, about, leader, due_at, activities=None, laws=(), circle=None, objective=None, plans=None):
    """Start the work, resting on `laws`, each by its binding. `activities` is None for one activity, else (name, what to do)
    for each. Two presses make one.
    With `circle`, that committee or Circle is asked, and the work begins with its Chair or Coordinator."""
    if not may_begin(board, thread, result, identity):
        raise Refused(NOT_HERE)
    if circle is not None and not service_projects.starters(circle):
        raise Refused(NOBODY_THERE)
    if circle is None and not trustee_now(board, leader):
        raise Refused("The person you chose has no seat on the Board now. Nothing was recorded.")
    alone = activities is None
    from core import service_plan
    plans = list(plans) if plans is not None else [(None, None)] * (1 if alone else len(activities))
    if len(plans) != (1 if alone else len(activities)) or (alone and any(a or b for a,b in plans)):
        raise Refused("This activity stands on its own.")
    for a,b in plans:
        try:
            service_plan.check_days(a,b)
        except ValueError as error:
            raise Refused(str(error)) from None
    if not alone and not laws:
        raise Refused(service_work_law.ONE_LAW)
    if not alone and not activities:
        raise Refused("A project has at least one activity. Give one a name.")
    try:
        with transaction.atomic():
            before = models.ServiceWork.objects.select_for_update().select_related("project").filter(
                result_uuid=result, replaced=False).first()
            if before is not None:
                if before.project.status != Status.STOPPED:
                    return before.project
                models.ServiceWork.objects.filter(pk=before.pk).update(replaced=True)
            turn = models.ServiceWork.objects.filter(result_uuid=result).count()
            project = models.ServiceProject.objects.create(
                circle=board, living_organism_id=board.parent_organism_id, template_key=DECISION,
                template_version=FromDecision.version, subject=f"{result}:{turn}", name=name[:200],
                description="" if alone else about, grammar=SIMPLE_MARKDOWN_1, due_at=due_at, created_by=identity)
            if not alone:
                from core.objective_work import pin
                pin(project, circle or board, identity, objective)
            models.ServiceWork.objects.create(project=project, result_uuid=result, thread_uuid=thread, board=board,
                                              alone=alone, given_by=identity, given_at=service_projects._now())
            models.ServiceProjectActivity.objects.bulk_create([
                models.ServiceProjectActivity(project=project, position=position, title=title[:300], description=words,
                                              planned_start=plans[position-1][0], planned_finish=plans[position-1][1])
                for position, (title, words) in enumerate([(name, about)] if alone else activities, start=1)])
            service_work_law.keep(project, board.parent_organism.organism_id, laws)
            step(project, Step.STARTED, identity)
            if circle is None:
                _place(project, leader, identity)
            else:
                _ask(project, circle, identity)
            project.refresh_from_db()
            return project
    except IntegrityError as error:
        # Somebody else pressed at the same moment and theirs was kept, or the database refused the vote or the person.
        project = current(result)
        if project is None:
            raise Refused(NOT_HERE) from error
        return project


def _rows_waiting(person):
    """Open work that could wait for this person: led by nobody in a body where they have a place, or
    with a question about a law while they sit on the Board that decided."""
    return [row["id"] for row in discussion._rows("""
        SELECT p.id FROM public.core_serviceproject p
          JOIN public.core_servicework w ON w.project_id=p.id
          JOIN public.core_organismmembership m ON m.living_organism_id=p.living_organism_id AND m.identity_id=%s
          LEFT JOIN public.core_organismmembership l ON l.living_organism_id=p.living_organism_id AND l.identity_id=p.leader_id
         WHERE p.status IN ('NOT_STARTED','IN_PROGRESS')
           AND (EXISTS(SELECT FROM public.core_serviceworkquestion q JOIN public.core_serviceworklaw k ON k.id=q.law_id
                       WHERE k.project_id=p.id AND q.matters IS NULL
                         AND public.circle_place_at(w.board_id,m.id,public.intevia_clock_statement(),public.intevia_clock_statement()))
             OR (w.asked_id IS NOT NULL
                 AND public.circle_place_at(w.asked_id,m.id,public.intevia_clock_statement(),public.intevia_clock_statement()))
             OR public.circle_place_at(p.circle_id,m.id,public.intevia_clock_statement(),public.intevia_clock_statement())
           AND ((NOT w.alone AND EXISTS(SELECT FROM public.core_serviceprojectactivity a
                       LEFT JOIN public.core_organismmembership h ON h.living_organism_id=p.living_organism_id AND h.identity_id=a.holder_id
                       WHERE a.project_id=p.id AND a.status<>'COMPLETE'
                         AND ((a.holder_id IS NOT NULL AND NOT coalesce(public.circle_place_at(p.circle_id,h.id,
                              public.intevia_clock_statement(),public.intevia_clock_statement()),false))
                           OR (a.holder_id IS NULL AND (SELECT t.kind FROM public.core_serviceworkstep t
                               WHERE t.activity_id=a.id ORDER BY t.id DESC LIMIT 1)='PUT_BACK'))))
                OR ((p.leader_id IS NULL OR NOT coalesce(public.circle_place_at(p.circle_id,l.id,
                    public.intevia_clock_statement(),public.intevia_clock_statement()),false)))))
         ORDER BY p.id""", [person.pk])]


def waiting(person, at):
    """What work made from a decision asks of this person, for Home. Each goes when they have answered."""
    from src.intevia.services._record_names import organisation_labels

    from core.demonstration import private_ids
    projects = list(models.ServiceProject.objects.exclude(living_organism_id__in=private_ids(closed=True)).filter(pk__in=_rows_waiting(person)).select_related(
        "living_organism", "circle", "leader", "work__given_by", "work__board", "work__asked"))
    if not projects:
        return []
    labels = organisation_labels(owner_ids={one.living_organism_id for one in projects}, cut=at)
    found = []
    for project in projects:
        work, asked = project.work, []
        if work.asked is not None and service_projects.may_start(work.asked, person):
            asked.append((work.given_by, work.given_at, "Work that your Circle is asked to do: " + project.name, "Say yes or no.", None))
        if chooses(project, person):
            last = project.steps.last()
            asked.append((last.by, last.at, ("Nobody can answer now for the Circle that was asked: " if work.asked_id else
                                             "The answer was no: " if last.kind == Step.NO else "Nobody holds this work now: ") + project.name,
                          "Choose somebody to do it." if work.alone else "Choose somebody to lead it.", None))
        waits = [(by, when, title, line, _where(project, row)) for by, when, title, line, row in asked]
        if not work.alone and not work.asked_id and service_projects.may_start(project.circle, person):
            for row in project.activities.exclude(status=ActivityStatus.COMPLETE).select_related("holder"):
                last = project.steps.filter(activity=row).last()
                if ((row.holder_id and not service_projects.has_place(project.circle, row.holder))
                        or (row.holder_id is None and last and last.kind == Step.PUT_BACK)):
                    last = last or project.steps.last()
                    waits.append((last.by, last.at, "Nobody holds this work now: " + row.title,
                                  "Choose somebody to do it.", _where(project, row)))
        if service_work_law.may_answer(work.board, person) and template().may_see(project, person) and service_work_law.open_questions(project).exists():
            reads = service_work_law.Reader.for_credential(person.credential, project.living_organism.organism_id)
            open_ = [one["question"] for one in reads.questions(project) if one["question"].matters is None]
            waits += [(one.found_by, one.found_at, "A law behind this work has changed: " + project.name,
                       "Say whether the change matters.", _question(project, one)) for one in open_]
        for by, when, title, line, url in waits:
            found.append({"kind": "work", "by": by, "at": when, "title": title, "line": line,
                          "organism_uuid": project.living_organism.organism_id,
                          "organisation": labels[project.living_organism_id][0], "url": url})
    return found


def _question(project, question):
    from django.urls import reverse
    return reverse("service_work_answer", args=[project.living_organism.organism_id, on(project).board.circle_uuid,
                                                project.project_uuid, question.pk])


def _where(project, row=None):
    from django.urls import reverse

    from core.service_work_pages import address
    if row is None:
        return address(project)
    return reverse("service_activity", args=[project.living_organism.organism_id, project.circle.circle_uuid,
                                             project.project_uuid, row.activity_uuid])
