"""Trustees take their seats: an Organisation Coordinator offers a member a seat, the member accepts or
declines, and the Coordinator seats them. The offer is plain data. The acceptance and the seating are
main's own two acts: the member's request for the seat and the Coordinator's decision on it."""

import logging
import re
from contextlib import contextmanager
from datetime import date, timedelta
from uuid import UUID, uuid4, uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_http_methods

from core import home_notices, models
from core.cache import personal_response
from core.founding import answers, progress
from src.intevia.services import discussion, member_navigation as navigation
from src.intevia.services import organism_governance_service as boards
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.person_names import board_name_or_sql, seat_name_sql, seat_vote_title_sql, shown_name_sql

log = logging.getLogger(__name__)
FLOOR = progress.BOARD_FLOOR
NUMBERS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
MEANS = ("A trustee shares responsibility for this organisation and votes on the Board's decisions.",
         "When a decision touches your own interests, you declare a conflict and step out of it, and INTEVIA "
         "records that.")
NOT_DONE = "INTEVIA could not record this. Nothing was changed. Open the Board again and check its seats."
NOT_YOURS = "This offer is no longer open. Nothing was changed."
OFFER_OVER = ("The term this offer names is over. Nobody was seated. Withdraw the offer below, then ask the Board again with a "
              "day still to come.")
OFFER_OVER_YOURS = ("The term this offer names is over, so it can no longer make you a trustee. Ask the Organisation Coordinator "
                    "about the seat.")
DAY_TO_COME = "A new trustee's term ends after today. No seat was offered."
STANDS_NO_MORE = ("This offer was made before the Board could vote, so it can no longer make you a trustee. Ask the "
                  "Organisation Coordinator about the seat.")


def _number(count):
    return NUMBERS.get(count, str(count))


def headline(seated, seats, need=FLOOR):
    """How full the Board is, and what it still needs before it can vote."""
    have = f"Your Board has {seated} of {seats} trustee{'' if seats == 1 else 's'}."
    if seated >= need:
        return have
    return f"{have} It can vote once {_number(need)} have taken their seats."


VOTING_ALL = "This switches voting on for the whole organisation."
RULES_RECORDED = "How your organisation votes is recorded from your constitution."
RULES_REFUSED = "Voting is not switched on. INTEVIA could not record these rules from your constitution:"
RULES_UNREAD = ("Voting is not switched on. INTEVIA could not read how your organisation votes just now. "
                "Nothing has changed. Try again, or open How your organisation votes, under Organisation settings, "
                "to record the rules by hand.")
RULES_CHANGED = ("Voting is not switched on. How your votes will be counted has changed since this page was shown. "
                 "Read it again below, then press.")
RULES_USUAL = "Votes in Discussion use INTEVIA’s usual rules."
RULES_USUAL_ALONE = "INTEVIA's usual rules apply."
RULES_AS_HELD = "Votes are counted by the rules shown under How your organisation votes."
RULES_WHAT_TO_DO = ("Nothing has changed, and voting is still off. Open How your organisation votes, under Organisation "
                    "settings: there you can record the rules by hand and switch voting on with them.")
SUPPORT_TOLD = ("INTEVIA Support has been told which rule was refused, and will look at it. Ask INTEVIA Support if "
                "you would like a reply.")
SUPPORT_KEPT = ("Which rule was refused is kept for INTEVIA Support. Nobody is on that team yet. "
                "Ask INTEVIA Support if you would like a reply once somebody is.")
SUPPORT_ASK = "Ask INTEVIA Support, and say which clause was refused."
BY_VOTE = "Your Board chooses its next trustee by a vote."
NEEDS_DECISION = ("Choose the Board's decision that chose this person, or give the date the members chose them. "
                  "No seat was offered.")
TOPIC_TITLE = "Appoint a trustee: "
OPEN_LINE = "The Board is open and can vote."
PLACING = ("Your Board has {have}, too few to hold any vote, so you place the next trustee yourself. "
           "The record will say it was your placement, and why.")


def next_step(seated, seats, need, smallest, voting, opened, free):
    """What is true now and what is still needed, in plain sentences, and the Coordinator's next press if any."""
    lines, press = [], None
    if smallest is not None and smallest > FLOOR:
        lines.append(f"Your constitution asks for at least {smallest} trustees.")
    if not free:
        lines.append("Every seat is filled or offered.")
    if opened:
        lines.append(OPEN_LINE)
    elif seated >= need and voting:
        lines.append("Enough trustees are seated and voting is on. The Board can be opened.")
        press = "open"
    elif seated >= need:
        lines.append("Enough trustees are seated. Voting is still off, and the Board opens only once voting is on.")
        press = "voting"
    return lines, press


def lawful_smallest(organisation):
    """The Board's smallest size as the database reads it from the organisation's own law: never fewer than three."""
    return _rows("SELECT public.board_smallest(%s,public.intevia_clock_statement()) AS smallest",
                 [organisation.pk])[0]["smallest"]


def size_line(seated, smallest):
    """Said on the Board's page before anyone tries: what a Board below its smallest size can still do, or None."""
    have = f"Your Board has {seated} trustee{'' if seated == 1 else 's'}"
    if seated < FLOOR:
        return f"{have}, too few to hold any vote, so an Organisation Coordinator seats the next trustee."
    if seated < smallest:
        return (f"{have}. Your constitution asks for at least {smallest}, so the Board can vote only to bring in "
                "a new trustee.")
    return None


NEEDS_TERM = "Say when their term ends, or that your constitution sets no term. No seat was offered."
NO_TERM = "Your constitution sets no term."
NOT_RECORDED = "No end date recorded"
SOON = 90
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


# Asked where the Board is opened (his rulings of 8 and 9 November 2026, direction 322). Main keeps the answer.
CHAIRS = {"yes": True, "no": False}
CHAIRS_UNANSWERED = ("The Board was not opened. First say whether the chair of each committee must be a trustee: Yes or No. "
                     "Nothing has changed.")
CHAIRS_BY_LAW = ("The Board was not opened. {law} now answers the question about the chairs of committees, so your answer was "
                 "not used. Nothing has changed. Read below what it says, then open the Board.")
CHAIRS_BY_BIRTH = ("The Board was not opened. The question about the chairs of committees was answered at Birth, so your "
                   "answer was not used. Nothing has changed. Open the Board again from this page.")
ALREADY_OPEN = "The Board was open already, so your answer was not used. {held} Nothing has changed."


def by_sentence(words):
    """INTEVIA's own words with an empty line between sentences. Not for words that hold a person's name ("J. Smith")."""
    return re.sub(r"(?<=[.?]) (?=[A-Z])", "\n\n", words)


def chairs_words(required):
    return "The chair of each committee " + ("must be a trustee." if required else "need not be a trustee.")


def _lower(words):
    return words[0].lower() + words[1:]


def chairs_rule(organisation):
    """What already says whether a committee's chair must be a trustee, before the Board opens: an Article or a Bylaw in
    force, else the choice made at Birth, as main itself reads them. None where nobody has said it."""
    row, = _rows("""SELECT said.rule->'required' AS required, v.version_number, b.binding_uuid, b.law_class
        FROM (SELECT public.cmt_choice(%s,public.intevia_clock_statement(),public.intevia_clock_statement(),true) AS rule) said
        LEFT JOIN public.core_organismlawbinding b ON b.binding_uuid::text=said.rule->>'binding'
        LEFT JOIN public.core_libraryresourceversion v ON v.id=b.version_id""", [organisation.pk])
    if row["law_class"]:
        article = row["law_class"] == "ARTICLE"
        required = row["required"] in (True, "true")
        return {"required": required, "law": "Your constitution" if article else "A Bylaw",
                "line": f"{'Your constitution' if article else 'A Bylaw of your organisation'} says that {_lower(chairs_words(required))}",
                "label": "Read it in your constitution" if article else "Read the Bylaw",
                "url": reverse("organisation_law_version", args=[organisation.organism_id, row["binding_uuid"], row["version_number"]])}
    birth = models.LOBirthingSnapshot.objects.filter(living_organism=organisation).first()
    chosen = ((birth.body or {}).get("settings") or {}).get("committee_chair_board_member") if birth else None
    return {"required": chosen, "law": None} if type(chosen) is bool else None


def _open(scope, organisation, circle, sent):
    """Open the Board by main's own command, with the answer about the chairs of committees where nothing gives it yet.
    Returns the kind of notice and its words."""
    rule, answer = chairs_rule(organisation), CHAIRS.get(sent[0]) if len(sent) == 1 else None
    if circle.state == "ACTIVE":
        return _already_open(organisation, answer)
    if rule is None and answer is None:
        return "error", CHAIRS_UNANSWERED
    if rule is not None and sent:
        return "error", CHAIRS_BY_LAW.format(law=rule["law"]) if rule["law"] else CHAIRS_BY_BIRTH
    from src.intevia.services import circle_commands
    from src.intevia.services.circle_participation import CircleAccessRefused
    try:
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid5(circle.circle_uuid, "open-board"),
                                 committee_chair_board_member=answer)
    except CircleAccessRefused:
        circle.refresh_from_db()
        if circle.state == "ACTIVE":  # Another press opened it first.
            return _already_open(organisation, answer)
        raise
    return "success", OPEN_LINE if rule else f"{OPEN_LINE} {chairs_words(answer)}"


def _already_open(organisation, answer):
    """A press on a Board that is open changes nothing. It says so where it gave another answer than the record holds."""
    row, = _rows("""SELECT public.cmt_activation_choice(%s,public.intevia_clock_statement(),
        public.intevia_clock_statement())->>'required' AS held""", [organisation.pk])
    if answer is None or row["held"] == str(answer).lower():
        return "success", OPEN_LINE
    return "info", ALREADY_OPEN.format(held=chairs_words(row["held"] == "true") if row["held"] else "").replace("  ", " ")


def _day(day):
    return f"{day.day} {day:%B %Y}"


def term_months(found):
    """The length of a term as the constitution's own words give it, in months, or None where they give none."""
    match = re.search(r"(\d{1,3}|" + "|".join(_WORDS) + r")\b(?:\s*\(\d{1,3}\))?\s+(year|month)", (found or "").lower())
    if not match:
        return None
    number = _WORDS.get(match[1]) or int(match[1])
    return number * (12 if match[2] == "year" else 1) or None


def _after(day, months):
    year, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + year, month + 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


def suggested_term(organisation, today):
    """The term's end counted from today by the term the founder confirmed from the constitution, with its source."""
    from core.founding import constitution_import

    try:
        copy = constitution_import.approved(organisation)
        fact = copy.facts.select_related("clause").filter(key="term", confirmed__isnull=False).first() if copy else None
    except Exception as exc:
        log.warning("The constitution's term could not be read. %s", type(exc).__name__)
        return None
    if fact is None:
        return None
    months = term_months(fact.found if fact.confirmed else fact.entered)
    if not months:
        return None
    source = constitution_import._source(fact) if fact.confirmed else "As you entered it when you checked your constitution."
    length = f"{months // 12} year{'' if months == 12 else 's'}" if months % 12 == 0 else f"{months} months"
    return {"value": _after(today, months).isoformat(), "source": f"{length} from today. {source}"}


def term_words(rows, today, names=None):
    """What the page says of one seat's term from its recorded rows, newest first: the end, and the change before it."""
    if not rows:
        return {"text": NOT_RECORDED, "missing": True}
    now = rows[0]
    if now.no_term:
        words = {"text": NO_TERM, "sentence": True}  # It ends with its own full stop.
    elif now.ends_on <= today:
        # From the day it ends a term is over: main's own rule lets the seat be ended from that day.
        words = {"text": f"Term {'ends today' if now.ends_on == today else 'ended on'}{', ' if now.ends_on == today else ' '}{_day(now.ends_on)}",
                 "ended": True}
    else:
        words = {"text": f"Term ends {_day(now.ends_on)}", "days": (now.ends_on - today).days}
    words["ends_on"] = now.ends_on
    if now.renewal:
        words["renewed"] = f"Renewed on {_day(now.recorded_at.date())}."
    if len(rows) > 1:
        was = "no term" if rows[1].no_term else _day(rows[1].ends_on)
        who = (names or {}).get(now.recorded_by_id, "the Organisation Coordinator")
        words["changed"] = (f"Changed from {was} by the Board's decision, recorded on {_day(now.recorded_at.date())}."
                            if now.board_result_uuid else f"Changed from {was} by {who} on {_day(now.recorded_at.date())}.")
    return words


def _terms(organisation, board):
    found = {}
    for row in models.BoardSeatTerm.objects.filter(
            living_organism=organisation, seat_rule_uuid=board["rule"].rule_uuid).order_by("-recorded_at", "-pk"):
        found.setdefault((row.seat_id, row.membership_id), []).append(row)
    return found


def record_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, **chosen):
    """Add a row saying when this person's term in this seat ends. Earlier rows stay as they are."""
    if (ends_on is None) != bool(no_term):
        return None
    return models.BoardSeatTerm.objects.create(
        living_organism=organisation, membership_id=membership_id, seat_rule_uuid=board["rule"].rule_uuid,
        seat_id=seat_id, ends_on=ends_on, no_term=bool(no_term), recorded_at=database_now(), recorded_by=person,
        **chosen)


TERM_CHANGED = ("The term on the record has changed since this page was shown. Nothing was changed. Read it above, then "
                "press again only if it is still wrong.")


class TermChanged(Exception):
    """The page a press came from showed another term than the record holds now."""


def term_mark(rows):
    """Which entry of a trustee's term a page showed: the newest, or none."""
    return str(rows[0].pk) if rows else "none"


