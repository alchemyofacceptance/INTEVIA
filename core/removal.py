"""Removing a person's data: the request's states, and the report for one person (direction 178, F1 and F2).

A request to remove personal data begins as a Support request of its own kind, which only INTEVIA's Privacy
Coordinator reads (core/support.py, ``ask_removal``). This module carries it on. Each step is one row with its
time; the state is worked out from the steps and the INTEVIA Clock and is never stored (addendum 161).

Nothing here removes anything. The press is ``core/removal_press.py``.
"""
from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.db import transaction

from core import models, support
from core.support import Refused

Step = models.RemovalStep.Step
Ground = models.RemovalGround.Ground
Closed = models.RemovalClosed.Kind

# His rulings: seven days to think again, which the person may give up with their password (TR2). The Privacy
# Coordinator decides by day 21 and carries out within three days of deciding (the design, section 1). On day
# 21 he ends the membership of an only Coordinator who has not left (TT4).
THINK_DAYS = 7
DECIDE_BY_DAY = 21
CARRY_OUT_DAYS = 3

THINKING = "THINKING_AGAIN"
WITH_COORDINATOR = "WITH_THE_PRIVACY_COORDINATOR"
WITHDRAWN, NOT_THEM = "WITHDRAWN", "NOT_THEM"
# Two decisions (ruling ABM1). A refusal says what INTEVIA must keep, and why, and removes nothing.
GRANTED, REFUSED, CARRIED_OUT = "GRANTED", "REFUSED", "CARRIED_OUT"
DECISIONS = (GRANTED, REFUSED)
#: The three reasons for a refusal. The form offers them in this order.
WHY = (Ground.LEGAL_CLAIM, Ground.LAW_ASKS, Ground.OTHER)
ENDED = (WITHDRAWN, NOT_THEM, REFUSED, CARRIED_OUT)

# The right to take the request back is longer than the days to think again, and is said apart from them (direction 247).
# A refusal ends it too, and so does closing it with no decision (findings 104 and 119): both close the request.
TAKE_BACK = ["You can take it back on this page while it is open.",
             "If it is granted, you can still take it back until your data is removed."]
MUST_LEAVE = "You must leave every organisation first."

# What each person reads of each state. One sentence a line.
FOR_THE_PERSON = {
    THINKING: ["Your request is in.", "You have until {until} to think again.", "INTEVIA decides nothing before then, unless you give those days up.",
               *TAKE_BACK, "Nothing has been removed yet."],
    WITH_COORDINATOR: ["Your request is with the INTEVIA Privacy Coordinator.", "INTEVIA must answer by {last_day}.",
                       *TAKE_BACK, "Nothing has been removed yet."],
    WITHDRAWN: ["Your request is withdrawn.", "Nothing was removed."],
    NOT_THEM: ["This request is closed.", "Nothing was removed."],
    GRANTED: ["Your request is granted.", "INTEVIA aims to remove your personal data by {carry_by}.",
              "You can take it back on this page at any time until your data has been removed."],
    REFUSED: ["INTEVIA cannot remove your data now.", "{kept}", "{reason}", "Nothing was removed.", "You can ask again.",
              "You can answer this decision on this page.", "{complain}", "You can complain to the Information Commission.", "You can also go to a court."],
    CARRIED_OUT: ["Your personal data was removed on {done}."],
}
NAMES = {THINKING: "Thinking again", WITH_COORDINATOR: "With the Privacy Coordinator",
         WITHDRAWN: "Withdrawn", NOT_THEM: "Closed: not the person", GRANTED: "Granted",
         REFUSED: "Refused", CARRIED_OUT: "Carried out"}


def _steps(request):
    """Give back the request's steps, oldest first."""
    return list(models.RemovalStep.objects.filter(request=request).order_by("at", "pk"))


def _is_removal(request):
    """Refuse a request of any other kind. It gives back nothing."""
    if request.kind != models.SupportRequest.Kind.REMOVAL:
        raise Refused("This is not a request to remove personal data. Nothing was changed.")


def state(request, now=None, steps=None):
    """The request's state now, worked out from its steps and the clock."""
    _is_removal(request)
    now = now or support._now()
    steps = _steps(request) if steps is None else steps
    done = {row.step for row in steps}
    for final in (Step.CARRIED_OUT, Step.WITHDRAWN, Step.NOT_THEM, Step.REFUSED, Step.GRANTED):
        if final in done:
            return str(final)
    if Step.WAIVED not in done and now < request.created_at + timedelta(days=THINK_DAYS):
        return THINKING
    # No organisation is asked any more (ruling WX1): a request past its seven days is with the Privacy Coordinator.
    return WITH_COORDINATOR


def dates(request, steps=None):
    """Every limit of the request, each worked out: nothing here is stored."""
    steps = _steps(request) if steps is None else steps
    decided = next((row.at for row in steps if row.step in DECISIONS), None)
    done = next((row.at for row in steps if row.step == Step.CARRIED_OUT), None)
    return {"asked": request.created_at, "think_until": request.created_at + timedelta(days=THINK_DAYS),
            "decide_by": request.created_at + timedelta(days=DECIDE_BY_DAY), "last_day": support.last_day(request),
            "decided": decided, "carry_by": decided + timedelta(days=CARRY_OUT_DAYS) if decided else None, "done": done}


BEST_EFFORT = "INTEVIA makes its best effort, and does everything reasonably possible to remove every trace."


def refusal(request):
    """What INTEVIA must keep, and why, as the person reads the two sentences: recorded with the refusal, both or neither."""
    row = models.RemovalGround.objects.filter(request=request, ground__in=WHY).first()
    if row is None:
        return ["The Privacy Coordinator will tell you what INTEVIA must keep.", "The Privacy Coordinator will tell you why."]
    return [f"It must keep this: {row.kept}",
            {Ground.LEGAL_CLAIM: "The reason is a legal claim.", Ground.LAW_ASKS: "The reason is that the law asks INTEVIA to keep it."}.get(
                row.ground, f"INTEVIA gave this reason: {row.sentence}")]


