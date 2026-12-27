"""Let Support look (rulings WX6, WY4, XD1; direction 192, box 3): the record, and the check at every page.

An organisation's pages belong to it. INTEVIA Support sees none of them unless an Organisation Coordinator of that
organisation lets it, from one request to Support. Then the people working on that request may read a fixed set of
pages about that organisation (core/support_look_pages.py), and change nothing. It ends when the request closes,
after seven days, or when a Coordinator stops it. Each page opened is written on the organisation's own record,
in the same act that draws it.

Nothing here gives anybody a membership, an office or a place. Main's readers of members' pages are not called.
"""
from datetime import timedelta

from django.db import transaction

from core import models, support
from core.support import Refused

DAYS = 7
Ended = models.SupportLook.Ended
OPEN_STATES = (models.SupportRequest.Status.NOT_TAKEN, models.SupportRequest.Status.TAKEN)

NOT_YOURS = "Only an Organisation Coordinator of this organisation can let Support look. Nothing was changed."
NO_ORGANISATION = "This request names no organisation, so there is nothing for Support to look at. Nothing was changed."
NOT_OPEN = "This request is closed, so Support cannot be let in for it. Nothing was changed."
ALREADY = "Support can already look, for this request. Nothing was changed."
NOT_LOOKING = "Support is not looking now. Nothing was changed."


class Unavailable(Exception):
    """There is no open look here for this reader. The page says only that it is not there."""


def is_coordinator(identity, organisation, at=None):
    """Main's own question: is this person an Organisation Coordinator of this organisation now? Read alone."""
    if identity is None or organisation is None:
        return False
    from django.db import connection
    at = at or support._now()
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL", [organisation.pk, identity.pk, at, at])
        return bool(cursor.fetchone()[0])


def ends_on(look):
    """The last moment of a look that nobody ends sooner: seven days after it was opened, by the INTEVIA Clock."""
    return look.opened_at + timedelta(days=DAYS)


def is_open(look, now=None):
    """Whether Support may read under this look at this moment. Worked out at each read: nothing has to run."""
    now = now or support._now()
    return (look.ended_at is None and now < ends_on(look)
            and look.request.status in OPEN_STATES and look.request.closed_at is None)


def _settle(request, at):
    """Keep the end of a look whose seven days have passed, so its record says when and why it ended."""
    for look in models.SupportLook.objects.select_for_update().filter(request=request, ended_at__isnull=True):
        if at >= ends_on(look):
            models.SupportLook.objects.filter(pk=look.pk).update(ended_at=ends_on(look), ended_why=Ended.SEVEN_DAYS)


def may_let_in(identity, request, now=None):
    """Whether this person is shown the button on this request: an Organisation Coordinator of the organisation the
    request is about, on a request that is open, with no look open for it now."""
    now = now or support._now()
    return (request.living_organism_id is not None and request.status in OPEN_STATES
            and request.kind in support.ASKED and current(request, now) is None
            and is_coordinator(identity, request.living_organism, now))


def let_in(identity, request, *, key):
    """An Organisation Coordinator lets Support look, from the request itself. Pressed twice, one look."""
    with transaction.atomic():
        held, at = support._held(request), support._now()
        again = models.SupportLook.objects.filter(look_uuid=key).first()
        if again is not None:
            return again
        if held.living_organism_id is None or held.kind not in support.ASKED:
            raise Refused(NO_ORGANISATION)
        if held.status not in OPEN_STATES:
            raise Refused(NOT_OPEN)
        if not is_coordinator(identity, held.living_organism, at):
            raise Refused(NOT_YOURS)
        _settle(held, at)
        if models.SupportLook.objects.filter(request=held, ended_at__isnull=True).exists():
            raise Refused(ALREADY)
        return models.SupportLook.objects.create(look_uuid=key, request=held, living_organism=held.living_organism,
                                                 opened_by=identity, opened_at=at)


def stop(identity, look):
    """Any Organisation Coordinator of that organisation ends it now. What Support opened stays on the record."""
    with transaction.atomic():
        support._held(look.request)  # Request before look, as in let_in and closing the request.
        held = models.SupportLook.objects.select_for_update().select_related("request", "living_organism").get(pk=look.pk)
        at = support._now()
        if not is_coordinator(identity, held.living_organism, at):
            raise Refused(NOT_YOURS)
        _settle(held.request, at)
        if not models.SupportLook.objects.filter(pk=held.pk, ended_at__isnull=True).update(
                ended_at=at, ended_why=Ended.STOPPED, ended_by=identity):
            raise Refused(NOT_LOOKING)


