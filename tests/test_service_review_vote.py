"""The Board's review of its constitution is sent to the Board and closed by its vote (direction 138, box R3)."""

from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, service_project_review as review, service_projects
from core.founding import constitution_words
from src.intevia.services import circle_commands as circles
from src.intevia.services import cq
from src.intevia.services import discussion as disc
from src.intevia.services import discussion_posts as posts
from tests import cq_authority_support as board_support
from tests import cq_settings_support as motions
from tests import test_cq_authority as authority
from tests.test_service_project_review import ReviewFixture
from tests.test_uc1_office_page import signed_in

RIGHT = "2.2 The trustees may raise and spend funds for those objects."


class VoteFixture(ReviewFixture):
    #: Which trustee is the Chair. The founder is the Organisation Coordinator; trustee 1 is the Board's Coordinator.
    chair_at = 1
    #: The copy speaks of trustees alone, so the founder answers that no other member votes.
    members_vote = "NO"

    def seat_a_chair(self):
        board_support.appoint_board_chairs(self.lo, self.founder, self.people[self.chair_at])

    def configure(self, scope, changes):
        """The founder answers what the switch needs, and voting is then switched on."""
        motions.record_essential_answers(self.lo.organism_id, members=self.members_vote)
        return motions.configure(self, scope, changes)

    def setUp(self):
        """An open Board that votes, its Chair seated, and a review in which one trustee holds every article."""
        super().setUp()
        self.chair = self.people[self.chair_at]
        self.seat_a_chair()
        self.configure(self.scope, {"enabled": True})
        self.place = self.scope | {"circle_uuid": self.board.circle_uuid}
        circles.activate(**self.place, request_uuid=uuid4())
        board_support.appoint_board_coordinator(self.lo, self.board, self.founder, self.people[1])
        disc.ensure_board(**self.place, request_uuid=uuid4())
        self.project = service_projects.look(self.board)[0][0]
        self.rows = list(self.project.activities.all())
        coordinates = [self.lo.organism_id, self.board.circle_uuid, self.project.project_uuid]
        self.own, self.send = reverse("service_project", args=coordinates), reverse("service_project_send", args=coordinates)

    def check_every_article(self):
        kit = self.people[2]
        for row in self.rows:
            service_projects.take(row, kit)
        service_projects.complete(self.rows[0], kit, {"looked": True, "clauses": {}})
        service_projects.complete(self.rows[1], kit, {"looked": True, "clauses": {"2": {
            "label": "clause 2.2", "entered": "2.2 The trustees may raise funds for those objects.", "right": RIGHT}}})
        service_projects.complete(self.rows[2], kit, {"looked": True, "left_out_right": True, "reason": ""})

    def sent(self):
        self.check_every_article()
        answer = signed_in(self.chair).post(self.send)
        self.assertEqual(answer.status_code, 302)
        thread = review._thread(self.project, 1)
        self.assertIn(str(thread), answer["Location"])
        journey = self.place | {"thread_uuid": thread}
        ballot = motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"],
                                     self.people)
        return journey, ballot