def closed_with(request):
    """What the press closed because of this request, as sentences for both people."""
    lines = []
    for kind, one, many in ((Closed.APPLICATION, "application to join an organisation", "applications to join an organisation"),
                            (Closed.CIRCLE_REQUEST, "request to join a Circle", "requests to join a Circle"),
                            (Closed.SUPPORT, "other request to INTEVIA", "other requests to INTEVIA")):
        count = models.RemovalClosed.objects.filter(request=request, kind=kind).count()
        if count:
            lines.append(f"{count} waiting {one if count == 1 else many} {'was' if count == 1 else 'were'} closed because of it.")
    return lines


def path(request, now=None, *, for_person):
    """The request's dates as the path here (ruling XD3): the newest at the top, the oldest at the bottom.

    A date still to come is ``ahead``: the shared component gives it an open dot and the word "By". What has
    happened takes its place by its date among what is still to come. Nothing here is stored.
    """
    now = now or support._now()
    steps = _steps(request)
    when, done = dates(request, steps), {row.step for row in steps}
    waived = Step.WAIVED in done
    ended = state(request, now, steps) in ENDED
    they, their = ("You", "Your") if for_person else ("They", "Their")
    rows = [(when["asked"], False, f"{they} asked", [])]
    still = not ended and not waived and now < when["think_until"]
    if waived:  # The day they gave the rest up, and not the day the rest would have ended: that day may still be to come.
        rows.append((next(row.at for row in steps if row.step == Step.WAIVED), False,
                     f"{they} gave up {their.lower()} days to think again", []))
    elif still or (when["think_until"] <= now and not any(
            row.step in (Step.WITHDRAWN, Step.NOT_THEM) and row.at < when["think_until"] for row in steps)):
        rows.append((when["think_until"], still, f"{they} can think again until then" if still else
                     f"{they} could think again until then", []))
    if when["decided"]:
        rows.append((when["decided"], False, "INTEVIA decided" if for_person else "Decided", []))
        if when["done"]:
            rows.append((when["done"], False, f"{their} data was removed" if for_person else "Carried out", []))
        elif not ended:
            rows.append((when["carry_by"], True, "INTEVIA aims to remove your data" if for_person else "Carry it out", []))
    elif not ended:
        if not for_person:
            rows.append((when["decide_by"], True, "Decide", []))
        last = when["last_day"]
        rows.append((last, True, "INTEVIA must answer", []))
    for row in steps:
        if row.step == Step.WITHDRAWN:
            rows.append((row.at, False, f"{they} withdrew the request", []))
        elif row.step == Step.NOT_THEM:
            rows.append((row.at, False, "INTEVIA closed the request" if for_person else "Closed: not the person", []))
    # Whatever has closed because of this request is on both paths as soon as it has, whatever else has happened.
    closed = models.RemovalClosed.objects.filter(request=request).order_by("at").first()
    if closed is not None:
        rows.append((closed.at, False, "What was waiting has closed", closed_with(request)))
    # Each post whose words the Privacy Coordinator opened is on the request's own path (direction 197, box 3).
    for opened in models.RemovalPostOpened.objects.filter(request=request):
        rows.append((opened.at, False, "The Privacy Coordinator read the words of one of your posts" if for_person
                     else "You read the words of one of their posts", []))
    for opened in models.RemovalReasonsOpened.objects.filter(request=request):
        rows.append((opened.at, False, "The Privacy Coordinator read the reasons recorded with a Board's decision" if for_person
                     else "You read the reasons recorded with a Board's decision", []))
    order = sorted(enumerate(rows), key=lambda pair: (_as_day(pair[1][0]), pair[0]), reverse=True)
    return [{"day": _as_day(day), "ahead": ahead, "strong": strong, "sentences": sentences}
            for _, (day, ahead, strong, sentences) in order]


def _as_day(value):
    """Give back the date of a moment, in the moment's own time zone. A date is given back as it is."""
    return value.date() if hasattr(value, "date") else value


STAYS_BY_RULE = ["Some records stay, such as what you did as a trustee.", "The Privacy Coordinator will tell you which."]
#: Said once, in place of every sentence about a place that INTEVIA could not read just now (return 338, O6).
STAYS_UNREAD = ["INTEVIA could not read just now which records stay.", "The Privacy Coordinator will tell you."]


def was_trustee(person):
    """Whether this person holds or has held a seat on a Board, or None where that cannot be read just now. The sentences
    about a trustee are said to a trustee and to nobody else (C1-2203): None is no fact, and STAYS_UNREAD is said (O6)."""
    try:
        with transaction.atomic():
            return bool(boards(person))
    except Exception:
        return None


def must_leave(person):
    """Give back the lines on leaving first: one where the person is still in an organisation in any of the four
    standings, none where they are not. Where that cannot be read, two lines say so."""
    try:
        with transaction.atomic():
            return [MUST_LEAVE] if any(row["active"] for row in memberships(person)) else []
    except Exception:
        return ["INTEVIA could not check whether you still belong to an organisation.",
                "If you do, you must leave it before your data can be removed."]


def for_the_person(request, now=None):
    """The lines the person reads on their own request."""
    steps = _steps(request)
    found, when = state(request, now, steps), dates(request, steps)
    from core.removal_decision import COMPLAINTS_ADDRESS
    kept, reason = refusal(request) if found == REFUSED else ("", "")
    words = {"until": support._day(when["think_until"]), "last_day": support._day(when["last_day"]),
             "carry_by": support._day(when["carry_by"]), "done": support._day(when["done"]), "kept": kept, "reason": reason,
             "complain": f"You can complain to INTEVIA itself. Write to {COMPLAINTS_ADDRESS}." if COMPLAINTS_ADDRESS else ""}
    lines = [line for line in (line.format(**words) for line in FOR_THE_PERSON[found]) if line]
    if found == GRANTED:
        lines[2:2] = must_leave(request.sender)
    if found in (THINKING, WITH_COORDINATOR) and support.nobody_yet(models.SupportRequest.Kind.REMOVAL):
        # No page says that a request is with somebody, or is acted on, while the office is empty (direction 221).
        lines = [*support.NOBODY_PRIVACY, *(line for line in lines if line not in (
            "Your request is in.", "INTEVIA decides nothing before then, unless you give those days up.", "Your request is with the INTEVIA Privacy Coordinator."))]
    if found in (GRANTED, CARRIED_OUT) and (kept_boards_shown(request) if found == GRANTED else models.KeptName.objects.filter(
            request=request).exists()):
        # A past trustee's record stays by rule, with no decision each time (WX1): the person is told so (WS6).
        lines += STAYS_BY_RULE
    return lines


