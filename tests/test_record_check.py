"""Check this record: the answer is never better than what was compared, and INTEVIA Support hears of a changed record once."""
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.db import connection, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, stamp_watch
from tests import s015_0021_support as support
from tests import test_law_acts as acts
from tests.office_record_support import approved_office
from tests.test_f0_ui import Markup
from tests.test_ilc_sources import adoption_event
from tests.test_law_records import Document
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_law_pages import adopt

BASE = "https://receipts.example/main"
CHAIN = "public.core_livingorganismevent"
MADE_AGAIN = f"public.s015_0022_digest('s015r1',public.s015_0022_l1_preimage('{CHAIN}'::regclass,to_jsonb(e)))"


def tamper(sql, values=()):
    # What only somebody with the database itself could do: the guards that refuse every change are switched off.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role=replica")
        cursor.execute(sql, values)


@override_settings(INTEVIA_RECEIPTS_ADDRESS=BASE)
class CheckARecord(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder = acts.ordinary_birth()
        self.law = adopt(self, self.owner, self.founder, Document(self.founder, content="# Reserves Policy\n[#1] Six months."))
        self.event = adoption_event(self.owner, self.law.proposal)
        adopt(self, self.owner, self.founder, Document(self.founder, content="# Spending Policy\n[#1] Ask first."))
        self.client = signed_in(acts.add_member(self.owner))
        self.page = reverse("law_record_check", args=(self.owner.organism_id, self.law.proposal, 1))
        self.addCleanup(stamp_watch._kept.clear)

    def listed(self, later=timedelta(hours=1)):
        # A public list in the stamp's own format, with every line of records where it stands now.
        at = support.database_now() + later
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT DISTINCT ON (living_organism_id) sequence,l1_commitment FROM {CHAIN} ORDER BY living_organism_id,sequence DESC")
            lines = [f"chain {number:032x} {place} {head}\n" for number, (place, head) in enumerate(cursor.fetchall())]
        return at, (f"intevia-stamp 1\nperiod {at:%Y-%m-%dT%H}:00:00Z\nboundary {at:%Y-%m-%dT%H:%M:%S.%f}Z\nprevious opening\n"
                    f"schema {'a' * 64}\nchains {len(lines)}\n" + "".join(lines))

    def check(self, page=None, *, now=None, client=None, address=None):
        stamp_watch._kept.clear()
        with patch.object(stamp_watch, "fetch", side_effect=page if isinstance(page, Exception) else lambda *a, **k: page), \
             patch("core.record_check.database_now", return_value=now or support.database_now()):
            return (client or self.client).get(address or self.page)

    def make_line_again(self):
        # Somebody makes every link of the line again, so that INTEVIA's own record agrees with itself. The public list does not.
        tamper(f"UPDATE {CHAIN} e SET evidence_reference='changed' WHERE id=%s", [self.event.pk])
        tamper(f"UPDATE {CHAIN} e SET l1_commitment={MADE_AGAIN} WHERE id=%s", [self.event.pk])
        last = models.LivingOrganismEvent.objects.filter(living_organism=self.owner).order_by("-sequence").first().sequence
        for sequence in range(self.event.sequence + 1, last + 1):
            tamper(f"UPDATE {CHAIN} e SET predecessor_l1_commitment=(SELECT p.l1_commitment FROM {CHAIN} p WHERE p.id=e.predecessor_id) "
                   "WHERE living_organism_id=%s AND sequence=%s", [self.owner.pk, sequence])
            tamper(f"UPDATE {CHAIN} e SET l1_commitment={MADE_AGAIN} WHERE living_organism_id=%s AND sequence=%s", [self.owner.pk, sequence])

    def test_an_unchanged_record_matches_and_shows_no_number(self):
        """A record that stands as the public list holds it matches, and the page gives away no fingerprint and no length of the line."""
        at, page = self.listed()
        answer = self.check(page, now=at)
        self.assertContains(answer, "This record matches the public list")
        self.assertContains(answer, "The wording of the Policy was not compared")
        self.assertContains(answer, "No independent service proves their time yet.")
        self.assertNotRegex(answer.content.decode(), r"s015r1|[0-9a-f]{64}")
        self.assertFalse(models.SupportFault.objects.exists())
        law = Markup(self.client.get(reverse("organisation_law_version", args=(self.owner.organism_id, self.law.proposal, 1))).content.decode())
        path, = law.select("ol", classes=("office-timeline",))
        self.assertEqual([link["attrs"]["href"] for link in law.select("a", within=path) if link["text"].strip() == "Check this record"], [self.page])

    def test_two_whole_records_after_restore_tell_support_once_for_the_organisation(self):
        """666. Two intact records behind the public list give one organisation warning and no accusation of change."""
        second = adopt(self, self.owner, self.founder, Document(self.founder, content="# Travel Policy\n[#1] Ask."))
        other = reverse("law_record_check", args=(self.owner.organism_id, second.proposal, 1))
        # The public list still carries a later head which is absent from this restored database.
        at, page = self.listed()
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT sequence,l1_commitment FROM {CHAIN} WHERE living_organism_id=%s ORDER BY sequence DESC LIMIT 1",
                           [self.owner.pk])
            place, head = cursor.fetchone()
        page = page.replace(f" {place} {head}", f" {place + 1} s015r1:{'d' * 64}")
        answers = [self.check(page, now=at, address=url) for url in (self.page, other)]
        self.assertEqual((sum(b"This record does not match" in a.content for a in answers),
                          models.SupportRequest.objects.filter(kind="FAULT", tier="2").count()), (0, 1))
        for answer in answers:
            self.assertContains(answer, "INTEVIA’s record for this organisation is shorter than the public list says")
            self.assertContains(answer, "INTEVIA Support has been told.")
            self.assertNotContains(answer, "This record matches the public list")
            self.assertNotRegex(answer.content.decode(), r"s015r1|[0-9a-f]{64}")
        self.assertEqual(models.SupportFaultTime.objects.get().living_organism_id, self.owner.pk)

    def test_an_unidentified_longer_line_does_not_prove_a_restore(self):
        """666. Two possible anonymous lengths cannot establish which belongs to this organisation."""
        at, page = self.listed()
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT max(sequence) FROM {CHAIN} WHERE living_organism_id=%s", [self.owner.pk])
            place, = cursor.fetchone()
        page = (page.split("chains ")[0] + f"chains 2\nchain {'a' * 32} {place} s015r1:{'b' * 64}\n"
                f"chain {'c' * 32} {place + 1} s015r1:{'d' * 64}\n")
        answer = self.check(page, now=at)
        self.assertContains(answer, "INTEVIA’s record may be shorter")
        self.assertNotContains(answer, "This record does not match")
        self.assertNotContains(answer, "This record matches the public list")
        self.assertEqual(models.SupportRequest.objects.get(kind="FAULT").tier, "2")

    def longer_line_beside(self, page):
        lines = page.split("chains ")[1].splitlines()[1:]
        place = max(int(line.split()[2]) for line in lines) + 1
        return (page.split("chains ")[0] + f"chains {len(lines) + 1}\n" + "\n".join(lines) + f"\nchain {'c' * 32} {place} s015r1:{'d' * 64}\n")

    def test_a_line_made_again_beside_a_longer_one_is_said_to_be_perhaps_changed(self):
        """669. A whole line made again is not explained as shorter alone when another organisation's line is longer."""
        at, page = self.listed()
        self.make_line_again()
        answer = self.check(self.longer_line_beside(page), now=at)
        self.assertContains(answer, "INTEVIA’s record may be shorter than the public list says, or it may have been changed.")
        self.assertContains(answer, "INTEVIA Support has been told.")

    def test_a_later_gap_of_the_same_organisation_reaches_support_again(self):
        """669. One list gives one request however often it is read, and a gap against a later list gives another."""
        first, later = self.listed(), self.listed(timedelta(hours=2))
        self.make_line_again()
        for at, page in (first, first, later):
            self.check(self.longer_line_beside(page), now=at)
        self.assertEqual(models.SupportRequest.objects.filter(kind="FAULT").count(), 2)

    def test_a_changed_record_is_caught_and_told_once(self):
        """A changed record, a changed later one, and a whole line made again all fail to match; INTEVIA Support is told once for the record."""
        at, page = self.listed()
        changed = f"UPDATE {CHAIN} e SET evidence_reference='changed' WHERE id=%s"
        again = f"UPDATE {CHAIN} e SET l1_commitment={MADE_AGAIN} WHERE id=%s"
        later = models.LivingOrganismEvent.objects.get(living_organism=self.owner, sequence=self.event.sequence + 1)
        for name, first, second, why in (
                ("this record", (changed, [self.event.pk]), None, "Its fingerprint is not the one that was written with it."),
                ("a later record", (changed, [later.pk]), None, "A record that came after it no longer follows the one before."),
                ("made again alone", (changed, [self.event.pk]), (again, [self.event.pk]), "A record that came after it no longer follows")):
            with self.subTest(name=name), transaction.atomic():
                tamper(*first)
                if second:
                    tamper(*second)
                self.assertContains(self.check(page, now=at), why)
                self.assertContains(self.check(page, now=at), "This record does not match")
                self.assertContains(self.check(OSError("down"), now=at), "This record does not match")
                self.assertEqual(models.SupportRequest.objects.filter(fault__key=f"record-does-not-match:{self.event.event_uuid}").count(), 1)
                self.assertEqual(models.SupportFaultTime.objects.count(), 1)
                transaction.set_rollback(True)
        self.make_line_again()
        answer = self.check(page, now=at)
        self.assertContains(answer, "This record does not match")
        self.assertContains(answer, "does not hold it.")
        self.assertContains(answer, "INTEVIA Support has been told.")

    def test_what_was_not_compared_is_never_called_a_match_or_a_fault(self):
        """A record newer than the list, a list that cannot be read or is no list, and no address each say so, and Support hears nothing."""
        at, page = self.listed()
        newer = adopt(self, self.owner, self.founder, Document(self.founder, content="# New Policy\n[#1] Yes."))
        address = reverse("law_record_check", args=(self.owner.organism_id, newer.proposal, 1))
        early = page.replace(f"boundary {at:%Y-%m-%dT%H:%M:%S.%f}Z", f"boundary {at:%Y-%m-%dT%H}:00:00.000000Z")
        with patch("src.intevia.services.record_check.JUST_BEFORE", timedelta(hours=2)):
            self.assertContains(self.check(early, now=at, address=address), "No public list holds this record yet")
        for bad in (OSError("The receipts answered 429."), None, "", page[:-9], page.replace("chains ", "chains 9"), "<html>"):
            answer = self.check(bad, now=at)
            self.assertContains(answer, "INTEVIA could not read the public list")
            self.assertNotContains(answer, "matches the public list")
        with override_settings(INTEVIA_RECEIPTS_ADDRESS=""):
            answer = self.check(AssertionError("No address, so nothing is asked."), now=at)
            self.assertContains(answer, "INTEVIA does not publish its lists from this website yet.")
            self.assertNotContains(answer, "See INTEVIA's public lists")
        self.assertFalse(models.SupportFault.objects.exists())

    def test_who_may_not_open_the_record_learns_nothing(self):
        """Somebody outside gets for a real record, a changed one and one that does not exist the same page, and no list is read."""
        at, page = self.listed()
        _, stranger = acts.ordinary_birth()
        nowhere = self.page.replace(str(self.law.proposal), str(uuid4()))
        with patch.object(stamp_watch, "newest_list", side_effect=AssertionError("Not for somebody outside.")):
            answers = [signed_in(stranger).get(address) for address in (self.page, nowhere)]
            tamper(f"UPDATE {CHAIN} e SET evidence_reference='changed' WHERE id=%s", [self.event.pk])
            answers.append(signed_in(stranger).get(self.page))
        self.assertEqual([answer.status_code for answer in answers], [404] * 3)
        self.assertEqual(len({answer.content for answer in answers}), 1)
        self.assertFalse(models.SupportFault.objects.exists())

    def test_the_mark_on_an_offices_path_leads_to_the_check(self):
        """On an office's path and on the record's own page, the mark opens the check of that very record, and it matches."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        at, page = self.listed()
        client = signed_in(founder)
        target = reverse("ilc_record_check", args=(owner.organism_id, office, "law_adoption", event.event_uuid))
        for address in (reverse("office_page", args=(owner.organism_id, office)),
                        reverse("ilc_office_entry", args=(owner.organism_id, office, "law_adoption", event.event_uuid))):
            links = [link["attrs"]["href"] for link in Markup(client.get(address).content.decode()).select("a")
                     if link["text"].strip() == "Check this record"]
            self.assertIn(target, [urlsplit(link).path for link in links])
        self.assertContains(self.check(page, now=at, client=client, address=target), "This record matches the public list")

    def test_the_list_cannot_confirm_a_record_written_after_its_boundary(self):
        """A list dated before its own matching entry gives no assurance and raises no alarm."""
        at, page = self.listed(later=-timedelta(hours=1))
        answer = self.check(page, now=at)
        self.assertContains(answer, "Not compared")
        self.assertNotContains(answer, "matches the public list")
        self.assertNotContains(answer, "Read this list")
        self.assertFalse(models.SupportFault.objects.exists())

    def test_an_impossible_list_position_is_not_a_fault_in_the_record(self):
        """A list placing an unchanged fingerprint beyond the end of its line is unusable evidence."""
        at, page = self.listed()
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT sequence,l1_commitment FROM {CHAIN} WHERE living_organism_id=%s ORDER BY sequence DESC LIMIT 1",
                           [self.owner.pk])
            place, head = cursor.fetchone()
        bad = page.replace(f" {place} {head}", f" {place + 1} {head}")
        self.assertNotEqual(page, bad)
        self.assertContains(self.check(bad, now=at), "Not compared")
        self.assertFalse(models.SupportFault.objects.exists())

    def test_empty_or_unusable_list_is_not_a_verdict(self):
        """An empty, incomplete, duplicated or impossible list gives neither a match nor an alarm."""
        at, page = self.listed()
        prefix, rest = page.split("chains ")
        rows = rest.splitlines(keepends=True)[1:]
        for bad in (prefix + "chains 0\n", prefix + "chains 1\nchain " + "0" * 32 + " 0 none\n",
                    page.replace("chains ", "chains " + "9" * 5000), page[:-1],
                    page.replace("previous opening", "previous unknown " + "f" * 64),
                    page.replace(f"boundary {at:%Y-%m-%dT%H:%M}", f"boundary {at:%Y-%m-%dT%H}:77"),
                    prefix + f"chains {len(rows)+1}\n" + "".join(rows + [rows[-1]])):
            with self.subTest(size=len(bad)):
                answer = self.check(bad, now=at)
                self.assertContains(answer, "INTEVIA could not read the public list")
                self.assertNotContains(answer, "This record does not match")
        self.assertFalse(models.SupportFault.objects.exists())

    def test_local_difference_is_not_a_public_comparison(self):
        """With no list a local difference reports only the local fault and gives Support no private context."""
        tamper(f"UPDATE {CHAIN} SET evidence_reference='changed' WHERE id=%s", [self.event.pk])
        with override_settings(INTEVIA_RECEIPTS_ADDRESS=""):
            answer = self.check()
        self.assertContains(answer, "This record does not match")
        self.assertContains(answer, "Not compared")
        self.assertNotContains(answer, "None holds it yet")
        occurrence = models.SupportFaultTime.objects.get()
        self.assertIsNone(occurrence.living_organism_id)
        self.assertEqual(set(occurrence.facts), {"What differs"})

    def test_an_office_check_does_not_distinguish_a_restricted_record(self):
        """The check gives the same refusal for restricted and absent office entries without fetching a list."""
        address = reverse("ilc_record_check", args=(self.owner.organism_id, uuid4(), "law_adoption", uuid4()))
        with patch("core.record_check.ilc_entry_read", side_effect=[{"state": "known"}, None]), \
             patch.object(stamp_watch, "newest_list", side_effect=AssertionError("No public read")):
            known, absent = self.client.get(address), self.client.get(address)
        self.assertEqual((known.status_code, absent.status_code), (404, 404))
        self.assertEqual(known.content, absent.content)

    def test_an_inherited_adoption_has_no_local_check(self):
        """An inherited adoption offers no check of the local organisation's records."""
        args = (self.owner.organism_id, uuid4(), "law_adoption", uuid4())
        entry = {"state": "released", "kind": "Policy adoption recorded", "inherited": True,
                 "sentence": "INTEVIA adopted the Policy."}
        with patch("core.ilc_pages.ilc_entry_read", return_value=entry), \
             patch("core.record_check.ilc_entry_read", return_value=entry), \
             patch.object(stamp_watch, "newest_list", side_effect=AssertionError("No local check")):
            self.assertNotContains(self.client.get(reverse("ilc_office_entry", args=args)), "Check this record")
            self.assertEqual(self.client.get(reverse("ilc_record_check", args=args)).status_code, 404)

    def test_the_office_reader_must_still_be_admitted_after_the_wait(self):
        """An office record withdrawn while the public list is read gives no answer or private words."""
        address = reverse("ilc_record_check", args=(self.owner.organism_id, uuid4(), "topic", uuid4()))
        entry = {"state": "released", "sentence": "Earlier private words"}
        with patch("core.record_check.ilc_entry_read", side_effect=[entry, None]), \
             patch.object(stamp_watch, "newest_list", return_value=None) as read, \
             patch("core.record_check.record_check.compare", side_effect=AssertionError("No comparison")):
            answer = self.client.get(address)
        read.assert_called_once()
        self.assertNotContains(answer, entry["sentence"], status_code=404)


