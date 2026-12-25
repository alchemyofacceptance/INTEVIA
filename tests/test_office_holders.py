"""Who holds this office today? The entry, the one sentence, the record main is given, and the holder's confirmation."""
import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase

from core import models, office_holders
from src.intevia.services import discussion
from tests import cq_authority_support as board
from tests import election_support as fx
from tests import s015_0021_support as support
from tests import test_law_acts as law

TODAY = date(2026, 12, 23)
PERSON = str(uuid4())
ENTERED = {"person": PERSON, "original_body": "the trustees", "original_date": "2024-03-04",
           "evidence": "Minutes of 4 March 2024", "term_started": "2024-03-04", "term_ends": "2027-03-03",
           "key": str(uuid4())}
RECOGNITION = {"Chair": {"type": "OFFICE", "place": "CHAIR", "authority": "office:LO_COORDINATOR",
                         "term": "APPOINTMENT_RECORD"}}


def entered(**changes):
    return office_holders.HolderForm(ENTERED | changes, people=[{"person": PERSON, "name": "Amara Cole"}],
                                     today=TODAY, label="Chair")


def holding(lo, role, holder, founder, today):
    return models.OfficeHolderRecord.objects.create(
        living_organism=lo, office_uuid=role.role_uuid, code="CHAIR", holder=holder, original_body="the trustees",
        original_date=today, evidence="Minutes of the trustees' meeting", term_started=today,
        term_ends=today + timedelta(days=400), entered_by=founder)


def board_with_a_chair_to_record(entry="Chair"):
    # The office always cites "Chair". The law's entry is named as given: the same, or with the office added.
    lo, founder = law.ordinary_birth(board_seats=3)
    circle = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    cited = fx.provision(founder, lo, {entry: {"type": "OFFICE", "place": "CHAIR", "body": "LO_MEMBERSHIP"}},
                         recognitions={entry: RECOGNITION["Chair"]})
    holder = board.seat_trustee(lo, founder, circle, 1)
    role = fx.define_office(lo, founder, "CHAIR", "LO_MEMBERSHIP", "Chair", cited, board_members=True)
    return lo, founder, holder, role


class WhatIsEnteredTests(SimpleTestCase):
    def test_a_term_that_has_already_ended_is_refused_with_what_to_do_next(self):
        """Direction 134 box 4: an ended term is not recorded; the page says the office is vacant and to nominate."""
        form = entered(term_ends="2026-12-01")
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["term_ends"], [
            "This term has already ended, so there is no holder to record. The Chair is vacant: any trustee can "
            "nominate from the Board's page."])

    def test_the_page_says_appointed_before_intevia_and_never_elected(self):
        """Ruling of 9 November applied: one sentence names who decided, when, and when the term ends."""
        form = entered()
        self.assertTrue(form.is_valid(), form.errors.as_text())
        said = office_holders.sentence(SimpleNamespace(**form.cleaned_data))
        self.assertEqual(said, "Appointed before INTEVIA by the trustees on 4 March 2024. Term ends 3 March 2027.")
        self.assertNotIn("lected", said)

    def test_the_record_main_is_given_has_every_part_main_asks_for(self):
        """Main's recognition refuses a record with a part missing or added; this is exactly its thirteen parts."""
        form = entered()
        self.assertTrue(form.is_valid(), form.errors.as_text())
        record = SimpleNamespace(code="CHAIR", holder=SimpleNamespace(identity_id=PERSON), **form.cleaned_data)
        said = office_holders.claim(record, {"binding_uuid": uuid4(), "version_id": 7, "provision": "14"}, "Chair", uuid4())
        self.assertEqual(set(said), {"person", "place", "type", "binding", "version", "provision", "original_body",
                                     "original_date", "decision", "evidence", "term_start", "term_end", "assignment"})
        self.assertEqual((said["term_start"], said["term_end"], said["original_date"]),
                         ("2024-03-04T00:00:00+00:00", "2027-03-03T00:00:00+00:00", "2024-03-04"))


class HolderConfirmsTests(TransactionTestCase):
    def test_the_holder_confirms_with_one_press_and_main_keeps_the_confirmation(self):
        """Ruling WC6: the holder's press proposes them for the office and records main's own confirmation."""
        lo, founder, holder, role = board_with_a_chair_to_record()
        record = holding(lo, role, holder, founder, support.database_now().date())
        office_holders._confirm(SimpleNamespace(user=holder.credential), lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
        record.refresh_from_db()
        kept, = discussion._rows("SELECT operation, request->'claim' AS claim FROM public.core_cqact WHERE act_uuid=%s",
                                 [record.consent_uuid])
        claim = json.loads(kept["claim"]) if isinstance(kept["claim"], str) else kept["claim"]
        self.assertEqual((kept["operation"], claim), ("RECOGNITION_CONSENT", record.claim))

    def test_a_second_press_finishes_a_first_that_stopped_half_way(self):
        """Direction 155: main's proposal is in and the confirmation fails. Nothing is shown as confirmed; the next press finishes it."""
        lo, founder, holder, role = board_with_a_chair_to_record()
        record = holding(lo, role, holder, founder, support.database_now().date())
        request = SimpleNamespace(user=holder.credential)
        with mock.patch.object(office_holders.elections, "confirm_recognition", side_effect=discussion.DiscussionUnavailable()):
            with self.assertRaises(discussion.DiscussionUnavailable):
                office_holders._confirm(request, lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
        record.refresh_from_db()
        self.assertIsNone(record.confirmed_at)
        self.assertIsNone(record.consent_uuid)
        office_holders._confirm(request, lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
        record.refresh_from_db()
        self.assertIsNotNone(record.confirmed_at)
        self.assertEqual(models.ContextualRoleAssignment.objects.filter(role_definition=role).count(), 1,
                         "The second press repeats the first proposal; it does not make another.")
