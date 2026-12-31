"""The Board's Clarity record. Read it only inside an admitted Topic."""

import json
from types import SimpleNamespace
from uuid import UUID, uuid5

from django.db import transaction
from django.utils.crypto import salted_hmac

from src.intevia.services import cq, cq_reads, discussion as disc
from src.intevia.services.person_names import vote_name_sql

STEPS = ("PROCEED", "EXTEND", "CLOSE")


def has_page(vote, thread):
    """A direct ballot, an old journey and an election have no new Clarity record."""
    if not vote or vote.get("body_kind") != "BOARD" or not vote.get("board_clarity"):
        return False
    if vote["phase"] == "CLARITY":
        return True
    return vote["phase"] in ("VOTING", "RESULT", "CLOSED", "WITHDRAWN") and bool(disc._rows(
        """SELECT 1 FROM public.cq_round_acts WHERE thread_uuid=%s AND facts->>'phase'='CLARITY' LIMIT 1""",
        [thread]))


# The stable phase reader returns the complete response record for a withdrawal
# without changing any answer. This is a projection only. No command is sent.
# Past the response deadline the same record comes from the due projection.
# After Clarity, take the frozen facts from the opening/ending act, not today's seats.
_RECORD = """
WITH stage AS (
 SELECT h.*, b.circle_id, i.facts AS initial, head.effective_at, w.operation='EXTEND' AS extended,
        (w.facts->>'deadline')::timestamptz AS end_time,
        public.disc_member_state(h.organism_id,%(reader)s,%(at)s) AS standing,
        public.disc_board_place_ok(h.organism_id,b.circle_id,%(reader)s,%(at)s)
        AND EXISTS(SELECT FROM public.core_circleparticipation p
           JOIN public.core_organismmembership m ON m.id=p.membership_id
           WHERE p.circle_id=b.circle_id AND p.seat_id IS NOT NULL AND m.identity_id=%(reader)s
             AND greatest(p.effective_at,p.received_at,p.recorded_at)<=%(at)s
             AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=p.id
                AND greatest(e.received_at,e.recorded_at,e.effective_at)<=%(at)s)) AS seated,
        CASE WHEN h.phase='CLARITY' THEN
          public.cq_phase_facts(h.organism_id,h.board_uuid,h.thread_uuid,
            CASE WHEN %(at)s>=h.response_deadline THEN 'RESPONSE_DUE' ELSE 'WITHDRAW' END,
            jsonb_build_object('window',h.act_uuid),%(reader)s,%(at)s)
          ELSE last_record.facts END AS record, last_record.effective_at AS ended
 FROM public.cq_round_phases h JOIN public.core_discboard b USING(board_uuid)
 JOIN public.cq_round_acts head ON head.act_uuid=h.act_uuid
 JOIN public.cq_round_acts i ON i.thread_uuid=h.thread_uuid AND i.operation='INITIATE'
 JOIN LATERAL (SELECT operation,facts FROM public.cq_round_acts
     WHERE thread_uuid=h.thread_uuid AND facts->>'phase'='CLARITY' AND ordinal<=h.ordinal
     ORDER BY ordinal DESC LIMIT 1) w ON true
 LEFT JOIN LATERAL (SELECT facts,effective_at FROM public.cq_round_acts
     WHERE thread_uuid=h.thread_uuid AND ordinal<=h.ordinal AND facts ? 'responses'
       AND facts ? 'clarity_board_total' AND operation IN ('PROCEED','OPEN_VOTE','CLOSE','WITHDRAW','NO_BALLOT')
     ORDER BY ordinal LIMIT 1) last_record ON h.phase<>'CLARITY'
 WHERE h.thread_uuid=%(thread)s AND h.board_uuid=%(board)s AND h.phase=%(phase)s
   AND head.effective_at=%(effective)s AND i.facts->>'board_clarity_rule'='SEATED_QUESTIONS'
   AND (i.facts#>>'{settings,clarity_gate}')::boolean
)
SELECT extended, end_time, ended,
       (SELECT max(a.ordinal) FROM public.cq_round_acts a WHERE a.thread_uuid=stage.thread_uuid) AS revision,
       (initial#>>'{settings,cdpt_percent}')::int AS chosen, (initial#>>'{settings,clarity_days}')::int AS days,
       standing IN ('ACTIVE','PROBATIONARY') AS counts,
       seated AND standing='ACTIVE' AS named,
       CASE WHEN standing IN ('ACTIVE','PROBATIONARY') THEN (record->>'clarity_board_total')::int END AS total,
       CASE WHEN standing IN ('ACTIVE','PROBATIONARY') THEN
            coalesce(record->>'clarity_required',record->>'required')::int END AS needed,
       CASE WHEN standing IN ('ACTIVE','PROBATIONARY') THEN
           (SELECT count(*) FROM jsonb_array_elements(record->'responses') r
            WHERE r->>'response' IN ('AUTHOR_CLEAR','CONFIRMED')) END AS clear,
       CASE WHEN standing IN ('ACTIVE','PROBATIONARY') THEN jsonb_array_length(record->'open_questions') END AS asked,
       CASE WHEN seated AND standing='ACTIVE' THEN record->'responses' END AS responses,
       CASE WHEN seated AND standing='ACTIVE' THEN record->'open_questions' END AS questions
FROM stage WHERE record ? 'responses'
"""