@contextmanager
def _term_as_shown(organisation, board, membership_id, seat_id, shown, *, asking=None):
    """One press at a time on an organisation's terms, and only on the entry its page showed (direction 209).

    An old page must not cut short a term that was recorded or renewed since: a term that has ended is a reason
    to end the seat."""
    with transaction.atomic():
        if asking is not None:
            discussion._actor(asking)  # Before the outer lock, not just in ask_board.
        models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
        if shown != term_mark(_terms(organisation, board).get((seat_id, membership_id), [])):
            raise TermChanged()
        yield


TERM_BY_VOTE = ("The Board is open, so a recorded end date is changed only by a vote of the Board, whether it becomes "
                "earlier or later.")
PASSED_DAY = "Give a day that has not passed. Nothing was changed."
SAME_TERM = "That is what the record says already. Nothing was changed."
ENDS_BEFORE_CHOSEN = "A new term ends after the day the members chose them again. Nothing was changed."
ENDS_TOO_SOON = "A new term ends after today. Nothing was changed."


class TermRefused(Exception):
    """The press may not change this term. The words say why, and that nothing was changed."""


def set_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, decision=None):
    """The Coordinator's press on a trustee's recorded end (ruling XW1). Called inside _term_as_shown.

    Before the Board opens they record and correct it. Once it is open they fill in a missing one, and not with
    a day that has passed; a recorded one changes only on the Board's carried vote, to the term it voted on."""
    if _board(organisation)["circle"].state != "ACTIVE":
        return record_term(person, organisation, board, membership_id, seat_id, ends_on, no_term)
    if not _terms(organisation, board).get((seat_id, membership_id)):
        if ends_on is not None and ends_on < database_now().date():
            raise TermRefused(PASSED_DAY)
        return record_term(person, organisation, board, membership_id, seat_id, ends_on, no_term)
    picked = next((row for row in decisions(organisation, board, person, "change", membership_id)
                   if str(row["result"]) == str(decision) and row["seat"] == seat_id), None)
    if picked is None:
        raise TermRefused(TERM_BY_VOTE + " Nothing was changed.")
    return record_term(person, organisation, board, membership_id, seat_id, picked["term_ends_on"], picked["no_term"],
                       board_result_uuid=picked["result"], board_thread_uuid=picked["thread"],
                       board_decided_at=picked["decided_at"])


NEEDS_RENEWAL_DECISION = ("Choose the Board's decision that renewed this term, or give the date the members chose "
                          "them again. Nothing was changed.")


def renew_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, decision=None,
               members_chose_on=None):
    """A new term for a trustee already in the seat. Once the Board can vote it needs what an offer needs:
    the Board's carried decision, or the day the members chose. Returns the new row, or None where it is refused.

    One at a time for an organisation, as an offer is, so two presses at once cannot renew twice on one vote.
    The database holds it too (migration 0199): a second row on the same vote is refused."""
    try:
        with transaction.atomic():
            models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
            return _renew_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, decision,
                               members_chose_on)
    except IntegrityError:
        return None


def term_said(row):
    """The term as it was recorded, for the sentence a person reads after it is saved."""
    return NO_TERM if row.no_term else f"it ends on {_day(row.ends_on)}."


def _renew_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, decision, members_chose_on):
    if (seat_id, membership_id) not in set(board["held"]) or not _coordinator(organisation, person):
        return None
    chosen = {"renewal": True}
    if board["circle"].state == "ACTIVE":
        picked = next((row for row in decisions(organisation, board, person, "renew", membership_id)
                       if str(row["result"]) == str(decision) and row["seat"] == seat_id), None)
        if picked is None and members_chose_on is None:
            return None
        if picked is not None:
            # The term is the one the trustees voted on, not one given afterwards.
            ends_on, no_term = picked["term_ends_on"], picked["no_term"]
            chosen.update(board_result_uuid=picked["result"], board_thread_uuid=picked["thread"],
                          board_decided_at=picked["decided_at"])
        else:
            chosen["members_chose_on"] = members_chose_on
    elif members_chose_on is not None:
        chosen["members_chose_on"] = members_chose_on
    if ends_on is not None and "members_chose_on" in chosen and ends_on <= members_chose_on:
        return None  # A term that was over before the choice is no new term, and an ended term is a reason to end the seat.
    return record_term(person, organisation, board, membership_id, seat_id, ends_on, no_term, **chosen)


def below_smallest(organisation, board):
    """The sentence said before a seat is left, where leaving takes the Board below its smallest size, or None."""
    need = lawful_smallest(organisation)
    after = len(board["held"]) - 1
    if after >= need:
        return None
    return (f"The Board has {len(board['held'])} trustee{'' if len(board['held']) == 1 else 's'} and needs at least "
            f"{need}. Without this seat it has {after}, fewer than that. Fill the seat again before the Board decides anything.")


END_TOPIC = "End a trustee's seat: "
ENDED = {"notice": "{name} has given notice.",
         "decision": "{name}'s seat is ended by the Board's decision."}
# Ends that have happened already, which an Organisation Coordinator records, and how the Coordinator reads each one later.
HAPPENED = {"resigned": "They resigned", "term": "The term ended", "died": "They died",
            "clause": "Another end that the constitution names"}
NEEDS_WHY = "Say why the seat ended. Nothing was changed."
NEEDS_PAST_DAY = "Give today or an earlier day. Nothing was changed."
BEFORE_SEATED = "{name} took this seat on {day}. Give that day or a later one. Nothing was changed."
NEEDS_LAST_DAY = "Give the last day, today or later. Nothing was changed."
NEEDS_END_DECISION = "Choose the Board's decision that ends this seat. Nothing was changed."
TERM_RUNNING = "This trustee's recorded term had not ended on that day. Nothing was changed."
OWN_NOTICE = "Only the trustee gives their own notice. Nothing was changed."


def offices_ending(organisation, membership_id):
    """The Board offices this person holds that need the seat, by name. Main ends them with the seat."""
    return [row["code"].replace("_", " ").capitalize() for row in _rows("""
        SELECT DISTINCT d.code FROM public.core_contextualroleassignment a
        JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id
        WHERE a.membership_id=%s AND d.living_organism_id=%s AND d.scope='LIVING_ORGANISM' AND d.kind='BOARD_OFFICE'
          AND d.participation_required AND public.s015_fold_effective_state('core_contextualroleassignment', a.id,
              public.intevia_clock_statement(), public.intevia_clock_statement())='ACTIVE'
        ORDER BY d.code""", [membership_id, organisation.pk])]


def served_before(organisation, board):
    """Everyone whose seat has ended, newest first, with the days they served and why the seat ended."""
    rows = _rows(f"""
        SELECT p.membership_id AS member, p.effective_at AS since,
               coalesce((a.facts->>'since')::timestamp AT TIME ZONE 'UTC', e.effective_at) AS until,
               split_part(a.request->>'provision',':',3) AS clause,
               {seat_name_sql("m.identity_id", "m.id")} AS name, a.facts->>'reason' AS reason,
               (SELECT r.thread_uuid FROM public.core_cqact r WHERE r.act_uuid::text=a.facts->>'result') AS thread,
               a.facts->>'result' AS result
        FROM public.core_circleparticipation p JOIN public.core_circleparticipationend e ON e.participation_id=p.id
        JOIN public.core_organismmembership m ON m.id=p.membership_id
        LEFT JOIN public.core_cqact a ON a.act_uuid=e.composed_from_event_uuid AND a.operation='BOARD_RESIGN'
        WHERE p.circle_id=%s AND p.seat_id IS NOT NULL AND e.effective_at<=public.intevia_clock_statement()
        ORDER BY e.effective_at DESC, p.id DESC LIMIT 60""", [board["circle"].pk])
    why = {"notice": "Their own notice", "decision": "The Board's decision"} | HAPPENED
    return [dict(row, why=why.get(row["reason"], "") + (f": {row['clause']}" if row["reason"] == "clause" and row["clause"] else ""), url=reverse("discussion_result", args=[
        organisation.organism_id, board["circle"].circle_uuid, row["thread"], row["result"]]) if row["thread"] else None)
            for row in rows]


def leaving(board):
    """Seats with a last day still to come: the membership and the moment the seat ends."""
    return dict(models.CircleParticipationEnd.objects.filter(
        participation__circle=board["circle"], participation__seat_id__isnull=False,
        effective_at__gt=database_now()).values_list("participation__membership_id", "effective_at"))


REASONS = ("notice", "decision", *HAPPENED)


def _place(board, membership_id):
    seat_id = next((seat for seat, held in board["held"] if held == membership_id), None)
    return models.CircleParticipation.objects.filter(
        circle=board["circle"], membership_id=membership_id, seat_id=seat_id,
        seat_rule_uuid=board["rule"].rule_uuid).order_by("-pk").first() if seat_id else None


def end_seat(user, organisation, board, membership_id, reason, last_day, result=None, clause=""):
    """End a Board seat by main's own writer, the one that takes a trustee's notice. Returns main's answer.

    An end that has happened already takes the day it happened as its last day, and a clause where there is one.
    The reason and the last day travel in the request's "provision", which cites no law here. The database
    decides who may: the trustee for their own notice, the Organisation Coordinator for an end that has happened
    or the Board's carried decision. A refusal is main's CQRefused, with its sentence."""
    from src.intevia.services import elections

    place = _place(board, membership_id)
    if place is None or reason not in REASONS or last_day is None or (reason == "decision") != bool(result):
        return None
    said = ":".join([reason, last_day.isoformat()] + ([str(result)] if result else [clause] if clause else []))
    return elections.resign_board_place(
        credential=user, organism_uuid=organisation.organism_id, participation_uuid=place.participation_uuid,
        provision=said, request_uuid=uuid5(place.participation_uuid, "board-seat-end:" + said))


def give_notice(user, organisation, board, membership_id, last_day=None):
    """The holder's own notice to leave their seat on the day they name, today if they name none."""
    return end_seat(user, organisation, board, membership_id, "notice", last_day or database_now().date())


def trustees(organisation, board, today, coordinator, own=None, person=None):
    """Every seated trustee with what the record says of their term, for the Board's page."""
    terms = _terms(organisation, board)
    names = _names({member for _, member in board["held"]})
    if coordinator or may_ask(organisation, board, person, "end"):
        # Only a reader who chooses among them here is told more than the names.
        names = _told_apart(organisation, names)
    by = {row["id"]: row["name"] for row in _rows(
        f"SELECT p.id, {board_name_or_sql('p.id', '%s', shown_name_sql('p.id'))} AS name FROM public.core_identity p WHERE p.id = ANY(%s)",
        [organisation.pk, [rows[0].recorded_by_id for rows in terms.values()]])} if terms else {}
    listed, going = [], leaving(board)
    opened = board["circle"].state == "ACTIVE"
    # Only a vote that can be used is offered: one the Board can be asked for now, or one it has carried.
    able = coordinator and may_ask(organisation, board, person, "renew")
    ending = may_ask(organisation, board, person, "end")
    # A Coordinator without a seat reads on the seat's own page how it can end, and who can ask.
    reads_how = coordinator and opened and person is not None and can_ask(organisation, board, "end") and not _sits(
        organisation, board, person)
    carried = {(row["act"], row["member"]) for row in carried_seat_votes(organisation, board, person)} if (
        coordinator and opened and person is not None) else set()
    for seat_id, member in sorted(board["held"], key=lambda held: names.get(held[1], "")):
        rows = terms.get((seat_id, member), [])
        row = {"name": names.get(member, "Member"), "term": term_words(rows, today, by)}
        if rows and rows[0].renewal and (rows[0].board_result_uuid or rows[0].members_chose_on):
            row["term"]["chosen"] = chosen_words(organisation.organism_id, board["circle"].circle_uuid, rows[0])
        if member in going:
            # The seat ends when its last day is over, so the last day is the day before that moment.
            row["leaves_on"] = (going[member] - timedelta(seconds=1)).date()
        elif own is not None and own == member:
            row["notice_url"] = reverse("board_seat_end", args=[organisation.organism_id, member])
        if coordinator and member not in going:
            address = reverse("board_seat_term", args=[organisation.organism_id, member])
            if not opened or not rows or able or ("change", member) in carried:
                row["url"] = address
                row["change_label"] = ASK["change"] if opened and rows and able else None
            if rows:
                row["renew_url"] = address + "?renew=yes"
                row["renew_label"] = ASK["renew"] if opened and able else "Renew"
            # A term that has ended needs no vote, so the plain words stay for it.
            by_vote = (ending or reads_how) and not row["term"].get("ended") and ("end", member) not in carried
            # The page behind it holds both roads: an end that has happened, and the Board's vote.
            row["end_url"] = reverse("board_seat_end", args=[organisation.organism_id, member])
            row["end_label"] = HOW_IT_ENDS if by_vote else "End this seat"
        elif ending and member not in going and own != member:
            row["end_url"] = reverse("board_seat_end", args=[organisation.organism_id, member])
            row["end_label"] = ASK["end"]
        listed.append(row)
    return listed


