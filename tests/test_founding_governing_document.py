"""After Birth one press records the governing document from the kept answers, once."""

import json
from datetime import date
from html import unescape
from unittest import mock

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import answers, governing_document as document
from src.intevia.services import library_laws
from tests import test_law_acts as laws
from tests.test_board_floor import makeup
from tests.test_founding_conceive import founder_with_terms
from tests.test_founding_germinate import germinating
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class RecordGoverningDocumentTests(TransactionTestCase):
    def born(self, *, board):
        # As the proof before this box did: no law is adopted before Birth.
        lo, founder = laws.ordinary_birth(offering_choice="FREE", board_seats=3 if board else 0, board_minimum=None)
        # The answers' own door is shut after Birth, so the row is placed as Germinate would have left it.
        models.FoundingAnswers.objects.create(
            living_organism=lo, document_title="Alder Beck Constitution", document_date=date(2026, 12, 1),
            smallest_board=3 if board else None, board_seats=3 if board else None, agreed_by="BOARD")
        return lo, founder

    def local_laws(self, lo, founder):
        rows = library_laws.our_laws(credential=founder.credential, organism_uuid=lo.organism_id)["laws"]
        return [row for row in rows if not row["inherited"]]

    def test_one_press_records_the_document_once(self):
        """The red card's button publishes and adopts one Article carrying the document's own date; a repeat adds nothing."""
        lo, founder = self.born(board=False)
        client = signed_in(founder)
        back = reverse("founding-continue", args=[lo.organism_id])
        press = reverse("founding-record-document", args=[lo.organism_id])
        card = client.get(back)
        self.assertContains(card, " is born.")
        self.assertContains(card, document.NOT_RECORDED)
        self.assertContains(card, document.BUTTON)
        self.assertEqual(self.local_laws(lo, founder), [])
        outsider, _ = founder_with_terms()
        self.assertEqual(signed_in(outsider).post(press).status_code, 404)
        landed = client.post(press, follow=True)
        self.assertEqual(landed.redirect_chain, [(back, 302)])
        self.assertContains(landed, "Your governing document is recorded.")
        self.assertNotContains(landed, document.BUTTON)
        row, = self.local_laws(lo, founder)
        self.assertEqual((row["class_name"], row["version_number"], row["content"]),
                         ("ARTICLE", 1, "# Alder Beck Constitution\n\nDated 1 December 2026."))
        again = client.post(press, follow=True)
        self.assertNotContains(again, "Your governing document is recorded.")
        self.assertEqual(len(self.local_laws(lo, founder)), 1)
        self.assertEqual(laws.query_one(
            "SELECT count(*) FROM public.core_lawact WHERE proposal=%s AND kind='ADOPT'", [row["binding"]]), 1)

    def test_the_button_is_kept_out_by_the_hold_and_an_unread_record_is_not_called_a_failure(self):
        """Held, the button records nothing. Adopted with the read-back lost, it says unconfirmed, never that it failed."""
        lo, founder = self.born(board=False)
        client = signed_in(founder)
        back = reverse("founding-continue", args=[lo.organism_id])
        press = reverse("founding-record-document", args=[lo.organism_id])
        with mock.patch.object(document.press, "hold", side_effect=document.press.Taken) as hold:
            busy = client.post(press)
        self.assertEqual((busy.status_code, hold.call_args.args), (409, (lo,)))
        self.assertIn(document.press.BUSY, unescape(busy.content.decode()))
        self.assertEqual(self.local_laws(lo, founder), [])
        with mock.patch.object(document, "recorded", side_effect=[False, RuntimeError("unread"), RuntimeError("unread")]):
            self.assertRedirects(client.post(press), back, fetch_redirect_response=False)
        words = unescape(client.get(back).content.decode())
        self.assertIn(document.UNCONFIRMED, words)
        self.assertNotIn(document.FAILURE, words)
        self.assertEqual(len(self.local_laws(lo, founder)), 1)

    def test_a_board_reads_its_numbers_from_the_recorded_document(self):
        """With a Board, the one Article holds the title, the date and both Board numbers, and the Board reads three."""
        lo, founder = self.born(board=True)
        self.assertEqual(makeup(lo)["problem"], "CIRCLE_G4_MAKEUP_MISSING")
        self.assertTrue(document.record(founder.credential, founder, lo))
        self.assertFalse(document.record(founder.credential, founder, lo))
        row, = self.local_laws(lo, founder)
        self.assertEqual(json.loads(row["content"]), {"title": "Alder Beck Constitution", "date": "2026-12-01",
                                                      "board_makeup": {"minimum": 3, "maximum": 3}})
        rule = makeup(lo)
        self.assertEqual((rule["minimum"], rule["problem"]), (3, None))

    def test_refused_before_birth(self):
        """Before Birth nothing is published or adopted, and the cause is said."""
        person, terms = founder_with_terms()
        lo = germinating(person, terms)
        answers.keep(person, lo, title="Rules", adopted_on=date(2020, 5, 1))
        with self.assertRaisesMessage(document.DocumentRefused, document.BEFORE_BIRTH):
            document.record(person.credential, person, lo)
        refused = signed_in(person).post(reverse("founding-record-document", args=[lo.organism_id]), follow=True)
        self.assertContains(refused, document.BEFORE_BIRTH)
        self.assertEqual(laws.query_one(
            "SELECT count(*) FROM public.core_lawact a JOIN public.core_livingorganismevent e ON e.id=a.event_id "
            "WHERE e.living_organism_id=%s", [lo.pk]), 0)
