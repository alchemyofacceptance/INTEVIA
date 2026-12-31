from urllib.parse import urlencode

from django.urls import reverse
from zoneinfo import ZoneInfo

from core import meeting_vote_pages, models
from src.intevia.services import discussion, discussion_posts
from src.intevia.services.person_names import board_names


def _topics(organisation, meeting, person):
    try:
        listing = discussion_posts.board_topics(
            credential=person.credential, organism_uuid=organisation.organism_id,
            circle_uuid=meeting.board.circle_uuid, governance_only=True)
    except discussion.DiscussionUnavailable:
        return {}
    return {row["thread_uuid"]: row for rows in listing["topics"].values() for row in rows
            if row["title"] is not None and not row["hidden"]}


def _suggestion_start(organisation, meeting, person):
    try:
        listing = discussion.board_categories(
            credential=person.credential, organism_uuid=organisation.organism_id,
            circle_uuid=meeting.board.circle_uuid, governance_only=True)
    except discussion.DiscussionUnavailable:
        return ""
    allowed = [row for row in listing["categories"] if row["can_start_topic"]]
    if not allowed:
        return ""
    category = next((row for row in allowed if row["functional_code"] == "DISCUSSION"), allowed[0])
    url = reverse("discussion_start_form", args=[organisation.organism_id, meeting.board.circle_uuid])
    return url + "?" + urlencode(dict(category=category["category_uuid"], meeting=meeting.meeting_uuid))


def _eligible(organisation, meeting, person, at, topics):
    ids = [key for key, row in topics.items() if row["topic_type"] == "SUGGESTION"
           and not row["closed"]]
    if not ids:
        return []
    rows = discussion._rows("""
        WITH cut AS (SELECT %s::timestamptz AS t)
        SELECT d.thread_uuid, opening.version_uuid FROM public.discp_threads d
        JOIN public.core_discthread r USING(thread_uuid)
        JOIN public.core_discboard b ON b.board_uuid=d.board_uuid
        JOIN public.disc_categories c ON c.category_uuid=d.category_uuid
        JOIN public.discp_posts opening ON opening.thread_uuid=d.thread_uuid AND opening.post_number=1
        CROSS JOIN cut
        WHERE b.circle_id=%s AND d.thread_uuid=ANY(%s::uuid[])
          AND d.topic_type='SUGGESTION' AND r.record_kind='ORDINARY' AND r.office_definition_uuid IS NULL
          AND NOT d.closed AND NOT c.retired AND c.access_level<>'COORDINATORS'
          AND NOT opening.author_hidden AND NOT opening.coordinator_hidden
          AND NOT EXISTS(SELECT FROM public.core_removedtext gone WHERE gone.kind='POST' AND gone.version_uuid=opening.version_uuid)
          AND public.cq_board_vote(b.board_uuid,d.thread_uuid)
          AND NOT public.c500_governed_topic(d.thread_uuid) AND public.c500_pair_at(d.thread_uuid) IS NULL
          AND NOT EXISTS(SELECT FROM public.c500_independent_words WHERE child=d.thread_uuid)
          AND NOT EXISTS(SELECT FROM public.core_boardvotesubject WHERE thread_uuid=d.thread_uuid)
          AND public.elect_attachment(d.thread_uuid) IS NULL
          AND NOT EXISTS(SELECT FROM public.cq_round_acts WHERE thread_uuid=d.thread_uuid AND operation='INITIATE')
          AND NOT public.cq3_carried_conflict(d.thread_uuid,%s,t)
          AND public.cq3_board(b.organism_id,t,t)=b.circle_id
          AND public.board_seated(b.circle_id,t)>=public.board_smallest(b.organism_id,t)
          AND public.cq_scoped_settings(public.cq_settings_at(b.organism_id,t),%s,b.board_uuid,
                                         d.thread_uuid,'CLARITY',t)->>'enabled'='true'
        """, [at, meeting.board_id, ids, person.pk, organisation.organism_id])
    versions = {r["thread_uuid"]: r["version_uuid"] for r in rows}
    return [dict(thread=key, title=topics[key]["title"], version=versions[key])
            for key in ids if key in versions]


