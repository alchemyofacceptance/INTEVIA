"""Education destinations. A request owns one admitted page and at most one command."""

from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import Error, IntegrityError, transaction
from django.forms import ChoiceField
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from core import education_access as access, education_forms as forms, library_document_picker as links
from core.cache import personal_response
from core.paging import page_list
from src.intevia.services import discussion, member_navigation
from src.intevia.services.organism_entitlement_service import S015EntitlementTechnicalFailure
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, require, standing
from src.intevia.services.education_course_service import EducationCourseError

HOME = "education_home"
ERRORS = {
    1: ("This page is unavailable", "We can’t open this address with your current access.", "Nothing has changed.", "Go back to Education and choose from the pages you can see.", "Your Organisation Coordinator can help with access."),
    2: ("Please sign in again", "Your sign-in has ended.", "This request was stopped before it could save anything.", "Sign in and check the page again.", "If you can’t sign in, contact INTEVIA support."),
    3: ("Check your answers", "Some details are missing or need changing.", "Nothing was saved.", "Choose a field below and correct it.", "If a choice is missing, ask your Circle Coordinator."),
    4: ("This has changed since you opened it", "Someone saved a newer version.", "Your changes haven’t been saved.", "Compare the two versions before trying again.", "Your Circle Coordinator can help you agree which changes to keep."),
    5: ("Course permissions changed", "Check which Circle can now manage this curriculum.", "Your course hasn’t been saved.", "Your work is still on the form.", "When your Circle has permission again, return to the form to review your work.", "Your Organisation Coordinator can help you contact the owning Circle."),
    6: ("We couldn’t open this page", "The service is unavailable.", "Nothing changed.", "Try again in a moment.", "If this continues, ask INTEVIA Support."),
    7: ("We couldn’t confirm the result", "The connection ended before we received an answer.", "Your change may have been saved.", "Check the current record before trying again.", "If you’re unsure, ask INTEVIA Support."),
    8: ("Please check this action again", "We couldn’t confirm this form is current.", "Nothing changed.", "Open the page again and review the action.", "If this happens again, ask INTEVIA Support."),
    9: ("You can no longer make this change", "Your access to manage these courses has changed.", "Nothing was saved.", "Go back to Courses to see what you can read.", "Your Organisation Coordinator can help with membership."),
}


def address(org, task="courses", **values):
    base = reverse("education_org", args=[org]) if task == "courses" else reverse("education_task", args=[org, task])
    query = urlencode({k: v for k, v in values.items() if v is not None})
    return base + ("?" + query if query else "")


FRAGMENTS = dict(enumerate(("", "authors-and-owners", "one-curriculum-and-its-circle",
    "why-another-circle-cannot-change-these-courses", "if-your-circle-wants-to-offer-a-course",
    "who-can-see-a-course", "if-the-owning-circle-closes-or-has-no-members",
    "if-your-circle-has-no-coordinator", "deleting-a-draft")))


def guide_link(org, section):
    fragment = FRAGMENTS.get(int(section[1]), "") if section and section[:2] in {
        "H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8"} else ""
    return address(org, "guide") + ("#" + fragment if fragment else "")


def refuse(request, n=1, page=None):
    org = getattr(getattr(request, "resolver_match", None), "kwargs", {}).get("org")
    card = ERRORS[n]
    actions = []
    if n == 2 and request.method != "POST":
        card = (*card[:2], "We haven’t shown any private details.", *card[3:])
    if n in (6, 8):
        actions.append(("Try again" if n == 6 else "Open page again", request.get_full_path(), "primary"))
    if n == 7:
        actions.append(("Check current record", page.record_url() if page else reverse(HOME), "primary"))
    if n == 9 and page:
        actions.append(("Courses", address(page.org), "primary"))
        if getattr(page, "latest", None):
            actions.append((f"View release {page.latest.number}", page.url("release", release=page.latest.reference), "secondary"))
    return render(request, "core/education.html", dict(title=card[0], error=card, actions=actions,
        guide=guide_link(org, "H3" if n == 9 else "H5") if org and n in (1, 9) else None,
        exit=reverse("shell") if n == 2 else reverse(HOME), expired=n == 2),
        status={1: 404, 2: 403, 6: 503, 7: 503}.get(n, 409))


