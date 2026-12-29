"""What the election pages read: the rule a constitution gives for a Board office, its open vacancy and call."""

import json
from datetime import timedelta

from django.db import IntegrityError, transaction

from src.intevia.services import cq, elections
from src.intevia.services import discussion as disc

OPEN_PHASES = ("PREPARATION", "CLARITY", "VOTING")


@transaction.atomic
def office_rules(*, credential, organism_uuid, code, section="elections"):
    actor = disc._actor(credential)
    owner = cq._read_owner(actor, organism_uuid)
    return disc._rows("""SELECT l.binding AS binding_uuid,v.id AS version_id,v.version_number,j.key AS provision,j.value AS rule
        FROM public.core_livingorganism lo
        CROSS JOIN LATERAL public.l_laws_at(lo.organism_id,public.intevia_clock_statement(),public.intevia_clock_statement()) l
        JOIN public.core_libraryresourceversion v ON v.id=l.version
        CROSS JOIN LATERAL (SELECT public.elect_document(v.content)->%s AS entries) d
        CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(d.entries)='object' THEN d.entries ELSE '{}'::jsonb END) j
        WHERE lo.id=%s AND NOT l.inherited AND l.class_name IN ('ARTICLE','BYLAW')
        AND jsonb_typeof(j.value)='object' AND j.value->>'type'='OFFICE' AND j.value->>'place'=%s
        ORDER BY l.binding,j.key""", [section, owner, code])


def vacancy_rules(*, credential, organism_uuid, code):
    """What the constitution in force says about filling a vacancy in this office, clause by clause."""
    return office_rules(credential=credential, organism_uuid=organism_uuid, code=code, section="vacancies")


@transaction.atomic
def calls(*, credential, organism_uuid, code):
    """The elections of one office, read together at one moment: the one still open (nominations, Clarity or voting)
    and the Topic of the latest one, open or ended. Either is None where there is none. For a member of the
    organisation."""
    actor = disc._actor(credential)
    owner = cq._read_owner(actor, organism_uuid)
    rows = disc._rows("""SELECT i.thread_uuid,i.effective_at,
            EXISTS(SELECT FROM public.cq_phases h WHERE h.thread_uuid=i.thread_uuid AND h.phase=ANY(%s)) AS is_open
        FROM public.core_cqact i
        WHERE i.organism_id=%s AND i.operation='INITIATE' AND i.request->'attachment'->>'kind'='ELECTION'
        AND i.request->'attachment'->'spec'->>'place'=%s
        ORDER BY i.ordinal DESC""", [list(OPEN_PHASES), owner, code])
    return next((row for row in rows if row["is_open"]), None), rows[0]["thread_uuid"] if rows else None


def open_call(*, credential, organism_uuid, code, circle_uuid=None):
    """The Topic of an election for this office that is still in nominations, Clarity or voting, or None."""
    called = calls(credential=credential, organism_uuid=organism_uuid, code=code)[0]
    if called and circle_uuid:
        try:
            current = nominations(credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                                  thread_uuid=called["thread_uuid"])
        except disc.DiscussionUnavailable:
            return called
        if current:
            called["unfinished"] = current["open"] and any(r["unfinished"] for r in current["rows"])
            shared = [r for r in current["rows"] if r["shared"] and not r["withdrawn"]]
            called["shared"] = bool(shared)
            called["withdraw_closed"] = all(r.get("withdraw_closed") for r in shared)
    return called


def one_at_a_time(*, credential, organism_uuid, code):
    """Locks the person and then the organisation until the caller's transaction ends, and gives ``calls`` as it
    stands then. Whoever opens an election asks this first, so of two presses at one moment the second sees the first
    one's election. Call it inside a transaction."""
    disc._actor(credential)
    disc._lock_registered_organism("default", organism_uuid)
    return calls(credential=credential, organism_uuid=organism_uuid, code=code)


def open_vacancy(*, credential, organism_uuid, code):
    """The latest recorded vacancy of this office that nobody has yet filled, or None."""
    rows = [row for row in elections.vacancies(credential=credential, organism_uuid=organism_uuid)
            if row["kind"] == "OFFICE" and row["place"] == code and row["filled_by"] is None]
    return rows[-1] if rows else None


