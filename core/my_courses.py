"""My Courses: a person's own Course takings, under You."""
from datetime import date
import logging
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.db import Error
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core.cache import personal_response
from core.education_classes import class_times, titles
from core.education_lessons import LABELS
from core.paging import page_list
from src.intevia.services import education_delivery_mode as mode, education_my_courses as reads
from src.intevia.services import education_personal_dates as dates
from src.intevia.services.education_circle_authority import CourseRefused, LearnerScope

_log = logging.getLogger(__name__)


def listing(request):
    """The groups for the Education tab of You, or None when they could not be read."""
    identity = getattr(request, "intevia_identity", None)
    if identity is None:
        return []
    try:
        cards = list(reads.my_takings(identity))
        # A card INTEVIA cannot show opens one request for that enrolment, however often the page is looked at (C1-1337).
        from core import support
        request.support_told = {card.taking for card in cards if not card.shown and support.unshowable_record(
            "enrolment", card.taking, "Its Course or its organisation could not be confirmed")}
        from core import models
        from src.intevia.services import public_courses
        from datetime import UTC
        for row in models.PublicCourseTaking.objects.filter(learner=identity).select_related(
                "offer__release__definition").order_by("-begun_at"):
            if not row.ended_at and request.method == "GET":
                try:
                    row = public_courses.refresh_steps(credential=request.user, taking=row.pk)
                except (Error, CourseRefused):
                    # Keep other courses readable and show that this record could
                    # not be refreshed; do not claim any unwitnessed lesson.
                    _log.warning("A public Course's demonstration progress could not be checked.")
                    request.public_course_refresh_failed = True
            status = {"": "Live", "LEFT": "Left", "FINISHED": "Finished"}[row.end_kind]
            cards.append(reads.Card(row.pk, "INTEVIA", row.offer.release.definition.course_name, status,
                "Began" if not row.ended_at else status + " on", (row.ended_at or row.begun_at).astimezone(UTC).date(),
                f"Self-led · Public Course · {row.offer.release.size} lesson{'s' if row.offer.release.size != 1 else ''}", True, public=True))
        return reads.grouped(sorted(cards, key=lambda card: card.status != "Live"))
    except Exception as error:  # the page stays; the list says it could not load
        _log.error("My Courses could not load (%s). Try the page again later.", type(error).__name__)
        return None


def _unavailable(request):
    _log.warning("My Courses refused. Enrolment unavailable in the person's own scope. Reopen My Courses.")
    return render(request, "core/my_course.html", {"missing": True, "courses_url": courses_url()}, status=404)


def courses_url():
    return reverse("f0-you") + "?tab=education"


def _own(request, taking):
    """This person's own taking as a card, or the response that refuses it."""
    identity = getattr(request, "intevia_identity", None)
    try:
        cards = reads.my_takings(identity, only=taking) if identity is not None else []
    except Exception as error:
        _log.error("An enrolment could not load (%s). Try My Courses again later.", type(error).__name__)
        return None, render(request, "core/my_course.html", {"failed": True, "courses_url": courses_url()}, status=503)
    if not cards or not cards[0].shown:
        return None, _unavailable(request)
    return cards[0], None


@personal_response
@login_required(login_url="login")
@require_safe
def course(request, taking):
    card, refused = _own(request, taking)
    if refused:
        return refused
    text = reads.course_text(card, request.user)
    context = {"card": card, "courses_url": courses_url(), "accepted": card.row.consent_text, "text": text}
    if text:
        from core.object_discussion import learner_course
        context["talk"] = learner_course(request, card, text)
        context["about"] = [(label, text["text"][key]) for label, key in (
            ("About this course", "description"), ("Learning objectives", "objectives"), ("Who it’s for", "audience"))
            if text["text"][key]]
        context["sessions"] = [dict(position=n, title=lesson["text"]["title"], number=lesson["number"])
                               for n, lesson in enumerate(text["sessions"], 1)]
    if card.state.mode == mode.LED:
        # The class's own dates, in order. The Session's name only where this learner may read the Course's text.
        titled = {item: name for item, name in titles(card.row.accepted_release)} if text else {}
        context["classes"] = [dict(number=n, title=titled.get(item), start=start, end=end, zone=zone)
                              for n, (item, start, end, zone) in enumerate(class_times(card.row.delivery), 1)]
    context["reading"] = reads.signed_reading(card, request.user, text["sessions"] if text else ())
    context.update(choices=reads.choices(card), state=card.state, steps=reads.own_steps(card, request.intevia_identity),
                   again=card.status != "Live" and card.row.membership.state == "ACTIVE",
                   organisation_key=card.row.membership.living_organism.organism_id,
                   question=reads.QUESTION, answer=reads.my_answer(card))
    return render(request, "core/my_course.html", context)


