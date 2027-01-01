"""One invitation per founder. The public Course and its progress belong to direction 845."""
from dataclasses import dataclass

from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from core.cache import personal_response


@dataclass(frozen=True)
class Course:
    url: str
    begun: bool
    total: int
    done: int
    next_lesson: int | None = None


def course_for(person):
    """Find the accessible, demonstration-linked public Course for this learner.

    Use the Course's own read and progress boundaries; never pick a random
    release if the Founder has opened more than one demonstration Course.
    """
    from django.urls import reverse
    from core import models
    from src.intevia.services import public_courses as courses
    from src.intevia.services.education_circle_authority import CourseRefused

    if not isinstance(person, models.Identity) or person.pk is None:
        return None
    try:
        with transaction.atomic():
            actor = courses._actor(person.credential)
            if (actor.pk, actor.identity_id) != (person.pk, person.identity_id):
                return None
            linked = models.PublicCourseLessonRule.objects.values("lesson__release_id")
            own = models.PublicCourseTaking.objects.filter(
                learner=actor, offer__release_id__in=linked).exclude(end_kind="LEFT")
            readable = [row for row in own.order_by("-begun_at", "pk")
                        if courses.taking_text(row) is not None]
            if readable:
                if len({row.offer.placement.course_id for row in readable}) != 1:
                    return None
                row = courses.owned(credential=actor.credential, taking=readable[0].pk)
                facts = courses.progress_of(row)
                if not facts["begun"] or (facts["next"] is None and facts["done"] != facts["total"]):
                    return None
                url = (reverse("public_course_taking_lesson", args=[row.pk, facts["next"]])
                       if facts["next"] else reverse("public_course_taking", args=[row.pk]))
                return Course(url, True, facts["total"], facts["done"], facts["next"])
            invites = [offer for offer, data in courses.public_list()
                       if courses.rules_for(offer.release)]
            # A learner who left this exact offer cannot take it a second time.
            invites = [offer for offer in invites if not models.PublicCourseTaking.objects.filter(
                learner=actor, offer=offer).exists()]
            if len(invites) != 1:
                return None
            offer = invites[0]
            return Course(reverse("public_course_offer", args=[offer.pk]), False, offer.release.size, 0)
    except CourseRefused:
        return None


def destination(request):
    course = course_for(request.intevia_identity)
    if course is None:
        return None
    if (not course.url.startswith("/") or course.url.startswith("//") or chr(92) in course.url
            or not 0 <= course.done <= course.total or not course.total
            or (not course.begun and course.done)):
        return None
    if not course.begun:
        label = "Start the Course"
    elif course.done == course.total:
        label = "Review the Course"
    else:
        following = course.next_lesson if course.next_lesson is not None else course.done + 1
        if not 1 <= following <= course.total:
            return None
        label = f"Go on with lesson {following}"
    return dict(url=course.url, label=label, begun=course.begun, total=course.total, done=course.done)


def invitation(request):
    if not getattr(request, "demonstration_key", None):
        return None
    with transaction.atomic(), connection.cursor() as cur:
        details = destination(request)
        if not details:
            return None
        cur.execute("SELECT FROM demo_course_hidden WHERE founder=%s", [request.intevia_identity.pk])
        return dict(**details, hidden=cur.fetchone() is not None)


@personal_response
@login_required(login_url="login")
@require_POST
def preference(request, org):
    if getattr(request, "demonstration_key", None) != org:
        raise Http404
    with transaction.atomic(), connection.cursor() as cur:
        person = request.intevia_identity.pk
        cur.execute("SELECT FROM demo_room d JOIN core_livingorganism l ON l.id=d.org "
                    "WHERE l.organism_id=%s AND d.founder=%s AND d.closed IS NULL FOR UPDATE OF d", [org, person])
        if cur.fetchone() is None or not destination(request):
            raise Http404
        choice = request.POST.getlist("learn")
        if choice == ["hide"]:
            cur.execute("INSERT INTO demo_course_hidden(founder) VALUES (%s) ON CONFLICT DO NOTHING", [person])
        elif choice == ["show"]:
            cur.execute("DELETE FROM demo_course_hidden WHERE founder=%s", [person])
        else:
            raise Http404
    return redirect("organisation_home", org=org)
