from contextlib import contextmanager
import json
import os
from unittest.mock import patch

from django.db import connection, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import models
from intevia import fly_health, site_opening
from intevia.fly_database import FIRST_HOME
from tests import test_removal_count as count
from tests import test_removal_press as press
from tests import test_removal_states as states
from tests.test_removal_count import made_here, open_at

NEW = "production:fennimere0001"
HISTORY = dict(count=3, sha256="a" * 64)
READING = dict(form="s015f4", fingerprint="b" * 64, chains=7, entries=40, words=12, faults=0, seconds=1.0)


def run(sql, *values):
    with connection.cursor() as cursor:
        cursor.execute(sql, values)
        return cursor.fetchone() if cursor.description else None


@contextmanager
def as_login(case, name):
    # A login of that name, which may read, and may add a row to the one table. It is gone again after the test.
    made = run("SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname=%s)", name)[0]
    if made:
        # A first right given on a table makes PostgreSQL write down its owner's own rights too, and taking the right back
        # leaves them written. GitHub's last look at the database finds that, so the tables without a list get none again.
        bare = run("SELECT array_agg(oid::bigint) FROM pg_class WHERE relnamespace='public'::regnamespace AND relacl IS NULL")[0]
        case.addCleanup(run, "UPDATE pg_class SET relacl=NULL WHERE oid::bigint = ANY(%s)", bare or [])
        run(f'CREATE ROLE "{name}" LOGIN')
        case.addCleanup(run, f'DROP OWNED BY "{name}"; DROP ROLE "{name}"')
    for right in ("SELECT ON ALL TABLES IN SCHEMA public", "INSERT ON public.core_siteopening", "USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public"):
        run(f'GRANT {right} TO "{name}"')
    run(f'SET SESSION AUTHORIZATION "{name}"')
    try:
        yield
    finally:
        run("RESET SESSION AUTHORIZATION")


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ARestoredDatabaseMayOpenTests(TransactionTestCase):
    ready, granted, pressed = press.RemovalPressTests.ready, press.RemovalPressTests.granted, count.TheRecordTests.pressed
    leave = getattr(press.RemovalPressTests, "leave", None) or getattr(states.RemovalStateTests, "leave", None)

    def setUp(self):
        states.RemovalStateTests.setUp(self)
        made_here(self)
        row = self.pressed()
        self.last = [row.n, row.mark]
        self.record = dict(
            run=8001, database_target=FIRST_HOME, site="closed", closed=True,
            backup=dict(id="backup-fennimere-1", type="full", cluster="3x9jv028vzp06qp7"),
            predecessor=dict(HISTORY), removal_at_closing=list(self.last), judge_before=dict(READING))

    def restore(self):
        # What a restore does (tests/test_removal_count.py): the table is made again with a new number, with its rows.
        count.ACopyStaysShutTests.restored(self)
        run("INSERT INTO public.core_removalcount SELECT * FROM public.made_here")

    def found(self, record=None, **changed):
        given = dict(backup="backup-fennimere-1", history=dict(HISTORY), offsite=list(self.last), judge=lambda cursor: dict(READING))
        with connection.cursor() as cursor:
            return site_opening.answers(cursor, record or self.record, **dict(given, **changed))

    def opened(self, found, by=41, run_number=9001, login="opening_9001"):
        with as_login(self, login), connection.cursor() as cursor:
            return site_opening.open_restored(cursor, self.record, found, home=NEW, approved_by=by, approval_run=run_number)

    def left(self, login="opening_9001"):
        with as_login(self, login), transaction.atomic():
            return site_opening.leave(self.record, home=NEW, approval_run=9001)

    def test_each_of_the_four_missing_alone_keeps_the_restored_database_shut(self):
        """With any one of the four proofs missing and the other three whole, no opening is written and the restored database stays shut at its new place."""
        self.restore()
        whole = self.found()
        self.assertEqual([whole[key] for key in ("backup", "record", "removals")], ["yes"] * 3)
        other = dict(self.record, backup=dict(self.record["backup"], id="backup-fennimere-2"))
        written = dict(self.record, live_requested=True)
        chain = lambda cursor: dict(READING, entries=39)
        fewer = dict(self.record, removal_at_closing=[self.last[0] + 1, "c" * 64])
        missing = dict(
            backup=[self.found(other), self.found(written), self.found(history=dict(HISTORY, count=4))],
            record=[self.found(judge=chain), self.found(judge=lambda cursor: dict(READING, faults=1)),
                    self.found(judge=lambda cursor: {"word": "Not read"}), self.found(dict(self.record, judge_before=None))],
            removals=[self.found(fewer), self.found(dict(self.record, removal_at_closing=None)),
                      self.found(offsite=[self.last[0] + 1, "c" * 64]), self.found(offsite=None)])
        for proof, cases in missing.items():
            for found in cases:
                self.assertEqual([key for key in ("backup", "record", "removals") if found[key] != "yes"], [proof])
                with self.assertRaises(PermissionError):
                    self.opened(found)
        for by, approval in ((None, 9001), (41, "")):  # The fourth: three answers of yes, and nobody approved.
            with self.assertRaises(PermissionError):
                self.opened(whole, by, approval)
        self.assertEqual((models.SiteOpening.objects.count(), open_at(NEW)), (0, False))

    def test_all_four_open_it_at_its_new_place_and_a_copy_of_it_is_a_copy_again(self):
        """With all four proofs the restored database opens at the approved place alone, its record names the release, backup, places and approval, and a second restore of it is shut."""
        self.restore()
        row = self.opened(self.found())
        row.refresh_from_db()
        self.assertEqual((row.kind, row.release_run, row.backup, row.from_home, row.home, row.approved_by, row.approval_run,
                          [row.removal_n, row.removal_mark], row.reading["fingerprint"]),
                         ("OPENED", "8001", "backup-fennimere-1", FIRST_HOME, NEW, 41, "9001", self.last, "b" * 64))
        self.assertEqual(row.database_number, run("SELECT oid::bigint FROM pg_database WHERE datname=current_database()")[0])
        self.assertEqual([open_at(home) for home in (NEW, FIRST_HOME, "test:volume", "production:another00001", "")],
                         [True, False, False, False, False])
        self.assertEqual(json.loads(press.list_in_sql(NEW).splitlines()[0])["opened"], "RESTORED")
        for change in ("UPDATE public.core_siteopening SET home=%s", "DELETE FROM public.core_siteopening WHERE home<>%s"):
            with self.assertRaisesMessage(Exception, "never changed or deleted"), transaction.atomic():
                run(change, "production:another00001")
        run("ALTER TABLE public.core_removalcount RENAME TO opened_here; CREATE TABLE public.core_removalcount (LIKE public.opened_here INCLUDING DEFAULTS)")
        self.addCleanup(run, "DROP TABLE public.core_removalcount; ALTER TABLE public.opened_here RENAME TO core_removalcount")
        self.assertFalse(open_at(NEW), "A copy of the opened database carries the opening, and is a copy again.")

    def test_a_removal_missing_from_the_copy_is_refused_by_the_database_itself(self):
        """The database refuses an opening whose written last removal is not its own last removal, whoever writes it, lets no copy be left, and takes an opening where a restore kept both of the first numbers."""
        self.opened(self.found())  # A restore of a whole cluster keeps both numbers: it opens by its opening, at its place alone.
        self.assertEqual([open_at(home) for home in (NEW, "production:another00001")], [True, False])
        self.restore()
        with self.assertRaisesMessage(Exception, "only the database that is open at its place can be left"), transaction.atomic():
            self.left()
        found = self.found()
        run("DELETE FROM public.core_removalcount")  # The copy is older than the removal: the person is back in it.
        with self.assertRaisesMessage(PermissionError, "Somebody who was removed may be back"):
            self.opened(found)
        self.assertFalse(open_at(NEW))

    def test_the_database_that_was_left_is_shut_and_an_ordinary_copy_cannot_open(self):
        """A restored copy without an opening is shut everywhere; the first database, once left for another, is shut at its own place and can be neither opened nor left again."""
        self.assertTrue(open_at(FIRST_HOME))
        self.left()
        self.assertEqual([open_at(home) for home in (FIRST_HOME, NEW, "test:volume")], [False] * 3)
        with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=FIRST_HOME):
            self.assertTrue(fly_health.shut())
        with self.assertRaisesMessage(Exception, "was left"), transaction.atomic():
            self.left()
        self.restore()
        self.assertEqual([open_at(home) for home in (FIRST_HOME, NEW, "test:volume", "")], [False] * 4)

    def test_only_the_login_of_the_one_approved_run_writes_an_opening_or_a_leaving(self):
        """The database refuses an opening and a leaving from the website's login, from the release's login, from another run's login and from the owner of the tables."""
        self.restore()
        found = self.found()
        for login in ("intevia_web", "migrate_9001", "opening_9002"):
            with self.assertRaisesMessage(PermissionError, "only the login made for the one approved run"):
                self.opened(found, login=login)
        with self.assertRaisesMessage(PermissionError, "only the login made for the one approved run"), connection.cursor() as cursor:
            site_opening.open_restored(cursor, self.record, found, home=NEW, approved_by=41, approval_run=9001)
        self.assertEqual((models.SiteOpening.objects.count(), open_at(NEW)), (0, False))
        self.opened(found)
        self.assertTrue(open_at(NEW))

    def test_the_real_reading_of_the_record_is_compared_with_the_one_from_before(self):
        """The record's own program reads this database's chains; the answer is yes against the same reading from before, and no against one that is an entry longer."""
        with transaction.atomic(), connection.cursor() as cursor:
            before = site_opening.read_record(cursor)
        self.assertTrue(before["chains"] > 0 and before["entries"] > 0 and before["faults"] == 0, before)
        real = dict(self.record, judge_before=dict(before))
        with transaction.atomic():
            self.assertEqual(self.found(real, judge=site_opening.read_record)["record"], "yes")
            longer = dict(real, judge_before=dict(before, entries=before["entries"] + 1))
            self.assertEqual(self.found(longer, judge=site_opening.read_record)["record"], "The record differs from the reading before the release.")

    def test_the_program_of_the_one_run_login_tries_rehearses_and_writes_each_row_once(self):
        """As the one-run login, the program that the way back sends is refused on trial by the last rule alone, keeps nothing of a rehearsal, tells the restored database from the one that is left, and writes the opening and the leaving once each however often it is asked."""
        from ops.fly import opening_write as program
        self.restore()
        with connection.cursor() as cursor:
            before = program.listed(cursor)
        given = dict(login="opening_9001", database=connection.settings_dict["NAME"], here=FIRST_HOME, before=before,
                     opening=dict(release_run="8001", backup="backup-fennimere-1", from_home=FIRST_HOME, home=NEW, removal=self.last,
                                  reading={key: READING[key] for key in site_opening.JUDGED}, approved_by=41, approval_run="9001"),
                     leaving=dict(release_run="8001", from_home=NEW, home="production:another00001", approval_run="9001"))
        changed = dict(given, before=[before[0] + 1, "d" * 64])  # As on a database that holds the release's own migration.

        def said(act, given=given, login="opening_9001"):
            with as_login(self, login), connection.cursor() as cursor:
                return program.act(cursor, dict(given, act=act))

        self.assertEqual([said("try"), said("rehearse"), models.SiteOpening.objects.count(), open_at(NEW)], ["refused by the rule", "taken", 0, False])
        self.assertIn("not the login of the one run", said("try", login="opening_9002"))
        self.assertIn("not the restored one", said("open", changed))
        self.assertIn("not the one that is left", said("leave"))
        self.assertEqual([said("open"), said("open"), models.SiteOpening.objects.count(), open_at(NEW)], ["opened", "opened before", 1, True])
        retry = dict(given, login="opening_9002", opening=dict(given["opening"], approval_run="9002"))
        self.assertEqual(said("rehearse", retry, retry["login"]), "taken")
        self.assertEqual(said("open", retry, retry["login"]), "opened before")
        self.assertEqual(models.SiteOpening.objects.get().approval_run, "9001")
        different = dict(retry, opening=dict(retry["opening"], backup="different"))
        self.assertIn("existing opening differs", said("rehearse", different, retry["login"]))
        self.assertEqual([said("leave", changed), said("leave", changed), models.SiteOpening.objects.count(), open_at(NEW)],
                         ["left", "left before", 2, False])
        source = dict(changed, here=NEW, login=retry["login"], leaving=dict(changed["leaving"], approval_run="9002"))
        self.assertEqual(said("try", source, retry["login"]), "left before")
        self.assertEqual(said("leave", source, retry["login"]), "left before")
        other = dict(source, leaving=dict(source["leaving"], home="production:different0001"))
        self.assertIn("this database was left", said("try", other, retry["login"]))
        self.assertEqual(models.SiteOpening.objects.count(), 2)
        self.assertIn("SITE_OPENING: this database was left", said("open", dict(given, opening=dict(given["opening"], approval_run="9001", release_run="8002"))))


