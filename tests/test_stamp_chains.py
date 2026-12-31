"""The chains the hourly stamp reads are every chain this database has, and its login can read them and change nothing."""
from io import StringIO
from pathlib import Path
import re
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import SimpleTestCase, TransactionTestCase, override_settings

import core
from core import stamp_watch
from ops.stamp import stamp
from ops.stamp.receipts.check_record import check
from src.intevia.services import inherited_laws, root_genesis
from src.intevia.services.clock import database_now
from tests import root_genesis_support, test_law_acts as law

LINKED = """SELECT c.relname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
             WHERE a.attname='l1_commitment' AND NOT a.attisdropped AND c.relkind='r'
               AND c.relnamespace='public'::regnamespace"""


class StampChainTests(TransactionTestCase):
    def test_every_linked_table_is_in_the_map_the_stamp_reads(self):
        """A table whose rows carry a link belongs to a chain. Each one is in the database's own map, so a chain added later is stamped or this test fails."""
        with connection.cursor() as cursor:
            cursor.execute(LINKED)
            linked = {row[0] for row in cursor.fetchall()}
            cursor.execute("SELECT event_table FROM public.s015_anchor_map()")
            mapped = {row[0] for row in cursor.fetchall()}
            def rows(sql, limit):
                cursor.execute(sql)
                return cursor.fetchall()
            with patch.object(stamp, "rows", rows):
                self.assertEqual({row[2] for row in stamp.kinds()}, linked)
        self.assertEqual(len(mapped), 13)
        self.assertEqual(linked, mapped)

    def test_the_stamps_login_reads_the_chains_and_can_change_nothing(self):
        """With grants.sql run as written, the login reads a chain, cannot read a person, and cannot write."""
        sql = (Path(__file__).parents[1] / "ops/stamp/grants.sql").read_text(encoding="utf-8").replace("intevia_stamp", "test_intevia_stamp")
        sql = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql)
            cursor.execute("SET LOCAL ROLE test_intevia_stamp")
            cursor.execute("SELECT anchor_token, event_table FROM public.s015_anchor_map()")
            pairs = cursor.fetchall()
            self.assertEqual(len(pairs), 13)
            for pair in pairs:
                for table in pair:
                    cursor.execute("SELECT has_table_privilege(current_user, %s, 'SELECT')", ["public." + table])
                    self.assertTrue(cursor.fetchone()[0], table)
                    cursor.execute(f"SELECT count(*) FROM public.{connection.ops.quote_name(table)}")
            cursor.execute("SELECT * FROM public.cv_stamp_faults()")
            self.assertEqual(cursor.fetchall(), [])
            for refused in ("SELECT count(*) FROM public.core_decisionreasonsline",
                            "SELECT count(*) FROM public.core_ballotthought",
                            "SELECT count(*) FROM public.core_identity", "DELETE FROM public.core_livingorganismevent",
                            "SELECT count(*) FROM public.core_discbody"):
                with self.subTest(refused=refused), self.assertRaisesRegex(DatabaseError, "permission denied"), transaction.atomic():
                    cursor.execute(refused)
            transaction.set_rollback(True)


class TheWholeRecordTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def rows(self, sql, limit=None):
        # The stamp's own SQL, by this connection in place of psql.
        with connection.cursor() as cursor:
            cursor.execute(sql.replace("%", "%%"))
            return [["" if value is None else str(value) for value in row] for row in cursor.fetchall()]

    def test_a_changed_entry_a_removed_one_are_found_by_the_whole_reading(self):
        """With its stored link left alone, a changed entry escapes the hourly look at the newest links. The daily reading of the whole record finds it, and names the chain. So with an entry taken out from the middle."""
        root = root_genesis.execute(root_genesis_support.command())
        inherited_laws.enter_charters(root.founder_identity.credential, root)
        events = "public.core_livingorganismevent"
        with patch.object(stamp, "rows", self.rows), patch("builtins.print"):
            self.assertEqual(stamp.full(), [], "An untouched record holds.")
            for change in (f"UPDATE {events} SET evidence_reference='forged' WHERE living_organism_id=%s AND sequence=1",
                           f"DELETE FROM {events} WHERE living_organism_id=%s AND sequence=2"):
                with self.subTest(change=change), transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SET LOCAL session_replication_role=replica")
                    cursor.execute(change, [root.pk])
                    self.assertEqual(cursor.rowcount, 1)
                    self.assertEqual(stamp.full(), [("core_livingorganism", str(root.organism_id))])
                    transaction.set_rollback(True)

    def test_the_whole_reading_checks_the_anchor_as_well_as_the_entries(self):
        """An older head and a mandatory chain with no entries are both wrong."""
        root = root_genesis.execute(root_genesis_support.command())
        inherited_laws.enter_charters(root.founder_identity.credential, root)
        with patch.object(stamp, "rows", self.rows), patch("builtins.print"):
            self.assertEqual(stamp.full(), [])
            for sql in ("UPDATE core_livingorganism SET head_event_id=(SELECT id FROM core_livingorganismevent "
                        "WHERE living_organism_id=%s AND sequence=1) WHERE id=%s",
                        "DELETE FROM core_livingorganismevent WHERE living_organism_id=%s"):
                with self.subTest(sql=sql), transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SET LOCAL session_replication_role=replica")
                    cursor.execute(sql, [root.pk] * sql.count("%s"))
                    self.assertGreater(cursor.rowcount, 0)
                    self.assertEqual(stamp.full(), [("core_livingorganism", str(root.organism_id))])
                    transaction.set_rollback(True)

    def test_the_export_uses_hex_regardless_of_the_database_display_setting(self):
        """A valid PostgreSQL display choice must not change the exported record."""
        from src.intevia.services import discussion_posts as posts
        from tests.test_discussion_posts import DiscussionPostTests
        lo, owner = law.ordinary_birth()
        args = DiscussionPostTests.board(self, lo, owner)
        posts.start_topic(**args, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4(),
                          title="Meeting", markdown="We meet on Sundays.")
        script = Path(stamp.__file__).with_name("record.sql").read_text(encoding="utf-8")
        with connection.cursor() as cursor:
            def exported(style):
                cursor.execute("SET bytea_output TO " + style)
                return stamp.without_psql(script, str(lo.organism_id), cursor.cursor)[1:]
            try:
                normal = exported("hex")
                other = exported("escape")
            finally:
                cursor.execute("RESET bytea_output")
        self.assertTrue(any(line.startswith("text\tpost words") for line in normal))
        self.assertTrue(normal == other, "The same texts must have identical fields in both exports.")

    def test_a_record_taken_without_psql_is_whole(self):
        """On a PC without psql, the same record.sql is run statement by statement. The record holds the words of every law it names, and the trustee's check finds no fault. An unknown organisation is refused."""
        root = root_genesis.execute(root_genesis_support.command())
        inherited_laws.enter_charters(root.founder_identity.credential, root)
        script = Path(stamp.__file__).with_name("record.sql").read_text(encoding="utf-8")
        for statement in ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;", "COMMIT;"):  # this test is in its own transaction
            self.assertEqual(script.count(statement), 1)
            script = script.replace(statement, "")
        with transaction.atomic(), connection.cursor() as cursor:
            lines = stamp.without_psql(script, str(root.organism_id), cursor.cursor)
            with self.assertRaisesRegex(SystemExit, "No organisation has that reference"):
                stamp.without_psql(script, "00000000-0000-0000-0000-000000000000", cursor.cursor)
        faults, _, said, _ = check([line + ("\t" + stamp.code(b"test", *line.split("\t")[1:]) if line.startswith("chain") else "") for line in lines])
        self.assertEqual(faults, [])
        self.assertEqual(sum(line.startswith("text\tPolicy words") for line in lines), 2)
        self.assertNotIn(" 0 texts", said)

    def test_a_policy_adopted_by_vote_has_its_own_words_in_the_export(self):
        """Read a real settlement, including the new version, the vote, the posts and the earlier adoption."""
        from src.intevia.services import cq
        from tests.test_c500_policy_settlement import ready, policy_trial, settle
        from core.models import LibraryResourceVersion
        _, scope, last = ready(self)
        with policy_trial():
            cq.answer(**last)
        outcome, = settle(scope)
        made = LibraryResourceVersion.objects.get(pk=outcome["facts"]["domain_plan"]["version"])
        script = Path(stamp.__file__).with_name("record.sql").read_text(encoding="utf-8")
        with connection.cursor() as cursor:
            lines = stamp.without_psql(script, str(scope["organism_uuid"]), cursor.cursor)
        label = f"{made.resource.resource_id} version {made.version_number}"
        voted = [line for line in lines if line.startswith(f"text\tPolicy words\t{label} adopted by ")]
        self.assertEqual(len(voted), 1)
        self.assertTrue(any(line.startswith("text\tvote act\t") for line in lines))
        self.assertTrue(any(line.startswith("text\tpost words\t") for line in lines))
        record = [line + ("\t" + stamp.code(b"test", *line.split("\t")[1:]) if line.startswith("chain\t") else "") for line in lines]
        self.assertEqual(check(record)[0], [])
        self.assertIn("vote adopted a law", " ".join(check([line for line in record if line != voted[0]])[0]))


    def test_a_text_removed_with_a_persons_data_is_no_fault_in_the_export(self):
        """Release 3's own removal empties a post and its Topic's title. The export says that both were removed and holds
        neither, the trustee's check finds no fault, and every link in the chains still holds."""
        from core import removal_press, support
        from src.intevia.services import discussion_posts as posts
        from tests.test_discussion_posts import DiscussionPostTests
        lo, owner = law.ordinary_birth()
        args = DiscussionPostTests.board(self, lo, owner)
        topic = posts.start_topic(**args, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4(),
                                  title="About Sam Reed", markdown="Sam Reed lives at 4 Mill Lane.")
        posts.reply(**args, thread_uuid=topic["thread"], post_uuid=uuid4(), request_uuid=uuid4(), markdown="A reply that stays.")
        with patch.object(support, "tell_team", lambda *a, **k: None):
            request = support.ask_removal(owner, key=uuid4())
        with transaction.atomic():
            self.assertEqual(removal_press._texts(request, [topic["post"]], database_now()), (1, 1))
        script = Path(stamp.__file__).with_name("record.sql").read_text(encoding="utf-8")
        with connection.cursor() as cursor:
            lines = stamp.without_psql(script, str(lo.organism_id), cursor.cursor)
        self.assertEqual(sorted(line.split("\t")[1] for line in lines if line.startswith("removed\t")), ["post words", "topic title"])
        self.assertNotIn("Sam Reed", "\n".join(lines))
        self.assertIn("A reply that stays.", "\n".join(lines))
        faults, notes, *_ = check([line + ("\t" + stamp.code(b"test", *line.split("\t")[1:]) if line.startswith("chain\t") else "") for line in lines])
        self.assertEqual(faults, [])
        self.assertEqual(sum(", removed. The fingerprint is still in the record" in note for note in notes), 2)
        with patch.object(stamp, "rows", self.rows), patch("builtins.print"):
            self.assertEqual(stamp.full(), [])


class StampWatchCommandTests(SimpleTestCase):
    @override_settings(INTEVIA_RECEIPTS_ADDRESS="")
    def test_with_no_address_nothing_is_read(self):
        """A site with no stamp set up reads nothing, tells nobody, and says so."""
        said = StringIO()
        with patch.object(stamp_watch, "judge", side_effect=AssertionError("read")):
            call_command("stamp_watch", stdout=said)
        self.assertEqual(said.getvalue().strip(), "INTEVIA_RECEIPTS_ADDRESS is not set. Nothing was read.")

    def test_no_page_speaks_of_the_stamp(self):
        """While no stamp runs, no page of the website may say that the record is stamped."""
        pages = Path(core.__file__).parent / "templates"
        spoken = [page.name for page in pages.rglob("*.html")
                  if re.search(r"timestamp|hourly stamp|public receipt|receipts repository", page.read_text(encoding="utf-8"), re.I)]
        self.assertEqual(spoken, [])