@transaction.atomic
def plan(*, credential, organism_uuid, circle_uuid, proposal):
    """Ask the election's own planner what this call would be, and read the voting settings it will use.

    Nothing is written. A plan carrying ``code`` is a refusal, with its sentence in ``reason``.
    """
    actor = disc._actor(credential)
    owner = cq._read_owner(actor, organism_uuid)
    try:
        with transaction.atomic():
            rows = disc._rows("""SELECT public.elect_plan(b.organism_id,b.board_uuid,%s::jsonb,public.intevia_clock_statement()) AS plan,
                public.cq_settings(b.organism_id) AS settings
                FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
                WHERE b.organism_id=%s AND c.circle_uuid=%s""", [json.dumps(proposal), owner, circle_uuid])
    except IntegrityError as error:
        cq.translate_refusal(error)
    if not rows:
        raise disc.DiscussionUnavailable()
    return rows[0]


@transaction.atomic
def nominations(*, credential, organism_uuid, thread_uuid, circle_uuid=None):
    """Every nomination in this election's Topic, the reader's own standing in it, and who may be nominated.

    A reader who cannot read the Topic gets DiscussionUnavailable. A Topic that carries no election gets None.
    """
    from src.intevia.services import cq_reads
    from src.intevia.services.person_names import membership_label_sql, vote_member_label_sql

    actor = disc._actor(credential)
    admission = cq_reads._scope(actor, organism_uuid, circle_uuid, thread_uuid, discussion_read=True)
    if not admission["thread_audience"]:
        raise disc.DiscussionUnavailable()
    head = disc._rows("""SELECT i.organism_id,b.circle_id,
          public.elect_plan(i.organism_id,i.board_uuid,i.request->'attachment',public.intevia_clock_statement()) AS plan,
          (SELECT h.phase FROM public.cq_phases h WHERE h.thread_uuid=i.thread_uuid LIMIT 1) AS phase,
          (SELECT h.deadline FROM public.cq_phases h WHERE h.thread_uuid=i.thread_uuid LIMIT 1) AS deadline,
          public.cq_settings(i.organism_id) AS settings,i.effective_at AS called_at,public.intevia_clock_statement() AS now,
          public.disc_office(i.organism_id,b.circle_id,%s,public.intevia_clock_statement()) IS NOT NULL AS holds_office,
          (SELECT identity_id FROM public.core_identity WHERE id=%s) AS reader
        FROM public.core_cqact i JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
        WHERE i.operation='INITIATE' AND i.thread_uuid=%s AND i.board_uuid=%s
        AND i.request->'attachment'->>'kind'='ELECTION'""", [actor.pk, actor.pk, thread_uuid, admission["board_uuid"]])
    if not head:
        return None
    election = head[0]
    plan = election["plan"]
    # The phase can lag behind the clock: once the deadline has passed main takes no nomination (migration 0193).
    election["open"] = election["phase"] == "PREPARATION" and election["now"] < election["deadline"]
    # Main opens no vote before the rule's notice has run from the call (migration 0184).
    notice = election["called_at"] + timedelta(days=plan["notice_days"]) if plan.get("notice_days") else None
    election["voting_from"] = notice if notice and election["phase"] in ("PREPARATION", "CLARITY") else None
    # A withdrawal that ended the vote on it (finding 74): the ballot whose slate held this very nomination was settled as
    # changed, after the nominee withdrew in the election or on the very office proposal that the slate names.
    ended = """EXISTS(SELECT FROM public.core_cqact s JOIN public.core_cqact o ON o.act_uuid::text=s.request->>'ballot'
            AND o.thread_uuid=s.thread_uuid
          CROSS JOIN LATERAL jsonb_array_elements(o.facts->'slate') c
          WHERE s.thread_uuid=n.thread_uuid AND s.operation='SETTLE' AND s.actor_id=p.id
            AND s.facts->'count'->>'kind'='NO_DECISION_SLATE_CHANGED' AND c->>'nomination'=n.act_uuid::text
            AND (EXISTS(SELECT FROM public.core_cqact w WHERE w.thread_uuid=n.thread_uuid AND w.operation='ELECT_WITHDRAW'
                   AND w.request->>'nomination'=n.act_uuid::text AND w.ordinal<s.ordinal)
              OR EXISTS(SELECT FROM public.core_officeappointmentconsent k
                   JOIN public.core_contextualroleassignment a ON a.id=k.assignment_id
                   WHERE a.assignment_uuid::text=c->>'assignment' AND k.action='WITHDRAW' AND k.actor_id=p.id
                     AND greatest(k.effective_at,k.recorded_at)<=s.effective_at)))"""
    election["rows"] = disc._rows(f"""SELECT n.act_uuid AS nomination,(n.facts->>'person')::uuid AS person,
          n.facts->>'statement' AS statement,
          coalesce(n.facts->>'assignment',(SELECT c.facts->>'assignment' FROM public.core_cqact c
            WHERE c.operation='ELECT_CONSENT' AND c.request->>'nomination'=n.act_uuid::text
            ORDER BY c.ordinal LIMIT 1))::uuid AS assignment,
          coalesce((n.facts->>'self_consent')::boolean,false) AS stood,n.effective_at,
          {vote_member_label_sql("p.id", "n.organism_id", "n.board_uuid")} AS name,
          {vote_member_label_sql("n.actor_id", "n.organism_id", "n.board_uuid")} AS nominated_by,
          EXISTS(SELECT FROM public.core_cqact c WHERE c.operation='ELECT_CONSENT'
                 AND c.request->>'nomination'=n.act_uuid::text) AS accepted,
          EXISTS(SELECT FROM public.core_cqact w WHERE w.operation='ELECT_WITHDRAW'
                 AND w.request->>'nomination'=n.act_uuid::text) AS withdrawn,{ended} AS ended_vote,
          (SELECT identity_id FROM public.core_identity WHERE id=n.actor_id) AS nominator,
          (SELECT {vote_member_label_sql("s.actor_id", "s.organism_id", "s.board_uuid")} FROM public.core_cqact s WHERE s.operation='ELECT_SECOND'
            AND s.request->>'nomination'=n.act_uuid::text ORDER BY s.ordinal LIMIT 1) AS seconded_by
        FROM public.core_cqact n JOIN public.core_organismmembership m ON m.id=(n.facts->>'member')::bigint
        JOIN public.core_identity p ON p.id=m.identity_id
        WHERE n.thread_uuid=%s AND n.operation='ELECT_NOMINATE' ORDER BY n.ordinal""", [thread_uuid])
    # During voting the writer accepts only a nomination on the open ballot, before its deadline.
    # An accepted name without a required second, for example, is not on that ballot.
    if election["phase"] == "VOTING":
        live = {entry["nomination"] for entry in disc._rows("""
            SELECT candidate->>'nomination' AS nomination
              FROM public.cq_phases h JOIN public.core_cqact o USING(act_uuid)
              CROSS JOIN LATERAL jsonb_array_elements(o.facts->'slate') candidate
             WHERE h.thread_uuid=%s AND h.phase='VOTING' AND h.deadline>public.intevia_clock_statement()
            """, [thread_uuid])}
        for row in election["rows"]:
            row["withdraw_closed"] = str(row["nomination"]) not in live
    # A pre-0320 office act may have committed alone. Only a unique citation can speak for
    # a nomination. Never lend a later answer to an earlier election of the same person.
    assignments = [r["assignment"] for r in election["rows"] if r["assignment"]]
    offices = {}
    if assignments:
        offices = {r["assignment"]: r for r in disc._rows("""
            SELECT a.assignment_uuid AS assignment,
                (SELECT count(*) FROM public.core_cqact x WHERE x.organism_id=%s
                 AND x.operation IN ('ELECT_NOMINATE','ELECT_CONSENT')
                 AND x.facts->>'assignment'=a.assignment_uuid::text) AS uses,
                (SELECT k.action FROM public.core_officeappointmentconsent k
                 WHERE k.assignment_id=a.id AND greatest(k.effective_at,k.recorded_at)<=public.intevia_clock_statement()
                 ORDER BY k.ordinal DESC LIMIT 1) AS answer
            FROM public.core_contextualroleassignment a WHERE a.assignment_uuid=ANY(%s)
            """, [election["organism_id"], assignments])}
    for row in election["rows"]:
        office = offices.get(row["assignment"], {})
        row["shared"] = office.get("uses", 1) > 1
        action = None if row["shared"] else office.get("answer")
        row["withdrew_consent"] = action == "WITHDRAW"
        # The office recorded that the nominee left, and the election did not: only the nominee can finish that.
        row["half_left"] = action in ("DECLINE", "WITHDRAW") and not row["withdrawn"] and not row["ended_vote"]
        row["withdrawn"] = row["withdrawn"] or row["ended_vote"] or row["half_left"]
        row["unfinished"] = (action == "CONSENT" and not row["stood"]
                             and not row["accepted"] and not row["withdrawn"])
    election["on_body"] = plan.get("route") != "CQ_GOVERNANCE_CIRCLE" or bool(disc._rows(
        """SELECT 1 FROM public.core_circleparticipation t JOIN public.core_organismmembership m ON m.id=t.membership_id
            WHERE t.circle_id=%s AND m.identity_id=%s AND t.effective_at<=public.intevia_clock_statement()
            AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id
              AND e.effective_at<=public.intevia_clock_statement())""", [plan.get("circle"), actor.pk]))
    election["people"] = []
    election["role"] = None
    if "code" not in plan:
        election["people"] = disc._rows(f"""SELECT p.identity_id AS person,m.membership_uuid,{membership_label_sql("p.id", "m.id")} AS name
            FROM public.core_organismmembership m JOIN public.core_identity p ON p.id=m.identity_id
            JOIN public.auth_user u ON u.id=p.credential_id
            WHERE m.living_organism_id=%s AND p.access_state='active' AND u.is_active
            AND public.disc_member_state(m.living_organism_id,p.id,public.intevia_clock_statement())='ACTIVE'
            AND (NOT %s OR EXISTS(SELECT FROM public.core_circleparticipation t WHERE t.circle_id=%s AND t.membership_id=m.id
              AND t.effective_at<=public.intevia_clock_statement() AND NOT EXISTS(
                SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id
                AND e.effective_at<=public.intevia_clock_statement())))
            ORDER BY 3,1""", [election["organism_id"], bool(plan.get("participation_required")), plan.get("circle")])
        if plan.get("role_id") is not None:
            role = disc._rows("SELECT role_uuid FROM public.core_organismroledefinition WHERE id=%s", [plan["role_id"]])
            election["role"] = role[0]["role_uuid"] if role else None
    return election


