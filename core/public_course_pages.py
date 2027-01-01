"""Public Education pages. No organisation member navigation is borrowed."""
from django.contrib.auth.decorators import login_required
from django.db import Error, transaction
from django.shortcuts import redirect, render
from django.http import JsonResponse
from django.urls import NoReverseMatch, reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core import models
from core.cache import personal_response
from core.education_lessons import LABELS
from src.intevia.services import public_courses as courses, library_public
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, require
from src.intevia.services.education_release_reads import _committed


def unavailable(request):
    return render(request, "core/public_course.html", {"missing": True}, status=404)


def _demo_url():
    # 839's single navigation entrance checks the reader's own open demo,
    # redirects there if one exists, otherwise opens its founding form.
    # This is not a step-witness interface. Do not guess another route.
    try:
        return reverse("demo-start")
    except NoReverseMatch:  # the two directions are not joined yet
        return ""


def _lesson_context(data, position):
    text = data["sessions"][position - 1]["text"]
    release = models.CourseRelease.objects.select_related(
        "placement__introduced_in__curriculum__organisation").get(reference=data["release"])
    from src.intevia.services.board_course_source import course_key
    board = data["course"] == course_key(release.placement.introduced_in.curriculum.organisation.organism_id)
    step = courses.rules_for(release).get(position)
    words = courses.STEP_WORDS.get(step)
    from core.founding.progress import import_open
    return dict(position=position, total=len(data["sessions"]), next_position=position+1,
                import_paused=board and step == "constitution_imported" and not import_open(),
        title=text["title"], course_title=data["text"]["title"], step=words[0] if words else None,
        step_done=words[1] if words else "You marked it done", demo_url=_demo_url(),
        body=text["teaching_text"], demo_act=text.get("demo_act"), lesson_ending=text.get("lesson_ending"), parts=[(label, text[key]) for key, label in LABELS
                                            if key != "teaching_text" and not (board and key == "objective") and text[key]])


def _display(data):
    row = models.CourseRelease.objects.get(reference=data["release"])
    rules = courses.rules_for(row)
    return [{"position": n, "title": lesson["text"]["title"], "step": courses.STEP_LABELS.get(rules.get(n))}
            for n, lesson in enumerate(data["sessions"], 1)]


@transaction.atomic
def _reading(data):
    # The Library reads the organisation's name beside each document, and a name is read inside a transaction alone.
    result = []
    for item in data["readings"]:
        row = next(library_public.visitor_rows(key=item["document"]), None)
        if row:
            result.append({"title": row["title"], "key": row["document_key"], "number": row["version_number"],
                           "level": item["level"].title()})
    return result


def _context(data):
    return dict(data=data, lessons=_display(data), readings=_reading(data))


def catalogue(request, *, offers=None, organisations=(), unread=False):
    if offers is None:
        offers = courses.public_list()
    return render(request, "core/public_course.html", {"catalogue": True,
        "offers": [dict(offer=offer, **_context(data)) for offer, data in offers],
        "organisations": organisations, "unread": unread})


@personal_response
@require_safe
def public_catalogue(request):
    return catalogue(request)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def invitation(request, offer):
    data = courses.public_read(offer, formatted=True)
    if not data:
        return unavailable(request)
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect(reverse("login") + "?next=" + reverse("public_course_offer", args=[offer]))
        if getattr(request, "intevia_identity", None) is None or request.POST.get("action") != "take":
            return unavailable(request)
        try:
            row = courses.take(credential=request.user, offer=offer)
        except CourseRefused:
            return unavailable(request)
        return redirect("public_course_taking", taking=row.pk)
    if request.method == "GET":
        row = _read_own_offer(request, offer)
        if row:
            return redirect("public_course_taking", taking=row.pk)
    return render(request, "core/public_course.html", dict(_context(data), invitation=offer, notice=courses.NOTICE))


@personal_response
@require_safe
def public_lesson(request, offer, position):
    data = courses.public_read(offer, formatted=True)
    if not data or not 1 <= position <= len(data["sessions"]):
        return unavailable(request)
    # A signed-in learner following the public address is taken to their
    # own lesson; anonymous readers and non-takers see the public lesson.
    row = _read_own_offer(request, offer) if request.method == "GET" else None
    if row:
        return redirect("public_course_taking_lesson", taking=row.pk, position=position)
    return render(request, "core/public_course.html", dict(public_lesson=offer, **_lesson_context(data, position)))


def _read_own_offer(request, offer):
    identity = getattr(request, "intevia_identity", None)
    if identity is None or not request.user.is_authenticated:
        return None
    release = models.PublicCourseOffer.objects.filter(pk=offer).values_list("release_id", flat=True).first()
    row = courses.continuing_taking(identity, release) if release is not None else None
    if row is None:
        return None
    try:
        return courses.refresh_steps(credential=request.user, taking=row.pk)
    except CourseRefused:
        return None
    except Error:
        # An optional public read must still be readable if refresh fails.
        return row