def kept_boards(request):
    """Each Board that keeps this person's name by rule (WX1): every Board they sat on, less any where the Privacy
    Coordinator has decided that showing the name puts them in danger."""
    off = set(models.RemovalGround.objects.filter(request=request, ground=Ground.NAME_OFF_DANGER)
              .values_list("living_organism_id", flat=True))
    return [row["organisation"] for row in boards(request.sender) if row["organisation"].pk not in off]


def kept_boards_shown(request):
    """The same, for a page, or None where they cannot be read: then none is named, and the page says STAYS_UNREAD (return
    338, O6). None is not "none": the lines that say "without your name" depend on it."""
    try:
        with transaction.atomic():
            return kept_boards(request)
    except Exception:
        return None


def _own(identity, request):
    """Refuse anybody but the person who sent the request. It gives back nothing."""
    if request.sender_id is None or identity is None or request.sender_id != identity.pk:
        raise Refused("This request is not yours. Nothing was changed.")


def _office(identity, held):
    """Refuse anybody who does not hold INTEVIA's office of Privacy Coordinator now. It gives back nothing."""
    from core import privacy_office
    privacy_office.lock_root()
    if not support.is_privacy_coordinator(identity):
        raise Refused("Only the INTEVIA Privacy Coordinator can do this. Nothing was changed.")
    if held.sender_id == identity.pk:
        raise Refused(privacy_office.OWN_REQUEST)


def _add(request, step, by, at, **more):
    """Write one step of the request and give it back. It checks nothing: the caller has."""
    return models.RemovalStep.objects.create(request=request, step=step, at=at, by=by, **more)


def _close(held, at):
    """Close the request at this moment, and end every spell of work still open on it. It writes no step and
    tells nobody."""
    models.SupportRequest.objects.filter(pk=held.pk).update(
        status=models.SupportRequest.Status.CLOSED, closed_at=at, modified_at=at)
    models.SupportSpell.objects.filter(request=held, ended_at__isnull=True).update(ended_at=at)


def waive(identity, request, *, password):
    """The person gives up the days to think again, with their password (TR2). The request goes on at once."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _own(identity, held)
        if state(held, at) != THINKING:
            raise Refused("There are no days to think again left on this request. Nothing was changed.")
        if not check_password(password or "", identity.credential.password):
            raise Refused("That is not your password. Nothing was changed.")
        _add(held, Step.WAIVED, identity, at)


def withdraw(identity, request):
    """The person withdraws, at any time before it is carried out. Nothing was removed."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _own(identity, held)
        if state(held, at) in ENDED:
            raise Refused(f"This request is already {NAMES[state(held, at)].lower()}. Nothing was changed.")
        _add(held, Step.WITHDRAWN, identity, at)
        models.RemovalGround.objects.filter(request=held).delete()
        _close(held, at)


def not_them(identity, request):
    """The Privacy Coordinator closes a request that the person did not make. What was written on it stays with it."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) in ENDED or state(held, at) in DECISIONS:
            raise Refused("This request has already been decided or closed. Nothing was changed.")
        _add(held, Step.NOT_THEM, identity, at)
        _close(held, at)


# No organisation is asked whether it must keep a past trustee's name (ruling WX1, 24 December 2026): every Board the
# person sat on keeps their name, offices, dates and votes by rule. The steps of asking and answering came out here.
# The two step names stay in the model's list, unused, so that no table changes.


def decide(identity, request, outcome, grounds=(), *, kept=""):
    """The Privacy Coordinator grants, or refuses. A refusal says what INTEVIA must keep, ``kept``, in one sentence, and why, by
    one of the three reasons in ``WHY``. Without both nothing is written. A request that is granted takes neither.

    ``grounds`` is a list of (ground, organisation or None, sentence). A sentence is taken for "another reason"
    alone, and is held on the ground's own row and on no record.

    A past trustee's record is kept by rule and takes no ground (WX1). The one decision about it is the other way:
    ``NAME_OFF_DANGER`` with the organisation takes the person's name off that Board's record, where showing it
    puts them in danger. It is not a thing kept, so a request that is granted may carry it.
    """
    if outcome not in DECISIONS:
        raise Refused("Choose granted or refused. Nothing was changed.")
    grounds = list(grounds)
    if any(ground == Ground.PAST_TRUSTEE for ground, _, _ in grounds):
        raise Refused("A past trustee's record stays by rule and needs no ground. Nothing was changed.")
    kept, why = " ".join((kept or "").split()), [row for row in grounds if row[0] != Ground.NAME_OFF_DANGER]
    if outcome == GRANTED and (kept or why):
        raise Refused("A request that is granted keeps nothing by your decision. Leave out what is kept and why, or refuse it. "
                      "Nothing was changed.")
    if outcome == REFUSED and not (kept and len(why) == 1):
        raise Refused("A refusal says what INTEVIA must keep, in one sentence, and why. Nothing was changed.")
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) != WITH_COORDINATOR:
            raise Refused("This request is not with the Privacy Coordinator now. Nothing was changed.")
        sat = {row["organisation"].pk for row in boards(held.sender)}
        for ground, organisation, sentence in grounds:
            if ground not in Ground.values:
                raise Refused("Choose a ground from the list. Nothing was changed.")
            if ground == Ground.NAME_OFF_DANGER and (organisation is None or organisation.pk not in sat):
                raise Refused("Name the organisation on whose Board they sat. Nothing was changed.")
            sentence = " ".join((sentence or "").split()) if ground == Ground.OTHER else ""
            if ground == Ground.OTHER and not sentence:
                raise Refused("Another reason needs one sentence. Nothing was changed.")
            models.RemovalGround.objects.create(request=held, ground=ground, living_organism=organisation,
                                                kept="" if ground == Ground.NAME_OFF_DANGER else kept[:300],
                                                sentence=sentence[:300], at=at)
        _add(held, Step(outcome), identity, at)
        if outcome == REFUSED:
            _close(held, at)
            from core.home_notices import tell
            tell("removal", held.pk)
        # The email says that INTEVIA has decided, and neither what nor why. Its link opens after the account is closed too.
        from core import removal_decision
        link = removal_decision.give(held, at)
        support._tell(held.sender, removal_decision.SUBJECT,
                      ["INTEVIA has decided your request to have your personal data removed.", f"The number of your request is {held.number}.",
                       *removal_decision.email_lines(link, removed=False), "Read the decision here:"],
                      removal_decision.path(held))


# The posts the Privacy Coordinator is asked to judge (direction 197, box 3). He sees where and when each post was
# written. He sees a post's words only after he opens that post, and each opening is a row and a line on the path.

#: The post that opened a Topic whose question was put to an organisation or a Circle. Its words are what was asked and
#: decided. They belong to that body's record, and no removal takes them away (finding 303). ``p`` is the post.
ASKED_OF_A_BODY = """(p.post_number=1 AND EXISTS(SELECT FROM public.core_cqact asked
                       WHERE asked.thread_uuid=p.thread_uuid AND asked.operation='INITIATE'))"""


def posts(person):
    """Each post the person wrote: which organisation, when, and whether its words can go. No word of any post."""
    return _rows("""
        SELECT p.post_uuid, a.received_at AS at, b.organism_id AS organisation, p.post_number,
               """ + ASKED_OF_A_BODY + """ AS put_forward, """ + ASKED_OF_A_BODY + """ OR EXISTS(SELECT FROM public.core_discpostversion v JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
                       WHERE v.post_uuid=p.post_uuid AND d.fingerprint_key IS NULL AND d.markdown<>'') AS permanent,
               NOT EXISTS(SELECT FROM public.core_discpostversion v JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
                       WHERE v.post_uuid=p.post_uuid AND d.markdown<>'') AS already_gone
          FROM public.core_discpost p JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
          JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
         WHERE p.author_id=%s AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=b.organism_id) ORDER BY a.received_at DESC, p.post_uuid""", [person.pk])


def open_post(identity, request, post_uuid):
    """The Privacy Coordinator opens one post of the person's to read its words. The opening is recorded first."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) in ENDED:
            raise Refused("This request has ended. No post was opened.")
        if str(post_uuid) not in {str(row["post_uuid"]) for row in posts(held.sender)}:
            raise Refused("That is not a post of this person's. No post was opened.")
        models.RemovalPostOpened.objects.get_or_create(request=held, post_uuid=post_uuid, defaults={"at": at, "by": identity})