def _may_vote(owner, board_uuid, thread, actor, ballot_uuid, choice):
    """Ask the writer's own checks whether this reader's vote would be taken now. Nothing is written."""
    from uuid import uuid4

    scope = [owner, board_uuid, thread, "ANSWER"]
    args = json.dumps({"ballot": str(ballot_uuid), "choice": choice})
    try:
        with transaction.atomic():
            disc._rows(
                "SELECT public.cq_source(%s,%s,%s,%s,%s,public.intevia_clock_statement()) IS NOT NULL AND "
                "public.cq_ballot_facts(%s,%s,%s,%s,%s,%s::jsonb,%s,public.intevia_clock_statement()) IS NOT NULL AS allowed",
                scope + [actor.pk] + scope + [uuid4(), args, actor.pk])
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if code not in cq.MESSAGES and code not in disc.MESSAGES:
            raise
        return False
    return True


@transaction.atomic
def ballot(*, credential, organism_uuid, thread_uuid, circle_uuid=None):
    """This Topic's election ballot: its candidates, whether the reader has voted or may, and its result.

    No choice and no voter's name is read: an election's receipts carry neither (ELECT-04). None before a ballot.
    """
    from src.intevia.services import cq_reads

    actor = disc._actor(credential)
    scope = dict(credential=credential, organism_uuid=organism_uuid, thread_uuid=thread_uuid, circle_uuid=circle_uuid)
    try:
        status = cq_reads.vote_status(**scope)
    except disc.DiscussionUnavailable:
        return None
    if status.get("ballot") is None:
        return {"phase": status["phase"], "result": status.get("result"), "slate": [], "effect": None}
    if status.get("event_kind") != "ELECTION":
        return None
    status["slate"] = elections.slate(**scope)
    facts = disc._rows("""SELECT o.organism_id,o.board_uuid,o.facts->'rules' AS rule,
        coalesce((o.facts->'rules'->>'abstention')::boolean,false) AS abstention
        FROM public.core_cqact o WHERE o.act_uuid=%s""", [status["ballot"]])[0]
    status["abstention"] = facts["abstention"]
    status["rule"] = facts["rule"]
    status["may_vote"] = False
    status["effect"] = None
    if status["phase"] == "VOTING" and status.get("own_receipt") is None and status["slate"]:
        choice = str(status["slate"][0]["person"]) if len(status["slate"]) > 1 else "QUALIFIED"
        status["may_vote"] = _may_vote(facts["organism_id"], facts["board_uuid"], thread_uuid, actor, status["ballot"], choice)
    if status.get("result_uuid") is not None:
        record = cq_reads.implementation_record(**scope, result_uuid=status["result_uuid"])
        effect = (record or {}).get("effect")
        if effect and effect.get("implementation"):
            status["effect"] = elections.authorising_result(credential=credential, organism_uuid=organism_uuid,
                                                            event_uuid=effect["implementation"])
    return status
