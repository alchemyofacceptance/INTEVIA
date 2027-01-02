"""Public display is separate from member publication; the root switch is not a sign-off."""
from django.db import connection, transaction
from core import models
from core.session import SESSION_SECOND_STEP_KEY
from src.intevia.services.clock import database_now
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism

CAPABILITY = "LIBRARY_PUBLIC_DOCUMENTS"


class Refused(ValueError):
    pass


def scalar(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone()[0]


CLOSED, OPEN, PAUSED = "CLOSED", "OPEN", "PAUSED"


def position():
    """Single source of truth for public display and intake (root is exempt)."""
    result = scalar("SELECT public.library_public_position()")
    return result if result in (OPEN, PAUSED) else CLOSED


def enabled():
    return position() in (OPEN, PAUSED)


def accepting():
    return position() == OPEN


def root():
    try:
        return models.LivingOrganism.objects.get(platform_root=True)
    except (models.LivingOrganism.DoesNotExist, models.LivingOrganism.MultipleObjectsReturned):
        raise Refused() from None


def founder(actor, home, at):
    return bool(home.platform_root and scalar("SELECT public.r_founder_office(%s,%s,%s,%s)",
                                               (home.pk, actor.pk, at, at)))


def switch_actor(request, home, *, lock=False):
    """Use the same second-step session proof as IdentityAccessMiddleware."""
    if not home.platform_root or not request.user.is_authenticated:
        raise Refused()
    if lock:
        actor = _lock_actor(database_alias="default", credential=request.user, unavailable=Refused)
    else:
        actor = getattr(request, "intevia_identity", None)
    if actor is None or actor.credential_id != request.user.pk or actor.access_state != models.Identity.AccessState.ACTIVE:
        raise Refused()
    steps = models.SecondStep.objects.filter(identity=actor, sealed__isnull=False, session_tag__isnull=False)
    if lock:
        steps = steps.select_for_update(no_key=True)
    tag = steps.values_list("session_tag", flat=True).first()
    if tag is None or request.session.get(SESSION_SECOND_STEP_KEY) != str(tag):
        raise Refused()
    if lock:
        _lock_registered_organism("default", home.organism_id)
    if not founder(actor, home, database_now()):
        raise Refused()
    return actor


def switch_offered(request, org):
    home = models.LivingOrganism.objects.filter(platform_root=True, organism_id=org).first()
    if home is None:
        return False
    try:
        switch_actor(request, home)
    except Refused:
        return False
    return True


def switch_state(request, org):
    home = models.LivingOrganism.objects.filter(platform_root=True, organism_id=org).first()
    if home is None:
        raise Refused()
    switch_actor(request, home)
    latest = models.LibraryPublicSwitch.objects.order_by("-pk").first()
    current = position()
    if current != (latest.position if latest else CLOSED):
        raise Refused()
    return home, current, latest


@transaction.atomic
def change_switch(request, org, predecessor, choice):
    home = models.LivingOrganism.objects.filter(platform_root=True, organism_id=org).first()
    if home is None or choice not in (CLOSED, OPEN, PAUSED):
        raise Refused()
    actor = switch_actor(request, home, lock=True)
    latest = models.LibraryPublicSwitch.objects.order_by("-pk").first()
    if predecessor != (str(latest.pk) if latest else ""):
        raise Refused()
    if choice == position():
        raise Refused()
    models.LibraryPublicSwitch.objects.create(actor=actor, position=choice, recorded_at=database_now())


DECLARATION = (
    "I confirm that the author and source shown above are correct.",
    "I have the right to share this exact version publicly worldwide.",
    "I have lawful authority to share any personal information in it.",
)
REVIEW_TEMPLATE = "library-public"


def coordinator(actor, home, at):
    if actor is None or actor.access_state != models.Identity.AccessState.ACTIVE:
        return False
    if home.platform_root:
        if founder(actor, home, at):
            return True
        return bool(scalar("""SELECT public.lib_document_source(%s,%s,%s,%s)->>'route'='COORDINATOR_ROUTE'""",
                           (home.pk, actor.pk, at, at)))
    return bool(scalar(
        """SELECT public.disc_member_state(%s,%s,%s)='ACTIVE'
                  AND public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL""",
        (home.pk, actor.pk, at, home.pk, actor.pk, at, at)))


def entitlement(home, at):
    from src.intevia.services.organism_entitlement_service import entitlement_effective
    return home.platform_root or entitlement_effective(home.organism_id, CAPABILITY, at=at)


def continuously_entitled(home, start, at):
    """The union of actual grant intervals must cover the whole period, not merely today."""
    if home.platform_root:
        return True
    if at < start or not entitlement(home, at):
        return False
    # Same derived-capability rule as 0395 and the paid grace of 0046.
    return bool(scalar("""
        SELECT COALESCE(range_agg(tstzrange(e.effective_at,
             CASE WHEN e.source='PAID' THEN e.effective_until + interval '7 days'
                  ELSE e.effective_until END, '[)')) @> tstzrange(%s,%s,'[]'), false)
        FROM public.core_organismentitlement e
        WHERE e.living_organism_id=%s AND e.effective_at<=%s AND
          (e.capabilities ? %s OR
           (e.capabilities ?| %s::text[] AND EXISTS (
             SELECT FROM public.core_organismentitlementevent g
              WHERE g.entitlement_id=e.id AND g.sequence=1 AND g.event_type='GRANTED')))
        """, (start, at, home.pk, at, CAPABILITY, list(models.SE_ENTITLEMENT_CAPABILITY_CODES))))


def library_circle():
    """The certified initial root inventory, not a name search in editable Circle labels."""
    home = root()
    batch = models.RootCircleBatch.objects.filter(living_organism=home).first()
    if batch is None:
        raise Refused()
    ids = [r.get("circle_uuid") for r in batch.circles if r.get("name") == "INTEVIA Library"]
    if len(ids) != 1:
        raise Refused()
    circle = models.Circle.objects.filter(parent_organism=home, circle_uuid=ids[0]).first()
    if circle is None:
        raise Refused()
    return circle


def lock_homes(home):
    """Use the common ordered organism lock; the root also serialises intake against the switch."""
    ids = list(models.LivingOrganism.objects.filter(platform_root=True).values_list("organism_id", flat=True))
    if len(ids) != 1:
        raise Refused()
    if home.organism_id not in ids:
        ids.append(home.organism_id)
    scalar("SELECT public.s015_lock_organisms(%s::uuid[])", (ids,))


def actor_for(request, home, *, lock=False):
    if not request.user.is_authenticated:
        raise Refused()
    actor = (_lock_actor(database_alias="default", credential=request.user, unavailable=Refused) if lock
             else getattr(request, "intevia_identity", None))
    if actor is None or actor.credential_id != request.user.pk:
        raise Refused()
    if lock:
        lock_homes(home)
    at = database_now()
    if not coordinator(actor, home, at):
        raise Refused()
    return actor, at


def published(document, number, at, *, version_id=None):
    """Only a complete edition and its exact immutable record, never the draft tip."""
    from src.intevia.services.discussion import _rows
    rows = _rows("""
      SELECT d.document_key, d.resource_id AS document_id, v.version_id, v.title, v.author_credit,
             v.source, v.grammar, v.digest, r.content, pub.actor_id AS publisher_id,
             claim.author_id, claim.declaration_kind, t.occurred_at AS published_at, e.number AS version_number
        FROM public.core_librarydocument d
        JOIN public.core_libraryresource resource ON resource.id=d.resource_id
        JOIN public.core_librarydocumentversion v ON v.document_id=d.resource_id
        JOIN public.core_libraryresourceversion r ON r.id=v.version_id
        JOIN public.core_libdocumentauthorclaim claim ON claim.version_id=v.version_id
        JOIN public.core_libdocumentpublicationfact pub ON pub.version_id=v.version_id AND pub.kind='PUBLICATION'
        JOIN public.core_libraryresourcetransition t ON t.id=pub.transition_id
        JOIN LATERAL public.lib_document_editions(d.resource_id) e ON e.version_id=v.version_id
       WHERE d.resource_id=%s AND (%s::integer IS NULL OR e.number=%s)
           AND (%s::bigint IS NULL OR v.version_id=%s)
           AND resource.state IN ('draft','published') AND resource.archived_at IS NULL
           AND pub.received_at<=%s AND pub.effective_at<=%s AND pub.recorded_at<=%s
           AND public.lib_document_publication_complete(t)
       ORDER BY e.number DESC LIMIT 1
    """, [document.pk, number, number, version_id, version_id, at, at, at])
    return rows[0] if rows else None


def eligible_document(document):
    # Match the member document reader's standing rule; a Circle needs its
    # own probationary category and the organisation's probation opening.
    if document.owning_circle_id is None:
        return True
    at = database_now()
    return bool(scalar("""SELECT EXISTS(
      SELECT FROM public.core_circle c
      JOIN public.core_circlestateevent birth ON birth.circle_id=c.id AND birth.sequence=1
      JOIN public.core_discboard b ON b.circle_id=c.id AND b.organism_id=c.parent_organism_id
      JOIN public.disc_categories cat ON cat.board_uuid=b.board_uuid
      WHERE c.id=%s AND c.parent_organism_id=%s
        AND birth.received_at<=%s AND birth.effective_at<=%s AND birth.recorded_at<=%s
        AND public.s015_fold_effective_state('core_circle',c.id,%s,%s)='ACTIVE'
        AND public.disc_probation_open(c.parent_organism_id,%s)
        AND cat.access_level='PROBATIONARY')""",
        (document.owning_circle_id, document.organisation_id, at, at, at, at, at, at)))


def release_visible(release, at, mode=None):
    """Every public read uses this, including the slowdown's conditional promise."""
    home = release.document.organisation
    mode = position() if mode is None else mode
    if (release.approved_at > at or release.ended_at is not None or privacy_held(release.version_id)
            or scalar("SELECT public.lib_document_off_list(%s)", [release.document_id])
            or (not home.platform_root and mode not in (OPEN, PAUSED))):
        return False
    if not home.platform_root and (not eligible_document(release.document) or
                                    not continuously_entitled(home, release.approved_at, at)):
        return False
    row = published(release.document, None, at, version_id=release.version_id)
    return bool(row and row["digest"] == release.digest)


def slowdown_facts(home, at):
    pending = models.LibraryPublicRequest.objects.filter(document__organisation=home, status="PENDING").exists()
    releases = models.LibraryPublicRelease.objects.filter(document__organisation=home, ended_at__isnull=True
        ).select_related("document__organisation")
    return {"pending": pending, "public": any(release_visible(r, at, PAUSED) for r in releases)}


def document_at(org, key):
    document = models.LibraryDocument.objects.select_related("organisation").filter(
        organisation__organism_id=org, document_key=key).first()
    if document is None:
        raise Refused()
    return document


@transaction.atomic
def request_context(request, document, number):
    home = document.organisation
    actor, at = actor_for(request, home)
    off_list = scalar("SELECT public.lib_document_off_list(%s)", [document.pk])
    if off_list and not scalar("SELECT public.lib_document_listing_holder(%s,%s,%s)", [document.pk, actor.pk, at]):
        raise Refused()
    mode = position() if not home.platform_root else OPEN
    row = published(document, number, at)
    if row is None:
        raise Refused()
    past = models.LibraryPublicRequest.objects.filter(document=document, version_id=row["version_id"]).order_by("-pk").first()
    releases = models.LibraryPublicRelease.objects.filter(document=document, ended_at__isnull=True).order_by("-pk")
    release = releases.filter(version_id=row["version_id"]).first() or releases.first()
    pending = models.LibraryPublicRequest.objects.filter(document=document, status="PENDING").order_by("-pk").first()
    if mode == CLOSED and past is None and release is None and pending is None:
        raise Refused()
    allowed = entitlement(home, at) if mode != CLOSED else False
    live = release is not None and release_visible(release, at, mode)
    release_row = published(document, None, at, version_id=release.version_id) if release else None
    from src.intevia.services import _record_names
    row["organisation_name"], row["organisation_short_label"] = _record_names.full_name_and_short_label(owner_id=home.pk, cut=at)
    row["audience"] = "Members only"
    is_founder = (home.platform_root and founder(actor, home, at)
                  and row["publisher_id"] == actor.pk and row["author_id"] == actor.pk)
    return {"document": row, "library_org": home.organism_id, "mode": mode, "past": past, "pending": pending,
            "direct": is_founder, "take_back_all": home.platform_root, "held_version": privacy_held(row["version_id"]),
            "release": release, "live": live, "release_number": release_row["version_number"] if release_row else None,
            "eligible": eligible_document(document), "subscriber": allowed,
            "can_send": not off_list and mode == OPEN and allowed and eligible_document(document) and not pending and not privacy_held(row["version_id"]) and
                        not (live and release.version_id == row["version_id"]),
            "slowdown": slowdown_facts(home, at) if mode == PAUSED else None,
            "declarations": DECLARATION}


def _activity(record, kind):
    """Create the service activity in the same transaction as the request/report."""
    circle = library_circle()
    project = models.ServiceProject.objects.create(
        living_organism_id=circle.parent_organism_id, circle=circle, template_key=REVIEW_TEMPLATE,
        template_version=1, subject=f"{kind}:{record.pk}", name="Public document review" if kind=="request" else "Public document report",
        description="Read the exact version sent to INTEVIA." if kind=="request" else "Read a report about a public version.")
    activity = models.ServiceProjectActivity.objects.create(project=project, position=1, title=project.name,
        about_kind="library-public-" + kind, about_id=record.pk)
    record.activity = activity
    record.save(update_fields=["activity"])
    return activity


@transaction.atomic
def send_request(request, org, key, number, digest, declarations):
    document = document_at(org, key)
    home = document.organisation
    actor, at = actor_for(request, home, lock=True)
    if (scalar("SELECT public.lib_document_off_list(%s)", [document.pk])
            or (not home.platform_root and not accepting()) or not entitlement(home, at) or not eligible_document(document)):
        raise Refused()
    row = published(document, number, at)
    if row is None or row["digest"] != digest or tuple(declarations) != ("yes", "yes", "yes"):
        raise Refused()
    if (home.platform_root and founder(actor, home, at)
            and row["publisher_id"] == actor.pk and row["author_id"] == actor.pk):
        raise Refused()  # This edition has the separate Founder choice.
    if privacy_held(row["version_id"]):
        raise Refused()
    existing = models.LibraryPublicRequest.objects.filter(document=document, status="PENDING").first()
    if existing:
        if existing.version_id == row["version_id"] and existing.digest == digest:
            return existing
        raise Refused()
    if any(release_visible(r, at) for r in models.LibraryPublicRelease.objects.filter(
        document=document, version_id=row["version_id"], ended_at__isnull=True).select_related("document__organisation")):
        raise Refused()
    record = models.LibraryPublicRequest.objects.create(document=document, version_id=row["version_id"],
        requester=actor, requested_at=at, digest=digest, declaration="\n".join(DECLARATION))
    _activity(record, "request")
    return record


@transaction.atomic
def request_action(request, org, key, number, action, record_id):
    """Withdrawal and taking back remain possible even when intake/display is closed."""
    document = document_at(org, key)
    actor, at = actor_for(request, document.organisation, lock=True)
    if action == "take_back":
        releases = models.LibraryPublicRelease.objects.filter(document=document, ended_at__isnull=True)
        if not releases.filter(pk=record_id).exists():
            raise Refused()
        count = (releases if document.organisation.platform_root else releases.filter(pk=record_id)).update(
            ended_at=at, ended_by=actor, end_reason="WITHDRAWN")
        if not count:
            raise Refused()
    elif action in ("withdraw", "acknowledge"):
        record = models.LibraryPublicRequest.objects.filter(pk=record_id, document=document).first()
        if record is None:
            raise Refused()
        if action == "withdraw" and record.status == "PENDING":
            record.status = "WITHDRAWN"
            record.withdrawn_at, record.withdrawn_by = at, actor
            record.save(update_fields=["status", "withdrawn_at", "withdrawn_by"])
            if record.activity_id:
                models.ServiceProject.objects.filter(pk=record.activity.project_id).update(
                    status="STOPPED", stopped_by=actor, stopped_at=at, stopped_why="Request withdrawn.")
        elif action == "acknowledge" and record.status != "PENDING":
            record.acknowledged_at = at
            record.save(update_fields=["acknowledged_at"])
        else:
            raise Refused()
    else:
        raise Refused()


def member_sharing(request, row):
    if not row.get("member") or getattr(request, "intevia_identity", None) is None:
        return None
    try:
        document = document_at(row["organisation_uuid"], row["document_key"])
        return request_context(request, document, row["version_number"])
    except (Refused, models.LivingOrganism.DoesNotExist):
        return None


def visitor_rows(*, key=None, number=None, for_page=False):
    """An anonymous projection of signed-off editions; no member-side fallback."""
    at, mode = database_now(), position()
    releases = models.LibraryPublicRelease.objects.filter(ended_at__isnull=True).select_related(
        "document__organisation").order_by("-approved_at", "-pk")
    if key is not None:
        releases = releases.filter(document__document_key=key)
    if mode == CLOSED:
        releases = releases.filter(document__organisation__platform_root=True)
    from src.intevia.services import _record_names
    for release in releases:
        if not release_visible(release, at, mode):
            continue
        row = published(release.document, number, at, version_id=release.version_id)
        if not row or row["digest"] != release.digest:
            continue
        home = release.document.organisation
        if for_page and home.platform_root:
            # Use exactly the anonymous facts already shown at the permanent root address.
            from src.intevia.services.library_document_reads import _page_facts
            _page_facts(row, None, home.pk, home.organism_id, None, at,
                        release.document.owning_circle_id, True)
        else:
            row["organisation_name"], _ = _record_names.full_name_and_short_label(owner_id=home.pk, cut=at)
        row["audience"] = "Public"
        yield row


@transaction.atomic
def public_now(key, number):
    """Whether a visitor can read this exact version at this moment."""
    return any(visitor_rows(key=key, number=number))


def report_target(key, number):
    """Reports may concern a withdrawn or temporarily hidden edition."""
    from src.intevia.services.discussion import _rows
    rows = _rows("""SELECT r.id FROM public.core_librarypublicrelease r
       JOIN public.core_librarydocument d ON d.resource_id=r.document_id
       JOIN LATERAL public.lib_document_editions(d.resource_id) e ON e.version_id=r.version_id
       WHERE d.document_key=%s AND e.number=%s ORDER BY r.id DESC LIMIT 1""", [key, number])
    return models.LibraryPublicRelease.objects.filter(pk=rows[0]["id"]).first() if rows else None


@transaction.atomic
def send_report(key, number, reason, reply):
    release = report_target(key, number)
    if release is None:
        raise Refused()
    lock_homes(release.document.organisation)
    report = models.LibraryPublicReport.objects.create(release=release, reason=reason, reply=reply,
        received_at=database_now())
    _activity(report, "report")
    return report


def privacy_actor(request, *, lock=False):
    actor = (_lock_actor(database_alias="default", credential=request.user, unavailable=Refused)
             if lock else getattr(request, "intevia_identity", None))
    if not request.user.is_authenticated or actor is None or actor.credential_id != request.user.pk:
        raise Refused()
    home = root()
    if lock:
        lock_homes(home)
    at = database_now()
    if not scalar("""SELECT EXISTS(SELECT FROM
          public.privacy_501_seats(%s,'INTEVIA_PRIVACY_COORDINATOR',%s) s WHERE s.identity_id=%s)""",
          (home.pk, at, actor.pk)):
        raise Refused()
    return actor, at


@transaction.atomic
def privacy_hold(request, report_id):
    actor, at = privacy_actor(request, lock=True)
    report = models.LibraryPublicReport.objects.filter(pk=report_id).select_related("release").first()
    if not report:
        raise Refused()
    # End every current sign-off of the reported exact edition, even if hidden
    # or superseded. A subsequent sign-off must not silently lift this hold.
    models.LibraryPublicRelease.objects.filter(version_id=report.release.version_id, ended_at__isnull=True).update(
        ended_at=at, ended_by=actor, end_reason="PRIVACY_HOLD")
    if report.held_at is None:
        report.held_at, report.held_by = at, actor
        report.save(update_fields=["held_at", "held_by"])
        models.LibraryPublicRequest.objects.filter(version_id=report.release.version_id, status="APPROVED").update(acknowledged_at=None)


def privacy_held(version_id):
    return models.LibraryPublicReport.objects.filter(release__version_id=version_id, held_at__isnull=False).exists()


@transaction.atomic
def root_signoff(request, org, key, number, digest, declarations):
    document = document_at(org, key)
    home = document.organisation
    actor, at = actor_for(request, home, lock=True)
    if (scalar("SELECT public.lib_document_off_list(%s)", [document.pk])
            or not home.platform_root or not founder(actor, home, at) or not eligible_document(document)):
        raise Refused()
    row = published(document, number, at)
    if (not row or row["digest"] != digest or tuple(declarations) != ("yes", "yes", "yes")
            or row["publisher_id"] != actor.pk or row["author_id"] != actor.pk
            or privacy_held(row["version_id"])):
        raise Refused()
    if models.LibraryPublicRequest.objects.filter(document=document, status="PENDING").exists():
        raise Refused()
    releases = models.LibraryPublicRelease.objects.filter(document=document, ended_at__isnull=True)
    if releases.filter(version_id=row["version_id"]).exists():
        return
    releases.update(ended_at=at, ended_by=actor, end_reason="SUPERSEDED")
    models.LibraryPublicRelease.objects.create(document=document, version_id=row["version_id"],
        approved_by=actor, approved_at=at, digest=digest)


def waiting(person, at):
    """Current work and unacknowledged answers, not an enduring grant of access."""
    from django.urls import reverse
    from core import library_public_service as review, service_projects as flow
    items = []
    pending = models.LibraryPublicRequest.objects.filter(
        status__in=["APPROVED", "RETURNED"], acknowledged_at__isnull=True)
    homes = models.LivingOrganism.objects.filter(
        pk__in=models.OrganismMembership.objects.filter(identity=person).values("living_organism_id")
    ).filter(pk__in=pending.values("document__organisation_id"))
    for home in homes:
        if not coordinator(person, home, at):
            continue
        answered = pending.filter(document__organisation=home).select_related("document")
        for record in answered:
            from src.intevia.services.library_document_reads import publication_number
            number = publication_number(record.version_id)
            if number is None:
                continue
            items.append({"kind": "library-public", "at": record.answered_at, "by": "INTEVIA Library",
                "title": "Your public document request has an answer",
                "url": reverse("library_public_request", args=[home.organism_id, record.document.document_key, number])})
    try:
        circle = library_circle()
    except Refused:
        return items
    if flow.has_place(circle, person):
        activities = models.ServiceProjectActivity.objects.filter(project__circle=circle,
            project__template_key=REVIEW_TEMPLATE).exclude(status="COMPLETE").exclude(
            project__status="STOPPED").select_related("project__circle", "project__living_organism", "holder")
        for one in activities:
            if (one.holder_id and one.holder_id != person.pk and flow.has_place(circle, one.holder)):
                continue
            if not review.allowed(one, person):
                continue
            items.append({"kind": "library-public", "at": one.modified_at, "by": "INTEVIA Library",
                "title": one.title, "url": reverse("service_activity", args=[
                    one.project.living_organism.organism_id, circle.circle_uuid,
                    one.project.project_uuid, one.activity_uuid])})
    home = root()
    if scalar("""SELECT EXISTS(SELECT FROM public.privacy_501_seats(%s,'INTEVIA_PRIVACY_COORDINATOR',%s) s
                        WHERE s.identity_id=%s)""", (home.pk, at, person.pk)):
        for report in models.LibraryPublicReport.objects.filter(held_at__isnull=True, answered_at__isnull=True):
            items.append({"kind": "library-public", "at": report.received_at, "by": "INTEVIA Library",
                "title": "A public document has been reported", "url": reverse("library_public_hold", args=[report.pk])})
    return items


@transaction.atomic
def public_number(key):
    # The version that a visitor reads now, or None.
    return max((row["version_number"] for row in visitor_rows(key=key)), default=None)
