"""Several offices from one clause: main admits a law's entry named with the clause and the office."""
from types import SimpleNamespace
from uuid import uuid4

from django.test import TransactionTestCase

from core import office_holders
from src.intevia.services import cq
from tests import s015_0021_support as support
from tests import test_office_holders as holders


class EntryNamedWithTheOfficeTests(TransactionTestCase):
    def test_main_accepts_an_entry_named_with_the_clause_and_the_office(self):
        """Direction 139 box 1: an office citing "Chair" is served by the entry "Chair · CHAIR", as by "Chair" alone."""
        lo, founder, holder, role = holders.board_with_a_chair_to_record(entry="Chair · CHAIR")
        record = holders.holding(lo, role, holder, founder, support.database_now().date())
        office_holders._confirm(SimpleNamespace(user=holder.credential), lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
        record.refresh_from_db()
        self.assertEqual((record.claim["provision"], record.consent_uuid is not None), ("Chair · CHAIR", True))

    def test_main_still_refuses_an_entry_named_for_another_office(self):
        """Direction 139 box 1: the entry "Chair · TREASURER" does not serve the Chair; the citation test is not loosened."""
        lo, founder, holder, role = holders.board_with_a_chair_to_record(entry="Chair · TREASURER")
        record = holders.holding(lo, role, holder, founder, support.database_now().date())
        with self.assertRaises(cq.CQRefused):
            office_holders._confirm(SimpleNamespace(user=holder.credential), lo.organism_id, record, {"label": "Chair"}, office_holders.mark(record))
