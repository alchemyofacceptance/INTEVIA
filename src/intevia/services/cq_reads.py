"""Public Decision projections. Resolve the viewer and thread before a ballot or reporting link."""

import json
import unicodedata

from django.db import connections, transaction

from src.intevia.services import discussion as disc
from src.intevia.services.decision_words import BOARD_MINIMUM, board_result_lines, empty_election, empty_vote, vote_reason
from src.intevia.services.law_records import _records
from src.intevia.services.person_names import UNNAMED_MEMBER, seat_vote_words_sql, vote_member_label_sql

RESULT_LABELS = {
    "QUALIFIED": "Carried.",
    "NOT_QUALIFIED_VOTE": "Not carried.",
    "NO_DECISION_SLATE_CHANGED": "A candidate withdrew. A fresh election is required.",
    "NOT_QUALIFIED_TIE": "Not carried. The vote was tied.",
    "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION": "Insufficient participation. No decision was reached.",
    "NO_DECISION_FEWER_THAN_THREE": "Fewer than three eligible members remained. No decision was reached.",
    "NO_DECISION_BOARD_BELOW_SMALLEST": "Not counted as a decision. When this vote closed, the Board had fewer "
                                        "trustees than its constitution asks for.",
}


NO_BALLOT_LABELS = {
    "NO_DECISION_COORDINATOR_CLOSED": "The Coordinator closed the Suggestion during Clarity.",
    "NO_DECISION_FEWER_THAN_THREE": "Fewer than three eligible voters remained.",
    "NO_DECISION_MEETING_ONLY": "The trustees could decide only at a meeting.",
    "NO_DECISION_PROVISION_ENDED": "A cited constitutional provision was no longer in force.",
    "NO_DECISION_OPEN_QUESTION": "A question was still open when the time for responding ended.",
    "NO_DECISION_CLARITY_THRESHOLD": "Too few eligible members were clear on the final wording.",
    "NO_DECISION_MOTION_UNAVAILABLE": "The motion was unavailable to its full electorate.",
}


def board_decision(thread):
    """For an admitted Topic only, distinguish a Board confirmation from a true election."""
    rows = disc._rows("""SELECT public.cq_board_vote(c.board_uuid,t.thread_uuid) AS ordinary
                         FROM public.core_discthread t JOIN public.disc_categories c USING(category_uuid)
                         WHERE t.thread_uuid=%s""", [thread])
    return bool(rows and rows[0]["ordinary"])


def no_ballot_label(kind, *, board=False):
    if board and kind == "NO_DECISION_FEWER_THAN_THREE":
        return BOARD_MINIMUM
    return NO_BALLOT_LABELS.get(kind)


def result_label(kind, count):
    if kind == "NO_DECISION_MEETING_PRESENCE":
        if count["eligible"] == 0:
            return "Not counted. Nobody could vote at the close."
        return f"Not counted. This vote needed {count['required']} trustees present and {count['meeting_present']} remained."
    if kind == "NO_DECISION_MEETING_ANSWERS":
        if count["participated"] == 0:
            return f"Not counted. Nobody eligible at the close answered. This vote needed {count['required']}."
        return f"Not counted. This vote needed {count['required']} answers and received {count['participated']}."
    if kind == "NO_DECISION_MEETING_CASTING":
        return "The votes were equal. INTEVIA cannot apply the casting rule here, so this motion is not decided."
    if kind == "NO_DECISION_FEWER_THAN_THREE" and "board_total" in count:
        return "The Board had fewer than 3 trustees in office. No decision was reached."
    why = empty_vote(count)
    return f"Not carried. {why}" if why else RESULT_LABELS.get(kind)


def result_scope_query(actor, organism_uuid, circle_uuid, thread_uuid, *, discussion_read=False,
                       include_reply_grant=False, work_notice=False):
    """Keep result admission, private vote standing and access to Topic replies distinct."""
    topic_predicate = "public.disc_read_audience"
    audience = topic_predicate if discussion_read else "public.disc_audience"
    reply_grant = ""
    if include_reply_grant:
        reply_grant = f""", {topic_predicate}(b.organism_id,b.circle_id,%s,cat.access_level,
            public.intevia_clock_statement()) AS can_read_replies"""
    # A Home notice correlates this same result check with the outer work row.
    coordinates = ("b.organism_id=p.living_organism_id AND circle.id=w.board_id AND t.thread_uuid=w.thread_uuid"
                   if work_notice else
                   "lo.organism_id=%s AND circle.circle_uuid IS NOT DISTINCT FROM %s::uuid AND t.thread_uuid=%s")
    query = f"""SELECT b.board_uuid,b.organism_id,circle.kind AS circle_kind,
        public.disc_audience(b.organism_id,b.circle_id,%s,cat.access_level,public.intevia_clock_statement()) AS thread_audience{reply_grant}
        FROM public.core_discboard b
        JOIN public.core_livingorganism lo ON lo.id=b.organism_id
        LEFT JOIN public.core_circle circle ON circle.id=b.circle_id
        JOIN public.disc_categories cat ON cat.board_uuid=b.board_uuid
        JOIN public.core_discthread t USING(category_uuid)
        JOIN public.discp_posts first ON first.thread_uuid=t.thread_uuid AND first.post_number=1
        WHERE {coordinates}
        AND ({audience}(b.organism_id,b.circle_id,%s,cat.access_level,public.intevia_clock_statement())
          OR (circle.kind='GOVERNANCE' AND cat.access_level<>'COORDINATORS'
            AND EXISTS(SELECT FROM public.core_cqact o WHERE o.thread_uuid=t.thread_uuid AND o.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))
            AND public.disc_audience(b.organism_id,NULL,%s,'MEMBERS',public.intevia_clock_statement())))
        AND ((NOT first.coordinator_hidden AND (NOT first.author_hidden OR EXISTS(
             SELECT FROM public.core_cqact o WHERE o.thread_uuid=t.thread_uuid AND o.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))))
             OR public.disc_office(b.organism_id,b.circle_id,%s,public.intevia_clock_statement()) IS NOT NULL)"""
    args = [
        actor.pk,
        *([] if work_notice else [organism_uuid, circle_uuid, thread_uuid]),
        actor.pk,
        actor.pk,
        actor.pk,
    ]
    if include_reply_grant:
        args.insert(1, actor.pk)
    return query, args


def _scope(actor, organism_uuid, circle_uuid, thread_uuid, *, discussion_read=False, include_reply_grant=False):
    disc._read_owner(organism_uuid, circle_uuid)
    disc._read_uuid(thread_uuid)
    query, args = result_scope_query(actor, organism_uuid, circle_uuid, thread_uuid,
                                    discussion_read=discussion_read, include_reply_grant=include_reply_grant)
    if not disc._rows(query, args):
        raise disc.DiscussionUnavailable()
    disc._lock_registered_organism("default", organism_uuid)
    rows = disc._rows(query, args)
    if not rows:
        raise disc.DiscussionUnavailable()
    return rows[0]


