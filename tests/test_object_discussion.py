from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_projects
from tests import test_circle_events as events, test_discussion_editor as editor
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in


def prepare(client, page, place, title):
    form = client.get(client.get(page).context["talk"]["start"])
    return reverse("discussion_start", args=place), dict(
        command=form.context["command"], category=str(form.context["category"]["category_uuid"]),
        type="TOPIC", title=title, markdown="We can take the first turn.")


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class ObjectDiscussionTests(TransactionTestCase):
    setUp = events.Events.setUp
    create = events.Events.create

    def project(self):
        item = service_projects.start_plain(self.group, self.planner, key=uuid4(), name="Meadow gate",
                                            description="Repair the gate", leader=None, due_at=None)
        return item, reverse("service_project", args=[*self.args, item.project_uuid])

    def test_project(self):
        """A project links only to its own Circle and the Topic survives loss of the project."""
        item, page = self.project()
        self.assertContains(self.reader.get(page + "?tab=discussion"), "Start a Topic about this Service Project")
        wrong = reverse("discussion_start_form", args=[self.org, None]) + f"?project={item.project_uuid}"
        self.assertEqual(self.lead.get(wrong).status_code, 404)
        action, data = prepare(self.reader, page, self.args, "Gate rota")
        first = self.reader.post(action, data)
        self.assertEqual(first.status_code, 303)
        self.assertEqual(self.reader.post(action, data).status_code, 303)
        self.assertEqual(models.TopicSubject.objects.filter(key=item.project_uuid).count(), 1)
        self.assertEqual(first["Location"], page + "?tab=discussion")
        topic = self.reader.get(first["Location"]).context["talk"]["rows"][0]["url"]
        self.assertContains(self.reader.get(topic), f'About: <a href="{page}?tab=discussion">Meadow gate</a>')
        outside = signed_in(add_member(self.lo))
        for url in (page, topic):
            response = outside.get(url)
            self.assertNotIn(b'Gate rota', response.content)
            self.assertNotIn(b'id="discussion"', response.content)
            self.assertNotIn(b'No replies yet', response.content)
        with patch("src.intevia.services.topic_subjects.topics", side_effect=DatabaseError):
            self.assertContains(self.reader.get(page + "?tab=discussion"), "could not be read just now")
        action, data = prepare(self.lead, page, self.args, "Another turn")
        service_projects.remove(item, self.planner)
        self.assertNotContains(self.reader.get(topic), "discussion-about")
        self.assertEqual(self.lead.post(action, data).status_code, 404)

    def test_event(self):
        """The members can answer a cancelled event's Topic and no Circle event gains a second link."""
        plan = reverse("organisation_event_plan", args=[self.org])
        key = self.lead.get(plan).context["form"]["key"].value()
        page = self.lead.post(plan, dict(self.data, key=key, title="Open day")).url
        item = models.CircleEvent.objects.get(circle=None)
        self.assertNotContains(self.reader.get(self.link), "Start a Topic about this event")
        action, data = prepare(self.reader, page, [self.org, None], "Bring boots?")
        answer = self.reader.post(action, data)
        self.assertEqual(answer.status_code, 303)
        cancel = reverse("organisation_event_cancel", args=[self.org, item.event_uuid])
        key = self.lead.get(cancel).context["form"]["key"].value()
        self.assertEqual(self.lead.post(cancel, dict(key=key, reason="Flooding")).status_code, 302)
        self.assertContains(self.reader.get(page), "Bring boots?")
        topic = answer["Location"].split("#")[0]
        shown = self.reader.get(topic)
        self.assertContains(shown, f'About: <a href="{page}">Open day</a>')
        thread = models.TopicSubject.objects.get(key=item.event_uuid).pk
        reply = reverse("discussion_reply", args=[self.org, None, thread])
        fields = editor.DiscussionEditorRoadTests.hidden(self, shown, reply)
        self.assertEqual(self.reader.post(reply, fields | {"markdown": "Next month."}).status_code, 303)
        for client in (self.client, signed_in(ordinary_birth()[1])):
            response = client.get(page)
            for word in (b'id="discussion"', b'Bring boots?', b'1 reply'):
                self.assertNotIn(word, response.content)

    def test_pending_time(self):
        """A whole-organisation event keeps the same discussion when its time is settled."""
        from datetime import date, timedelta
        plan = reverse("organisation_event_plan", args=[self.org])
        key = self.lead.get(plan).context["form"]["key"].value()
        day = date.fromisoformat(self.data["day"])
        page = self.lead.post(plan, dict(self.data, key=key, time="", offer="1", first=f"{day}T10:00",
                              second=f"{day}T14:00", third=f"{day}T18:00", until=str(day - timedelta(days=1)))).url
        action, data = prepare(self.reader, page, [self.org, None], "Will the gate be open?")
        self.assertEqual(self.reader.post(action, data).status_code, 303)
        for client in (self.reader, self.lead):
            key = client.get(page).context["key"]
            self.assertEqual(client.post(page, dict(key=key, suits="1")).status_code, 302)
        key = self.lead.get(page).context["key"]
        self.assertEqual(self.lead.post(page, dict(key=key, settle="1")).status_code, 302)
        self.assertContains(self.reader.get(page), "Will the gate be open?")

    def test_two_starts(self):
        """Independent starts at the same moment each keep their own Topic on the same project."""
        item, page = self.project()
        calls = [(client, *prepare(client, page, self.args, title))
                 for client, title in ((self.lead, "Paint"), (self.reader, "Hinges"))]
        ready = Barrier(2)

        def send(call):
            client, action, data = call
            try:
                ready.wait(timeout=15)
                return client.post(action, data).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(send, calls)), [303, 303])
        self.assertCountEqual([t["title"] for t in self.reader.get(page).context["talk"]["rows"]], ["Paint", "Hinges"])


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class OrganisationProjectTests(TransactionTestCase):
    def test_organisation_project(self):
        """A Board-held project's Topic belongs to members and loses its About line when the project cannot be read."""
        from tests import test_board_discussion_opening as opening
        from tests.test_service_projects import Tidy

        home, scope, trustees, board = opening.seated()
        opening.activate(scope, board)
        service_projects.register(Tidy())
        self.addCleanup(service_projects._templates.pop, Tidy.key, None)
        service_projects.look(board)
        item = models.ServiceProject.objects.get(circle=board, template_key=Tidy.key)
        client = signed_in(trustees[0])
        page = reverse("service_project", args=[home.organism_id, board.circle_uuid, item.project_uuid])
        action, data = prepare(client, page, [home.organism_id, None], "Cupboard rota")
        response = client.post(action, data)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], page + "?tab=discussion")
        topic = client.get(response["Location"]).context["talk"]["rows"][0]["url"]
        self.assertContains(client.get(topic), "discussion-about")
        with patch.object(Tidy, "may_see", return_value=False):
            self.assertNotContains(client.get(topic), item.name)
            self.assertNotContains(client.get(topic), "discussion-about")
