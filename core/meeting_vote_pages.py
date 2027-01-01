from uuid import UUID, uuid5

from django.urls import reverse
from django.utils.dateparse import parse_datetime

from core import meeting_casting, meeting_count, meeting_rules, meeting_rules_pages, meeting_vote, models
from src.intevia.services import cq, cq_reads, discussion, discussion_posts
from src.intevia.services.decision_words import board_result_lines
from src.intevia.services.person_names import board_names

CHOICES = {"QUALIFIED": "For", "NOT_QUALIFIED": "Against", "ABSTAIN": "Abstain"}
ACTIONS = ("prepare_motion", "clear_motion", "question_motion", "withdraw_motion", "check_vote", "send_vote", "check_count", "count_now", "check_cast", "send_cast", "finish_cast")


def _words(organisation, motion, person, version):
    try:
        topic = discussion_posts.read_thread(
            credential=person.credential, organism_uuid=organisation.organism_id,
            circle_uuid=motion.meeting.board.circle_uuid, thread_uuid=motion.thread_uuid)
    except discussion.DiscussionUnavailable:
        return None
    first = next((p for p in topic["posts"] if p["post_number"] == 1), None)
    if (not first or first["hidden"] or first["markdown"] is None
            or str(first["version_uuid"]) != str(version)):
        return None
    return dict(words=first["markdown"], grammar=first["grammar"])


OWN_RULE = "INTEVIA has a rule of its own for this vote: every trustee in office must vote for it."


def _own_rule(plan):
    return OWN_RULE if plan["rules"].get("constitution_confirmation") else ""


def _terms(motion, plan):
    proof = plan["proof"]
    records = {r.pk: r for r in models.MeetingRule.objects.filter(
        board_id=motion.meeting.board_id, pk__in=[p["rule"] for p in proof.values()])
        .select_related("meetingagreement")}
    names = board_names(
        (key for r in records.values() for key in (r.coordinator_id, r.meetingagreement.trustee_id)),
        organisation=motion.meeting.board.parent_organism_id)
    rows = []
    for line, label in meeting_rules_pages.LABELS.items():
        if _own_rule(plan) and line in ("quorum", "majority", "casting"):
            continue
        p = proof[line]
        evidence = p["evidence"]
        record = records[p["rule"]]
        agreement = record.meetingagreement
        if agreement.pk != p["agreement"]:
            raise meeting_rules.Refused("The meeting rules have changed. Review the motion again.")
        ids = {c["clause"] for c in evidence["citations"]}
        unread = set(evidence.get("unread", []))
        clauses = evidence["source"]["clauses"]
        rows.append(dict(label=label, words=meeting_rules_pages._words(line, evidence["value"]),
                         usual=evidence["usual"], unclear=evidence["unclear"],
                         clauses=[c for c in clauses if c["id"] in ids],
                         unread=[c for c in clauses if c["id"] in unread],
                         confirmed=names.get(record.coordinator_id) or "Organisation Coordinator",
                         confirmed_at=record.recorded, agreed=names.get(agreement.trustee_id) or "Trustee",
                         agreed_at=agreement.recorded))
    return rows


def _opening_display(organisation, motion, person, ballot, page):
    rows = discussion._rows("""
        SELECT facts->'plan' AS plan FROM public.core_cqact
        WHERE act_uuid=%s AND thread_uuid=%s AND operation='OPEN_VOTE' AND facts->>'motion'=%s
        """, [ballot, motion.thread_uuid, str(motion.request_uuid)])
    if not rows or not rows[0]["plan"]:
        return
    plan = rows[0]["plan"]
    page["wording"] = _words(organisation, motion, person, plan["version"])
    try:
        page["terms"] = _terms(motion, plan)
        page["own_rule"] = _own_rule(plan)
    except meeting_rules.Refused:
        page["terms_warning"] = "The recorded rules are not available to read here."


