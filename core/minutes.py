# Minutes and decisions (direction 736): the Board's meetings and decisions between two dates, for one reader.
# It reads only through the reads a result's own page uses, so a reader gets what they may read already.
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from django.conf import settings

from core import models, vote_tests, vote_words, whose_rules
from src.intevia.services import collective_voice, cq_reads, discussion as disc
from src.intevia.services.clock import database_now
from src.intevia.services.decision_words import empty_vote
from src.intevia.services.person_names import board_names

LONGEST = 366 * 3
# The two further lines of a critical decision, short enough for the card (capture APX).
_SHORT = {"SET_ASIDE": "Set aside", "AGAIN_IF": "Look again if"}


def day(value):
    return f"{value.day} {value:%B %Y}"


def first_dates(today):
    # INTEVIA holds no financial year for an organisation yet, so the first dates offered are the last twelve months.
    try:
        start = today.replace(year=today.year - 1)
    except ValueError:
        start = today.replace(year=today.year - 1, day=28)
    return start + timedelta(days=1), today


def decision_words(record):
    # The one place a decision's words are taken from: the words voted on, and never what was written after the vote
    # (capture APW). A sealed discussion's neutral words belong here and nowhere else.
    return record.get("decision_sentence") or record.get("wording") or ""


def first_words(record):
    # What stands first on a result's own page. An election and a settled Policy say what they did in their own words.
    if record.get("ballot") is None or record.get("event_kind") == "ELECTION":
        return None
    if record.get("settled_policy") and not record.get("decision_sentence"):
        return None
    words = decision_words(record)
    return dict(words=words, grammar=grammar(record), refused=refusal(record)) if words else None


def grammar(record):
    return "plain" if record.get("decision_sentence") else record.get("wording_grammar", "plain")


def refusal(record):
    # What stands under a proposal that the Board voted on and did not carry, or None.
    count = record["count"]
    if record.get("ballot") is None or count["kind"] == vote_tests.CARRIED or count.get("winner"):
        return None
    if count["kind"] == vote_tests.TIE and not empty_vote(count):
        return "Not carried, because the vote was tied."
    return (vote_tests.outcome_word(count["kind"]) or "No decision") + "."


def vote_line(record):
    count, tally = record["count"], record.get("tally")
    if record.get("ballot") is None or record.get("event_kind") == "ELECTION" or not tally:
        return " ".join(record["markdown"].split())
    parts = [f'{tally["for"]} for', f'{tally["against"]} against']
    if tally["abstain"]:
        parts.append(f'{tally["abstain"]} abstained')
    if tally["no_answer"]:
        parts.append(f'{tally["no_answer"]} did not vote')
    line = f"{refusal(record) or 'Carried.'} {', '.join(parts)}."
    if record.get("casting_decision"):
        line += " " + record["casting_decision"]
    return line