@override_settings(ALLOWED_HOSTS=["testserver"])
class ReviewClosingVoteTests(VoteFixture, TransactionTestCase):
    def test_the_chair_sends_the_review_only_when_every_article_is_checked(self):
        """TAR-1: R3 page. Before the last article the Chair's press sends nothing; after it, the Board has a Topic quoting the correction and naming who checked each article."""
        chair = signed_in(self.chair)
        self.assertContains(chair.get(self.own), "3 are still to check.")
        chair.post(self.send)
        self.assertIsNone(review.latest(self.project))
        self.check_every_article()
        words = review.vote_words(self.project)
        self.assertIn(f"The document says “{RIGHT}”", words)
        self.assertIn("Article 1: Name:", words)
        self.assertIn("This vote makes no new version of the constitution.", words)
        self.assertNotIn("version 2", words)
        self.assertIn("Agreed by", words)
        self.assertEqual(chair.post(self.send).status_code, 302)
        self.assertContains(chair.get(self.own), "With the Board for its vote")
        with self.assertRaises(service_projects.Refused):
            service_projects.reopen(self.rows[0], self.chair)

    def test_a_board_that_decides_only_at_a_meeting_is_offered_no_vote(self):
        """Direction 513. The page says why, an older page's press says why, and the checked articles stand."""
        from core import outside_meeting, voting_rules
        self.check_every_article()
        chair, url = signed_in(self.chair), outside_meeting.link(self.lo.organism_id)
        self.assertContains(chair.get(self.own), "Send to the Board")
        page = signed_in(self.founder).get(url + "?change=1")
        found = voting_rules.clauses_to_name(self.lo)
        self.assertEqual(signed_in(self.founder).post(url, dict(
            seen=page.context["seen"], answer="NO", clause=found[0].pk if found else "9")).status_code, 302)
        for shown in (chair.get(self.own), chair.post(self.send, follow=True)):
            self.assertContains(shown, "The trustees can decide only at a meeting.")
            self.assertNotContains(shown, "Send to the Board")
        self.assertEqual(review.askings(self.project), [])
        self.assertEqual(service_projects.count(self.project), (len(self.rows), len(self.rows)))

    def test_a_carried_vote_completes_the_review_and_the_constitutions_page_says_so(self):
        """TAR-1: R3 carried. The Board votes in favour: the review is Complete, and the constitution's page says Confirmed by the Board, counts the correction, and speaks of no new version of the law."""
        journey, ballot = self.sent()
        motions.settle(journey, ballot, self.people)
        trustee = signed_in(self.people[2])
        self.assertContains(trustee.get(self.own), "Confirmed by the Board")
        self.project.refresh_from_db()
        self.assertEqual((self.project.status, self.project.completed_how), (service_projects.Status.COMPLETE, "VOTE"))
        binding = constitution_words.names(self.lo.organism_id)["binding"]
        law = trustee.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertContains(law, "after checking it article by article")
        self.assertContains(law, "1 clause was copied wrongly, and the Board has confirmed the right words.")
        self.assertNotContains(law, "version 2")
        # Direction 144, box 2: the clause as recorded, then the right words, linked to the vote.
        self.assertContains(law, "The right words, confirmed by the Board on")
        self.assertContains(law, RIGHT)
        self.assertContains(law, "Recorded above as: “2.2 The trustees may raise funds for those objects.”")
        library = trustee.get(reverse("organisation_library", args=[self.lo.organism_id]))
        self.assertContains(library, "1 clause was copied wrongly.")

    def test_a_lost_vote_changes_nothing_and_the_chair_can_reopen_and_ask_again(self):
        """TAR-1: R3 lost. The Board votes against: the review says the Board did not confirm it, stays open, and an article can be reopened."""
        journey, ballot = self.sent()
        for person in self.people:
            self.cast(journey, ballot, person, "NOT_QUALIFIED")
        self.closed(journey, ballot)
        self.assertContains(signed_in(self.chair).get(self.own), "The Board did not confirm this.")
        self.project.refresh_from_db()
        self.assertNotEqual(self.project.status, service_projects.Status.COMPLETE)
        service_projects.reopen(self.rows[1], self.chair)
        self.assertEqual(models.ServiceProjectActivity.objects.get(pk=self.rows[1].pk).status,
                         service_projects.ActivityStatus.IN_PROGRESS)

    def test_a_withdrawn_review_can_be_sent_again(self):
        """Direction 213, box 1. The Chair withdraws the question before voting opens: the review says so, an article
        can be reopened, and the Chair can send the review again."""
        self.check_every_article()
        chair = signed_in(self.chair)
        self.assertEqual(chair.post(self.send).status_code, 302)
        first = self.place | {"thread_uuid": review._thread(self.project, 1), "credential": self.chair.credential}
        cq.withdraw(**first, request_uuid=uuid4())
        page = chair.get(self.own)
        self.assertNotContains(page, "With the Board for its vote")
        self.assertContains(page, "The question was withdrawn on ")
        self.assertTrue(review.ConstitutionReview().may_reopen(self.rows[1], self.chair))
        self.assertEqual(chair.post(self.send).status_code, 302)
        self.assertEqual(len(review.askings(self.project)), 2)
        self.assertContains(chair.get(self.own), "With the Board for its vote")

    def test_a_clause_wrongly_left_out_is_said_in_the_vote_with_its_words(self):
        """Direction 213, box 1. A trustee says that the third article should not have been left out. The vote says so,
        with that article's words, and never that nothing was wrong. Carried, the constitution's page shows those words."""
        kit, missing = self.people[2], "Signed by the first trustees, who hold office until the first meeting."
        models.ConstitutionClause.objects.filter(pk=self.rows[2].about_id).update(words=missing)
        for row in self.rows:
            service_projects.take(row, kit)
        for row in self.rows[:2]:
            service_projects.complete(row, kit, {"looked": True, "clauses": {}})
        service_projects.complete(self.rows[2], kit, {"looked": True, "left_out_right": False, "reason": "It sets a term of office."})
        words = review.vote_words(self.project)
        self.assertNotIn("No clause was found copied wrongly", words)
        self.assertNotIn("confirms that the copy says what the document says", words)
        self.assertIn("1 clause was left out of the copy and should not have been, and its words are below.", words)
        for part in (missing, "It sets a term of office.", "Not part of the rules."):
            self.assertIn(part, words)
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        journey = self.place | {"thread_uuid": review._thread(self.project, 1)}
        ballot = motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"], self.people)
        motions.settle(journey, ballot, self.people)
        trustee, binding = signed_in(kit), constitution_words.names(self.lo.organism_id)["binding"]
        topic = reverse("discussion_topic", args=[self.lo.organism_id, self.board.circle_uuid, journey["thread_uuid"]])
        self.assertContains(trustee.get(topic), missing)
        law = trustee.get(reverse("organisation_law_version", args=[self.lo.organism_id, binding, 1]))
        self.assertContains(law, missing)
        self.assertContains(law, "1 clause was left out of the copy and should not have been, and the Board has confirmed its words.")
        shown = review.right_words(self.lo.organism_id)
        self.assertEqual([row["words"] for row in shown["left_out"]], [missing])
        self.assertNotIn("INTEVIA's copy says what the document says.", review.confirmed_lines(self.project))
        # Words that no vote showed are not published as the Board's.
        models.ConstitutionClause.objects.filter(pk=self.rows[2].about_id).update(words="Other words.")
        self.assertEqual(review.right_words(self.lo.organism_id)["left_out"], [])


