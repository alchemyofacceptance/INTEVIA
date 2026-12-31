"""Direction 625 · the Board's reasons and the organisation's line of records."""
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, IntegrityError, transaction
from django.test import TransactionTestCase, override_settings

from core import stamp_watch
from ops.stamp import stamp
from src.intevia.services import collective_voice, discussion
from tests.test_collective_voice import WORDS, address, decided, form, listed
from tests.test_record_check import tamper
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def hourly_rows(sql, limit=900):
    # Read the same snapshot and result sets as psql through the test connection.
    with connection.cursor() as cursor:
        cursor.execute(sql)
        rows = []
        while True:
            if cursor.description:
                rows.extend([str(value) for value in row] for row in cursor.fetchall())
            if not cursor.cursor.nextset():
                return rows


def omit_link(sql, params=()):
    if sql.startswith("SELECT public.cv_link("):
        return []
    return original(sql, params)


original = discussion._rows


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class VoiceLinks(TransactionTestCase):
    def test_no_link_no_version(self):
        """A lawful writer with complete lines but no event loses the entire write at commit."""
        case = decided()
        with self.assertRaisesRegex(IntegrityError, "VOICE_INCOMPLETE"), patch.object(discussion, "_rows", omit_link):
            collective_voice.record(credential=case.writer.credential, organism_uuid=case.owner.organism_id,
                                    circle_uuid=case.board.circle_uuid, thread_uuid=case.thread, result_uuid=case.result,
                                    request_uuid=uuid4(), after=0, words={k.upper(): v for k, v in WORDS.items()})
        self.assertFalse(collective_voice.versions(case.result))

    def test_words_changed_beside_an_unchanged_event(self):
        """The hourly check and a reader both find a changed line even when the list still holds the original event."""
        case = decided()
        client = signed_in(case.writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        version, = collective_voice.versions(case.result)
        page = address(case, version["id"])
        reader = signed_in(case.others[0])
        self.assertContains(reader.get(case.result_url), page)
        self.assertEqual(reader.get(address(case, uuid4())).status_code, 404)
        with patch.object(stamp_watch, "newest_list", return_value=listed(case)):
            self.assertContains(reader.get(page), "This record matches the public list")
            with patch.object(stamp, "rows", hourly_rows):
                self.assertEqual(stamp.read(b"test")[-1], [])
            tamper("UPDATE public.core_decisionreasonsline SET words='Changed.' WHERE reasons_id=%s AND kind='WHY'",
                   [version["id"]])
            with patch.object(stamp, "rows", hourly_rows):
                self.assertEqual(stamp.read(b"test")[-1],
                                 ["rewritten " + stamp.code(b"test", "core_livingorganism", case.owner.organism_id)])
            with patch("core.record_check.support.changed_record", return_value=True) as told:
                self.assertContains(reader.get(page), "This record does not match")
                told.assert_called_once()

    def test_old_versions_join_in_order(self):
        """The migration appends pre-existing versions in order and the reader sees that the links came later."""
        case = decided()
        client = signed_in(case.writer)
        # Reproduce the pre-0392 write path on this test database without moving the migration graph backwards.
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE public.core_decisionreasons DISABLE TRIGGER cv_complete")
            try:
                with patch.object(discussion, "_rows", omit_link):
                    for reason in ("First reason.", "Second reason."):
                        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS | {"why": reason})
            finally:
                cursor.execute("ALTER TABLE public.core_decisionreasons ENABLE TRIGGER cv_complete")
            first, second = reversed(collective_voice.versions(case.result))
            cursor.execute(import_module("core.migrations.0392_collective_voice_ilc").BACKFILL)
            cursor.execute("""SELECT event_uuid FROM public.core_livingorganismevent
                              WHERE action='RECORD_VOICE' AND living_organism_id=%s ORDER BY sequence""", [case.owner.pk])
            self.assertEqual(cursor.fetchall(), [(first["id"],), (second["id"],)])
        with patch.object(stamp_watch, "newest_list", return_value=listed(case)):
            page = client.get(address(case, first["id"]))
            self.assertContains(page, "The link was made later")
            self.assertContains(page, "This record matches the public list")