# Explicit projection: the private opening roster, individual input acts and
# commitment salts are never returned. Totals-only result facts contain no names.
_RESULT = """SELECT a.act_uuid AS post_uuid,a.effective_at,a.recorded_at,a.thread_uuid,(a.facts->>'post_number')::integer AS post_number,
 a.facts#>>'{casting_record,reason}' AS casting_reason,
 a.facts#>>'{casting_record,direction}' AS casting_direction,
 a.facts->>'event_kind' AS event_kind, a.facts->'invalid_provisions' AS invalid_provisions, a.facts->'ballot' AS ballot,a.facts->'attempt' AS attempt,a.facts->'count' AS count,
 CASE WHEN a.operation='NO_BALLOT' OR a.facts->>'reason'='CQ_THREE'
      THEN public.cq_board_vote(a.board_uuid,a.thread_uuid) ELSE false END AS board_decision,
 a.facts->'reporting_rule' AS reporting_rule,a.facts->'group_gaze' AS participants,
 a.facts->'opened_at' AS opened_at,a.facts->'deadline' AS deadline,a.facts->'closed_at' AS closed_at,
 a.facts->'settled_at' AS settled_at,a.facts->'restart' AS restarted,
 a.facts->'referral'->>'destination' AS referral_destination,
 CASE WHEN a.facts ? 'referral' THEN jsonb_build_object('source_result',a.act_uuid,
        'wording_version',a.facts->'referral'->'wording_version','wording_fingerprint',a.facts->'referral'->'wording_fingerprint',
        'attachment_fingerprint',a.facts->'referral'->'attachment_fingerprint') END AS referral,
 a.facts->>'disposition' AS disposition, a.facts->>'reason' AS effect_reason,
 a.facts->'retry_requested' AS retry_requested,a.facts->'version' AS wording_version,
 (SELECT d.outcome FROM public.core_chairappointmentdecision d WHERE d.result_uuid=a.act_uuid AND d.thread_uuid=a.thread_uuid) AS chair_ending,
 CASE WHEN a.facts->'count' ? 'board_total' THEN (
     SELECT jsonb_build_object('threshold',r->'threshold','threshold_base',r->'threshold_base',
                               'numerator',r->'numerator','denominator',r->'denominator')
     FROM public.core_cqact b CROSS JOIN LATERAL (SELECT b.facts->'rules' AS r) rules
     WHERE b.act_uuid=(a.facts->>'ballot')::uuid AND b.board_uuid=a.board_uuid
       AND b.thread_uuid=a.thread_uuid AND r->>'total'='SEATED_AT_CLOSE'
 ) END AS board_rule
 FROM public.core_cqact a WHERE a.operation IN ('SETTLE','CLOSE','NO_BALLOT') AND a.board_uuid=%s AND a.thread_uuid=%s"""


def _present(row):
    casting_reason = row.pop("casting_reason", None)
    casting_direction = row.pop("casting_direction", None)
    board = row.pop("board_decision", False)
    if row.get("chair_ending") is None:
        row.pop("chair_ending", None)
    if row.get("referral_destination") is None:
        row.pop("referral_destination", None)
        row.pop("referral", None)
    if row.get("disposition") is None:
        row.pop("disposition", None)
    if row.get("effect_reason") is None:
        row.pop("effect_reason", None)
    else:
        row["effect_reason"] = vote_reason(row["effect_reason"], board=board)
    count = row["count"]
    board_rule = row.pop("board_rule", None)
    if count["kind"] != "NO_DECISION_PROVISION_ENDED":
        row.pop("invalid_provisions")
    row["post_type"] = "GROUP_GAZE"
    row["event_kind"] = row.get("event_kind") or "DECISION"
    row["hidden"] = False
    if count["kind"] == "NO_DECISION_SLATE_CHANGED":
        # Every member view, including the shared post, goes through this projection.
        row["count"] = {"kind": count["kind"], "winner": None}
        row.pop("participants", None)
        row["markdown"] = RESULT_LABELS[count["kind"]]
        row["reporting_link_label"] = "Election ballot privacy"
        return row
    if count["kind"] == "NO_DECISION_BOARD_ACTIVATED":
        row.pop("participants", None)
        row["markdown"] = row["effect_reason"]
        row["reporting_link_label"] = "View reporting decision"
        return row
    if row["ballot"] is None:
        row.pop("participants")
        reason = no_ballot_label(count["kind"], board=board)
        if count["kind"] == "NO_DECISION_CLARITY_THRESHOLD" and "clarity_board_total" in count:
            reason = "Too few trustees were clear on the final wording."
        row["markdown"] = f"No vote opened. {reason} No decision was reached."
        if count["kind"] == "NO_DECISION_CLARITY_THRESHOLD":
            total = count.get("clarity_board_total", count["clarity_eligible"])
            body = "trustees" if "clarity_board_total" in count else "eligible members"
            row["markdown"] += (
                f" The stage required {count['clarity_required']} of {total} {body} to be clear."
                f" It counted {count['clarity_confirmed']}."
            )
        row["reporting_link_label"] = "Election ballot privacy" if row["event_kind"] == "ELECTION" else "View reporting decision"
        return row
    reason = empty_election(count) if row["event_kind"] == "ELECTION" else ""
    label = f"Nobody is elected. {reason}" if reason else result_label(count["kind"], count)
    row["markdown"] = (
        f"{label} {count['participated']} of "
        f"{count['eligible']} eligible took part. {count['required']} required."
    )
    if board_rule and row["event_kind"] == "DECISION" and "qualified" in count:
        kind = count["kind"]
        outcome = ("No decision was reached." if kind == "NO_DECISION_FEWER_THAN_THREE"
                   else result_label(kind, count))
        lines = board_result_lines(count, board_rule)
        if count["required"]:
            lines.append(f"{count['participated']} took part out of a minimum of {count['required']}.")
        row["markdown"] = "\n\n".join([*outcome.replace(". ", ".\n").splitlines(), *lines])
    if casting_reason:
        row["casting_decision"] = "No casting vote was used."
        row["markdown"] += " " + row["casting_decision"]
    elif casting_direction:
        direction = "For" if casting_direction == "QUALIFIED" else "Against"
        row["casting_decision"] = f"The original vote was tied. A separate casting decision was recorded {direction}."
        row["markdown"] += " " + row["casting_decision"]
    if count["kind"] == "NO_DECISION_BOARD_BELOW_SMALLEST" and count.get("board_smallest"):
        seated = count["board_seated"]
        row["markdown"] += (f" The Board had {seated} trustee{'' if seated == 1 else 's'}. Its constitution asks "
                            f"for at least {count['board_smallest']}.")
    if row["event_kind"] == "ELECTION":
        row.pop("participants", None)
        row["reporting_link_label"] = "Election ballot privacy"
        row["post_type"] = "GROUP_GAZE"
        if count.get("winner"):
            # The result holds the person's reference; the name is read when it is shown.
            # On a Board's own Discussion a past trustee keeps their name, as in the list of nominations beside it.
            found = disc._rows("SELECT " + vote_member_label_sql("p.id", "a.organism_id", "a.board_uuid") + " AS name "
                               "FROM public.core_identity p JOIN public.core_cqact a ON a.act_uuid=%s "
                               "WHERE p.identity_id=%s", [row["post_uuid"], count["winner"]])
            row["markdown"] += f" Elected member: {found[0]['name'] if found else UNNAMED_MEMBER}."
        return row
    if row["reporting_rule"]["value"] == "TOTALS_ONLY":
        row.pop("participants")
        row["reporting_link_label"] = "Names not shown · View reporting decision"
    else:
        row["reporting_link_label"] = "View reporting decision"
        # A result recorded before results held references only may still carry a name. Never return it.
        if isinstance(row.get("participants"), list):
            row["participants"] = [{key: value for key, value in entry.items() if key != "name"}
                                   for entry in row["participants"]]
    return row


