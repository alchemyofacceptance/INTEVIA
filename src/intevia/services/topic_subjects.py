from uuid import UUID

from django.db import transaction
from django.urls import reverse

from core import models
from src.intevia.services import discussion, discussion_posts, library_document_reads as library, person_names

DOCUMENT = "DOCUMENT"


def document_home(key):
    # None means no document. A pair ending in None means the members' discussion.
    return models.LibraryDocument.objects.filter(document_key=key).values_list(
        "organisation__organism_id", "owning_circle__circle_uuid").first()


def document(credential, key, number, *, existing=False):
    # A published version that this person may read now, or None. A draft has no number and is never found.
    row = library.read_document(document_key=key, credential=credential, version_number=number, for_topic=existing)
    return row and dict(kind=DOCUMENT, key=str(key), version=row["version_number"], title=row["title"])


OBJECTS = {"project": "Service Project", "event": "event", "course": "Course"}


def project_place(project):
    from core import service_projects
    # The same template declaration that limits a project's readers determines its discussion.
    # Existing Topics do not move if the place changes: the old About link is then withheld.
    if project.circle.kind == "GOVERNANCE" and not service_projects.template_for(project).trustees_only:
        return None
    return project.circle.circle_uuid


def course_home(org, key):
    # Only the current, committed curriculum can say which Circle offers this Course.
    from src.intevia.services import education_my_courses as mine, education_release_reads as releases
    place = models.CoursePlacement.objects.select_related("introduced_in__curriculum").filter(
        course__course_id=key, introduced_in__curriculum__organisation__organism_id=org).first()
    if place:
        anchor = place.introduced_in.curriculum
        head = mine._owned(anchor, "default")
        if head and releases._committed(head.entries.filter(placement=place)).exists():
            return head.owner.circle_uuid, anchor.curriculum_uuid, place
    return None


def course_link(credential, actor, org, circle, key, number):
    from core.education_pages import address
    from src.intevia.services import education_circle_authority as authority, education_draft_reads as drafts
    from src.intevia.services import education_release_reads as releases

    home = course_home(org, key)
    if not home or circle != home[0]:
        return None
    _, group, place = home
    params = dict(circle=circle, group=group, course=key)
    if number is None:
        # A working Course has no release number. Use the Circle's own reader, never a raw draft title.
        scope = authority.Scope(credential, actor.identity_id, actor.access_epoch, org, circle)
        found = drafts.read_drafts(scope=scope, curriculum=group)
        title = found and next((c.title for g in found.curricula for c in g.courses if c.course == key), None)
        if title:
            return dict(kind="course", key=str(key), version=None, title=title, url=address(org, "course", **params))
    elif 0 < number <= 2147483647:
        release = releases._committed(models.CourseRelease.objects.filter(placement=place, number=number)).first()
        data = release and releases.read_release(credential=credential, course=key, release=release.reference)
        if data:
            return dict(kind="course", key=str(key), version=number, title=data["text"]["title"],
                        url=address(org, "release", **params, release=release.reference))
    return None


@transaction.atomic
def object_link(credential, org, circle, kind, key, number):
    from core import event_organisation, service_projects, service_work_pages
    from src.intevia.services import member_navigation as navigation

    try:
        actor, owner, at, state = navigation._admitted_scope(credential, org)
        if kind == "course":
            return course_link(credential, actor, org, circle, key, number)
        if kind == "event" and circle is None and number is None:
            event_organisation.admit(actor, owner, at)
            item = models.CircleEvent.objects.filter(living_organism_id=owner, circle=None, event_uuid=key).first()
            if item:
                return dict(kind=kind, key=str(key), version=None, title=item.title,
                            url=reverse("organisation_event", args=[org, key]))
        if kind == "project" and number is None:
            project = models.ServiceProject.objects.select_related("circle").filter(
                living_organism_id=owner, circle__parent_organism_id=owner, project_uuid=key).first()
            if (project and project_place(project) == circle
                    and project.circle_id in navigation.visible_circles(owner, actor.pk, at, state)
                    and service_projects.visible([project], actor)):
                return dict(kind=kind, key=str(key), version=None, title=project.name,
                            url=service_work_pages.discussion_address(project, org))
    except navigation.NavigationUnavailable:
        return None
    return None