def _people(state, names):
    eligible = {e["person"] for e in state["eligible"]}
    clear = {e["person"] for e in state["confirmed"]}
    questions = {q["member"]["person"] for q in state["questions"]}
    conflicts = set(state["conflicts"])
    present = set(state["present"])
    return [
        dict(name=names.get(p) or "Trustee", response=(
            "Has a question" if p in questions else "Not eligible to vote" if p in conflicts else
            "Not present" if p not in present else "Not eligible to vote" if p not in eligible else
            "Clear" if p in clear else "Has not answered"))
        for p in state["seats"]
    ]


def read(organisation, motion, person, view, names):
    state = meeting_vote.clarity(motion, person)
    phase = state["phase"]
    page = dict(phase=phase, motion=motion.pk, commands={})
    if phase in ("PREPARATION", "CLARITY"):
        leader = (state["leader"] or {}).get("person") == person.pk and person.pk in state["present"]
        words = _words(organisation, motion, person, state["version"])
        page["wording"] = words
        version = str(state["version"])
        if leader and view["phase"] == "OPEN":
            page["commands"]["withdraw_motion"] = [version]
        if phase == "PREPARATION" and not leader:
            return page
        try:
            review = meeting_vote.preview(motion, person)
        except meeting_rules.Refused as exc:
            page["warning"] = str(exc)
            return page
        plan = review["plan"]
        if str(plan["version"]) != version or not words:
            page["warning"] = "Read the exact words again before acting on this motion."
            return page
        held = None
        if phase == "CLARITY":
            held = discussion._rows(
                "SELECT facts->'plan' AS plan FROM public.core_cqact WHERE act_uuid=%s AND thread_uuid=%s",
                [state["head"], motion.thread_uuid])[0]["plan"]
            page["people"] = _people(state, names)
        current = phase == "CLARITY" and held == plan
        if current:
            try:
                page["terms"] = _terms(motion, held)
                page["own_rule"] = _own_rule(held)
            except meeting_rules.Refused:
                page["terms_warning"] = "The recorded rules are not available to read here."
            own = person.pk
            eligible = {e["person"] for e in state["eligible"]}
            clear = {e["person"] for e in state["confirmed"]}
            questions = {q["member"]["person"] for q in state["questions"]}
            if own in eligible and view["phase"] == "OPEN":
                if own not in clear or own in questions:
                    page["commands"]["clear_motion"] = [version, str(state["head"])]
                if own not in questions:
                    page["commands"]["question_motion"] = [version, str(state["head"])]
        else:
            if phase == "CLARITY":
                page["warning"] = "The words, people or meeting rules have changed. The leader needs to review the motion again."
                # Earlier clear answers do not describe the fresh review.
                page["people"] = []
            if leader and view["phase"] == "OPEN":
                try:
                    page["terms"] = _terms(motion, plan)
                    page["own_rule"] = _own_rule(plan)
                except meeting_rules.Refused as exc:
                    page["warning"] = str(exc)
                    return page
                page.update(seated=plan["total"], present=len(plan["present"]), eligible=len(plan["eligible"]),
                            needed=plan["needed"], minimum=plan["minimum"], ends=parse_datetime(plan["ends"]),
                            leader=names.get(plan["leader"]["person"]) or "Trustee",
                            clarity_needed=plan["required"])
                if page["eligible"] >= page["needed"]:
                    page["commands"]["prepare_motion"] = [meeting_rules.digest(review)]
                else:
                    page["warning"] = ("Every trustee in office must be here, and able to vote, before this vote can open. "
                                       f"{page['eligible']} of {page['seated']} are." if page["own_rule"] else
                                       "Too few trustees who may vote are present for this motion.")
        return page
    if phase == "VOTING":
        ballot = meeting_vote.ballot_status(motion, person)
        if ballot:
            page.update(wording=_words(organisation, motion, person, ballot["version"]),
                        ballot=str(ballot["ballot"]), version=str(ballot["version"]),
                        deadline=ballot["deadline"], original=ballot["original"],
                        late=not ballot["original"] and person.pk in state["present"] and person.pk not in state["conflicts"],
                        mine=CHOICES.get(ballot["mine"]), choices=list(CHOICES.items()) if ballot["abstention"] else
                        list(CHOICES.items())[:2])
            _opening_display(organisation, motion, person, ballot["ballot"], page)
            page.update(answered=ballot["answered"], eligible=ballot["eligible"])
            if (state["leader"] or {}).get("person") == person.pk and view["phase"] == "OPEN":
                offer = _count_offer(motion, person, ballot["ballot"], names)
                page["count_offer"] = offer
                if offer.get("mark"):
                    page["commands"]["check_count"] = [page["ballot"], offer["mark"]]
            if ballot["can_answer"] and page["wording"] and view["phase"] == "OPEN":
                page["commands"]["check_vote"] = [page["ballot"], page["version"]]
        return page
    if phase == "AWAITING_CAST":
        return settled(organisation, motion, person, phase)
    return page


