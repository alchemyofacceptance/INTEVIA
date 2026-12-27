"""A page drawn for one entry never acts on another. Direction 209, from Alpha-9's review 207."""
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse

from core import models, office_holders
from tests import cq_authority_support as board
from tests import s015_0021_support as support
from tests import test_office_holders as holders
from tests.test_uc1_office_page import signed_in


def fields(page):
    # Everything the page's own forms would send back.
    return dict(re.findall(r'<input type="hidden" name="(key|shown)" value="([^"]+)"', page.content.decode()))


class OldPageTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.founder, self.first, self.role = holders.board_with_a_chair_to_record()
        circle = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        self.second = board.seat_trustee(self.lo, self.founder, circle, 2)
        self.today = support.database_now().date()
        self.url = reverse("office_holder", args=(self.lo.organism_id, self.role.role_uuid))

    def enter(self, holder, confirmed=True):
        record = holders.holding(self.lo, self.role, holder, self.founder, self.today)
        if confirmed:
            office_holders._confirm(SimpleNamespace(user=holder.credential), self.lo.organism_id, record,
                                    {"label": "Chair"}, office_holders.mark(record))
        return record

    def replaced(self, do):
        """The Coordinator's page shows the first person. The entry is then set aside and the second person entered."""
        client = signed_in(self.founder)
        old = self.enter(self.first)
        page = client.get(self.url)
        self.assertContains(page, self.first.display_name)
        models.OfficeHolderRecord.objects.filter(pk=old.pk).update(set_aside_at=support.database_now())
        new = self.enter(self.second)
        answer = client.post(self.url, fields(page) | {"do": do})
        new.refresh_from_db()
        return answer, new

    def test_an_old_record_press_records_nobody_else(self):
        """The Coordinator was shown one person, and another is entered: nobody gets the office, and the page says who is entered now."""
        answer, new = self.replaced("record")
        self.assertIsNone(new.recognised_at)
        self.assertContains(answer, office_holders.CHANGED, status_code=409)
        self.assertContains(answer, self.second.display_name, status_code=409)

    def test_an_old_set_aside_press_leaves_the_new_entry(self):
        """The Coordinator meant to set aside the first entry: the second stays."""
        answer, new = self.replaced("aside")
        self.assertIsNone(new.set_aside_at)
        self.assertContains(answer, office_holders.CHANGED, status_code=409)

    def test_an_old_confirm_press_agrees_to_no_other_dates(self):
        """The holder was shown one end date, and the entry now has another: nothing is confirmed until they see it."""
        url = reverse("office_holder_confirm", args=(self.lo.organism_id, self.role.role_uuid))
        client = signed_in(self.first)
        old = self.enter(self.first, confirmed=False)
        page = client.get(url)
        models.OfficeHolderRecord.objects.filter(pk=old.pk).update(set_aside_at=support.database_now())
        new = self.enter(self.first, confirmed=False)
        models.OfficeHolderRecord.objects.filter(pk=new.pk).update(term_ends=self.today + timedelta(days=90))
        answer = client.post(url, fields(page))
        new.refresh_from_db()
        self.assertIsNone(new.confirmed_at)
        self.assertContains(answer, office_holders.CHANGED, status_code=409)
        self.assertEqual(client.post(url, fields(answer)).status_code, 303)
        new.refresh_from_db()
        self.assertIsNotNone(new.confirmed_at)

    def test_a_holder_whose_data_was_removed_reads_former_member_and_never_nothing(self):
        """Finding 304. Their name was blanked by the removal, and the page asked to "Record that  holds this office"."""
        self.enter(self.first)
        with connection.cursor() as cursor:  # As the press cuts a name (core/removal_press.py, step 8).
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [self.first.pk])
        models.Identity.objects.filter(pk=self.first.pk).update(display_name="")
        client = signed_in(self.founder)
        page = client.get(self.url)
        self.assertContains(page, "Record that Former member holds this office")
        with mock.patch.object(office_holders, "recognise", side_effect=office_holders.EntryChanged()):
            changed = client.post(self.url, fields(page) | {"do": "record"})
        self.assertContains(changed, "Record that Former member holds this office", status_code=409)