def term_notices(request, org):
    """For the Coordinator's home page: each trustee whose term ends within 90 days or has ended. Nobody is removed."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None or not _coordinator(organisation, request.intevia_identity):
        return []
    today = database_now().date()
    url = reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees"
    notices = []
    for row in trustees(organisation, board, today, False):
        term = row["term"]
        if term.get("ended"):
            notices.append({"kind": "warning", "url": url, "message":
                            f"{row['name']}'s term {'ends today,' if term['ends_on'] == today else 'ended on'} "
                            f"{_day(term['ends_on'])}. Renew the term, or end the seat."})
        elif term.get("days") is not None and term["days"] <= SOON:
            when = f"in {term['days']} day{'' if term['days'] == 1 else 's'}"
            notices.append({"kind": "info", "url": url, "message":
                            f"{row['name']}'s term ends on {_day(term['ends_on'])}, {when}."})
    return notices


def _rows(query, params):
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


def _coordinator(organisation, person):
    if person is None:
        return False
    return _rows("SELECT public.circle_lo_office(%s,%s,public.intevia_clock_statement(),"
                 "public.intevia_clock_statement()) AS office", [organisation.pk, person.pk])[0]["office"] is not None


def _board(organisation):
    circle = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE").first()
    rule = models.GovernedRule.objects.filter(scope_kind="LIVING_ORGANISM", scope_organism=organisation,
                                              code="GOVERNANCE_CONSTITUTION").order_by("-version").first()
    if circle is None or rule is None or type(rule.body) is not dict:
        return None
    seats = [seat.get("seat_id") for seat in rule.body.get("seats") or [] if type(seat) is dict]
    # A seat with a last day still to come is still held until that day is over.
    ended = models.CircleParticipationEnd.objects.filter(participation__circle=circle, effective_at__lte=database_now())
    held = list(models.CircleParticipation.objects.filter(circle=circle, seat_id__isnull=False).exclude(
        pk__in=ended.values("participation_id")).values_list("seat_id", "membership_id"))
    return {"circle": circle, "rule": rule, "seats": seats, "held": held}


def _open_offers(organisation, board):
    """Offers nobody has declined, whose member is not seated and whose request has no decision yet."""
    seated = {member for _, member in board["held"]}
    offers = list(models.BoardSeatOffer.objects.filter(
        living_organism=organisation, seat_rule_uuid=board["rule"].rule_uuid, declined_at__isnull=True,
    ).exclude(membership_id__in=seated).select_related("membership").order_by("offered_at", "pk"))
    if not offers:
        return []
    # The newest matching request (including the legacy, non-offer consent reference) is
    # selected before checking its decision, exactly as the individual reader did.
    rows = _rows("""
        SELECT o.id AS offer, r.id AS request
        FROM unnest(%s::bigint[],%s::text[]) AS keys(offer, reference)
        JOIN public.core_boardseatoffer o ON o.id=keys.offer
        LEFT JOIN LATERAL (
            SELECT j.id FROM public.core_circlejoinrequest j
            WHERE j.circle_id=%s AND j.membership_id=o.membership_id AND j.seat_rule_uuid=o.seat_rule_uuid
              AND j.seat_id=o.seat_id AND j.recorded_at>=o.offered_at
              AND (j.consent_reference NOT LIKE 'board-seat:%%' OR j.consent_reference=keys.reference)
            ORDER BY j.id DESC LIMIT 1
        ) r ON true
        WHERE NOT EXISTS(SELECT FROM public.core_circleadmissiondecision d WHERE d.request_id=r.id)
        """, [[offer.pk for offer in offers], [_keys(offer, "REQUEST")["request_reference"] for offer in offers],
              board["circle"].pk])
    opened = {row["offer"]: row["request"] for row in rows}
    requests = models.CircleJoinRequest.objects.in_bulk([key for key in opened.values() if key is not None])
    return [(offer, requests.get(opened[offer.pk])) for offer in offers if offer.pk in opened]


def _apart(organisation, memberships):
    # What tells apart two active members whose names read the same: public.disc_member_apart (migration 0304), which
    # the database asks too when it reads a vote's words. Never reconstruct a removed person's day
    # beside the vote, even if an active member is actually called "Former member" (AEU).
    return {row["membership"]: row["apart"] for row in _rows("""
        SELECT x.membership, public.disc_member_apart(x.membership) AS apart FROM (
            SELECT m.id AS membership, m.identity_id, count(*) OVER (PARTITION BY public.disc_same_name(public.disc_shown_name(m.identity_id))) AS alike
              FROM public.core_organismmembership m WHERE m.living_organism_id=%s OFFSET 0) x
         WHERE x.alike>1 AND x.membership = ANY(%s)
          AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered gone WHERE gone.identity_id=x.identity_id)""", [organisation.pk, list(memberships)]) if row["apart"]} if memberships else {}


def _told_apart(organisation, names):
    """These names, each with what tells its person from another active member of the same name, where there is one."""
    apart = _apart(organisation, names)
    return {member: f"{name} ({apart[member]})" if member in apart else name for member, name in names.items()}


def _people(organisation, exclude):
    rows = [row for row in _rows(f"""SELECT m.id AS membership, {shown_name_sql("p.id")} AS name
        FROM public.core_organismmembership m JOIN public.core_identity p ON p.id=m.identity_id
        WHERE m.living_organism_id=%s
          AND public.disc_member_state(m.living_organism_id,p.id,public.intevia_clock_statement())='ACTIVE'
        ORDER BY 2,1""", [organisation.pk]) if row["membership"] not in exclude]
    names = _told_apart(organisation, {row["membership"]: row["name"] for row in rows})
    return [dict(row, name=names[row["membership"]]) for row in rows]


def _names(memberships):
    # A person who holds or held a seat on this organisation's Board keeps their name here (ruling VZ2).
    if not memberships:
        return {}
    return {row["membership"]: row["name"] for row in _rows(
        f"""SELECT m.id AS membership, {seat_name_sql("m.identity_id", "m.id")} AS name
            FROM public.core_organismmembership m WHERE m.id = ANY(%s)""", [list(memberships)])}


def _free_seats(board, offers):
    taken = {seat for seat, _ in board["held"]} | {offer.seat_id for offer, _ in offers}
    return [seat for seat in board["seats"] if seat not in taken]


def panel(request, org):
    """The Board page's "Trustees" card: how full the Board is and, for the Coordinator, who is offered what."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None:
        return None
    seated, seats = len(board["held"]), len(board["seats"])
    need = lawful_smallest(organisation)
    offers = _open_offers(organisation, board)
    free = _free_seats(board, offers)
    lines, press = next_step(seated, seats, need, need, progress.voting_switch(organisation),
                             board["circle"].state == "ACTIVE", free)
    today = database_now().date()
    coordinator = _coordinator(organisation, request.intevia_identity)
    context = {"org": org, "headline": headline(seated, seats, need), "seated": seated, "seats": seats,
               "lines": lines, "chosen": _chosen(organisation, board),
               "trustees": trustees(organisation, board, today, coordinator, _own_membership(organisation, request),
                                    request.intevia_identity),
               # Members read that a seat ended and when. Why is for the Organisation Coordinator.
               "served": [row if coordinator else dict(row, why=None, url=None) for row in served_before(organisation, board)]}
    if board["circle"].state == "ACTIVE":
        context["size_line"] = size_line(seated, need)
        from core import outside_meeting
        answer = outside_meeting.summary(outside_meeting.latest(org))
        if not answer or answer["answer"] == "NO":
            context.update(outside_url=outside_meeting.link(org), outside=answer, show_answer=True)
        if answer and answer["answer"] == "NO" and seated >= FLOOR:
            context["size_line"] = None  # Even a vote to fill a seat cannot open in Discussion.
        if context["size_line"] or (answer and answer["answer"] == "NO"):
            # The line above the card says what this Board can still do, so the card does not say it can vote.
            context["lines"] = ["The Board is open." if line == OPEN_LINE else line for line in lines]
    if not coordinator:
        return context
    context["term"] = suggested_term(organisation, today)
    if board["circle"].state == "ACTIVE":
        context["overtaken_votes"] = overtaken_votes(organisation, board, request.intevia_identity)
    if press == "voting":
        from core import voting_rules
        from src.intevia.services import cq
        from core.voting_rules_page import _named_rules
        current = cq.settings(credential=request.user, organism_uuid=org)
        held = current["settings"]
        named = _named_rules(organisation, current["version"])
        from core import outside_meeting
        context["outside_url"] = outside_meeting.link(org)
        context["outside"] = outside_meeting.summary(outside_meeting.latest(org))
        context["unread"] = voting_rules.unread_lines(organisation, held)
        from core import essential_answers
        context["essential_problem"] = essential_answers.problem(organisation)
        context["counted"], context["shown"] = voting_rules.shown_before_on(organisation, board["circle"].circle_uuid, held, named)
        context["asked_of"] = voting_rules.asked_of(organisation, board["circle"].circle_uuid, held, seated, named)
        from core import board_offices
        context["not_added"] = board_offices.still_to_add(org)
        context["no_chair"] = not board_offices.has_chair(org)
    if press == "open":
        rule = chairs_rule(organisation)
        context["ask_chairs"], context["chairs_said"] = rule is None, rule if rule and rule["law"] else None
    context.update(press=press, voting_all=VOTING_ALL, declined=_declined(organisation, board, offers))
    names = _told_apart(organisation, _names({offer.membership_id for offer, _ in offers}))
    seat_terms = _terms(organisation, board)
    context["offers"] = [{"name": names.get(offer.membership_id, "Member"), "offer": offer.offer_uuid,
                          "offered_at": offer.offered_at,
                          "chosen": chosen_words(org, board["circle"].circle_uuid, offer),
                          "term": term_words(seat_terms.get((offer.seat_id, offer.membership_id), []), today),
                          "accepted_at": request_.effective_at if request_ else None,
                          "stuck": not stands(board, offer), "over": offered_term_over(offer), "used_vote": bool(offer.board_result_uuid)}
                         for offer, request_ in offers]
    busy = {member for _, member in board["held"]} | {offer.membership_id for offer, _ in offers}
    if board["circle"].state == "ACTIVE" and seated < FLOOR:
        context["placing"] = PLACING.format(have=f"{seated} trustee{'' if seated == 1 else 's'}")
    elif board["circle"].state == "ACTIVE":
        # Each carried vote about filling a seat, not yet used, beside the person it chose. No list to choose from.
        members = {row["membership"] for row in _people(organisation, busy)}
        chosen_now = [row for row in carried_seat_votes(organisation, board, request.intevia_identity)
                      if row["act"] == "fill" and row["seat"] in free and row["member"] in members]
        chosen_names = _told_apart(organisation, _names({row["member"] for row in chosen_now}))
        spoken = asked_for(organisation, board, request.intevia_identity)
        left = [seat for seat in free if seat not in spoken]
        if free and not left:
            context["spoken"] = SPOKEN_FOR
        context.update(by_vote=BY_VOTE, ask=ASK["fill"] if left and may_ask(organisation, board, request.intevia_identity, "fill") else None, ready=[
            dict(row, name=chosen_names.get(row["member"], "Member"),
                 term=NO_TERM if row["no_term"] else f"The term ends on {_day(row['term_ends_on'])}.",
                 url=reverse("discussion_result", args=[org, board["circle"].circle_uuid, row["thread"], row["result"]]))
            for row in chosen_now])
    context.update(coordinator=True, full=not free, people=_people(organisation, busy),
                   apply_url=reverse("application_settings", args=[org]))
    return context


def overtaken_votes(organisation, board, person):
    candidates = [row for row in decisions(organisation, board, person) if row["act"]]
    reasons = _seat_vote_states(organisation, candidates, latest=True)
    return [{"title": row["title"], "why": reasons[row["thread"]][1],
             "url": reverse("discussion_result", args=[
                 organisation.organism_id, board["circle"].circle_uuid, row["thread"], row["result"]])}
            for row in candidates if reasons.get(row["thread"], (False, None))[1]]


WORDS_KEPT = """EXISTS(SELECT FROM public.core_cqact o
            JOIN public.core_discbody body ON body.version_uuid=(o.facts->>'version')::uuid
            WHERE o.act_uuid::text=r.request->>'ballot' AND o.thread_uuid=r.thread_uuid AND body.markdown=s.words)"""
REWORDED = ("The words of this vote are not the words INTEVIA wrote for it, so it changes no seat. "
            "Ask the Board again from the Board's page.")


def decisions(organisation, board, person, act=None, membership_id=None, *, per_subject=False):
    """The Board's carried decisions this reader may see, newest first, each with what it is about if it says.

    With an act (fill, renew or end) and a person: only the carried votes whose subject is that act for that
    person in this Board's seats, and that no seat has used yet. A vote with no subject is never among them."""
    about, values = "", [organisation.pk, board["circle"].pk, person.pk]
    if per_subject:
        about = "AND s.seat_rule_uuid=%s AND " + WORDS_KEPT
        values += [board["rule"].rule_uuid]
    elif act is not None:
        # The words are the vote (direction 140): the wording the trustees answered is the wording kept with the subject.
        about = "AND s.act=%s AND s.membership_id=%s AND s.seat_rule_uuid=%s AND " + WORDS_KEPT
        values += ["renew" if act == "change" else act, membership_id, board["rule"].rule_uuid]
    rank = (", s.act AS raw_act, row_number() OVER (PARTITION BY s.act,s.membership_id "
            "ORDER BY r.effective_at DESC, r.act_uuid) AS position" if per_subject else "")
    query = f"""SELECT r.act_uuid AS result, r.thread_uuid AS thread, r.effective_at AS decided_at, {seat_vote_title_sql("t.thread_uuid", "t.title")} AS title,
               CASE WHEN s.act='renew' AND s.words LIKE '{CHANGES}%%' THEN 'change' ELSE s.act END AS act,
               s.membership_id AS member, s.seat_id AS seat, s.last_day, s.term_ends_on, s.no_term, s.started_at, s.changes_term_id AS changes_term{rank}
        FROM public.core_cqact r JOIN public.core_discboard b ON b.board_uuid=r.board_uuid
        JOIN public.core_discthread t ON t.thread_uuid=r.thread_uuid
        JOIN public.discp_posts first ON first.thread_uuid=r.thread_uuid AND first.post_number=1
        LEFT JOIN public.core_boardvotesubject s ON s.thread_uuid=r.thread_uuid AND s.living_organism_id=b.organism_id
        WHERE b.organism_id=%s AND b.circle_id=%s AND r.operation='SETTLE'
          AND r.facts->'count'->>'kind'='QUALIFIED' AND coalesce(r.facts->>'event_kind','DECISION')='DECISION'
          AND NOT first.coordinator_hidden AND NOT first.author_hidden
          AND public.cq3_result_visible(r.act_uuid,b.organism_id,%s,public.intevia_clock_statement()) {about}
        """
    if per_subject:
        rows = _rows("SELECT * FROM (" + query + ") ranked WHERE position<=30 "
                     "ORDER BY raw_act, member, act, position", values)
        return rows
    rows = _rows(query + " ORDER BY r.effective_at DESC, r.act_uuid LIMIT 30", values)
    return rows if act is None else [row for row in rows if row["act"] == act and not used(organisation, row["result"])
                                     and not overtaken(organisation, board["rule"].rule_uuid, row)]