def motion_for(meeting, key):
    row = models.MeetingMotion.objects.filter(meeting=meeting, pk=key).first()
    if not row:
        raise meeting_rules.Refused("Check which motion this is.")
    return row


def write(meeting, person, action, data):
    motion = motion_for(meeting, data[0])
    args, key = data[1:-1], UUID(data[-1])
    if action == "prepare_motion":
        review = meeting_vote.preview(motion, person)
        if meeting_rules.digest(review) != args[0]:
            raise meeting_rules.Refused("The words, people or meeting rules have changed. Review the motion again.")
        meeting_vote.prepare(motion, person, review, key)
    elif action in ("clear_motion", "question_motion"):
        version, round_id = map(UUID, args)
        meeting_vote.respond(motion, person, version, key,
                             "CONFIRM" if action == "clear_motion" else "QUESTION", round_id=round_id)
    elif action == "withdraw_motion":
        meeting_vote.respond(motion, person, UUID(args[0]), key, "WITHDRAW")
    elif action == "count_now":
        ballot, mark = args
        _count_write(motion, person, UUID(ballot), mark, key)
    elif action == "send_cast":
        ballot, tie, mark, choice = args
        _cast_write(motion, person, UUID(ballot), UUID(tie), mark, key, choice)
    elif action == "finish_cast":
        ballot, tie, mark = args
        _cast_write(motion, person, UUID(ballot), UUID(tie), mark, key, None)
    elif action == "send_vote":
        ballot, version, choice = args
        meeting_vote.answer(motion, person, UUID(ballot), choice, key)
    else:
        raise meeting_rules.Refused("Choose an action again.")


def _count_projection(motion, person, ballot):
    rows = discussion._rows("""
        WITH cut AS (SELECT public.intevia_clock_statement() AS t),
        opening AS (
          SELECT o.act_uuid,o.board_uuid,o.organism_id,o.facts,h.deadline,cut.t,
                 public.cq_board_total(o.board_uuid,cut.t) AS total,
                 greatest(3,public.board_smallest(o.organism_id,cut.t)) AS minimum,
                 public.meeting_leads(%s,cut.t) AS leader
          FROM public.cq_phases h JOIN public.core_cqact o USING(act_uuid) CROSS JOIN cut
          WHERE h.thread_uuid=%s AND h.phase='VOTING' AND o.act_uuid=%s
            AND o.facts->>'motion'=%s AND o.facts->>'meeting'=%s
        )
        SELECT o.act_uuid AS ballot,o.total,o.minimum,o.deadline,
               public.meeting_needed(o.facts->'rules',o.total) AS needed,
               p.eligible,p.answered,p.present,p.unanswered,
               o.t<o.deadline AND public.meeting_phase(%s,o.t)='OPEN'
                 AND (o.leader->>'person')::bigint=%s
                 AND NOT public.cq3_carried_conflict(%s,%s,o.t)
                 AND NOT EXISTS(SELECT FROM public.core_cqact a
                   WHERE a.thread_uuid=%s AND a.actor_id=%s AND a.operation='CONFLICT')
                 AS may_call
        FROM opening o CROSS JOIN LATERAL (
          SELECT count(*) AS eligible,count(e.choice) AS answered,
                 count(*) FILTER(WHERE h.person IS NOT NULL) AS present,
                 coalesce(array_agg(e.person ORDER BY e.person) FILTER(WHERE e.choice IS NULL),
                          ARRAY[]::bigint[]) AS unanswered
          FROM public.cq_ballot_entries(o.act_uuid,least(o.deadline,o.t)) e
          LEFT JOIN public.meeting_here_at(%s,least(o.deadline,o.t)) h ON h.person=e.person
        ) p
        """, [motion.meeting_id, motion.thread_uuid, ballot, str(motion.request_uuid),
              str(motion.meeting.meeting_uuid), motion.meeting_id, person.pk, motion.thread_uuid,
              person.pk, motion.thread_uuid, person.pk, motion.meeting_id])
    if not rows:
        return None
    return rows[0]


