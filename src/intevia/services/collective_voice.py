"""The Collective voice of a Board decision: the reasons, in the body's voice, and the thoughts gathered for them.

The database decides who may write (``cv_standing``, migration 0373). This module asks it and never decides for itself.
A thought is read here only for the writer of the reasons, and no query here joins a thought to an answer.
"""
import hashlib
import secrets
from uuid import UUID, uuid4

from django.db import IntegrityError, transaction

from src.intevia.services import cq_reads
from src.intevia.services import discussion as disc
from src.intevia.services.person_names import seat_vote_title_sql

LINES = (("DECIDED", "What we decided"), ("WHY", "Why"))
# The two further lines of a critical decision (capture CU1).
FURTHER = (("SET_ASIDE", "What we considered and set aside"), ("AGAIN_IF", "We would look at this again if"))


def lines_of(tier):
    return LINES + FURTHER if tier == "CRITICAL" else LINES


def tally(result_uuid):
    """Count the result's ticks if they are not counted yet, and say whether it is critical and how. The count is
    made here, after the result and outside any vote; the ticks are deleted in the same act (migration 0375)."""
    disc._rows("SELECT public.cv_tally(%s)", [result_uuid])
    row = disc._rows("""SELECT public.cv_critical(%s) AS how,
        (SELECT jsonb_build_object('ticks', y.ticks, 'cast', y.votes_cast) FROM public.core_decisiontally y WHERE y.result_uuid=%s) AS count,
        (SELECT u.raised_at FROM public.core_decisionraise u WHERE u.result_uuid=%s) AS raised_at""", [result_uuid] * 3)[0]
    count = row["count"] or {}
    if isinstance(count, str):
        import json
        count = json.loads(count)
    return {"how": row["how"], "ticks": count.get("ticks"), "cast": count.get("cast"), "raised_at": row["raised_at"]}


def counted(found):
    ticks, cast = found["ticks"], found["cast"]
    if ticks is None or not cast:
        return None
    return f"{ticks} of the {cast} trustee{'' if cast == 1 else 's'} who voted marked {'it' if found['how'] else 'this decision'} critical"


def how_critical(found):
    if found["how"] == "VOTES":
        return counted(found) + "."
    if found["how"] == "RAISED":
        # The same words as the result's history: who raised it did the Chair's part, and may not be the Chair.
        return "The person doing the Chair’s part raised it."
    return None
LIMIT = 999
# What the writer is asked is LINES. A reader is told whose words the first line holds, for the Board voted on others.
FIRST_LINE = {"CHAIR": "In the Chair's words", "CHAIRS_PART": "In the writer's words", "TRUSTEE": "In a trustee's words"}
WRITTEN_BY = {
    "CHAIR": "Written by the Board's Chair after the vote.",
    "CHAIRS_PART": "Written for the Board while it had no Chair.",
    "TRUSTEE": "Written by a trustee, because the Chair had declared an interest.",
}
WHO = {"CHAIR": "The Board's Chair wrote them.", "CHAIRS_PART": "They were written for the Board while it had no Chair.",
       "TRUSTEE": "A trustee wrote them, because the Chair had declared an interest."}


class Refused(Exception):
    def __init__(self, problems):
        super().__init__("refused")
        self.problems = problems


class Stale(Exception):
    pass


def offered(circle_id):
    return disc._rows("SELECT public.cv_offered(%s) AS yes", [circle_id])[0]["yes"]


def _decided(result_uuid):
    rows = disc._rows("SELECT * FROM public.cv_decided(%s)", [result_uuid])
    return rows[0] if rows else None


def _admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid):
    record = cq_reads.result_post(credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                                  thread_uuid=thread_uuid, result_uuid=result_uuid, governance_only=True)
    found = _decided(result_uuid)
    if found is None or found["thread"] != UUID(str(thread_uuid)):
        raise disc.DiscussionUnavailable()
    return record, found


_VERSIONS = """
        SELECT r.id, r.version, r.standing, r.tier, r.recorded_at,
               EXISTS(SELECT FROM public.core_livingorganismevent e WHERE e.event_uuid=r.id
                      AND e.evidence_reference='voice-later:'||r.id) AS linked_later,
               EXISTS(SELECT FROM public.core_removedtext g WHERE g.kind='VOICE' AND g.version_uuid=r.id) AS removed,
               (SELECT a.again_on FROM public.core_decisionlookagain a WHERE a.reasons_id=r.id) AS again_on,
               (SELECT jsonb_object_agg(l.kind, l.words) FROM public.core_decisionreasonsline l WHERE l.reasons_id=r.id) AS words
          FROM public.core_decisionreasons r WHERE r.result_uuid=%s ORDER BY r.version DESC"""


