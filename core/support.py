"""Support: a person asks INTEVIA for help, and reads the reply (unit 22, box S1; direction 157).

A request is an ordinary application record. Nothing here is guarded and nothing here is a governed act
(his direction of 21 November 2026). At Beta's opening every request goes to INTEVIA Support (addendum 160),
which holds all three tiers: 1 to discuss and settle, 2 an expert, 3 a development fix. A request that goes
first to a person's own Coordinators is built after launch. That step is not a tier: the record keeps its
place ready (`place`, `circle`), so it is added later without changing a request already made.

A person reaches their own requests by one rule alone: the request is theirs. Asking makes nobody a member
of INTEVIA's own organisation, and no page here shows any of it.

Never put in a request by INTEVIA itself: words of a constitution, a password or a code, or a person's name.
The sender's own name is with a request because they sent it; the form says Support will see it.
"""
from datetime import datetime, timedelta
from uuid import UUID

from django.db import IntegrityError, transaction

from core import models

Kind, Status, Tier, Place = (models.SupportRequest.Kind, models.SupportRequest.Status, models.SupportRequest.Tier,
                             models.SupportRequest.Place)
ABOUT_LENGTH, WORDS_LENGTH = 120, 4000
#: The three kinds a person chooses between. INTEVIA alone files a fault.
ASKED = (Kind.PROBLEM, Kind.QUESTION, Kind.SUGGESTION)
#: Where a person can come from. A page passes the key, never its own words, so nothing a link says is shown.
PLACES = {"voting": "Turn on voting", "you": "", "reading": "your Reading List", "notes": "your Study Notes",
          "education": "Education", "courses": "your Courses", "settings": "your organisation's settings",
          "vote": "a vote whose result could not be recorded", "vote_confirm": "a vote whose result could not be confirmed",
          "constitution": "adding your constitution",
          "announcement": "an announcement from INTEVIA"}
#: What the person reads for each state. "Not taken" is Support's own word for its list.
STANDS = {Status.NOT_TAKEN: "Waiting for INTEVIA Support", Status.TAKEN: "Being looked at", Status.CLOSED: "Closed",
          Status.KEPT: "Kept as a requirement for a later version"}
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # No 0, 1, I, L, O or U, so a number can be read aloud.


class Refused(Exception):
    """An act that cannot be done, with the sentence to show the person."""


def _now():
    """Give back the time by the INTEVIA Clock."""
    from src.intevia.services.clock import database_now
    return database_now()


def number_for(request_uuid):
    """The request's own short number, such as 7F3K-92QD, made from its identity so that a form sent twice gives one."""
    value, letters = UUID(str(request_uuid)).int, []
    for _ in range(8):
        value, at = divmod(value, len(_ALPHABET))
        letters.append(_ALPHABET[at])
    return "".join(letters[:4]) + "-" + "".join(letters[4:])


def short_name(name):
    """A first name and a last initial, as a person is shown who replied (ruling WN5): "Devi Rao" reads "Devi R."."""
    from src.intevia.services.person_names import FORMER_MEMBER
    parts = (name or "").split()
    if len(parts) < 2 or name == FORMER_MEMBER:  # Said whole: it is nobody's name.
        return name or ""
    return f"{parts[0]} {parts[-1][0].upper()}."


def organisations(identity):
    """The organisations this person belongs to now, as (LivingOrganism, name) pairs, by name."""
    from src.intevia.services import _record_names
    from src.intevia.services.organism_membership_service import OrganismMembershipReader
    with transaction.atomic():
        from core.demonstration import private_ids
        owners = list(models.LivingOrganism.objects.exclude(pk__in=private_ids()).filter(
            organism_id__in=[row.organism_id for row in OrganismMembershipReader().list_own_memberships(identity)]))
        at = _now()
        named = [(owner, _record_names.full_name_and_short_label(owner_id=owner.pk, cut=at)[0]) for owner in owners]
    return sorted(named, key=lambda pair: pair[1].casefold())


@transaction.atomic
def ask(identity, *, key, kind, about, words, organisation=None, came_from="", about_record=""):
    """File a person's request to INTEVIA Support. `key` is the form's own, so a form sent twice makes one request."""
    about, words = " ".join((about or "").split()), (words or "").strip()
    if kind not in ASKED or not about or not words or len(about) > ABOUT_LENGTH or len(words) > WORDS_LENGTH:
        raise Refused("This could not be sent as it is. Nothing was sent.")
    if organisation is not None and organisation.pk not in {owner.pk for owner, _ in organisations(identity)}:
        raise Refused("You are not a member of that organisation. Nothing was sent.")
    already = models.SupportRequest.objects.filter(request_uuid=key).first()
    if already is not None:
        if already.sender_id != identity.pk:
            raise Refused("This could not be sent. Nothing was sent.")
        return already
    at = _now()
    try:
        with transaction.atomic():
            made = models.SupportRequest.objects.create(
                request_uuid=key, number=number_for(key), kind=kind, about=about, sender=identity,
                living_organism=organisation, came_from=came_from if came_from in PLACES else "", tier=Tier.ONE, place=Place.INTEVIA,
                fault=fault_for(came_from, organisation, about_record),
                about_record=(str(about_record)[:64] if came_from == "announcement" else
                              vote_reference(about_record) if came_from in ("vote", "vote_confirm") else ""),
                created_at=at, modified_at=at)
            models.SupportMessage.objects.create(message_uuid=key, request=made, author=identity, words=words,
                                                 created_at=at)
            # Its opening is the first move, so that every later time is measured from it (addendum 161).
            models.SupportMove.objects.create(request=made, from_tier="", to_tier=Tier.ONE, moved_by=identity, at=at,
                                              why="Asked by a person")
            tell_team(made)
    except IntegrityError as clash:
        raise Refused("This could not be sent just now. Nothing was sent. Please try again.") from clash
    return made