def _owned(request, taking):
    require(getattr(request, "intevia_identity", None) is not None)
    return courses.owned(credential=request.user, taking=taking)


def _up_to_date(request, row):
    if request.method != "GET" or row.ended_at:
        return row, False
    try:
        return courses.refresh_steps(credential=request.user, taking=row.pk), False
    except Error:
        return row, True


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def taking(request, taking):
    try:
        row = _owned(request, taking)
        row, refresh_failed = _up_to_date(request, row)
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "leave":
                courses.leave(credential=request.user, taking=taking)
            elif action == "check":
                courses.refresh_steps(credential=request.user, taking=taking)
            else:
                return unavailable(request)
            return redirect("public_course_taking", taking=taking)
    except CourseRefused:
        return unavailable(request)
    data = courses.taking_text(row, formatted=True)
    context = _context(data) if data else {}
    completed = courses.lesson_progress(row)
    for lesson in context.get("lessons", []):
        lesson["done"] = completed.get(lesson["position"])
    again = (models.PublicCourseOffer.objects.filter(release=row.offer.release, closed_at__isnull=True).first()
             if row.end_kind == "LEFT" and data and not courses.continuing_taking(row.learner, row.offer.release) else None)
    return render(request, "core/public_course.html", dict(context, taking=row, again=again,
        refresh_failed=refresh_failed, has_steps=bool(courses.rules_for(row.offer.release)), title=row.offer.release.definition.course_name,
        count=len(completed), total=row.offer.release.size))


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def taking_lesson(request, taking, position):
    try:
        row = _owned(request, taking)
        row, refresh_failed = _up_to_date(request, row)
        data = courses.taking_text(row, formatted=True)
        require(data and 1 <= position <= len(data["sessions"]))
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "done":
                courses.mark_done(credential=request.user, taking=taking, position=position)
            elif action == "check":
                courses.refresh_steps(credential=request.user, taking=taking)
            else:
                return unavailable(request)
            return redirect("public_course_taking_lesson", taking=taking, position=position)
    except CourseRefused:
        return unavailable(request)
    return render(request, "core/public_course.html", dict(own_lesson=row, refresh_failed=refresh_failed,
        done=row.progress.filter(lesson__position=position).first(), **_lesson_context(data, position)))


def founder_page(request, row):
    actor = getattr(request, "intevia_identity", None)
    home = row.placement.introduced_in.curriculum.organisation
    return bool(actor and request.user.is_authenticated and actor.credential_id == request.user.pk
                and library_public.founder(actor, home, database_now()))


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def manage(request, reference):
    row = _committed(models.CourseRelease.objects).filter(reference=reference).first()
    if row is None or not founder_page(request, row):
        return unavailable(request)
    current = models.PublicCourseOffer.objects.filter(placement=row.placement, closed_at__isnull=True).first()
    error = ""
    if request.method == "POST":
        try:
            if request.POST.get("action") == "open":
                fields = {int(key[5:]): value for key, value in request.POST.items()
                          if key.startswith("step_") and key[5:].isdigit() and value}
                configured = any(key.startswith("step_") for key in request.POST)
                courses.open_offer(credential=request.user, reference=reference, steps=fields if configured else None)
            elif request.POST.get("action") == "close":
                require(current and current.release_id == row.pk and str(current.pk) == request.POST.get("offer"))
                courses.close_offer(credential=request.user, offer=current.pk)
            else:
                return unavailable(request)
            return redirect("public_course_manage", reference=reference)
        except CourseRefused as exc:
            error = str(exc)
        except Error:
            error = "We couldn’t confirm that change. Open this page again."
    if not error:
        try:
            with transaction.atomic():
                courses.composition(row)
        except CourseRefused as exc:
            error = str(exc)
    rules = courses.rules_for(row)
    choices = [dict(position=item.position, title=item.version.body.title,
                    step=courses.STEP_LABELS.get(rules.get(item.position)))
               for item in row.items.select_related("version__body").order_by("position")]
    return render(request, "core/public_course.html", dict(manage=row, current=current,
        locked=models.PublicCourseOffer.objects.filter(release=row).exists() or bool(rules), choices=choices,
        step_labels=courses.STEP_LABELS.items(), same=bool(current and current.release_id == row.pk),
        error=error), status=409 if error else 200)


@personal_response
@login_required(login_url="login")
@require_safe
def learners(request, reference):
    try:
        require(getattr(request, "intevia_identity", None) is not None)
        facts = courses.report(credential=request.user, reference=reference, query=request.GET)
    except CourseRefused:
        return unavailable(request)
    return render(request, "core/public_course.html", {"report": facts})


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def progress(request, course):
    try:
        require(getattr(request, "intevia_identity", None) is not None)
        facts = courses.progress_for(credential=request.user, course=course, check=request.method != "HEAD")
    except CourseRefused:
        return JsonResponse({"unavailable": True}, status=404)
    except Error:
        return JsonResponse({"unavailable": True}, status=503)
    return JsonResponse(facts)
