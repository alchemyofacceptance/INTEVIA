# The Board's voting Policy (direction 794): its text, written by the database from its values, and the kept draft.
# The lists of what a value may be stand in one place, the database (migration 0560). Nothing here writes a sentence.
import json

from django.db import Error, connection, transaction

from core import models
from src.intevia.services import circle_requests, discussion
from src.intevia.services.clock import database_now

STEPS = ("before", "vote", "count")
NEWER = "Somebody saved this draft after you opened it. Nothing was saved. Read the draft as it is now."
VALUE = "One of these choices is not one that INTEVIA offers. Nothing was saved."
OFFICE = "Only an Organisation Coordinator works on this draft."


class PolicyRefused(Exception):
    def __init__(self, code, cause):
        super().__init__(cause)
        self.code, self.cause = code, cause


def _refusal(error):
    words = str(error)
    if "BOARD_VOTING_POLICY_VALUE" in words:
        return PolicyRefused("VALUE", VALUE)
    return PolicyRefused("UNAVAILABLE", "INTEVIA could not save this just now. Nothing was saved.")


def text(values):
    # The whole text for these values. Refused where a value is missing or outside the lists.
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT public.board_voting_policy_text(%s::jsonb)", [_json(values)])
            return cursor.fetchone()[0]
    except Error as error:
        raise _refusal(error) from None


def rules(values):
    # The same values as the rules that the count reads. The text says what these do.
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT public.board_voting_policy_rules(%s::jsonb)", [_json(values)])
            found = cursor.fetchone()[0]
            return json.loads(found) if isinstance(found, str) else found
    except Error as error:
        raise _refusal(error) from None


def fault(values, whole=False):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.board_voting_policy_fault(%s::jsonb,%s)", [_json(values), whole])
        return cursor.fetchone()[0]


def _json(values):
    return json.dumps(values, sort_keys=True, separators=(",", ":"))


def write(organisation, values, *, advice=(), compared_with=None):
    # Keep a text. The database writes its words, digest, version and time; a row is never changed afterwards.
    try:
        with transaction.atomic():
            row = models.VotingPolicyText.objects.create(
                living_organism=organisation, policy_values=values, advice=list(advice), compared_with=compared_with or {},
                version=0, text="", digest="", written_at=database_now())
            row.refresh_from_db()
            return row
    except Error as error:
        raise _refusal(error) from None


def says(row):
    # Whether a kept text is still what the database writes from its values. The effect asks this before a Policy counts.
    return row.text == text(row.policy_values)


def adopted(organisation):
    # The newest voting Policy that the Board adopted, as the database reads it now (migration 0650), or None. Its ``state`` is
    # IN_FORCE, ENDED, or OTHER_WORDS: INTEVIA no longer writes the words that the Board adopted from their values.
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.board_voting_policy_at(%s,%s)", [organisation.pk, database_now()])
        found = cursor.fetchone()[0]
    return json.loads(found) if isinstance(found, str) else found


def over(rules, clauses, policy):
    # These rules of the Board with the Policy in force laid over them, and the constitution's clauses left as they are: the
    # database's own step for a ballot, so a page shows what a vote will be counted by.
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.cq_policy_rules(%s::jsonb,%s::jsonb)",
                       [json.dumps({**rules, "applied_provisions": list(clauses)}, default=str), json.dumps(policy)])
        found = cursor.fetchone()[0]
    return json.loads(found) if isinstance(found, str) else found


def draft(organisation):
    return models.VotingPolicyDraft.objects.filter(living_organism=organisation).first()