def mine(identity):
    """This person's own requests, newest first."""
    return list(models.SupportRequest.objects.filter(sender=identity).order_by("-created_at", "-pk"))


def one_of_mine(identity, request_uuid):
    """This person's own request, or None. A request that is not theirs is not there."""
    return models.SupportRequest.objects.filter(sender=identity, request_uuid=request_uuid).select_related(
        "living_organism", "taken_by").first()


@transaction.atomic
def add(identity, request, *, key, words):
    """The person adds to their own request while it is open. `key` is the form's own, so one press adds one line."""
    words = (words or "").strip()
    if not words or len(words) > WORDS_LENGTH:
        raise Refused("Write what you want to add, in up to 4,000 characters. Nothing was sent.")
    held = models.SupportRequest.objects.select_for_update().filter(pk=request.pk, sender=identity).first()
    if held is None or not can_write(held):
        raise Refused("This request is closed, so nothing can be added to it. Nothing was sent.")
    if models.SupportMessage.objects.filter(message_uuid=key).exists():
        return
    at = _now()
    models.SupportMessage.objects.create(message_uuid=key, request=held, author=identity, words=words, created_at=at)
    models.SupportRequest.objects.filter(pk=held.pk).update(modified_at=at)
    if held.status == Status.CLOSED:  # An answer to a refusal is on no list of open requests, so its reader is told.
        tell_team(held, answered=True)


def can_write(request):
    """Whether words can still be added: while the request is open, and on a refused request to remove personal data,
    where the person may answer the reason and the Privacy Coordinator may answer them."""
    return request.status in (Status.NOT_TAKEN, Status.TAKEN) or (
        request.kind == Kind.REMOVAL and request.status == Status.CLOSED
        and models.RemovalStep.objects.filter(request=request, step=models.RemovalStep.Step.REFUSED).exists())


def said(request, identity):
    """What the person may read on their request, oldest first: who, when, and the words in paragraphs."""
    from core import service_projects
    rows = list(request.messages.filter(shown_to_person=True))
    shown = service_projects.names([row.author_id for row in rows if row.from_support])
    return [{"mine": row.author_id == identity.pk and not row.from_support,
             "who": "You" if row.author_id == identity.pk and not row.from_support
             else ", ".join(part for part in (short_name(shown.get(row.author_id, "")), answers_as(request)) if part),
             "at": row.created_at, "paragraphs": [line.strip() for line in row.words.splitlines() if line.strip()]}
            for row in rows]


def answers_as(request):
    """Who answers this request, as the person reads it."""
    return "INTEVIA Privacy Coordinator" if request.kind == Kind.REMOVAL else "INTEVIA Support"


#: What a page says while nobody can answer (direction 221). Before INTEVIA's own organisation is founded there is no
#: Support Circle at all. A request sent then is kept, and is on the team's list as soon as there is a team.
NOBODY = ("Nobody is on the INTEVIA Support team yet.", "You can still send a request.",
          "It is kept, and the team will see it as soon as somebody joins.")
NOBODY_PRIVACY = ("Nobody holds the office of INTEVIA Privacy Coordinator yet.",
                  "Your request is kept, and only the person who takes that office will see it.")


def nobody_yet(kind=""):
    """Whether nobody can answer a request of this kind now: no such Circle yet, nobody in it, or an empty office."""
    from core import service_projects
    if kind == Kind.REMOVAL:
        return not privacy_coordinators()
    circle = root_circle(SUPPORT_CIRCLE)
    return circle is None or not service_projects.people(circle)


def _emailed(identity):
    """Whether an email comes with a reply, in sentences: none is promised to somebody with no confirmed address."""
    why = no_email(identity)
    if not why:
        return ["INTEVIA also sends you an email when there is one."]
    return [why, "Come back to this request to read the answer."]


def _answer(identity):
    """Where a request to remove data is answered: here, and by email only where one can be sent."""
    why = no_email(identity)
    if not why:
        return ["You will see the answer here, and INTEVIA sends you an email when there is one."]
    return ["You will see the answer here.", why]


def stands(request):
    """Where the request stands, in sentences for the person, each its own paragraph."""
    from core import service_projects
    if request.kind == Kind.REMOVAL and request.status == Status.NOT_TAKEN and nobody_yet(Kind.REMOVAL):
        return [*NOBODY_PRIVACY, f"INTEVIA must answer by {_day(last_day(request))}.", "Nothing has been removed yet.",
                *_answer(request.sender)]
    if request.kind == Kind.REMOVAL and request.status in (Status.NOT_TAKEN, Status.TAKEN):
        return ["This request is with the INTEVIA Privacy Coordinator.", "Nobody else at INTEVIA Support sees it.",
                f"INTEVIA must answer by {_day(last_day(request))}.", "Nothing has been removed yet.",
                *_answer(request.sender)]
    if request.status == Status.NOT_TAKEN:
        waiting = [NOBODY[0], "Your request is kept, and the team will see it as soon as somebody joins."] if nobody_yet() else []
        return ["Nobody at INTEVIA Support has taken this yet.", *waiting, "You will see the reply here.",
                *_emailed(request.sender)]
    if request.status == Status.TAKEN:
        who = short_name(service_projects.names([request.taken_by_id]).get(request.taken_by_id, "")) or "Someone"
        return [f"{who} at INTEVIA Support took this on {_day(request.taken_at)}.", "You will see the reply here.",
                *_emailed(request.sender)]
    if request.status == Status.KEPT:
        return ["INTEVIA Support has kept this as a requirement for a later version.",
                "Nothing more can be added to this request."]
    return [f"This request was closed on {_day(request.closed_at)}." if request.closed_at else "This request is closed.",
            "If you still need help, send a new request."]


def _day(value):
    """Give back a date in words, such as 4 January 2027, or "" where there is none."""
    return f"{value.day} {value:%B %Y}" if value else ""