def _thread_results(board, thread, visible):
    if visible:
        return [
            _present(row)
            for row in disc._rows(_RESULT + " ORDER BY a.ordinal", [board, thread])
        ]
    return disc._rows(
        """SELECT act_uuid AS post_uuid,thread_uuid,(facts->>'post_number')::int AS post_number,
             true AS hidden,'GROUP_GAZE' AS post_type,NULL::text AS markdown FROM public.core_cqact
             WHERE board_uuid=%s AND thread_uuid=%s AND operation IN ('SETTLE','CLOSE','NO_BALLOT') ORDER BY ordinal""",
        [board, thread],
    )


def _result(board, thread, post):
    disc._read_uuid(post)
    rows = disc._rows(_RESULT + " AND a.act_uuid=%s", [board, thread, post])
    if not rows:
        raise disc.DiscussionUnavailable()
    return _present(rows[0])


# The opened result's own detail (HG capture Z of 24 Nov 2026, Q1 to Q4). The wording is the one
# version the ballot fixed: never the Topic's title, another version or a reply. no_attached_act
# is the record's own test, as office_record._decision_result reads it.
_RESULT_DETAIL = """SELECT a.recorded_at,v.version_number AS wording_version_number,__WORDING__ AS wording,
 coalesce(wording_act.payload->>'body_grammar','plain') AS wording_grammar,
 a.facts->'independent_payment' AS payment_receipt,
 ballot.facts->'independent_payment' AS voted_payment,
 EXISTS (SELECT FROM public.c500_independent_words i
         WHERE i.child=a.thread_uuid AND i.board_uuid=a.board_uuid AND i.purpose='PAYMENT') AS is_payment_child,
 a.operation='SETTLE' AND NOT coalesce(init.request ? 'attachment',false) AS no_attached_act,
 adopted.version_number AS adopted_version,
 (a.operation='SETTLE' AND init.request->'attachment' @>
      '{"kind":"LAW","spec":{"operation":"ADOPT","law_class":"POLICY","scope":"LIVING_ORGANISM"}}'::jsonb
  AND a.facts->>'disposition' IN ('NO_EFFECT','NO_AUTHORITY')) AS unadopted,
 pub.version_number AS published_version,
 (a.operation='SETTLE' AND init.request#>>'{attachment,kind}'='PUBLISH_POLICY'
  AND a.facts->>'disposition' IN ('NO_EFFECT','NO_AUTHORITY')) AS unpublished
 FROM public.core_cqact a
 LEFT JOIN public.core_cqact ballot ON ballot.act_uuid=(a.facts->>'ballot')::uuid
      AND ballot.board_uuid=a.board_uuid AND ballot.thread_uuid=a.thread_uuid
      AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
 LEFT JOIN public.discp_posts opening ON opening.thread_uuid=a.thread_uuid AND opening.post_number=1
 LEFT JOIN public.core_discpostversion v ON v.post_uuid=opening.post_uuid
      AND v.version_uuid=(ballot.facts->>'version')::uuid
 LEFT JOIN public.core_discbody body ON body.version_uuid=v.version_uuid
 LEFT JOIN public.core_discpostact wording_act ON wording_act.act_uuid=v.act_uuid
 LEFT JOIN public.cq_round_acts init ON init.organism_id=a.organism_id AND init.board_uuid=a.board_uuid
      AND init.thread_uuid=a.thread_uuid AND init.operation='INITIATE'
 LEFT JOIN LATERAL (
     SELECT released.version_number
       FROM public.core_cqact effect
       JOIN public.core_libpublicationfact f ON f.operation_uuid=a.act_uuid AND f.kind='PUBLICATION'
            AND f.organism_id=a.organism_id AND f.authority_source=effect.authority_source
       JOIN public.core_libraryresourceversion released ON released.id=f.version_id
            AND released.id::text=effect.facts#>>'{domain_plan,version}'
       JOIN public.core_libraryresource resource ON resource.id=released.resource_id
            AND resource.id::text=effect.facts#>>'{domain_plan,resource}'
       JOIN public.core_libraryresourcetransition tr ON tr.id=f.transition_id AND tr.to_state='published'
            AND tr.version_id=released.id AND tr.resource_id=resource.id
      WHERE a.operation='SETTLE' AND a.facts->>'disposition'='APPLIED'
        AND init.request#>>'{attachment,kind}'='PUBLISH_POLICY'
        AND resource.resource_id=init.request#>>'{attachment,spec,resource}'
        AND released.version_number::text=init.request#>>'{attachment,spec,version}'
        AND effect.operation='IMPLEMENT' AND effect.organism_id=a.organism_id
        AND effect.board_uuid=a.board_uuid AND effect.thread_uuid=a.thread_uuid
        AND effect.request->>'result'=a.act_uuid::text
        AND effect.facts->>'disposition'='APPLIED' AND effect.facts->'domain_plan'=a.facts->'domain_plan'
        AND effect.facts#>>'{domain_plan,domain}'='PUBLISH_POLICY'
 ) pub ON true
 LEFT JOIN LATERAL (
     SELECT v.version_number
       FROM public.core_cqact effect
       JOIN public.core_livingorganismevent e ON e.event_uuid=effect.act_uuid
            AND e.living_organism_id=effect.organism_id
       JOIN public.core_organismlawbinding b ON b.adoption_event_id=e.id AND b.organism_id=a.organism_id
            AND b.scope_kind='LIVING_ORGANISM' AND b.law_class='POLICY'
       JOIN public.core_libraryresourceversion v ON v.id=b.version_id AND v.resource_id=b.resource_id
       JOIN public.core_libraryresource r ON r.id=b.resource_id
      WHERE a.operation='SETTLE' AND a.facts->>'disposition'='APPLIED'
        AND effect.operation='IMPLEMENT' AND effect.organism_id=a.organism_id
        AND effect.board_uuid=a.board_uuid AND effect.thread_uuid=a.thread_uuid
        AND effect.request->>'result'=a.act_uuid::text AND effect.authority_source->>'reference'=a.act_uuid::text
        AND effect.facts->>'disposition'='APPLIED'
        AND effect.facts->'domain_plan'=a.facts->'domain_plan'
        AND effect.facts#>>'{domain_plan,domain}'='LAW' AND effect.facts#>>'{domain_plan,kind}'='ADOPT'
        AND init.request#>>'{attachment,kind}'='LAW' AND init.request#>>'{attachment,spec,operation}'='ADOPT'
        AND init.request#>>'{attachment,spec,law_class}'='POLICY'
        AND init.request#>>'{attachment,spec,scope}'='LIVING_ORGANISM'
        AND b.binding_uuid::text=init.request#>>'{attachment,spec,proposal}'
        AND b.predecessor_id::text=init.request#>>'{attachment,spec,predecessor}'
        AND r.resource_id=init.request#>>'{attachment,spec,resource}'
        AND v.version_number::text=init.request#>>'{attachment,spec,version}'
        AND public.l_visible_window(b,public.intevia_clock_statement(),public.intevia_clock_statement())
 ) adopted ON true
 WHERE a.operation IN ('SETTLE','CLOSE','NO_BALLOT') AND a.board_uuid=%s AND a.thread_uuid=%s AND a.act_uuid=%s""".replace(
     "__WORDING__", seat_vote_words_sql("a.thread_uuid", "body.markdown"))


