from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_datetime

from core import board_meetings as meetings, models
from src.intevia.services import cq_reads, discussion as disc
from src.intevia.services.person_names import board_names


def read(**asked):
    # While the meeting pages are shut, nothing is asked of the database.
    return _read(**asked) if getattr(settings, "INTEVIA_BOARD_MEETINGS", False) else None


@transaction.atomic
def _read(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid=None, motion_id=None, returns_only=False):
    if not models.MeetingMotion.objects.filter(thread_uuid=thread_uuid).exists():
        return None
    actor = disc._actor(credential)
    try:
        board = cq_reads._scope(actor, organism_uuid, circle_uuid, thread_uuid, include_reply_grant=True)
    except disc.DiscussionUnavailable:
        return None
    if not board["thread_audience"] or not board["can_read_replies"] or board["circle_kind"] != "GOVERNANCE":
        return None
    motions = models.MeetingMotion.objects.select_related("meeting").filter(thread_uuid=thread_uuid)
    if motion_id is not None:
        motions = motions.filter(pk=motion_id)
    motion = motions.order_by("-recorded", "-pk").first()
    if not motion:
        return None
    meeting = motion.meeting
    if not disc._rows("""SELECT 1 FROM public.core_discboard b
        JOIN public.discp_posts p ON p.thread_uuid=%s AND p.post_number=1
        WHERE b.board_uuid=%s AND b.circle_id=%s AND NOT p.author_hidden AND NOT p.coordinator_hidden
        AND NOT EXISTS(SELECT FROM public.core_removedtext g WHERE g.kind='POST' AND g.version_uuid=p.version_uuid)
        AND public.meeting_trustee(b.circle_id,%s,public.intevia_clock_statement())""",
        [thread_uuid, board["board_uuid"], meeting.board_id, actor.pk]):
        return None
    if returns_only:
        return _returns(thread_uuid, meeting.board_id)
    head = disc._rows("""SELECT h.phase,h.act_uuid FROM public.cq_phases h
        JOIN public.core_cqact a USING(act_uuid) WHERE h.thread_uuid=%s
        AND a.facts->>'meeting'=%s""", [thread_uuid, str(meeting.meeting_uuid)])
    if not head and motion_id is not None:
        head = disc._rows("SELECT 'WITHDRAWN' AS phase,receipt AS act_uuid FROM public.meeting_returns WHERE motion_id=%s",
                          [motion.pk])
    if not head:
        return None
    head = head[0]
    if result_uuid is not None and (head["phase"] != "RESULT" or head["act_uuid"] != result_uuid):
        return None
    return _path(meeting, motion, head, board["board_uuid"])


def _returns(thread, board_id):
    rows = disc._rows("""SELECT m.title,x.recorded,r.ended_at FROM public.meeting_returns r
        JOIN public.core_meetingmotion x ON x.id=r.motion_id
        JOIN public.core_boardmeeting m ON m.id=r.meeting_id
        WHERE r.thread_uuid=%s AND m.board_id=%s ORDER BY r.ordinal DESC""", [thread, board_id])
    path = []
    for row in rows:
        path.append(dict(at=row["ended_at"], strong="The Suggestion came back to the Board.",
                         note=f'{row["title"]} ended before a vote opened.'))
        path.append(dict(at=row["recorded"], strong=f'The Suggestion went to {row["title"]}.'))
    return path


