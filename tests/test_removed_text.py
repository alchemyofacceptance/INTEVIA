"""A ticked post is emptied, its Topic's title is removed, and every other change is still refused (migration 0267).

Also: a removed person's username cannot be taken by somebody else (direction 180, box 1).
"""
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings

from core import models, removal_press, support
from core.identity import retired_username_fingerprint
from src.intevia.services import cq
from src.intevia.services import discussion as disc
from src.intevia.services import discussion_posts as posts
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService
from tests import cq_settings_support as motions
from tests import test_board_corrects_copied_number as corrected
from tests import test_law_acts as fixtures
from tests import test_service_review_vote as sent_review
from tests import test_discussion_posts as discussion_posts_tests
from tests.test_uc1_office_page import signed_in

REFUSED = "S015 immutable or append-only row mutation refused"


class RemovedTextTests(TransactionTestCase):
    board = discussion_posts_tests.DiscussionPostTests.board
    read_args = discussion_posts_tests.DiscussionPostTests.read_args

    def refused(self, sql, params):
        with self.assertRaises(IntegrityError) as caught, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)
        self.assertIn(REFUSED, str(caught.exception))

    def test_a_ticked_post_is_emptied_with_its_title_and_nothing_else_can_be_changed(self):
        """The selected opening post is emptied and its title replaced with a removal label; their fingerprint keys are cleared, the removed lengths are recorded and the thread read supplies a removal time. The reply stays. The tested alterations and deletions outside the permitted removal are refused."""
        lo, owner = fixtures.ordinary_birth()
        args = self.board(lo, owner)
        ids = {"thread_uuid": uuid4(), "post_uuid": uuid4(), "request_uuid": uuid4()}
        topic = posts.start_topic(**(args | ids | {"title": "About Sam Reed", "markdown": "Sam Reed lives at 4 Mill Lane."}))
        reply = posts.reply(**(args | {"thread_uuid": topic["thread"], "post_uuid": uuid4(), "request_uuid": uuid4(),
                                       "markdown": "A reply that stays."}))
        with patch.object(support, "tell_team", lambda *a, **k: None):
            request = support.ask_removal(owner, key=uuid4())

        # Before the press, and for any change that is not the press's own, the database refuses as it always did.
        self.refused("UPDATE public.core_discbody SET markdown='' WHERE version_uuid=%s", [topic["version"]])
        self.refused("UPDATE public.core_discthread SET title='Title removed', title_key=NULL WHERE thread_uuid=%s",
                     [topic["thread"]])

        with transaction.atomic():
            emptied, titles = removal_press._texts(request, [topic["post"]], database_now())
            # In the same transaction a different change, and a text that was not ticked, are still refused.
            with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("UPDATE public.core_discbody SET markdown='' WHERE version_uuid=%s", [reply["version"]])
        self.assertEqual((emptied, titles), (1, 1))

        body = disc._rows("SELECT markdown, fingerprint_key FROM public.core_discbody WHERE version_uuid=%s", [topic["version"]])[0]
        row = disc._rows("SELECT title, title_key FROM public.core_discthread WHERE thread_uuid=%s", [topic["thread"]])[0]
        self.assertEqual((body["markdown"], body["fingerprint_key"], row["title"], row["title_key"]),
                         ("", None, "Title removed", None))
        kept = {(line.kind, line.length) for line in models.RemovedText.objects.all()}
        self.assertEqual(kept, {("POST", len("Sam Reed lives at 4 Mill Lane.")), ("TITLE", len("About Sam Reed"))})

        # A reader is told that the text was removed, and when. The reply is untouched.
        read = posts.read_thread(**self.read_args(args), thread_uuid=topic["thread"])
        opening, other = read["posts"][0], read["posts"][1]
        self.assertEqual((opening["markdown"], other["markdown"], other["removed_at"]), ("", "A reply that stays.", None))
        self.assertIsNotNone(opening["removed_at"])
        self.assertEqual(read["topic"]["title"], "Title removed")

        # Afterwards nothing can be put back, changed again or deleted.
        self.refused("UPDATE public.core_discbody SET markdown='Put back' WHERE version_uuid=%s", [topic["version"]])
        self.refused("DELETE FROM public.core_discbody WHERE version_uuid=%s", [topic["version"]])
        self.refused("UPDATE public.core_discthread SET title='Another title' WHERE thread_uuid=%s", [topic["thread"]])
        self.refused("DELETE FROM public.core_discthread WHERE thread_uuid=%s", [topic["thread"]])

    def test_another_persons_post_and_record_stay(self):
        """Removing the selected opening post and title leaves a different author's reply, version and body records unchanged."""
        lo, owner = fixtures.ordinary_birth()
        args = self.board(lo, owner)
        topic = posts.start_topic(**(args | {"thread_uuid": uuid4(), "post_uuid": uuid4(), "request_uuid": uuid4(),
                                             "title": "A topic", "markdown": "Selected words."}))
        other = fixtures.add_member(lo)
        reply = posts.reply(**(args | {"credential": other.credential, "thread_uuid": topic["thread"],
                                       "post_uuid": uuid4(), "request_uuid": uuid4(), "markdown": "Other person's exact words."}))
        def saved():
            return (disc._rows("SELECT * FROM public.core_discpost WHERE post_uuid=%s", [reply["post"]]),
                    disc._rows("SELECT * FROM public.core_discpostversion WHERE version_uuid=%s", [reply["version"]]),
                    disc._rows("SELECT * FROM public.core_discbody WHERE version_uuid=%s", [reply["version"]]))
        before = saved()
        self.assertEqual(before[0][0]["author_id"], other.pk)
        self.assertEqual(before[2][0]["markdown"], "Other person's exact words.")
        with patch.object(support, "tell_team", lambda *a, **k: None):
            request = support.ask_removal(owner, key=uuid4())
        with transaction.atomic():
            emptied, titles = removal_press._texts(request, [topic["post"]], database_now())
        self.assertEqual((emptied, titles), (1, 1))
        self.assertEqual(saved(), before)
        read = posts.read_thread(**self.read_args(args), thread_uuid=topic["thread"])
        self.assertEqual(read["posts"][0]["markdown"], "")
        self.assertIsNotNone(read["posts"][0]["removed_at"])
        self.assertEqual(read["topic"]["title"], "Title removed")
        self.assertEqual(read["posts"][1]["markdown"], "Other person's exact words.")
        self.assertIsNone(read["posts"][1]["removed_at"])

    def test_the_privacy_coordinator_reads_the_words_of_a_post_he_opens_and_of_no_other(self):
        """Direction 197, box 3. He sees where and when each post was written. A post's words reach him only once he
        opens that post; the opening is on the request's own path, where the person reads it; his tick sends the
        words in the press."""
        from core import removal
        lo, owner = fixtures.ordinary_birth()
        args = self.board(lo, owner)
        topic = posts.start_topic(**(args | {"thread_uuid": uuid4(), "post_uuid": uuid4(), "request_uuid": uuid4(),
                                             "title": "Summer fair", "markdown": "I can host it at 4 Mill Lane."}))
        reply = posts.reply(**(args | {"thread_uuid": topic["thread"], "post_uuid": uuid4(), "request_uuid": uuid4(),
                                       "markdown": "A reply nobody asked him to judge."}))
        with patch.object(support, "tell_team", lambda *a, **k: None):
            request = support.ask_removal(owner, key=uuid4())
        officer = fixtures.add_member(lo)
        with patch.object(support, "is_privacy_coordinator", lambda identity: identity.pk == officer.pk):
            listed = removal.posts(owner)
            self.assertEqual({str(row["post_uuid"]) for row in listed}, {str(topic["post"]), str(reply["post"])})
            self.assertNotIn("markdown", listed[0])
            self.assertEqual(removal.post_words(request), {}, "No post is open, so no word of any post is read.")
            with self.assertRaisesMessage(support.Refused, "Only the INTEVIA Privacy Coordinator"):
                removal.open_post(owner, request, topic["post"])
            with self.assertRaisesMessage(support.Refused, "not a post of this person"):
                removal.open_post(officer, request, uuid4())
            removal.open_post(officer, request, topic["post"])
            removal.open_post(officer, request, topic["post"])
            self.assertEqual(removal.post_words(request), {str(topic["post"]): "I can host it at 4 Mill Lane."})
            self.assertEqual([row["strong"] for row in removal.path(request, for_person=True)].count(
                "The Privacy Coordinator read the words of one of your posts"), 1)
            removal.tick_posts(officer, request, [str(topic["post"]), str(reply["post"])],
                               shown=[str(topic["post"]), str(reply["post"])])
            self.assertEqual(removal.ticked_posts(request), [topic["post"]], "A post he has not opened cannot be ticked.")

    def test_a_removed_persons_username_cannot_be_taken_by_somebody_else(self):
        """Only the locked fingerprint is kept. Registration answers as it does for any username that is taken."""
        models.RetiredUsername.objects.create(fingerprint=retired_username_fingerprint("sam.reed"), at=database_now())
        self.assertTrue(LearnerRegistrationService._username_unavailable("sam.reed", "sam.reed"))
        self.assertFalse(LearnerRegistrationService._username_unavailable("someone.else", "someone.else"))
        self.assertNotIn("sam", models.RetiredUsername.objects.get().fingerprint)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheWordsABodyDecidedTests(corrected.CopiedAsThree, TransactionTestCase):
    def test_only_somebody_whose_words_were_put_to_a_vote_reads_that_those_words_stay(self):
        """Rulings ADV and ADZ. It stands after the line on a post's own words, and reads in the past after the removal."""
        from django.urls import reverse

        from core import removal_pages
        self.check_every_article()
        signed_in(self.chair).post(self.send)
        line = "Words of yours that were put forward for a vote stay as they are, even where they name you."
        with patch.object(support, "tell_team", lambda *a, **k: None):
            theirs, other = (support.ask_removal(person, key=uuid4()) for person in (self.chair, self.people[2]))
        page = signed_in(self.chair).get(reverse("support_request", args=[theirs.request_uuid])).content.decode()
        own_words, titles = page.index("tell the Privacy Coordinator, and its words can go too."), page.index("The title of a Topic you started")
        self.assertTrue(own_words < page.index(line) < titles, "Its place is after the line on a post's own words.")
        self.assertNotContains(signed_in(self.people[2]).get(reverse("support_request", args=[other.request_uuid])), line)
        self.assertIn("Words of yours that were put forward for a vote were kept as they are, even where they name you.",
                      removal_pages.stays(self.chair, boards=True, done=True, request=theirs))

    def test_the_words_of_a_carried_vote_stay_when_the_person_who_put_it_is_removed(self):
        """Finding 303. A ticked post could be the very words that a Board voted on. The press emptied them, and the
        Board's decision then read "Wording decided" with nothing under it."""
        from django.urls import reverse

        from core import policy_add, removal, removal_pages
        self.check_every_article()
        signed_in(self.chair).post(self.send)
        thread = sent_review.review._thread(self.project, 1)
        journey = self.place | {"thread_uuid": thread}
        motions.settle(journey, motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"],
                                                    self.people), self.people)
        result = disc._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE'", [thread])[0]["act_uuid"]
        page = reverse("discussion_result", args=[self.lo.organism_id, self.board.circle_uuid, thread, result])
        decided = "The Board has checked INTEVIA&#x27;s copy of our constitution"
        self.assertContains(signed_in(self.people[2]).get(page), decided)
        category = policy_add.board_place(self.chair.credential, self.lo.organism_id)[1]
        plain = posts.reply(**(journey | {"credential": self.chair.credential, "category_uuid": category, "post_uuid": uuid4(),
                                          "request_uuid": uuid4(), "markdown": "I live at 4 Mill Lane."}))
        opening = next(row["post_uuid"] for row in removal.posts(self.chair) if row["post_number"] == 1)
        both = [str(opening), str(plain["post"])]
        with patch.object(support, "tell_team", lambda *a, **k: None), patch.object(
                support, "is_privacy_coordinator", lambda identity: identity.pk == self.founder.pk):
            request = support.ask_removal(self.chair, key=uuid4())
            for post in both:
                removal.open_post(self.founder, request, post)
            removal.tick_posts(self.founder, request, both, shown=both)
        self.assertEqual({str(row["post_uuid"]): row["permanent"] for row in removal.posts(self.chair)}, {both[0]: True, both[1]: False})
        self.assertEqual({str(row["post_uuid"]): row["put_forward"] for row in removal.posts(self.chair)}, {both[0]: True, both[1]: False})
        self.assertEqual([str(post) for post in removal.ticked_posts(request)], both[1:])
        self.assertIn("The title of a Topic you started stays as you wrote it.",
                      removal_pages.stays(self.chair, boards=True, request=request))
        with transaction.atomic():
            self.assertEqual(removal_press._texts(request, removal.ticked_posts(request), database_now()), (1, 0))
        self.assertEqual([str(post) for post in removal.ticked_posts(request)], both[1:], "The page after the removal counts it still.")
        self.assertContains(signed_in(self.people[2]).get(page), decided)