class PublicListRead(SimpleTestCase):
    now = datetime(2026, 12, 30, 9, 59, tzinfo=timezone.utc)
    page = ("intevia-stamp 1\nperiod 2026-12-30T09:00:00Z\nboundary 2026-12-30T09:03:00.000000Z\n"
            f"previous 2026-12-30T08:00:00Z {'a' * 64}\nschema {'b' * 64}\nchains 1\nchain {'c' * 32} 1 s015r1:{'d' * 64}\n")

    def setUp(self):
        stamp_watch._kept.clear()
        self.addCleanup(stamp_watch._kept.clear)

    def test_a_late_list_cannot_be_replaced_by_an_old_cached_match(self):
        """At the hour boundary neither the cache nor a fallback supplies an earlier verdict."""
        with patch.object(stamp_watch, "fetch", side_effect=[self.page, None, self.page]) as request:
            self.assertIsNotNone(stamp_watch.newest_list(BASE, self.now))
            self.assertIsNone(stamp_watch.newest_list(BASE, self.now + timedelta(minutes=1)))
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.args[0], BASE + "/stamps/2026/12/30/10/manifest.txt")

    def test_the_list_cannot_come_from_the_future(self):
        """An impossible future boundary in the right hour cannot produce a verdict."""
        self.assertIsNone(stamp_watch.newest_list(BASE, self.now.replace(minute=1), lambda url: self.page))

    def test_one_slow_read_has_one_deadline_and_no_queue(self):
        """One stalled read cannot keep a page waiting or start another fetch for other readers."""
        entered, release = Event(), Event()

        def slow(address):
            entered.set()
            release.wait(3)
            return self.page

        try:
            with patch.object(stamp_watch, "PAGE_WAITS", 0.05):
                self.assertIsNone(stamp_watch.newest_list(BASE, self.now, slow))
                self.assertTrue(entered.wait(1))
                for _ in range(20):
                    self.assertIsNone(stamp_watch.newest_list(BASE, self.now, lambda url: self.page))
        finally:
            release.set()
            if stamp_watch._reading.acquire(timeout=2):
                stamp_watch._reading.release()

    def test_a_short_or_oversized_answer_is_not_a_list(self):
        """A short or oversized body is refused even when what arrived looks complete."""
        with patch.object(stamp_watch, "HTTPSConnection") as connect:
            reply = connect.return_value.getresponse.return_value.__enter__.return_value
            reply.status = 200
            for length, data in ((len(self.page) + 1, self.page.encode()), (None, b"x" * (stamp_watch.PAGE_BYTES + 1)),
                                 (stamp_watch.PAGE_BYTES + 1, self.page.encode())):
                with self.subTest(length=length):
                    stamp_watch._kept.clear()
                    reply.read1.reset_mock()
                    reply.getheader.side_effect = lambda name, default=None: (str(length) if name == "Content-Length"
                                                                             and length is not None else default)
                    reply.read1.side_effect = [data, b""]
                    self.assertIsNone(stamp_watch.newest_list(BASE, self.now))
                    if length and length > stamp_watch.PAGE_BYTES:
                        reply.read1.assert_not_called()
                    else:
                        self.assertEqual(reply.read1.call_args_list[0].args, (stamp_watch.PAGE_BYTES + 1,))

    def test_only_the_configured_host_is_asked(self):
        """A redirect cannot make the check read a second address."""
        with patch.object(stamp_watch, "HTTPSConnection") as connect:
            reply = connect.return_value.getresponse.return_value.__enter__.return_value
            reply.status = 302
            self.assertIsNone(stamp_watch.newest_list(BASE, self.now))
            connect.assert_called_once_with("receipts.example", None, timeout=stamp_watch.PAGE_WAITS)
            reply.read1.assert_not_called()

    def test_a_complete_list_may_arrive_in_pieces(self):
        """A complete list arriving in pieces is read once and reused within its hour."""
        with patch.object(stamp_watch, "HTTPSConnection") as connect:
            reply = connect.return_value.getresponse.return_value.__enter__.return_value
            reply.status = 200
            reply.getheader.side_effect = lambda name, default=None: str(len(self.page)) if name == "Content-Length" else default
            reply.read1.side_effect = [self.page[:18].encode(), self.page[18:].encode(), b""]
            result = stamp_watch.newest_list(BASE, self.now)
            self.assertEqual(result["heads"], {"s015r1:" + "d" * 64: 1})
            self.assertEqual(stamp_watch.newest_list(BASE, self.now), result)
            connect.assert_called_once()