def _path(meeting, motion, head, board):
    acts = disc._rows("""SELECT operation,actor_id,effective_at, facts->>'version' AS version,
        facts#>>'{plan,leader,person}' AS leader, facts#>'{plan,proof,casting,evidence,citations}' AS citations,
        (SELECT jsonb_agg(jsonb_build_object('id',clause->'id','number',clause->'number'))
         FROM jsonb_array_elements(facts#>'{plan,proof,casting,evidence,source,clauses}') clause) AS clauses,
        facts->>'reason' AS reason, facts->'casting_record' AS casting
        FROM public.core_cqact WHERE thread_uuid=%s AND board_uuid=%s
        AND operation IN ('PREPARED','QUESTION','CONFIRM','OPEN_VOTE','WITHDRAW','SETTLE')
        AND facts->>'meeting'=%s
        ORDER BY ordinal""", [motion.thread_uuid, board, str(meeting.meeting_uuid)])
    end = models.BoardMeetingClose.objects.filter(meeting=meeting).first()
    limit = meeting.starts_at + timedelta(hours=12)
    ended = end.closed_at if end else limit if meetings.database_now() >= limit else None
    roster = end.snapshot if end else meetings._roster(meeting, ended) if ended else None
    arrivals = list(models.BoardMeetingHere.objects.filter(meeting=meeting, confirmed_at__isnull=False)
                    .order_by("confirmed_at", "pk"))
    people = {a.identity_id for a in arrivals} | {motion.leader_id}
    if roster:
        people.update(roster["present"])
        if roster.get("leader"):
            people.add(roster["leader"]["person"])
    for act in acts:
        if act["leader"]:
            people.add(int(act["leader"]))
        if act["casting"]:
            people.add(act["casting"]["holder"])
    names = board_names(people, organisation=meeting.board.parent_organism_id)
    path = []

    def add(at, strong, **more):
        path.append(dict(at=at, strong=strong, **more))

    add(motion.recorded, f"{names[motion.leader_id]} took the motion to the meeting.", event="TAKEN")
    for arrival in arrivals:
        if not ended or arrival.confirmed_at <= ended:
            add(arrival.confirmed_at, f"{names[arrival.identity_id]} was confirmed present.", event="PRESENT")
        if arrival.gone_at and (not ended or arrival.gone_at <= ended):
            add(arrival.gone_at, f"{names[arrival.identity_id]} left the meeting.", event="GONE")
    returned = False
    questions = set()
    clauses = []
    for a in acts:
        op, at = a["operation"], a["effective_at"]
        key = (a["actor_id"], a["version"])
        if op == "PREPARED":
            add(at, "Clarity began on the proposed wording.")
        elif op == "QUESTION":
            questions.add(key)
            add(at, "A trustee raised a question.")
        elif op == "CONFIRM" and key in questions:
            questions.remove(key)
            add(at, "The trustee who asked confirmed the wording was clear.")
        elif op == "OPEN_VOTE":
            add(at, f"The vote opened. {names[int(a['leader'])]} led the meeting.")
            ids = {row["clause"] for row in a["citations"] or []}
            clauses = [str(c["number"]) for c in a["clauses"] or [] if c["id"] in ids]
        elif op == "WITHDRAW":
            returned = a["reason"] == "MEETING_ENDED"
            if returned:
                add(ended or at, "The Suggestion came back to the Board.")
            add(ended if a["reason"] == "MEETING_ENDED" and ended else at,
                "The meeting ended. No vote opened." if a["reason"] == "MEETING_ENDED"
                else "The motion was withdrawn. No vote opened.")
        elif op == "SETTLE":
            result = cq_reads._result(board, motion.thread_uuid, head["act_uuid"])
            count = result["count"]
            figures = (f'{count["qualified"]} For, {count["not_qualified"]} Against, '
                       f'{count["participated"] - count["qualified"] - count["not_qualified"]} abstained.')
            add(parse_datetime(result["closed_at"]), "Voting ended.", note=figures)
            cast = a["casting"]
            if cast:
                named = result["reporting_rule"]["value"] == "NAMED"
                if cast["direction"]:
                    who = names[cast["holder"]] if named else "The casting vote"
                    direction = "For" if cast["direction"] == "QUALIFIED" else "Against"
                    words = f"{who} decided {direction}."
                else:
                    words = {"EXPIRED": "The time for the casting vote ended unused.",
                             "LOST_AUTHORITY": "The person lost the right to cast the deciding vote.",
                             "EARLIER_ANSWER": "An earlier answer barred another vote."}[cast["reason"]]
                add(parse_datetime(cast["at"]), words, note=", ".join("Clause " + c for c in clauses))
            add(result["effective_at"], "Result published.", sentences=[result["markdown"]])
    if ended:
        lead = roster.get("leader")
        attendees = ", ".join(names[p] for p in roster["present"]) or "Nobody"
        add(ended, "Meeting ended", event="END", sentences=[
            f'{names[lead["person"]]} led at the close.' if lead else "There was no leader at the close.",
            f"Trustees present at the close · {attendees}."])
    pending = head["phase"] == "AWAITING_CAST" or (head["phase"] == "VOTING" and bool(ended))
    if pending:
        cut = disc._rows("""SELECT (facts->>'closed_at')::timestamptz AS cut
                            FROM public.core_cqact WHERE act_uuid=%s""", [head["act_uuid"]])[0]["cut"]
        add(cut or ended, "Count pending")
    path.reverse()
    path.sort(key=lambda row: row["at"], reverse=True)
    return dict(title=meeting.title, phase=head["phase"], ended=ended, path=path, pending=pending, returned=returned)
