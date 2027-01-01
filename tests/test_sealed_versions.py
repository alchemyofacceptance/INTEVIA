from secrets import token_bytes
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings

from core import board_seats, models
from src.intevia.services import library_document_reads as library, sealed_board as seals, sealed_versions as words
from src.intevia.services.clock import database_now
from tests import test_law_acts as laws
from tests.test_board_meeting_called import board
from tests.test_sealed_board import scope


def ordinary_counts():
    with connection.cursor() as cursor:
        cursor.execute("""SELECT (SELECT count(*) FROM public.core_discpost),
                                 (SELECT count(*) FROM public.core_homenotice),
                                 (SELECT count(*) FROM public.core_libraryresourceversion),
                                 (SELECT count(*) FROM public.core_librarypublicrelease),
                                 (SELECT count(*) FROM public.core_studynote)""")
        return cursor.fetchone()


@override_settings(INTEVIA_SEALED_BOARD=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Versions(TransactionTestCase):
    def setUp(self):
        self.key = token_bytes(32)
        self.enterContext(self.settings(INTEVIA_SEALED_BOARD_KEYS={1: self.key}))
        self.lo, (self.owner, self.chair, self.third) = board(chairs=(1,))
        self.home = scope(self.lo)
        self.who = self.chair.credential
        self.reader = self.third.credential

    def start(self, kind='DISCUSSION'):
        proposal = seals.preview(self.who, *self.home, kind)
        return seals.seal(self.who, proposal, uuid4(), accepted=True).seal

    def test_discussion(self):
        """A reply inherits its seal and only its own author can extend its exact current version."""
        key = self.start()
        press = uuid4()
        with self.assertRaises(seals.Unavailable):
            words.save(self.reader, *self.home, key, press, title='First', body='No')
        root = words.save(self.who, *self.home, key, press, title='First', body='Start')
        self.assertEqual(root, words.save(self.who, *self.home, key, press, title='First', body='Start'))
        with self.assertRaises(seals.Unavailable):
            words.save(self.who, *self.home, key, press, title='First', body='Different')
        answer = words.save(self.reader, *self.home, key, uuid4(), body='First reply', reply=True)
        for person, seal, reply in [(self.who, key, True), (self.reader, self.start(), True),
                                     (self.reader, key, False)]:
            with self.assertRaises(seals.Unavailable):
                words.save(person, *self.home, seal, uuid4(), previous=answer, reply=reply, body='No')
        corrected = words.save(self.reader, *self.home, key, uuid4(), previous=answer, reply=True, body='Correction')
        with self.assertRaises(seals.Unavailable):
            words.save(self.reader, *self.home, key, uuid4(), previous=answer, reply=True, body='Stale')
        rows = words.history(self.owner.credential, *self.home, key)
        self.assertEqual([r.version for r in rows], [root, answer, corrected])
        self.assertEqual([(r.seal, r.item, r.previous) for r in rows],
                         [(key, key, None), (key, answer, None), (key, answer, answer)])

    def test_documents(self):
        """A Board document keeps earlier editions without creating a publication, post, notice or study source."""
        outsider = laws.add_member(self.lo).credential
        before = ordinary_counts()
        key = self.start('DOCUMENT')
        title, text = 'Celandine distinctive title', 'Words about the winter footbridge'
        first = words.save(self.who, *self.home, key, uuid4(), title=title, body=text)
        with self.assertRaises(seals.Unavailable):
            words.save(self.reader, *self.home, key, uuid4(), title=title, body=text, previous=first)
        with self.assertRaises(seals.Unavailable):
            words.save(self.who, *self.home, key, uuid4(), reply=True, body=text)
        second = words.save(self.who, *self.home, key, uuid4(), title=title, body='Changed', previous=first)
        self.assertEqual(ordinary_counts(), before)
        self.assertIsNone(library.read_document(credential=outsider, document_key=key))
        self.assertIsNone(library.read_document(credential=self.who, document_key=second))
        with self.assertRaises(seals.Unavailable):
            words.history(outsider, *self.home, key)
        rows = words.history(self.reader, *self.home, key)
        self.assertEqual([(r.version, r.body) for r in rows], [(first, text), (second, 'Changed')])
        self.assertNotIn(text, repr(rows))
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.sealed_versions(%s,%s)", [key, self.third.pk])
            self.assertEqual(cursor.fetchone(), (0,))
            for table in ('core_boardseal', 'core_sealedversion'):
                cursor.execute('SELECT to_jsonb(r)::text FROM public.' + table + ' r')
                for row, in cursor.fetchall():
                    for marker in (title, text):
                        self.assertNotIn(marker, row)
            cursor.execute('SELECT envelope FROM public.core_sealedversion')
            for envelope, in cursor.fetchall():
                for marker in (title, text):
                    self.assertNotIn(marker.encode(), bytes(envelope))

    def test_guard(self):
        """An unscoped insert and attempts to rewrite or remove a version fail in PostgreSQL."""
        key = self.start()
        version = words.save(self.who, *self.home, key, uuid4(), title='A', body='B')
        with connection.cursor() as cursor:
            with self.assertRaises(DatabaseError), transaction.atomic():
                cursor.execute("""
                    INSERT INTO public.core_sealedversion
                       (version_uuid,seal_uuid,item_uuid,previous,ordinal,request_uuid,actor_id,key_number,envelope)
                    SELECT %s,seal_uuid,item_uuid,version_uuid,2,%s,actor_id,key_number,envelope
                    FROM public.core_sealedversion WHERE version_uuid=%s
                """, [uuid4(), uuid4(), version])
            for sql in ('UPDATE public.core_sealedversion SET ordinal=2',
                        'DELETE FROM public.core_sealedversion', 'TRUNCATE public.core_sealedversion'):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    cursor.execute(sql)
        self.assertEqual([v.version for v in words.history(self.reader, *self.home, key)], [version])

    def test_release(self):
        """Losing the seat after opening the words but before release withholds the result."""
        key = self.start()
        words.save(self.who, *self.home, key, uuid4(), title='A', body='B')
        place = board_seats._board(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.third)
        original = words._open

        def expire(*args):
            entry = original(*args)
            self.assertTrue(board_seats.end_seat(self.reader, self.lo, place, member.pk, 'notice', database_now().date()))
            return entry

        with patch.object(words, '_open', side_effect=expire) as opened:
            with self.assertRaises(seals.Unavailable):
                words.history(self.reader, *self.home, key)
            opened.assert_called_once()
        self.assertTrue(seals.may_read(self.reader, *self.home))  # The whole attempt was undone.
        board_seats.end_seat(self.reader, self.lo, place, member.pk, 'notice', database_now().date())
        with self.assertRaises(seals.Unavailable):
            words.save(self.reader, *self.home, key, uuid4(), reply=True, body='Too late')
        with self.assertRaises(seals.Unavailable):
            words.history(self.reader, *self.home, key)
        self.assertEqual(len(words.history(self.who, *self.home, key)), 1)

    def test_closed(self):
        """Closing the switch or losing a required hosted key releases no partial history and writes nothing."""
        key = self.start()
        first = words.save(self.who, *self.home, key, uuid4(), title='Private', body='One')
        later = token_bytes(32)
        with self.settings(INTEVIA_SEALED_BOARD_KEYS={1: self.key, 2: later}):
            second = words.save(self.who, *self.home, key, uuid4(), title='Private', body='Two', previous=first)
        for changes in ({'INTEVIA_SEALED_BOARD': False}, {'INTEVIA_SEALED_BOARD_KEYS': {}},
                        {'INTEVIA_SEALED_BOARD_KEYS': {1: self.key, 2: token_bytes(32)}},
                        {'INTEVIA_SEALED_BOARD_KEYS': {2: later}}):
            with self.settings(**changes):
                with self.assertRaises(seals.Unavailable):
                    words.history(self.reader, *self.home, key)
                with self.assertRaises(seals.Unavailable):
                    words.save(self.who, *self.home, key, uuid4(), reply=True, body='Not recorded')
        with self.settings(INTEVIA_SEALED_BOARD_KEYS={1: self.key, 2: later}):
            self.assertEqual([v.version for v in words.history(self.reader, *self.home, key)], [first, second])