OVERTAKEN = "The term on the record changed after this question was put, so this vote changes nothing now."
SEAT_TAKEN = "This seat was taken after the question was put, so this vote fills nothing now."
SEAT_ENDED = "This seat ended after the question was put, so this vote changes nothing now."
TERM_OVER = "The term it names is over, so this vote fills nothing now."
OVER_ALREADY = "The new term it names was over by the day the vote closed, so this vote renews nothing."


def term_is_over(ends_on):
    """From the day it ends a term is over, as the Board's page says it (term_words)."""
    return ends_on is not None and ends_on <= database_now().date()


def overtaken(organisation, seat_rule, row):
    """Why a carried vote can no longer change its seat, or None.

    The trustees answered about the term as it stood when the question was put. A vote on a term gives way to any
    entry made since, and a vote to end a seat to any renewal or decision made since (commission 214)."""
    if row["act"] == "fill":
        # A vote to fill a seat is about the vacancy that was there when it was asked. Anybody seated in it since has
        # ended that vacancy, and it stays ended after they leave (direction 347).
        gone = models.CircleParticipationEnd.objects.filter(effective_at__lte=row["started_at"]).values("participation_id")
        if models.CircleParticipation.objects.filter(circle__parent_organism=organisation, circle__kind="GOVERNANCE",
                                                     seat_id=row["seat"]).exclude(pk__in=gone).exists():
            return SEAT_TAKEN
        return TERM_OVER if term_is_over(row["term_ends_on"]) else None
    if row["act"] == "end" and models.CircleParticipationEnd.objects.filter(
            participation__circle__parent_organism=organisation, participation__circle__kind="GOVERNANCE",
            participation__seat_id=row["seat"], participation__membership_id=row["member"],
            effective_at__gt=row["started_at"], effective_at__lte=database_now()).exists():
        # The place the trustees were asked about is over. A later place of the same person is not that one.
        return SEAT_ENDED
    if row["act"] == "renew" and row["term_ends_on"] is not None and row["term_ends_on"] <= row["decided_at"].date():
        return OVER_ALREADY
    entries = models.BoardSeatTerm.objects.filter(
        living_organism=organisation, seat_rule_uuid=seat_rule, seat_id=row["seat"], membership_id=row["member"])
    if row.get("changes_term") is not None:
        # The question holds the entry it changes, so the newest entry is that one or this vote is about another.
        newest = entries.order_by("-recorded_at", "-pk").values_list("pk", flat=True).first()
        return None if newest == row["changes_term"] else OVERTAKEN
    since = entries.filter(recorded_at__gt=row["started_at"])
    if row["act"] == "end":
        since = since.filter(Q(renewal=True) | Q(board_result_uuid__isnull=False))
    return OVERTAKEN if since.exists() else None


def _seat_vote_states(organisation, candidates, *, latest=False):
    if not candidates:
        return {}
    # The recent list used outcome(thread), which reads the latest counted act, not necessarily
    # the result that supplied the list's link. Other callers qualify their exact carried result.
    key = "thread" if latest else "result"
    keys = list({row[key] for row in candidates})
    result_join = ("""JOIN LATERAL (SELECT * FROM public.core_cqact x
                     WHERE x.thread_uuid=s.thread_uuid AND x.organism_id=s.living_organism_id
                       AND x.facts ? 'count' ORDER BY x.ordinal DESC LIMIT 1) r ON true"""
                   if latest else
                   """JOIN public.core_cqact r ON r.thread_uuid=s.thread_uuid AND r.organism_id=s.living_organism_id""")
    key_sql = "s.thread_uuid" if latest else "r.act_uuid"
    rows = _rows(f"""
        SELECT {key_sql} AS key, r.effective_at AS decided_at, s.act, s.words, s.term_ends_on, s.changes_term_id,
          ({WORDS_KEPT}) AS kept,
          (EXISTS(SELECT FROM public.core_boardseatoffer o
              WHERE o.living_organism_id=s.living_organism_id AND o.board_result_uuid=r.act_uuid)
           OR EXISTS(SELECT FROM public.core_boardseatterm t
              WHERE t.living_organism_id=s.living_organism_id AND t.board_result_uuid=r.act_uuid)
           OR EXISTS(SELECT FROM public.core_cqact u WHERE u.organism_id=s.living_organism_id
              AND u.operation='BOARD_RESIGN' AND u.facts->>'result'=r.act_uuid::text)) AS used,
          EXISTS(SELECT FROM public.core_circleparticipation p JOIN public.core_circle c ON c.id=p.circle_id
            WHERE c.parent_organism_id=s.living_organism_id AND c.kind='GOVERNANCE' AND p.seat_id=s.seat_id
              AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e
                             WHERE e.participation_id=p.id AND e.effective_at<=s.started_at)) AS seat_taken,
          EXISTS(SELECT FROM public.core_circleparticipation p JOIN public.core_circle c ON c.id=p.circle_id
            JOIN public.core_circleparticipationend e ON e.participation_id=p.id
            WHERE s.act='end' AND c.parent_organism_id=s.living_organism_id AND c.kind='GOVERNANCE' AND p.seat_id=s.seat_id
              AND p.membership_id=s.membership_id AND e.effective_at>s.started_at
              AND e.effective_at<=public.intevia_clock_statement()) AS seat_ended,
          (SELECT t.id FROM public.core_boardseatterm t
           WHERE t.living_organism_id=s.living_organism_id AND t.seat_rule_uuid=s.seat_rule_uuid
             AND t.seat_id=s.seat_id AND t.membership_id=s.membership_id
           ORDER BY t.recorded_at DESC,t.id DESC LIMIT 1) AS newest,
          EXISTS(SELECT FROM public.core_boardseatterm t
            WHERE t.living_organism_id=s.living_organism_id AND t.seat_rule_uuid=s.seat_rule_uuid
              AND t.seat_id=s.seat_id AND t.membership_id=s.membership_id AND t.recorded_at>s.started_at
              AND (s.act<>'end' OR t.renewal OR t.board_result_uuid IS NOT NULL)) AS later
        FROM public.core_boardvotesubject s {result_join}
        WHERE s.living_organism_id=%s AND {key_sql}=ANY(%s)
          AND r.facts->'count'->>'kind'='QUALIFIED'
        """, [organisation.pk, keys])
    if not rows:
        return {}
    today = database_now().date()
    states = {}
    for row in rows:
        if not row["kept"] or row["used"]:
            states[row["key"]] = (False, None)
            continue
        act = "change" if row["act"] == "renew" and row["words"].startswith(CHANGES) else row["act"]
        ends = row["term_ends_on"]
        if act == "fill":
            why = SEAT_TAKEN if row["seat_taken"] else TERM_OVER if ends is not None and ends <= today else None
        elif row["seat_ended"]:
            why = SEAT_ENDED
        elif act == "renew" and ends is not None and ends <= row["decided_at"].date():
            why = OVER_ALREADY
        elif row["changes_term_id"] is not None:
            why = OVERTAKEN if row["newest"] != row["changes_term_id"] else None
        else:
            why = OVERTAKEN if row["later"] else None
        states[row["key"]] = (why is None, why)
    return states


class AlreadyAsked(Exception):
    """The Board is already being asked about this. It carries the thread of the question that is there."""

    def __init__(self, thread):
        super().__init__(str(thread))
        self.thread = thread


def carried_seat_votes(organisation, board, person):
    """Every carried vote about a seat of this Board that can still change it: not used, and in INTEVIA's own words."""
    rows = decisions(organisation, board, person, per_subject=True)
    states = _seat_vote_states(organisation, rows)
    # Renew precedes change in the original grouped reader; both share the raw-renew limit.
    rows.sort(key=lambda row: (row["raw_act"], row["member"], row["act"] == "change", row["position"]))
    return [{key: value for key, value in row.items() if key not in ("raw_act", "position")}
            for row in rows if states.get(row["result"], (False, None))[0]]


def asked_for(organisation, board, person):
    """Seats the Board is being asked to fill, or has chosen a person for, and the person: no other vote takes them."""
    running = _rows("""SELECT s.seat_id AS seat, s.membership_id AS member, s.act, s.started_at, s.term_ends_on FROM public.core_boardvotesubject s
        JOIN public.cq_phases h ON h.thread_uuid=s.thread_uuid
        WHERE s.living_organism_id=%s AND s.seat_rule_uuid=%s AND s.act='fill'
          AND h.phase IN ('PREPARATION','CLARITY','VOTING')""", [organisation.pk, board["rule"].rule_uuid])
    # A question that can no longer fill its seat keeps no seat and no person from the next one.
    running = [row for row in running if not overtaken(organisation, board["rule"].rule_uuid, row)]
    chosen = [row for row in carried_seat_votes(organisation, board, person) if row["act"] == "fill"]
    members = {row["membership"] for row in _people(organisation, {member for _, member in board["held"]})} if chosen else ()
    return {row["seat"]: row["member"] for row in running + [row for row in chosen if row["member"] in members]}


def used(organisation, result):
    """True once a seat has been offered, renewed or ended on this vote. One vote changes one seat, once.

    An offer that was declined has used its vote too: a declined seat needs a new vote (direction 140)."""
    return (models.BoardSeatOffer.objects.filter(living_organism=organisation, board_result_uuid=result).exists()
            or models.BoardSeatTerm.objects.filter(living_organism=organisation, board_result_uuid=result).exists()
            or bool(_rows("""SELECT 1 AS used FROM public.core_cqact WHERE organism_id=%s AND operation='BOARD_RESIGN'
                             AND facts->>'result'=%s LIMIT 1""", [organisation.pk, str(result)])))


SUBJECT_ACTS = ("fill", "renew", "end")
RENEW_TOPIC = "Renew a trustee's term: "
CHANGE_TOPIC = "Change when a trustee's term ends: "
# A vote on a recorded end date is kept with the renewals: both set a term. Its words begin with these.
CHANGES = "The Board changes when "
SPOKEN_FOR = "The Board has already been asked about every free seat, or has chosen a person for it."


def subject_words(act, name, seat_number, seats, last_day=None, term_ends_on=None, no_term=False, was="", apart=None):
    """The Topic's title and the words the trustees vote on, written from what the vote is about."""
    seat = f"seat {seat_number} of {seats}"
    if apart:
        # Two members of one name: the title and the last sentence say which of them this is (migration 0304).
        topic = {"end": END_TOPIC, "fill": TOPIC_TITLE, "renew": RENEW_TOPIC, "change": CHANGE_TOPIC}[act]
        words = subject_words(act, name, seat_number, seats, last_day, term_ends_on, no_term, was)[1]
        return (topic + name)[:90 - len(apart) - 3] + f" ({apart})", f"{words} This is the {name} who {apart}."
    if act == "end":
        # An ending vote has no term, so none is written.
        return (END_TOPIC + name)[:90], (f"The Board ends {name}'s seat as a trustee, {seat}. "
                                         f"Their last day is {_day(last_day)}.")
    term = NO_TERM if no_term else f"The term ends on {_day(term_ends_on)}."
    if act == "fill":
        return (TOPIC_TITLE + name)[:90], (f"The Board chooses {name} as a trustee, in {seat}. {term} "
                                           f"{name} takes the seat only once they accept it.")
    if act == "renew":
        return (RENEW_TOPIC + name)[:90], f"The Board renews {name}'s term as a trustee, in {seat}. {term}"
    if act == "change":
        now = NO_TERM if no_term else f"It will end on {_day(term_ends_on)}."
        return (CHANGE_TOPIC + name)[:90], f"{CHANGES}{name}'s term as a trustee ends, in {seat}. {was} {now}"
    return None, None


def _being_asked(organisation, board, act, seat_id, membership_id):
    rows = _rows("""SELECT s.thread_uuid AS thread FROM public.core_boardvotesubject s
        JOIN public.cq_phases h ON h.thread_uuid=s.thread_uuid
        WHERE s.living_organism_id=%s AND s.seat_rule_uuid=%s AND s.act=%s AND s.seat_id=%s AND s.membership_id=%s
          AND h.phase IN ('PREPARATION','CLARITY','VOTING') ORDER BY s.started_at LIMIT 1""",
                 [organisation.pk, board["rule"].rule_uuid, act, seat_id, membership_id])
    return rows[0]["thread"] if rows else None


