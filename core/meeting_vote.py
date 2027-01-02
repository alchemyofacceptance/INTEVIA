"""Take one ordinary Board Suggestion into preparation at an open meeting."""
from contextlib import contextmanager
from uuid import UUID
from django.db import transaction

from django.db import IntegrityError

from core import board_meetings as meetings, models
from core.meeting_rules import Refused
from src.intevia.services import committee_refresh, cq, discussion as disc

Motion = models.MeetingMotion


@contextmanager
def taking():
    # The whole of taking a motion is one command, which owns its transaction and answers a busy database itself.
    try:
        with cq.command_atomic():
            yield
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if code not in cq.MESSAGES and code not in disc.MESSAGES:
            raise
        raise Refused(cq.MESSAGES.get(code) or disc.MESSAGES[code]) from None
    except (disc.DiscussionUnavailable, disc.DiscussionRefused) as error:
        if getattr(error, "code", None) == committee_refresh.CODE:
            raise Refused(str(error)) from None
        raise Refused("You cannot take this Suggestion at this meeting.") from None


def admit(meeting, person, request_uuid):
    actor = disc._actor(person.credential)
    if actor.pk != person.pk or actor.access_epoch != person.access_epoch:
        raise Refused("Sign in again before taking a motion.")
    cq._lock(str(request_uuid), str(meeting.board.parent_organism.organism_id))
    return actor


def bind(meeting, actor, thread_uuid, version_uuid, request_uuid):
    # Only inside taking(), after admit().
    m = meetings._locked(meeting, actor)
    old = Motion.objects.filter(request_uuid=request_uuid).first()
    if old:
        if (old.meeting_id, old.leader_id, old.actor_epoch, old.thread_uuid, old.version_uuid) != (
                m.pk, actor.pk, actor.access_epoch, thread_uuid, version_uuid):
            raise Refused(cq.MESSAGES["CQ_REQUEST"])
        source = disc._rows(
            """SELECT public.cq_source(b.organism_id,b.board_uuid,%s,'INITIATE',%s,
                      public.intevia_clock_instant()) AS authority
               FROM public.core_discboard b WHERE b.circle_id=%s""",
            [thread_uuid, actor.pk, m.board_id],
        )
        if not source or source[0]["authority"].get("meeting") != str(m.meeting_uuid):
            raise Refused(cq.MESSAGES["CQ_MEETING_LEAD"])
        return old
    from core import first_business
    organisation = m.board.parent_organism
    try:
        first_business.hold(organisation.organism_id, m.board.circle_uuid, thread_uuid)
    except cq.CQRefused as held:
        raise Refused(cq.MESSAGES[held.code]) from None
    row = Motion.objects.create(meeting=m, leader=actor, actor_epoch=actor.access_epoch,
                                thread_uuid=thread_uuid, version_uuid=version_uuid, request_uuid=request_uuid)
    row.refresh_from_db()
    return row


def take(meeting, person, thread_uuid, version_uuid, request_uuid, *, attachment=None):
    if attachment is not None:
        raise Refused(cq.MESSAGES["CQ_MEETING_ORDINARY"])
    if not all(isinstance(k, UUID) for k in (thread_uuid, version_uuid, request_uuid)):
        raise Refused("Choose the Suggestion again.")
    with taking():
        return bind(meeting, admit(meeting, person, request_uuid), thread_uuid, version_uuid, request_uuid)


def catch_up(credential):
    from src.intevia.services.timed_events_cq import wake_meetings
    with transaction.atomic():
        person = disc._actor(credential).pk
    return wake_meetings(person=person)


def _current(motion, person, *, history=False):
    m = meetings._locked(motion.meeting, person)
    row = Motion.objects.select_for_update().get(pk=motion.pk, meeting=m)
    if row.request_uuid != motion.request_uuid:
        raise Refused("Check which motion this is.")
    if not history and not meetings._one("EXISTS(SELECT FROM public.meeting_current WHERE id=%s)", row.pk):
        raise Refused(cq.MESSAGES["CQ_MEETING_BOUND"])
    return m, row


