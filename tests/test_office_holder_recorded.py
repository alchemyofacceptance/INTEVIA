"""The record is made and shown: main's recognition, and the sentence for a holder from before INTEVIA."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models, office_holders
from src.intevia.services import cq
from tests import s015_0021_support as support
from tests import test_office_holders as holders


class RecordedAndShownTests(TransactionTestCase):
    def confirmed(self):
        lo, founder, holder, role = holders.board_with_a_chair_to_record()
        today = support.database_now().date()
        record = holders.holding(lo, role, holder, founder, today)
        office_holders._confirm(SimpleNamespace(user=holder.credential), lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
        record.refresh_from_db()
        return lo, founder, holder, role, record, today

    def test_the_coordinator_records_it_and_the_holder_holds_the_office_until_the_end_date(self):
        """Rulings WC6 and WC7: after the Coordinator's press main's own appointment stands, ending on the date given."""
        lo, founder, holder, role, record, today = self.confirmed()
        office_holders.recognise(SimpleNamespace(user=founder.credential), lo.organism_id, record, "Chair", uuid4(), office_holders.mark(record))
        record.refresh_from_db()
        event = models.ContextualRoleAssignmentStateEvent.objects.get(
            assignment__assignment_uuid=record.claim["assignment"], action="ASSIGN")
        self.assertEqual((event.event_uuid, event.evidence_reference),
                         (record.recognised_uuid, "elect-recognised:" + str(record.recognised_uuid)))
        # The event's end is main's own column; the Python model does not carry it, so the column is read (Alpha-9).
        with connection.cursor() as cursor:
            cursor.execute("SELECT effective_until FROM public.core_contextualroleassignmentstateevent WHERE id=%s", [event.pk])
            until, = cursor.fetchone()
        self.assertEqual(until.date(), record.term_ends)

    def test_the_pages_say_appointed_before_intevia_for_the_holder_recorded(self):
        """Direction 134 box 4: the sentence is kept for the recorded holder, and is not said of anybody else."""
        lo, founder, holder, role, record, today = self.confirmed()
        office_holders.recognise(SimpleNamespace(user=founder.credential), lo.organism_id, record, "Chair", uuid4(), office_holders.mark(record))
        kept = office_holders.recorded(lo.organism_id, [role.role_uuid], today)
        self.assertEqual(kept.pk, record.pk)
        self.assertTrue(office_holders.sentence(kept).startswith("Appointed before INTEVIA by the trustees on "))
        self.assertEqual(office_holders.shown(lo.organism_id, [role.role_uuid], "Somebody Else", today), "")

    def test_a_term_that_ended_while_it_waited_is_not_recorded(self):
        """Direction 134 box 4: a confirmed entry whose end date has passed is refused before main is asked."""
        lo, founder, holder, role, record, today = self.confirmed()
        models.OfficeHolderRecord.objects.filter(pk=record.pk).update(term_ends=today - timedelta(days=1))
        record.refresh_from_db()
        with self.assertRaises(cq.CQRefused):
            office_holders.recognise(SimpleNamespace(user=founder.credential), lo.organism_id, record, "Chair", uuid4(), office_holders.mark(record))
        self.assertIsNone(models.OfficeHolderRecord.objects.get(pk=record.pk).recognised_at)