def _asking_url(user, organisation, board, seat_id, membership_id):
    # The open question about ending this seat, for a reader who may read its Topic.
    from src.intevia.services import discussion, discussion_posts

    thread = _being_asked(organisation, board, "end", seat_id, membership_id)
    if thread is None:
        return None
    try:
        discussion_posts.read_thread(credential=user, organism_uuid=organisation.organism_id,
                                     circle_uuid=board["circle"].circle_uuid, thread_uuid=thread)
    except (discussion.DiscussionRefused, discussion.DiscussionUnavailable):
        return None
    return reverse("discussion_topic", args=[organisation.organism_id, board["circle"].circle_uuid, thread])


def ask_board(user, person, organisation, board, act, membership_id, last_day=None, term_ends_on=None, no_term=False):
    """Start the Board's vote about one seat and one person, by main's own Topic and Suggestion.

    The words are written from the subject, and the subject is kept with the Topic before the vote is put
    forward, so the database knows what this vote is about from its first act. Returns the Topic's thread,
    or None where nothing was started."""
    if act not in SUBJECT_ACTS + ("change",) or board["circle"].state != "ACTIVE" or person is None:
        return None
    # An ending is any trustee's to ask for, of another trustee, and never a person's without a seat: the database
    # refuses that too (migration 0304, ruling AAZ2). The rest is the Organisation Coordinator's.
    if act == "end" and not _sits(organisation, board, person):
        return None
    if not _coordinator(organisation, person) and (act != "end" or models.OrganismMembership.objects.filter(
            pk=membership_id, identity=person).exists()):
        return None
    with transaction.atomic():
        discussion._actor(user)
        # One at a time for an organisation, as an offer is, so two presses cannot give two votes one seat.
        models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
        return _ask_board(user, person, organisation, _board(organisation), act, membership_id, last_day, term_ends_on, no_term)


def _ask_board(user, person, organisation, board, act, membership_id, last_day, term_ends_on, no_term):
    from src.intevia.services import cq, discussion, discussion_posts

    held = {member: seat for seat, member in board["held"]}
    if act == "fill":
        offers = _open_offers(organisation, board)
        spoken = asked_for(organisation, board, person)
        taken = set(held.values()) | {offer.seat_id for offer, _ in offers} | set(spoken)
        busy = set(held) | {offer.membership_id for offer, _ in offers} | set(spoken.values())
        free = [seat for seat in board["seats"] if seat not in taken]
        if not free or membership_id not in {row["membership"] for row in _people(organisation, busy)}:
            return None
        seat_id = free[0]
    else:
        seat_id = held.get(membership_id)
        if seat_id is None or membership_id in leaving(board):
            return None
        running = _being_asked(organisation, board, "renew" if act == "change" else act, seat_id, membership_id)
        if running:
            raise AlreadyAsked(running)
    if act == "end":
        if last_day is None or last_day < database_now().date():
            return None
        term_ends_on, no_term = None, False
    else:
        if (term_ends_on is None) != bool(no_term):
            return None
        last_day = None
    if act != "change" and term_is_over(term_ends_on):
        return None
    was, changes = "", None
    if act == "change":
        rows = _terms(organisation, board).get((seat_id, membership_id))
        if not rows:
            return None
        changes = rows[0]
        was = "The record sets no term." if rows[0].no_term else f"On the record it ends on {_day(rows[0].ends_on)}."
    name = _names({membership_id}).get(membership_id, "Member")
    title, words = subject_words(act, name, board["seats"].index(seat_id) + 1, len(board["seats"]), last_day,
                                 term_ends_on, no_term, was, _apart(organisation, {membership_id}).get(membership_id))
    act = "renew" if act == "change" else act
    scope = dict(credential=user, organism_uuid=organisation.organism_id, circle_uuid=board["circle"].circle_uuid)
    sits = _sits(organisation, board, person)
    with transaction.atomic():
        if sits:  # A Coordinator without a seat asks in the discussion that opened with the Board. They open none.
            discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next((row["category_uuid"] for row in discussion.board_categories(**scope)["categories"]
                         if row["functional_code"] == "DISCUSSION" and not row.get("retired")), None)
        if category is None:
            return None
        thread = uuid4()
        opening = discussion_posts.start_topic(**scope, category_uuid=category, thread_uuid=thread, post_uuid=uuid4(),
                                               request_uuid=uuid4(), title=title, markdown=words,
                                               topic_type="SUGGESTION")
        models.BoardVoteSubject.objects.create(
            thread_uuid=thread, living_organism=organisation, act=act, seat_rule_uuid=board["rule"].rule_uuid,
            seat_id=seat_id, membership_id=membership_id, last_day=last_day, term_ends_on=term_ends_on,
            no_term=bool(no_term), words=words, changes_term=changes, started_by=person)
        cq.put_forward(**scope, thread_uuid=thread, version_uuid=opening["version"], request_uuid=uuid4())
    return thread


ASK = {"fill": "Ask the Board to choose a trustee", "renew": "Ask the Board to renew this seat",
       "change": "Ask the Board to change this date",
       "end": "Ask the Board to end this seat"}
HOW_IT_ENDS = "How this seat can end"
TRUSTEES_ASK = "A trustee can ask the Board to end this seat."
ALREADY_ASKED = ("The Board is already being asked about this person's seat, and this is that question. No second question "
                 "was started. Read the words and the date it asks about.")
NOT_ASKED = "The Board's vote was not started. Nothing was changed. Check the seat and the dates, then try again."


def ready(organisation, board, person, act, membership_id, seat_id=None):
    """The one carried vote that can change this seat for this person now, with a link to its result, or None."""
    for row in decisions(organisation, board, person, act, membership_id):
        if seat_id is None or row["seat"] == seat_id:
            term = NO_TERM if row["no_term"] else f"The term ends on {_day(row['term_ends_on'])}." if row["term_ends_on"] else None
            return dict(row, term=term, url=reverse("discussion_result", args=[
                organisation.organism_id, board["circle"].circle_uuid, row["thread"], row["result"]]))
    return None


def _meeting_only_words():
    from core import outside_meeting
    return outside_meeting.only_words()


def _meeting_only(organisation):
    from core import outside_meeting
    return outside_meeting.meeting_only(organisation.organism_id)


def can_ask(organisation, board, act):
    """Whether this Board can be asked to vote on this now: any open Board of three for a new trustee, and only a
    Board at its smallest size or above for anything else. The database decides again when the vote is put forward."""
    seated = len(board["held"])
    return (board["circle"].state == "ACTIVE" and seated >= (FLOOR if act == "fill" else lawful_smallest(organisation))
            and not _meeting_only(organisation))


def _meeting_keeps_trustee(organisation, board, person):
    # A trustee who could ask to end a seat, but for the answer that the Board decides only at a meeting.
    return (person is not None and board["circle"].state == "ACTIVE" and _meeting_only(organisation)
            and len(board["held"]) >= lawful_smallest(organisation)
            and _sits(organisation, board, person) and may_end(organisation, person))


def _sits(organisation, board, person):
    # The rule's own reading of a place on this Board.
    return _rows("SELECT public.disc_board_place_ok(%s,%s,%s,public.intevia_clock_statement()) AS yes",
                 [organisation.pk, board["circle"].pk, person.pk])[0]["yes"]


def may_ask(organisation, board, person, act):
    """Whether this person's press would start this vote now, so that a button is shown to nobody else.

    An ending is the trustees' to ask for (ruling AAZ2). The rest is the Organisation Coordinator's: with a place on the
    Board as every trustee asks, and without one by the rule of migration 0304."""
    if person is None or not can_ask(organisation, board, act):
        return False
    if _sits(organisation, board, person):
        return may_end(organisation, person) if act == "end" else _coordinator(organisation, person)
    return act != "end" and asking_place(organisation.organism_id, person) is not None


def may_end(organisation, person):
    # A suspended or restricted trustee holds the seat and starts nothing. With voting off no vote is put forward.
    return bool(_rows("""SELECT public.disc_member_state(%s,%s,public.intevia_clock_statement())='ACTIVE'
        AND public.cq_settings_at(%s,public.intevia_clock_statement())->>'enabled'='true' AS yes""",
                      [organisation.pk, person.pk, organisation.pk])[0]["yes"])


def asking_place(org, person):
    """The Board's Circle and the category an Organisation Coordinator without a seat asks in, by the database's own rule, or None."""
    rows = _rows("""SELECT circle.circle_uuid AS circle, c.category_uuid AS category
        FROM public.core_livingorganism lo JOIN public.core_circle circle ON circle.parent_organism_id=lo.id AND circle.kind='GOVERNANCE'
        JOIN public.core_discboard b ON b.circle_id=circle.id JOIN public.disc_categories c ON c.board_uuid=b.board_uuid
        WHERE lo.organism_id=%s AND public.cq_settings_at(lo.id,public.intevia_clock_statement())->>'enabled'='true'
          AND public.disc_board_asking(lo.id,circle.id,%s,c.category_uuid,gen_random_uuid(),public.intevia_clock_statement()) IS NOT NULL
        LIMIT 1""", [org, person.pk])
    return (rows[0]["circle"], rows[0]["category"]) if rows else None


def asked(request, organisation, board, act, membership_id, **said):
    """Start the vote and send the person to its Topic, or say plainly why it was not started."""
    from src.intevia.services import discussion

    try:
        thread = ask_board(request.user, request.intevia_identity, organisation, board, act, membership_id, **said)
    except discussion.DiscussionRefused as refused:
        log.warning("Board vote on a seat not started. Main refused it.")
        messages.error(request, f"{refused} Nothing was changed.")
        return None
    except AlreadyAsked as already:
        messages.info(request, ALREADY_ASKED)
        return redirect(reverse("discussion_topic", args=[organisation.organism_id, board["circle"].circle_uuid, already.thread]))
    except Exception as exc:
        log.warning("Board vote on a seat not started. %s", type(exc).__name__)
        thread = None
    if thread is None:
        messages.error(request, NOT_ASKED)
        return None
    messages.success(request, "The Board's vote is started, with its words written. The trustees can now answer it.")
    return redirect(reverse("discussion_topic", args=[organisation.organism_id, board["circle"].circle_uuid, thread]))


def asked_without_a_seat(thread):
    """Who put this vote to the Board by the Organisation Coordinator's office, with no seat on it. None for any other."""
    rows = _rows(f"""SELECT {shown_name_sql('a.actor_id')} AS name FROM public.core_discthread t
        JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
        WHERE t.thread_uuid=%s AND a.authority_source->>'route'='BOARD_ASKING'""", [thread])
    return rows[0]["name"] if rows else None


def words_kept(thread):
    """Whether this question still asks what INTEVIA wrote. The database asks the same before any trustee prepares it."""
    return _rows("SELECT public.disc_board_words_kept(%s) AS kept", [thread])[0]["kept"]


ASK_AGAIN = ("The Board can be asked again once a seat is free.",
             "The Board can be asked again from the Board's page.",
             "To offer the seat again, ask the Board again from the Board's page.",
             "Ask the Board again from the Board's page.", "Ask the Board again below.")


def _said_now(org, line):
    """Advice to ask the Board again, or the reason why it cannot be asked: its own answer that it decides at a meeting."""
    from core import outside_meeting
    old = next((words for words in ASK_AGAIN if words in line), None)
    return line.replace(old, outside_meeting.only_words()) if old and outside_meeting.meeting_only(org) else line


def outcome(org, thread):
    """For the Topic's page: what this vote is about, and what has happened to the seat by it. None for any other vote."""
    lines = _outcome(org, thread)
    return lines and [_said_now(org, line) for line in lines]


def _ask_again_after_late_vote(organisation, subject):
    if subject.act == "fill":
        board = _board(organisation)
        if board is None or not _free_seats(board, _open_offers(organisation, board)):
            return "The Board can be asked again once a seat is free."
    return "The Board can be asked again from the Board's page."