# The Support team (box S2, direction 163). The team is the members of INTEVIA's own Support Circle (WN3); tier 3
# also shows in the INTEVIA Technology Circle's list (WQ4), and Support still sees it. No fallback is built.

SUPPORT_CIRCLE, TECHNOLOGY_CIRCLE = "INTEVIA Support", "INTEVIA Technology"
#: Where the Privacy Coordinator works (main's own words for that Circle). Its page is the home of the removal
#: requests' list, which the holder of that one office opens and nobody else: not the Circle's other members.
PRIVACY_HOME, PRIVACY_OFFICE = "INTEVIA Legal and Compliance", "INTEVIA_PRIVACY_COORDINATOR"
#: Which tiers each Circle's list shows. The Privacy Coordinator's list shows no tier: a removal request has none.
SEES = {SUPPORT_CIRCLE: (Tier.ONE, Tier.TWO, Tier.THREE), TECHNOLOGY_CIRCLE: (Tier.THREE,), PRIVACY_HOME: ("",)}
#: Where a request must be for each list to show it.
HOLDS = {SUPPORT_CIRCLE: Place.INTEVIA, TECHNOLOGY_CIRCLE: Place.INTEVIA, PRIVACY_HOME: Place.PRIVACY}


def team_circles():
    """INTEVIA's own two Circles that answer requests, by name; a Circle that is not there yet is None.

    Each is found by the identity main gives it at the root's founding (`circle_commands._root_ordinary`).
    This is the one place that says who the team is.
    """
    from uuid import uuid5
    root = models.LivingOrganism.objects.filter(platform_root=True).first()
    return {name: root and models.Circle.objects.filter(
        parent_organism=root, circle_uuid=uuid5(root.organism_id, "R:initial:" + name)).select_related(
        "parent_organism").first() for name in SEES}


def root_circle(name):
    """Give back the Circle of INTEVIA's own organisation with this name from ``SEES``. None where it is not
    there yet or the name is not one of them."""
    return team_circles().get(name)


def team_name(circle):
    """"INTEVIA Support" or "INTEVIA Technology" if this is that Circle of INTEVIA's own organisation, else ""."""
    if circle is None:
        return ""
    return next((name for name, found in team_circles().items() if found is not None and found.pk == circle.pk), "")


def privacy_coordinators():
    """The identities that hold INTEVIA's own office of Privacy Coordinator now, by main's reader of seats."""
    from src.intevia.services import discussion
    root = models.LivingOrganism.objects.filter(platform_root=True).first()
    if root is None:
        return []
    now = "public.intevia_clock_statement()"
    return [row["identity_id"] for row in discussion._rows(f"""
        SELECT DISTINCT m.identity_id FROM public.c2_seat_facts(%s, {now}, {now}) f
          JOIN public.core_organismmembership m ON m.id=f.membership_id
          JOIN public.core_identity i ON i.id=m.identity_id
         WHERE f.role_code=%s AND f.role_scope='LIVING_ORGANISM' AND f.standing='QUALIFIED' AND i.access_state='active'""", [root.pk, PRIVACY_OFFICE])]


def is_privacy_coordinator(identity):
    """Whether this person holds INTEVIA's own office of Privacy Coordinator now."""
    return identity is not None and getattr(identity, "pk", None) is not None and identity.pk in privacy_coordinators()


def on_team(identity, circle):
    """Whether this person answers requests in this Circle.

    INTEVIA Support and INTEVIA Technology: a place in the Circle. The removal requests: the holder of the
    Privacy Coordinator's office alone, whoever else has a place in the Circle where that office works.
    """
    from core import service_projects
    name = team_name(circle)
    if name == PRIVACY_HOME:
        return is_privacy_coordinator(identity)
    return bool(name) and service_projects.has_place(circle, identity)


def may_work(identity, request):
    """Whether this person may answer or move this request: on the team of a list that shows it."""
    if request.kind == Kind.REMOVAL:
        from core import privacy_office
        privacy_office.lock_root()
        if identity is None or request.sender_id == identity.pk:
            return False
    return any(request.place == HOLDS[name] and request.tier in tiers and on_team(identity, root_circle(name))
               for name, tiers in SEES.items())


def in_list(circle, request):
    """Whether this Circle's list shows this request: its place and its tier, as `for_team` and `one_for_team` read them."""
    name = team_name(circle)
    return bool(name) and request.place == HOLDS.get(name) and request.tier in SEES.get(name, ())


def for_team(circle):
    """The requests this Circle's list shows, newest first."""
    name = team_name(circle)
    return list(models.SupportRequest.objects.filter(place=HOLDS.get(name, ""), tier__in=SEES.get(name, ()))
                .select_related("sender", "living_organism", "taken_by", "fault").order_by("-created_at", "-pk"))


def one_for_team(identity, circle, request_uuid):
    """A request in this Circle's list, for a person on its team, or None."""
    if not on_team(identity, circle):
        return None
    name = team_name(circle)
    rows = models.SupportRequest.objects.filter(
        request_uuid=request_uuid, place=HOLDS[name], tier__in=SEES[name]).select_related(
        "sender", "living_organism", "taken_by", "fault")
    if name == PRIVACY_HOME:
        rows = rows.exclude(sender_id=identity.pk)
    return rows.first()


def ago(at, now):
    """How long ago, in words: "just now", "10 minutes ago", "3 hours ago", "2 days ago". The exact time is shown beside it."""
    seconds = max(0, int((now - at).total_seconds()))
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {word}{'' if count == 1 else 's'} ago"
    return "just now"


def exact(at):
    """Give back a moment as day and minute, in the value's own time zone, which it does not name."""
    return f"{at.day} {at:%B %Y} at {at:%H:%M}"


def _held(request):
    """Read the request again and lock its row until the transaction ends. It has to be called inside one."""
    return models.SupportRequest.objects.select_for_update().get(pk=request.pk)