def _decision(user, org, circle, row, record, found, voice, titles, seat_votes, whose):
    from core import board_seats, chair_end_vote, discussion_pages
    from src.intevia.services import discussion_posts
    scope = dict(credential=user, organism_uuid=org, circle_uuid=circle)
    vote_words.put_on_result(record, found, user, org)
    if row["thread_uuid"] in titles:
        title = titles[row["thread_uuid"]]
    else:
        # A Topic the Board's list does not give, such as one in a category since retired, is asked for by itself.
        try:
            title = discussion_posts.read_thread(**scope, thread_uuid=row["thread_uuid"])["topic"]["title"]
        except disc.DiscussionUnavailable:
            title = None
    context = discussion_pages._result_context(record, None)
    notes = []
    ending = chair_end_vote.result_note(record.get("chair_ending"))
    if ending:
        notes.append(ending["text"])
    # Only a vote on a seat can have been overtaken, and only a casting vote has a clause in its meeting's record.
    late = board_seats.overtaken_result(org, row["thread_uuid"]) if row["thread_uuid"] in seat_votes else None
    if late:
        notes.append(late)
    if vote_words.changed_nothing(record, found):
        notes.append(vote_words.CHANGED_NOTHING)
    if record.get("attempt", 1) and record.get("attempt", 1) > 1:
        notes.append(f'This was vote {record["attempt"]} on this Topic.')
    said, voice_notes = [], []
    if voice and voice.get("lines"):
        said = [dict(line, label=_SHORT.get(line["kind"], line["label"])) for line in voice["lines"] if line["words"]]
        if voice.get("again_on"):
            said.append(dict(label="Look again on", words=day(voice["again_on"])))
        voice_notes.append(f'{voice["written_by"]} The Board has not voted on these words.')
    if voice and voice.get("removed"):
        voice_notes.append("The Board's reasons were removed from the record.")
    elif voice and len(voice.get("versions") or []) > 1:
        voice_notes.append(f'The reasons were corrected on {day(voice["versions"][0]["recorded_at"])}.')
    elif voice and voice.get("waiting"):
        voice_notes.append(voice["waiting"])
    clauses = []
    if row["meeting"] and record.get("casting_decision"):
        from core import meeting_history
        history = meeting_history.read(**scope, thread_uuid=row["thread_uuid"], result_uuid=row["act_uuid"])
        clauses = [step["note"] for step in (history or {}).get("path", []) if (step.get("note") or "").startswith("Clause ")]
    ring = context["ring"] and dict(context["ring"], centre=dict(count=record["tally"]["for"], word="for"))
    return dict(
        title=vote_words.title(found, title) if title else "A decision of the Board",
        words=decision_words(record), refused=refusal(record), ring=ring,
        grammar=grammar(record),
        motion=record.get("wording") if record.get("decision_sentence") else None,
        motion_grammar=record.get("wording_grammar", "plain"),
        counted=record["count"]["kind"] in discussion_pages._DECIDED or bool(record["count"].get("winner")),
        ended=record.get("ballot") is None,
        decided=day(row["effective_at"]), vote=vote_line(record) + (f' {", ".join(clauses)}.' if clauses else ""),
        rule=" ".join([*(context.get("trustees") or []), *filter(None, [vote_tests.clause_words(record, org),
                                                                        whose if context.get("trustees") and not row["meeting"] else ""])]),
        voice=said, voice_notes=voice_notes, notes=notes, meeting=row["meeting"])


def _titles(user, org, circle):
    # The titles this reader may read, in one read for the whole Board.
    from src.intevia.services import discussion_posts
    try:
        listed = discussion_posts.board_topics(credential=user, organism_uuid=org, circle_uuid=circle, governance_only=True)
    except disc.DiscussionUnavailable:
        return {}
    return {row["thread_uuid"]: row["title"] for rows in listed["topics"].values() for row in rows}


def _discussed(meeting):
    # What the meeting dealt with and decided nothing about, in its own order, and what its leader wrote of it. Interests
    # are named only where something was written. A decision has its own card, and what nobody took up was not discussed.
    from core import meeting_agenda
    found = []
    for item in models.MeetingAgendaItem.objects.filter(agenda__meeting=meeting, state__in=("DONE", "CARRIED")).order_by("position", "pk"):
        if (item.kind == "DECLARATIONS" and not item.account
                or item.kind == "DECISION" and item.state == "DONE" and not meeting_agenda._withdrawn(item)):
            continue
        found.append(dict(title=item.title, said=item.account, left="Left for the next meeting." if item.state == "CARRIED" else ""))
    return found


def _meetings(board, start, end):
    found = []
    rows = models.BoardMeeting.objects.select_related("event").filter(
        board=board, starts_at__gte=start, starts_at__lt=min(end, database_now())).order_by("starts_at", "pk")
    for meeting in rows:
        here = set(models.BoardMeetingHere.objects.filter(meeting=meeting, confirmed_at__isnull=False)
                   .values_list("identity_id", flat=True))
        close = models.BoardMeetingClose.objects.filter(meeting=meeting).first()
        if meeting.event.state != "active" and not here:
            continue
        seats = set(close.snapshot.get("seats") or []) if close else set()
        leader = ((close.snapshot.get("leader") or {}).get("person")) if close else None
        names = board_names(here | seats, organisation=board.parent_organism_id)
        ordered = sorted(here, key=lambda pk: (pk != leader, names[pk]))
        found.append(dict(
            uuid=str(meeting.meeting_uuid), heading=f"Meeting of {day(meeting.starts_at.astimezone(ZoneInfo(meeting.zone)))}",
            title=meeting.title, place=meeting.place,
            began=f"{meeting.starts_at.astimezone(ZoneInfo(meeting.zone)):%H:%M}",
            present=", ".join(names[pk] + (" (led the meeting)" if pk == leader else "") for pk in ordered),
            absent=", ".join(sorted(names[pk] for pk in seats - here)) if close else None,
            discussed=_discussed(meeting), decisions=[]))
    return found


