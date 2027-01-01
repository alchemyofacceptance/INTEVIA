"""Resolve admitted destinations inside the request transaction. Never count hidden rows."""

import logging
from uuid import UUID

from django.db import transaction

from core import models as m
from core.organisation_chips import UNREAD  # noqa: F401  Said on the Education entry too.
from src.intevia.services import education_circle_authority as auth, education_draft_reads as drafts
from src.intevia.services import education_release_reads as release, member_navigation as nav
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import require

log = logging.getLogger(__name__)


def memberships(user):
    """This person's organisations, as (address, name) in the order they were founded, and whether one could not be read.

    Reading a name takes that organisation's lock, and the database refuses a second lock out of the order of the
    organisations' addresses. So each is read in a transaction of its own, and in that order too. Call this before the
    page's own transaction, never inside it: the page holds its organisation's lock (direction 262).
    """
    actor = user.intevia_identity
    require(user.is_active and actor.access_state == m.Identity.AccessState.ACTIVE)
    found, failed = [], False
    from core.demonstration import private_ids
    for row in m.OrganismMembership.objects.exclude(living_organism_id__in=private_ids(closed=True)).filter(
            identity=actor, state="ACTIVE").select_related(
            "living_organism").order_by("living_organism__organism_id"):
        key = row.living_organism.organism_id
        try:
            with transaction.atomic():
                name = nav.member_organisation_name(credential=user, organism_uuid=key)
                auth.standing("default", row.living_organism, actor, database_now())
        except (nav.NavigationUnavailable, auth.CourseRefused):
            continue  # The membership does not admit this person now.
        except Exception as exc:
            # Driver errors can contain private parameters.
            log.error("Education could not read one of this person's organisations. %s", type(exc).__name__)
            failed = True
            continue
        found.append((row.living_organism_id, key, name["full_name"]))
    return [(key, name) for _, key, name in sorted(found)], failed


def member_names(lo, actor):
    people = m.Identity.objects.filter(credential__is_active=True, access_state="active",
        pk__in=m.OrganismMembership.objects.filter(living_organism=lo, state="ACTIVE").values("identity_id"))
    for person in people.order_by("display_name", "pk"):
        try:
            auth.standing("default", lo, person, database_now())
        except auth.CourseRefused:
            continue
        if person.display_name or person == actor:
            yield str(person.identity_id), (person.display_name or "Member") + (" (you)" if person == actor else "")


def can_release(page, *, notify=False):
    from src.intevia.services.education_delivery_mode import OFFICE, office

    if not page.writes:
        return False
    circle = m.Circle.objects.get(parent_organism=page.lo, circle_uuid=page.scope.circle)
    try:
        office("default", page.place, page.actor, circle, database_now())
    except auth.CourseRefused:
        if notify:
            page.notice(OFFICE)
        return False
    return True


def coordinates(page):
    # Is this person a Coordinator of the Circle whose page this is?
    from core.coordinator_waiting import _coordinators

    circle = m.Circle.objects.filter(parent_organism=page.lo, circle_uuid=page.circle).first() if page.circle else None
    return circle is not None and page.actor.pk in _coordinators(circle.pk, database_now())


def educator_names(page):
    from src.intevia.services.education_delivery_mode import candidates
    from src.intevia.services.education_grant import delivery

    require(page.writes and page.scope)
    circle = m.Circle.objects.get(parent_organism=page.lo, circle_uuid=page.scope.circle)
    at = database_now()
    auth.participation("default", page.lo, page.actor, circle, at)
    require(delivery(page.lo, circle, at).reference == page.drafts.grant)
    for pk, key, name, _ in candidates(page.lo, circle, at):
        yield str(key), (name or "Member") + (" (you)" if pk == page.actor.pk else "")


def resolve(page):
    actor, owner, at, _ = nav._admitted_scope(page.user, page.org)
    lo = m.LivingOrganism.objects.get(pk=owner)
    auth.standing("default", lo, actor, at)
    menu = nav.member_navigation(credential=page.user, organism_uuid=page.org, include_offices=False)
    page.actor, page.lo = actor, lo
    page.name = menu["organisation"]["full_name"]
    page.context.update(organisation=menu["organisation"], library_org=page.org)
    page.circles = {str(c["circle_uuid"]): c for c in menu["circles"]}
    page.groups = {}
    page.owners = {}
    circles = list(m.Circle.objects.filter(parent_organism=lo, circle_uuid__in=page.circles).order_by("pk"))
    placed = auth.own_circle_ids("default", lo, [c.pk for c in circles], at, actor)
    scopes = [auth.Scope(page.user, actor.identity_id, actor.access_epoch, page.org, c.circle_uuid)
              for c in circles if c.pk in placed]
    results = drafts.read_many_drafts(scopes)
    for scope in scopes:
        if scope.circle in results:
            page.owners[str(scope.circle)] = (scope, results[scope.circle])
    for anchor in m.Curriculum.objects.filter(organisation=lo).order_by("pk"):
        head = auth.head(anchor)
        if not head or not release._committed(anchor.versions.all()).filter(pk=head.pk).exists():
            continue
        circle = str(head.owner.circle_uuid)
        group = str(anchor.curriculum_uuid)
        owner = page.owners.get(circle)
        working = next((x for x in owner[1].curricula if x.curriculum == anchor.curriculum_uuid), None) if owner else None
        rows = {}
        for item in release._committed(head.entries.all()).select_related("placement__course").order_by("position"):
            place = item.placement
            key = place.course.course_id
            saved = next((x for x in working.courses if x.course == key), None) if working else None
            releases = release._committed(m.CourseRelease.objects.filter(placement=place)).order_by("-number")
            latest = releases.first()
            title = saved.title if saved else None
            if not saved and latest:
                exact = release.read_release(credential=page.user, course=key, release=latest.reference)
                if exact:
                    title = exact["text"]["title"]
            if saved or title:
                rows[str(key)] = (title or "No saved version", place, latest)
        if working or rows:
            page.groups[group] = (circle, working, rows)
    return actor


def bind(page):
    q = page.q
    page.circle = q.get("circle")
    page.group = q.get("group")
    page.course = q.get("course")
    if page.group:
        owner, page.working, page.rows = page.groups[page.group]
        require(owner == page.circle)
        if page.course:
            page.title, page.place, page.latest = page.rows[page.course]
            page.key = UUID(page.course)
    else:
        require(not page.course)
    page.scope, page.drafts = page.owners.get(page.circle, (None, None))
    page.writes = bool(page.drafts and page.drafts.grant and (not page.group or page.working))
    page.provider = page.circles.get(page.circle, {}).get("full_name", "another Circle")
    if page.circle in page.circles:
        page.context["circle"] = page.circles[page.circle]
    if page.circle and not page.group:
        require(page.circle in page.circles)
