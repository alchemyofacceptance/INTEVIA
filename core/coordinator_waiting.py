"""What waits for a Circle's Coordinator: requests to join it, and offers to teach its Courses.

Home lists them, and the pages where they are answered say who has claimed one. Nothing here answers a request
or an offer: the Circle's page and Teaching and classes do, under their own checks. A claim is plain data. It
says "I am looking at this one", and takes it off the other Coordinators' Home. It never stops them answering,
so a person who claims and then forgets leaves nobody locked out.
"""
import logging
from datetime import datetime, timedelta
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import application_actions, models
from core.cache import personal_response
from src.intevia.services import _record_names, circle_applications
from src.intevia.services import education_authority, education_scheduling as scheduling
from src.intevia.services import member_navigation as navigation
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, Scope, head
from src.intevia.services.person_names import shown_name_sql

log = logging.getLogger(__name__)
JOIN, TEACH = "JOIN", "TEACH"
FAILURE = "We could not check everything that waits in your Circles just now."
TEACHING_FAILURE = "We could not check all the news of your classes and your offers to teach just now."
# A person whose offer was not taken up reads so on Home for as long as a departure is told there.
TOLD_FOR = timedelta(days=14)


def _coordinators(circle, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT DISTINCT person FROM public.circle_holders(%s,%s,%s)", [circle, at, at])
        return {person for person, in cursor.fetchall()}


def _held(kind, subjects, holders):
    # A claim counts only while the person who made it is still a Coordinator of the Circle.
    return {row.subject: row for row in models.CoordinatorClaim.objects.select_related("holder").filter(
        kind=kind, subject__in=subjects, released_at__isnull=True, holder__in=holders)}


def claims(kind, subjects, *, person, org, circle, circle_uuid, at):
    # For each subject, what its card says about a claim, or None where the Circle has one Coordinator.
    holders = _coordinators(circle, at)
    if person not in holders or len(holders) < 2:
        return dict.fromkeys(subjects)
    held, shown = _held(kind, subjects, holders), {}
    for subject in subjects:
        row = held.get(subject)
        mine = row is not None and row.holder_id == person
        words = "" if row is None else "Claimed by you" if mine else f"Claimed by {_name(row.holder)}"
        action = ("claim", "Claim") if row is None else ("give-back", "Give back") if mine else (None, None)
        shown[subject] = {"words": words, "mine": mine, "other": row is not None and not mine, "action": action[0],
                          "label": action[1], "kind": kind, "subject": subject,
                          "url": reverse("waiting_claim", args=[org, circle_uuid])}
    return shown


def _name(identity):
    with connection.cursor() as cursor:
        cursor.execute("SELECT " + shown_name_sql("person.id") + " FROM public.core_identity person WHERE person.id=%s",
                       [identity.pk])
        return cursor.fetchone()[0]


def _releases(owner, circle):
    # The newest release of each Course this Circle owns now, where somebody's offer to teach is open.
    newer = models.CourseRelease.objects.filter(placement=OuterRef("placement"), number__gt=OuterRef("number"))
    rows = models.CourseRelease.objects.filter(
        placement__introduced_in__curriculum__organisation=owner,
        pk__in=models.CourseTeachingInterest.objects.filter(closed_at__isnull=True).values("release"),
    ).filter(~Exists(newer)).select_related(
        "definition", "placement__course", "placement__introduced_in__curriculum").order_by("pk")
    for row in rows:
        current = head(row.placement.introduced_in.curriculum)
        if current and current.owner_id == circle:
            yield row


def _teaching_url(org, circle_uuid, release):
    from core.education_pages import address

    place = release.placement
    return address(org, "teaching", circle=circle_uuid, group=place.introduced_in.curriculum.curriculum_uuid,
                   course=place.course.course_id, release=release.reference)


def _offers(user, person, org, circle_uuid, release):
    scope = Scope(user, person.identity_id, person.access_epoch, org, circle_uuid)
    return scheduling.offers_to_answer(scope=scope, course=release.placement.course.course_id,
                                       release=release.reference)


def _answerable(user, person, owner, org, circle, circle_uuid):
    # Each release with the offers that this Coordinator can answer now. A release whose offers have ended, because the
    # Circle's permission to deliver Courses is another one now, asks nobody anything and hides nothing (direction 269).
    for release in _releases(owner, circle):
        try:
            yield release, _offers(user, person, org, circle_uuid, release)
        except CourseRefused:
            continue


def _teaching(user, person, owner, org, circle, circle_uuid):
    offers = []
    for release, waits in _answerable(user, person, owner, org, circle, circle_uuid):
        page = _teaching_url(org, circle_uuid, release)
        dated = dict(models.CourseTeachingInterest.objects.filter(release=release).values_list("pk", "offered_at"))
        offers += [(offer.reference, dated[offer.reference], f"{offer.name or 'Member'} · {release.definition.course_name}",
                    "Offered", f"{page}#offer-{offer.reference}") for offer in waits]
    return offers


@transaction.atomic
def _circle_work(user, org, circle, circle_uuid):
    person, owner, at, state = navigation._admitted_scope(user, org)
    if state != "ACTIVE" or person.pk not in _coordinators(circle, at):
        return [], [], False
    organisation = navigation._organisation_name(org, owner, at)["full_name"]
    name = _record_names.full_name_and_short_label(
        owner_id=owner, cut=at, circle=models.Circle.objects.get(pk=circle))[0]
    where, joins, offers, failed = f"{organisation} · {name}", [], [], False
    scope = circle_applications._scope(person, owner, at, circle_uuid)
    if scope and scope.office and scope.active:
        rows = circle_applications._records(scope, at)["waiting"]
        page = reverse("circle_page", args=[org, circle_uuid]) + "#join-requests"
        joins = [(row["request_uuid"], row["recorded_at"], row["name"], "Asked", page) for row in rows]
    try:
        # Offers are read apart, so that a fault in them never hides a request to join (direction 269).
        with transaction.atomic():
            offers = _teaching(user, person, owner, org, circle, circle_uuid)
    except Exception as exc:
        log.error("Home could not read the offers to teach in a Circle. %s", type(exc).__name__)
        failed = True
    listed = []
    for kind, found in ((JOIN, joins), (TEACH, offers)):
        held = claims(kind, [row[0] for row in found], person=person.pk, org=org, circle=circle,
                      circle_uuid=circle_uuid, at=at)
        # What somebody else has claimed is not waiting for you.
        listed.append([{"title": title, "organisation": where, "url": url, "at": since,
                        "waiting": f"{word} {application_actions.stamp(since)}" + (
                            " · Claimed by you" if (held[key] or {}).get("mine") else "")}
                       for key, since, title, word, url in found if not (held[key] or {}).get("other")])
    return *listed, failed


def home_work(request):
    # Home's groups for a Circle Coordinator, oldest first in each, and whether something could not be read.
    #
    # The recorded offices only choose which Circles to read. Each Circle is then read afresh under its own admission,
    # and its rows are what the page that answers them would show this person now.
    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    joins, offers, failed = [], [], False
    try:
        with transaction.atomic():
            circles = list(models.ContextualRoleAssignment.objects.filter(
                membership__identity=person, membership__state="ACTIVE", state="ACTIVE", circle__state="ACTIVE",
                role_definition__scope="CIRCLE", role_definition__code="COORDINATOR",
            ).order_by("circle_id").values_list(
                "circle__parent_organism__organism_id", "circle_id", "circle__circle_uuid").distinct())
    except Exception as exc:
        log.error("Home could not find this person's Circles. %s", type(exc).__name__)
        return [], True
    for org, circle, circle_uuid in circles:
        try:
            asked, offered, missed = _circle_work(request.user, org, circle, circle_uuid)
        except navigation.NavigationUnavailable:
            continue
        except Exception as exc:
            log.error("Home could not read what waits in a Circle. %s", type(exc).__name__)
            failed = True
            continue
        joins += asked
        offers += offered
        failed = failed or missed
    groups = [{"stage": stage, "label": label, "applications": True, "items": sorted(rows, key=lambda row: row["at"])}
              for stage, label, rows in (("JOINING", "Requests to join a Circle", joins),
                                         ("TEACHING", "Offers to teach", offers)) if rows]
    return groups, failed


def by_organisation(request, rows, organisation, tell, subject):
    # Tell a person about rows from several organisations, and whether any organisation could not be read.
    #
    # Each organisation is read in a transaction of its own. Reading its name takes its lock, and the database refuses a
    # second organisation's lock out of its own order, so one transaction over several would lose them all (direction 256).
    # ``tell`` is given a row, the organisation's name and the time, and returns the row's (when, card), or None.
    groups, told, failed = {}, [], False
    for row in rows:
        groups.setdefault(organisation(row), []).append(row)
    for org, some in groups.items():
        try:
            with transaction.atomic():
                name = navigation.member_organisation_name(credential=request.user, organism_uuid=org)["full_name"]
                at = database_now()
                told += [card for card in [tell(row, name, at) for row in some] if card]
        except navigation.NavigationUnavailable:
            continue  # The membership ended after the rows were chosen.
        except Exception as exc:
            log.error("Home could not read %s in one organisation. %s", subject, type(exc).__name__)
            failed = True
    return [card for _, card in sorted(told, key=lambda pair: pair[0], reverse=True)], failed


def not_this_time(request):
    # Offers to teach that this person made and a Coordinator closed without choosing them, for fourteen days, and
    # whether something could not be read.
    #
    # An offer made again for the same release takes the earlier line away. So does being chosen afterwards as the
    # Educator of a class of that Course. Who closed it is not said.
    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    try:
        with transaction.atomic():
            again = models.CourseTeachingInterest.objects.filter(
                release=OuterRef("release"), actor=person, offered_at__gt=OuterRef("offered_at"))
            chosen = models.DeliveryEducator.objects.filter(
                educator=person, occurred_at__gte=OuterRef("closed_at"),
                delivery__starting_release__placement=OuterRef("release__placement"))
            rows = list(models.CourseTeachingInterest.objects.filter(
                actor=person, declined_by__isnull=False, closed_at__gte=database_now() - TOLD_FOR,
                membership__state="ACTIVE").filter(~Exists(again), ~Exists(chosen)).select_related(
                "release__definition", "membership__living_organism"))
    except Exception as exc:
        log.error("Home could not read answers to this person's offers to teach. %s", type(exc).__name__)
        return [], True
    return by_organisation(
        request, rows, lambda row: row.membership.living_organism.organism_id,
        lambda row, name, at: (row.closed_at, {"course": row.release.definition.course_name, "organisation": name}),
        "answers to this person's offers to teach")


def _permission(owner, at, curriculum):
    # The permission to deliver Courses that offers in this curriculum rest on now, or None where there is none.
    state = education_authority._read(owner, at)
    circle = str(curriculum.owner.circle_uuid)
    if not state["grants"]:
        return state["authority"]["epoch"] if state["delivery_default"] == circle else None
    return state["grants"].get(circle, {}).get("decision")


def _permission_changed(owner, curriculum, after):
    # When the permission changed after an offer was made: the organisation's Board began or ended, the permission was
    # decided again, or the Courses passed to another Circle.
    with connection.cursor() as cursor:
        cursor.execute("SELECT effective_at FROM public.core_educationdecision WHERE organisation_id=%s", [owner.pk])
        times = [when for when, in cursor.fetchall()]
    times.append(curriculum.occurred_at)
    since = education_authority._read(owner, database_now())["authority"]["since"]
    if since:  # An organisation that never had a Board has none.
        times.append(datetime.fromisoformat(since))
    return min((when for when in times if when >= after), default=after)


def offers_ended(request):
    # Offers to teach that this person made, that nobody answered and nobody can answer any more: the Course was
    # released again, or the permission they rested on is gone. Told for fourteen days, like an answer. And whether
    # something could not be read (direction 269).
    #
    # An offer that only waits, such as one in a Circle that has no Coordinator just now, has not ended.
    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    try:
        with transaction.atomic():
            again = models.CourseTeachingInterest.objects.filter(
                release__placement=OuterRef("release__placement"), actor=person, offered_at__gt=OuterRef("offered_at"))
            chosen = models.DeliveryEducator.objects.filter(
                educator=person, occurred_at__gte=OuterRef("offered_at"),
                delivery__starting_release__placement=OuterRef("release__placement"))
            rows = list(models.CourseTeachingInterest.objects.filter(
                actor=person, closed_at__isnull=True, membership__state="ACTIVE").filter(
                ~Exists(again), ~Exists(chosen)).select_related(
                "release__definition", "release__placement__introduced_in__curriculum", "membership__living_organism"))
    except Exception as exc:
        log.error("Home could not read this person's open offers to teach. %s", type(exc).__name__)
        return [], True

    def tell(row, name, at):
        owner = row.membership.living_organism
        newer = models.CourseRelease.objects.filter(
            placement=row.release.placement, number__gt=row.release.number).order_by("number").first()
        if newer:
            ended, why = newer.occurred_at, "The Course was released again after you offered."
        else:
            curriculum = head(row.release.placement.introduced_in.curriculum)
            if curriculum and _permission(owner, at, curriculum) == str(row.grant):
                return None
            ended = _permission_changed(owner, curriculum or row.release.placement.introduced_in, row.offered_at)
            why = "The Circle’s permission to deliver Courses changed after you offered."
        if ended < at - TOLD_FOR:
            return None
        return ended, {"course": row.release.definition.course_name, "organisation": name, "why": why}

    return by_organisation(request, rows, lambda row: row.membership.living_organism.organism_id, tell,
                           "this person's open offers to teach")


def _waiting_release(user, person, owner, org, circle, circle_uuid, subject):
    for release, waits in _answerable(user, person, owner, org, circle, circle_uuid):
        if any(offer.reference == subject for offer in waits):
            return release
    return None


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
@require_POST
def claim(request, org, circle):
    # Claim one waiting request or offer, or give a claim back. The person must be able to answer it now.
    back = reverse("circle_page", args=[org, circle])
    try:
        kind, subject, action = request.POST["kind"], UUID(request.POST["subject"]), request.POST["do"]
        if kind not in (JOIN, TEACH) or action not in ("claim", "give-back"):
            raise ValueError
        with transaction.atomic():
            # The organisation's lock, held from here, puts two Coordinators' presses one after the other.
            person, owner, at, state = navigation._admitted_scope(request.user, org)
            row = models.Circle.objects.filter(parent_organism=owner, circle_uuid=circle).first()
            holders = _coordinators(row.pk, at) if row and state == "ACTIVE" else set()
            if person.pk not in holders:
                raise navigation.NavigationUnavailable()
            if kind == JOIN:
                scope = circle_applications._scope(person, owner, at, circle)
                found = scope and scope.office and scope.active and any(
                    item["request_uuid"] == subject for item in circle_applications._records(scope, at)["waiting"])
                back += "#join-requests"
            else:
                found = _waiting_release(request.user, person, owner, org, row.pk, circle, subject)
                back = f"{_teaching_url(org, circle, found)}#offer-{subject}" if found else back
            if not found:
                messages.warning(request, "This is no longer waiting. Nothing was claimed.")
                return redirect(back)
            current = _held(kind, [subject], holders).get(subject)
            if current is not None and current.holder_id != person.pk:
                messages.warning(request, f"{_name(current.holder)} has already claimed this.")
            elif action == "claim" and current is None:
                # A claim whose holder is no longer a Coordinator here ends when the next one is made.
                models.CoordinatorClaim.objects.filter(
                    kind=kind, subject=subject, released_at__isnull=True).update(released_at=at)
                models.CoordinatorClaim.objects.create(kind=kind, subject=subject, holder=person, claimed_at=at)
            elif action == "give-back" and current is not None:
                current.released_at = at
                current.save(update_fields=["released_at"])
    except (KeyError, ValueError):
        log.warning("Claim refused. The form was not one of ours.")
        messages.warning(request, "We could not use this form. Nothing was claimed.")
    except (navigation.NavigationUnavailable, CourseRefused):
        log.warning("Claim refused. The person is not a current Coordinator of this Circle.")
        return redirect("shell")
    return redirect(back)
