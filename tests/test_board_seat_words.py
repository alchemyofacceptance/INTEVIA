"""Direction 140, box 1: the words are the vote. INTEVIA writes a seat vote's words, nobody edits them, and a result counts for a seat only with those words."""

from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import board_seats, models
from src.intevia.services import cq, discussion, discussion_posts
from tests import test_board_vote_subject as subjects


class BoardSeatWordsTests(TransactionTestCase):
    def setUp(self):
        subjects.BoardVoteSubjectTests.setUp(self)

    def carried(self, act, member, **said):
        return subjects.BoardVoteSubjectTests.carried(self, act, member, **said)

    def test_the_words_of_a_seat_vote_cannot_be_edited_and_the_refusal_says_why(self):
        """TAR-1, direction 140, box 1: the reported fault was that replacing a trustee vote with words about Friday meetings could still give a seat. The attempted edit is now refused with the reason, and the recorded version stays."""
        thread = board_seats.ask_board(self.founder.credential, self.founder, self.owner, self.board, "fill",
                                       self.member.pk, no_term=True)
        journey = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                       circle_uuid=self.board["circle"].circle_uuid, thread_uuid=thread)
        with connection.cursor() as cursor:
            cursor.execute("SELECT post_uuid FROM public.core_discpost WHERE thread_uuid=%s AND post_number=1", [thread])
            post, = cursor.fetchone()
        version = cq.phase(**journey)["version"]
        with self.assertRaises(discussion.DiscussionRefused) as refused:
            discussion_posts.edit_post(**journey, category_uuid=uuid4(), post_uuid=post, predecessor=version,
                                       request_uuid=uuid4(), markdown="The Board meets on Fridays.")
        self.assertEqual(refused.exception.code, "BOARD_SEAT_WORDS")
        self.assertIn("They cannot be edited.", str(refused.exception))
        self.assertEqual(cq.phase(**journey)["version"], version)

    def test_a_carried_vote_whose_words_are_not_the_kept_words_gives_no_seat(self):
        """TAR-1: box 1. A carried vote offers the seat only while its wording is the wording kept with the subject; otherwise it is offered for nothing and its page says so."""
        result = self.carried("fill", self.member.pk, no_term=True)
        self.assertEqual([row["result"] for row in board_seats.decisions(
            self.owner, self.board, self.founder, "fill", self.member.pk)], [result])
        subject = models.BoardVoteSubject.objects.get(act="fill")
        models.BoardVoteSubject.objects.filter(pk=subject.pk).update(words="The Board meets on Fridays.")
        self.assertEqual(board_seats.decisions(self.owner, self.board, self.founder, "fill", self.member.pk), [])
        self.assertIsNone(board_seats.offer_seat(self.founder, self.owner, self.member.pk, decision=str(result), no_term=True))
        self.assertIn("changes no seat", board_seats.outcome(self.owner.organism_id, subject.thread_uuid)[-1])
