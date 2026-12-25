"""No number of askings is too many: each one is found, and its words stay fixed (Alpha-9's 210)."""
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase

from core import board_confirmation
from src.intevia.services import discussion_posts


class EveryRoundTests(SimpleTestCase):
    def test_every_asking_is_found(self):
        """However many times the Board was asked, all of them are read, and none that was never made."""
        for asked in (0, 1, 15, 16, 17, 32, 70):
            with self.subTest(asked=asked), mock.patch.object(
                    board_confirmation, "rounds_of", lambda numbers, asked=asked: [n for n in numbers if n <= asked]):
                self.assertEqual(board_confirmation.every_round(lambda number: number), list(range(1, asked + 1)))

    def test_the_words_of_a_reviews_thirteenth_vote_are_fixed_too(self):
        """A review's vote is known by its number, and there is no last number. Another Topic is not one of them."""
        project = uuid4()
        with mock.patch.object(discussion_posts.disc, "_rows", lambda *_: [{"project_uuid": project, "topics": 13}]):
            self.assertTrue(discussion_posts.review_vote_words(discussion_posts.review_vote_thread(project, 13), uuid4()))
            self.assertFalse(discussion_posts.review_vote_words(uuid4(), uuid4()))
