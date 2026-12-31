"""The record of each removal, and a restored copy that stays shut (directions 278 and 311). Every person is made up."""
import hashlib
import html
import json
import os
import threading
from datetime import datetime
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core import mail
from django.db import DatabaseError, connection, connections, transaction
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings

from core import models, removal, removal_decision, removal_pages, removal_press, support
from intevia import fly_health
from intevia.fly_database import FIRST_HOME
from tests import test_removal_one_transaction as one
from tests import test_removal_press as press
from tests.test_removal_press import list_in_sql

NAME_OFF = models.RemovalGround.Ground.NAME_OFF_DANGER


ENDING = len(', "mark": "') + 64 + len('"}')


def mark(before, text):
    """The mark, worked out again without PostgreSQL: the mark before, a colon, and the stored text without its ending,
    closed. Text is cut, and no JSON is written (direction 335)."""
    return hashlib.sha256(f"{before or 'intevia-removal-count-v1'}:{text[:-ENDING]}}}".encode()).hexdigest()


def made_here(case):
    """A test database may itself be a copy of another. For one test this says that it was made here, as migration 0279 does."""
    def run(sql):
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchone()[0] if cursor.description else None
    was = run("SELECT pg_get_functiondef('public.site_numbers()'::regprocedure)")
    run(import_module("core.migrations.0279_the_count_of_removals").ORIGINAL)
    case.addCleanup(run, was)