def _put_down(request, worker, at):
    """End this person's open spell of work on the request. Where there is none, nothing changes."""
    models.SupportSpell.objects.filter(request=request, worker=worker, ended_at__isnull=True).update(ended_at=at)


def _pick_up(request, worker, at):
    """Start a spell of work for this person at the request's tier, unless they have one open on it."""
    if not models.SupportSpell.objects.filter(request=request, worker=worker, ended_at__isnull=True).exists():
        models.SupportSpell.objects.create(request=request, worker=worker, tier=request.tier, started_at=at)


def working(request, identity):
    """Whether this person has said they are working on this request now."""
    return models.SupportSpell.objects.filter(request=request, worker=identity, ended_at__isnull=True).exists()


@transaction.atomic
def take(identity, request):
    """The first person on the team to press holds the request. Taking it starts their first spell of work."""
    held, at = _held(request), _now()
    if not may_work(identity, held):
        raise Refused("This request is not yours to take. Nothing was changed.")
    if not models.SupportRequest.objects.filter(pk=held.pk, status=Status.NOT_TAKEN).update(
            status=Status.TAKEN, taken_by=identity, taken_at=at, modified_at=at):
        raise Refused("Someone has already taken this request. Nothing was changed.")
    held.refresh_from_db()
    _pick_up(held, identity, at)


@transaction.atomic
def work(identity, request, *, start):
    """A person says they are working on a request now, or that they have put it down."""
    held, at = _held(request), _now()
    if not may_work(identity, held) or held.status != Status.TAKEN:
        raise Refused("This request is not being looked at. Nothing was changed.")
    (_pick_up if start else _put_down)(held, identity, at)


@transaction.atomic
def reply(identity, request, *, key, words, shown=True):
    """A person on the team writes on the request. A reply the person may see is emailed to them; a note is Support's own."""
    words = (words or "").strip()
    held, at = _held(request), _now()
    if not may_work(identity, held):
        raise Refused("This request is not yours to answer. Nothing was sent.")
    if not words or len(words) > WORDS_LENGTH:
        raise Refused("Write your reply, in up to 4,000 characters. Nothing was sent.")
    if not can_write(held):
        raise Refused("This request is closed. Reopen it to write on it. Nothing was sent.")
    if models.SupportMessage.objects.filter(message_uuid=key).exists():
        return
    models.SupportMessage.objects.create(message_uuid=key, request=held, author=identity, from_support=True,
                                         shown_to_person=shown, words=words, created_at=at)
    first = {"first_reply_at": at} if shown and held.first_reply_at is None and held.sender_id else {}
    models.SupportRequest.objects.filter(pk=held.pk).update(modified_at=at, **first)
    _put_down(held, identity, at)
    if shown and held.sender_id:
        _tell(held.sender, _subject(held, f"{answers_as(held)} has replied to your request"),
              [f"{answers_as(held)} has replied to your request.", "Read the reply and answer it here:"],
              reverse_own(held))


@transaction.atomic
def close(identity, request, *, why=""):
    """The person who asked, or a person on the team, closes the request. Its time is kept."""
    held, at = _held(request), _now()
    if held.kind == Kind.REMOVAL:  # Its end is a step of its own (core/removal.py), or its state would say another thing (finding 102).
        raise Refused("A request to remove personal data is withdrawn or decided on its own page. Nothing was changed.")
    own = held.sender_id is not None and held.sender_id == identity.pk
    if not own and not may_work(identity, held):
        raise Refused("This request is not yours to close. Nothing was changed.")
    if not models.SupportRequest.objects.filter(pk=held.pk, status__in=(Status.NOT_TAKEN, Status.TAKEN)).update(
            status=Status.CLOSED, closed_at=at, modified_at=at):
        raise Refused("This request is already closed. Nothing was changed.")
    models.SupportSpell.objects.filter(request=held, ended_at__isnull=True).update(ended_at=at)
    from core import support_look
    support_look.end_with_request(held, at)  # "Let Support look" ends when its request closes.
    why = " ".join((why or "").split())[:200]
    models.SupportMessage.objects.create(
        message_uuid=_fresh(), request=held, author=identity, from_support=not own, words=(
            "I have closed this request." if own else f"{answers_as(held)} has closed this request." + (f" {why}" if why else "")),
        created_at=at)
    if not own and held.sender_id:
        _tell(held.sender, _subject(held, f"{answers_as(held)} has closed your request"),
              [f"{answers_as(held)} has closed your request.", "You can read what was said here:"], reverse_own(held))


@transaction.atomic
def reopen(identity, request, *, why):
    """A person on the team opens a closed request again. Each reopening is a row among its moves, so each is counted."""
    held, at = _held(request), _now()
    if held.kind == Kind.REMOVAL:
        raise Refused("A closed request to remove personal data cannot be opened again. Nothing was changed.")
    why = " ".join((why or "").split())[:200]
    if not may_work(identity, held):
        raise Refused("This request is not yours to reopen. Nothing was changed.")
    if not why:
        raise Refused("Say in a few words why it is reopened. Nothing was changed.")
    if held.kind == Kind.LAW_FLAG and held.closed_at is not None:
        # The organisation's own record keeps the line that INTEVIA could no longer read the law (law_flag.record_rows).
        for known in models.LawFlag.objects.filter(request=held):
            models.LawFlagReopened.objects.create(flag=known, closed_at=held.closed_at, reopened_at=at)
    if not models.SupportRequest.objects.filter(pk=held.pk, status=Status.CLOSED).update(
            status=Status.TAKEN, taken_by=identity, taken_at=at, closed_at=None, reopened_at=at, modified_at=at):
        raise Refused("This request is not closed, so there is nothing to reopen.")
    models.SupportMove.objects.create(request=held, from_tier=held.tier, to_tier=held.tier, moved_by=identity, at=at,
                                      why="Reopened: " + why)
    held.refresh_from_db()
    _pick_up(held, identity, at)


def _fresh():
    """Give back a new random id, for a message that no form sent."""
    from uuid import uuid4
    return uuid4()