def versions(result_uuid):
    return _lined(disc._rows(_VERSIONS, [result_uuid]))


def _lined(rows):
    for row in rows:
        words = row.pop("words") or {}
        row["lines"] = [{"kind": kind, "label": label, "words": words.get(kind, "")} for kind, label in lines_of(row["tier"])]
    return rows


def for_many(results):
    # What for_page gives, for many results in two reads, without the count of ticks, which no list of decisions shows.
    if not results:
        return {}
    keys = {"result": ("uuid", list(results))}
    decided = {str(row["each_result"]) for row in disc._rows_each("SELECT * FROM public.cv_decided(%s)", [disc.Each("result")], keys)}
    rows = {}
    for row in _lined(disc._rows_each(_VERSIONS, [disc.Each("result")], keys)):
        rows.setdefault(str(row.pop("each_result")), []).append(row)
    return {result: _page(sorted(rows.get(result, []), key=lambda row: -row["version"]), None, None)
            for result in map(str, results) if result in decided}


@transaction.atomic
def standing(credential, result_uuid):
    actor = disc._actor(credential)
    return disc._rows("SELECT public.cv_standing(%s,%s,public.intevia_clock_statement()) AS standing",
                      [result_uuid, actor.pk])[0]["standing"]


def for_page(result_uuid, *, may_write_url=None):
    """What the decision's page shows. The caller has admitted its reader to the result already."""
    found = _decided(result_uuid)
    if found is None:
        return None
    return _page(versions(result_uuid), tally(result_uuid), may_write_url)


def _page(rows, critical, may_write_url):
    if not rows:
        return {"lines": None, "waiting": "The reasons have not been recorded yet.", "write_url": may_write_url,
                "write_label": "Record the reasons", "versions": [], "critical": critical}
    now = rows[0]
    lines = [dict(line, label=FIRST_LINE[now["standing"]]) if line["kind"] == "DECIDED" else line for line in now["lines"]]
    return {"lines": None if now["removed"] else lines, "removed": now["removed"],
            "written_by": WRITTEN_BY[now["standing"]], "write_url": may_write_url,
            "write_label": "Correct the reasons", "versions": rows, "critical": critical,
            "again_on": None if now["removed"] else now["again_on"]}


def path_rows(rows):
    last = len(rows)
    return [{"at": row["recorded_at"],
             "strong": "The reasons were recorded" if row["version"] == 1 else f"The reasons were corrected · Version {row['version']}",
             "sentences": [WHO[row["standing"]]] + (["Its words were removed on a privacy request."] if row["removed"] else []),
             "note": "Shown above" if index == 0 and last > 1 and not row["removed"] else ""}
            for index, row in enumerate(rows)]


@transaction.atomic
def draft(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid):
    """The writer's page: who they write as, and the words as they stand. Anybody else gets nothing."""
    record, found = _admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid)
    as_what = standing(credential, result_uuid)
    if as_what is None:
        raise disc.DiscussionUnavailable()
    rows, critical = versions(result_uuid), tally(result_uuid)
    return {"record": record, "standing": as_what, "versions": rows, "after": rows[0]["version"] if rows else 0,
            "critical": critical, "tier": "CRITICAL" if critical["how"] else "NORMAL",
            "may_raise": not rows and not critical["how"] and as_what in ("CHAIR", "CHAIRS_PART"),
            "ballot": found["ballot"], "recorded_at": found["recorded_at"], "thoughts": thoughts_for_writer(found, rows)}


