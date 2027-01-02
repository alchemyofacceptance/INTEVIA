"""The Board's authority to decide in Discussion, independent of the numerical rules."""
from hashlib import sha256
from uuid import UUID

from django.urls import reverse

from core import models, voting_rules
from src.intevia.services import discussion, person_names

MEETING_ONLY = "The trustees can decide only at a meeting. INTEVIA cannot hold a vote at a meeting yet."
QUESTION = "Does your constitution let the trustees decide outside a meeting?"
OPTIONS = (("YES", "Yes"), ("SILENT", "It does not say"), ("NO", "No, only at a meeting"))
NEEDED = "Before you switch voting on, answer the question about decisions outside a meeting."
STALE = "This page has changed. Read it again before you answer."
WAIT = ("A Suggestion is before the Board now.",
        "You can change this answer when it has ended.",
        "Nothing was changed.")
ADVICE = ("Your organisation recorded that the constitution does not say whether trustees may decide outside a meeting.",
          "Take advice before you rely on a vote in Discussion.")

NO_BALLOT = "No vote opened. The trustees could decide only at a meeting."


def only_words():
    return "The trustees can decide only at a meeting. " + voting_rules.meeting_vote_words()



def question_notice(thread):
    """Distinguish a blocked question from an actual ballot, including after the Board changes its answer."""
    rows = discussion._rows("""
        SELECT a.operation, a.facts#>>'{count,kind}' AS kind,
               CASE WHEN h.phase IN ('PREPARATION','CLARITY')
                    THEN public.cq_meeting_only(h.organism_id,h.board_uuid,h.thread_uuid) END AS blocked
          FROM public.cq_phases h JOIN public.core_cqact a ON a.act_uuid=h.act_uuid
         WHERE h.thread_uuid=%s""", [thread])
    if rows:
        row = rows[0]
        if row["operation"] == "NO_BALLOT" and row["kind"] == "NO_DECISION_MEETING_ONLY":
            return NO_BALLOT
        if row["blocked"]:
            return only_words()
    return ""


def question_notices(threads):
    if not threads:
        return {}
    rows = discussion._rows("""
        SELECT h.thread_uuid, a.operation, a.facts#>>'{count,kind}' AS kind,
               CASE WHEN h.phase IN ('PREPARATION','CLARITY')
                    THEN public.cq_meeting_only(h.organism_id,h.board_uuid,h.thread_uuid) END AS blocked
          FROM public.cq_phases h JOIN public.core_cqact a ON a.act_uuid=h.act_uuid
         WHERE h.thread_uuid=ANY(%s)""", [[UUID(str(thread)) for thread in threads]])
    notices = {}
    for row in rows:
        if row["operation"] == "NO_BALLOT" and row["kind"] == "NO_DECISION_MEETING_ONLY":
            notices[str(row["thread_uuid"])] = NO_BALLOT
        elif row["blocked"]:
            notices[str(row["thread_uuid"])] = only_words()
    return notices


def records(org):
    return models.VotingRuleCheck.objects.filter(
        living_organism__organism_id=org, body="BOARD", line="outside").order_by("-pk")


def latest(org):
    return records(org).first()


def meeting_only(org):
    rows = discussion._rows("""
        SELECT public.board_meeting_only(id) AS meeting_only
          FROM public.core_livingorganism WHERE organism_id=%s
    """, [org])
    return bool(rows and rows[0]["meeting_only"])


def summary(row):
    if row is None:
        return None
    return describe(row.rule["answer"], row.clause_number, row.pk, row.clause_words)


def describe(answer, number, pk, words=""):
    if answer == "SILENT":
        lines = ADVICE
    elif answer == "NO":
        lines = (f"Your organisation recorded that clause {number} says trustees decide at a meeting.",
                 "You can discuss this here.", voting_rules.meeting_vote_words())
    else:
        lines = (f"Your organisation recorded that clause {number} lets the trustees decide outside a meeting.",
                 "INTEVIA follows the voting rules for Discussion.")
    return dict(answer=answer, label=dict(OPTIONS)[answer], lines=lines, number=number,
                anchor=f"answer-{pk}", words=words)


def choices(organisation):
    clauses = voting_rules.clauses_to_name(organisation)
    corrections = voting_rules.review_marks(organisation)[1] if clauses else {}
    return [(c, voting_rules.corrected_words(c, corrections.get(c.pk))) for c in clauses]


def mark(row, clauses):
    return sha256(repr((row.pk if row else None, [(c.pk, c.number, w) for c, w in clauses])).encode()).hexdigest()


class InvalidAnswer(ValueError):
    """An expected refusal whose words can be shown on the form."""


class AnswerWaits(InvalidAnswer):
    """A Board decision is still live."""


def before_board(organisation):
    """Clarity remains live through the Chair's response period, even after its first deadline.

    Preparation and Clarity hold the answer until their due work is recorded: a "No" recorded after the time
    and before that work would stop the vote. Where the due work is itself held back, the time alone ends them.
    """
    return bool(discussion._rows(
        """SELECT 1 FROM public.cq_phases h
           JOIN public.discp_threads t ON t.thread_uuid=h.thread_uuid AND t.board_uuid=h.board_uuid
           WHERE h.organism_id=%s AND t.topic_type='SUGGESTION'
             AND h.phase IN ('PREPARATION','CLARITY','VOTING')
             AND (CASE WHEN h.phase='CLARITY' THEN h.response_deadline ELSE h.deadline END
                    > public.intevia_clock_statement()
                  OR (h.phase<>'VOTING' AND (NOT public.c500_governed_topic(h.thread_uuid)
                                             OR public.c500_recovery_state(h.organism_id)='OPEN')))
             AND public.cq_board_vote(h.board_uuid,h.thread_uuid)
           LIMIT 1""", [organisation.pk]))


def save(organisation, person, data, row, clauses):
    # The caller holds the same registered organisation lock as cq.put_forward.
    if row is not None and before_board(organisation):
        raise AnswerWaits
    if data.getlist("seen") != [mark(row, clauses)]:
        raise InvalidAnswer(STALE)
    answer = data.get("answer")
    if answer not in dict(OPTIONS) or len(data.getlist("answer")) != 1:
        raise InvalidAnswer("Choose one answer.")
    clause, words, number = None, "", ""
    if answer != "SILENT":
        ref = data.get("clause", "").strip()
        if len(data.getlist("clause")) != 1 or not ref:
            raise InvalidAnswer("Give the clause number for this answer.")
        if clauses:
            match = next(((c, w) for c, w in clauses if str(c.pk) == ref), None)
            if not match:
                raise InvalidAnswer(STALE)
            clause, words = match
            number = clause.number
        else:
            if len(ref) > 40 or not ref.isprintable() or not any(c.isalnum() for c in ref):
                raise InvalidAnswer("Give the clause number on one line of up to 40 characters.")
            number = ref
    models.VotingRuleCheck.objects.create(
        living_organism=organisation, body="BOARD", line="outside", checked_by=person,
        rule={"answer": answer}, clause=clause, clause_number=number, clause_words=words)


def history(org):
    for row in records(org).select_related("checked_by__credential"):
        yield dict(summary(row), by=person_names.shown(row.checked_by), at=row.checked_at)


def link(org):
    return reverse("outside_meeting", args=[org])