def reverse_own(request):
    """Give back the path of the page on which the person who sent the request reads it, without the site's
    origin."""
    from django.urls import reverse
    return reverse("support_request", args=[request.request_uuid])


def _subject(request, words):
    """The subject of an email to the person. About a removal it says nothing: neither the number nor what was asked."""
    if request.kind == Kind.REMOVAL:
        from core import removal_decision
        return removal_decision.SUBJECT
    return f"{words} {request.number}"


def vote_reference(text):
    """A vote result's Support reference as INTEVIA made it, or "". It is a UUID and nothing else: a link's own words are
    never shown on the form or kept with the request (direction 488; see PLACES)."""
    from uuid import UUID
    try:
        return str(UUID(str(text)))
    except ValueError:
        return ""


NO_ADDRESS = "You have no confirmed email address, so INTEVIA can send you no email about this."
EMAIL_OFF = "Email is switched off, so INTEVIA can send you no email about this."


def no_email(identity):
    """Why no email reaches this person, in a sentence for them, or "" where one does. A page promises no email it
    cannot send: with email switched off, an address changes nothing (direction 488)."""
    from email_foundation import mail
    if mail.off():
        return EMAIL_OFF
    return "" if has_address(identity) else NO_ADDRESS


def has_address(identity):
    """Whether INTEVIA has a confirmed address to email this person at. A page promises no email without one."""
    from core.accounts.address import confirmed_record
    return identity is not None and confirmed_record(identity) is not None


def _tell(identity, subject, lines, path):
    """Email one person, after the act commits. No words of the request are in the email. A failure changes nothing here.
    Returns whether there is a confirmed address and the email was handed on."""
    import logging

    from core.accounts.address import confirmed_record
    from email_foundation import mail
    from email_foundation.service import base_url
    try:
        inbox = confirmed_record(identity)
        if inbox is not None:
            mail.send(inbox.verified_address, subject, "\n\n".join([*lines, base_url() + path]))
            return not mail.off()
    except Exception as error:  # An email that cannot be sent never stops the act it reports.
        logging.getLogger("intevia.support").error("A support email was not sent (%s).", type(error).__name__)
    return False


def tell_team(request, *, answered=False, again=False):
    """Email each member of the Circles whose list shows this request that there is a new one, that the person has
    answered a refusal, or that a closed one is open again. Called inside the act. Where nobody can be emailed, one line
    of the log says so, with the request's number and the Circle alone (return 338, O7)."""
    import logging

    from django.urls import reverse

    from core import service_projects
    asked, told_one = [], False
    for name, tiers in SEES.items():
        if request.tier not in tiers or request.place != HOLDS[name]:
            continue
        asked.append(name)
        circle = root_circle(name)
        if circle is None:
            continue
        path = reverse("support_team_request", args=[circle.parent_organism.organism_id, circle.circle_uuid,
                                                     request.request_uuid])
        # A removal request is told to the office's holder alone, whether or not they have a place in that Circle.
        told = privacy_coordinators() if name == PRIVACY_HOME else [person for person, _ in service_projects.people(circle)]
        for person in told:
            told_one = _tell(models.Identity.objects.select_related("credential").get(pk=person),
                  f"An answer to a refused request: {request.number}" if answered else
                  f"A closed request is open again for {name}: {request.number}" if again else f"A new request for {name}: {request.number}",
                  ["The person has answered the reason INTEVIA gave.", "Read their answer here:"] if answered else
                  ["INTEVIA closed this request, and what it reports has happened again.", "It is open again. Read it and take it here:"] if again else
                  [f"A new request has been sent to {name}.", "Read it and take it here:"], path) or told_one
    if not told_one:
        logging.getLogger("intevia.support").error("Nobody could be emailed about request %s in %s.", request.number,
                                                   " or ".join(asked) or "any Circle")


def keep_outside(request, subject, lines):
    """Send each holder of the office one record of a removal that is already carried out and committed. Returns whether
    INTEVIA's mail took it for at least one of them. No failure here goes any further: the caller says so on the page."""
    import logging

    from core.accounts.address import confirmed_record
    from email_foundation import mail
    log, taken = logging.getLogger("intevia.support"), False
    try:
        for person in models.Identity.objects.select_related("credential").filter(pk__in=privacy_coordinators()):
            inbox = confirmed_record(person)
            # Sent now and not in a thread, so that the page can say whether it was taken. Django waits EMAIL_TIMEOUT at most.
            if inbox is not None and not mail.off() and mail.send_now(inbox.verified_address, subject, "\n\n".join(lines)):
                taken = True
    except Exception as error:
        log.error("The record of a removal was not sent (%s).", type(error).__name__)
    if not taken:
        log.error("The record of removal request %s went to nobody by email. Its line is on the Privacy Coordinator's page, to be "
                  "kept outside INTEVIA.", request.number)
    return taken


def team_said(request):
    """Everything on the request, for the team: what the person may see, and Support's own notes, marked."""
    from core import service_projects
    rows = list(request.messages.all())
    shown = service_projects.names([row.author_id for row in rows])
    return [{"mine": row.from_support, "note": not row.shown_to_person,
             "who": ("INTEVIA" if row.author_id is None else shown.get(row.author_id, "A member"))
             + (", " + answers_as(request) if row.from_support else ""),
             "at": row.created_at, "paragraphs": [line.strip() for line in row.words.splitlines() if line.strip()]}
            for row in rows]


# Moving a request between the tiers (box S6). Each move is a row with its time and a few words of why.

MOVES = {"up2": Tier.TWO, "up3": Tier.THREE, "down1": Tier.ONE, "down2": Tier.TWO}
_WAYS = {Tier.ONE: (("up2", "Escalate for expert support"),),
         Tier.TWO: (("up3", "Send for a development fix"), ("down1", "Send back to tier 1")),
         Tier.THREE: (("down2", "Send back to tier 2"),)}


