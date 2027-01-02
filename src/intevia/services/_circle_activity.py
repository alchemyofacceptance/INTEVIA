"""Project whole-Circle calendar shares for an already admitted organisation reader."""

from itertools import groupby

from src.intevia.services import discussion

# Use UTC wall-clock month starts even when the database session has another time zone.
# A person belongs to the month's denominator once if an active place overlaps it.
# At each historical month end, only evidence then known may establish a place.
_MONTHS = """
WITH selected AS (
    SELECT c.id, c.parent_organism_id AS owner_id, birth.effective_at AS born
      FROM public.core_circle c
      JOIN public.core_circlestateevent birth ON birth.circle_id=c.id AND birth.sequence=1
     WHERE c.parent_organism_id=%(owner)s AND c.id=%(circle)s
       AND greatest(birth.effective_at,birth.received_at,birth.recorded_at)<=%(cut)s
), months AS (
    SELECT m::date AS month, m AT TIME ZONE 'UTC' AS starts,
           least(%(cut)s, ((m + interval '1 month') AT TIME ZONE 'UTC') - interval '1 microsecond') AS through
      FROM selected s
      CROSS JOIN LATERAL generate_series(date_trunc('month',s.born AT TIME ZONE 'UTC'),
          date_trunc('month',%(cut)s::timestamptz AT TIME ZONE 'UTC'), interval '1 month') AS series(m)
), places AS (
    SELECT p.id, p.effective_at, p.received_at, p.recorded_at, om.id AS membership_id, i.identity_id::text AS person
      FROM selected s
      JOIN public.core_circleparticipation p ON p.circle_id=s.id
      JOIN public.core_organismmembership om ON om.id=p.membership_id AND om.living_organism_id=s.owner_id
      JOIN public.core_identity i ON i.id=om.identity_id
), members AS (
    SELECT DISTINCT m.month, p.person
      FROM months m JOIN places p ON greatest(p.effective_at,p.received_at,p.recorded_at)<=m.through
     WHERE EXISTS (
        -- Check the start of the overlap and any later return to ACTIVE within it.
        SELECT FROM (
            SELECT greatest(m.starts,p.effective_at) AS instant
            UNION ALL
            SELECT t.effective_at FROM public.core_organismmembershiptransition t
             WHERE t.membership_id=p.membership_id AND t.resulting_state='ACTIVE'
               AND t.effective_at>greatest(m.starts,p.effective_at)
               AND greatest(t.effective_at,t.received_at,t.recorded_at)<=m.through
        ) candidate
        WHERE NOT EXISTS (
            SELECT FROM public.core_circleparticipationend e
             WHERE e.participation_id=p.id AND e.effective_at<=candidate.instant
               AND e.received_at<=m.through AND e.recorded_at<=m.through
        ) AND public.s015_fold_effective_state(
            'core_organismmembership',p.membership_id,candidate.instant,m.through
        )='ACTIVE'
     )
), ballots AS (
    SELECT o.act_uuid AS ballot, r.act_uuid IS NULL AS pending,
           CASE WHEN r.act_uuid IS NULL THEN (o.facts->>'deadline')::timestamptz
                ELSE (r.facts->>'closed_at')::timestamptz END AS closed_at,
           r.facts->'count'->>'participated' AS expected,
           r.facts->'participation_record' AS evidence
      FROM selected s
      JOIN public.core_discboard b ON b.organism_id=s.owner_id AND b.circle_id=s.id
      JOIN public.core_cqact o ON o.board_uuid=b.board_uuid AND o.organism_id=b.organism_id
      LEFT JOIN public.core_cqact r ON r.board_uuid=o.board_uuid AND r.thread_uuid=o.thread_uuid
       AND r.organism_id=o.organism_id AND r.operation='SETTLE' AND r.request->>'ballot'=o.act_uuid::text
       AND greatest(r.received_at,r.effective_at,r.recorded_at)<=%(cut)s
     WHERE o.thread_uuid=ANY(%(topics)s::uuid[])
       AND o.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
       AND o.facts->>'phase'='VOTING' AND o.facts->>'event_kind'='DECISION'
       AND greatest(o.received_at,o.effective_at,o.recorded_at)<=%(cut)s
       AND NOT EXISTS (
           SELECT FROM public.core_cqact stop
            WHERE stop.board_uuid=o.board_uuid AND stop.thread_uuid=o.thread_uuid
              AND stop.operation='CLOSE' AND stop.facts->>'ballot'=o.act_uuid::text
              AND greatest(stop.received_at,stop.effective_at,stop.recorded_at)<=%(cut)s
       )
), closed AS (
    SELECT date_trunc('month',closed_at AT TIME ZONE 'UTC')::date AS month, ballot, pending, expected, evidence
      FROM ballots WHERE closed_at<=%(cut)s
), answered AS (
    -- A result records standing at close, even for totals-only reporting. No answer choice is read.
    SELECT DISTINCT c.month, c.ballot, item->>'identity' AS person
      FROM closed c CROSS JOIN LATERAL jsonb_array_elements(
          CASE WHEN jsonb_typeof(c.evidence)='array' THEN c.evidence ELSE '[]'::jsonb END
      ) item
     WHERE item->>'status'='ANSWERED'
), checks AS (
    SELECT c.month, c.ballot, c.pending, c.expected, count(a.ballot) AS replies, count(m.person) AS matched,
           jsonb_typeof(c.evidence) AS shape
      FROM closed c LEFT JOIN answered a USING (month,ballot)
      LEFT JOIN members m ON m.month=c.month AND m.person=a.person
     GROUP BY c.month,c.ballot,c.pending,c.expected,jsonb_typeof(c.evidence)
), results AS (
    SELECT month, bool_or(pending) AS pending,
           bool_or(NOT pending AND (shape IS DISTINCT FROM 'array' OR replies<>matched
                                     OR expected IS DISTINCT FROM matched::text)) AS broken
      FROM checks GROUP BY month
), totals AS (
    SELECT month, count(*) AS size FROM members GROUP BY month
), shares AS (
    SELECT month, count(DISTINCT person) AS answered FROM answered GROUP BY month
), events AS (
    -- An answer is no proof that somebody came. One yes counts a member once for the month in which the event begins.
    SELECT v.month, count(DISTINCT m.person) AS coming
      FROM (SELECT v.id, date_trunc('month',v.starts_at AT TIME ZONE 'UTC')::date AS month
              FROM selected s JOIN public.core_circleevent v ON v.circle_id=s.id
             WHERE v.starts_at IS NOT NULL AND NOT EXISTS (
                SELECT FROM public.core_circleeventchange x WHERE x.event_id=v.id AND x.kind='cancelled')) v
      JOIN months USING (month)
      LEFT JOIN public.core_circleeventreply y ON y.event_id=v.id AND y.coming
      LEFT JOIN public.core_identity i ON i.id=y.person_id
      LEFT JOIN members m ON m.month=v.month AND m.person=i.identity_id::text
     GROUP BY v.month
)
SELECT m.month, coalesce(t.size,0) AS size, coalesce(a.answered,0) AS answered,
       r.month IS NOT NULL AS has_votes, coalesce(r.pending,false) AS pending, coalesce(r.broken,false) AS broken,
       e.month IS NOT NULL AS has_events, coalesce(e.coming,0) AS coming
  FROM months m LEFT JOIN totals t USING (month) LEFT JOIN shares a USING (month)
  LEFT JOIN results r USING (month) LEFT JOIN events e USING (month) ORDER BY m.month DESC
"""


def read(owner_id, circle_id, cut, open_topics):
    rows = discussion._rows(_MONTHS, {"owner": owner_id, "circle": circle_id, "cut": cut, "topics": open_topics})
    if not rows:
        return {"unavailable": True}
    years = []
    for year, months in groupby(rows, key=lambda row: row["month"].year):
        entries = []
        for row in months:
            broken = row["broken"] or row["answered"] > row["size"]
            entries.append({
                "month": row["month"], "size": row["size"], "has_votes": row["has_votes"],
                "unavailable": broken, "answered": None if broken or row["pending"] else row["answered"],
                "has_events": row["has_events"], "coming": row["coming"],
            })
        years.append({"year": str(year), "months": entries})
    return {"years": years}
