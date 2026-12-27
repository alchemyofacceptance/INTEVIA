"""A flag about a law (direction 197, boxes 5 and 6; the design of 183 box 3, section 5; question 54 accepted).

A member who thinks a law of their own organisation is wrong may not be a Coordinator, and a Coordinator may have
written it. So the flag does not wait on a Coordinator's leave: by their own press the member sends that one law's
words to INTEVIA. INTEVIA Support then reads the facts of that one law, in the version flagged, until the flag is
closed, and nothing else of the organisation. The person who flagged is not named: not on the organisation's record,
and not on Support's pages.
"""
from django.db import IntegrityError, transaction

from core import models, support
from core.support import Refused

Kind = models.SupportRequest.Kind
FLAGGER = "The member who flagged"
NOT_A_LAW = "That is not a law of this organisation in force now. Nothing was sent."


def law(organisation, cut, binding):
    """One law of the organisation in force at a time, with its words, by main's person-free reader of laws."""
    from core import support_look_pages
    return support_look_pages.law(organisation, cut, binding)


def name_of(found):
    """Give back the law's display name, or the name of its class where that is empty."""
    return found["display_class"] or found["class_name"]


def may_flag(identity, organisation, binding, version_number):
    """The law as a member may flag it now: their own organisation's own law, in force, in this version. Or None."""
    if organisation.pk not in {owner.pk for owner, _ in support.organisations(identity)}:
        return None
    found = law(organisation, support._now(), binding)
    if found is None or found["inherited"] or found["version_number"] != version_number:
        return None
    return found


def flag(identity, organisation, binding, version_number, *, key, words):
    """The member's press: this law's words go to INTEVIA with their flag. One request to Support, with its record."""
    words = (words or "").strip()
    if not words or len(words) > support.WORDS_LENGTH:
        raise Refused("Say what you think is wrong, in up to 4,000 characters. Nothing was sent.")
    found = may_flag(identity, organisation, binding, version_number)
    if found is None:
        raise Refused(NOT_A_LAW)
    already = models.SupportRequest.objects.filter(request_uuid=key).first()
    if already is not None:
        if already.sender_id != identity.pk:
            raise Refused("This could not be sent. Nothing was sent.")
        return already
    at, name = support._now(), name_of(found)
    try:
        with transaction.atomic():
            made = models.SupportRequest.objects.create(
                request_uuid=key, number=support.number_for(key), kind=Kind.LAW_FLAG,
                about=f"A flag about a law: {name}, version {version_number}"[:support.ABOUT_LENGTH], sender=identity,
                living_organism=organisation, tier=support.Tier.ONE, place=support.Place.INTEVIA, created_at=at, modified_at=at)
            models.SupportMessage.objects.create(message_uuid=key, request=made, author=identity, words=words, created_at=at)
            models.SupportMove.objects.create(request=made, from_tier="", to_tier=support.Tier.ONE, moved_by=None, at=at,
                                              why="Flagged by a member")  # The move does not name them either.
            models.LawFlag.objects.create(request=made, living_organism=organisation, binding=binding,
                                          version_number=version_number, law_name=name[:120], at=at)
            support.tell_team(made)
    except IntegrityError as clash:
        raise Refused("This could not be sent just now. Nothing was sent. Please try again.") from clash
    return made


def of(request):
    """The flag a request carries, or None."""
    return models.LawFlag.objects.filter(request=request).select_related("living_organism").first() \
        if request is not None and request.kind == Kind.LAW_FLAG else None


def read(identity, request):
    """Support reads the one law flagged, in the version flagged. The first reading is recorded in the same act.

    Refuses a person who may not work the request, and a flag that is closed. Returns (the flag, the law, whether
    this was INTEVIA's first reading)."""
    with transaction.atomic():
        held = support._held(request)
        known = of(held)
        if known is None or not support.may_work(identity, held):
            raise Refused("This flag is not yours to read. Nothing was shown.")
        if held.status not in (support.Status.NOT_TAKEN, support.Status.TAKEN):
            raise Refused("This flag is closed. INTEVIA no longer reads this law by it.")
        found = law(known.living_organism, known.at, known.binding)
        if found is None or found["version_number"] != known.version_number:
            raise Refused("The law as it was flagged could not be read. Nothing was shown.")
        first = known.first_read_at is None
        if first:
            known.first_read_at, known.first_read_by = support._now(), identity
            known.save(update_fields=["first_read_at", "first_read_by"])
            first_reading(known)
        return known, found, first


def first_reading(known):
    """INTEVIA's first reading of a flagged law: each Organisation Coordinator is told (box 6). The email says
    which law and that a member flagged it, and never who. The line on the organisation's own record is this row's
    own first_read_at, read by ``record_rows``."""
    from django.urls import reverse

    from core import removal, support_look
    owner = known.living_organism
    name = support_look.organisation_name(owner)
    path = reverse("organisation_support_looks", args=[owner.organism_id])
    for person in sorted(removal.coordinators(owner)):
        support._tell(models.Identity.objects.select_related("credential").get(pk=person),
                      f"INTEVIA has read a law of {name} that a member flagged", [
                          f"A member of {name} flagged {known.law_name}, version {known.version_number}, to INTEVIA.",
                          "INTEVIA Support has now read that one law.",
                          "INTEVIA is not shown who flagged it, and you are not told.",
                          f"INTEVIA cannot see anything else of {name} by this flag.",
                          f"{name}'s own record shows it here:"], path)


def ever(organisation):
    """Whether INTEVIA has ever read a law of this organisation by a flag."""
    return models.LawFlag.objects.filter(living_organism=organisation, first_read_at__isnull=False).exists()


def record_rows(organisation, law_url=None):
    """The lines of the organisation's own record: INTEVIA read a law because a member flagged it, and when it could
    no longer. As (moment, order, row) for the path here. Never who flagged."""
    rows = []
    flags = models.LawFlag.objects.filter(living_organism=organisation, first_read_at__isnull=False).select_related("request")
    for known in flags:
        named = f"{known.law_name}, version {known.version_number}"
        url = law_url(known.binding, known.version_number) if law_url else None
        rows.append((known.first_read_at, 1, {
            "at": known.first_read_at, "strong": f"INTEVIA read {named}, because a member flagged it",
            "sentences": ["INTEVIA read that one law, and nothing else of this organisation.",
                          "INTEVIA is not shown who flagged it."],
            "link": {"url": url, "words": f"Go to {named}"} if url else None}))
        ends = [known.request.closed_at] if known.request.closed_at and known.request.status not in (
            support.Status.NOT_TAKEN, support.Status.TAKEN) else []
        for again in known.reopened.all():
            ends.append(again.closed_at)
            if again.reopened_at >= known.first_read_at:
                rows.append((again.reopened_at, 1, {
                    "at": again.reopened_at, "strong": f"INTEVIA can read {named} by that flag again",
                    "sentences": ["The flag was opened again."]}))
        for moment in ends:
            if moment >= known.first_read_at:
                rows.append((moment, 2, {
                    "at": moment, "strong": f"INTEVIA can no longer read {named} by that flag",
                    "sentences": ["The flag was closed."]}))
    return rows


def open_for_coordinators(organisation):
    """The flags INTEVIA has read and not yet closed, for the notice an Organisation Coordinator sees."""
    return [{"law": f"{known.law_name}, version {known.version_number}", "since": known.first_read_at}
            for known in models.LawFlag.objects.filter(
                living_organism=organisation, first_read_at__isnull=False,
                request__status__in=(support.Status.NOT_TAKEN, support.Status.TAKEN))]