def end_with_request(request, at):
    """The request closes, and the look ends with it. A request opened again does not open the look again."""
    _settle(request, at)
    models.SupportLook.objects.filter(request=request, ended_at__isnull=True).update(
        ended_at=at, ended_why=Ended.REQUEST_CLOSED)


def current(request, now=None):
    """The look open for this request now, or None."""
    now = now or support._now()
    look = models.SupportLook.objects.filter(request=request, ended_at__isnull=True).select_related(
        "request", "living_organism", "opened_by").first()
    return look if look is not None and is_open(look, now) else None


def open_for(organisation, now=None):
    """Every look open on this organisation now: what its members are told on its home."""
    now = now or support._now()
    return [look for look in models.SupportLook.objects.filter(living_organism=organisation, ended_at__isnull=True)
            .select_related("request", "living_organism", "opened_by") if is_open(look, now)]


def check(identity, look_uuid, now=None):
    """The check at every page: the look is open, and this reader is on the team whose list holds its request now."""
    look = models.SupportLook.objects.filter(look_uuid=look_uuid).select_related(
        "request", "living_organism", "opened_by").first()
    if look is None or identity is None or not is_open(look, now) or not support.may_work(identity, look.request):
        raise Unavailable()
    return look


def read(identity, look_uuid, page, draw, *, record=""):
    """Draw one page of a look and write its line, in one act: a page is never shown without its line.

    ``draw(look)`` reads and returns what the page shows. The check, the drawing and the line share one transaction:
    if the line cannot be written, nothing drawn leaves this function.
    """
    with transaction.atomic():
        at = support._now()
        look = check(identity, look_uuid, at)
        drawn = draw(look)
        models.SupportLookPage.objects.create(look=look, opened_by=identity, page=str(page)[:24],
                                              record=str(record)[:64], at=at)
        return look, drawn


def ended(look, now=None):
    """When and why a look ended, for its record: (moment, sentence, who), or None while it is open."""
    now = now or support._now()
    if look.ended_at is not None:
        return look.ended_at, look.get_ended_why_display(), look.ended_by
    if now >= ends_on(look):
        return ends_on(look), Ended.SEVEN_DAYS.label, None
    return None


# What a person is shown (box 4). One card, on the request and on the page an Organisation Coordinator opens.

def _name(person):
    """Give back the name INTEVIA shows for this person, "Former member" once their data is removed."""
    from src.intevia.services.person_names import shown
    return shown(person)


def organisation_name(organisation):
    """Give back the organisation's full name as its record gives it now."""
    from core import removal
    return removal.named(organisation)


def notice(look):
    """The notice while a look is open: who let Support in, when, and its last day. The same words for both sides."""
    return {"by": _name(look.opened_by), "since": look.opened_at, "last_day": ends_on(look),
            "number": look.request.number, "organisation": organisation_name(look.living_organism),
            "look": look.look_uuid}


def card(identity, request, now=None):
    """What this person sees about letting Support look, on this request. None where there is nothing to say:
    the request names no organisation, or is not one a person sent for help."""
    now = now or support._now()
    if request.living_organism_id is None or request.kind not in support.ASKED:
        return None
    organisation, mine = request.living_organism, is_coordinator(identity, request.living_organism, now)
    from core import removal
    if not mine and not any(row["active"] and row["organisation"].pk == organisation.pk for row in removal.memberships(identity)):
        return None  # Somebody who has left reads nothing of the organisation as it is today, on their old request.
    name, look = organisation_name(organisation), current(request, now)
    found = {"organisation": name, "coordinator": mine, "key": __import__("uuid").uuid4(),
             "last_day": now + timedelta(days=DAYS), "nobody": support.nobody_yet(request.kind)}
    if look is not None:
        return found | {"state": "open", "notice": notice(look)}
    if request.status not in OPEN_STATES:
        return None
    if mine:
        return found | {"state": "can"}
    names = sorted(_name(person) for person in removal.coordinators(organisation))
    return found | {"state": "ask", "coordinators": names}