class Page:
    def __init__(self, request, org, task):
        self.request, self.org, self.task = request, org, task
        self.user, self.q = request.user, request.GET
        self.data = request.POST if request.method == "POST" else None
        self.action = request.POST.get("do", "")
        self.context = dict(cards=[], actions=[], notices=[], catalog=True, catalogue_domains=True)
        access.resolve(self)
        self.binding = [str(self.actor.identity_id), self.actor.access_epoch, request.get_full_path()]
        if self.data is None:
            self.state = dict(request=str(uuid4()), new=str(uuid4()))
        else:
            binding, self.state = signing.loads(request.POST.get("ticket", ""), salt="education.task", max_age=86400)
            if self.binding != binding:
                raise signing.BadSignature()
        self.ref = UUID(self.state["request"])
        access.bind(self)
        self.state.setdefault("writer", self.writes)
        if self.data is None and self.writes:
            self.state["grant"] = str(self.drafts.grant)
        self.cancel = address(org)
        if self.course and task != "course":
            self.cancel = self.url("course")
            self.context["parent"] = (self.title, self.cancel)

    def url(self, task, **extra):
        return address(self.org, task, **(dict(circle=self.circle, group=self.group, course=self.course) | extra))

    def record_url(self):
        if self.task in ("ask", "ask-use", "question"):
            return address(self.org, "questions")
        if self.task in ("transfer", "ownership"):
            return address(self.org, "ownership")
        if self.task == "visibility":
            return self.url("visibility")
        if self.task == "enrol":
            return address(self.org, "join")
        if self.q.get("release") and self.task in ("offer", "withdraw-offer", "decline-offer", "appoint", "schedule", "class", "edit-class"):
            return self.url("teaching", release=self.q["release"])
        if self.task in ("start", "rename", "order"):
            return address(self.org, "manage", circle=self.circle)
        if self.course and self.task != "delete":
            route = {"write": "sessions", "erase": "sessions", "clear": "readings",
                     "readings": "readings", "prepare": "releases"}.get(self.task, "course")
            return self.url(route)
        return address(self.org, circle=self.circle)

    def button(self, label, url, style="secondary"):
        self.context["actions"].append((label, url, style))

    def card(self, title, line="", url=None, **values):
        self.context["cards"].append(dict(title=title, line=line, url=url, **values))

    def notice(self, title, *lines, tone="warning"):
        self.context["notices"].append((tone, title, lines))

    def form(self, fields, save, *, preview=False, danger=False, **initial):
        form = forms.Task(self, fields, initial)
        self.context.update(form=form, save=save, preview=preview, danger=danger)
        if self.data is not None and self.action in ("save", "preview", "confirm", "review"):
            if form.is_valid():
                return form.cleaned_data
            if any(err.code == "invalid_choice" for errors in form.errors.as_data().values() for err in errors):
                raise signing.BadSignature()
            self.context["error"] = ERRORS[3]
        return None

    def page(self, title, lead="", **values):
        if self.context.get("error") is ERRORS[3] and not self.missing_choice():
            self.context["error"] = ERRORS[3][:-1]
        if values.get("reapply") and title == "Compare versions":
            self.button("Compare versions", "#comparison")
        if self.task not in ("guide", "join", "enrol"):
            section = self.context.get("section") or {"delete": "H8", "visibility": "H5", "ownership": "H6",
                "transfer": "H6", "start": "H2", "options": "H2", "clear": "H1", "write": "H1",
                "reseat": "H7"}.get(self.task)
            self.context["guide"] = guide_link(self.org, section)
        self.context.update(title=title, lead=lead, cancel=self.cancel, **values)
        if self.data is None:
            require(not self.action)
        self.request._draft_revision = {k: self.state[k] for k in ("tip", "base", "expected", "head", "version", "predecessor")
                                        if k in self.state}
        # Retain only the choice already shown to this signed-in writer.
        if self.task in ("add", "edit") and self.context.get("form") and not values.get("resume"):
            label = self.context.get("educator_label")
            if label:
                self.state["shown_educator"] = [self.context["form"]["educator"].value(), label]
            else:
                self.state.pop("shown_educator", None)
        self.context["ticket"] = signing.dumps([self.binding, self.state], salt="education.task", compress=True)
        return render(self.request, "core/education.html", self.context)

    def missing_choice(self):
        # The last line of ERRORS[3] helps a person who chooses from a list that somebody else fills. It is not
        # said to a Circle Coordinator, who is that somebody, nor on a form that offers nothing to choose.
        form = self.context.get("form")
        lists = form is not None and any(isinstance(field, ChoiceField) for field in form.fields.values())
        return lists and not access.coordinates(self)

    def paginate(self, key="cards", label="courses"):
        result = page_list(list(self.context[key]), self.q, page_key="page", size_key="size", anchor="results", label=label)
        if result["page"] == 1 and result["pages"] > 1 and self.q.get("page", "").isascii() and self.q.get("page", "").isdigit():
            raw = self.q["page"].lstrip("0")
            if len(raw) > 9 or int(raw or "0") > result["pages"]:
                query = self.q.copy()
                query["page"] = str(result["pages"])
                result = page_list(list(self.context[key]), query, page_key="page", size_key="size", anchor="results", label=label)
        result["last"] = result["start"] + len(result["rows"])
        self.context.update(paging=result)
        self.context[key] = result["rows"]

    def done(self, target):
        response = HttpResponseRedirect(target, status=303)
        response._draft_saved = self.action in ("save", "confirm")
        return response