def _review(row):
    result = disc._rows("""SELECT public.meeting_review(h.thread_uuid,public.intevia_clock_statement()) AS review,
        h.phase,h.act_uuid FROM public.cq_phases h WHERE h.thread_uuid=%s""", [row.thread_uuid])[0]
    return dict(result["review"], phase=result["phase"], head=result["act_uuid"])


@transaction.atomic
def clarity(motion, person):
    m, x = _current(motion, person, history=True)
    if meetings._phase(m, meetings.database_now()) == "CLOSED":
        meetings._one("public.meeting_finish(%s)", m.pk)
    receipt = meetings._one("(SELECT receipt FROM public.meeting_returns WHERE motion_id=%s)", x.pk)
    if receipt:
        return dict(phase="WITHDRAWN", head=receipt, returned=True)
    return _review(x)


def _send(x, actor, key, op, args):
    old = disc._rows("SELECT * FROM public.core_cqact WHERE act_uuid=%s", [key])
    args = dict(args, meeting=str(x.meeting.meeting_uuid), motion=str(x.request_uuid))
    if old:
        a = old[0]
        if op == "SETTLE" and a["operation"] == "MEETING_TIE":
            a["operation"] = "SETTLE"
        if (a["thread_uuid"], a["operation"], a["actor_id"], a["actor_epoch"], a["request"]) != (
                x.thread_uuid, op, actor.pk, actor.access_epoch, args):
            raise Refused(cq.MESSAGES["CQ_REQUEST"])
        if not meetings._one("EXISTS(SELECT FROM public.meeting_here_at(%s,public.intevia_clock_instant()) WHERE person=%s)",
                             x.meeting_id, actor.pk):
            raise Refused(cq.MESSAGES["CQ_ROOM"])
        if op in ("PREPARED", "WITHDRAW", "SETTLE") and "tie" not in args:
            meetings._one("public.meeting_motion_lead(%s,%s,%s,public.intevia_clock_instant())",
                          x.meeting_id, actor.pk, x.thread_uuid)
        return key
    disc._rows("""INSERT INTO public.core_cqact
        (act_uuid,organism_id,board_uuid,thread_uuid,operation,actor_id,actor_epoch,received_at,request)
        SELECT %s,organism_id,board_uuid,thread_uuid,%s,%s,%s,public.intevia_clock_statement(),%s::jsonb
        FROM public.core_cqact WHERE act_uuid=%s""",
        [key, op, actor.pk, actor.access_epoch, cq._encoded(args, op), x.request_uuid])
    return key


def _command(motion, person, key, op, args):
    if not isinstance(key, UUID):
        raise Refused("Check the request.")
    try:
        with cq.command_atomic():
            actor = disc._actor(person.credential)
            if actor.pk != person.pk or actor.access_epoch != person.access_epoch:
                raise Refused("Sign in again.")
            cq._lock(str(key), str(motion.meeting.board.parent_organism.organism_id))
            m, x = _current(motion, actor)
            if "tie" not in args and meetings._phase(m, meetings.database_now()) != "OPEN":
                raise Refused(cq.MESSAGES["CQ_ROOM"])
            if "plan" in args:
                _compare(args["plan"], _plan(m, x))
            if op in ("QUESTION", "CONFIRM") and "round" in args:
                saved = disc._rows("SELECT facts->'plan' AS plan FROM public.core_cqact "
                                   "WHERE act_uuid::text=%s AND thread_uuid=%s", [args["round"], x.thread_uuid])
                if not saved or not saved[0]["plan"]:
                    raise Refused(cq.MESSAGES["CQ_ROOM_CHANGED"])
                _compare(saved[0]["plan"], _plan(m, x))
            return _send(x, actor, key, op, args)
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if code not in cq.MESSAGES and code not in disc.MESSAGES:
            raise
        raise Refused(cq.MESSAGES.get(code) or disc.MESSAGES[code]) from None
    except (disc.DiscussionUnavailable, disc.DiscussionRefused):
        raise Refused("Check that you can still act here.") from None