def read(user, organisation, board, start, end):
    first = datetime.combine(start, time.min, tzinfo=timezone.utc)
    after = datetime.combine(end, time.min, tzinfo=timezone.utc) + timedelta(days=1)
    rows = disc._rows(
        """SELECT a.act_uuid,a.thread_uuid,a.effective_at,a.facts->>'meeting' AS meeting FROM public.core_cqact a
           JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
           WHERE b.circle_id=%s AND a.organism_id=%s AND a.operation IN ('SETTLE','CLOSE','NO_BALLOT')
           AND a.effective_at>=%s AND a.effective_at<%s ORDER BY a.effective_at,a.ordinal""",
        [board.pk, organisation.pk, first, after])
    with_meetings = bool(getattr(settings, "INTEVIA_BOARD_MEETINGS", False))
    meetings = _meetings(board, first, after) if with_meetings else []
    by_meeting = {meeting["uuid"]: meeting for meeting in meetings}
    between = []
    org, circle = organisation.organism_id, board.circle_uuid
    # Every result is read by the reads of its own page, asked once for the whole span and not once for each.
    records = cq_reads.result_posts(credential=user, organism_uuid=org, circle_uuid=circle,
                                    results=[(row["thread_uuid"], row["act_uuid"]) for row in rows])
    ended_here = len(rows)
    rows = [row for row in rows if (str(row["thread_uuid"]), str(row["act_uuid"])) in records]
    unseen = ended_here - len(rows)
    threads = sorted({row["thread_uuid"] for row in rows}, key=str)
    titles = _titles(user, org, circle) if rows else {}
    attached = vote_words.attached_many(threads)
    voices = collective_voice.for_many([row["act_uuid"] for row in rows])
    seat_votes = set(models.BoardVoteSubject.objects.filter(thread_uuid__in=threads).values_list("thread_uuid", flat=True))
    whose = whose_rules.Reader(organisation, [record["ballot"] for record in records.values() if record.get("ballot")])
    for row in rows:
        decision = _decision(user, org, circle, row, records[str(row["thread_uuid"]), str(row["act_uuid"])],
                             attached.get(str(row["thread_uuid"])), voices.get(str(row["act_uuid"])), titles, seat_votes,
                             whose.say(records[str(row["thread_uuid"]), str(row["act_uuid"])]))
        home = by_meeting.get(decision["meeting"]) if with_meetings else None
        (home["decisions"] if home else between).append(decision)
    every = between + [decision for meeting in meetings for decision in meeting["decisions"]]
    ended = sum(not decision["counted"] for decision in every)
    decided = len(every) - ended
    if decided or not unseen:
        summary = _summary(len(meetings), decided, with_meetings)
    else:  # Nothing that this reader can open was decided. That is not the same as nothing decided.
        summary = _count(len(meetings), "meeting", "meetings") + "." if meetings else ""
    if ended:
        summary += f' {_count(ended, "question", "questions")} ended without a decision.'
    if unseen:
        # A discussion can be hidden after its vote. Minutes that leave its result out must say so.
        summary += (f' {_count(unseen, "result", "results")} between these dates '
                    + ("is not shown, because you cannot open its discussion." if unseen == 1
                       else "are not shown, because you cannot open their discussions."))
    return dict(meetings=meetings, between=between, with_meetings=with_meetings, summary=summary.strip())


def _count(number, one, many):
    words = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten")
    said = words[number] if number < len(words) else str(number)
    return f"{said} {one if number == 1 else many}"


def _summary(meetings, decisions, with_meetings):
    if not decisions and not meetings:
        return ("The Board held no meeting and made no decision between these dates." if with_meetings
                else "The Board made no decision between these dates.")
    decided = _count(decisions, "decision", "decisions")
    if not with_meetings:
        return decided + "."
    return f'{_count(meetings, "meeting", "meetings")}, and {decided[0].lower() + decided[1:]}.'
