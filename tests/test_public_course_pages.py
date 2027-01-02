"""Public pages and independent completion/leave, with real stored releases."""
from uuid import uuid4
from django.test import TransactionTestCase, Client
from django.http import QueryDict
from django.db import close_old_connections
from concurrent.futures import ThreadPoolExecutor
from django.urls import reverse
from core import models
from src.intevia.services import public_courses
from tests.test_public_courses import PublicFixture
from tests.test_uc1_office_page import signed_in
from tests import s015_0021_support as support


class PublicPageTests(PublicFixture, TransactionTestCase):
    def test_public_to_owned_completion_and_closure(self):
        visitor = Client()
        url = reverse("public_course_offer", args=[self.offer.pk])
        self.assertContains(visitor.get(reverse("education_home")), self.release.definition.course_name)
        self.assertContains(visitor.get(url), public_courses.NOTICE)
        self.assertContains(visitor.get(reverse("public_course_lesson", args=[self.offer.pk, 1])), "Make a decision")
        self.assertEqual(visitor.post(url, {"action": "take"}).status_code, 302)
        self.assertFalse(models.PublicCourseTaking.objects.exists())
        client = signed_in(self.learner)
        response = client.post(url, {"action": "take"})
        self.assertEqual(response.status_code, 302)
        row = models.PublicCourseTaking.objects.get()
        taking = reverse("public_course_taking", args=[row.pk])
        lesson = reverse("public_course_taking_lesson", args=[row.pk, 1])
        self.assertRedirects(response, taking)
        self.assertContains(client.get(reverse("f0-you")+"?tab=education"), self.release.definition.course_name)
        self.assertContains(client.get(lesson), "Mark lesson done")
        manager = signed_in(self.actor)
        manage = reverse("public_course_manage", args=[self.release.reference])
        self.assertContains(manager.get(manage), "Close to new learners")
        self.assertEqual(manager.post(manage, {"action": "close", "offer": self.offer.pk}).status_code, 302)
        self.assertEqual(visitor.get(url).status_code, 404)
        self.assertContains(client.get(lesson), "Mark lesson done")
        self.assertEqual(client.post(lesson, {"action": "done"}).status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.end_kind, "FINISHED")
        self.assertContains(client.get(taking), "Finished")
        self.assertEqual(client.post(lesson, {"action":"done"}).status_code, 302)
        self.assertEqual(row.progress.count(), 1)
        self.assertEqual(manager.post(manage, {"action":"open"}).status_code, 302)
        reopened = models.PublicCourseOffer.objects.get(closed_at__isnull=True)
        self.assertEqual(public_courses.take(credential=self.learner.credential, offer=reopened.pk).pk, row.pk)
        self.assertEqual(models.PublicCourseTaking.objects.count(),1)

    def test_a_course_with_a_reading_opens_for_a_visitor_and_its_taker(self):
        """Direction 857: a Course that asks for a public document opens on Education, at its own address and for who takes it, and names the document."""
        from types import SimpleNamespace
        from src.intevia.services import library_public, root_publication
        from src.intevia.services.education_releases import Reading, revise_collection, seal_release
        from tests import test_library_document_publication as publishing
        root_publication.declare(credential=self.actor.credential, organism_uuid=self.lo.organism_id, request_uuid=uuid4(),
                                 accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
        args = publishing._args(self.lo, self.actor)
        document = publishing._add(args)
        publishing._confirm(args, document, uuid4())
        library_public.root_signoff(SimpleNamespace(user=self.actor.credential), self.lo.organism_id,
                                    document.document_key, document.version_number, document.digest, ["yes"] * 3)
        readings = revise_collection(**self.common(self.empty.reference), readings=(Reading(document.document_key, "REQUIRED"),))
        sealed = seal_release(**self.seal(collection=readings.reference, previous=self.release.reference),
                              opens_on=support.database_now().date())
        public_courses.close_offer(credential=self.actor.credential, offer=self.offer.pk)
        offer = public_courses.open_offer(credential=self.actor.credential, reference=sealed.reference)
        address = reverse("public_course_offer", args=[offer.pk])
        self.assertContains(Client().get(reverse("education_home")), self.release.definition.course_name)
        self.assertContains(Client().get(address), "Meeting notes")
        taker = signed_in(self.learner)
        self.assertContains(taker.post(address, {"action": "take"}, follow=True), "Meeting notes")

    def test_leave_and_other_taker(self):
        row = self.take()
        url = reverse("public_course_taking", args=[row.pk])
        lesson = reverse("public_course_taking_lesson", args=[row.pk, 1])
        outsider = signed_in(support.register_test_learner(username="other-"+uuid4().hex))
        for target in (url, lesson):
            self.assertEqual(outsider.get(target).status_code,404)
            self.assertEqual(outsider.post(target,{"action":"leave"}).status_code,404)
        client = signed_in(self.learner)
        self.assertEqual(client.post(url,{"action":"leave"}).status_code,302)
        row.refresh_from_db()
        self.assertEqual(row.end_kind,"LEFT")
        self.assertEqual(client.post(lesson,{"action":"done"}).status_code,404)
        self.assertFalse(row.progress.exists())
        manage = reverse("public_course_manage",args=[self.release.reference])
        self.assertEqual(client.get(manage).status_code,404)
        self.assertEqual(client.post(manage,{"action":"close","offer":self.offer.pk}).status_code,404)

    def test_concurrent_retake_and_database_guard_across_invitations(self):
        first = self.take()
        public_courses.leave(credential=self.learner.credential, taking=first.pk)
        def press(_):
            close_old_connections()
            try:
                return self.take().pk
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(press, range(4)))
        self.assertEqual(len(set(results)),1)
        self.assertNotEqual(results[0],first.pk)
        self.assertEqual(models.PublicCourseTaking.objects.filter(learner=self.learner).count(),2)
        public_courses.close_offer(credential=self.actor.credential,offer=self.offer.pk)
        reopened = public_courses.open_offer(credential=self.actor.credential,reference=self.release.reference)
        with self.refused("pubtaking_guard"):
            models.PublicCourseTaking.objects.create(offer=reopened, learner=self.learner,begun_at=support.database_now())
        self.assertEqual(public_courses.take(credential=self.learner.credential,offer=reopened.pk).pk,results[0])
        other = support.register_test_learner(username="other-"+uuid4().hex,display_name="Second Learner")
        public_courses.take(credential=other.credential,offer=reopened.pk)
        result = public_courses.report(credential=self.actor.credential,reference=self.release.reference,query=QueryDict("people_size=10"))
        self.assertEqual(result["learners"],2)
        self.assertEqual(len(result["records"]),2)
        self.assertEqual({r["name"] for r in result["records"]},{"Alex Learner","Second Learner"})
        client = signed_in(self.learner)
        self.assertContains(client.get(reverse("f0-you")+"?tab=education"),"1 lesson")
        self.assertNotContains(client.get(reverse("f0-you")+"?tab=education"),"9 days")
        normal = Client().get(reverse("public_course_lesson",args=[reopened.pk,1]))
        self.assertContains(normal,"Learning objective")

    def test_database_cannot_finish_before_done(self):
        row = self.take()
        with self.refused("pubtaking_guard"):
            models.PublicCourseTaking.objects.filter(pk=row.pk).update(
                ended_at=support.database_now(), end_kind="FINISHED")