def for_coordinator(identity, request_uuid):
    """A request an Organisation Coordinator may let Support in for, though somebody else sent it. They are shown
    its number and their organisation, and neither its subject nor who asked."""
    request = models.SupportRequest.objects.filter(request_uuid=request_uuid).select_related("living_organism").first()
    if request is None or request.living_organism_id is None or request.kind not in support.ASKED \
            or not is_coordinator(identity, request.living_organism):
        return None
    return request


# The organisation's own record of what Support opened (box 6; rulings XD2, XD3): the path here.

PAGE_WORDS = {"organisation": "the organisation's own page", "board": "the Board", "voting": "How your organisation votes",
              "laws": "the laws in force", "law": "one of its laws", "person": "the membership and offices of the person who asked"}


def ever(organisation):
    """Whether INTEVIA Support has ever been let in to this organisation. It is lineage: true after the look ends."""
    from core import law_flag
    return models.SupportLook.objects.filter(living_organism=organisation).exists() or law_flag.ever(organisation)


def _law_opened(organisation, line):
    """The law a line names, as it stood when Support opened it: (its name with its version, its version number)."""
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute("""SELECT coalesce(nullif(l.display_class,''), l.class_name), l.version_number
                            FROM public.l_laws_at(%s,%s,%s) l WHERE l.binding::text=%s""",
                       [organisation.organism_id, line.at, line.at, line.record])
        found = cursor.fetchone()
    return (f"{found[0]}, version {found[1]}", found[1]) if found else (None, None)


def _support_name(person):
    """A person of Support as people are shown them: a first name and an initial."""
    return support.short_name(_name(person)) + ", INTEVIA Support"


def opened_path(organisation, links=None, now=None):
    """Everything INTEVIA Support has opened in this organisation, as the path here: the newest at the top.

    A dot for each time a Coordinator let Support in, for each page Support opened, and for the end of each look.
    A look still open has one date to come: its last day. ``links`` maps a page to the organisation's own page
    of it, for the pages this reader may open themselves; a page with no entry has no link. Its "law" is a
    function of a law and a version, giving that version's own address.
    """
    now, links, rows = now or support._now(), links or {}, []
    looks = list(models.SupportLook.objects.filter(living_organism=organisation).select_related(
        "request", "opened_by", "ended_by"))
    for look in looks:
        by, number = _name(look.opened_by), look.request.number
        let = f"Let in by {by}, for request {number}."
        rows.append((look.opened_at, 0, {"at": look.opened_at, "strong": f"{by} let INTEVIA Support look",
                                         "sentences": [f"For request {number}.", "Support can read, and cannot change anything."]}))
        for line in look.pages.select_related("opened_by").order_by("at", "pk"):
            words, url = PAGE_WORDS.get(line.page, line.page), links.get(line.page)
            if line.page == "law":
                # The law is named with the version Support read, and the link opens that one.
                named, version = _law_opened(organisation, line)
                words, url = named or words, links["law"](line.record, version) if named and "law" in links else None
            elif line.page == "organisation":
                words = f"{organisation_name(organisation)}'s own page"
            go = organisation_name(organisation) if line.page == "organisation" else words
            rows.append((line.at, 1, {
                "at": line.at, "strong": f"{_support_name(line.opened_by)} opened {words}",
                "sentences": [let], "link": {"url": url, "words": f"Go to {go}"} if url else None}))
        end = ended(look, now)
        if end is not None:
            moment, why, who = end
            words = f"{_name(who)} stopped it." if who is not None else why + "."
            rows.append((moment, 2, {"at": moment, "strong": "INTEVIA Support can no longer look", "sentences": [words, let]}))
        elif is_open(look, now):
            rows.append((ends_on(look), 3, {"day": ends_on(look).date(), "ahead": True, "strong": "INTEVIA Support can no longer look",
                                            "sentences": ["Sooner if the request closes, or if a Coordinator stops it.", let]}))
    from core import law_flag  # A law INTEVIA read because a member flagged it is on the same record (197 box 6).
    rows += law_flag.record_rows(organisation, links.get("law"))
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row for _, _, row in rows]