def preview(organisation, meeting, person, candidates, thread):
    candidate = next((row for row in candidates if str(row["thread"]) == thread), None)
    if candidate is None:
        return None
    try:
        read = discussion_posts.read_thread(
            credential=person.credential, organism_uuid=organisation.organism_id,
            circle_uuid=meeting.board.circle_uuid, thread_uuid=candidate["thread"])
    except discussion.DiscussionUnavailable:
        return None
    first = next((p for p in read["posts"] if p["post_number"] == 1), None)
    if (first is None or first["hidden"] or first["markdown"] is None
            or first["version_uuid"] != candidate["version"] or read["topic"]["title"] != candidate["title"]):
        return None
    return candidate | dict(words=first["markdown"], grammar=first["grammar"])


def read(organisation, view, person):
    meeting = view["meeting"]
    arrivals = list(models.BoardMeetingHere.objects.filter(meeting=meeting).order_by("pk"))
    steps = list(models.MeetingDeparture.objects.filter(arrival__meeting=meeting)
                 .select_related("arrival", "asked").order_by("pk"))
    motions = list(models.MeetingMotion.objects.filter(meeting=meeting).order_by("recorded", "pk"))
    names = view["names"] | board_names(
        [r.identity_id for r in arrivals] + [s.actor_id for s in steps] + [m.leader_id for m in motions],
        organisation=organisation.pk)

    def name(key):
        return names.get(key) or "Trustee"

    leader = (view["leader"] or {}).get("person")
    present = set(view["present"])
    active = view["phase"] in ("GATHERING", "OPEN")
    participant = any(r.identity_id == person.pk and r.confirmed_at for r in arrivals)
    departures = view.get("departures", {})
    pending = []
    for row in departures.get("pending", []):
        pending.append({k: v for k, v in row.items() if k != "reason"} | dict(
            subject_name=name(row["subject"]), reporter_name=name(row["by"]),
            asked_name=name(row["asked"]), reason=row["reason"] if participant else "",
            confirm_when=row["confirm_from"].astimezone(ZoneInfo(meeting.zone)).strftime("%d %B %Y, %H:%M:%S ") + meeting.zone))
    pending_ids = {r["arrival"] for r in pending}
    options = [dict(arrival=r.pk, name=name(r.identity_id)) for r in arrivals
               if active and person.pk in present and r.pk in view.get("arrivals", [])
               and r.identity_id != person.pk and (person.pk == leader or r.identity_id == leader)
               and r.pk not in pending_ids]
    may_take = view["phase"] == "OPEN" and leader == person.pk and person.pk in present
    topics = _topics(organisation, meeting, person) if may_take or motions else {}
    suggestion_start_url = (_suggestion_start(organisation, meeting, person)
                            if view["phase"] == "OPEN" and person.pk in present else "")

    def topic_read(m):
        topic = topics.get(m.thread_uuid)
        return dict(title=topic["title"] if topic else "A Suggestion",
                    link=dict(url=reverse("discussion_topic", args=[organisation.organism_id,
                                  meeting.board.circle_uuid, m.thread_uuid]), words="Read the Suggestion and its discussion") if topic else None)

    phases, phase_times = {}, {}
    if motions:
        phase_rows = discussion._rows("""
            SELECT x.thread_uuid,CASE WHEN r.receipt IS NOT NULL THEN 'RETURNED' ELSE h.phase END AS phase,
                   coalesce(r.ended_at,a.effective_at) AS phase_at
            FROM public.core_meetingmotion x LEFT JOIN public.meeting_returns r ON r.motion_id=x.id
            LEFT JOIN public.cq_phases h ON h.thread_uuid=x.thread_uuid
            LEFT JOIN public.core_cqact a ON a.act_uuid=h.act_uuid AND a.facts->>'motion'=x.request_uuid::text
            WHERE x.meeting_id=%s
            """, [meeting.pk])
        phases = {r["thread_uuid"]: r["phase"] for r in phase_rows}
        phase_times = {r["thread_uuid"]: r["phase_at"] for r in phase_rows}
    live = {key for key, phase in phases.items() if phase not in ("RESULT", "CLOSED", "WITHDRAWN", "RETURNED")}
    current = [topic_read(m) | {"vote": meeting_vote_pages.read(organisation, m, person, view, names)}
               for m in motions if m.thread_uuid in live]
    settled = [topic_read(m) | {"vote": meeting_vote_pages.settled(organisation, m, person, phases[m.thread_uuid]),
                                "phase_at": phase_times.get(m.thread_uuid)}
               for m in reversed(motions) if phases.get(m.thread_uuid) in ("RESULT", "CLOSED", "WITHDRAWN", "RETURNED")]
    waiting_motions = _eligible(organisation, meeting, person, view["at"], topics) if may_take else []
    authors = board_names([topics[r["thread"]]["actor_id"] for r in waiting_motions],
                          organisation=organisation.pk, labels=True)
    for candidate in waiting_motions:
        candidate["author"] = authors.get(topics[candidate["thread"]]["actor_id"])
        candidate["topic_url"] = reverse("discussion_topic", args=[organisation.organism_id,
                                             meeting.board.circle_uuid, candidate["thread"]])
    candidates = waiting_motions if not live else []
    history = []
    returned = {(s.arrival.identity_id, s.recorded) for s in steps if s.action == "BACK"}
    departed = set()
    for r in arrivals:
        if r.confirmed_at:
            if r.identity_id not in departed:
                history.append(dict(at=r.confirmed_at, strong=f"{name(r.identity_id)} was confirmed present."))
            elif (r.identity_id, r.confirmed_at) not in returned:
                history.append(dict(at=r.confirmed_at, strong=f"{name(r.identity_id)} came back"))
        if r.gone_at:
            if r.left_by_id == r.identity_id:
                history.append(dict(at=r.gone_at, strong=f"{name(r.identity_id)} left"))
            if r.confirmed_at:
                departed.add(r.identity_id)
    for s in steps:
        subject, actor = name(s.arrival.identity_id), name(s.actor_id)
        text = {
            "REPORT": f"{actor} reported that {subject} had gone",
            "NEXT": f"{actor} asked another trustee about {subject}",
            "YES": f"{actor} confirmed that {subject} had gone",
            "NO": f"{actor} did not confirm that {subject} had gone",
            "HERE": f"{subject} was still here",
            "BACK": f"{subject} came back",
            "CLOSED": f"The report about {subject} ended",
        }.get(s.action)
        if text:
            history.append(dict(at=s.recorded, strong=text,
                                note=f"{name(s.asked.identity_id)} was asked" if s.asked_id else ""))
    from core import meeting_history
    shared = False
    for m in motions:
        topic = topic_read(m)
        record = meeting_history.read(credential=person.credential, organism_uuid=organisation.organism_id,
                                      circle_uuid=meeting.board.circle_uuid, thread_uuid=m.thread_uuid, motion_id=m.pk)
        if record:
            for row in record["path"]:
                event = row.get("event")
                if event in ("TAKEN", "GONE", "PRESENT") or (shared and event == "END"):
                    continue
                history.append(row if event else dict(row, strong=topic["title"] + " · " + row["strong"], link=topic["link"]))
            shared = True
        history.append(dict(at=m.recorded, strong=f"{name(m.leader_id)} took {topic['title']} to this meeting",
                            link=topic["link"]))
    if view["phase"] == "CLOSED" and not shared:
        history.append(dict(at=view["at"], strong="Meeting ended"))
    history.reverse()
    history.sort(key=lambda r: r["at"], reverse=True)
    return dict(suggestion_start_url=suggestion_start_url, report_options=options, pending_reports=pending, back_step=departures.get("back"),
                candidates=candidates, waiting_motions=waiting_motions, current_motions=current, settled_motions=settled, history=history,
                ballot_waiting=any(p in ("VOTING", "AWAITING_CAST") for p in phases.values()))