def _count_reason(held):
    if not held or not held["may_call"]:
        return "Only the current leader can call the count while the vote is open."
    if held["present"] < held["needed"]:
        return f"At least {held['needed']} eligible trustees must be present to count now."
    if held["answered"] < held["needed"]:
        who = "trustee" if held['needed'] == 1 else "trustees"
        return f"At least {held['needed']} {who} must answer before the leader can count now."
    return ""


def _count_offer(motion, person, ballot, names):
    held = _count_projection(motion, person, ballot)
    problem = _count_reason(held)
    if problem:
        return dict(warning=problem)
    return dict(mark=meeting_rules.digest(held), unanswered=[names.get(p) or "Trustee" for p in held["unanswered"]],
                present=held["present"], answered=held["answered"], needed=held["needed"],
                total=held["total"], minimum=held["minimum"])


def _count_write(motion, person, ballot, mark, key):
    try:
        with cq.command_atomic():
            actor = discussion._actor(person.credential)
            if actor.pk != person.pk or actor.access_epoch != person.access_epoch:
                raise meeting_rules.Refused("Sign in again.")
            cq._lock(str(key), str(motion.meeting.board.parent_organism.organism_id))
            _, locked = meeting_vote._current(motion, actor)
            held = _count_projection(locked, actor, ballot)
            problem = _count_reason(held)
            if problem:
                raise meeting_rules.Refused(problem)
            if meeting_rules.digest(held) != mark:
                raise meeting_rules.Refused("Who can still answer has changed. Check the count again.")
            meeting_count.count_now(locked, actor, ballot, key)
    except (discussion.DiscussionUnavailable, discussion.DiscussionRefused):
        raise meeting_rules.Refused("Check that you can still count this vote.") from None


CAST_UNUSED = {
    "EXPIRED": "The time for the casting vote has ended.",
    "LOST_AUTHORITY": "The holder no longer has the right to cast the deciding vote.",
    "EARLIER_ANSWER": "An earlier answer prevents the holder from casting another vote.",
}


def _casting_mark(offer):
    return meeting_rules.digest({k: offer[k] for k in (
        "holder", "due", "reason", "tie", "ballot", "choices", "rule", "agreement", "clauses")})


def _casting_page(motion, person, ballot, page):
    offer = meeting_casting.offer(motion, person, ballot)
    page.update(casting_holder=offer["name"], casting_due=parse_datetime(offer["due"]),
                casting_unused=CAST_UNUSED.get(offer["reason"]))
    args = [str(offer["ballot"]), str(offer["tie"]), _casting_mark(offer)]
    if offer["reason"] in CAST_UNUSED:
        page["commands"]["finish_cast"] = args
    elif person.pk == offer["holder"] and offer["choices"]:
        page["cast_choices"] = [(choice, CHOICES[choice]) for choice in offer["choices"]
                                if choice in ("QUALIFIED", "NOT_QUALIFIED")]
        page["commands"]["check_cast"] = args


def _cast_write(motion, person, ballot, tie, mark, key, choice):
    try:
        with cq.command_atomic():
            actor = discussion._actor(person.credential)
            if actor.pk != person.pk or actor.access_epoch != person.access_epoch:
                raise meeting_rules.Refused("Sign in again.")
            if choice is None:
                key = uuid5(tie, "MEETING:unused")
            cq._lock(str(key), str(motion.meeting.board.parent_organism.organism_id))
            _, locked = meeting_vote._current(motion, actor)
            offer = meeting_casting.offer(locked, actor, ballot)
            if offer["tie"] != tie or _casting_mark(offer) != mark:
                raise meeting_rules.Refused("The casting vote has changed. Read the current page again.")
            if choice is None and offer["reason"] in CAST_UNUSED:
                meeting_casting.finish_unused(locked, actor, ballot, tie)
            elif (choice in ("QUALIFIED", "NOT_QUALIFIED") and actor.pk == offer["holder"]
                  and choice in offer["choices"] and offer["reason"] is None):
                meeting_casting.decide(locked, actor, ballot, tie, choice, key)
            else:
                raise meeting_rules.Refused("You cannot give this casting decision now.")
    except (discussion.DiscussionUnavailable, discussion.DiscussionRefused):
        raise meeting_rules.Refused("Check that you can still act on this casting vote.") from None


