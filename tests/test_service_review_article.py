"""A trustee checks one article of the imported constitution (direction 138, box R2)."""

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_project_review as review, service_projects
from tests.test_service_project_review import ReviewFixture
from tests.test_uc1_office_page import signed_in

Done = service_projects.ActivityStatus.COMPLETE


@override_settings(ALLOWED_HOSTS=["testserver"])
class CheckAnArticleTests(ReviewFixture, TransactionTestCase):
    def setUp(self):
        """The review has begun, and one trustee holds every article."""
        super().setUp()
        self.seat_a_chair()
        self.kit = self.people[2]
        self.client = signed_in(self.kit)
        self.project = service_projects.look(self.board)[0][0]
        self.name, self.objects, self.signatures = self.project.activities.all()
        for row in (self.name, self.objects, self.signatures):
            service_projects.take(row, self.kit)

    def address(self, row=None):
        coordinates = [self.lo.organism_id, self.board.circle_uuid, self.project.project_uuid]
        return reverse("service_activity", args=[*coordinates, row.activity_uuid]) if row else reverse(
            "service_project", args=coordinates)

    def press(self, row, said):
        """A press on the page as it is now, with what the page showed."""
        return self.client.post(self.address(row), said | {"shown": self.client.get(self.address(row)).context["shown"]})

    def test_a_clause_copied_wrongly_is_marked_and_put_right_on_the_page(self):
        """TAR-1: R2 page. Pressing Copied wrongly opens the right words for that clause; completing keeps both wordings and the project counts one correction."""
        page = self.client.get(self.address(self.objects))
        self.assertContains(page, "Clause 2.1")
        self.assertContains(page, "Open the original")
        self.press(self.objects, {"mark": "wrong:2"})
        opened = self.client.get(self.address(self.objects))
        self.assertContains(opened, "The right words for clause 2.2, as your document has them")
        self.assertContains(opened, "This clause is right after all")
        right = "2.2 The trustees may raise and spend funds for those objects."
        sent = self.press(self.objects, {"do": "complete", "wrong_2": "1", "right_2": right,
                                                             "looked": "on"})
        self.assertEqual(sent.status_code, 302)
        self.objects.refresh_from_db()
        kept = self.objects.answers["clauses"]["2"]
        self.assertEqual((self.objects.status, kept["right"], kept["entered"]),
                         (Done, right, "2.2 The trustees may raise funds for those objects."))
        project = self.client.get(self.address())
        self.assertContains(project, "Clauses marked Copied wrongly")
        self.assertContains(project, self.address(self.objects), count=1)
        self.assertContains(project, "1 clause copied wrongly")
        self.assertContains(project, "The trustees may raise and spend funds for those objects.")
        self.assertContains(self.client.get(self.address(self.objects)), "1 clause copied wrongly")

    def test_a_page_sent_back_for_a_mistake_is_still_the_old_page(self):
        """Commission 214. The founder's note was found right on an old page with no tick, after another trustee's objection
        was saved. The page that comes back shows the objection, and pressing it again does not erase it."""
        old = self.client.get(self.address(self.signatures)).context["shown"]
        objection = {"looked": True, "clauses": {}, "left_out_right": False, "reason": "It is a rule."}
        service_projects.keep(self.signatures, self.kit, objection)
        for sent in ({}, {"looked": "on"}):
            back = self.client.post(self.address(self.signatures), {"do": "complete", "left_out_right": "yes", "shown": old} | sent)
            self.assertContains(back, "It is a rule.", status_code=409)
        self.signatures.refresh_from_db()
        self.assertEqual(self.signatures.answers, objection)

    def test_an_article_can_be_marked_right_with_nothing_written_but_not_without_the_tick(self):
        """TAR-1: R2 right. With no tick the article is not completed and the page says why; with the tick alone it is, and reads "The copy is right"."""
        refused = self.press(self.name, {"do": "complete"})
        self.assertContains(refused, review.NOT_LOOKED, status_code=409)
        self.name.refresh_from_db()
        self.assertNotEqual(self.name.status, Done)
        self.assertEqual(self.press(self.name, {"do": "complete", "looked": "on"}).status_code, 302)
        self.assertContains(self.client.get(self.address(self.name)), "The copy is right")

    def test_a_clause_marked_wrong_then_right_after_all_leaves_no_correction(self):
        """TAR-1: R2 after all. Copied wrongly, then This clause is right after all: nothing is kept as a correction."""
        self.press(self.objects, {"mark": "wrong:1"})
        self.objects.refresh_from_db()
        self.assertEqual(list(self.objects.answers["clauses"]), ["1"])
        self.press(self.objects, {"mark": "right:1", "wrong_1": "1", "right_1": "Something else."})
        self.objects.refresh_from_db()
        self.assertEqual(self.objects.answers["clauses"], {})

    def test_a_clause_the_founder_left_out_is_checked_too_with_the_founders_note_shown(self):
        """TAR-1: R2 left out. The page shows why the clause was left out; "No" needs a reason; "Yes" completes it as right to leave out."""
        self.assertContains(self.client.get(self.address(self.signatures)), "Not part of the rules.")
        refused = self.press(self.signatures, {"do": "complete", "looked": "on", "left_out_right": "no"})
        self.assertContains(refused, review.NO_REASON, status_code=409)
        self.press(self.signatures, {"do": "complete", "looked": "on", "left_out_right": "yes"})
        self.assertContains(self.client.get(self.address(self.signatures)), "Leaving it out was right")