# The closed vote's tally (HG captures AF and AK4 of 24 Nov 2026). The counts are the result's own.
# Names are read only where the result itself carries its named answers (NAMED reporting, never an
# election): every member the result counted, with their answer or none. The result records each
# person by reference; the name is read here, when it is shown, through person_names (capture TL7:
# "Former member" once the person's name row is cut; "Member" where there is no name to show).
# Whether the vote allowed Abstain is the ballot's own rule.
_TALLY = """SELECT coalesce((ballot.facts->'rules'->>'abstention')::boolean,false) AS abstain_allowed,
 CASE WHEN %s THEN (SELECT coalesce(jsonb_agg(jsonb_build_object('answer',g.entry->>'answer','name',
        """ + vote_member_label_sql("i.id", "a.organism_id", "a.board_uuid") + """) ORDER BY i.id),'[]'::jsonb)
   FROM jsonb_array_elements(CASE WHEN jsonb_typeof(a.facts->'participation_record')='array' THEN a.facts->'participation_record' ELSE '[]'::jsonb END) p(entry)
   JOIN public.core_identity i ON i.identity_id=(p.entry->>'identity')::uuid
   LEFT JOIN jsonb_array_elements(CASE WHEN jsonb_typeof(a.facts->'group_gaze')='array' THEN a.facts->'group_gaze' ELSE '[]'::jsonb END) g(entry) ON g.entry->>'identity'=p.entry->>'identity') END AS people
 FROM public.core_cqact a
 LEFT JOIN public.core_cqact ballot ON ballot.act_uuid=(a.facts->>'ballot')::uuid
      AND ballot.board_uuid=a.board_uuid AND ballot.thread_uuid=a.thread_uuid
      AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
 WHERE a.operation='SETTLE' AND a.board_uuid=%s AND a.thread_uuid=%s AND a.act_uuid=%s"""


def _name_order(name):
    """The sort key of a shown name: case-insensitive, an accented letter beside its plain letter."""
    return unicodedata.normalize("NFKD", name).casefold()


def _tally(board_uuid, thread, record):
    """Count a recorded ordinary result for the closed vote's ring, or None where no ballot was counted.

    ``names`` maps QUALIFIED, NOT_QUALIFIED, ABSTAIN and NO_ANSWER to the people's names, and is
    None unless the result carries its named answers: a totals-only result and an election never
    reach the name lookup.
    """
    if not _counted(record):
        return None
    named = record.get("participants") is not None
    return _tally_from(record, disc._rows(_TALLY, [named, board_uuid, thread, record["post_uuid"]]))


def _counted(record):
    return (record.get("event_kind") == "DECISION" and record.get("ballot") is not None
            and "qualified" in (record.get("count") or {}))


def _tally_from(record, rows):
    count = record["count"]
    named = record.get("participants") is not None
    if not rows:
        return None
    tally = {"eligible": count["eligible"], "for": count["qualified"], "against": count["not_qualified"],
             "abstain": count["abstained"], "no_answer": max(count["eligible"] - count["participated"], 0),
             "abstain_allowed": rows[0]["abstain_allowed"], "names": None}
    if named:
        names = {"QUALIFIED": [], "NOT_QUALIFIED": [], "ABSTAIN": [], "NO_ANSWER": []}
        for person in rows[0]["people"] or []:
            names[person["answer"] or "NO_ANSWER"].append(person["name"])
        # HG capture BW of 25 Nov 2026, BW5: alphabetical by display name in each row, case-insensitive.
        # "Member" (no name to show) sorts as its own word. The sort is stable, so equal names keep
        # the read's own order, which is by account.
        for row in names.values():
            row.sort(key=_name_order)
        tally["names"] = names
    return tally


# The rule an ordinary result was counted by: what its ballot fixed when voting opened (the ballot
# act's facts->'rules', which ``public.cq_ballot_facts`` reads back when it counts). Never today's settings.
_RULE = """SELECT (ballot.facts->'rules')-'provisions'-'applied_provisions' AS rule
 FROM public.core_cqact a
 JOIN public.core_cqact ballot ON ballot.act_uuid=(a.facts->>'ballot')::uuid
      AND ballot.board_uuid=a.board_uuid AND ballot.thread_uuid=a.thread_uuid
      AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
 WHERE a.operation='SETTLE' AND a.board_uuid=%s AND a.thread_uuid=%s AND a.act_uuid=%s"""


# The clauses the ballot was counted by, from the ballot's own record. _RULE leaves them out of the rule's values on purpose;
# here they are read for their numbers alone.
_RULE_CLAUSES = """SELECT ballot.facts->'rules'->'applied_provisions' AS applied
 FROM public.core_cqact a
 JOIN public.core_cqact ballot ON ballot.act_uuid=(a.facts->>'ballot')::uuid
      AND ballot.board_uuid=a.board_uuid AND ballot.thread_uuid=a.thread_uuid
      AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
 WHERE a.operation='SETTLE' AND a.board_uuid=%s AND a.thread_uuid=%s AND a.act_uuid=%s"""


def _clauses_from(record, rows):
    # Each clause once, with the law it belongs to. None where the vote holds no clause.
    if record.get("event_kind") != "DECISION" or record.get("ballot") is None or not rows:
        return []
    applied = rows[0]["applied"]
    applied = (json.loads(applied) if isinstance(applied, str) else applied) or []
    found = {(str(law.get("binding")), str(law["provision"])) for law in applied if law.get("provision")}
    return [{"binding": binding, "provision": number} for binding, number in sorted(found)]


def _rule(board_uuid, thread, record):
    """The recorded rule of an ordinary result's ballot, or None for an election or a result with no ballot."""
    if record.get("event_kind") != "DECISION" or record.get("ballot") is None:
        return None
    rows = disc._rows(_RULE, [board_uuid, thread, record["post_uuid"]])
    return rows[0]["rule"] if rows else None