def _clean(words):
    return "\n".join(line.rstrip() for line in str(words or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()


@transaction.atomic
def record(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid, request_uuid, after, words, again_on=None):
    """Append one version of the reasons. The same request twice makes one version; a second writer's stale form makes none."""
    _, found = _admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid)
    actor = disc._actor(credential)
    disc._rows("SELECT pg_advisory_xact_lock(hashtextextended('cv:'||%s::text, 373))", [str(result_uuid)])
    # Once reasons are recorded the tier cannot change, so a repeated press is read by the same lines as the first.
    tier = "CRITICAL" if tally(result_uuid)["how"] else "NORMAL"
    wanted = lines_of(tier)
    cleaned = {kind: _clean(words.get(kind)) for kind, _ in wanted}
    done = disc._rows("SELECT id, result_uuid, writer_id FROM public.core_decisionreasons WHERE request_uuid=%s", [request_uuid])
    if done:
        if done[0]["result_uuid"] != UUID(str(result_uuid)) or done[0]["writer_id"] != actor.pk:
            raise disc.DiscussionUnavailable()
        saved = disc._rows("SELECT kind, words FROM public.core_decisionreasonsline WHERE reasons_id=%s", [done[0]["id"]])
        kept = disc._rows("SELECT again_on FROM public.core_decisionlookagain WHERE reasons_id=%s", [done[0]["id"]])
        if ({row["kind"]: row["words"] for row in saved} != cleaned
                or tier == "CRITICAL" and str(kept[0]["again_on"] if kept else "") != str(again_on or "").strip()):
            raise Stale()
        return done[0]["id"]
    as_what = disc._rows("SELECT public.cv_standing(%s,%s,public.intevia_clock_statement()) AS standing",
                         [result_uuid, actor.pk])[0]["standing"]
    if as_what is None:
        raise disc.DiscussionUnavailable()
    problems = {kind: ("Write this line." if not text else f"Use at most {LIMIT} characters.")
                for kind, text in cleaned.items() if not text or len(text) > LIMIT}
    day = None
    if tier == "CRITICAL" and str(again_on or "").strip():
        from datetime import date
        try:
            day = date.fromisoformat(str(again_on).strip())
        except ValueError:
            problems["AGAIN_ON"] = "Choose a date, or leave it empty."
        else:
            if day <= disc._rows("SELECT (public.intevia_clock_statement() AT TIME ZONE 'UTC')::date AS today")[0]["today"]:
                problems["AGAIN_ON"] = "Choose a date after today, or leave it empty."
    if problems:
        raise Refused(problems)
    last = disc._rows("SELECT id, version FROM public.core_decisionreasons WHERE result_uuid=%s ORDER BY version DESC LIMIT 1",
                      [result_uuid])
    if (last[0]["version"] if last else 0) != after:
        raise Stale()
    new, keys = uuid4(), {kind: secrets.token_hex(32) for kind, _ in wanted}
    marks = [hashlib.sha256(f"{keys[kind]}\n{kind}\n{cleaned[kind]}".encode()).hexdigest() for kind, _ in wanted]
    fingerprint = hashlib.sha256("\n".join([str(result_uuid), str(after + 1), *marks]).encode()).hexdigest()
    try:
        with transaction.atomic():
            disc._rows("""INSERT INTO public.core_decisionreasons
                (id, request_uuid, result_uuid, organism_id, circle_id, thread_uuid, version, previous_id, writer_id, standing,
                 tier, fingerprint, recorded_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,public.intevia_clock_statement())""",
                       [new, request_uuid, result_uuid, found["organism"], found["circle"], found["thread"], after + 1,
                        last[0]["id"] if last else None, actor.pk, as_what, tier, fingerprint])
            if day is not None and not looked(result_uuid):
                disc._rows("INSERT INTO public.core_decisionlookagain (reasons_id, result_uuid, again_on, why) VALUES (%s,%s,%s,'')",
                           [new, result_uuid, day])
            for kind, _ in wanted:
                disc._rows("""INSERT INTO public.core_decisionreasonsline (id, reasons_id, kind, words, fingerprint_key)
                              VALUES (%s,%s,%s,%s,%s)""", [uuid4(), new, kind, cleaned[kind], keys[kind]])
            disc._rows("SELECT public.cv_link(%s)", [new])
            forget_thoughts(found["ballot"])
    except IntegrityError:
        raise disc.DiscussionUnavailable() from None
    return new


def forget_thoughts(ballot_uuid):
    disc._rows("DELETE FROM public.core_ballotthought WHERE ballot_uuid=%s", [ballot_uuid])


def waiting_for(identity_id):
    """Home: the decisions whose reasons this person may write now and nobody has written."""
    return disc._rows("""
        SELECT a.act_uuid AS result, a.thread_uuid AS thread, a.recorded_at AS at, lo.organism_id AS org, c.circle_uuid AS circle,
               __TITLE__ AS title
          FROM public.core_organismmembership m
          JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
          JOIN public.core_cqact a ON a.organism_id=lo.id AND a.operation='SETTLE' AND a.recorded_at>=public.cv_since()
          JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
          JOIN public.core_circle c ON c.id=b.circle_id
          JOIN public.core_discthread t ON t.thread_uuid=a.thread_uuid
         WHERE m.identity_id=%s AND m.state='ACTIVE'
           AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=lo.id AND d.closed IS NOT NULL)
           AND EXISTS(SELECT FROM public.cv_decided(a.act_uuid))
           AND NOT EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.result_uuid=a.act_uuid)
           -- A vote that only confirmed what stood already asks nobody for its reasons. Its own page still takes them.
           AND NOT EXISTS(SELECT FROM public.core_boardconfirmationitem k WHERE k.thread_uuid=a.thread_uuid)
           AND public.cv_standing(a.act_uuid, m.identity_id, public.intevia_clock_statement()) IS NOT NULL
         ORDER BY a.recorded_at DESC""".replace("__TITLE__", seat_vote_title_sql("t.thread_uuid", "t.title")), [identity_id])


# The thoughts (capture CH1). One place for each answer still with Carmian (direction 585).
THOUGHT_WHERE_ONLY_TOTALS_ARE_REPORTED = True
TOTALS_SENTENCE = "Your thought can show how you voted, so write only what you are content for the Chair to read."


def sweep_thoughts():
    """Delete the thoughts whose time has ended: no decision came of the vote, or nobody wrote the reasons in time.
    And count, then delete, the ticks of every ballot that has its result."""
    disc._rows("""SELECT public.cv_tally(s.act_uuid) FROM public.core_cqact s WHERE s.operation='SETTLE'
                   AND EXISTS(SELECT FROM public.core_ballottick k WHERE k.ballot_uuid::text=s.request->>'ballot')""")
    disc._rows("""
        DELETE FROM public.core_ballotthought t USING public.core_cqact s
         WHERE s.operation='SETTLE' AND s.request->>'ballot'=t.ballot_uuid::text
           AND (NOT EXISTS(SELECT FROM public.cv_decided(s.act_uuid))
                OR s.recorded_at + make_interval(days => public.cv_thought_days()) <= public.intevia_clock_statement())""")


@transaction.atomic
def thought_for(credential, thread_uuid):
    """The reader's own thought on this Topic's vote, where they may write one now; else None. It reads no answer."""
    actor = disc._actor(credential)
    sweep_thoughts()
    rows = disc._rows("""
        SELECT b.act_uuid AS ballot, b.facts#>>'{reporting_rule,value}'='TOTALS_ONLY' AS totals_only,
               (SELECT to_jsonb(t) FROM public.core_ballotthought t WHERE t.ballot_uuid=b.act_uuid AND t.writer_id=%s) AS mine,
               EXISTS(SELECT FROM public.core_ballottick k WHERE k.ballot_uuid=b.act_uuid AND k.voter_id=%s) AS ticked,
               (SELECT s.act_uuid FROM public.core_cqact s WHERE s.operation='SETTLE' AND s.request->>'ballot'=b.act_uuid::text) AS result
          FROM public.core_cqact b
         WHERE b.thread_uuid=%s AND b.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
           AND public.cv_thought_open(b.act_uuid, %s)
         ORDER BY b.ordinal DESC LIMIT 1""", [actor.pk, actor.pk, thread_uuid, actor.pk])
    if not rows or (rows[0]["totals_only"] and not THOUGHT_WHERE_ONLY_TOTALS_ARE_REPORTED):
        return None
    mine = rows[0]["mine"] or {}
    if isinstance(mine, str):
        import json
        mine = json.loads(mine)
    # The two further answers are for somebody who ticked, and for everybody once the decision is critical.
    critical = tally(rows[0]["result"])["how"] if rows[0]["result"] else None
    return {"ballot": rows[0]["ballot"], "words": mine.get("words", ""), "sent": bool(mine),
            "set_aside": mine.get("set_aside", ""), "again_if": mine.get("again_if", ""), "again_on": mine.get("again_on") or "",
            "further": "You marked this decision critical." if rows[0]["ticked"] and not critical
                       else "This decision is critical." if critical else None,
            "caution": TOTALS_SENTENCE if rows[0]["totals_only"] else None}


def write_thought(*, credential, thread_uuid, words, set_aside="", again_if="", again_on="", ballot_uuid=None):
    """Keep, change or take back the reader's own thought. It is its own request and its own transaction: whatever
    happens here, no vote is read, changed or waited for. Returns "kept", "gone", "long" or "shut"."""
    text, aside, again = _clean(words), _clean(set_aside), _clean(again_if)
    if max(len(text), len(aside), len(again)) > LIMIT:
        return "long"
    day = None
    if str(again_on or "").strip():
        from datetime import date
        try:
            day = date.fromisoformat(str(again_on).strip())
        except ValueError:
            return "date"
    try:
        with transaction.atomic():
            open_now = thought_for(credential, thread_uuid)
            if open_now is None:
                return "shut"
            if ballot_uuid is not None and str(open_now["ballot"]) != str(ballot_uuid):
                return "shut"
            disc._rows("SELECT pg_advisory_xact_lock(hashtextextended('cv-thought:'||%s::text,373))", [open_now["ballot"]])
            actor = disc._actor(credential)
            if not disc._rows("SELECT public.cv_thought_open(%s,%s) AS yes", [open_now["ballot"], actor.pk])[0]["yes"]:
                return "shut"
            if not open_now["further"] and (aside or again or day is not None):
                return "further"
            if not (text or aside or again or day is not None):
                disc._rows("DELETE FROM public.core_ballotthought WHERE ballot_uuid=%s AND writer_id=%s", [open_now["ballot"], actor.pk])
                return "gone"
            disc._rows("""INSERT INTO public.core_ballotthought (id, ballot_uuid, writer_id, words, set_aside, again_if, again_on)
                          VALUES (%s,%s,%s,%s,%s,%s,%s)
                          ON CONFLICT (ballot_uuid, writer_id) DO UPDATE SET words=EXCLUDED.words, set_aside=EXCLUDED.set_aside,
                                 again_if=EXCLUDED.again_if, again_on=EXCLUDED.again_on""",
                       [uuid4(), open_now["ballot"], actor.pk, text, aside, again, day])
            return "kept"
    except (IntegrityError, disc.DiscussionUnavailable):
        return "shut"


def thoughts_for_writer(found, rows):
    """The thoughts for whoever writes the reasons: words only, in no order. The caller has checked that it is them."""
    if rows:
        return None
    sweep_thoughts()
    # Each question is drawn in its own random order, so that one person's three answers cannot be read across.
    groups = []
    for column, label in (("words", "What should the Board remember?"), ("set_aside", "What did we consider and set aside?"),
                          ("again_if", "When should we look at this again?")):
        said = [row["said"] for row in disc._rows(
            f"SELECT t.{column} AS said FROM public.core_ballotthought t WHERE t.ballot_uuid=%s AND btrim(t.{column})<>'' ORDER BY random()",
            [found["ballot"]])]
        if column != "words" and not tally_how(found):
            continue
        if said:
            groups.append({"label": label, "said": said})
    dates = [row["day"] for row in disc._rows(
        "SELECT DISTINCT t.again_on AS day FROM public.core_ballotthought t WHERE t.ballot_uuid=%s AND t.again_on IS NOT NULL ORDER BY 1",
        [found["ballot"]])] if tally_how(found) else []
    writers = disc._rows("SELECT count(*) AS n FROM public.core_ballotthought t WHERE t.ballot_uuid=%s", [found["ballot"]])[0]["n"]
    return {"groups": groups, "dates": dates, "writers": writers} if writers else None


def tally_how(found):
    row = disc._rows("SELECT public.cv_critical(s.act_uuid) AS how FROM public.core_cqact s WHERE s.operation='SETTLE' AND s.request->>'ballot'=%s",
                     [str(found["ballot"])])
    return row[0]["how"] if row else None


def tick(identity_id, ballot_uuid):
    """Keep a trustee's tick beside a ballot. Its own transaction, before the answer's and apart from it: whatever
    happens here, the caller goes on to the vote. A tick from somebody who then does not vote is never counted."""
    try:
        with transaction.atomic():
            disc._rows("""INSERT INTO public.core_ballottick (id, ballot_uuid, voter_id) VALUES (%s,%s,%s)
                          ON CONFLICT (ballot_uuid, voter_id) DO NOTHING""", [uuid4(), ballot_uuid, identity_id])
    except Exception:  # A tick must never stand in the way of a vote.
        return False
    return True


@transaction.atomic
def raise_to_critical(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid):
    """The Chair raises a decision to critical. The database checks that it is the Chair's part, and that nothing lowers it."""
    _admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid)
    actor = disc._actor(credential)
    try:
        with transaction.atomic():
            disc._rows("""INSERT INTO public.core_decisionraise (result_uuid, raised_by_id, raised_at)
                          VALUES (%s,%s,public.intevia_clock_statement())""", [result_uuid, actor.pk])
    except IntegrityError:
        raise disc.DiscussionUnavailable() from None