def ways(request):
    """The moves open from the request's tier, as (act, button's words)."""
    return list(_WAYS.get(request.tier, ()))


@transaction.atomic
def move(identity, request, *, to, why):
    """Move a request to another tier, with a few words of why. The move is kept with its time."""
    held, at = _held(request), _now()
    why = " ".join((why or "").split())[:200]
    if not may_work(identity, held) or held.status != Status.TAKEN:
        raise Refused("Take this request before you move it. Nothing was changed.")
    if to not in {MOVES[act] for act, _ in _WAYS.get(held.tier, ())}:
        raise Refused("This request cannot be moved there from where it is. Nothing was changed.")
    if not why:
        raise Refused("Say in a few words why it is moved. Nothing was changed.")
    was = held.tier
    models.SupportSpell.objects.filter(request=held, ended_at__isnull=True).update(ended_at=at)
    # It arrives untaken, so that whoever answers at that tier takes it by their own press.
    models.SupportRequest.objects.filter(pk=held.pk).update(tier=to, status=Status.NOT_TAKEN, taken_by=None, taken_at=None,
                                                            modified_at=at)
    models.SupportMove.objects.create(request=held, from_tier=was, to_tier=to, moved_by=identity, at=at, why=why)
    held.refresh_from_db()
    if to == Tier.THREE:
        tell_team_of(held, TECHNOLOGY_CIRCLE)


def tell_team_of(request, name):
    """Email each person in the named Circle that this request was sent to it. Where the Circle is not there, or
    nobody in it has a confirmed address, nothing says so."""
    from django.urls import reverse

    from core import service_projects
    circle = root_circle(name)
    if circle is None:
        return
    path = reverse("support_team_request", args=[circle.parent_organism.organism_id, circle.circle_uuid, request.request_uuid])
    for person, _ in service_projects.people(circle):
        _tell(models.Identity.objects.select_related("credential").get(pk=person),
              f"A request for {name}: {request.number}", [f"A request has been sent to {name}.", "Read it and take it here:"], path)


def moves_shown(request, now):
    """The request's path through the tiers, oldest first, for the team."""
    from core import service_projects
    rows = list(request.moves.all())
    shown = service_projects.names([row.moved_by_id for row in rows])
    labels = dict(Tier.choices)
    return [{"words": (f"Opened at {labels[row.to_tier]}" if not row.from_tier
                       else row.why if row.from_tier == row.to_tier
                       else f"Moved from {labels[row.from_tier]} to {labels[row.to_tier]}: {row.why}"),
             "who": "INTEVIA" if row.moved_by_id is None else shown.get(row.moved_by_id, "A member"),
             "ago": ago(row.at, now), "exact": exact(row.at)} for row in rows]


#: The heading of each Circle's list.
HEADINGS = {SUPPORT_CIRCLE: "Support requests", TECHNOLOGY_CIRCLE: "Support requests",
            PRIVACY_HOME: "Requests to remove personal data"}
#: The sentence at the head of each Circle's list.
INTROS = {PRIVACY_HOME: "Only the INTEVIA Privacy Coordinator sees these, newest first.",
          SUPPORT_CIRCLE: "Requests sent to INTEVIA Support, newest first.",
          TECHNOLOGY_CIRCLE: "Requests INTEVIA Support has sent for a development fix, newest first."}


# Faults INTEVIA can name with certainty (box S3, direction 163). One fault is one request, however often it
# happens and in however many organisations (WN4). It opens at tier 2, because INTEVIA has done the triage.

FAULTS = __import__("uuid").UUID("5c0f1a7e-22aa-4f0e-9d3b-0a7e5b9c2f41")  # The namespace of a fault's own request.
RULE_REFUSED, RECORD_UNSHOWN, VOTE_UNRECORDED = "voting-rule-refused", "record-cannot-be-shown", "vote-result-not-recorded"
RECORD_DIFFERS = "record-does-not-match"


def _plain(facts):
    """Facts as short plain text alone. A caller gives names of things and codes, never a person or a document's words."""
    return {str(key)[:40]: str(value)[:200] for key, value in (facts or {}).items() if isinstance(value, (str, int))}