def _own_answer(board, thread, actor, record):
    """This reader's own answer on the ballot an ordinary result decided, and nobody else's (capture AR2).

    As on the Topic (``cq.board_topic_vote``, capture N): only for an active or probationary
    member, never for an election, and None for a reader who did not answer.
    """
    if record.get("event_kind") != "DECISION" or record.get("ballot") is None:
        return None
    rows = disc._rows(
        """SELECT a.request->>'choice' AS choice FROM public.core_cqact a
           WHERE a.operation='ANSWER' AND a.board_uuid=%s AND a.thread_uuid=%s AND a.request->>'ballot'=%s AND a.actor_id=%s
             AND public.disc_member_state(%s,%s,public.intevia_clock_statement()) IN ('ACTIVE','PROBATIONARY')
           ORDER BY a.ordinal LIMIT 1""",
        [board["board_uuid"], thread, str(record["ballot"]), actor.pk, board["organism_id"], actor.pk])
    return rows[0]["choice"] if rows else None


def _verified_payment_wording(board_uuid, thread, receipt, voted):
    """Resolve an admitted result's frozen payment version against its immutable division or copy."""
    if not isinstance(receipt, dict) or not isinstance(voted, dict):
        return None
    # 0128 derives the full lineage, including the SHA-256 of the exact UTF-8 wording.
    # Use jsonb equality so every recorded field and its JSON type must match.
    rows = disc._rows(
        """SELECT i.wording FROM public.c500_independent_words i
           CROSS JOIN (SELECT %s::jsonb AS receipt, %s::jsonb AS voted) evidence
           WHERE i.board_uuid=%s AND i.child=%s AND i.purpose='PAYMENT'
             AND i.version::text=evidence.receipt->>'version'
             AND evidence.voted=evidence.receipt
             AND public.c500_independent_lineage(i.child)=evidence.receipt""",
        [json.dumps(receipt), json.dumps(voted), board_uuid, thread],
    )
    return rows[0]["wording"] if rows else None


def _result_detail(board, circle_uuid, thread, record):
    """Add what the result page shows beyond the summary, to a reader ``_scope`` already admitted.

    ``recorded_at`` is the act's own stamp. ``wording`` and ``wording_version_number`` are the
    version an ordinary decision's ballot fixed. Independent payments use verified receipt words
    with no derivative opening version number. Both fields are None for an election or a result with no
    ballot. ``carried_no_attached_act`` is true only for a carried, not restarted, ordinary
    decision whose Suggestion had no act attached. ``deciding_body`` is the body's name at the
    later of the result's effective and recorded times. A publication notice reports the
    exact version's recorded effect. The only wording released here comes from the motion.
    """
    from core.models import Circle
    from src.intevia.services import _record_names

    rows = disc._rows(_RESULT_DETAIL, [board["board_uuid"], thread, record["post_uuid"]])
    if not rows:
        raise disc.DiscussionUnavailable()
    row = rows[0]
    _detail_from(board, thread, record, row)
    circle = None
    if circle_uuid is not None:
        circle = Circle.objects.filter(
            circle_uuid=circle_uuid, parent_organism_id=board["organism_id"]
        ).only("circle_uuid", "kind", "parent_organism_id").first()
        if circle is None:
            raise disc.DiscussionUnavailable()
    full, short = _record_names.full_name_and_short_label(
        owner_id=board["organism_id"], cut=max(record["effective_at"], row["recorded_at"]), circle=circle
    )
    record["deciding_body"] = {"full_name": full, "short_label": short}
    record["tally"] = _tally(board["board_uuid"], thread, record)
    record["rule"] = _rule(board["board_uuid"], thread, record)
    record["rule_clauses"] = _clauses_from(record, disc._rows(_RULE_CLAUSES, [board["board_uuid"], thread, record["post_uuid"]]))
    return record


def _detail_from(board, thread, record, row):
    decided = record["event_kind"] == "DECISION" and record["ballot"] is not None
    # DW3: the result releases an outcome only. Even a published clause belongs on the law page.
    if row.get("adopted_version") is not None:
        record["adoption_notice"] = f"Version {row['adopted_version']} is in force."
    elif row.get("unadopted"):
        record["adoption_notice"] = "This vote did not put the Policy into force."
    if row["published_version"] is not None:
        record["publication_notice"] = f"Version {row['published_version']} was published."
    elif row["unpublished"]:
        record["publication_notice"] = "The Policy was not published."
    record["recorded_at"] = row["recorded_at"]
    record["wording"] = row["wording"] if decided else None
    record["wording_grammar"] = row.get("wording_grammar", "plain")
    record["wording_version_number"] = row["wording_version_number"] if decided else None
    if decided and (row.get("is_payment_child") or row.get("payment_receipt") is not None
                    or row.get("voted_payment") is not None):
        record["wording"] = _verified_payment_wording(
            board["board_uuid"], thread, row["payment_receipt"], row["voted_payment"]
        )
        record["wording_version_number"] = None
        record["wording_grammar"] = "plain"
    record["carried_no_attached_act"] = bool(
        decided and row["no_attached_act"] and record["count"]["kind"] == "QUALIFIED"
        and not record.get("restarted") and not record.get("chair_ending")
    )


def _contributions_at_result(board, thread, result):
    """Return exact, unhidden editions at the cut to a reader admitted to the Topic's replies."""
    if not board["can_read_replies"]:
        return []
    return disc._rows("""
        SELECT DISTINCT ON (p.post_number) p.post_uuid,v.version_uuid,v.version_number
        FROM public.core_cqact r
        JOIN public.core_livingorganismevent cut ON cut.event_uuid=r.act_uuid
        JOIN public.discp_threads t ON t.thread_uuid=r.thread_uuid
        JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
        JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number>1
        JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid
        JOIN public.core_livingorganismevent edition ON edition.event_uuid=v.act_uuid
        WHERE r.act_uuid=%s AND r.thread_uuid=%s AND r.board_uuid=%s
          AND edition.sequence<cut.sequence
          AND edition.recorded_at<=coalesce((r.facts->>'closed_at')::timestamptz,cut.recorded_at)
          AND NOT (opening.author_hidden OR opening.coordinator_hidden OR p.author_hidden OR p.coordinator_hidden)
          AND NOT EXISTS (
              SELECT FROM (VALUES (opening.post_uuid),(p.post_uuid)) AS checked(post_uuid)
              CROSS JOIN LATERAL (
                SELECT a.author_hidden OR a.coordinator_hidden AS hidden
                FROM public.core_discpostact a JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
                WHERE a.payload->>'post'=checked.post_uuid::text AND a.operation IN ('HIDE','RESTORE')
                  AND e.sequence<cut.sequence
                  AND e.recorded_at<=coalesce((r.facts->>'closed_at')::timestamptz,cut.recorded_at)
                ORDER BY e.sequence DESC LIMIT 1
              ) moderation WHERE moderation.hidden)
        ORDER BY p.post_number,edition.sequence DESC
    """, [result, thread, board["board_uuid"]])


