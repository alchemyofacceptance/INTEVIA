"""Service Projects put right after the final review (direction 213): each act does what the person meant, once."""

from threading import Event, Thread
from unittest.mock import patch
from uuid import uuid4

from django.db import connections, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_project_review, service_projects
from tests import test_service_activity as activity
from tests import test_service_correct as correct
from tests import test_service_project_review as review
from tests.test_uc1_office_page import signed_in

Status, ActivityStatus = service_projects.Status, service_projects.ActivityStatus


class QuotedWordsTests(SimpleTestCase):
    def test_words_that_end_their_own_sentence_get_no_second_full_stop(self):
        """Quoted words bring their own full stop. One is added only where they have none."""
        self.assertEqual(service_project_review.quoted("The quorum is three."), "“The quorum is three.”")
        self.assertEqual(service_project_review.quoted("three trustees"), "“three trustees”.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class HeldActivityTests(TransactionTestCase):
    setUp, address = activity.ServiceActivityTests.setUp, activity.ServiceActivityTests.address

    def test_the_leader_hands_on_an_activity_they_hold_themselves(self):
        """The leader took it and cannot finish it. Their own page offers to hand it on, with what they saved."""
        service_projects.take(self.first, self.leader)
        service_projects.keep(self.first, self.leader, {"note": "half"})
        page = signed_in(self.leader)
        self.assertContains(page.get(self.address(self.first)), "Hand this activity to someone")
        page.post(self.address(self.first), {"do": "hand", "to": str(self.devi.pk)})
        self.first.refresh_from_db()
        self.assertEqual((self.first.holder, self.first.answers), (self.devi, {"note": "half"}))

    def test_a_person_puts_back_an_activity_they_took(self):
        """Taken by mistake: one press takes the name off it, keeps what was saved, and anyone can take it again."""
        service_projects.take(self.first, self.kit)
        page = signed_in(self.kit)
        self.assertContains(page.get(self.address(self.first)), "Put it back")
        page.post(self.address(self.first), {"do": "back"})
        self.first.refresh_from_db()
        self.assertEqual((self.first.holder, self.first.status), (None, ActivityStatus.NOT_STARTED))
        self.assertContains(signed_in(self.devi).get(self.address(self.first)), "Take this activity")

    def test_an_old_page_never_erases_the_work_saved_since(self):
        """Commission 214. Kit opens the page. The activity goes to Devi, who saves her work, and comes back to Kit. Kit's
        old page saves nothing and completes nothing: it shows Devi's work. From the new page Kit completes it."""
        service_projects.take(self.first, self.kit)
        page, address = signed_in(self.kit), self.address(self.first)
        old = page.get(address).context["shown"]
        service_projects.hand(self.first, self.devi, self.leader)
        service_projects.keep(self.first, self.devi, {"note": "Left out wrongly."})
        service_projects.hand(self.first, self.kit, self.leader)
        for do in ("keep", "complete"):
            answer = page.post(address, {"do": do, "shown": old})
            self.assertContains(answer, "nothing you sent was saved", status_code=409)
            self.first.refresh_from_db()
            self.assertEqual((self.first.answers, self.first.status), ({"note": "Left out wrongly."}, ActivityStatus.IN_PROGRESS))
        self.assertEqual(page.post(address, {"do": "complete", "shown": answer.context["shown"]}).status_code, 302)

    def test_a_person_with_no_place_in_the_circle_keeps_completes_and_leads_nothing(self):
        """Kit holds an activity and then leaves the Circle: nothing of theirs is recorded. The leader leaves: they lead nothing."""
        service_projects.take(self.first, self.kit)
        there = service_projects.has_place
        with patch.object(service_projects, "has_place", lambda circle, person: person not in (self.kit, self.leader) and there(circle, person)):
            for act in (service_projects.keep, service_projects.complete):
                with self.subTest(act=act.__name__), self.assertRaises(service_projects.Refused):
                    act(self.first, self.kit, {"note": "late"})
            self.assertNotContains(signed_in(self.kit).get(self.address(self.first)), "Mark this activity complete")
            with self.assertRaises(service_projects.Refused):
                service_projects.hand(self.first, self.devi, self.leader)

    def test_a_stop_at_the_same_moment_is_never_overwritten_by_a_completion(self):
        """The last activity is completed while the project is being stopped. The stop came first, and it stands."""
        for row in (self.first, self.second, self.third):
            service_projects.take(row, self.kit)
        for row in (self.first, self.second):
            service_projects.complete(row, self.kit, {})
        held, pressed, said = Event(), Event(), []

        def stopping():
            try:
                with transaction.atomic():
                    models.ServiceProject.objects.select_for_update().get(pk=self.project.pk)
                    held.set()
                    pressed.wait(2)
                    models.ServiceProject.objects.filter(pk=self.project.pk).update(
                        status=Status.STOPPED, stopped_by=self.leader, stopped_why="Not needed.")
            finally:
                connections["default"].close()

        stop = Thread(target=stopping)
        stop.start()
        held.wait(10)
        real = service_projects.template_for

        def looked(project):
            pressed.set()
            return real(project)

        try:
            with patch.object(service_projects, "template_for", looked):
                service_projects.complete(self.third, self.kit, {})
        except service_projects.Refused as refused:
            said.append(str(refused))
        stop.join()
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, Status.STOPPED)
        self.assertEqual(said, ["This Service Project has been stopped. Nothing was changed."])