def fault(key, title, cause, *, organisation=None, facts=None, once=False, complete=None, group_minute=False):
    """INTEVIA reports a fault it can name. It never raises: a fault's report must not break the page that met it.

    The first report makes the fault and its one request, at tier 2, and tells the team. Each later report adds
    one time, with its organisation and facts, to the same fault; a closed request is opened again, and the team is
    told of that once: a later report of a fault that is already open tells nobody (return 320, point 1). With
    `once`, a known fault gets no new occurrence. If `complete` names a missing fact, add it to the latest
    occurrence without changing its time or reopening the request.
    Returns the reference of this very occurrence, for the page to pass to the form a
    person may then fill in (`fault_for`); True where the fault was known and no new time was added; False where
    Support could not be told.

    Give no person's name and no words of any constitution: a rule's name, a clause's number, a code.
    """
    import logging
    from uuid import uuid5
    try:
        with transaction.atomic():
            at, key = _now(), str(key)[:200]
            known = models.SupportFault.objects.select_for_update().filter(key=key).first()
            if known is None:
                try:
                    with transaction.atomic():
                        known = models.SupportFault.objects.create(key=key, title=str(title)[:160], cause=str(cause)[:160])
                    fresh = True
                except IntegrityError:  # Two reports at once: the other made it.
                    known, fresh = models.SupportFault.objects.select_for_update().get(key=key), False
            else:
                fresh = False
            own = uuid5(FAULTS, key)
            request = models.SupportRequest.objects.select_for_update().filter(request_uuid=own).first()
            if request is None:
                request = models.SupportRequest.objects.create(
                    request_uuid=own, number=number_for(own), kind=Kind.FAULT, about=known.title[:ABOUT_LENGTH], sender=None,
                    tier=Tier.TWO, place=Place.INTEVIA, fault=known, created_at=at, modified_at=at)
                models.SupportMove.objects.create(request=request, from_tier="", to_tier=Tier.TWO, moved_by=None, at=at,
                                                  why="Named by INTEVIA")
                tell_team(request)
            elif once and not fresh:
                # Under the fault lock, add a first observation to the latest occurrence.
                # Never replace a fact, count another occurrence or reopen a closed request.
                if complete and complete in (facts or {}):
                    last = known.times.order_by("-at", "-pk").first()
                    if last and complete not in last.facts:
                        last.facts.update(_plain({complete: facts[complete]}))
                        last.save(update_fields=["facts"])
                return True
            # The fault row lock serialises bursts across workers. Keep the first time fixed so
            # a continuous failure still produces a new observation after each minute.
            if group_minute and not fresh and request.status != Status.CLOSED:
                at = _now()
                recent = known.times.filter(living_organism=organisation, at__gt=at - timedelta(minutes=1),
                                            at__lte=at).order_by("-at", "-pk").first()
                if recent and recent.facts.get("INTEVIA") == facts["INTEVIA"]:
                    recent.facts["_hits"] = _hits(recent.facts) + 1
                    recent.facts["_last"] = at.isoformat()
                    recent.save(update_fields=["facts"])
                    return occurrence(recent)
            met = models.SupportFaultTime.objects.create(fault=known, living_organism=organisation, facts=_plain(facts), at=at)
            if request.status == Status.CLOSED:
                models.SupportRequest.objects.filter(pk=request.pk).update(
                    status=Status.NOT_TAKEN, taken_by=None, taken_at=None, closed_at=None, reopened_at=at, modified_at=at)
                models.SupportMove.objects.create(request=request, from_tier=request.tier, to_tier=request.tier,
                                                  moved_by=None, at=at, why="Reopened: it happened again")
                tell_team(request, again=True)
            return occurrence(met)
    except Exception as error:
        logging.getLogger("intevia.support").error("A fault was not reported to Support (%s).", type(error).__name__)
        return False


def refused_voting_rule(organisation, *, rule, clause, reason):
    """The first automatic case: main refuses a constitution's voting rule when voting is switched on (C1-1802).

    One fault for each rule and reason, across every organisation. `rule` is the rule's name, `clause` its
    number, `reason` main's own code or sentence. No words of the constitution.
    """
    return fault(f"{RULE_REFUSED}:{rule}:{reason}"[:200], "A constitution's rule was refused when voting was switched on",
                 "A constitution's voting rule that INTEVIA cannot yet hold", organisation=organisation,
                 facts={"The rule": rule, "Clause": clause, "Main's reason": reason})


def changed_record(record, what):
    """A record that no longer matches its fingerprint opens one request for that record, however often it is checked."""
    return fault(f"{RECORD_DIFFERS}:{record}", "A record does not match its fingerprint", "A record checked by a member does not match",
                 facts={"What differs": what}, once=True)


def unshowable_record(kind, record, check, *, organisation=None):
    """A record INTEVIA finds it cannot show opens one request for that record, however often it is looked at (C1-1337)."""
    return fault(f"{RECORD_UNSHOWN}:{kind}:{record}", f"INTEVIA cannot show one {kind}", f"A record that cannot be shown: {kind}",
                 organisation=organisation, facts={"The record": f"{kind} {record}", "The check that failed": check}, once=True)


def unrecorded_vote_result(reference, *, operation, guard):
    """Report a vote's result that could not be recorded, so that Support sees it (C1-563). All such votes are
    one fault. Each call that reaches Support adds one time to it: that a vote is reported once is for the
    caller to see to."""
    return fault(VOTE_UNRECORDED, "A vote's result could not be recorded", "A vote result that was not recorded",
                 facts={"Support reference": str(reference), "Operation": operation, "Guard": guard})


_OCCURRENCE = "intevia.support.fault-time"


def occurrence(met):
    """The reference of one time a fault happened, for a link. It names nothing, and cannot be made up or altered."""
    from django.core import signing
    return signing.Signer(salt=_OCCURRENCE).sign(str(met.pk))


def fault_for(came_from, organisation, reference=""):
    """The fault a person's request joins: the fault of the very time their page reported, and no other.

    The page that met the fault passes the reference `fault` returned. A request joins that fault only where the
    reference is whole, the time is of a refused voting rule, and it happened in the organisation the request is
    about. Without a reference nothing is joined: an older time of the same organisation is not this person's.
    """
    from django.core import signing
    if came_from != "voting" or organisation is None or not reference:
        return None
    try:
        pk = int(signing.Signer(salt=_OCCURRENCE).unsign(str(reference)))
    except (signing.BadSignature, ValueError):
        return None
    met = models.SupportFaultTime.objects.filter(pk=pk, living_organism=organisation,
                                                 fault__key__startswith=RULE_REFUSED + ":").select_related("fault").first()
    return met.fault if met else None


def _hits(facts):
    return facts.get("_hits", 1)


def _last(time):
    return datetime.fromisoformat(time.facts["_last"]) if "_last" in time.facts else time.at


def fault_shown(known, now):
    """A fault for the team: how often, where, when first and last, its latest facts, and the people's requests joined to it."""
    from collections import Counter

    from src.intevia.services import _record_names
    times = list(known.times.order_by("at", "pk"))
    if not times:
        return None
    where = Counter()
    count = 0
    for time in times:
        count += _hits(time.facts)
        if time.living_organism_id:
            where[time.living_organism_id] += _hits(time.facts)
    latest = max(reversed(times), key=_last)
    last = _last(latest)
    with transaction.atomic():
        named = sorted(((_record_names.full_name_and_short_label(owner_id=owner, cut=now)[0], count)
                        for owner, count in where.items()), key=lambda pair: (-pair[1], pair[0].casefold()))
    joined = list(known.requests.exclude(kind=Kind.FAULT).order_by("-created_at"))
    return {"cause": known.cause, "count": count, "organisations": len(where), "named": named,
            "first": {"ago": ago(times[0].at, now), "exact": exact(times[0].at)},
            "last": {"ago": ago(last, now), "exact": exact(last)},
            "facts": [(k, v) for k, v in latest.facts.items() if k not in ("_last", "_hits")], "joined": joined,
            "line": f"Happened {count} time{'' if count == 1 else 's'}"
                    + (f", in {len(where)} organisation{'' if len(where) == 1 else 's'}" if where else "")
                    + f". Last {ago(last, now)}."}