@transaction.atomic
def result_posts(*, credential, organism_uuid, circle_uuid, results):
    # Many released results of one Board for one reader, by (Topic, result): each as result_post gives it with its
    # detail, from the same statements asked once for all. A result the reader may not open has no entry. Left out is
    # what belongs to one reader or one page: own_answer, contributions, deciding_body, meeting_record, settled_policy.
    actor = disc._actor(credential)
    disc._read_owner(organism_uuid, circle_uuid)
    for thread, result in results:
        disc._read_uuid(thread)
        disc._read_uuid(result)
    if not results:
        return {}
    Each = disc.Each
    query, args = result_scope_query(actor, organism_uuid, circle_uuid, Each("thread"), include_reply_grant=True)
    asked = {"thread": ("uuid", sorted({str(thread) for thread, _ in results}))}
    if not disc._rows_each(query, args, asked):
        return {}
    disc._lock_registered_organism("default", organism_uuid)
    boards = {str(row["each_thread"]): row for row in disc._rows_each(query, args, asked)
              if row["circle_kind"] == "GOVERNANCE"}
    found = {}
    for board_uuid in {row["board_uuid"] for row in boards.values()}:
        pairs = [(str(thread), str(result)) for thread, result in results
                 if str(thread) in boards and boards[str(thread)]["board_uuid"] == board_uuid]
        keys = {"thread": ("uuid", [thread for thread, _ in pairs]), "act": ("uuid", [result for _, result in pairs])}
        values = [board_uuid, Each("thread"), Each("act")]

        def each(statement, values=values, keys=keys):
            rows = {}
            for row in disc._rows_each(statement, values, keys):
                row.pop("each_thread")
                rows.setdefault(str(row.pop("each_act")), []).append(row)
            return rows

        records = {result: _present(rows[0]) for result, rows in each(_RESULT + " AND a.act_uuid=%s").items()}
        details, rules, clauses = each(_RESULT_DETAIL), each(_RULE), each(_RULE_CLAUSES)
        keys = dict(keys, named=("boolean", [records.get(result, {}).get("participants") is not None for _, result in pairs]))
        tallies = each(_TALLY, [Each("named"), *values], keys)
        for thread, result in pairs:
            record = records.get(result)
            if record is None or result not in details:
                continue
            _detail_from(boards[thread], thread, record, details[result][0])
            record["tally"] = _tally_from(record, tallies.get(result, [])) if _counted(record) else None
            record["rule"] = (rules[result][0]["rule"] if result in rules and record.get("event_kind") == "DECISION"
                              and record.get("ballot") is not None else None)
            record["rule_clauses"] = _clauses_from(record, clauses.get(result, []))
            found[(thread, result)] = record
    return found


@transaction.atomic
def result_post(
    *, credential, organism_uuid, thread_uuid, result_uuid, circle_uuid=None, governance_only=False, detail=False,
    tally=False
):
    """Return one released result to a reader admitted to it, who need not be admitted to its Topic.

    With ``detail`` the result also carries ``_result_detail``'s fields for the result page, and
    with ``detail`` or ``tally`` the closed vote's ``tally`` (``_tally``). The default leaves the
    summary exactly as its other callers read it.
    """
    actor = disc._actor(credential)
    board = _scope(actor, organism_uuid, circle_uuid, thread_uuid, include_reply_grant=detail)
    if governance_only and board["circle_kind"] != "GOVERNANCE":
        raise disc.DiscussionUnavailable()
    record = _result(board["board_uuid"], thread_uuid, result_uuid)
    if detail:
        _result_detail(board, circle_uuid, thread_uuid, record)
        if board["circle_kind"] == "GOVERNANCE":
            from core import meeting_history
            history = meeting_history.read(credential=credential, organism_uuid=organism_uuid,
                                           circle_uuid=circle_uuid, thread_uuid=thread_uuid, result_uuid=result_uuid)
            if history:
                record["meeting_record"] = history
        record["contributions"] = _contributions_at_result(board, thread_uuid, result_uuid)
        record["own_answer"] = _own_answer(board, thread_uuid, actor, record)
    elif tally:
        record["tally"] = _tally(board["board_uuid"], thread_uuid, record)
    if governance_only and (detail or tally) and record.get("ballot"):
        from src.intevia.services import settled_policy
        effect = settled_policy._from_admitted_result(credential, organism_uuid, thread_uuid, record)
        if effect is not None:
            record["settled_policy"] = effect
    return record


def _permitted_versions(rows, actor, organism_uuid):
    _project_authorities(rows, actor, organism_uuid)
    for row in rows:
        source = row["authority_source"]
        if not _settings_enterer_visible(source):
            row.pop("actor_identity_uuid", None)
            row.pop("enterer_identity_uuid", None)
        if source["kind"] == "CQ_RESULT" and "result_post" not in source:
            row.pop("decision", None)
            row.pop("evidence_reference", None)
    return rows


_VERSION_EVIDENCE = """a.authority_source,a.fingerprint,a.received_at,e.occurred_at,
    a.effective_at AS act_effective_at,a.effective_at AS effective_from,a.recorded_at,
    actor.identity_id AS actor_identity_uuid,enterer.identity_id AS enterer_identity_uuid,
    e.authority_decision_reference,e.evidence_reference"""

_VERSION_JOINS = """FROM public.core_cqact a JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
    JOIN public.core_identity actor ON actor.id=a.actor_id
    JOIN public.core_identity enterer ON enterer.id=e.enterer_identity_id"""


def _circle_versions(owner, circle, actor, organism_uuid, *, version=None):
    """Call only after the Circle register or a particular result admitted this viewer."""
    query = """SELECT 'CIRCLE' AS origin,a.act_uuid,a.act_uuid AS version,c.circle_uuid,
        plan->>'predecessor' AS predecessor,plan->>'previous_choice' AS previous_choice,
        plan->'previous_rule' AS previous_rule,plan->'previous_rule'->>'value' AS previous_value,
        plan->>'choice' AS choice,plan->>'value' AS value,(a.request->>'result')::uuid AS decision,"""
    query += _VERSION_EVIDENCE + " " + _VERSION_JOINS + """
        JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
        JOIN public.core_circle c ON c.id=b.circle_id AND c.parent_organism_id=a.organism_id
        CROSS JOIN LATERAL (SELECT a.facts->'domain_plan' AS plan) domain
        WHERE a.organism_id=%s AND c.id=%s AND a.operation='IMPLEMENT' AND plan->>'domain'='CIRCLE_REPORTING'"""
    args = [owner, circle]
    if version is not None:
        query += " AND a.act_uuid=%s"
        args.append(version)
    return _permitted_versions(disc._rows(query + " ORDER BY a.ordinal", args), actor, organism_uuid)


def _provision_decision(owner, rule, actor, organism_uuid):
    rows = disc._rows(
        """SELECT a.act_uuid AS version,public.cq4_decision(a.act_uuid,a.authority_source) AS decision,"""
        + _VERSION_EVIDENCE + " " + _VERSION_JOINS + """
        WHERE a.organism_id=%s AND a.operation='SETTINGS' AND a.act_uuid=%s""",
        [owner, rule["version"]],
    )
    if not rows:
        raise disc.DiscussionUnavailable()
    return rule | _permitted_versions(rows, actor, organism_uuid)[0]