def _names(board, thread, at, reader, responses, questions):
    """Return the display names and links to replies, never the reasons for conflicts."""
    people = [r["member"]["person"] for r in responses]
    replies = {q["member"]["person"]: uuid5(UUID(q["question"]), "clarity-question-reply") for q in questions}
    rows = disc._rows(f"""
        SELECT i.id, {vote_name_sql("i.id", "b.organism_id", "b.board_uuid")} AS name,
               public.disc_office(b.organism_id,b.circle_id,i.id,%s)->>'as' AS office,
               p.creation_act,p.post_uuid
        FROM public.core_identity i CROSS JOIN public.core_discboard b
        LEFT JOIN public.core_discpost p ON p.thread_uuid=%s AND p.author_id=i.id
             AND p.creation_act=ANY(%s::uuid[])
        WHERE b.board_uuid=%s AND i.id=ANY(%s::bigint[])""",
        [at, thread, list(replies.values()), board["board_uuid"], people])
    by_id = {r["id"]: r for r in rows}
    groups = {key: [] for key in ("questions", "clear", "silent", "earlier", "excluded")}
    for response in responses:
        person = response["member"]["person"]
        row = by_id[person]
        group = {"QUESTION_UNCONFIRMED": "questions", "NO_CONFIRMATION": "silent",
                 "EARLIER_WORDING": "earlier", "NOT_ELIGIBLE": "excluded",
                 "AUTHOR_CLEAR": "clear", "CONFIRMED": "clear"}[response["response"]]
        entry = {"name": row["name"], "you": person == reader, "chair": row["office"] == "CHAIR"}
        if group == "questions" and person in replies and row["creation_act"] == replies[person]:
            entry["post"] = row["post_uuid"]
        groups[group].append(entry)
    for entries in groups.values():
        entries.sort(key=lambda entry: entry["name"].casefold())
    return groups, by_id.get(reader, {}).get("office"), next((r["id"] for r in rows if r["office"]), None)


@transaction.atomic
def read(credential, organisation, circle, thread, posts):
    """Repeat the Topic vote grant. Only active Board places receive the named register."""
    vote = cq.board_topic_vote(credential=credential, organism_uuid=organisation,
                               circle_uuid=circle, thread_uuid=thread)
    if not has_page(vote, thread):
        raise disc.DiscussionUnavailable()
    actor = disc._actor(credential)
    board = cq_reads._scope(actor, organisation, circle, thread, discussion_read=True)
    if not board["thread_audience"] or board["circle_kind"] != "GOVERNANCE":
        raise disc.DiscussionUnavailable()
    at = vote["read_at"]
    records = disc._rows(_RECORD, dict(reader=actor.pk, at=at, thread=thread, board=board["board_uuid"],
                                      phase=vote["phase"], effective=vote["effective_at"]))
    if not records:
        raise disc.DiscussionUnavailable()
    record, = records
    revision = record.pop("revision")
    responses, questions = record.pop("responses"), record.pop("questions")
    if record["named"]:
        groups, office, leader = _names(board, thread, at, actor.pk, responses, questions)
        record.update(groups=groups, office=office)
        if vote["phase"] == "CLARITY" and leader == actor.pk:
            record["office_steps"] = [k for k in STEPS if k in vote.get("clarity_actions", ())]
        elif vote["phase"] == "CLARITY" and leader:
            # This is an explanation for other trustees, never a command grant.
            record["office_steps"] = [step for step in STEPS if cq._vote_command_allowed(
                board, thread, SimpleNamespace(pk=leader), step, {}, at)]
    if vote["phase"] == "CLARITY" and any(k in vote.get("clarity_actions", ()) for k in STEPS):
        # A question, declaration or departure can change the decision without
        # changing the window. Bind the preview to the record, not the ticking clock.
        reply_ids = {str(q["post"]) for q in record.get("groups", {}).get("questions", []) if "post" in q}
        visible = [(p["post_uuid"], p.get("version_uuid"), p.get("markdown")) for p in posts
                   if str(p.get("post_uuid")) in reply_ids and not p.get("hidden") and not p.get("care_guidance")]
        snapshot = [thread, revision, record, responses, questions, visible, vote["clarity_window"], vote["clarity_version"],
                    vote["deadline"], vote["response_deadline"], vote["clarity_actions"],
                    vote["read_at"] >= vote["deadline"]]
        record["stamp"] = salted_hmac("board-clarity", json.dumps(snapshot, default=str, sort_keys=True),
                                      algorithm="sha256").hexdigest()
    return vote, record