@override_settings(ALLOWED_HOSTS=["testserver"])
class CorrectingAndAddingTests(TransactionTestCase):
    setUp, address = correct.CorrectRemoveStopTests.setUp, correct.CorrectRemoveStopTests.address

    def test_correcting_the_name_never_makes_someone_else_the_leader(self):
        """The leader has left the Circle. The Coordinator corrects the name alone: the page chooses nobody for them."""
        gone = self.fx.fx.member.identity if hasattr(self.fx.fx, "member") else models.Identity.objects.exclude(pk=self.coordinator.pk).first()
        models.ServiceProject.objects.filter(pk=self.project.pk).update(leader=gone)
        there = service_projects.people
        with patch.object(service_projects, "people", lambda circle: [row for row in there(circle) if row[0] != gone.pk]):
            page = self.client.get(self.address("service_project_correct"))
            form = page.context["form"]
            chosen = str(form.initial.get("leader") or "")
            if chosen not in dict(form.fields["leader"].choices):
                chosen = form.fields["leader"].choices[0][0]  # What a browser sends where nothing is marked as chosen.
            self.client.post(self.address("service_project_correct"), {
                "name": "Catalogue the parish photographs", "description": "Three boxes.", "leader": chosen,
                "leader_was": page.context.get("leader_was", "")})
        self.project.refresh_from_db()
        self.assertEqual((self.project.name, self.project.leader), ("Catalogue the parish photographs", gone))

    def test_two_presses_of_add_this_activity_add_one(self):
        """The same page's form is sent twice. One activity is added."""
        page = self.client.get(self.address("service_project"))
        self.assertContains(page, "Activities</h2>")
        sent = {"title": "Box three", "key": str(page.context.get("add_key", uuid4()))}
        for _ in range(2):
            self.client.post(self.address("service_project_add"), sent)
        self.assertEqual(self.project.activities.filter(title="Box three").count(), 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhyNothingWasSentTests(review.ReviewFixture, TransactionTestCase):
    def test_a_review_that_cannot_be_sent_says_why(self):
        """An article is reopened after the Chair's page was drawn. The old button is pressed: the page says what is left."""
        self.seat_a_chair()
        project = service_projects.look(self.board)[0][0]
        project.activities.exclude(position=1).update(status=ActivityStatus.COMPLETE)
        address = reverse("service_project_send", args=[self.lo.organism_id, self.board.circle_uuid, project.project_uuid])
        self.assertContains(signed_in(self.people[1]).post(address, follow=True), "1 article is still to be done.")
        self.assertContains(signed_in(self.people[2]).post(address, follow=True), "Only the person who leads this work can send it.")
