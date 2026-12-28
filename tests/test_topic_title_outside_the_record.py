"""A new Topic's title is shown on its page and is not in the permanent record (C1-1536, migration 0264)."""
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from src.intevia.services import discussion as disc
from src.intevia.services import discussion_posts as posts
from tests import test_law_acts as fixtures
from tests import test_discussion_posts as discussion_posts_tests

TITLE = "Repairs to the hall roof"


class TopicTitleTests(TransactionTestCase):
    board = discussion_posts_tests.DiscussionPostTests.board
    refused = discussion_posts_tests.DiscussionPostTests.refused

    def test_the_title_is_on_the_page_and_only_its_fingerprint_is_in_the_record(self):
        """The listed Topic shows its title, while its permanent act contains the matching fingerprint rather than the title words. The same request returns the same receipt; the tested changed request and attempted direct recording of title words are refused."""
        lo, owner = fixtures.ordinary_birth()
        args = self.board(lo, owner)
        start = args | {"thread_uuid": uuid4(), "post_uuid": uuid4(), "request_uuid": uuid4(),
                        "title": TITLE, "markdown": "The surveyor's report is in the Library."}
        topic = posts.start_topic(**start)

        # A member reads the title where they always did.
        listed = posts.category_topics(**args)
        self.assertEqual([row["title"] for row in listed if row["thread_uuid"] == topic["thread"]], [TITLE])

        # The permanent record holds a fingerprint and not the words. The key is on the Topic's row alone.
        act = disc._rows("SELECT payload, payload::text AS written FROM public.core_discpostact WHERE act_uuid=%s",
                         [topic["act"]])[0]
        row = disc._rows("""SELECT title, octet_length(title_key) AS key_bytes,
                                   public.discp_body_fingerprint(title_key, title) AS fingerprint
                              FROM public.core_discthread WHERE thread_uuid=%s""", [topic["thread"]])[0]
        self.assertNotIn("title", act["payload"])
        self.assertNotIn(TITLE, act["written"])
        self.assertEqual((row["title"], row["key_bytes"]), (TITLE, 32))
        self.assertEqual(act["payload"]["title_fingerprint"], row["fingerprint"])

        # Pressed twice: the same request gives the same receipt, and one Topic.
        self.assertEqual(posts.start_topic(**start), topic)
        # The same request with another title is refused, as a changed request always was.
        self.refused("DISC_REQUEST_CONFLICT", lambda: posts.start_topic(**(start | {"title": "Another title"})))

        # Nobody can put a title into the record by going round the executor.
        with self.assertRaises(IntegrityError) as plain, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""INSERT INTO public.core_discpostact(act_uuid,board_uuid,operation,actor_id,actor_epoch,
                authority_source,payload,fingerprint,received_at)
                SELECT k.key,a.board_uuid,a.operation,a.actor_id,a.actor_epoch,a.authority_source,x.p,
                       public.disc_fingerprint(x.p),public.intevia_clock_statement()
                  FROM public.core_discpostact a CROSS JOIN LATERAL (SELECT %s::uuid AS key) k
                  CROSS JOIN LATERAL (SELECT (a.payload - 'title_fingerprint') || jsonb_build_object(
                      'request',k.key,'thread',%s::uuid,'post',%s::uuid,'title',%s::text) AS p) x
                 WHERE a.act_uuid=%s""", [uuid4(), uuid4(), uuid4(), TITLE, topic["act"]])
        self.assertEqual(plain.exception.__cause__.diag.message_primary, "DISC_POST_INPUT")
