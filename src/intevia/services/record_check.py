"""Compare one record of an organisation with the fingerprint written with it and with a public list.

It reads and changes nothing. The caller has admitted the reader to the record. Every answer says only what was
compared: ``core/record_check.py`` puts it into words.
"""
from datetime import timedelta

from django.db import transaction

from src.intevia.services import discussion, office_record

MATCH, DIFFERS, NOT_YET, UNREAD = "match", "differs", "not-yet", "unread"
SHORTER, UNCERTAIN = "shorter", "uncertain"
#: An entry gets its time a moment before it is saved. One written this shortly before a list was made may be missing from it.
JUST_BEFORE = timedelta(minutes=5)
#: How long the database may take to make the fingerprints again, in milliseconds.
LIMIT = 20000


def open_laws(credential, org, bindings):
    """Of these laws, the ones whose adoption this reader may open: those that this organisation adopted itself and,
    where the Board voted, only where the reader may see what the vote did (as office_record judges it)."""
    if not bindings:
        return set()
    rows = discussion._rows("""
        SELECT b.binding_uuid AS binding, b.version_id AS version, b.law_class AS class_name, b.decision_route, e.event_uuid AS act
          FROM public.core_organismlawbinding b JOIN public.core_livingorganism lo ON lo.id=b.organism_id
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id AND e.living_organism_id=lo.id
         WHERE lo.organism_id=%s AND b.binding_uuid=ANY(%s::uuid[])""", [org, list(bindings)])
    return {law["binding"] for law in rows
            if law["decision_route"] != "CQ_GOVERNANCE_CIRCLE" or office_record._board_adoption(credential, org, law)[2]}


def compare(owner_id, event_uuid, listed):
    """Make the fingerprints again and compare them. None where there is no such record.

    ``listed`` is what stamp_watch.newest_list gives, or None. ``whole`` says whether this record still gives the
    fingerprint written with it. ``follows`` says whether each record after it does too, and names the one before.
    ``held`` is True where the public list holds a fingerprint of this same line, at the same place."""
    with transaction.atomic():
        discussion._rows("SELECT set_config('statement_timeout',%s,true) AS done", [str(LIMIT)])
        found = discussion._rows("""
            SELECT sequence, recorded_at, (SELECT max(n.sequence) FROM public.core_livingorganismevent n
                                            WHERE n.living_organism_id=e.living_organism_id) AS newest
              FROM public.core_livingorganismevent e WHERE e.living_organism_id=%s AND e.event_uuid=%s""", [owner_id, event_uuid])
        if len(found) != 1:
            return None
        first, last, recorded = found[0]["sequence"], found[0]["newest"], found[0]["recorded_at"]
        held = None
        due = bool(listed) and recorded <= listed["at"] - JUST_BEFORE
        gap = None
        if listed:
            # Which line of the list is this organisation's is not said there. No two records share a fingerprint, so the
            # fingerprint itself finds the line, and it must stand at the same place there as here.
            heads = listed["heads"]
            same = discussion._rows("""SELECT sequence, recorded_at, l1_commitment FROM public.core_livingorganismevent
                WHERE living_organism_id=%s AND l1_commitment=ANY(%s) LIMIT 2""",
                                    [owner_id, list(heads)])
            # One snapshot has at most one head for this line, already written at its boundary.
            if same and (len(same) != 1 or heads[same[0]["l1_commitment"]] != same[0]["sequence"]
                         or same[0]["recorded_at"] > listed["at"]
                         or same[0]["sequence"] >= first and recorded > listed["at"]
                         or same[0]["sequence"] < first and recorded <= listed["at"] - JUST_BEFORE):
                listed, due = None, False
            elif same and same[0]["sequence"] >= first:
                held, last = True, same[0]["sequence"]
            else:
                held = False
                if due and not same and max(heads.values(), default=0) > last:
                    # The public lines are anonymous. A longer line alone could belong to someone else.
                    # Exclude lengths too short to include even our newest entry due at the boundary.
                    floor = discussion._rows("""SELECT max(sequence) AS due FROM public.core_livingorganismevent
                        WHERE living_organism_id=%s AND sequence<=%s AND recorded_at<=%s""",
                                             [owner_id, last, listed["at"] - JUST_BEFORE])[0]["due"]
                    gap = UNCERTAIN if any(floor <= n <= last for n in heads.values()) else SHORTER
        made = discussion._rows("""
            WITH line AS (
                SELECT e.sequence, e.id, e.predecessor_id, e.predecessor_l1_commitment, e.l1_commitment,
                       e.l1_commitment IS NOT DISTINCT FROM public.s015_0022_digest('s015r1', public.s015_0022_l1_preimage(
                           'public.core_livingorganismevent'::regclass, to_jsonb(e))) AS whole
                  FROM public.core_livingorganismevent e WHERE e.living_organism_id=%(owner)s AND e.sequence BETWEEN %(first)s AND %(last)s),
            joined AS (
                SELECT sequence, whole, predecessor_id IS NOT DISTINCT FROM lag(id) OVER w
                       AND predecessor_l1_commitment IS NOT DISTINCT FROM lag(l1_commitment) OVER w
                       AND sequence=lag(sequence) OVER w+1 AS follows FROM line WINDOW w AS (ORDER BY sequence))
            SELECT bool_or(whole) FILTER (WHERE sequence=%(first)s) AS whole,
                   coalesce(bool_and(whole AND follows IS TRUE) FILTER (WHERE sequence>%(first)s),true)
                   AND count(*)=%(last)s-%(first)s+1 AS follows FROM joined""", {"owner": owner_id, "first": first, "last": last})[0]
    if not made["whole"] or not made["follows"]:
        state = DIFFERS
    elif due and not held:
        state = gap or DIFFERS
    else:
        state = UNREAD if not listed else MATCH if held else NOT_YET
    return {"state": state, "whole": made["whole"], "follows": made["follows"], "held": held, "due": due,
            "recorded_at": recorded, "list_at": listed["at"] if listed else None}
