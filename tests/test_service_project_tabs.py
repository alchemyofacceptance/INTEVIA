"""Direction 833: separate Service Project and Discussion views, with admitted Topics."""
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from src.intevia.services import discussion, topic_subjects
from tests import test_circle_events as events
from tests.test_object_discussion import prepare
from tests.test_service_review_vote import VoteFixture
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class ProjectTabsTests(TransactionTestCase):
    setUp = events.Events.setUp
    create = events.Events.create

    def project(self):
        item = service_projects.start_plain(
            self.group, self.planner, key=uuid4(), name="Meadow gate",
            description="Repair the gate", leader=None, due_at=None,
            activities=("Check hinges",))
        return item, reverse("service_project", args=[*self.args, item.project_uuid])

    def start(self, page, title):
        action, data = prepare(self.reader, page + "?tab=discussion", self.args, title)
        response = self.reader.post(action, data)
        self.assertEqual(response.status_code, 303)
        return response

    def test_two_topics_count(self):
        _, page = self.project()
        for title in ("Gate rota", "Hinge repair"):
            self.start(page, title)
        shown = self.reader.get(page)
        self.assertContains(shown, "Discussion: 2")
        self.assertNotContains(shown, "Gate rota")
        opened = self.reader.get(page + "?tab=discussion")
        self.assertContains(opened, "Discussion: 2")
        self.assertContains(opened, "Gate rota")
        self.assertContains(opened, "Hinge repair")

    def test_zero_topics_count(self):
        _, page = self.project()
        self.assertContains(self.reader.get(page), "Discussion: 0")
        self.assertContains(self.reader.get(page + "?tab=discussion"), "Discussion: 0")
        self.assertContains(self.reader.get(page + "?tab=discussion"),
                            "Nobody has started a Topic about this Service Project yet.")

    def test_failed_list_has_no_count(self):
        _, page = self.project()
        with patch.object(topic_subjects, "topics", side_effect=DatabaseError):
            shown = self.reader.get(page)
            self.assertContains(shown, "This Service Project")
            self.assertNotContains(shown, "Discussion:")
            self.assertNotContains(self.reader.get(page + "?tab=discussion"), "Discussion:")
            self.assertContains(self.reader.get(page + "?tab=discussion"),
                                "The discussion about this Service Project could not be read just now.")

    def test_without_discussion_admission_no_tabs(self):
        _, page = self.project()
        with patch.object(topic_subjects, "topics", side_effect=discussion.DiscussionUnavailable):
            shown = self.reader.get(page + "?tab=discussion")
            self.assertContains(shown, "Repair the gate")
            self.assertContains(shown, "Check hinges")
            self.assertNotContains(shown, 'class="form-tabs you-tabs"')
            self.assertNotContains(shown, 'id="discussion"')

    def test_project_header_on_both_tabs(self):
        _, page = self.project()
        for url in (page, page + "?tab=discussion"):
            shown = self.reader.get(url)
            self.assertContains(shown, "Meadow gate")
            self.assertContains(shown, "Repair the gate")
        self.assertContains(self.reader.get(page), "How far it has got")
        self.assertNotContains(self.reader.get(page + "?tab=discussion"), "How far it has got")
        self.assertNotContains(self.reader.get(page + "?tab=discussion"), "Check hinges")

    def test_stopped_notice_on_both_tabs(self):
        item, page = self.project()
        service_projects.take(item.activities.first(), self.planner)
        service_projects.stop(item, self.planner, "The path is flooded.")
        for url in (page, page + "?tab=discussion"):
            self.assertContains(self.reader.get(url), "The reason given: The path is flooded.")

    def test_topic_paging_keeps_discussion_tab(self):
        _, page = self.project()
        for number in range(11):
            self.start(page, f"Gate turn {number}")
        shown = self.reader.get(page + "?tab=discussion")
        paging = shown.context["talk"]["paging"]
        self.assertEqual(paging["total"], 11)
        self.assertEqual(len(paging["rows"]), 10)
        self.assertIn("tab=discussion", paging["older"])
        older = self.reader.get(page + paging["older"])
        self.assertEqual(older.context["tab"], "discussion")
        self.assertEqual(len(older.context["talk"]["paging"]["rows"]), 1)

    def test_start_and_about_return_to_discussion(self):
        _, page = self.project()
        response = self.start(page, "Gate rota")
        self.assertEqual(response.url, page + "?tab=discussion")
        topic, = self.reader.get(response.url).context["talk"]["rows"]
        self.assertContains(self.reader.get(topic["url"]), f'About: <a href="{response.url}">Meadow gate</a>')


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class ReviewDiscussionTests(VoteFixture, TransactionTestCase):
    def review(self):
        trustee = signed_in(self.people[2])
        item = self.project
        org = self.lo.organism_id
        circle = self.board.circle_uuid
        page = reverse("service_project", args=[org, circle, item.project_uuid])
        return item, trustee, [org, circle], page

    def test_trustee_starts_on_board(self):
        item, trustee, scope, page = self.review()
        form = trustee.get(trustee.get(page + "?tab=discussion").context["talk"]["start"])
        self.assertContains(form, "Only trustees who can post in the chosen category may start Topics or reply.")
        action, data = prepare(trustee, page + "?tab=discussion", scope, "Review rota")
        response = trustee.post(action, data)
        self.assertEqual(response.url, page + "?tab=discussion")
        topic, = trustee.get(response.url).context["talk"]["rows"]
        self.assertEqual(topic["url"], reverse("discussion_topic", args=[*scope, topic["thread_uuid"]]))
        self.assertContains(trustee.get(topic["url"]), "Review the imported constitution")

    def test_other_member_reads_only_authored_words(self):
        item, trustee, scope, page = self.review()
        member = signed_in(add_member(self.lo))
        action, data = prepare(trustee, page + "?tab=discussion", scope, "Review rota")
        self.assertEqual(trustee.post(action, data).status_code, 303)
        topic, = trustee.get(page + "?tab=discussion").context["talk"]["rows"]
        shown = member.get(topic["url"])
        self.assertContains(shown, "Review rota")
        self.assertContains(shown, "We can take the first turn.")
        self.assertNotContains(shown, "discussion-about")
        self.assertNotContains(shown, item.name)
        self.assertEqual(member.get(page + "?tab=discussion").status_code, 404)
        refused = member.get(reverse("discussion_start_form", args=scope) + f"?project={item.project_uuid}")
        self.assertEqual(refused.status_code, 403)
        self.assertNotContains(refused, item.name, status_code=403)