def chosen(credential, org, circle, key, number, kind=DOCUMENT):
    # What a new Topic in this discussion may be about. Asked when the form opens, and again when it is sent.
    try:
        key = UUID(str(key))
        number = int(str(number)) if number is not None or kind == DOCUMENT else None
    except ValueError:
        raise discussion.DiscussionUnavailable() from None
    if kind == DOCUMENT:
        found = document(credential, key, number) if document_home(key) == (org, circle) else None
    else:
        found = object_link(credential, org, circle, kind, key, number)
    if not found:
        raise discussion.DiscussionUnavailable()
    return found


def keep(thread, about):
    # Beside the Topic, in the transaction that opens it. The same form sent twice finds the same row.
    models.TopicSubject.objects.get_or_create(
        thread_uuid=thread, defaults=dict(kind=about["kind"], key=about["key"], version=about["version"]))


def read(credential, thread, org=None, circle=None):
    row = models.TopicSubject.objects.filter(thread_uuid=thread).first()
    if row and row.kind in OBJECTS:
        return object_link(credential, org, circle, row.kind, UUID(row.key), row.version)
    if row is None or row.kind != DOCUMENT:
        return None
    key = UUID(row.key)
    newest = document(credential, key, None, existing=True)
    if not newest:
        return None
    if newest["version"] == row.version:
        return newest
    return dict(document(credential, key, row.version, existing=True) or newest, newer=True)


def topics(*, credential, organism_uuid, circle_uuid, kind, key):
    # The Topics about one thing that this person could open in its discussion, newest activity first.
    # The discussion admits the reader (board_topics); nothing here judges it again.
    with transaction.atomic():
        about = dict(models.TopicSubject.objects.filter(kind=kind, key=str(key)).values_list("thread_uuid", "version"))
        listing = discussion_posts.board_topics(
            credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid, only=list(about))
        rows = [row for found in listing["topics"].values() for row in found
                if row["title"] is not None and not row["hidden"]]
        last = {row["thread_uuid"]: row for row in discussion._rows("""
            SELECT asked.thread AS thread_uuid, said.author_id, said.recorded_at, said.care, coalesce(said.replies,0) AS replies,
                   CASE WHEN opening.author_hidden OR opening.coordinator_hidden THEN NULL ELSE opening.author_id END AS opened_by
            FROM unnest(%s::uuid[]) AS asked(thread)
            JOIN public.discp_posts opening ON opening.thread_uuid=asked.thread AND opening.post_number=1
            LEFT JOIN LATERAL (
                SELECT p.author_id, p.recorded_at, a.authority_source->>'kind'='CARE_GUIDANCE' AS care, count(*) OVER () AS replies
                FROM public.discp_posts p JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
                WHERE p.thread_uuid=asked.thread AND a.operation='REPLY' AND NOT p.author_hidden AND NOT p.coordinator_hidden
                ORDER BY p.post_number DESC LIMIT 1
            ) said ON true""", [[row["thread_uuid"] for row in rows]])} if rows else {}
        names = person_names.shown_names({who for row in last.values() for who in (row["author_id"], row["opened_by"]) if who})
        for row in rows:
            seen = last[row["thread_uuid"]]
            row.update(replies=seen["replies"], version=about[row["thread_uuid"]], last_at=seen["recorded_at"] or row["created_at"],
                       last_by="CARE" if seen["care"] else names.get(seen["author_id"] or seen["opened_by"], ""))
        rows.sort(key=lambda row: (row["last_at"], row["created_sequence"]), reverse=True)
        return dict(rows=rows, may_start=any(c["can_start_topic"] for c in listing["categories"]),
                    governance=listing["circle_kind"] == "GOVERNANCE", without_place=listing["reads_without_board_place"])