def _outcome(org, thread):
    subject = models.BoardVoteSubject.objects.filter(
        thread_uuid=thread, living_organism__organism_id=org).select_related("living_organism").first()
    if subject is None:
        return None
    organisation = subject.living_organism
    name = _told_apart(organisation, _names({subject.membership_id})).get(subject.membership_id, "Member")
    changing = subject.words.startswith(CHANGES)
    lines = ["This vote is about " + {"fill": f"choosing {name} as a trustee",
                                      "renew": f"changing when {name}'s term ends" if changing else f"renewing {name}'s term",
                                      "end": f"ending {name}'s seat"}[subject.act] + "."]
    closed = _rows("""SELECT r.act_uuid AS result, r.facts->'count'->>'kind' AS kind, r.effective_at AS decided_at
        FROM public.core_cqact r WHERE r.thread_uuid=%s AND r.organism_id=%s AND r.facts ? 'count' ORDER BY r.ordinal DESC LIMIT 1""",
                   [thread, organisation.pk])
    if not closed and _rows("""SELECT 1 AS withdrawn FROM public.core_cqact a JOIN public.cq_phases h USING(act_uuid)
            WHERE a.thread_uuid=%s AND a.operation='WITHDRAW'""", [thread]):
        return lines + ["The question was withdrawn before the vote, so the seat is unchanged. "
                        "The Board can be asked again from the Board's page."]
    from core import outside_meeting
    if not closed or closed[0]["kind"] == "NO_DECISION_MEETING_ONLY":
        notice = outside_meeting.question_notice(thread)
        if notice:
            return [lines[0].replace("This vote is about", "This question is about", 1),
                    notice, "This question has not changed the seat."]
    if not closed:
        # A question that has lost its vacancy says so while it is still open.
        late = overtaken(organisation, subject.seat_rule_uuid, {
            "act": subject.act, "seat": subject.seat_id, "member": subject.membership_id, "started_at": subject.started_at,
            "term_ends_on": subject.term_ends_on}) if subject.act in ("fill", "end") else None
        if late == SEAT_ENDED:
            return lines + [late]
        return lines + ([late, _ask_again_after_late_vote(organisation, subject)] if late else
                        ["The seat changes only if this vote carries."])
    if closed[0]["kind"] != "QUALIFIED":
        return lines + ["The vote did not carry, so the seat is unchanged."]
    result = closed[0]["result"]
    if not _rows(f"""SELECT 1 AS kept FROM public.core_cqact r JOIN public.core_boardvotesubject s
            ON s.thread_uuid=r.thread_uuid WHERE r.act_uuid=%s AND {WORDS_KEPT}""", [result]):
        return lines + ["The vote carried. " + REWORDED]
    waits = "An Organisation Coordinator records it from the Board's page."
    about = dict(act="change" if changing else subject.act, seat=subject.seat_id, member=subject.membership_id,
                 started_at=subject.started_at, changes_term=subject.changes_term_id, term_ends_on=subject.term_ends_on, decided_at=closed[0]["decided_at"])
    late = None if used(organisation, result) else overtaken(organisation, subject.seat_rule_uuid, about)
    if late == SEAT_ENDED:
        return lines + ["The vote carried.", late]
    if late:
        return lines + ["The vote carried.", late, _ask_again_after_late_vote(organisation, subject)]
    if subject.act == "fill":
        offer = models.BoardSeatOffer.objects.filter(living_organism=organisation, board_result_uuid=result).first()
        if offer is not None and offer.withdrawn_by_id is not None:
            return lines + [f"On this vote {name} was offered the seat on {_day(offer.offered_at.date())}. The Organisation "
                            f"Coordinator withdrew the offer on {_day(offer.declined_at.date())}. This vote is used. "
                            "To offer the seat again, ask the Board again from the Board's page."]
        if offer is not None and offer.declined_at is not None:
            return lines + [f"On this vote {name} was offered the seat on {_day(offer.offered_at.date())} and "
                            f"declined it on {_day(offer.declined_at.date())}. This vote is used. "
                            "To offer the seat again, ask the Board again from the Board's page."]
        seated = models.CircleParticipation.objects.filter(
            membership_id=subject.membership_id, seat_id=subject.seat_id, seat_rule_uuid=subject.seat_rule_uuid,
            decision__isnull=False, effective_at__gte=offer.offered_at).exists() if offer else False
        lines.append(f"The vote carried. {name} is not offered the seat yet. {waits}" if offer is None else
                     f"On this vote {name} was offered the seat on {_day(offer.offered_at.date())}. " + (
                         "They have taken the seat." if seated else
                         "They are a trustee once they accept and an Organisation Coordinator confirms."))
    elif subject.act == "renew":
        row = models.BoardSeatTerm.objects.filter(living_organism=organisation, board_result_uuid=result).first()
        done, not_done = ("changed", "The date is not changed yet.") if changing else ("renewed", "The term is not renewed yet.")
        lines.append(f"The vote carried. {not_done} {waits}" if row is None else
                     f"On this vote the {'date' if changing else 'term'} was {done} on {_day(row.recorded_at.date())}. "
                     + (NO_TERM if row.no_term else f"The term ends on {_day(row.ends_on)}."))
    else:
        ended = _rows("""SELECT u.effective_at AS at, u.facts->>'end' AS until FROM public.core_cqact u
            WHERE u.organism_id=%s AND u.operation='BOARD_RESIGN' AND u.facts->>'result'=%s LIMIT 1""",
                      [organisation.pk, str(result)])
        lines.append(f"The vote carried. The seat has not ended yet. {waits}" if not ended else
                     f"On this vote the seat's end was recorded on {_day(ended[0]['at'].date())}.")
    return lines


def overtaken_result(org, thread):
    """For the result's page: why a carried vote on a seat changes nothing now, in one sentence, or None."""
    return overtaken_lines(outcome(org, thread))


def overtaken_lines(lines):
    lines = lines or []
    return next((line for line in lines if line in (SEAT_TAKEN, SEAT_ENDED, TERM_OVER, OVERTAKEN, OVER_ALREADY)), None) if (
        "The vote carried." in lines) else None


def chosen_words(org, circle_uuid, offer):
    """How this person was chosen, as the offer remembers it: by the Board's decision, by the members, or neither."""
    if offer.board_result_uuid:
        return {"by": "Chosen by the Board on", "on": offer.board_decided_at,
                "until": getattr(offer, "until_next_meeting", False),
                "url": reverse("discussion_result", args=[org, circle_uuid, offer.board_thread_uuid,
                                                          offer.board_result_uuid])}
    if offer.members_chose_on:
        return {"by": "Chosen by the members on", "on": offer.members_chose_on, "until": False, "url": None}
    placed = getattr(offer, "placed_with", None)
    if placed is not None:
        return {"by": "Placed by the Organisation Coordinator on", "on": offer.offered_at, "until": False, "url": None,
                "why": f"The Board had {placed} trustee{'' if placed == 1 else 's'} and could not vote."}
    return None


def _chosen(organisation, board):
    """Seated trustees whose offer records that the members chose them, with the day. Main's own record of the
    seat says the Organisation Coordinator decided it; this line is what keeps the page honest."""
    held = {(seat, member) for seat, member in board["held"]}
    rows = [offer for offer in models.BoardSeatOffer.objects.filter(
        living_organism=organisation, seat_rule_uuid=board["rule"].rule_uuid,
        declined_at__isnull=True).order_by("offered_at", "pk")
        if (offer.seat_id, offer.membership_id) in held and (
            offer.board_result_uuid or offer.members_chose_on or offer.placed_with is not None)]
    names = _names({offer.membership_id for offer in rows})
    return [{"name": names.get(offer.membership_id, "Member"),
             **chosen_words(organisation.organism_id, board["circle"].circle_uuid, offer)} for offer in rows]


def _declined(organisation, board, offers):
    """People who declined and have no newer offer or seat, so the Coordinator knows the seat is free again."""
    busy = {member for _, member in board["held"]} | {offer.membership_id for offer, _ in offers}
    latest = {}
    for offer in models.BoardSeatOffer.objects.filter(
            living_organism=organisation, seat_rule_uuid=board["rule"].rule_uuid,
            declined_at__isnull=False).order_by("declined_at", "pk"):
        if offer.membership_id not in busy:
            latest[offer.membership_id] = offer
    names = _told_apart(organisation, _names(set(latest)))
    return [{"name": names.get(member, "Member"), "on": offer.declined_at, "withdrawn": offer.withdrawn_by_id is not None}
            for member, offer in latest.items()]


def stands(board, offer):
    """Whether this offer can still seat its person, by the condition main holds on an open Board (migration 0194)."""
    return bool(board["circle"].state != "ACTIVE" or offer.board_result_uuid or offer.members_chose_on
                or (offer.placed_with is not None and len(board["held"]) < FLOOR))


def withdraw(person, organisation, offer_uuid):
    """The Coordinator takes back an offer nobody has been seated on. The person's consent stays on the record.

    Main reads a closed offer as standing behind no request, so nobody can be seated on it. Returns the offer, or None."""
    with transaction.atomic():
        models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
        board = _board(organisation)
        if not _coordinator(organisation, person):
            return None
        row = next((offer for offer, _ in _open_offers(organisation, board) if offer.offer_uuid == offer_uuid), None)
        if row is None:
            return None
        row.declined_at, row.withdrawn_by = database_now(), person
        row.save(update_fields=["declined_at", "withdrawn_by"])
        return row


def waiting(request, org):
    """The reader's own open offer in this organisation, for the notice on its home page, or None."""
    person = request.intevia_identity
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation and person else None
    if board is None:
        return None
    for offer, request_ in _open_offers(organisation, board):
        if offer.membership.identity_id == person.pk:
            by = _rows(f"SELECT {board_name_or_sql('p.id', '%s', shown_name_sql('p.id'))} AS name FROM public.core_identity p WHERE p.id=%s",
                       [organisation.pk, offer.offered_by_id])[0]["name"]
            return {"offer": offer, "accepted": request_ is not None, "by": by,
                    "url": reverse("board_seat_offer", args=[org, offer.offer_uuid])}
    return None


def _service():
    return boards.OrganismGovernanceService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)


def _keys(offer, step):
    return boards.board_seat_keys(offer, step)


def offer_seat(person, organisation, membership_id, members_chose_on=None, decision=None, until_next_meeting=False,
               term_ends_on=None, no_term=False):
    """Record the Coordinator's offer of the first free seat to an active member. Returns the offer.

    One vote gives one offer, ever. The database holds it (migration 0199), so a second is refused here as None."""
    try:
        return _offer_seat(person, organisation, membership_id, members_chose_on, decision, until_next_meeting,
                           term_ends_on, no_term)
    except IntegrityError:
        return None


def _offer_seat(person, organisation, membership_id, members_chose_on, decision, until_next_meeting, term_ends_on,
                no_term):
    with transaction.atomic():
        # One offer at a time for an organisation, so two presses cannot give one seat to two people.
        models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
        board = _board(organisation)
        if board is None or not _coordinator(organisation, person):
            return None
        offers = _open_offers(organisation, board)
        taken = {seat for seat, _ in board["held"]} | {offer.seat_id for offer, _ in offers}
        busy = {member for _, member in board["held"]} | {offer.membership_id for offer, _ in offers}
        free = [seat for seat in board["seats"] if seat not in taken]
        if not free or membership_id not in {row["membership"] for row in _people(organisation, busy)}:
            return None
        # A seat the Board is already being asked about is offered last, so its vote still has a seat to fill.
        spoken = asked_for(organisation, board, person) if board["circle"].state == "ACTIVE" else {}
        chose, seat_id = {}, next((seat for seat in free if seat not in spoken), free[0])
        if board["circle"].state == "ACTIVE" and len(board["held"]) < FLOOR:
            # Too few trustees to hold any vote: the Coordinator places the person, and the offer says so (VY3).
            if members_chose_on is None:
                chose = {"placed_with": len(board["held"])}
        elif board["circle"].state == "ACTIVE":
            # Once the Board can vote, a seat is offered only on the Board's carried vote about this person and
            # this seat, used once, or on the members' choice.
            picked = next((row for row in decisions(organisation, board, person, "fill", membership_id)
                           if str(row["result"]) == str(decision) and row["seat"] in free), None)
            if picked is None and members_chose_on is None:
                return None
            if picked is not None:
                chose = dict(board_result_uuid=picked["result"], board_thread_uuid=picked["thread"],
                             board_decided_at=picked["decided_at"], until_next_meeting=bool(until_next_meeting))
                members_chose_on = None
                # The seat and the term are the ones the trustees voted on.
                seat_id, term_ends_on, no_term = picked["seat"], picked["term_ends_on"], picked["no_term"]
        if (term_ends_on is None) != bool(no_term):
            # Every offer says when the term ends, or that the constitution sets none.
            return None
        if term_is_over(term_ends_on):
            return None
        made = models.BoardSeatOffer.objects.create(**chose,
            living_organism=organisation, membership_id=membership_id, seat_rule_uuid=board["rule"].rule_uuid,
            seat_id=seat_id, offered_at=database_now(), offered_by=person, members_chose_on=members_chose_on)
        record_term(person, organisation, board, membership_id, seat_id, term_ends_on, no_term)
        return made


def accept(user, organisation, board, offer):
    """The member's own consent: main's request for the seat. It seats nobody."""
    _service().request_governance_seat(boards.RequestGovernanceSeatCommand(
        credential=user, living_organism_uuid=organisation.organism_id, circle_uuid=board["circle"].circle_uuid,
        seat_rule_uuid=offer.seat_rule_uuid, seat_id=offer.seat_id, effective_at=database_now(),
        **_keys(offer, "REQUEST")))


class OfferedTermOver(Exception):
    """The term an offer names is over, so nobody is seated on it."""


def offered_term_over(offer):
    """Whether the term recorded for this offer is over. An offer from before terms were recorded has none."""
    return term_is_over(boards.offered_term_end(offer))


def seat(user, organisation, offer, request_):
    """The Coordinator's decision on the member's request: main's own admission to the seat."""
    if offered_term_over(offer):
        raise OfferedTermOver()
    return _service().decide_governance_seat(boards.DecideGovernanceSeatCommand(
        credential=user, living_organism_uuid=organisation.organism_id, request_uuid=request_.request_uuid,
        outcome="ACCEPT", effective_at=database_now(), **_keys(offer, "DECIDE")))


def _find(request, org, offer_uuid):
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None:
        return None
    for offer, request_ in _open_offers(organisation, board):
        if offer.offer_uuid == offer_uuid:
            return organisation, board, offer, request_
    return None


def _own_membership(organisation, request):
    person = request.intevia_identity
    if person is None:
        return None
    return models.OrganismMembership.objects.filter(living_organism=organisation, identity=person).values_list(
        "pk", flat=True).first()


def _term_from(request):
    """The term's end as the form gave it: a date, or the choice that the constitution sets no term. A wrong date is neither."""
    none = request.POST.get("no_term") == "yes"
    text = request.POST.get("term_ends_on", "").strip()
    try:
        ends = parse_date(text) if text and not none else None
    except ValueError:
        ends = None
    return ends, none and not text