def open_at(home):
    with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=home), connection.cursor() as cursor:
        return fly_health.cleared(cursor)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TheRecordTests(press.RemovalPressTests):
    def setUp(self):
        super().setUp()
        made_here(self)

    def pressed(self):
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        return models.RemovalCount.objects.get(request_uuid=self.request.request_uuid)

    def test_the_line_and_its_mark_are_written_with_the_removal_and_never_changed(self):
        """A carried-out removal has a numbered line with its request number, granted outcome and matching check mark. Asking again returns the same number; changing the mark or deleting the record is refused."""
        row = self.pressed()
        self.assertEqual((row.n, row.line["n"], row.line["number"], row.line["outcome"]), (1, 1, self.request.number, "GRANTED"))
        self.assertEqual((row.mark, row.line["mark"]), (mark(None, row.text),) * 2)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.removal_counted(%s)", [self.request.request_uuid])
            self.assertEqual(cursor.fetchone()[0], 1, "Asked twice, it keeps its number.")
        for change in (lambda rows: rows.update(mark="x"), lambda rows: rows.delete()):
            with self.assertRaisesMessage(DatabaseError, "a counted removal is never changed or deleted"), transaction.atomic():
                change(models.RemovalCount.objects.all())

    def test_a_press_that_fails_after_the_number_leaves_no_number(self):
        """If carrying out a removal fails after counting, the count rolls back and the request remains granted."""
        checks = self.granted()
        self.leave()
        with patch.object(removal_press, "_say_removed", side_effect=RuntimeError("x")), self.assertRaises(RuntimeError):
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual((models.RemovalCount.objects.count(), removal.state(self.request)), (0, removal.GRANTED))

    def test_only_a_removal_that_was_carried_out_takes_a_number(self):
        """A granted but unexecuted request and an unknown request cannot be counted as carried-out removals."""
        self.granted()
        for asked in (self.request.request_uuid, uuid4()):
            with self.assertRaisesMessage(DatabaseError, "only a removal that was carried out takes a number"), \
                    transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT public.removal_counted(%s)", [asked])

    def test_refused_and_withdrawn_requests_take_no_removal_number(self):
        """Refused and withdrawn requests cannot be counted as carried out by either tested record-writing route."""
        original = self.pressed()
        from tests.test_law_acts import add_member
        self.asker = add_member(self.organisation)
        self.request = support.ask_removal(self.asker, key=uuid4())
        self.asker.credential.set_password(press.PASSWORD)
        self.asker.credential.save(update_fields=["password"])
        self.ready()
        removal.decide(self.privacy, self.request, removal.REFUSED,
                       [(removal.Ground.OTHER, None, "A reason.")], kept="A letter.")
        self.assertEqual(removal.state(self.request), removal.REFUSED)
        refused = self.request.request_uuid
        self.request = support.ask_removal(self.asker, key=uuid4())
        removal.withdraw(self.asker, self.request)
        self.assertEqual(removal.state(self.request), removal.WITHDRAWN)
        before = list(models.RemovalCount.objects.order_by("n").values())
        for asked in (refused, self.request.request_uuid):
            with self.subTest(request=asked):
                with self.assertRaisesMessage(DatabaseError, "only a removal that was carried out takes a number"), \
                        transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT public.removal_counted(%s)", [asked])
                self.refused("no matching completion", "carried-out", asked)
                self.assertEqual(list(models.RemovalCount.objects.order_by("n").values()), before)
        self.assertEqual(list(models.RemovalCount.objects.order_by("n").values()), before)
        self.assertEqual([row["n"] for row in before], [original.n])

    def test_the_nightly_list_keeps_several_removals_once_in_order(self):
        """Three carried-out removals appear once each in count order, with the right count and without their supplied private words."""
        from tests.test_law_acts import add_member
        private_details = []
        for i in range(3):
            if i:
                self.asker = add_member(self.organisation)
                self.asker.credential.set_password(press.PASSWORD)
                self.asker.credential.save(update_fields=["password"])
                self.request = support.ask_removal(self.asker, key=uuid4())
            name = "PrivateNameMarker" + str(i)
            address = "PrivateAddressMarker" + str(i) + "@example.invalid"
            words = "PrivateWordsMarker" + str(i)
            private_details.extend([name, address, words, self.asker.canonical_username, str(self.asker.identity_id)])
            models.Identity.objects.filter(pk=self.asker.pk).update(display_name=name)
            self.asker.credential.email = address
            self.asker.credential.save(update_fields=["email"])
            self.asker.refresh_from_db()
            self.assertEqual((self.asker.display_name, self.asker.credential.email), (name, address))
            support.add(self.asker, self.request, key=uuid4(), words=words)
            self.assertTrue(models.SupportMessage.objects.filter(request=self.request, author=self.asker,
                                                                  words=words).exists())
            checks = self.granted()
            self.leave()
            removal_press.carry_out(self.privacy, self.request, **checks)
        rows = list(models.RemovalCount.objects.order_by("n"))
        text = list_in_sql(FIRST_HOME)
        header, *lines = text.splitlines()
        self.assertEqual(json.loads(header)["lines"], 3)
        self.assertEqual([row.n for row in rows], [1, 2, 3])
        self.assertEqual(lines, [row.text for row in rows])
        self.assertEqual(len(set(lines)), 3)
        for private in private_details:
            self.assertNotIn(private, text)

    def test_the_nightly_list_holds_every_line_and_no_name_address_or_word(self):
        """For one removal, the nightly list contains the recorded line and exactly the permitted fields, omits the supplied personal details, and distinguishes the original home from the tested uncleared home."""
        models.Identity.objects.filter(pk=self.asker.pk).update(display_name="Tamsin Quillfeather")
        self.asker.credential.email = "tamsin@example.invalid"
        self.asker.credential.save(update_fields=["email"])
        self.asker.refresh_from_db()
        support.add(self.asker, self.request, words="My sister Ottoline knows", key=uuid4())
        was = self.asker.canonical_username, str(self.asker.identity_id)
        row, text = self.pressed(), list_in_sql(FIRST_HOME)
        first, line = [json.loads(raw) for raw in text.splitlines()]
        self.assertEqual((line, first["lines"], first["opened"], first["home"]), (row.line, 1, "FIRST", FIRST_HOME))
        for word in (*was, "Tamsin", "Quillfeather", "example.invalid", "Ottoline", "sister"):
            self.assertNotIn(word, text)
        # Nothing but the parts it is allowed to have, so that a new one cannot slip in unseen.
        self.assertEqual([sorted(first), sorted(line)], [
            ["home", "lines", "list", "opened", "site", "v", "written"],
            ["asked", "carried_out", "decided", "grounds", "kind", "left", "mark", "n", "name_kept", "name_off", "number", "outcome",
             "page_ends", "person", "posts", "reasons", "request", "site", "v", "written"]])
        self.assertEqual(json.loads(list_in_sql("production:newcluster01").splitlines()[0])["opened"], "NOT_CLEARED")

    def test_a_removal_being_carried_out_is_in_the_list_written_during_it(self):
        """A removal that has its number and is not yet committed is in the list: the one writer waits."""
        checks = self.granted()
        self.leave()
        ready, go, got = threading.Event(), threading.Event(), {}
        real = removal_press._say_removed

        def slow(*told):
            ready.set()
            go.wait(20)
            return real(*told)

        def press():
            try:
                with patch.object(removal_press, "_say_removed", slow):
                    removal_press.carry_out(self.privacy, self.request, **checks)
            finally:
                connection.close()

        def write():
            try:
                got["text"] = list_in_sql(FIRST_HOME)
            finally:
                connection.close()
        threads = [threading.Thread(target=press), threading.Thread(target=write)]
        threads[0].start()
        self.assertTrue(ready.wait(20))
        threads[1].start()
        threads[1].join(1.5)
        self.assertTrue(threads[1].is_alive(), "It waits.")
        go.set()
        for thread in threads:
            thread.join(30)
        self.assertEqual([json.loads(raw)["n"] for raw in got["text"].splitlines()[1:]], [1])

    # Direction 335, box 1: the line made ready for the way back from a backup.

    def by_hand(self, kind, request, *, n=None, said=None, line=None, marked=None, before=None):
        """A row as the way back will write its other kinds (C1-2217): the next number, and a mark that holds. A test that
        looks at one rule says that one thing otherwise. Nothing in release 3 writes a row this way. Returns its text."""
        last = models.RemovalCount.objects.order_by("-n").first()
        n = n or (last.n + 1 if last else 1)
        body = json.dumps({"n": n, "v": 4, "kind": kind, **({"request": str(request)} if request else {})}, separators=(",", ":"))
        body = said or body
        made = marked or hashlib.sha256(f"{before or (last.mark if last else 'intevia-removal-count-v1')}:{body}".encode()).hexdigest()
        text = f'{body[:-1]}, "mark": "{made}"}}'
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO public.core_removalcount (n, request_uuid, kind, mark, line, text, at) "
                           "VALUES (%s, %s, %s, %s, %s::jsonb, %s, public.intevia_clock_transaction())",
                           [n, request, kind, made, line or text, text])
        return text

    def refused(self, why, *row, **said):
        """The database takes no such row, and the record is as it was."""
        before = models.RemovalCount.objects.count()
        with self.assertRaisesMessage(DatabaseError, why), transaction.atomic():
            self.by_hand(*row, **said)
        self.assertEqual(models.RemovalCount.objects.count(), before)

    def test_every_line_names_its_kind_its_site_and_the_moment_it_was_written(self):
        """Rows 3 to 6 of the table. All four are in the stored text, so the mark covers them."""
        row = self.pressed()
        site = json.loads(list_in_sql(FIRST_HOME).splitlines()[0])["site"]
        self.assertEqual((row.kind, row.line["kind"], row.line["site"], row.line["v"]), ("carried-out", "carried-out", site, 4))
        self.assertEqual((len(site), datetime.fromisoformat(row.line["written"])), (64, row.at))
        for part in ('"kind": "carried-out"', f'"site": "{site}"', '"written": "', '"v": 4'):
            self.assertIn(part, row.text[:-ENDING])

    def test_the_mark_is_made_from_the_stored_text_and_the_text_ends_in_it(self):
        """Row 7. A reader cuts the ending off the text and hashes what is left. The line as JSON says the same."""
        row = self.pressed()
        self.assertTrue(row.text.endswith(f', "mark": "{row.mark}"}}'))
        self.assertEqual(row.mark, mark(None, row.text))
        self.assertEqual(json.loads(row.text), row.line)

    def test_the_list_the_email_and_the_page_show_the_stored_text_letter_for_letter(self):
        """Point 2. One text, made once: the nightly list, the email to the Privacy Coordinator and his page."""
        self.with_address(self.privacy, "officer@example.invalid")
        checks = self.granted()
        self.leave()
        mail.outbox.clear()
        with self.holds_the_office():
            removal_press.carry_out(self.privacy, self.request, **checks)
        text = models.RemovalCount.objects.get().text
        told, = [message for message in mail.outbox if message.to == ["officer@example.invalid"]]
        page = removal_pages.coordinator(self.asked("?done=1"), self.request, "/here", "/up", [], lambda said, now: said).content.decode()
        self.assertEqual(list_in_sql(FIRST_HOME).splitlines()[1], text)
        self.assertIn(text, told.body.split("\n\n"))
        self.assertIn(text, html.unescape(page))

    def test_the_list_writes_the_text_that_was_stored_and_not_the_databases_own_writing_of_it(self):
        """Row 13. A stored text that PostgreSQL would write otherwise, with no spaces, comes out as it was stored."""
        stored = self.by_hand("asked", uuid4())
        with connection.cursor() as cursor:
            cursor.execute("SELECT line::text FROM public.core_removalcount")
            self.assertNotEqual(cursor.fetchone()[0], stored, "The database's own writing has spaces.")
        self.assertEqual(list_in_sql(FIRST_HOME).splitlines()[1], stored)

    def test_a_request_has_one_row_for_each_kind(self):
        """Row 8. The same request may have an "asked" row beside its "carried-out" row, and a claim has no request."""
        row = self.pressed()
        for kind, request in (("asked", row.request_uuid), ("taken-back", row.request_uuid), ("claim", None), ("claim", None)):
            self.by_hand(kind, request)
        self.assertEqual(list(models.RemovalCount.objects.order_by("n").values_list("kind", flat=True)),
                         ["carried-out", "asked", "taken-back", "claim", "claim"])

    def test_a_second_carried_out_for_one_request_is_refused_by_the_database(self):
        """Point 3. Not by the function, which is not asked: a row written past it is refused too."""
        row = self.pressed()
        self.refused("removal_count_one_for_each_request_and_kind", "carried-out", row.request_uuid)

    # Direction 339, point 1 (return 338, O1): what would break the record is refused, whoever writes it.

    def test_a_kind_that_is_not_one_of_the_four_is_refused(self):
        """The database refuses the tested unrecognised kind of removal record."""
        self.refused("removal_count_kind", "carried_out", uuid4())

    def test_a_claim_alone_has_no_request(self):
        """The database refuses a claim linked to a request, and each of the three request-related kinds without a request."""
        for row in (("claim", uuid4()), ("carried-out", None), ("asked", None), ("taken-back", None)):
            with self.subTest(row[0]):
                self.refused("removal_count_a_claim_alone_has_no_request", *row)

    def test_a_number_that_is_not_the_next_is_refused(self):
        """The database refuses the tested out-of-sequence numbers before and after the first record."""
        self.refused("the next number is 1, and not 2", "asked", uuid4(), n=2)
        self.by_hand("asked", uuid4())
        for n in (-1, 1, 3):
            with self.subTest(n):
                self.refused(f"the next number is 2, and not {n}", "asked", uuid4(), n=n)

    def test_a_text_that_names_another_number_kind_or_request_than_its_row_is_refused(self):
        """The database refuses the tested record text that names a different number, kind or request, or omits its request."""
        mine, other = uuid4(), uuid4()
        for said in (f'{{"n":2,"kind":"asked","request":"{mine}"}}', f'{{"n":1,"kind":"claim","request":"{mine}"}}',
                     f'{{"n":1,"kind":"asked","request":"{other}"}}', '{"n":1,"kind":"asked"}'):
            with self.subTest(said):
                self.refused("another number, kind or request", "asked", mine, said=said)

    def test_a_text_that_says_one_thing_twice_is_refused(self):
        """One reader could take the first "n" and another the last. The columns would agree with one of them alone."""
        mine = uuid4()
        self.refused("each key once", "asked", mine, said=f'{{"n":7,"n":1,"kind":"asked","request":"{mine}"}}')

    def test_a_line_that_is_not_the_text_is_refused(self):
        """The database refuses the tested record whose line and stored text disagree."""
        self.refused("the line is not the text", "asked", uuid4(), line='{"n": 1, "kind": "asked"}')

    def test_a_mark_that_does_not_hold_is_refused(self):
        """Made up, or made over another mark than the one before it."""
        self.refused("the mark does not hold", "asked", uuid4(), marked="0" * 64)
        self.by_hand("asked", uuid4())
        self.refused("the mark does not hold", "asked", uuid4(), before="intevia-removal-count-v1")

    def test_a_mark_that_is_not_the_ending_of_the_text_is_refused(self):
        """The database refuses a record whose check mark was made from different text."""
        self.by_hand("asked", uuid4())
        with self.assertRaisesMessage(DatabaseError, "the mark does not hold"), transaction.atomic(), connection.cursor() as cursor:
            mine = uuid4()
            body = f'{{"n":2,"kind":"asked","request":"{mine}"}}'
            made = mark(models.RemovalCount.objects.get().mark, body[:-1] + " " * ENDING)
            cursor.execute("INSERT INTO public.core_removalcount (n, request_uuid, kind, mark, line, text, at) "
                           "VALUES (2, %s, 'asked', %s, %s::jsonb, %s, now())", [mine, made, body, body])

    def test_the_table_is_never_emptied(self):
        """The database refuses to empty the whole count table and retains its existing row."""
        self.by_hand("asked", uuid4())
        with self.assertRaisesMessage(DatabaseError, "never changed or deleted"), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("TRUNCATE public.core_removalcount")
        self.assertEqual(models.RemovalCount.objects.count(), 1)

    def test_two_who_write_past_the_function_at_one_moment_get_two_numbers(self):
        """The check takes the lock itself. The second waits, sees the first's row, and is told that its number is taken."""
        first_in, told = threading.Event(), []

        def second():
            first_in.wait(20)
            try:
                self.by_hand("asked", uuid4(), n=1, before="intevia-removal-count-v1")
            except DatabaseError as refusal:
                told.append(str(refusal))
            finally:
                connections.close_all()
        other = threading.Thread(target=second)
        other.start()
        with transaction.atomic():
            self.by_hand("asked", uuid4())
            first_in.set()
            other.join(1)
            self.assertTrue(other.is_alive(), "It waits for the lock.")
        other.join(20)
        self.assertEqual([("the next number is 2, and not 1" in one) for one in told], [True])

    def with_address(self, person, address):
        from email_foundation.models import AddressRecord
        AddressRecord.objects.update_or_create(identity=person, defaults={"verified_address": address, "verified_at": support._now()})

    def holds_the_office(self):
        return patch.object(support, "privacy_coordinators", lambda: [self.privacy.pk])

    def test_the_exact_line_goes_to_the_privacy_coordinator_from_the_first_removal(self):
        """Return 315, box 1, owed 1. The email holds the line letter for letter as the nightly list has it, with its mark."""
        self.with_address(self.privacy, "officer@example.invalid")
        checks = self.granted()
        self.leave()
        mail.outbox.clear()
        with self.holds_the_office():
            done = removal_press.carry_out(self.privacy, self.request, **checks)
        told, = [message for message in mail.outbox if message.to == ["officer@example.invalid"]]
        line = list_in_sql(FIRST_HOME).splitlines()[1]
        self.assertIn(line, told.body.split("\n\n"))
        self.assertEqual(json.loads(line)["mark"], models.RemovalCount.objects.get().mark)
        self.assertIs(done["record_kept"], True)

    def test_the_email_does_not_say_which_removal_of_this_site_it_is(self):
        """Direction 335, box 2, point 1 (ABC1). Nobody will be asked for that number. The line and "Keep this email" stay."""
        self.with_address(self.privacy, "officer@example.invalid")
        checks = self.granted()
        self.leave()
        mail.outbox.clear()
        with self.holds_the_office():
            removal_press.carry_out(self.privacy, self.request, **checks)
        told, = [message for message in mail.outbox if message.to == ["officer@example.invalid"]]
        self.assertNotIn("of this site", told.body)
        self.assertEqual(told.body.split("\n\n")[1:3] + told.body.split("\n\n")[-2:-1], [
            "Keep this email. It is the record of this removal outside INTEVIA.",
            "The next line is the exact record, with its mark. It holds nobody's name, address or words. Do not change it.",
            models.RemovalCount.objects.get().text])

    def test_the_first_line_of_the_last_email_does_not_say_that_data_was_removed(self):
        """Direction 335, box 2, point 4 (C1-2203). A telephone may show that line on a locked screen. The body says it below."""
        self.with_address(self.asker, "person@example.invalid")
        checks = self.granted()
        self.leave()
        mail.outbox.clear()
        removal_press.carry_out(self.privacy, self.request, **checks)
        first, second = mail.outbox[-1].body.split("\n\n")[:2]
        self.assertEqual(first, "This is INTEVIA's last email about your request.")
        self.assertTrue(second.startswith("Your personal data was removed from INTEVIA on "))

    def test_an_email_that_cannot_go_undoes_nothing_and_the_page_and_the_log_say_so(self):
        """No confirmed address, email switched off, a mail server that fails, and any other fault: the removal stands."""
        def broken(*args, **kwargs):
            raise DatabaseError("x")
        checks = self.granted()
        self.leave()
        with self.holds_the_office(), self.assertLogs("intevia.support", level="ERROR") as log:
            done = removal_press.carry_out(self.privacy, self.request, **checks)  # He has no confirmed address.
            self.with_address(self.privacy, "officer@example.invalid")
            again = [support.keep_outside(self.request, "x", ["x"])]
            for name, broken_at in (("email_foundation.mail.off", lambda: True), ("email_foundation.mail.EmailMessage", broken),
                                    ("core.support.privacy_coordinators", broken)):
                with patch(name, broken_at):
                    again.append(support.keep_outside(self.request, "x", ["x"]))
        self.assertEqual((done["record_kept"], again), (False, [True, False, False, False]))
        self.assertEqual(sum("went to nobody by email" in said and self.request.number in said for said in log.output), 4)
        self.assertEqual((removal.state(self.request), models.RemovalCount.objects.count()), (removal.CARRIED_OUT, 1))

    def test_the_line_can_be_read_on_the_coordinators_page(self):
        """The record-line reader returns nothing before removal is carried out. Afterwards the coordinator's page includes the line and shows the unsent-email notice only for the tested request for that notice; the returned result says the record was not kept by email."""
        checks = self.granted()
        self.leave()
        self.assertEqual(removal_press.record_line(self.request), "", "Nothing before it is carried out.")
        done = removal_press.carry_out(self.privacy, self.request, **checks)
        drawn = lambda query: removal_pages.coordinator(self.asked(query), self.request, "/here", "/up", [], lambda said, now: said).content.decode()
        page = drawn("?done=1&record=unsent")
        self.assertIn(list_in_sql(FIRST_HOME).splitlines()[1], html.unescape(page))
        self.assertIn("Copy this line and keep it outside INTEVIA.", page)
        self.assertNotIn("went to nobody by email", page)
        self.assertNotIn("went to nobody by email", drawn("?done=1"))
        self.assertIs(done["record_kept"], False)

    def asked(self, query):
        request = RequestFactory().get("/here" + query, headers={"host": "testserver"})
        request.intevia_identity, request.user = self.privacy, self.privacy.credential
        return request

    def test_the_line_says_where_they_had_left_when_it_was_decided_and_when_the_page_ends(self):
        """Return 315, box 1, owed 2. Without the first, the removal could not be pressed again on an older copy."""
        checks = self.granted()
        self.leave()
        membership = models.OrganismMembership.objects.get(identity=self.asker, living_organism=self.organisation)
        left = models.OrganismMembershipTransition.objects.filter(membership=membership).latest("sequence").effective_at
        removal_press.carry_out(self.privacy, self.request, **checks)
        line, time = models.RemovalCount.objects.get().line, datetime.fromisoformat
        self.assertEqual([(row["organisation"], time(row["at"])) for row in line["left"]], [(str(self.organisation.organism_id), left)])
        self.assertEqual(time(line["decided"]), removal.dates(self.request)["decided"])
        self.assertEqual(time(line["page_ends"]), models.RemovalDecisionLink.objects.get().ends_at, "The end as the press set it.")

    def test_the_sentence_of_another_reason_is_in_no_line_list_or_email(self):
        """The supplied earlier reason and kept-item sentences and their distinct markers are absent from the later removal record, list and email."""
        self.with_address(self.privacy, "officer@example.invalid")
        self.ready()  # First a refusal, which holds the two sentences. Then they ask again, and that request is granted.
        reason = "Ottoline gave ReasonMarkerForEarlierRequest."
        kept = "The letter held KeptItemMarkerForEarlierRequest."
        removal.decide(self.privacy, self.request, removal.REFUSED, [(removal.Ground.OTHER, None, reason)], kept=kept)
        old = models.RemovalGround.objects.get(request=self.request)
        self.assertEqual((old.sentence, old.kept), (reason, kept))
        self.request = support.ask_removal(self.asker, key=uuid4())
        checks = self.ready()
        removal.decide(self.privacy, self.request, removal.GRANTED)
        removal_decision.seen(self.request)
        self.leave()
        mail.outbox.clear()
        with self.holds_the_office():
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(models.RemovalCount.objects.get().line["grounds"], [])
        representations = (models.RemovalCount.objects.get().text, list_in_sql(FIRST_HOME),
                           *(message.subject + message.body for message in mail.outbox))
        for text in representations:
            for private in ("Ottoline", "ReasonMarkerForEarlierRequest", "KeptItemMarkerForEarlierRequest", reason, kept):
                self.assertNotIn(private, text)

    def test_the_count_does_not_begin_where_a_removal_was_carried_out_already(self):
        """Return 315, box 1, owed 5. The migration's first step stops, and says why. On an empty start it says nothing."""
        empty = import_module("core.migrations.0279_the_count_of_removals").EMPTY
        with connection.cursor() as cursor:
            cursor.execute(empty)
        self.pressed()
        with self.assertRaisesMessage(DatabaseError, "carried out here before removals were counted"), transaction.atomic(), \
                connection.cursor() as cursor:
            cursor.execute(empty)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheExactInstructionTests(one.SelectionAndEmailTests):
    def setUp(self):
        super().setUp()
        made_here(self)

    def test_the_line_holds_the_posts_and_the_boards_as_they_were_carried_out(self):
        """The ticked post and no other; the Board that keeps the name, and the one where it came off."""
        first, second = self.two_posts()
        models.Identity.objects.filter(pk=self.asker.pk).update(display_name="Tamsin Quillfeather")
        keeps = models.LivingOrganism.objects.order_by("pk").first()
        with patch.object(removal, "kept_boards", lambda held: [keeps]):
            self.carry_out([first])
        line = models.RemovalCount.objects.get().line
        self.assertEqual((line["posts"], line["name_kept"], line["name_off"]), ([str(first)], [str(keeps.organism_id)], []))
        # What the database does later does not change what was carried out.
        models.KeptName.objects.all().delete()
        self.assertEqual(models.RemovalCount.objects.get().line, line)
        self.assertEqual(json.loads(list_in_sql(FIRST_HOME).splitlines()[1]), line)

    def test_a_board_where_the_name_came_off_is_in_the_line(self):
        """The resulting removal record lists the selected Board under names taken off, with no entries for names kept or other grounds."""
        self.two_posts()
        board = models.LivingOrganism.objects.order_by("pk").first()
        models.RemovalGround.objects.create(request=self.held, ground=NAME_OFF, living_organism=board, at=support._now())
        self.carry_out(removal.ticked_posts(self.held))
        line = models.RemovalCount.objects.get().line
        self.assertEqual((line["name_kept"], line["name_off"], line["grounds"]), ([], [str(board.organism_id)], []))