def post_words(request):
    """The newest words of each post opened on this request, by post. Of no other post."""
    from src.intevia.services.person_names import seat_vote_words_sql
    opened = [str(row.post_uuid) for row in models.RemovalPostOpened.objects.filter(request=request)]
    if not opened:
        return {}
    return {str(row["post_uuid"]): row["markdown"] for row in _rows("""
        SELECT DISTINCT ON (v.post_uuid) v.post_uuid, CASE WHEN p.post_number=1 THEN """ + seat_vote_words_sql("p.thread_uuid", "d.markdown") + """
                                                          ELSE d.markdown END AS markdown
          FROM public.core_discpostversion v JOIN public.core_discpost p ON p.post_uuid=v.post_uuid JOIN public.core_discbody d ON d.version_uuid=v.version_uuid
         JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
          JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
         WHERE v.post_uuid::text = ANY(%s) AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=b.organism_id)
         ORDER BY v.post_uuid, v.version_number DESC""", [opened])}


def tick_posts(identity, request, ticked, *, shown):
    """The Privacy Coordinator ticks, among the posts he opened, those whose words go in the press.

    ``shown`` names the posts his page showed with a box. No other post's tick is touched: his list has pages, and
    saving one page says nothing of the others."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) in ENDED:
            raise Refused("This request has ended. Nothing was changed.")
        wanted, on_page = {str(value) for value in ticked}, {str(value) for value in shown}
        for row in models.RemovalPostOpened.objects.filter(request=held):
            if str(row.post_uuid) in on_page and row.words_go != (str(row.post_uuid) in wanted):
                row.words_go = not row.words_go
                row.save(update_fields=["words_go"])


# The reasons recorded with a Board's decision (direction 592, capture ALN). They name nobody by rule, and one trustee writes
# them for the Board, so the person they may identify is often not their writer. The Privacy Coordinator sees every version
# recorded in the person's organisations while they were a member, opens those he is asked to judge, and ticks.

def reasons(person):
    """Each version of a Board's reasons recorded while the person was a member there: which organisation, when, and
    whether its words have gone already. No word of any."""
    return _rows("""
        SELECT r.id, r.recorded_at AS at, r.organism_id AS organisation, r.version,
               EXISTS(SELECT FROM public.core_removedtext gone WHERE gone.kind='VOICE' AND gone.version_uuid=r.id) AS already_gone
          FROM public.core_decisionreasons r JOIN public.core_organismmembership m ON m.living_organism_id=r.organism_id
         WHERE m.identity_id=%s AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=r.organism_id)
           AND r.recorded_at >= (SELECT min(t.effective_at) FROM public.core_organismmembershiptransition t WHERE t.membership_id=m.id)
           AND (m.state IN ('ACTIVE','PROBATIONARY','RESTRICTED','SUSPENDED') OR r.recorded_at <= m.current_state_effective_at)
         ORDER BY r.recorded_at DESC, r.id""", [person.pk])


def open_reasons(identity, request, reasons_uuid):
    """The Privacy Coordinator opens one version of a Board's reasons to read its words. The opening is recorded first."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) in ENDED:
            raise Refused("This request has ended. Nothing was opened.")
        if str(reasons_uuid) not in {str(row["id"]) for row in reasons(held.sender)}:
            raise Refused("Those reasons were not recorded while this person was a member. Nothing was opened.")
        models.RemovalReasonsOpened.objects.get_or_create(request=held, reasons_id=reasons_uuid, defaults={"at": at, "by": identity})


def reasons_words(request):
    """The words of each version opened on this request, by version, as lines. Of no other."""
    opened = [str(row.reasons_id) for row in models.RemovalReasonsOpened.objects.filter(request=request)]
    if not opened:
        return {}
    found = {}
    for row in _rows("""SELECT l.reasons_id, l.words FROM public.core_decisionreasonsline l
                         JOIN public.core_decisionreasons r ON r.id=l.reasons_id
                         WHERE l.reasons_id::text = ANY(%s) AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=r.organism_id)
                         ORDER BY l.reasons_id, array_position(ARRAY['DECIDED','WHY','SET_ASIDE','AGAIN_IF'], l.kind::text)""", [opened]):
        found.setdefault(str(row["reasons_id"]), []).extend(line for line in row["words"].splitlines() if line.strip())
    return found