@transaction.atomic
def reporting_decision(
    *, credential, organism_uuid, thread_uuid, result_uuid, circle_uuid=None
):
    actor = disc._actor(credential)
    board = _scope(actor, organism_uuid, circle_uuid, thread_uuid)
    disc._read_uuid(result_uuid)
    # Start from the result in the authorised scope. A caller cannot substitute an LO settings ID.
    rows = disc._rows(
        """SELECT a.facts->'reporting_rule' AS rule,b.circle_id FROM public.core_cqact a
        JOIN public.core_discboard b USING(board_uuid)
        WHERE operation IN ('SETTLE','CLOSE','NO_BALLOT') AND board_uuid=%s AND thread_uuid=%s AND act_uuid=%s""",
        [board["board_uuid"], thread_uuid, result_uuid],
    )
    if not rows:
        raise disc.DiscussionUnavailable()
    rule, circle = rows[0]["rule"], rows[0]["circle_id"]
    if rule.get("origin") == "ELECTION":
        return rule
    version = rule["version"]
    owner = board["organism_id"]
    if rule.get("origin") == "CONSTITUTION":
        return _provision_decision(owner, rule, actor, organism_uuid)
    if rule.get("origin") == "CIRCLE":
        versions = _circle_versions(owner, circle, actor, organism_uuid, version=version)
        if not versions:
            raise disc.DiscussionUnavailable()
        return versions[0]
    inheritance = {}
    if "inheritance_version" in rule:
        versions = _circle_versions(owner, circle, actor, organism_uuid, version=rule["inheritance_version"])
        if not versions:
            raise disc.DiscussionUnavailable()
        inheritance = {"inheritance_decision": versions[0]}
    rows = disc._rows(
        """SELECT 'LO' AS origin,lo.organism_id AS organism_uuid,r.version,r.predecessor,
        r.previous_value,r.value,r.previous_scope,r.scope,r.previous_fingerprint,r.value_fingerprint,
        actor.identity_id AS actor_identity_uuid,enterer.identity_id AS enterer_identity_uuid,r.authority_source,r.received_at,r.occurred_at,r.act_effective_at,
        r.effective_from,r.recorded_at,r.decision,r.authority_decision_reference,r.evidence_reference
        FROM public.cq_reporting_rules r JOIN public.core_livingorganism lo ON lo.id=r.organism_id
        JOIN public.core_identity actor ON actor.id=r.actor_id
        JOIN public.core_identity enterer ON enterer.id=r.enterer_identity_id
        WHERE r.organism_id=%s AND r.version=%s""",
        [board["organism_id"], version],
    )
    if rows:
        return _permitted_versions(rows, actor, organism_uuid)[0] | inheritance
    rows = disc._rows(
        """SELECT 'PLATFORM' AS origin,reporting_version AS version,reporting AS value,ruling_basis
                         FROM public.core_cqreportingdefault WHERE reporting_version=%s""",
        [version],
    )
    if not rows:
        raise disc.DiscussionUnavailable()
    return rows[0] | inheritance


@transaction.atomic
def vote_status(
    *, credential, organism_uuid, thread_uuid, ballot_uuid=None, circle_uuid=None
):
    """The latest or exact ballot. Before settlement the only live figures concern participation."""
    actor = disc._actor(credential)
    board = _scope(actor, organism_uuid, circle_uuid, thread_uuid)
    if ballot_uuid is not None:
        disc._read_uuid(ballot_uuid)
    rows = disc._rows(
        """SELECT public.intevia_clock_statement() AS read_at,o.act_uuid AS ballot,o.facts->>'event_kind' AS event_kind,
         o.effective_at AS opened_at,(o.facts->>'deadline')::timestamptz AS deadline,
         o.facts->'reporting_rule' AS reporting_rule,o.facts->'attempt' AS attempt,
         (o.facts->>'version')::uuid AS wording_version,r.act_uuid AS result_uuid
         FROM public.core_cqact o LEFT JOIN public.core_cqact r ON r.thread_uuid=o.thread_uuid AND
           ((r.operation='SETTLE' AND r.request->>'ballot'=o.act_uuid::text) OR
            (r.operation='CLOSE' AND r.request ? 'activation' AND r.facts->>'ballot'=o.act_uuid::text))
         WHERE o.board_uuid=%s AND o.thread_uuid=%s AND o.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
            AND (%s::uuid IS NULL OR o.act_uuid=%s) ORDER BY o.ordinal DESC LIMIT 1""",
        [board["board_uuid"], thread_uuid, ballot_uuid, ballot_uuid],
    )
    if not rows and ballot_uuid is None:
        outcomes = disc._rows(
            _RESULT + " AND a.operation IN ('CLOSE','NO_BALLOT')",
            [board["board_uuid"], thread_uuid],
        )
        if outcomes:
            post = _present(outcomes[0])
            return {
                "phase": "CLOSED"
                if post["count"]["kind"] in ("NO_DECISION_COORDINATOR_CLOSED", "NO_DECISION_BOARD_ACTIVATED")
                else "RESULT",
                "ballot": None,
                "result_uuid": post["post_uuid"],
                "result": post,
            }
    if not rows:
        raise disc.DiscussionUnavailable()
    status = rows[0]
    read_at = status.pop("read_at")
    if status["event_kind"] == "ELECTION":
        receipts = disc._rows(
            """SELECT act_uuid AS receipt FROM public.core_cqact
               WHERE operation='ANSWER' AND request->>'ballot'=%s AND actor_id=%s""",
            [str(status["ballot"]), actor.pk],
        )
        status["own_receipt"] = receipts[0]["receipt"] if receipts else None
    if status["result_uuid"] is not None:
        status["result"] = _result(
            board["board_uuid"], thread_uuid, status["result_uuid"]
        )
        status["phase"] = (
            "CLOSED" if status["result"]["count"]["kind"] == "NO_DECISION_BOARD_ACTIVATED" else "RESULT"
        )
        return status
    status.update(
        disc._rows(
            """SELECT CASE WHEN %s::timestamptz>=%s THEN 'AWAITING_SETTLEMENT'
        ELSE 'VOTING' END AS phase,count(*) AS eligible,count(e.choice) AS participated
        FROM public.cq_ballot_entries(%s,%s) e""",
            [
                read_at,
                status["deadline"],
                status["ballot"],
                min(read_at, status["deadline"]),
            ],
        )[0]
    )
    if status["reporting_rule"]["value"] == "NAMED":
        status["participation"] = disc._rows(
            # The name as it is shown now, by the same reader closed votes use: never the stored copy.
            """SELECT e.identity_uuid AS identity,""" + vote_member_label_sql("e.person", "b.organism_id", "b.board_uuid") + """ AS name,
            e.choice IS NOT NULL AS answered FROM public.cq_ballot_entries(%s,%s) e
            JOIN public.core_discboard b ON b.board_uuid=%s
            ORDER BY e.person""",
            [status["ballot"], min(read_at, status["deadline"]), board["board_uuid"]],
        )
    return status