@transaction.atomic
def remove_words(reasons_uuid, *, request, at):
    """Empty the words of one version of a decision's reasons, on a privacy request: the line that says so and the
    emptying are one act, as for a post (migration 0267). The version, its date and its place on the path stay."""
    from core import models
    lines = disc._rows("""SELECT r.thread_uuid, coalesce(sum(char_length(l.words)),0) AS length, bool_or(l.fingerprint_key IS NOT NULL) AS keyed
                            FROM public.core_decisionreasons r JOIN public.core_decisionreasonsline l ON l.reasons_id=r.id
                           WHERE r.id=%s GROUP BY r.thread_uuid""", [reasons_uuid])
    if not lines or not lines[0]["keyed"]:
        return False
    models.RemovedText.objects.create(kind="VOICE", version_uuid=reasons_uuid, thread_uuid=lines[0]["thread_uuid"],
                                      length=lines[0]["length"], request=request, at=at)
    disc._rows("UPDATE public.core_decisionreasonsline SET words='', fingerprint_key=NULL WHERE reasons_id=%s", [reasons_uuid])
    return True


# The date to look again (capture CU4; direction 592, box 3). It belongs to the newest version of the reasons.
ANSWERS = (("TOPIC", "Start a Topic to look again"), ("NOTHING", "Nothing to change"))