def tick_reasons(identity, request, ticked, *, shown):
    """The Privacy Coordinator ticks, among the versions he opened, those whose words go in the press. As for posts,
    saving one page changes only the versions that page showed."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        _office(identity, held)
        if state(held, at) in ENDED:
            raise Refused("This request has ended. Nothing was changed.")
        wanted, on_page = {str(value) for value in ticked}, {str(value) for value in shown}
        for row in models.RemovalReasonsOpened.objects.filter(request=held):
            if str(row.reasons_id) in on_page and row.words_go != (str(row.reasons_id) in wanted):
                row.words_go = not row.words_go
                row.save(update_fields=["words_go"])


def ticked_reasons(request):
    """The versions of a Board's reasons whose words go: those ticked. One whose words have gone already stays among them."""
    return [row["reasons_id"] for row in _rows(
        "SELECT o.reasons_id FROM public.core_removalreasonsopened o WHERE o.request_id=%s AND o.words_go ORDER BY o.reasons_id",
        [request.pk])]


def closes(person):
    """What the person is told of the applications and requests of theirs that wait now, before they ask and after."""
    from core import removal_press
    waiting = [named(application.living_organism) for application in
               removal_press.waiting_applications(person).select_related("living_organism")]
    return ["When your data is removed, every application you have made that still waits is withdrawn.",
            "Every request to join a Circle that still waits closes too, and so do your other requests to INTEVIA.",
            *([f"Waiting now: your application to join {name}." for name in waiting])]


def ticked_posts(request):
    """Give back the ids of the opened posts whose words go: those ticked, and not the words of a question that was put
    to a body, even where they were ticked first. A post whose words have gone already stays among them."""
    return [row["post_uuid"] for row in _rows("""
        SELECT o.post_uuid FROM public.core_removalpostopened o WHERE o.request_id=%s AND o.words_go AND NOT EXISTS(
               SELECT FROM public.core_discpost p WHERE p.post_uuid=o.post_uuid AND """ + ASKED_OF_A_BODY + """ AND NOT EXISTS(
                      SELECT FROM public.core_removedtext gone JOIN public.core_discpostversion v ON v.version_uuid=gone.version_uuid
                       WHERE v.post_uuid=p.post_uuid AND gone.kind='POST'))""", [request.pk])]


# The report for one person (F2). Read only. It names every place that holds their name or their own words.

def _rows(sql, params):
    """Run a query and give back its rows as dicts, by the discussion service's own reader."""
    from src.intevia.services import discussion
    return discussion._rows(sql, params)


def _count(sql, person):
    """Count the rows of ``sql``, a fixed source from this module with one place for the person's key. An error
    in the query is not caught."""
    return _rows(f"SELECT count(*) AS n FROM {sql}", [person.pk])[0]["n"]


def named(organisation, at=None):
    """An organisation's own name, as its record gives it now."""
    from src.intevia.services import _record_names
    with transaction.atomic():  # Main's reader of names reads inside a transaction, and refuses outside one.
        return _record_names.full_name_and_short_label(owner_id=organisation.pk, cut=at or support._now())[0]


def coordinators(organisation):
    """The identities that hold this organisation's office of Coordinator now, by main's reader of seats."""
    now = "public.intevia_clock_statement()"
    return {row["identity_id"] for row in _rows(f"""
        SELECT DISTINCT m.identity_id FROM public.c2_occupants(%s, {now}, {now}) o
          JOIN public.core_organismmembership m ON m.id=o.membership_id
         WHERE o.role_code='COORDINATOR' AND o.role_scope='LIVING_ORGANISM'""", [organisation.pk])}


#: The four standings that are membership, as main counts them (member_navigation, care_assistance), and the two from
#: which main lets a person leave by themselves (organism_application_authority, the departure's own rule).
MEMBER = ("ACTIVE", "PROBATIONARY", "SUSPENDED", "RESTRICTED")
CAN_LEAVE = ("ACTIVE", "PROBATIONARY")


def memberships(person):
    """Each organisation the person belongs or belonged to, whether they are in it now in any of the four standings,
    whether they can leave it by themselves, and whether they are its only Coordinator now (TT4)."""
    found = []
    for row in _rows("""
            SELECT m.id AS membership, m.living_organism_id AS organisation,
                   public.disc_member_state(m.living_organism_id, m.identity_id, public.intevia_clock_statement()) AS state
              FROM public.core_organismmembership m WHERE m.identity_id=%s
               AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=m.living_organism_id) ORDER BY m.id""", [person.pk]):
        organisation = models.LivingOrganism.objects.get(pk=row["organisation"])
        active = row["state"] in MEMBER
        found.append({"organisation": organisation, "membership": row["membership"], "active": active,
                      "standing": row["state"] if active else "", "can_leave": row["state"] in CAN_LEAVE,
                      "only_coordinator": active and coordinators(organisation) == {person.pk}})
    return found


def boards(person):
    """Each organisation on whose Board the person holds or has held a seat: where a past trustee's name may be kept."""
    return [{"organisation": models.LivingOrganism.objects.get(pk=row["organisation"])} for row in _rows("""
        SELECT DISTINCT m.living_organism_id AS organisation
          FROM public.core_circleparticipation seat JOIN public.core_circle board ON board.id=seat.circle_id
          JOIN public.core_organismmembership m ON m.id=seat.membership_id
         WHERE m.identity_id=%s AND board.kind='GOVERNANCE' AND seat.seat_id IS NOT NULL
           AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=m.living_organism_id) ORDER BY 1""", [person.pk])]


# Each place, as (key, what a person calls it, the count's source, what the press does, why, new since the design).
GOES, STAYS_UNNAMED, STAYS, TICK = "Goes", "Stays, without their name", "Stays", "Stays, unless you tick it"
#: Said of each record that a Board or an office may hold of them (ruling ADW): not everybody who has one was a trustee.
ON_A_BOARDS_RECORD = ("On the record of a Board they sat on, their name, offices and dates stay, by rule. "
                      "Anywhere else, the entry shows Former member.")