def _project_authorities(records, actor, organism_uuid, database_alias="default"):
    """Project only the exact, currently visible result links, in one read for a register."""
    linked = []
    for row in records:
        source = row.get("authority_source") or {}
        collective = source.get("kind") == "CQ_RESULT"
        reference = (
            source.get("reference") if collective else source.get("referral_result")
        )
        if reference:
            linked.append((row, source, collective, reference))
    if not linked:
        return
    with connections[database_alias].cursor() as cursor:
        cursor.execute(
            """
            SELECT r.act_uuid::text AS reference,jsonb_build_object('board',r.board_uuid,'circle',c.circle_uuid,
                'thread',r.thread_uuid,'result_post',r.act_uuid,'ballot',o.act_uuid,
                'wording_version',r.facts->'version','attachment_fingerprint',r.facts->'attachment_fingerprint',
                'counting_rule',(o.facts->'rules')-'provisions'-'applied_provisions') AS trace
            FROM public.core_cqact r JOIN public.core_livingorganism lo ON lo.id=r.organism_id
            JOIN public.core_discboard b ON b.board_uuid=r.board_uuid LEFT JOIN public.core_circle c ON c.id=b.circle_id
            LEFT JOIN public.core_cqact o ON o.act_uuid=(r.facts->>'ballot')::uuid
            WHERE r.act_uuid=ANY(%s::uuid[]) AND lo.organism_id=%s
              AND public.cq3_result_visible(r.act_uuid,lo.id,%s,public.intevia_clock_statement())
            """,
            [sorted({item[3] for item in linked}), organism_uuid, actor.pk],
        )
        visible = {row["reference"]: row["trace"] for row in _records(cursor)}
    for row, source, collective, reference in linked:
        if collective:
            projected = {"kind": source["kind"], "route": source["route"]}
            if reference in visible:
                projected.update(reference=reference, **visible[reference])
        else:
            projected = dict(source)
            if reference in visible:
                projected["referral"] = visible[reference]
            else:
                projected.pop("referral_result")
        row["authority_source"] = projected


def _settings_enterer_visible(source):
    """A settings trace must not identify the last voter in a totals-only ballot."""
    if source["kind"] != "CQ_RESULT":
        return True
    return source.get("counting_rule", {}).get("reporting") == "NAMED"


def _authority_trace(source, actor, organism_uuid):
    row = {"authority_source": source}
    _project_authorities([row], actor, organism_uuid)
    return row["authority_source"]


@transaction.atomic
def implementation_record(
    *, credential, organism_uuid, thread_uuid, result_uuid, circle_uuid=None
):
    """Follow a result to the single act it implemented. A result can have no effect."""
    actor = disc._actor(credential)
    board = _scope(actor, organism_uuid, circle_uuid, thread_uuid)
    result = _result(board["board_uuid"], thread_uuid, result_uuid)
    rows = disc._rows(
        """
        SELECT i.act_uuid AS implementation,i.authority_source,
               i.facts->'domain_plan'->>'domain' AS domain,
               g.act_uuid AS gi_act,g.version_uuid AS gi_version,
               CASE WHEN i.facts->'domain_plan'->>'domain'='ELECTION' THEN jsonb_build_object(
                   'result',i.request->'result','ballot',i.facts->'domain_plan'->'ballot',
                   'winner',i.facts->'domain_plan'->'winner'->'person','nomination',i.facts->'domain_plan'->'winner'->'nomination',
                   'consent',i.facts->'domain_plan'->'winner'->'consent','place',i.facts->'domain_plan'->'place',
                   'body',i.facts->'domain_plan'->'body','binding',i.facts->'domain_plan'->'binding',
                   'version',i.facts->'domain_plan'->'law_version','provision',i.facts->'domain_plan'->'provision',
                   'start',i.facts->'domain_plan'->'start','end',i.facts->'domain_plan'->'end') END AS election,
               l.binding_uuid AS adopted_binding,ending.binding_id AS ended_binding,
               p.permission_uuid AS release_permission,p.authority_source AS permission_source,
               f.fact_uuid AS publication,s.act_uuid AS settings_version,
               CASE WHEN i.facts#>>'{domain_plan,domain}'='BOARD_RESTORE'
                    THEN (i.facts->'domain_plan')-'circle_id' END AS restoration_decision,
               CASE WHEN rr.activation IS NOT NULL THEN jsonb_build_object(
                 'activation',rr.activation,'effective_at',restored.effective_at,'enterer',presenter.identity_id,
                 'recorded_at',restored.recorded_at,'facts',rr.facts) END AS restored_board,
               i.facts->'domain_plan'->'committee' AS committee,
               CASE WHEN i.facts->'domain_plan'->>'domain'='CIRCLE_REPORTING' THEN i.act_uuid END AS circle_reporting_version
          FROM public.core_cqact i JOIN public.core_livingorganismevent e ON e.event_uuid=i.act_uuid
          LEFT JOIN public.core_c108restoration rr ON rr.result::text=i.request->>'result'
          LEFT JOIN public.core_circlestateevent restored ON restored.event_uuid=rr.activation
          LEFT JOIN public.core_identity presenter ON presenter.id=restored.enterer_identity_id
          LEFT JOIN public.core_cqact s ON s.organism_id=i.organism_id AND s.operation='SETTINGS'
             AND s.request->>'result'=i.request->>'result'
          LEFT JOIN public.core_giact g ON g.act_uuid=(i.facts->'domain_plan'->'payload'->>'request')::uuid
          LEFT JOIN public.core_organismlawbinding l ON l.adoption_event_id=e.id
          LEFT JOIN public.core_organismlawending ending ON ending.end_event_id=e.id
          LEFT JOIN public.core_libreleasepermission p ON p.version_id=(i.facts->'domain_plan'->>'version')::bigint
             AND i.facts->'domain_plan'->>'domain' IN ('PUBLISH_POLICY','RELEASE_POLICY')
          LEFT JOIN public.core_libpublicationfact f ON f.operation_uuid=%s AND f.kind='PUBLICATION'
         WHERE i.operation='IMPLEMENT' AND i.board_uuid=%s AND i.thread_uuid=%s AND i.request->>'result'=%s
         """,
        [result_uuid, board["board_uuid"], thread_uuid, str(result_uuid)],
    )
    if not rows:
        return {"result": result["post_uuid"], "effect": None}
    effect = {key: value for key, value in rows[0].items() if value is not None}
    effect["authority_source"] = _authority_trace(
        effect["authority_source"], actor, organism_uuid
    )
    if "permission_source" in effect:
        effect["permission_source"] = _authority_trace(
            effect["permission_source"], actor, organism_uuid
        )
        permission = effect["permission_source"]
        if permission["kind"] == "CQ_RESULT" and "result_post" not in permission:
            effect.pop("release_permission")
    if "restored_board" in effect:
        seats = effect["restored_board"]["facts"]["seats"]
        # The tenure records the trustees. A cross-body award link keeps the
        # originating result's audience, including a recognition decided by CQ.
        visible = {str(row["award"]) for row in disc._rows(
            """SELECT a.act_uuid AS award FROM public.core_cqact a
               WHERE a.act_uuid=ANY(%s::uuid[]) AND (
                 (a.operation='RECOGNISE' AND a.request->>'result' IS NULL)
                 OR public.cq3_result_visible((a.request->>'result')::uuid,a.organism_id,%s,public.intevia_clock_statement()))""",
            [[seat["award"] for seat in seats], actor.pk],
        )}
        for seat in seats:
            if seat["award"] not in visible:
                for key in ("award", "participation", "decision"):
                    seat.pop(key, None)
    return {"result": result["post_uuid"], "effect": effect}