def look_again(result_uuid):
    rows = disc._rows("""
        SELECT a.reasons_id, a.again_on, a.came_at, a.answer, a.answered_at, a.why, a.topic_uuid,
               a.again_on <= (public.intevia_clock_statement() AT TIME ZONE 'UTC')::date AS due
          FROM public.core_decisionlookagain a JOIN public.core_decisionreasons r ON r.id=a.reasons_id
         WHERE r.result_uuid=%s AND (a.answer IS NOT NULL OR r.version=(SELECT max(n.version)
               FROM public.core_decisionreasons n WHERE n.result_uuid=r.result_uuid))
         ORDER BY (a.answer IS NOT NULL) DESC LIMIT 1""", [result_uuid])
    return rows[0] if rows else None


def looked(result_uuid):
    return bool(disc._rows("SELECT 1 FROM public.core_decisionlookagain WHERE result_uuid=%s AND answer IS NOT NULL", [result_uuid]))


def does_chairs_part(identity_id, result_uuid):
    return bool(disc._rows("""SELECT 1 FROM public.cv_decided(%s) v
        WHERE public.disc_office(v.organism, v.circle, %s, public.intevia_clock_statement()) IS NOT NULL
          AND public.disc_member_state(v.organism, %s, public.intevia_clock_statement())='ACTIVE'
          AND public.disc_board_place_ok(v.organism, v.circle, %s, public.intevia_clock_statement())""", [result_uuid] + [identity_id] * 3))