class ACopyStaysShutTests(TransactionTestCase):
    """C1-2049. The database made here opens. The same database restored, wherever it is put, does not."""

    def setUp(self):
        made_here(self)

    def restored(self):
        """What a restore does: PostgreSQL makes the table again, with a new number, and the function comes as it was."""
        with connection.cursor() as cursor:
            cursor.execute("""ALTER TABLE public.core_removalcount RENAME TO made_here;
                CREATE TABLE public.core_removalcount (LIKE public.made_here INCLUDING DEFAULTS)""")

        def back():
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE public.core_removalcount; ALTER TABLE public.made_here RENAME TO core_removalcount")
        self.addCleanup(back)

    def test_the_database_made_here_opens_in_its_two_places_and_in_no_other(self):
        """The database marked as made here passes the opening check for its original home and the test volume, and fails for the three other tested home values."""
        self.assertEqual([open_at(home) for home in (FIRST_HOME, "test:volume", "production:newcluster01", "test:other", "")],
                         [True, True, False, False, False])

    def test_a_copy_put_into_the_first_cluster_or_the_test_site_stays_shut(self):
        """The opening check refuses a restored copy for all three tested home values, and its nightly list reports that it is not cleared."""
        self.restored()
        self.assertEqual([open_at(home) for home in (FIRST_HOME, "test:volume", "production:newcluster01")], [False] * 3)
        self.assertEqual(json.loads(list_in_sql(FIRST_HOME).splitlines()[0])["opened"], "NOT_CLEARED",
                         "The nightly list of a copy says so, and the off-site copy refuses it.")

    def test_a_whole_database_copied_beside_the_first_stays_shut(self):
        """CREATE DATABASE from another keeps each table's number, and has a number of its own."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT oid::bigint FROM pg_database WHERE datname=current_database()")
            own = cursor.fetchone()[0]
            cursor.execute("SELECT pg_get_functiondef('public.site_numbers()'::regprocedure)")
            cursor.execute(cursor.fetchone()[0].replace(f"SELECT '{own}'::bigint", f"SELECT '{own + 1}'::bigint").replace(
                f"SELECT {own}::bigint", f"SELECT {own + 1}::bigint"))
        self.assertFalse(open_at(FIRST_HOME))

    def test_ordinary_work_on_the_table_never_shuts_the_site(self):
        """An update adds a column or an index, and housekeeping writes the table again. The number stays."""
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE public.core_removalcount ADD COLUMN later text DEFAULT clock_timestamp()::text")
            cursor.execute("VACUUM FULL public.core_removalcount")
            cursor.execute("REINDEX TABLE public.core_removalcount")
            cursor.execute("ALTER TABLE public.core_removalcount DROP COLUMN later")
            cursor.execute("CLUSTER public.core_removalcount USING core_removalcount_pkey")
        self.assertTrue(open_at(FIRST_HOME))

    def test_no_page_opens_on_a_copy_and_a_site_that_becomes_one_is_shut(self):
        """In the simulated running site, changing to a restored copy closes readiness and the tested sign-in route, produces the update notice, and logs the mismatch and compared numbers."""
        def login(execute, sql, params, many, context):  # The page's checks of the login are answered for it.
            return execute("SELECT true, NULL, true, NULL" if "FROM pg_roles" in sql else sql, params, many, context)
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM django_migrations WHERE app='core' ORDER BY id DESC LIMIT 1")
            head, = cursor.fetchone()
        site = fly_health.Readiness(lambda request: HttpResponse("a page of the site"))
        ask = lambda path: site(RequestFactory().get(path))
        with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=FIRST_HOME, T1_SCHEMA=head), override_settings(ALLOWED_HOSTS=["testserver"]), \
                connection.execute_wrapper(login):
            self.assertEqual((ask("/login/").content, ask("/_ready").status_code), (b"a page of the site", 200))
            self.restored()
            with self.assertLogs("intevia.fly_health", level="ERROR") as log:
                self.assertEqual(ask("/_ready").status_code, 503)
            for words in ("this database is a copy", "Do not open it. Call a builder", "ops/backup/IF_THE_SITE_IS_A_COPY.md"):
                self.assertIn(words, log.output[0])
            with connection.cursor() as cursor:
                cursor.execute("SELECT database_made, database_here, table_made, table_here FROM public.site_numbers()")
                made = cursor.fetchone()
            self.assertNotEqual(made[2], made[3])
            for number in made:
                self.assertIn(str(number), log.output[0], "The numbers that are compared stand in the log (return 315, owed 3).")
            self.assertEqual(ask("/_ready")["X-Intevia-Home"], FIRST_HOME, "Shut, it still says where it is.")
            self.assertEqual(ask("/login/").status_code, 503, "A program that was already running shuts too.")
            self.assertIn(b"INTEVIA is being updated", ask("/login/").content)

    def test_signed_in_persons_request_page_is_shut_on_a_restored_copy(self):
        """With a simulated restored table, an authenticated request page closes after readiness rechecks it and on a fresh wrapper."""
        from django.urls import reverse
        from tests.test_law_acts import ordinary_birth
        from tests.test_uc1_office_page import signed_in
        _, person = ordinary_birth()
        with patch.object(support, "tell_team", lambda *a, **k: None):
            request = support.ask_removal(person, key=uuid4(), words="PrivateRequestMarkerForRestore")
        client = signed_in(person)
        path = reverse("support_request", args=[request.request_uuid])
        calls = []

        def page(request):
            calls.append(request.path)
            return client.get(request.path)

        site = fly_health.Readiness(page)
        make = lambda address: RequestFactory().get(address, HTTP_HOST="testserver")
        with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=FIRST_HOME), override_settings(ALLOWED_HOSTS=["testserver"]):
            self.assertContains(site(make(path)), "PrivateRequestMarkerForRestore")
            self.assertEqual(calls, [path])
            self.restored()
            with self.assertLogs("intevia.fly_health", level="ERROR"):
                self.assertEqual(site(make("/_ready")).status_code, 503)
            for wrapper in (site, fly_health.Readiness(page)):
                closed = wrapper(make(path))
                self.assertNotContains(closed, "PrivateRequestMarkerForRestore", status_code=503)
            self.assertEqual(calls, [path], "Neither closed wrapper reaches the private page.")

    def test_a_copy_shuts_a_running_site_whatever_else_is_wrong_with_it(self):
        """Return 315, box 1, owed 6. One grant is missing on the copy too. The readiness page asks first whether it is a copy."""
        def login(execute, sql, params, many, context):
            return execute("SELECT true, NULL, true, 'core_circle'" if "FROM pg_roles" in sql else sql, params, many, context)
        site = fly_health.Readiness(lambda request: HttpResponse("a page of the site"))
        ask = lambda path: site(RequestFactory().get(path)).status_code
        with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=FIRST_HOME, T1_SCHEMA="x"), override_settings(ALLOWED_HOSTS=["testserver"]), \
                connection.execute_wrapper(login), self.assertLogs("intevia.fly_health", level="ERROR"):
            self.assertEqual((ask("/login/"), ask("/_ready"), ask("/login/")), (200, 503, 200), "A missing grant alone shuts no page.")
            self.restored()
            self.assertEqual((ask("/_ready"), ask("/login/")), (503, 503))

    def test_the_two_small_answers_beside_the_pages_are_not_given_from_a_copy(self):
        """They were answered before the gate. The gate is now first, in the settings of the website too."""
        from intevia import fly_warning
        first = (Path(settings.BASE_DIR) / "intevia/fly_settings.py").read_text(encoding="utf-8")
        self.assertLess(first.index('"intevia.fly_health.Readiness"'), first.index('"intevia.fly_warning.Warning"'))
        ask = lambda path: fly_health.Readiness(fly_warning.Warning(self.fail))(RequestFactory().get(path, secure=True, headers={"host": "testserver"})).status_code
        with patch.dict(os.environ, INTEVIA_DATABASE_TARGET=FIRST_HOME, INTEVIA_MODE="live"), override_settings(ALLOWED_HOSTS=["testserver"]):
            self.assertEqual([ask(path) for path in ("/_update-status", "/_draft-scope")], [401, 401])
            self.restored()
            self.assertEqual([ask(path) for path in ("/_update-status", "/_draft-scope")], [503, 503])


class NobodyIsSentToACommandThatIsNotThereTests(SimpleTestCase):
    def test_no_program_page_email_or_note_names_the_way_back(self):
        """The source scan finds none of four retired restore identifiers in the folders and file types it checks."""
        root = Path(settings.BASE_DIR)
        for folder in ("core", "intevia", "ops", "src", ".github"):
            for path in (root / folder).rglob("*"):
                if path.suffix in (".py", ".html", ".md", ".yml", ".sql", ".toml", ".txt"):
                    text = path.read_text(encoding="utf-8")
                    for gone in ("removals_after_restore", "removal_restore", "RestoredCopyCleared", "open-without-list"):
                        self.assertNotIn(gone, text, str(path))


    def test_no_program_says_what_the_page_for_the_day_forbids(self):
        """Return 315, box 1, owed 3 and 4."""
        root = Path(settings.BASE_DIR)
        for name in ("ops/fly/way_back.py", "ops/fly/release.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn("IF_THE_SITE_IS_A_COPY.md", text)
            for wrong in ("Use the restored return", "Delete original by ID"):
                self.assertNotIn(wrong, text)
        page = (root / "ops/backup/IF_THE_SITE_IS_A_COPY.md").read_text(encoding="utf-8")
        for said in ("the true site that was moved", "What opens the true one", "FIRST_HOME", "A major update of PostgreSQL"):
            self.assertIn(said, page)


# Only the tests written here. The two parents lend their fixtures.
for case in (TheRecordTests, TheExactInstructionTests):
    for name in [name for name in dir(case) if name.startswith("test_") and name not in case.__dict__]:
        setattr(case, name, None)
del case, name  # A class left under a second name here is collected twice, and GitHub's own check refuses the run.


class EachTestIsCollectedOnceTests(SimpleTestCase):
    def test_no_test_of_this_file_is_collected_twice(self):
        """GitHub's combining check refuses a run in which one test is named twice (.github/s015_parts_gate.py)."""
        from unittest import TestLoader

        def names(suite):
            for one_ in suite:
                yield from names(one_) if hasattr(one_, "__iter__") else [one_.id()]
        found = list(names(TestLoader().loadTestsFromName("tests.test_removal_count")))
        self.assertEqual(sorted(found), sorted(set(found)))