def _late(organisation, decision):
    # Why the vote a press came with can no longer fill its seat, or None: an older page still shows its button.
    try:
        decision = UUID(str(decision))
    except ValueError:
        return None
    row = _rows("SELECT thread_uuid AS thread FROM public.core_cqact WHERE act_uuid=%s AND organism_id=%s", [decision, organisation.pk])
    return overtaken_result(organisation.organism_id, row[0]["thread"]) if row else None


def _unavailable(request, posted=False):
    return render(request, "core/organisation_unavailable.html", {"refused_submission": posted}, status=404)


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def offer(request, org):
    """The Coordinator offers a seat. The member is told on the organisation's home page."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None or not _coordinator(organisation, request.intevia_identity):
        return _unavailable(request, True)
    chosen = request.POST.get("members_chose_on", "").strip()
    try:
        day = parse_date(chosen) if chosen else None
        if chosen and (day is None or day > database_now().date()):
            messages.error(request, "Give the day the members chose this person, today or earlier. No seat was offered.")
            return redirect(reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")
        member = int(request.POST.get("member", ""))
        if "start_vote" in request.POST:
            # The Board's vote on this person, with its words written and what it is about kept with it.
            ends, none = _term_from(request)
            if (ends is None) != none or term_is_over(ends):
                messages.error(request, by_sentence((DAY_TO_COME if term_is_over(ends) else NEEDS_TERM).replace(
                    "No seat was offered.", "The vote was not started.")))
                return redirect(reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")
            return asked(request, organisation, board, "fill", member, term_ends_on=ends, no_term=none) or redirect(
                reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")
        if (board["circle"].state == "ACTIVE" and len(board["held"]) >= FLOOR
                and not request.POST.get("decision") and day is None):
            messages.error(request, NEEDS_DECISION)
            return redirect(reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")
        ends, none = _term_from(request)
        if not request.POST.get("decision") and ((ends is None) != none or term_is_over(ends)):
            # On the Board's vote the term is the one voted on, so the form's own date is not asked for.
            messages.error(request, by_sentence(DAY_TO_COME if term_is_over(ends) else NEEDS_TERM))
            return redirect(reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")
        made = offer_seat(request.intevia_identity, organisation, member, day, request.POST.get("decision") or None,
                          request.POST.get("until_next_meeting") == "yes", ends, none)
    except (ValueError, DatabaseError) as exc:
        log.warning("Board seat not offered. %s", type(exc).__name__)
        made = None
    if made is None:
        late = _late(organisation, request.POST.get("decision"))
        messages.error(request, by_sentence(_said_now(org, f"No seat was offered. {late} Ask the Board again below.") if late else
                                            "No seat was offered. Check who is already seated or offered a seat, then try again."))
    else:
        name = _told_apart(organisation, _names({made.membership_id})).get(made.membership_id, "The member")
        # Until Home shows the offer (owed row C1-2206), the Coordinator tells the person where it waits.
        messages.success(request, f"{name} is offered a seat.\n\nThe offer waits on {name}'s Home.\n\n"
                                  f"They are a trustee once they accept and you confirm.")
    return redirect(reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees")


def _closed_offer(request, org, offer, person):
    # Only the original addressee can learn that this particular offer existed.
    if person is None or not models.BoardSeatOffer.objects.filter(
            offer_uuid=offer, living_organism__organism_id=org,
            membership__living_organism__organism_id=org, membership__identity_id=person.pk).exists():
        return _unavailable(request, request.method == "POST")
    try:
        named = navigation.member_organisation_name(credential=request.user, organism_uuid=org)
    except navigation.NavigationUnavailable:
        named = None
    home = reverse("organisation_home", args=[org]) if named else reverse("f0-organisation")
    return render(request, "core/board_seat_offer_closed.html", {
        "organisation": named, "library_org": org if named else None, "home": home,
        "why": NOT_YOURS}, status=409 if request.method == "POST" else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def answer(request, org, offer):
    """The offered member reads what a trustee is here, and accepts or declines."""
    found = _find(request, org, offer)
    person = request.intevia_identity
    if found is None:
        return _closed_offer(request, org, offer, person)
    if person is None or found[2].membership.identity_id != person.pk:
        return _unavailable(request, request.method == "POST")
    organisation, board, row, request_ = found
    try:
        named = navigation.member_organisation_name(credential=request.user, organism_uuid=org)
    except navigation.NavigationUnavailable:
        # The offer stays on the record after its person has left.
        return _unavailable(request, request.method == "POST")
    home = reverse("organisation_home", args=[org])
    over = offered_term_over(row)
    standing = stands(board, row) and not over
    no_more = OFFER_OVER_YOURS if over else STANDS_NO_MORE
    if request.method == "POST" and request_ is None and not standing and request.POST.get("answer") == "accept":
        messages.error(request, no_more)
        return redirect(home)
    if request.method == "POST" and request_ is None:
        try:
            if request.POST.get("answer") == "accept":
                accept(request.user, organisation, board, row)
                messages.success(request, "You accepted the seat. You are a trustee once the Organisation "
                                          "Coordinator confirms it.")
            elif request.POST.get("answer") == "decline":
                with transaction.atomic():
                    updated = models.BoardSeatOffer.objects.filter(pk=row.pk, declined_at__isnull=True).update(
                        declined_at=database_now())
                    if updated:
                        home_notices.tell("seat", row.pk)
                if updated:
                    messages.success(request, "You declined the seat. Nothing else has changed.")
                else:
                    messages.error(request, NOT_YOURS)
            else:
                messages.error(request, NOT_DONE)
        except Exception as exc:
            # Refusal and driver errors can contain private parameters.
            log.warning("Board seat answer not recorded. %s", type(exc).__name__)
            messages.error(request, NOT_DONE)
        return redirect(home)
    seats = len(board["seats"])
    return render(request, "core/board_seat_offer.html", {
        "organisation": named,
        "library_org": org, "home": home,
        "offer": row, "accepted": request_ is not None, "means": MEANS,
        "stands_no_more": None if standing else no_more,
        "chosen": chosen_words(org, board["circle"].circle_uuid, row),
        "term": term_words(_terms(organisation, board).get((row.seat_id, row.membership_id), []), database_now().date()),
        "by": _rows(f"SELECT {board_name_or_sql('p.id', '%s', shown_name_sql('p.id'))} AS name FROM public.core_identity p WHERE p.id=%s",
                    [organisation.pk, row.offered_by_id])[0]["name"],
        "headline": headline(len(board["held"]), seats, lawful_smallest(organisation)).replace("Your Board", "The Board")})


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def confirm(request, org, offer):
    """The Coordinator seats a member who has accepted, or withdraws an offer that is not confirmed."""
    found = _find(request, org, offer)
    if found is None or not _coordinator(found[0], request.intevia_identity):
        return _unavailable(request, True)
    organisation, board, row, request_ = found
    back = reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees"
    if request.POST.get("press") == "withdraw":
        taken_back = withdraw(request.intevia_identity, organisation, offer)
        name = _told_apart(organisation, _names({row.membership_id})).get(row.membership_id, "The member")
        if taken_back is None:
            messages.error(request, NOT_YOURS)
        else:
            messages.success(request, f"The offer to {name} is withdrawn. Nobody was seated, and the seat is free." + (
                " The Board's vote is used, so offering it again needs a new vote." if taken_back.board_result_uuid else ""))
        return redirect(back)
    if request_ is None:
        messages.error(request, "This person has not accepted yet. Nobody was seated.")
        return redirect(back)
    name = _told_apart(organisation, _names({row.membership_id})).get(row.membership_id, "The member")
    try:
        seat(request.user, organisation, row, request_)
    except OfferedTermOver:
        messages.error(request, by_sentence(OFFER_OVER))
    except boards.SBGGovernanceRefused as refused:
        # Main's own sentence says what was refused and that nothing changed.
        log.warning("Board seat not confirmed. Main refused the decision.")
        messages.error(request, str(refused))
    except Exception as exc:
        log.warning("Board seat not confirmed. %s", type(exc).__name__)
        messages.error(request, NOT_DONE)
    else:
        messages.success(request, f"{name} is a trustee.")
    return redirect(back)


def _switch_on(scope, organisation, circle, current, shown):
    """Switch voting on with the constitution's voting rules, in one of main's own settings changes.

    Called while this press has the organisation's turn (voting_rules.taking_turns), so what was said, the
    comparison and main's answer are one. ``shown`` is the mark of the rules the press's page showed.

    Returns True where the rules went with it and None where the constitution gave none. Where main refuses the
    rules, or they cannot be read or cited, voting is not switched on: RulesRefused carries what the
    Coordinator reads (direction 148).
    """
    from core import voting_rules
    from src.intevia.services import cq

    # Voting is switched on once every line is checked (direction 196): a rule nobody checked counts no ballot.
    left = voting_rules.to_check(organisation)
    if left:
        raise RulesRefused([voting_rules.not_checked_words(left)])
    from core import outside_meeting, essential_answers
    missing = essential_answers.problem(organisation)
    if missing:
        raise RulesRefused([missing], ask=True)
    if outside_meeting.latest(organisation.organism_id) is None:
        raise RulesRefused([outside_meeting.NEEDED])
    try:
        rules = voting_rules.changes(scope["credential"], organisation, circle.circle_uuid, current["settings"])
    except voting_rules.NeedsRecord as needs:
        raise RulesRefused([str(needs)])
    except Exception as exc:
        log.error("The constitution's voting rules could not be read. %s", type(exc).__name__)
        raise RulesRefused([RULES_UNREAD])
    rules.update(essential_answers.settings(organisation))
    # The rule main would really use is compared with what the person said, before anything is sent (direction 206).
    differ = voting_rules.differences(organisation, circle.circle_uuid, {**current["settings"], **rules})
    if differ:
        raise RulesRefused([voting_rules.TWO_RULES], ask=True)
    from core.voting_rules_page import _named_rules
    named = _named_rules(organisation, current["version"])
    if shown != voting_rules.shown_before_on(organisation, circle.circle_uuid, current["settings"], named)[1]:
        raise RulesRefused([RULES_CHANGED])
    try:
        # The request is named from the version it changes, so a second press changes nothing more.
        cq.change_settings(**scope, predecessor=current["version"], changes={"enabled": True, **rules},
                           request_uuid=uuid5(circle.circle_uuid, f"voting-on:{current['version']}"))
    except cq.CQRefused as refused:
        if not rules:
            raise
        log.warning("Main refused the constitution's voting rules. %s", getattr(refused, "code", ""))
        # Main refuses the whole change. Each rule is then put to main's own check alone, writing nothing, to
        # find the one that stopped it. Where none is refused alone, every rule sent is named.
        stopped = voting_rules.refused_alone(organisation.pk, current, rules) or rules
        raise RulesRefused([RULES_REFUSED, *voting_rules.sent_words(stopped, circle.circle_uuid),
                            f"INTEVIA's reason: {refused}", RULES_WHAT_TO_DO],
                           stopped=_named(stopped, circle.circle_uuid), reason=getattr(refused, "code", "") or "")
    return True if rules.get("provisions") else None


def _what_counts(organisation, held):
    """After the press, where no rule went with it: what votes are counted by. Only an approved copy is said to give none."""
    from core import voting_rules

    unread = voting_rules.unread_lines(organisation, {**held, "enabled": True})
    if unread:
        return " ".join(unread)
    if not voting_rules.as_usual(held):
        return RULES_AS_HELD
    return RULES_USUAL if voting_rules.constitution(organisation) == voting_rules.READ else RULES_USUAL_ALONE


class RulesRefused(Exception):
    """Voting was not switched on. The lines say which rules were sent and what to do."""

    def __init__(self, lines, ask=False, stopped=(), reason=""):
        """Keep the lines for the page, and join them as the error's own text. ``stopped`` is copied into a list.
        ``reason`` is kept as it is given."""
        super().__init__(" ".join(lines))
        self.lines, self.stopped, self.reason = lines, list(stopped), reason
        self.ask = ask  # The page where both rules are shown asks which is right.


def _named(patch, board_uuid):
    """Each refused rule as Support reads it: its name and its clause's number. No words of the constitution."""
    names = {"CQPT": "How many must take part", "CQPT_SHARE": "How many must take part, as a share",
             "CQT": "What counts as carried", "BASE": "What it is counted from"}
    return [(f'{names.get(law.get("setting"), str(law.get("setting")))}, '
             f'{"the Board" if law.get("body") == str(board_uuid) else "the members"}', str(law.get("provision", "")))
            for law in patch.get("provisions", [])]


def _support_place(told):
    """Where the person comes from, for the Support link: "voting", then the first refusal's own reference.

    A report answers with a reference (a string) for a time it has just recorded, with True for a fault already
    known and no new time, and with False where Support could not be told. Only a reference is passed on.
    """
    reference = next((answer for answer in told if isinstance(answer, str) and answer), "")
    return "voting:" + reference if reference else "voting"


def _support_line(told):
    """What the refusal says of Support: told, kept until there is a team, or ask them yourself."""
    from core import support
    if not all(told):
        return SUPPORT_ASK
    try:
        return SUPPORT_KEPT if support.nobody_yet() else SUPPORT_TOLD
    except DatabaseError:
        return SUPPORT_ASK