class TheLastRemovalIsReadAtTheClosingTests(SimpleTestCase):
    def test_the_release_writes_the_last_removal_down_once_at_its_first_reading_after_the_site_closed(self):
        """The reading with the site closed puts the last removal into the release's record; a reading with the site open, or a later one, does not change it."""
        from tests import test_fly_way_back  # It loads the release program as GitHub's run does.
        release = test_fly_way_back.r
        judge = "INTEVIA record judge. Form: abcdef012345. Fingerprint: %s. Chains: 7. Entries: 40. Words: 12. Faults: 0. Seconds: 1.0." % ("b" * 64)
        said = lambda n, mark: (judge + "\nINTEVIA last removal: %d %s.\n" % (n, mark)).encode()
        record = dict(app="intevia-alpha-production")
        with patch.object(release.warning, "machine", return_value=("m1", 3)), \
                patch.object(release.warning, "retry", side_effect=lambda look, until, what: look()), \
                patch.object(release, "cli", side_effect=[said(4, "d" * 64), said(5, "e" * 64), said(6, "f" * 64), said(0, "-")]):
            release.ask_judge(record, "sha256:" + "1" * 64, "live", None, 60)
            self.assertNotIn("removal_at_closing", record)
            seen = release.ask_judge(record, "sha256:" + "1" * 64, "closed", None, 60)
            release.ask_judge(record, "sha256:" + "1" * 64, "closed", None, 60)
            self.assertEqual((record["removal_at_closing"], seen["entries"]), ([5, "e" * 64], 40))
            empty = dict(app="intevia-alpha-production")
            release.ask_judge(empty, "sha256:" + "1" * 64, "closed", None, 60)
            self.assertEqual(empty["removal_at_closing"], [0, ""])
            later = dict(app=record["app"], judge_before=seen)
            with patch.object(release, "cli", return_value=said(8, "b" * 64)):
                release.ask_judge(later, "sha256:" + "1" * 64, "closed", None, 60)
            self.assertNotIn("removal_at_closing", later)