def mark_came(result_uuid):
    disc._rows("""UPDATE public.core_decisionlookagain a SET came_at=public.intevia_clock_statement()
                   WHERE a.result_uuid=%s AND a.came_at IS NULL
                     AND a.again_on <= (public.intevia_clock_statement() AT TIME ZONE 'UTC')::date""", [result_uuid])


@transaction.atomic
def answer_look_again(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid, answer, why=""):
    """The one answer of whoever does the Chair's part when the date has come. The old decision is never reopened:
    a new Topic is started, or a sentence says why nothing changes. Returns the new Topic's key, or None."""
    from src.intevia.services import discussion_posts
    _admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid)
    actor = disc._actor(credential)
    disc._rows("SELECT pg_advisory_xact_lock(hashtextextended('cv:'||%s::text, 373))", [str(result_uuid)])
    if not does_chairs_part(actor.pk, result_uuid):
        raise disc.DiscussionUnavailable()
    why = _clean(why)
    if answer not in dict(ANSWERS):
        raise Refused({"ANSWER": "Choose one of the two answers."})
    if answer == "NOTHING" and (not why or len(why) > LIMIT):
        raise Refused({"WHY": "Say in a sentence why nothing needs to change." if not why else f"Use at most {LIMIT} characters."})
    taken = disc._rows("""UPDATE public.core_decisionlookagain a SET answer=%s, answered_by_id=%s, why=%s,
                                 answered_at=public.intevia_clock_statement(), came_at=coalesce(a.came_at, public.intevia_clock_statement())
                           WHERE a.reasons_id=(SELECT r.id FROM public.core_decisionreasons r WHERE r.result_uuid=%s ORDER BY r.version DESC LIMIT 1)
                             AND NOT EXISTS (SELECT FROM public.core_decisionlookagain d WHERE d.result_uuid=a.result_uuid AND d.answer IS NOT NULL)
                             AND a.answer IS NULL AND a.again_on <= (public.intevia_clock_statement() AT TIME ZONE 'UTC')::date
                       RETURNING a.reasons_id""", [answer, actor.pk, why if answer == "NOTHING" else "", result_uuid])
    if not taken:
        raise Stale()
    if answer != "TOPIC":
        return None
    old = disc._rows("SELECT t.category_uuid, __TITLE__ AS title FROM public.core_discthread t WHERE t.thread_uuid=%s"
                     .replace("__TITLE__", seat_vote_title_sql("t.thread_uuid", "t.title")), [thread_uuid])[0]
    new = uuid4()
    discussion_posts.start_topic(
        credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid, category_uuid=old["category_uuid"],
        thread_uuid=new, post_uuid=uuid4(), request_uuid=uuid4(), topic_type="TOPIC",
        title=("Look again: " + (old["title"] or "a decision"))[:90],
        markdown="The Board asked to look at this decision again.\n\nThe decision itself stands until the Board decides otherwise.")
    disc._rows("UPDATE public.core_decisionlookagain SET topic_uuid=%s WHERE reasons_id=%s", [new, taken[0]["reasons_id"]])
    return new