def entry(request):
    from core import public_course_pages
    from src.intevia.services import public_courses
    if not request.user.is_authenticated:
        return public_course_pages.catalogue(request)
    found, failed = access.memberships(request.user)
    choices = [dict(title=name, url=address(key)) for key, name in found]
    offers = public_courses.public_list()
    if offers:
        return public_course_pages.catalogue(request, offers=offers, organisations=choices, unread=failed)
    if failed and not found:
        return refuse(request, 6)
    if len(choices) == 1 and not failed:
        return HttpResponseRedirect(choices[0]["url"])
    paging = page_list(choices, request.GET, page_key="page", size_key="size", anchor="results", label="organisations")
    paging["last"] = paging["start"] + len(paging["rows"])
    return render(request, "core/education.html", dict(title="Education", cards=paging["rows"], paging=paging,
        organisations_unread=access.UNREAD if failed else "",
        lead="Choose an organisation to see its courses." if choices else "There are no public Courses to show now.",
        actions=[("Public Courses", reverse("public_courses"), "secondary")] if choices else [("Find an organisation", reverse("organisation_directory"), "primary"), ("Public Courses", reverse("public_courses"), "secondary")], exit=reverse("shell")))


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def screen(request, org=None, task="courses"):
    from core.education_courses import COURSES
    from core.education_lessons import LESSONS
    from core.education_collections import COLLECTIONS
    from core.education_contacts import CONTACTS
    from core.education_classes import CLASSES
    from core.education_enrolment import ENROLMENT
    page = None
    try:
        if not org:
            return entry(request)
        if not request.user.is_authenticated:
            return refuse(request, 2)
        with transaction.atomic():
            page = Page(request, org, task)
            handler = (COURSES | LESSONS | COLLECTIONS | CONTACTS | CLASSES | ENROLMENT)[task]
            if task in {"course", "release", "published", "ask", "ask-use", "edit", "delete", "versions",
                        *LESSONS, *COLLECTIONS, *CLASSES}:
                require(page.course)
            if task in {"rename", "order"}:
                require(page.group)
            if task == "visibility":
                require(page.circle and page.circle in page.circles)
            if task not in ("join", "enrol", "guide", "contact", "choose", "reseat", "educator", "courses", "manage", "ownership", "transfer", "options", "questions", "question",
                            "course", "release", "published", "ask", "usage", "ask-use", "visibility"):
                if (not page.scope and page.data is not None and page.state.get("writer")
                        and page.course and page.latest and not page.working):
                    # bind() found a currently admitted release independently of the old ticket.
                    return refuse(request, 9, page)
                require(page.scope)
                if page.data is not None and page.state.get("writer") and (
                        not page.writes or page.state.get("grant") != str(page.drafts.grant)):
                    if task in ("add", "edit"):
                        if page.writes and page.action == "restore":
                            # Rebind only on an explicit return. Never treat that
                            # action as a save or carry work into a different Circle.
                            page.state["grant"] = str(page.drafts.grant)
                            page.state["request"] = str(uuid4())
                            if task == "add":
                                page.state.pop("expected", None)
                                page.state.pop("destination", None)
                                page.state["new"] = str(uuid4())
                            result = handler(page)
                            standing("default", page.lo, page.actor, database_now())
                            return result
                        # No directory lookup after grant loss. Never trust a posted name.
                        if page.action == "remove-educator":
                            page.data = page.data.copy()
                            page.data["educator"] = ""
                            page.state.pop("shown_educator", None)
                        retained = []
                        selected = page.data.get("educator")
                        if selected:
                            key, label = page.state.get("shown_educator", (None, None))
                            if selected == str(page.actor.identity_id):
                                key, label = selected, (page.actor.display_name or "Member") + " (you)"
                            if selected == key:
                                retained.append((selected, label))
                            page.context["educator_label"] = label if retained else "Previously selected Educator"
                        fields = forms.definition(task == "edit", retained)
                        page.context["form"] = forms.Task(page, fields, {})
                        return page.page("Course permissions changed", error=ERRORS[5], save=None, resume=True)
                    return refuse(request, 8, page)
                if page.writes and page.data is not None:
                    require(page.state.get("grant") == str(page.drafts.grant))
                if not page.writes and task not in ("versions", "sessions", "lesson", "history", "readings",
                                                     "revisions", "releases", "removals"):
                    from core.education_courses import vacancy
                    vacancy(page, page.drafts, bool(page.course))
                    page.cancel = address(org)
                    return page.page("Courses", back="Back to courses", status_vacant=not page.drafts.has_coordinator)
            result = handler(page)
            standing("default", page.lo, page.actor, database_now())
            return result
    except IntegrityError:
        if page and page.data is not None:
            from core.education_messages import failed_save
            return failed_save(page)
        return refuse(request, 6)
    except S015EntitlementTechnicalFailure:
        return refuse(request, 6 if page else 1)
    except signing.BadSignature:
        return refuse(request, 8)
    except (CourseRefused, EducationCourseError, discussion.DiscussionRefused) as exc:
        if page and page.data is not None:
            from core.education_messages import failed_save, recovery
            kind = type(exc).__name__
            if kind in ("EducationCourseCrossEpochConflict", "EducationCourseIdempotencyCourseConflict",
                        "EducationCoursePayloadConflict", "EducationCourseIdentityConflict"):
                return refuse(request, 8, page)
            if kind == "EducationCourseLineageError":
                return failed_save(page)
            if kind == "EducationCourseStaleHeadConflict":
                return recovery(page, CourseRefused("The Course has changed."))
            return recovery(page, exc)
        return refuse(request)
    except (ObjectDoesNotExist, PermissionError, KeyError, ValueError, ValidationError):
        return refuse(request)
    except Error:
        return refuse(request, 7 if request.method == "POST" else 6, page)


@personal_response
@csrf_protect
@require_POST
def picker(request, org):
    try:
        with transaction.atomic():
            actor, owner, cut, _ = member_navigation._admitted_scope(request.user, org)
            from core.models import LivingOrganism
            lo = LivingOrganism.objects.get(pk=owner)
            standing("default", lo, actor, cut)
            key = salted_hmac("education.picker", f"{org}.{actor.identity_id}.{actor.access_epoch}", algorithm="sha256")
            response = links._choose(request.POST, dict(credential=request.user, organism_uuid=org, public=False,
                                                       glossary_available=True), key.hexdigest())
            standing("default", lo, actor, database_now())
            return response
    except (*links.PICKER_REFUSALS, PermissionError, CourseRefused):
        return links.reads.unavailable_response(request)