@personal_response
@login_required(login_url="login")
@require_safe
def session(request, taking, position):
    card, refused = _own(request, taking)
    if refused:
        return refused
    text = reads.course_text(card, request.user)
    if not text or not 1 <= position <= len(text["sessions"]):
        return _unavailable(request)
    lesson = text["sessions"][position - 1]
    return render(request, "core/my_course_session.html", {
        "card": card, "courses_url": courses_url(), "position": position, "title": lesson["text"]["title"],
        "number": lesson["number"], "parts": [(label, lesson["text"][key]) for key, label in LABELS if lesson["text"][key]],
    })


_CHANGES = {
    "move": ("Move my expected end", "Save the new date", False),
    "final": ("Choose my final day", "Save my final day", False),
    "finish": ("Mark this Course finished", "Mark finished", False),
    "withdraw": ("Withdraw from this Course", "Withdraw", True),
}


def _run(request, card, action):
    """Send the learner's request to the dates commands. They hold every rule, and their refusal is shown as it is."""
    state, row = card.state, card.row
    scope = LearnerScope(request.user, request.intevia_identity.identity_id, request.intevia_identity.access_epoch,
                         row.membership.living_organism.organism_id)
    key, said = UUID(request.POST.get("request", "")), request.POST.get("confirm") == "yes"
    if action == "withdraw":
        return dates.withdraw(scope=scope, taking=row.pk, request=key, confirmed=said, csrf_checked=True)
    prior = dict(prior_phase=request.POST.get("phase", ""), prior_day=date.fromisoformat(request.POST.get("day", "")))
    if action == "finish":
        return dates.mark_finished(scope=scope, taking=row.pk, request=key, confirmed=said, csrf_checked=True, **prior)
    chosen = date.fromisoformat(request.POST.get("chosen_on", ""))
    if action == "move":
        return dates.move_expected(scope=scope, taking=row.pk, request=key, chosen_on=chosen, csrf_checked=True, **prior)
    return dates.choose_final(scope=scope, taking=row.pk, request=key, chosen_on=chosen, csrf_checked=True,
                              shortening_confirmed=request.POST.get("sooner") == "yes", **prior)


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def change(request, taking, action):
    card, refused = _own(request, taking)
    if refused:
        return refused
    if action not in _CHANGES:
        return _unavailable(request)
    title, label, danger = _CHANGES[action]
    context = {"card": card, "courses_url": courses_url(), "action": action, "title": title, "label": label,
               "danger": danger, "state": card.state, "request_key": uuid4(), "allowed": reads.choices(card).get(action)}
    status = 200
    if request.method == "POST":
        try:
            if action in ("finish", "withdraw") and request.POST.get("confirm") != "yes":
                raise CourseRefused("Tick the box to confirm. Nothing has changed.")
            _run(request, card, action)
            return redirect("my_course", taking=taking)
        except CourseRefused as error:  # never a ValueError: a refusal is always shown in its own words
            context["refusal"] = str(error) or "We couldn’t make this change. Nothing has changed."
        except ValueError:
            context["refusal"] = "Check the date, then try again. Nothing has changed."
        _log.warning("My Courses change refused. %s Check the Course page and try again.", context["refusal"])
        status = 400
    return render(request, "core/my_course_change.html", context, status=status)


@personal_response
@login_required(login_url="login")
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def evaluation(request, taking):
    card, refused = _own(request, taking)
    if refused:
        return refused
    context = {"card": card, "courses_url": courses_url(), "question": reads.QUESTION, "limit": reads.ANSWER_LIMIT,
               "answer": reads.my_answer(card), "open": card.status == "Ended"}
    status = 200
    if request.method == "POST":
        try:
            # The Circle the page named travels with the answer. The press is judged by what the learner was shown.
            reads.save_answer(card, request.POST.get("answer", ""), shown=request.POST.get("readers", ""))
            return redirect("my_course", taking=taking)
        except CourseRefused as error:
            context.update(refusal=[str(error)], typed=request.POST.get("answer", ""), answer=reads.my_answer(card))
            _log.warning("Course evaluation not saved. %s Nothing has changed.", error)
            status = 400
    if context["open"] and not context["answer"]:
        try:
            context["readers"] = reads.readers(card)
        except Exception as error:
            # Without the Circle's name the learner cannot be told who reads. The question is not asked.
            _log.warning("The Circle that owns the Course could not be read (%s). The question is not asked.",
                         type(error).__name__)
        if status != 200 and context.get("readers") and str(context["readers"].circle) != request.POST.get("readers", ""):
            context["refusal"] = ["Your answer was not saved. Your words are below.",
                                  f"This Course now belongs to {context['readers'].name}.", *context["refusal"]]
    return render(request, "core/my_course_evaluation.html", context, status=status)


@personal_response
@login_required(login_url="login")
@require_safe
def answers(request, release):
    try:
        found = reads.course_answers(getattr(request, "intevia_identity", None), release)
    except Exception as error:
        _log.warning("Course answers refused (%s). Only those who teach this Course can read them.", type(error).__name__)
        return render(request, "core/course_answers.html", {"refused": True}, status=404)
    page = {"page": request.GET.get("page", "1")}
    found["paging"] = page_list(found.pop("answers"), page, page_key="page", size_key="size", anchor="answers", label="answers")
    return render(request, "core/course_answers.html", found)
