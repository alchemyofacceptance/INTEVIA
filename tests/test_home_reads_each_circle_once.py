"""Home, a Circle's page and a discussion ask each question once, however many categories and Circles there are (direction 248)."""

import threading
from unittest import mock
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from core import discussion_pages, home_discussions
from src.intevia.services import circle_commands, discussion, discussion_posts, member_navigation
from tests.test_circle_vacancy_episode import form_with_members


def questions(read):
    """How many times this read asks the database, with the transaction's own words left out."""
    with CaptureQueriesContext(connection) as asked:
        read()
    return sum(not row["sql"].startswith(("BEGIN", "COMMIT", "SAVEPOINT", "RELEASE", "SET ")) for row in asked)


class EachCircleIsReadOnceTests(TransactionTestCase):
    def setUp(self):
        self.fixture, self.circle = form_with_members()
        self.person, self.owner = self.fixture.actor, self.fixture.lo

    def scope(self, circle):
        return {"credential": self.person.credential, "organism_uuid": self.owner.organism_id,
                "circle_uuid": circle.circle_uuid}

    def topic(self, circle):
        scope = self.scope(circle)
        category = next(row for row in discussion.board_categories(**scope)["categories"] if row["can_start_topic"])
        discussion_posts.start_topic(**scope, category_uuid=category["category_uuid"], thread_uuid=uuid4(),
                                     post_uuid=uuid4(), request_uuid=uuid4(), title="Where we meet", markdown="Words.")

    def another_circle(self):
        with mock.patch.object(circle_commands, "check_creation_allowance", lambda *args, **kwargs: None):
            return self.fixture.form()

    def home(self):
        cards = home_discussions.cards_or_none(self.person.credential)
        self.assertIsNotNone(cards, "Home must read its cards.")
        return cards

    def test_more_categories_ask_no_more_questions(self):
        """Direction 248. Four more categories on a Circle's discussion leave the count of questions the same: Home, the Circle's page, the discussion."""
        self.topic(self.circle)
        scope = self.scope(self.circle)
        reads = {
            "Home": self.home,
            "the Circle's page": lambda: member_navigation.member_navigation(
                **scope, include_discussion=True, include_activity=True, include_people=True),
            "the discussion": lambda: discussion_pages._read_page(*scope.values(), None),
        }
        before = {name: questions(read) for name, read in reads.items()}
        for number in range(4):
            discussion.create_category(**scope, category_uuid=uuid4(), request_uuid=uuid4(), name=f"More {number}")
        self.assertEqual({name: questions(read) for name, read in reads.items()}, before)

    def test_a_circle_with_nothing_for_home_asks_nothing_more(self):
        """Direction 248. Home asks the same few questions with one Circle and with four, while the reader has written in none; and no Circle asks about another."""
        page = lambda: member_navigation.member_navigation(**self.scope(self.circle), include_discussion=True, include_activity=True)
        home, first = questions(self.home), questions(page)
        for _ in range(3):
            self.another_circle()
        self.assertEqual(questions(self.home), home)
        # The page names each Circle of the organisation in its directory: one question for each, and no other.
        self.assertEqual(questions(page), first + 3)

    def test_each_circle_the_reader_wrote_in_costs_the_same(self):
        """Direction 248. Each further Circle with the reader's own Topic adds the same number of questions."""
        self.topic(self.circle)
        counts = [questions(self.home)]
        for _ in range(3):
            self.topic(self.another_circle())
            counts.append(questions(self.home))
        steps = {later - sooner for sooner, later in zip(counts, counts[1:])}
        self.assertEqual(len(steps), 1, counts)
        listed, = self.home()["organisations"]
        self.assertEqual(sum(group["count"] for group in listed["groups"]), 4, "Every Circle's Topic is still listed.")

    def test_the_office_is_asked_for_only_where_it_decides(self):
        """Direction 248, migration 0246. A member's reading does not ask who coordinates; a Coordinators' category still does."""
        ask = "SELECT public.disc_audience(%s,%s,%s,%s,public.intevia_clock_statement())"
        with transaction.atomic(), connection.cursor() as cursor:
            place = [self.owner.pk, self.circle.pk, self.person.pk]
            cursor.execute(ask, [*place, "COORDINATORS"])
            self.assertEqual(cursor.fetchone(), (True,), "The control: this reader coordinates the Circle.")
            cursor.execute("CREATE OR REPLACE FUNCTION public.disc_office(p_lo bigint,p_circle bigint,p_person bigint,p_cut timestamptz) "
                           "RETURNS jsonb LANGUAGE sql STABLE AS 'SELECT NULL::jsonb'")
            cursor.execute(ask, [*place, "MEMBERS"])
            self.assertEqual(cursor.fetchone(), (True,))
            cursor.execute(ask, [*place, "COORDINATORS"])
            self.assertEqual(cursor.fetchone(), (False,), "Without the office, the Coordinators' category stays shut.")
            transaction.set_rollback(True)

    def test_home_waits_for_nobody_and_holds_nobody(self):
        """Direction 248. While somebody else holds this person's row and the organisation's, Home's cards are read; and the read cannot write."""
        self.topic(self.circle)
        answer = {}

        def read():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout='3s'")
                answer["cards"] = home_discussions.cards_or_none(self.person.credential)
            finally:
                connections["default"].close()

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM public.core_identity WHERE id=%s FOR UPDATE", [self.person.pk])
            cursor.execute("SELECT public.s015_lock_organisms(ARRAY[%s]::uuid[])", [self.owner.organism_id])
            reader = threading.Thread(target=read)
            reader.start()
            reader.join(30)
        self.assertIsNotNone(answer.get("cards"), "Home waited for a lock.")
        self.assertEqual(len(answer["cards"]["organisations"]), 1)

        state = []
        with mock.patch.object(home_discussions, "cards", side_effect=lambda credential: state.append(
                discussion._rows("SELECT current_setting('transaction_read_only') AS locked")[0]["locked"])):
            home_discussions.cards_or_none(self.person.credential)
        self.assertEqual(state, ["on"])