def _ballot_for(motion, phase):
    rows = discussion._rows("""
        SELECT (a.facts->>'ballot')::uuid AS ballot FROM public.cq_phases h
        JOIN public.core_cqact a USING(act_uuid)
        WHERE h.thread_uuid=%s AND h.phase=%s AND a.facts->>'motion'=%s
          AND a.facts->>'meeting'=%s
        """, [motion.thread_uuid, phase, str(motion.request_uuid), str(motion.meeting.meeting_uuid)])
    return rows[0]["ballot"] if rows else None


def settled(organisation, motion, person, phase):
    page = dict(phase=phase, motion=motion.pk, commands={})
    if phase not in ("RESULT", "AWAITING_CAST"):
        return page
    ballot = _ballot_for(motion, phase)
    if ballot is None:
        return page
    outcome = meeting_count.outcome(motion, person, ballot)
    if outcome["phase"] == "AWAITING_CAST":
        _casting_page(motion, person, ballot, page)
        _opening_display(organisation, motion, person, ballot, page)
        # Read only the cited casting rule, never the frozen split.
        rows = discussion._rows("""
            SELECT facts#>'{plan,proof,casting,evidence}' AS evidence FROM public.core_cqact
            WHERE act_uuid=%s AND thread_uuid=%s AND operation='OPEN_VOTE' AND facts->>'motion'=%s
            """, [ballot, motion.thread_uuid, str(motion.request_uuid)])
        if rows and rows[0]["evidence"]:
            evidence = rows[0]["evidence"]
            ids = {c["clause"] for c in evidence["citations"]}
            page["casting"] = meeting_rules_pages._words("casting", evidence["value"])
            page["clauses"] = [c for c in evidence["source"]["clauses"] if c["id"] in ids]
        return page
    if outcome["phase"] != "RESULT":
        return page
    try:
        record = cq_reads.result_post(
            credential=person.credential, organism_uuid=organisation.organism_id,
            circle_uuid=motion.meeting.board.circle_uuid, thread_uuid=motion.thread_uuid,
            result_uuid=outcome["result_uuid"], governance_only=True, detail=True)
    except discussion.DiscussionUnavailable:
        return page
    count = record["count"]
    tally = record["tally"]
    rule = record["rule"]
    if not tally or not rule:
        return page
    closing_words = board_result_lines(count, rule)[-1]
    if count["board_total"] < 3 or closing_words == "There were no votes to count towards the majority.":
        closing_words = meeting_rules_pages._words("majority", rule)
    page.update(result=dict(uuid=outcome["result_uuid"], thread=motion.thread_uuid, label=cq_reads.result_label(count["kind"], count) or "No decision was reached.",
                            carried=count["kind"] == "QUALIFIED", total=count["board_total"],
                            present=count["meeting_present"], needed=count["required"], minimum=count["meeting_minimum"],
                            answered=count["participated"], eligible=tally["eligible"],
                            votes_for=tally["for"], against=tally["against"], abstained=tally["abstain"],
                            abstention=tally["abstain_allowed"], unanswered=tally["no_answer"],
                            rule=closing_words, casting_decision=record.get("casting_decision"),
                            closed=parse_datetime(outcome["closed_at"]), at=record["effective_at"],
                            url=reverse("discussion_result", args=[organisation.organism_id,
                                        motion.meeting.board.circle_uuid, motion.thread_uuid, outcome["result_uuid"]]),
                            own=CHOICES.get(record.get("own_answer")),
                            wording=record.get("wording"), grammar=record.get("wording_grammar", "plain")))
    return page