def asked(organisation):
    # Each time the Board was asked to adopt a kept text, oldest first: its Topic, the text, and how it ended. ``ended`` is None
    # while the Board is deciding. A first version is a law put to the Board; a later one is a signed revision of that law.
    rows = discussion._rows("""
        SELECT i.thread_uuid AS thread, c.circle_uuid AS circle, i.effective_at AS at, kept.text_uuid AS text, put.reference,
               (SELECT jsonb_build_object('at', x.effective_at, 'act', x.act_uuid, 'how', x.operation,
                         'kind', x.facts->'count'->>'kind', 'carried', coalesce(public.cq3_qualified(x.facts->'count'->>'kind'), false),
                         'disposition', x.facts->>'disposition')
                  FROM public.core_cqact x
                 WHERE x.thread_uuid=i.thread_uuid AND x.ordinal>i.ordinal
                   AND (x.facts->'count'->>'kind' IS NOT NULL OR x.operation IN ('WITHDRAW','CLOSE'))
                   AND NOT EXISTS(SELECT FROM public.meeting_returns r WHERE r.receipt=x.act_uuid)
                 ORDER BY x.ordinal LIMIT 1) AS ended
          FROM public.core_cqact i JOIN public.core_discboard b ON b.board_uuid=i.board_uuid JOIN public.core_circle c ON c.id=b.circle_id
          JOIN LATERAL (
              SELECT i.request#>>'{attachment,text}' AS words, i.request#>>'{attachment,spec,resource}' AS reference
               WHERE i.request#>>'{attachment,kind}'='LAW'
              UNION ALL SELECT h.wording, NULL FROM public.core_policyproposalstart s
                JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id WHERE s.thread_uuid=i.thread_uuid) put ON true
          JOIN LATERAL (SELECT t.text_uuid FROM public.core_votingpolicytext t
                         WHERE t.living_organism_id=i.organism_id AND t.text=put.words AND t.written_at<=i.recorded_at
                         ORDER BY t.version DESC LIMIT 1) kept ON true
         WHERE i.operation='INITIATE' AND i.organism_id=%s ORDER BY i.ordinal""", [organisation.pk])
    found = {}
    for row in rows:
        row["ended"] = json.loads(row["ended"]) if isinstance(row["ended"], str) else row["ended"]
        found[row["thread"]] = row
    return list(found.values())


def law_now(organisation):
    # The law that is the Board's voting Policy, in the version in force now, whatever its words, or None. A Board that gave
    # it other words has still one voting Policy, and its next version is a version of that law.
    rows = discussion._rows("""
        SELECT b.binding_uuid AS binding, b.version_id AS version, v.version_number AS number, r.resource_id AS reference
          FROM public.core_organismlawbinding b JOIN public.core_libraryresourceversion v ON v.id=b.version_id
          JOIN public.core_libraryresource r ON r.id=b.resource_id
         WHERE b.organism_id=%s AND b.law_class='POLICY'
           AND public.l_visible_window(b,public.intevia_clock_statement(),public.intevia_clock_statement())
           AND EXISTS(SELECT FROM public.core_libraryresourceversion w JOIN public.core_votingpolicytext t ON t.text=w.content
                        JOIN public.core_organismlawbinding a ON a.version_id=w.id AND a.organism_id=b.organism_id
                         AND a.decision_route='CQ_GOVERNANCE_CIRCLE'
                       WHERE w.resource_id=b.resource_id AND t.living_organism_id=b.organism_id)
         ORDER BY b.in_force_from DESC LIMIT 1""", [organisation.pk])
    return rows[0] if rows else None


def wrote(org, content):
    # Whether these words are a text that INTEVIA wrote for this organisation's voting Policy.
    return models.VotingPolicyText.objects.filter(living_organism__organism_id=org, text=content).exists()


def save(organisation, person, values, *, steps=(), seen=0, began_with=None):
    # ``seen`` is the count of saves on the page that is being saved: 0 where there was no draft yet. ``began_with`` is the rule
    # in force beside each choice of the step that is saved.
    try:
        with transaction.atomic():
            at = database_now()
            if not circle_requests.is_organisation_coordinator(organisation.pk, person.pk, at):
                raise PolicyRefused("OFFICE", OFFICE)
            done = [step for step in STEPS if step in steps]
            models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
            row = models.VotingPolicyDraft.objects.select_for_update().filter(living_organism=organisation).first()
            if (row.saves if row else 0) != seen:
                raise PolicyRefused("NEWER", NEWER)
            if row is None:
                row = models.VotingPolicyDraft.objects.create(living_organism=organisation, policy_values=values, steps=done,
                                                              began_with=began_with or {}, saved_by=person, saves=0, saved_at=at)
                row.refresh_from_db()
                return row
            row.policy_values, row.steps, row.saved_by = values, done, person
            row.began_with = {**row.began_with, **(began_with or {})}
            row.save(update_fields=["policy_values", "steps", "began_with", "saved_by", "saves", "saved_at"])
            row.refresh_from_db()
            return row
    except Error as error:
        raise _refusal(error) from None