# The figures at the head of Support's list (direction 163, box 3; ruling WQ2). They are of the process and not of
# a person. Nothing here is stored: each is worked out from the requests, their times and their moves.

PERIOD_DAYS, ENOUGH = 30, 5


def _span(seconds):
    """Give back a length of time in words, rounded to the nearest whole day, hour or minute. It can be rounded
    down: 89 minutes reads "1 hour"."""
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = round(seconds / size)
            return f"{count} {word}{'' if count == 1 else 's'}"
    return "under a minute"


def _middle(spans):
    """Give back the median. An empty list raises IndexError: the caller checks first."""
    spans = sorted(spans)
    half = len(spans) // 2
    return spans[half] if len(spans) % 2 else (spans[half - 1] + spans[half]) / 2


def figures(now):
    """Open at each tier now; over the last 30 days, the middle time to a first reply and to closing, and the commonest causes.

    With fewer than five closed requests in the period there is no middle time: the card says "Not enough yet".
    A request's time to close runs from its opening to its latest closing, so a reopened request counts once.
    """
    from collections import Counter
    from datetime import timedelta
    since = now - timedelta(days=PERIOD_DAYS)
    open_now = Counter(models.SupportRequest.objects.filter(
        place=Place.INTEVIA, status__in=(Status.NOT_TAKEN, Status.TAKEN)).values_list("tier", flat=True))
    closed = list(models.SupportRequest.objects.filter(place=Place.INTEVIA, status=Status.CLOSED, closed_at__gte=since,
                                                       sender__isnull=False))
    to_close = [(one.closed_at - one.created_at).total_seconds() for one in closed]
    to_reply = [(one.first_reply_at - one.created_at).total_seconds() for one in closed if one.first_reply_at]
    totals = Counter()
    for cause, facts in models.SupportFaultTime.objects.filter(at__gte=since).values_list("fault__cause", "facts").iterator():
        totals[cause] += _hits(facts)
    causes = totals.most_common(3)
    enough = len(closed) >= ENOUGH
    counted = f"From {len(closed)} request{'' if len(closed) == 1 else 's'} closed in the last {PERIOD_DAYS} days"
    few = f"Fewer than {ENOUGH} requests were closed in the last {PERIOD_DAYS} days"
    return {"period": f"The times and causes below cover the last {PERIOD_DAYS} days, to {exact(now)}.",
            "open": [(label, open_now.get(value, 0)) for value, label in Tier.choices],
            "cards": [
                {"title": "Time to the first reply", "value": f"Half within {_span(_middle(to_reply))}" if enough and to_reply
                 else "Not enough yet", "note": counted if enough and to_reply else few},
                {"title": "Time to close", "value": f"Half within {_span(_middle(to_close))}" if enough else "Not enough yet",
                 "note": counted if enough else few}],
            "causes": [(cause, count) for cause, count in causes]}


# A request to remove personal data (box S7, direction 168; C1-1324). It goes to the INTEVIA Privacy Coordinator
# and to nobody else in Support, and it is not a tier. INTEVIA must answer within one month of the asking, so the
# request shows its last day. The removal itself is a governed act and is not built here: this is the request,
# what is said on it, and its day.

REMOVAL_ABOUT = "Remove my personal data"


def last_day(request):
    """The last day for INTEVIA's answer to a removal request: one calendar month from the asking. None for any other kind.

    It is worked out, not stored. A month from the 31st of a month with no such day is that month's last day.
    """
    import calendar
    if request.kind != Kind.REMOVAL:
        return None
    asked = request.created_at
    year, month = (asked.year + 1, 1) if asked.month == 12 else (asked.year, asked.month + 1)
    return asked.replace(year=year, month=month, day=min(asked.day, calendar.monthrange(year, month)[1])).date()


def open_removal(identity):
    """This person's removal request that is still open, or None. A person has one at a time."""
    return models.SupportRequest.objects.filter(sender=identity, kind=Kind.REMOVAL,
                                                status__in=(Status.NOT_TAKEN, Status.TAKEN)).first()


@transaction.atomic
def ask_removal(identity, *, key, words=""):
    """A person asks for their personal data to be removed. Asking removes nothing by itself."""
    words = (words or "").strip()
    if len(words) > WORDS_LENGTH:
        raise Refused("That is too long to send. Nothing was sent.")
    models.Identity.objects.select_for_update().get(pk=identity.pk)  # One at a time for one person.
    from core import privacy_office
    privacy_office.lock_root()  # Order a new request against accepting the office.
    already = models.SupportRequest.objects.filter(request_uuid=key).first() or open_removal(identity)
    if already is not None:
        if already.sender_id != identity.pk:
            raise Refused("This could not be sent. Nothing was sent.")
        return already
    at = _now()
    try:
        with transaction.atomic():
            made = models.SupportRequest.objects.create(
                request_uuid=key, number=number_for(key), kind=Kind.REMOVAL, about=REMOVAL_ABOUT, sender=identity,
                tier="", place=Place.PRIVACY, created_at=at, modified_at=at)
            models.SupportMessage.objects.create(
                message_uuid=key, request=made, author=identity, created_at=at,
                words=words or "I ask for my personal data to be removed.")
    except IntegrityError as clash:
        raise Refused("This could not be sent just now. Nothing was sent. Please try again.") from clash
    tell_team(made)
    return made