PLACES = (
    ("name", "Their name, as INTEVIA shows it", None, GOES, "Their name is removed, and it cannot be brought back.", False),
    ("account", "Their username, email address and password", None, GOES,
     "The username is replaced, and the rest is blanked. The account is closed.", False),
    ("second_step", "Their authenticator and recovery codes", "public.core_secondstep s WHERE s.identity_id=%s", GOES,
     "Erased.", False),
    ("email", "Email waiting to be sent to them", "public.email_foundation_outbox o WHERE o.recipient_id=%s", GOES,
     "Deleted. Their address record is blanked.", False),
    ("notes", "Their Study Notes", "public.core_studynote n WHERE n.owner_id=%s", GOES, "Removed by their own acts.", False),
    ("reading", "Their Reading List", "public.core_readinglistentry r WHERE r.owner_id=%s", GOES,
     "Removed by their own acts.", False),
    ("thoughts", "Thoughts they wrote for a Chair while voting", "public.core_ballotthought t WHERE t.writer_id=%s", GOES,
     "Deleted.", False),
    ("reasons", "Reasons they wrote for a Board's decision", "public.core_decisionreasons r WHERE r.writer_id=%s", STAYS_UNNAMED,
     "The Board's words stay, and the page says only which office wrote them.", False),
    ("lookagain", "Sentences they wrote when a decision was looked at again",
     "public.core_decisionlookagain k WHERE k.answered_by_id=%s AND k.why<>''", STAYS_UNNAMED,
     "The sentence stays on the decision's page, without their name.", True),
    ("posts", "Posts they wrote", "public.core_discpost p WHERE p.author_id=%s", TICK,
     "The words stay and show Former member. Tick a post that still identifies them, and its words go. "
     "Words that were put forward for a vote always stay.", False),
    ("topics", "Topics they started", """public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
        WHERE a.actor_id=%s""", TICK,
     "The title of a newer Topic can go with its post, unless its question was put forward for a vote. "
     "An older title is in the permanent record and stays.", True),
    ("votes", "Votes and answers they gave", "public.core_cqact a WHERE a.actor_id=%s", STAYS_UNNAMED,
     "A result holds their reference and shows Former member. On a Board they sat on, their votes stay on that "
     "Board's record, by rule.", False),
    ("announcements", "Announcements they published for INTEVIA",
     "public.core_announcementversion v WHERE v.publisher_id=%s", STAYS_UNNAMED,
     "The Circle keeps the published words without your name.", False),
    ("documents", "Library documents they published", """public.core_librarydocument d
        JOIN public.core_libraryresource r ON r.id=d.resource_id WHERE r.created_by_id=%s""", STAYS,
     "Your name as the author of a document you published stays on it until our lawyer says otherwise.", False),
    ("applications", "Answers on their applications to join", "public.core_application a WHERE a.applicant_id=%s",
     STAYS_UNNAMED, "The answer's words stay with the organisation that asked. Not yet decided whether they should.", False),
    ("joins", "Messages they sent when asking to join a Circle",
     "public.core_circlejoinrequest j WHERE j.enterer_identity_id=%s", STAYS_UNNAMED,
     "The message's words stay. Not yet decided whether they should.", False),
    ("support", "What they wrote to INTEVIA Support", """public.core_supportmessage s JOIN public.core_supportrequest r ON r.id=s.request_id
        WHERE s.author_id=%s AND r.sender_id=s.author_id""", GOES,
     "Their words and the subjects of their requests are emptied. Each request stays, with its number, its dates "
     "and Support's replies.", True),
    ("replies", "What they wrote for INTEVIA on other people's requests", """public.core_supportmessage s
        JOIN public.core_supportrequest r ON r.id=s.request_id
        WHERE s.author_id=%s AND r.sender_id IS DISTINCT FROM s.author_id""", STAYS_UNNAMED,
     "It stays with the person who asked, and shows Former member.", True),
    ("projects", "Service Projects they led or worked on", """public.core_serviceproject s WHERE %s IN
        (SELECT s.leader_id UNION SELECT s.created_by_id UNION SELECT s.completed_by_id UNION SELECT s.stopped_by_id
         UNION SELECT w.given_by_id FROM public.core_servicework w WHERE w.project_id=s.id
         UNION SELECT t.by_id FROM public.core_serviceworkstep t WHERE t.project_id=s.id
         UNION SELECT t.to_id FROM public.core_serviceworkstep t WHERE t.project_id=s.id
         UNION SELECT q.found_by_id FROM public.core_serviceworkquestion q JOIN public.core_serviceworklaw l ON l.id=q.law_id WHERE l.project_id=s.id
         UNION SELECT q.answered_by_id FROM public.core_serviceworkquestion q JOIN public.core_serviceworklaw l ON l.id=q.law_id WHERE l.project_id=s.id)""", STAYS_UNNAMED,
     "The project stays with its Circle and shows Former member.", True),
    ("activities", "Service Project activities they held", """public.core_serviceprojectactivity a WHERE %s IN
        (a.holder_id, a.completed_by_id, a.given_by_id)""", STAYS_UNNAMED, "Their answers stay with the Circle and show Former member.", True),
    ("holder", "Records that they held an office before INTEVIA", "public.core_officeholderrecord h WHERE h.holder_id=%s",
     STAYS, ON_A_BOARDS_RECORD, True),
    ("seats", "Board seats offered to them or recorded for them", """public.core_boardseatoffer o
        JOIN public.core_organismmembership m ON m.id=o.membership_id WHERE m.identity_id=%s""", STAYS,
     ON_A_BOARDS_RECORD, True),
    ("constitution", "Constitution files they added", "public.core_constitutionfile f WHERE f.added_by_id=%s", STAYS_UNNAMED,
     "The file is the organisation's. Its name was typed by them and stays.", True),
    ("objective_settings", "Changes to the requirement for new projects", """public.core_objectiverequirement r WHERE r.actor_id=%s""", STAYS_UNNAMED,
     "The decision stays without their name.", True),
    ("rules", "Voting rules they checked or said", """(SELECT checked_by_id AS person FROM public.core_votingrulecheck
        UNION ALL SELECT said.person FROM public.core_votingrulechoice c
        CROSS JOIN LATERAL (SELECT c.whose_by_id UNION SELECT c.rounding_by_id) said(person)
        UNION ALL SELECT speaker_id FROM public.core_earlierclauseanswer) r WHERE r.person=%s""", STAYS_UNNAMED,
     "The rule is the organisation's. Who checked it shows Former member.", True),
    ("laws", "Laws they entered in INTEVIA", "public.core_lawparticulars l WHERE l.entered_by_id=%s", STAYS_UNNAMED,
     "The law is the organisation's. Who entered it shows Former member.", True),
    ("genesis", "INTEVIA's own founding record", "public.core_rootgenesis g WHERE %s IN (g.founder_id, g.nominee_id)", STAYS,
     "It names the founder and his nominee, and nobody else.", False),
)