def _tell_support(request, organisation, refused):
    """Main refused a constitution's rule: Support is told, once for each rule, and the person is shown the way to ask (C1-1821).

    Called after the press's own work has ended and outside any transaction. A report never raises.
    """
    from core import support
    told = [support.refused_voting_rule(organisation, rule=rule, clause=clause, reason=refused.reason)
            for rule, clause in refused.stopped]
    # One card: what was not done, why, what to do, and the way to Support, a sentence to a paragraph (ruling EM1).
    # The tag is the place the person comes from, with the reference of this very refusal where the report
    # gave one, so their request joins this occurrence and no other (support.fault_for; direction 188).
    messages.error(request, "\n".join([*refused.lines, _support_line(told)]), extra_tags=_support_place(told))


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def open_board(request, org, step):
    """The Coordinator switches voting on, or opens the Board, by main's own two commands."""
    from core import voting_rules
    from src.intevia.services import cq
    from src.intevia.services.circle_participation import CircleAccessRefused

    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None or not _coordinator(organisation, request.intevia_identity):
        return _unavailable(request, True)
    back = reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees"
    scope, told = dict(credential=request.user, organism_uuid=org), None

    def tell(kind, words):
        """What opening the Board answers stands one sentence to a line. Switching voting on answers as before."""
        lined = step != "voting"
        getattr(messages, kind)(request, by_sentence(words) if lined else words)

    try:
        if step == "voting":
            with voting_rules.taking_turns(organisation):
                current, followed = cq.settings(**scope), None
                if not current["settings"]["enabled"]:
                    # The request is named from the version it changes, so a second press changes nothing more.
                    followed = _switch_on(scope, organisation, board["circle"], current, request.POST.get("shown"))
            messages.success(request, "Voting is on. " + VOTING_ALL)
            if followed:
                messages.success(request, RULES_RECORDED)
            elif not current["settings"]["enabled"]:
                from core import essential_answers
                messages.info(request, RULES_AS_HELD if essential_answers.settings(organisation)
                              else _what_counts(organisation, current["settings"]))
        else:
            kind, said = _open(scope, organisation, board["circle"], request.POST.getlist("chairs"))
            if OPEN_LINE in said:
                from core import outside_meeting
                row = outside_meeting.latest(org)
                if row and row.rule["answer"] == "NO":
                    said = said.replace(OPEN_LINE, "The Board is open.")
            tell(kind, said)
    except voting_rules.TurnTaken:
        messages.error(request, voting_rules.TURN_TAKEN)
    except RulesRefused as refused:
        log.warning("Voting not switched on. The constitution's rules were refused or could not be cited.")
        if refused.stopped:
            # One card for the whole refusal, with Support's line as its last paragraph (ruling EM1).
            told = refused
        else:
            messages.error(request, "\n".join(refused.lines))
        if refused.ask:
            return redirect("voting_rules_check", org=org)
    except (cq.CQRefused, CircleAccessRefused) as refused:
        # Main's own sentence says what is still needed.
        log.warning("Board not opened. Main refused the %s step.", step)
        tell("error", str(refused))
    except Exception as exc:
        log.warning("Board not opened. %s", type(exc).__name__)
        tell("error", NOT_DONE)
    if told is not None:
        _tell_support(request, organisation, told)
    return redirect(back)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def term(request, org, member):
    """The Coordinator records or corrects when a seated trustee's term ends, or renews it. Earlier rows are kept."""
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    if board is None or not _coordinator(organisation, request.intevia_identity):
        return _unavailable(request, request.method == "POST")
    seat_id = next((seat for seat, held in board["held"] if held == member), None)
    if seat_id is None:
        return _unavailable(request, request.method == "POST")
    back = reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees"
    today = database_now().date()
    name = _told_apart(organisation, _names({member})).get(member, "This trustee")
    rows = _terms(organisation, board).get((seat_id, member), [])
    renewing = bool(rows) and (request.GET.get("renew") == "yes" or request.POST.get("renew") == "yes")
    opened = board["circle"].state == "ACTIVE"
    problem = None
    if request.method == "POST":
        ends, none = _term_from(request)
        chose = request.POST.get("members_chose_on", "").strip()
        try:
            day = parse_date(chose) if chose else None
        except ValueError:
            day = None
        if (ends is None) != none and not request.POST.get("decision"):
            problem = "Give the day the term ends, or choose that your constitution sets no term. Nothing was changed."
        elif "ask_board" in request.POST and opened and rows and not renewing and (rows[0].ends_on, rows[0].no_term) == (ends, none):
            problem = SAME_TERM
        elif "ask_board" in request.POST and opened and rows and renewing and ends is not None and ends <= today:
            problem = ENDS_TOO_SOON
        elif "ask_board" in request.POST and opened and rows:
            try:
                # The question is put about the term this page showed.
                with _term_as_shown(organisation, board, member, seat_id, request.POST.get("shown"), asking=request.user):
                    return asked(request, organisation, board, "renew" if renewing else "change", member, term_ends_on=ends,
                                 no_term=none) or redirect(
                        reverse("board_seat_term", args=[org, member]) + ("?renew=yes" if renewing else ""))
            except discussion.DiscussionUnavailable:
                return _unavailable(request, True)
            except TermChanged:
                problem = TERM_CHANGED
        elif chose and (day is None or day > today):
            problem = "Give the day the members chose them again, today or earlier. Nothing was changed."
        elif renewing and day is not None and ends is not None and ends <= day and not request.POST.get("decision"):
            problem = ENDS_BEFORE_CHOSEN
        elif renewing:
            try:
                with _term_as_shown(organisation, board, member, seat_id, request.POST.get("shown")):
                    made = renew_term(request.intevia_identity, organisation, board, member, seat_id, ends, none,
                                      request.POST.get("decision") or None, day)
                problem = None if made else NEEDS_RENEWAL_DECISION
            except TermChanged:
                problem = TERM_CHANGED
            if problem is None:
                # The term that was recorded, which a vote sets, not the one in the form.
                messages.success(request, f"{name}'s term is renewed: {term_said(made)}")
                return redirect(back)
        else:
            try:
                with _term_as_shown(organisation, board, member, seat_id, request.POST.get("shown")):
                    made = set_term(request.intevia_identity, organisation, board, member, seat_id, ends, none,
                                    request.POST.get("decision") or None)
            except TermChanged:
                problem = TERM_CHANGED
            except TermRefused as refused:
                problem = str(refused)
            else:
                messages.success(request, f"{name}: {NO_TERM if made.no_term else 'the term ends on ' + _day(made.ends_on) + '.'}")
                return redirect(back)
        rows = _terms(organisation, board).get((seat_id, member), [])
    act = "renew" if renewing else "change"
    by_vote = opened and bool(rows)
    meeting_only = by_vote and _meeting_only(organisation)
    return render(request, "core/board_seat_term.html", {
        "organisation": navigation.member_organisation_name(credential=request.user, organism_uuid=org),
        "library_org": org, "back": back, "name": name, "now": term_words(rows, today), "problem": problem,
        "shown": term_mark(rows),
        "meeting_only": _meeting_only_words() if meeting_only else "",
        "renewing": renewing, "by_vote": by_vote, "earliest": today.isoformat() if opened and not rows else None,
        "term_by_vote": TERM_BY_VOTE if by_vote and not renewing else None,
        "ready": ready(organisation, board, request.intevia_identity, act, member, seat_id) if by_vote else None,
        "ask": ASK[act] if by_vote and may_ask(organisation, board, request.intevia_identity, act) else None,
        "size_line": size_line(len(board["held"]), lawful_smallest(organisation)) if by_vote and not meeting_only else None,
        "suggested": suggested_term(organisation, today)}, status=400 if problem else 200)


def _end_as_it_stands(request, organisation, member, reason, last_day, decision, clause=""):
    """End the seat on what the record says at the moment of writing: (problem, main's answer, the last day).

    A renewal waits for the same row, so a term renewed after the page was read is seen here, before the seat is
    ended on an older vote or on a term that is no longer over (commission 215)."""
    with transaction.atomic():
        discussion._actor(request.user)
        models.LivingOrganism.objects.select_for_update().get(pk=organisation.pk)
        board, today = _board(organisation), database_now().date()
        seat_id = next((seat for seat, held in board["held"] if held == member), None)
        if seat_id is None or member in leaving(board):
            return NOT_DONE, None, last_day
        if reason == "decision":
            picked = next((row for row in decisions(organisation, board, request.intevia_identity, "end", member)
                           if str(row["result"]) == decision and row["seat"] == seat_id), None)
            if picked is None:
                return NEEDS_END_DECISION, None, last_day
            # The last day is the one the trustees voted on, or today if that day has passed.
            last_day = max(picked["last_day"], today)
        if reason in HAPPENED:
            began = _place(board, member).effective_at.date()
            rows = _terms(organisation, board).get((seat_id, member))
            if last_day is None or last_day > today:
                return NEEDS_PAST_DAY, None, last_day
            if last_day < began:
                return BEFORE_SEATED.format(name=_names({member}).get(member, "This trustee"), day=_day(began)), None, last_day
            if reason == "term" and rows and (rows[0].no_term or rows[0].ends_on > last_day):
                return TERM_RUNNING, None, last_day
        elif last_day is None or last_day < today:
            return NEEDS_LAST_DAY, None, last_day
        return None, end_seat(request.user, organisation, board, member, reason, last_day,
                              decision if reason == "decision" else None, clause if reason == "clause" else ""), last_day


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def end(request, org, member):
    """The trustee's own notice, the Organisation Coordinator's record of an end that has happened already, or the Board's vote.

    Each asks a day. Nothing is applied by itself: a person presses, and main's own writer decides."""
    from src.intevia.services import cq

    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    board = _board(organisation) if organisation else None
    own = _own_membership(organisation, request) if board else None
    holder = own is not None and own == member
    coordinator = bool(board) and _coordinator(organisation, request.intevia_identity)
    # A trustee who can ask the Board to end another's seat, and is no Organisation Coordinator.
    # Where the Board decides only at a meeting, the same trustee is told so here, not that the page is unavailable.
    trustee = bool(board) and not coordinator and not holder and (
        may_ask(organisation, board, request.intevia_identity, "end")
        or _meeting_keeps_trustee(organisation, board, request.intevia_identity))
    if board is None or member not in {held for _, held in board["held"]} or member in leaving(board) or not (
            holder or coordinator or trustee):
        return _unavailable(request, request.method == "POST")
    back = reverse("circle_page", args=[org, board["circle"].circle_uuid]) + "#trustees"
    here = reverse("board_seat_end", args=[org, member])
    name = _told_apart(organisation, _names({member})).get(member, "This trustee")
    today = database_now().date()
    seat_id = next(seat for seat, held in board["held"] if held == member)
    term = term_words(_terms(organisation, board).get((seat_id, member), []), today)
    term_over = bool(term.get("ended"))
    if request.method == "POST":
        reason = request.POST.get("reason", "")
        try:
            last_day = parse_date(request.POST.get("last_day", "").strip())
        except ValueError:
            last_day = None
        if "start_vote" in request.POST and (coordinator or trustee):
            if last_day is None or last_day < today:
                messages.error(request, NEEDS_LAST_DAY)
                return redirect(here)
            return asked(request, organisation, board, "end", member, last_day=last_day) or redirect(here)
        decision = request.POST.get("decision", "").strip()
        if reason not in REASONS or not (holder if reason == "notice" else coordinator):
            messages.error(request, OWN_NOTICE if reason == "notice" else NOT_DONE if reason else NEEDS_WHY)
            return redirect(here)
        try:
            problem, answer, last_day = _end_as_it_stands(request, organisation, member, reason, last_day, decision,
                                                          " ".join(request.POST.get("clause", "").replace(":", " ").split())[:60])
            if problem:
                messages.error(request, problem)
                return redirect(here)
        except cq.CQRefused as refused:
            messages.error(request, f"{refused} Nothing was changed.")
            return redirect(here)
        except Exception as exc:
            log.warning("Board seat not ended. %s", type(exc).__name__)
            messages.error(request, NOT_DONE)
            return redirect(here)
        if answer is None:
            messages.error(request, NOT_DONE)
            return redirect(here)
        if answer["effect"] == "AWAITING_BASIS":
            messages.warning(request, answer["message"])
        else:
            when = "The seat has ended." if last_day == today else f"The seat ends after {_day(last_day)}."
            messages.success(request, f"The record says that {name}'s seat ended on {_day(last_day)}." if reason in HAPPENED
                             else f"{ENDED[reason].format(name=name)} {when}")
        return redirect(back)
    open_board = board["circle"].state == "ACTIVE"
    meeting_only = open_board and _meeting_only(organisation)
    return render(request, "core/board_seat_end.html", {
        "meeting_only": _meeting_only_words() if meeting_only else "",
        "organisation": navigation.member_organisation_name(credential=request.user, organism_uuid=org),
        "library_org": org, "back": back, "holder": holder, "coordinator": coordinator, "name": name,
        "below": below_smallest(organisation, board), "offices": offices_ending(organisation, member),
        "today": today.isoformat(), "term": term, "term_over": term_over, "open_board": open_board,
        "ready": ready(organisation, board, request.intevia_identity, "end", member, seat_id)
        if (coordinator or trustee) and open_board else None,
        "asking": _asking_url(request.user, organisation, board, seat_id, member) if (coordinator or trustee) and open_board else None,
        "began": _place(board, member).effective_at.date().isoformat(),
        "term_running": bool(term.get("days") or term.get("sentence")),
        "ask": ASK["end"] if (coordinator or trustee) and open_board and may_ask(organisation, board, request.intevia_identity, "end") else None,
        "trustee": trustee, "trustees_ask": TRUSTEES_ASK if can_ask(organisation, board, "end") else None,
        "size_line": size_line(len(board["held"]), lawful_smallest(organisation)) if coordinator and open_board and not meeting_only else None,
        "renew_url": reverse("board_seat_term", args=[org, member]) + "?renew=yes" if coordinator else None})
