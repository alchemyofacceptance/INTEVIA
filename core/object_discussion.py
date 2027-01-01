from urllib.parse import urlencode

from django.db import DatabaseError, transaction
from django.urls import reverse

from core import paging, vote_words
from src.intevia.services import discussion, topic_subjects


def project(request, org, item):
    return section(request, org, topic_subjects.project_place(item), "project", item.project_uuid)


def learner_course(request, card, text):
    org = card.row.membership.living_organism.organism_id
    try:
        with transaction.atomic():
            home = topic_subjects.course_home(org, text["course"])
            if home:
                return section(request, org, home[0], "course", text["course"], text["number"])
    except DatabaseError:
        return None
    return None


def section(request, org, circle, kind, key, version=None):
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle)
    label = topic_subjects.OBJECTS[kind]
    try:
        with transaction.atomic():
            talk = topic_subjects.topics(**scope, kind=kind, key=key)
            for topic in talk["rows"]:
                topic["url"] = reverse("discussion_topic", args=[org, circle, topic["thread_uuid"]])
            vote_words.retitle(talk["rows"])
    except discussion.DiscussionUnavailable:
        return None
    except DatabaseError:
        # Even a failure notice needs admission. If that cannot be established, omit the section.
        try:
            discussion.board_categories(**scope)
        except (DatabaseError, discussion.DiscussionUnavailable):
            return None
        return dict(failed=True, label=label)
    talk.update(label=label, version=version, action=f"Start a Topic about this {label}")
    talk["paging"] = paging.page_list(talk["rows"], request.GET, page_key="topics", size_key="topics_size",
                                      anchor="discussion", label="Topics")
    if talk["may_start"]:
        query = {kind: key}
        if version is not None:
            query["version"] = version
        talk["start"] = reverse("discussion_start_form", args=[org, circle]) + "?" + urlencode(query)
    return talk
