"""A release compares the lineage record before it with the record after it (intevia/record_picture.py)."""
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase

from intevia import record_picture
from src.intevia.services import discussion_posts as posts
from tests import test_law_acts as law

EVENTS = "public.core_livingorganismevent"
LETTER = f"UPDATE {EVENTS} SET evidence_reference='forged' WHERE id=(SELECT max(id) FROM {EVENTS});"
FITTED = f"UPDATE {EVENTS} e SET l1_commitment=public.s015_0022_digest('s015r1',public.s015_0022_l1_preimage('{EVENTS}'::regclass,to_jsonb(e))) WHERE id=(SELECT max(id) FROM {EVENTS});"
TAKEN = f"UPDATE public.core_livingorganism SET head_event_id=(SELECT predecessor_id FROM {EVENTS} ORDER BY id DESC LIMIT 1) WHERE head_event_id=(SELECT max(id) FROM {EVENTS}); DELETE FROM {EVENTS} WHERE id=(SELECT max(id) FROM {EVENTS});"
FUNCTION = "CREATE OR REPLACE FUNCTION public.s015_0022_digest(prefix text, payload text) RETURNS text LANGUAGE sql IMMUTABLE AS $f$ SELECT prefix||':'||encode(sha256(convert_to(payload||' ','UTF8')),'hex') $f$;"
# What is done to the record, what the comparison says, and whether the state after shows it when it is read alone.
CHANGES = (
    ("one letter of one entry", LETTER, "links are not made again from their entries", True),
    ("the letter, with the entry's link made again to fit", LETTER + FITTED, "A chain differs", False),
    ("the last entry taken away and the head set back", TAKEN, "A chain differs", False),
    ("a new column on a table of entries", f"ALTER TABLE {EVENTS} ADD COLUMN note varchar(8);", "The layout", True),
    ("a column widened", "ALTER TABLE public.core_organismmembershiptransition ALTER COLUMN action TYPE varchar(64);", "The layout", False),
    ("the function that makes every link", FUNCTION, "the database's own function", True),
    ("the words of a post, which its chain only points to", "UPDATE public.core_discbody SET markdown='We meet on Mondays.';", "The words differ (post words", False),
)


class RecordPictureTests(TransactionTestCase):
    def test_each_change_to_the_record_is_found_by_the_comparison(self):
        """Every change is found against the picture before; four of them leave a state that looks right when it is read alone."""
        from tests.test_discussion_posts import DiscussionPostTests
        lo, owner = law.ordinary_birth()
        posts.start_topic(**DiscussionPostTests.board(self, lo, owner), thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4(),
                          title="Meeting", markdown="We meet on Sundays.")
        with transaction.atomic(), connection.cursor() as cursor:
            before = record_picture.picture(cursor)
            self.assertEqual(record_picture.compare(before, record_picture.picture(cursor)), [])
            for name, sql, words, shown in CHANGES:
                with self.subTest(name), transaction.atomic():
                    cursor.execute("SET LOCAL session_replication_role=replica")
                    cursor.execute(sql)
                    after = record_picture.picture(cursor)
                    self.assertIn(words, " ".join(record_picture.compare(before, after)))
                    self.assertEqual(bool(record_picture.unclean(after)), shown)
                    transaction.set_rollback(True)