#: The sources for the person's own page alone (direction 351), each narrower than the report's place beside it. A title
#: goes only where it has a key and the post that opened its Topic is ticked: every other one stays (_texts, in the press).
PAGE_PLACES = (
    # Votes given, and apart from them whatever else was done in a vote: starting one, or changing how votes work.
    ("votes", "public.core_cqact a WHERE a.actor_id=%s AND a.operation='ANSWER'"),
    ("motions", "public.core_cqact a WHERE a.actor_id=%s AND a.operation<>'ANSWER'"),
    # An office that was proposed and never held. Of an office that was held, the line about offices speaks.
    ("proposed", """public.core_officeappointmentconsent c JOIN public.core_organismmembership m ON m.id=c.nominee_membership_id
        WHERE m.identity_id=%s AND NOT EXISTS (SELECT 1 FROM public.core_contextualroleassignmentstateevent was
             WHERE was.assignment_id=c.assignment_id AND was.resulting_state IN ('ACTIVE','PROBATIONARY','SUSPENDED'))"""),
    # Nominated for an office by somebody else, whether they answered or not (direction 388). Not where a Board keeps their
    # name: in that Board's own vote the nomination stays with the name.
    ("nominated", """public.core_cqact n JOIN public.core_organismmembership m ON m.id=(n.facts->>'member')::bigint
        JOIN public.core_discboard held ON held.board_uuid=n.board_uuid LEFT JOIN public.core_circle place ON place.id=held.circle_id
        WHERE m.identity_id=%s AND n.operation='ELECT_NOMINATE' AND n.actor_id<>m.identity_id
          AND EXISTS (SELECT 1 FROM public.core_cqact call JOIN public.core_organismroledefinition office
                        ON office.living_organism_id=call.organism_id AND office.code=call.request->'attachment'->'spec'->>'place'
                       WHERE call.thread_uuid=n.thread_uuid AND call.operation='INITIATE')
          AND (place.kind IS DISTINCT FROM 'GOVERNANCE' OR {no_name_kept})"""),
    ("successor", "public.core_rootsuccessornomination n WHERE n.nominee_id=%s"),
    ("teaching_offers", "public.core_courseteachinginterest t WHERE t.actor_id=%s"),
    # The first post of a Topic whose question was put to a body: no removal takes its words (rulings ADU and ADV).
    ("put_to_a_vote", """public.core_discpost p WHERE p.author_id=%s AND """ + ASKED_OF_A_BODY + """
        AND NOT EXISTS (SELECT 1 FROM public.core_removedtext gone JOIN public.core_discpostversion v ON v.version_uuid=gone.version_uuid
                         WHERE v.post_uuid=p.post_uuid AND gone.kind='POST')"""),
    ("titles", """public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
        WHERE a.actor_id=%s
          AND NOT EXISTS (SELECT 1 FROM public.core_removedtext gone WHERE gone.kind='TITLE' AND gone.thread_uuid=t.thread_uuid)
          AND NOT (t.title_key IS NOT NULL AND EXISTS (
              SELECT 1 FROM public.core_removalpostopened ticked JOIN public.core_discpost p ON p.post_uuid=ticked.post_uuid
               WHERE ticked.request_id={request} AND ticked.words_go AND p.thread_uuid=t.thread_uuid AND p.post_number=1
                 AND NOT """ + ASKED_OF_A_BODY + """))"""),
    ("requests", "public.core_supportrequest s WHERE s.sender_id=%s AND s.id<>{request}"),
    ("offers", """public.core_boardseatoffer o JOIN public.core_organismmembership m ON m.id=o.membership_id
        WHERE m.identity_id=%s AND NOT EXISTS (
            SELECT 1 FROM public.core_circleparticipation seat JOIN public.core_circle board ON board.id=seat.circle_id
             WHERE seat.membership_id=o.membership_id AND seat.seat_id=o.seat_id AND board.kind='GOVERNANCE'
               AND seat.received_at>=o.offered_at)"""),
    ("member", """public.core_organismmembership m WHERE m.identity_id=%s AND EXISTS (
        SELECT 1 FROM public.core_organismmembershiptransition was
         WHERE was.membership_id=m.id AND was.resulting_state IN ('ACTIVE','PROBATIONARY','SUSPENDED','RESTRICTED'))"""),
    ("courses", """(SELECT learner_id FROM public.core_courseenrolment UNION ALL
                     SELECT learner_id FROM public.core_publiccoursetaking) e WHERE e.learner_id=%s"""),
    ("circles", """public.core_circleparticipation seat JOIN public.core_circle place ON place.id=seat.circle_id
        JOIN public.core_organismmembership m ON m.id=seat.membership_id WHERE m.identity_id=%s AND place.kind<>'GOVERNANCE'"""),
    # Not where a Board keeps their name: their page says of that Board that it keeps their offices, with the name.
    ("offices", """public.core_contextualroleassignment a JOIN public.core_organismmembership m ON m.id=a.membership_id
        WHERE m.identity_id=%s
          AND EXISTS (SELECT 1 FROM public.core_contextualroleassignmentstateevent was
                       WHERE was.assignment_id=a.id AND was.resulting_state IN ('ACTIVE','PROBATIONARY','SUSPENDED'))
          AND {no_name_kept}"""),
    # Appointment or nomination records a role, even if no class has taken place.
    ("taught", """public.core_identity i WHERE i.id=%s AND (
        EXISTS (SELECT 1 FROM public.core_deliveryeducator e WHERE e.educator_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_courseversiondetail d WHERE d.educator_id=i.id))"""),
    ("wrote_course", "public.core_identity i WHERE i.id=%s AND {wrote_one}"),
    # Not a document of the organisation's own that they only entered: the line about laws speaks of that.
    ("wrote", """public.core_libauthorclaim w JOIN public.core_libpolicyversion v ON v.version_id=w.version_id
        WHERE w.author_id=%s AND v.origin='AUTHORED'"""),
    ("suggested", """public.core_identity i WHERE i.id=%s AND (
        EXISTS (SELECT 1 FROM public.core_heldpolicyproposal h WHERE h.author_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_c500alternative a WHERE a.proposer=i.id AND a.changed_words IS NOT NULL))"""),
    # A meeting's record stays. The direct identity links are counted even after the person's name goes.
    ("circle_events", """public.core_identity i WHERE i.id=%s AND (
        EXISTS (SELECT FROM public.core_circleevent WHERE made_by_id=i.id OR host_id=i.id)
        OR EXISTS (SELECT FROM public.core_eventguest WHERE inviter_id=i.id)
        OR EXISTS (SELECT FROM public.core_circleeventchange WHERE by_id=i.id))"""),
    ("meetings", """public.core_identity i WHERE i.id=%s AND (
        EXISTS (SELECT 1 FROM public.core_boardmeeting b WHERE b.called_by_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_boardmeetinghere h WHERE i.id IN (h.identity_id, h.confirmed_by_id, h.left_by_id))
        OR EXISTS (SELECT 1 FROM public.core_boardmeetingclose c WHERE c.closed_by_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingagreement a WHERE a.trustee_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetinganswer a WHERE a.trustee_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingdeparture d WHERE d.actor_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingmotion m WHERE m.leader_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingnomination n WHERE i.id IN (n.proposer_id, n.nominee_id))
        OR EXISTS (SELECT 1 FROM public.core_meetingrule r WHERE r.coordinator_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingagendaitem b WHERE b.changed_by_id=i.id)
        OR EXISTS (SELECT 1 FROM public.core_meetingagendarequest r WHERE i.id IN (r.requester_id, r.answered_by_id)))"""),
    # The words themselves, apart from the record of who did what (row C1-2748). A request of their own goes, and is not here.
    ("meeting_words", """public.core_meetingagendaitem b WHERE b.changed_by_id=%s AND b.kind<>'DECLARATIONS'
        AND (b.title<>'' OR b.words<>'' OR b.account<>'')"""),
    ("chosen", """public.core_boardvotesubject s JOIN public.core_organismmembership m ON m.id=s.membership_id
        WHERE m.identity_id=%s AND s.act='fill' AND {no_name_kept}"""),
)
#: They began a Course, entered a version of one, or are named as an author of a session.
WROTE_ONE = """(EXISTS (SELECT 1 FROM public.core_course c WHERE c.created_by_id=i.id)
                OR EXISTS (SELECT 1 FROM public.core_courseversion v WHERE v.actor_id=i.id)
                OR EXISTS (SELECT 1 FROM public.core_sessioncredit c WHERE c.person_id=i.id))"""
