"""Home tells a class's Educator what its Circle Coordinators changed, and each Coordinator what the Educator changed."""
import logging

from django.db import transaction
from django.db.models import Exists, OuterRef

from core import models
from core.coordinator_waiting import TOLD_FOR, _coordinators, by_organisation
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, Scope, head
from src.intevia.services.education_delivery_mode import candidates

log = logging.getLogger(__name__)
# What an edit can change, in the order that class_facts (education_scheduling.py) names it.
ORDER = ("name", "number of places", "time zone", "enrolment opening", "Course dates", "class times")


def _class_url(org, circle_uuid, run):
    from core.education_pages import address

    place = run.starting_release.placement
    return address(org, "class", circle=circle_uuid, group=place.introduced_in.curriculum.curriculum_uuid,
                   course=place.course.course_id, release=run.starting_release.reference, delivery=run.pk)


def _organisation(run):
    return run.starting_release.placement.introduced_in.curriculum.organisation


def _opens(user, person, lo, circle, run, at):
    # Would the class's page open for this person now? A place in the Circle comes first, because it is quick to ask.
    # Then the same check that the page makes, so that Home never leads to a page that refuses (direction 269).
    if not candidates(lo, circle, at, person=person.identity_id):
        return False
    scope = Scope(user, person.identity_id, person.access_epoch, lo.organism_id, circle.circle_uuid)
    try:
        scheduling.read_calendar(scope=scope, delivery=run.pk)
    except (CourseRefused, scheduling.SchedulingUnavailable):
        return False
    return True


def _news(person):
    # For each class with a change in the last fourteen days: the class, its Educator, and the changes that the other
    # side made since this person last changed it themselves. One card tells them all, so a later edit of the name
    # never hides that the dates moved, and another Coordinator's edit never hides the Educator's (direction 256).
    member = models.OrganismMembership.objects.filter(
        identity=person, state="ACTIVE",
        living_organism=OuterRef("delivery__starting_release__placement__introduced_in__curriculum__organisation"))
    classes = {}
    for row in models.ScheduledClassChange.objects.filter(
            Exists(member), changed_at__gte=database_now() - TOLD_FOR).select_related(
            "delivery__starting_release__definition", "delivery__starting_release__placement__course",
            "delivery__starting_release__placement__introduced_in__curriculum__organisation").order_by("changed_at"):
        classes.setdefault(row.delivery_id, []).append(row)
    educators = dict(models.DeliveryEducator.objects.filter(delivery__in=classes).values_list("delivery_id", "educator_id"))
    news = []
    for key, rows in classes.items():
        since = []
        for row in rows:
            if row.actor_id == person.pk:
                since = []
            elif person.pk == educators.get(key) or row.actor_id == educators.get(key):
                since.append(row)
        if since:
            news.append((rows[0].delivery, educators.get(key), since))
    return news


def changes(request):
    # The classes that somebody on the other side changed, newest first, and whether something could not be read. It is
    # told for as long as an offer not taken up is told. Nobody is told of a change they made themselves.
    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    try:
        with transaction.atomic():
            news = _news(person)
    except Exception as exc:
        log.error("Home could not read changes to this person's classes. %s", type(exc).__name__)
        return [], True

    def tell(item, name, at):
        run, educator, since = item
        current = head(run.starting_release.placement.introduced_in.curriculum)
        if current is None:
            return None
        circle, teaches, lo = current.owner, educator == person.pk, _organisation(run)
        if not teaches and person.pk not in _coordinators(circle.pk, at):
            return None
        said = {word for row in since for word in row.what.split(", ")}
        return since[-1].changed_at, {
            "by": "Your Circle Coordinator" if teaches else "The Educator",
            "title": run.cohort_ref or run.starting_release.definition.course_name,
            "what": ", ".join(word for word in ORDER if word in said), "organisation": name,
            "url": _class_url(lo.organism_id, circle.circle_uuid, run)
            if _opens(request.user, person, lo, circle, run, at) else None}

    return by_organisation(request, news, lambda item: _organisation(item[0]).organism_id, tell,
                           "changes to this person's classes")
