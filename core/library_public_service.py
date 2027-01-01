"""The Library Circle's ServiceFlow activity; the exact edition is its subject."""
from django.db import transaction
from core import models, service_projects as flow
from src.intevia.services import library_public as public
from src.intevia.services.organism_command_support import _lock_actor
from src.intevia.services.clock import database_now


def record_for(activity):
    records = {"library-public-request": models.LibraryPublicRequest,
               "library-public-report": models.LibraryPublicReport}
    model = records.get(activity.about_kind)
    if model is None:
        return None
    return model.objects.filter(pk=activity.about_id, activity=activity).first()


def lock_review_homes(request, org, circle, project, activity):
    """Navigation takes the root lock. Register both homes in UUID order first."""
    one = models.ServiceProjectActivity.objects.filter(
        activity_uuid=activity, project__project_uuid=project, project__template_key=public.REVIEW_TEMPLATE,
        project__circle__circle_uuid=circle, project__living_organism__organism_id=org,
        project__living_organism__platform_root=True).first()
    if one is None:
        return
    record = record_for(one)
    if record is None:
        raise public.Refused()
    _lock_actor(database_alias="default", credential=request.user, unavailable=public.Refused)
    document = record.release.document if isinstance(record, models.LibraryPublicReport) else record.document
    public.lock_homes(document.organisation)


def allowed(activity, identity, record=None):
    if identity is None:
        return False
    try:
        if activity.project.circle_id != public.library_circle().pk or not flow.has_place(activity.project.circle, identity):
            return False
    except public.Refused:
        return False
    record = record if record is not None else record_for(activity)
    if isinstance(record, models.LibraryPublicReport):
        return True
    if not isinstance(record, models.LibraryPublicRequest):
        return False
    if identity.pk == record.requester_id:
        return False
    if not record.document.organisation.platform_root and public.position() == public.CLOSED:
        return False
    edition = public.published(record.document, None, database_now(), version_id=record.version_id)
    # Even when publication has ended, never show its old content. The requester
    # cannot review; the recorded author and publisher are checked before reading.
    if edition is None:
        from src.intevia.services.discussion import _rows
        witnesses = _rows("""SELECT actor_id FROM public.core_libdocumentpublicationfact
          WHERE version_id=%s AND kind='PUBLICATION'
          UNION SELECT author_id FROM public.core_libdocumentauthorclaim WHERE version_id=%s""",
          [record.version_id, record.version_id])
        return bool(witnesses) and identity.pk not in {r["actor_id"] for r in witnesses}
    return identity.pk not in (edition["author_id"], edition["publisher_id"])


class LibraryReview(flow.Template):
    key = public.REVIEW_TEMPLATE
    label = "Public Library documents"
    kept = True
    lapses = True

    def may_see(self, project, identity):
        activity = project.activities.first()
        return activity is not None and allowed(activity, identity)

    def may_work(self, activity, identity):
        return allowed(activity, identity)

    def may_hand(self, project, identity):
        return False

    def may_reopen(self, activity, identity):
        return False

    def found(self, activity):
        answer = activity.answers.get("decision")
        return {"sign_off": ("This version was signed off.",), "send_back": ("This version was sent back.",),
                "report_read": ("The report was read.",)}.get(answer, ())


flow.register(LibraryReview())


def review_context(activity, identity):
    record = record_for(activity)
    if not allowed(activity, identity, record):
        raise public.Refused()
    is_report = isinstance(record, models.LibraryPublicReport)
    document = record.release.document if is_report else record.document
    version = record.release.version_id if is_report else record.version_id
    edition = public.published(document, None, database_now(), version_id=version)
    digest = record.release.digest if is_report else record.digest
    if edition and (edition["digest"] != digest or public.scalar("SELECT public.lib_document_off_list(%s)", [document.pk])):
        edition = None
    active = activity.project.status != flow.Status.STOPPED and activity.status != flow.ActivityStatus.COMPLETE
    # The words are open to a Librarian while the organisation asks, and then while the sign-off stands. Withdrawn,
    # sent back, taken back or held, they are the members' again. The switch alone ends no sign-off.
    if edition and (is_report or not active or record.status != "PENDING"):
        release = record.release if is_report else models.LibraryPublicRelease.objects.filter(request=record).first()
        if release is None or not public.release_visible(release, database_now(), public.PAUSED):
            edition = None
    return {"record": record, "edition": edition, "report": is_report,
            "can_take": active and (not activity.holder_id or not flow.has_place(activity.project.circle, activity.holder)),
            "held": active and activity.holder_id == identity.pk,
            "shown": flow.mark(activity), "active": active}


@transaction.atomic
def act(request, activity):
    identity = _lock_actor(database_alias="default", credential=request.user, unavailable=public.Refused)
    record = record_for(activity)
    if record is None:
        raise public.Refused()
    document = record.release.document if isinstance(record, models.LibraryPublicReport) else record.document
    public.lock_homes(document.organisation)
    flow.lock(activity.project)
    activity.refresh_from_db()
    context = review_context(activity, identity)
    record, edition = context["record"], context["edition"]
    action = request.POST.get("do")
    if action == "take" and context["can_take"]:
        if request.POST.get("independent") != "yes" and not context["report"]:
            raise public.Refused()
        flow.take(activity, identity)
        return
    if action == "back" and context["held"]:
        flow.put_back(activity, identity)
        return
    if action != "answer" or not context["held"]:
        raise public.Refused()
    if request.POST.get("shown") != context["shown"]:
        raise public.Refused()
    at = database_now()
    decision = request.POST.get("decision")
    reason = request.POST.get("reason", "").strip()
    if len(reason) > 4000:
        raise public.Refused()
    if context["report"]:
        if decision != "report_read" or not reason or record.answered_at is not None:
            raise public.Refused()
        flow.complete(activity, identity, {"decision": decision}, shown=context["shown"])
        record.answer, record.answer_reason = decision, reason
        record.answered_by, record.answered_at = identity, at
        record.save(update_fields=["answer", "answer_reason", "answered_by", "answered_at"])
        return
    if (record.status != "PENDING" or request.POST.get("independent") != "yes"
            or decision not in ("sign_off", "send_back")):
        raise public.Refused()
    if decision == "sign_off":
        if (not edition or request.POST.get("digest") != record.digest or not public.eligible_document(document)
                or not public.continuously_entitled(document.organisation, record.requested_at, at)
                or public.privacy_held(record.version_id)):
            raise public.Refused()
        models.LibraryPublicRelease.objects.filter(document=document, ended_at__isnull=True).update(
            ended_at=at, ended_by=identity, end_reason="SUPERSEDED")
        models.LibraryPublicRelease.objects.create(document=document, version_id=record.version_id,
            request=record, approved_by=identity, approved_at=at, digest=record.digest)
        record.status = "APPROVED"
    else:
        if not reason:
            raise public.Refused()
        record.status = "RETURNED"
    flow.complete(activity, identity, {"decision": decision}, shown=context["shown"])
    record.answered_by, record.answered_at, record.reason = identity, at, reason
    record.save(update_fields=["status", "answered_by", "answered_at", "reason"])