@override_settings(ALLOWED_HOSTS=["testserver"])
class AChairWhoIsNoCoordinatorTests(VoteFixture, TransactionTestCase):
    chair_at = 2

    def test_a_chair_who_coordinates_nothing_sends_the_review_and_the_board_votes(self):
        """TAR-1: direction 144. The Chair is neither the Organisation Coordinator nor the Board's Coordinator: the press still opens the Board's vote, and it carries."""
        self.assertNotIn(self.chair, (self.founder, self.people[1]))
        journey, ballot = self.sent()
        motions.settle(journey, ballot, self.people)
        self.assertTrue(review.latest(self.project)["result"]["carried"])


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheVotesWordsAreTheReviewsTests(VoteFixture, TransactionTestCase):

    def test_the_chair_cannot_edit_the_words_of_the_reviews_vote(self):
        """TAR-1: direction 153. The Chair sends the review and then tries to change the vote's words: the edit page refuses and says why, the edit service refuses too, and the words stay as sent."""
        self.check_every_article()
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        thread = review._thread(self.project, 1)
        journey = self.place | {"thread_uuid": thread, "credential": self.chair.credential}
        sent = cq.phase(**journey)["version"]
        post = disc._rows("SELECT post_uuid FROM public.core_discpost WHERE thread_uuid=%s AND post_number=1", [thread])[0]["post_uuid"]
        page = signed_in(self.chair).get(reverse("discussion_edit_form", args=[self.lo.organism_id, self.board.circle_uuid,
                                                                               thread, post]))
        self.assertContains(page, "the Board votes on exactly these words", status_code=409)
        self.assertNotContains(page, "<textarea", status_code=409)
        with self.assertRaises(disc.DiscussionRefused) as refused:
            posts.edit_post(**journey, category_uuid=uuid4(), post_uuid=post, predecessor=sent, request_uuid=uuid4(),
                            markdown="The Board meets on Fridays.")
        self.assertEqual(refused.exception.code, "REVIEW_VOTE_WORDS")
        self.assertEqual(cq.phase(**journey)["version"], sent)


for _name, _value in vars(authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")) and not hasattr(TransactionTestCase, _name) and _name not in vars(VoteFixture):
        setattr(VoteFixture, _name, _value)