#: No Board of that organisation keeps their name: they never sat on it, or showing the name puts them in danger.
NO_NAME_KEPT = """(NOT EXISTS (SELECT 1 FROM public.core_circleparticipation seat JOIN public.core_circle board ON board.id=seat.circle_id
                            WHERE seat.membership_id=m.id AND board.kind='GOVERNANCE' AND seat.seat_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM public.core_removalground off WHERE off.request_id={request} AND off.ground='NAME_OFF_DANGER'
                           AND off.living_organism_id=m.living_organism_id))"""


def held(person, keys):
    """How many of each of these places hold something of this person's: a number, or None where it could not be read."""
    found = {}
    for key, _, source, *_ in PLACES:
        if key in keys:
            try:
                with transaction.atomic():
                    found[key] = _count(source, person)
            except Exception:
                found[key] = None
    return found


def held_for_page(person, request=None):
    """How many of each of PAGE_PLACES hold something of this person's: a number, or None where it could not be
    read. Without ``request`` every request of theirs is counted, and no title counts as ticked."""
    # As held(), for PAGE_PLACES. The removal they read about has its own line, and its ticks say which titles go.
    found, this = {}, str(int(request.pk)) if request is not None else "0"
    for key, source in PAGE_PLACES:
        try:
            with transaction.atomic():
                found[key] = _count(source.replace("{wrote_one}", WROTE_ONE).replace("{no_name_kept}", NO_NAME_KEPT).replace("{request}", this), person)
        except Exception:
            found[key] = None
    return found


def report(person):
    """Everything INTEVIA holds on one person, and what the press will do with each. Read only."""
    places = []
    for key, label, source, action, why, new in PLACES:
        try:
            count = _count(source, person) if source else None
        except Exception as unread:  # A table that is not on this database is shown as unread, never as none.
            count = "not read: " + type(unread).__name__
        places.append({"key": key, "label": label, "count": count, "action": action, "why": why, "new": new})
    in_ = memberships(person)
    return {"person": person, "memberships": in_, "boards": boards(person),
            "only_coordinator": [row["organisation"] for row in in_ if row["only_coordinator"]],
            "places": places,
            "cannot_promise": "We cannot promise that every trace is gone.", "best_effort": BEST_EFFORT}


def printed(found):
    """The report as plain lines, for the command and for a page."""
    lines = ["Memberships:"] + [
        f"  {named(row['organisation'])}: {'a member now' if row['active'] else 'left'}"
        + (". THE ONLY COORDINATOR" if row["only_coordinator"] else "") for row in found["memberships"]] or []
    lines += ["A trustee, now or before, of (each Board keeps their name, offices, dates and votes, by rule):"] + [
        f"  {named(row['organisation'])}" for row in found["boards"]]
    if found["boards"]:
        lines.append("  A name comes off a Board's record on one ground alone: showing it puts the person in danger.")
    for wanted in (GOES, TICK, STAYS_UNNAMED, STAYS):
        lines.append(wanted + ":")
        lines += [f"  {row['label']}" + ("" if row["count"] is None else f" ({row['count']})")
                  + f". {row['why']}" + (" [new since the design]" if row["new"] else "")
                  for row in found["places"] if row["action"] == wanted]
    return lines + [found["cannot_promise"], found["best_effort"]]