def respond(motion, person, version, request_uuid, action, *, basis=None, round_id=None):
    if action not in ("PREPARED", "CONFIRM", "QUESTION", "CONFLICT", "WITHDRAW"):
        raise Refused("Choose a Clarity action.")
    args = dict(version=str(version))
    if round_id is not None:
        args["round"] = str(round_id)
    if basis is not None:
        args["basis"] = basis
    return _command(motion, person, request_uuid, action, args)


def _plan(m, x):
    from core import meeting_rules
    terms = meeting_rules._current(m.board, meeting_rules.sources(m.board.parent_organism))
    for name, rule in terms.items():
        if rule["blocked"] or rule["agreement"].recorded > m.starts_at:
            raise Refused(f"Check the {name} rule with another trustee before the meeting.")
    return meetings._one("public.meeting_plan(%s,public.intevia_clock_statement())", x.thread_uuid)


def _compare(old, new):
    for field, words in (("version", "The words have"), ("leader", "The leader has"),
                         ("seats", "The Board seats have"), ("arrivals", "Attendance has"),
                         ("eligible", "Who can vote has"), ("proof", "The meeting rules have")):
        if old.get(field) != new.get(field):
            raise Refused(f"{words} changed. Review the motion again.")
    if old != new:
        raise Refused(cq.MESSAGES["CQ_ROOM_CHANGED"])


def preview(motion, person):
    try:
        with transaction.atomic():
            m, x = _current(motion, person)
            state = _review(x)
            if state["phase"] not in ("PREPARATION", "CLARITY"):
                raise Refused(cq.MESSAGES["CQ_MEETING_BOUND"])
            plan = _plan(m, x)
            return dict(previous=str(state["head"]), plan=plan)
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        raise Refused(cq.MESSAGES.get(code, cq.MESSAGES["CQ_ROOM_TERMS"])) from None


def prepare(motion, person, review, request_uuid):
    if not isinstance(review, dict) or not isinstance(review.get("plan"), dict):
        raise Refused(cq.MESSAGES["CQ_ROOM_CHANGED"])
    return _command(motion, person, request_uuid, "PREPARED", review)


def answer(motion, person, ballot, choice, request_uuid):
    if choice not in ("QUALIFIED", "NOT_QUALIFIED", "ABSTAIN"):
        raise Refused(cq.MESSAGES["CQ_CHOICE"])
    return _command(motion, person, request_uuid, "ANSWER", dict(ballot=str(ballot), choice=choice))


def recuse(motion, person, ballot, basis, request_uuid):
    return _command(motion, person, request_uuid, "CONFLICT", dict(ballot=str(ballot), basis=basis))


@transaction.atomic
def ballot_status(motion, person):
    m, x = _current(motion, person)
    rows = disc._rows("""SELECT o.act_uuid AS ballot,o.facts->'version' AS version,h.deadline,
          o.facts#>'{rules,abstention}' AS abstention,
          o.facts->'roster' @> jsonb_build_array(jsonb_build_object('person',%s::bigint)) AS original,
          count(e.person) AS eligible,count(e.choice) AS answered,
          max(e.choice) FILTER(WHERE e.person=%s) AS mine,
          coalesce(bool_or(e.person=%s AND e.choice IS NULL),false)
            AND public.intevia_clock_statement()<h.deadline
            AND EXISTS(SELECT FROM public.meeting_here_at(%s,public.intevia_clock_statement()) WHERE person=%s)
            AS can_answer
        FROM public.cq_phases h JOIN public.core_cqact o USING(act_uuid)
        LEFT JOIN LATERAL public.cq_ballot_entries(h.act_uuid,least(h.deadline,public.intevia_clock_statement())) e ON true
        WHERE h.thread_uuid=%s AND h.phase='VOTING' GROUP BY o.act_uuid,h.deadline""",
        [person.pk, person.pk, person.pk, m.pk, person.pk, x.thread_uuid])
    return rows[0] if rows else None