def looks_again_at(thread_uuid):
    """The decision that a Topic was started to look at again, for a link back from that Topic; else None."""
    rows = disc._rows("""SELECT lo.organism_id AS org, c.circle_uuid AS circle, r.thread_uuid AS thread, r.result_uuid AS result
        FROM public.core_decisionlookagain a JOIN public.core_decisionreasons r ON r.id=a.reasons_id
        JOIN public.core_livingorganism lo ON lo.id=r.organism_id JOIN public.core_circle c ON c.id=r.circle_id
       WHERE a.topic_uuid=%s""", [thread_uuid])
    return rows[0] if rows else None


def look_again_waiting_for(identity_id):
    """Home: the critical decisions whose date has come, for whoever does the Chair's part on that Board now."""
    return disc._rows("""
        SELECT r.result_uuid AS result, r.thread_uuid AS thread, r.recorded_at AS at, a.again_on, lo.organism_id AS org,
               c.circle_uuid AS circle, __TITLE__ AS title
          FROM public.core_decisionlookagain a JOIN public.core_decisionreasons r ON r.id=a.reasons_id
          JOIN public.core_livingorganism lo ON lo.id=r.organism_id JOIN public.core_circle c ON c.id=r.circle_id
          JOIN public.core_discthread t ON t.thread_uuid=r.thread_uuid
         WHERE NOT EXISTS(SELECT FROM demo_room d WHERE d.org=lo.id AND d.closed IS NOT NULL)
           AND a.answer IS NULL AND a.again_on <= (public.intevia_clock_statement() AT TIME ZONE 'UTC')::date
           AND NOT EXISTS (SELECT FROM public.core_decisionlookagain d WHERE d.result_uuid=a.result_uuid AND d.answer IS NOT NULL)
           AND r.version=(SELECT max(n.version) FROM public.core_decisionreasons n WHERE n.result_uuid=r.result_uuid)
           AND public.disc_office(r.organism_id, r.circle_id, %s, public.intevia_clock_statement()) IS NOT NULL
           AND public.disc_member_state(r.organism_id, %s, public.intevia_clock_statement())='ACTIVE'
           AND public.disc_board_place_ok(r.organism_id, r.circle_id, %s, public.intevia_clock_statement())
         ORDER BY a.again_on""".replace("__TITLE__", seat_vote_title_sql("t.thread_uuid", "t.title")), [identity_id] * 3)
