"""Our Board's offices: the Organisation Coordinator adds an office that cites the clause creating it."""
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase

from core import board_offices, election_rule
from src.intevia.services import organism_role_definition_service as definitions
from tests import test_law_acts as law


class OfficeFormTests(SimpleTestCase):
    def test_an_office_of_their_own_keeps_the_name_they_gave(self):
        """TAR-1: direction 120 box 1. "Membership Secretary" becomes one office, shown under that name."""
        code = board_offices.office_code(board_offices.OWN, "Membership Secretary")
        self.assertEqual((code, election_rule._record_names.office_label(code)),
                         ("MEMBERSHIP_SECRETARY", "Membership Secretary"))

    def test_an_office_the_board_already_has_is_refused_in_plain_words(self):
        """TAR-1: direction 120 box 1. A second Chair is stopped on the form, before main is asked."""
        form = board_offices.OfficeForm({"office": "CHAIR", "clause": "12.3", "key": str(uuid4())}, taken=["CHAIR"])
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["office"], ["Your Board already has this office."])


class AddOfficeTests(TransactionTestCase):
    def test_the_coordinator_adds_a_chair_the_board_elects(self):
        """TAR-1: direction 120 box 1. After main's one act the Chair exists, cites its clause, and the Board elects it."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        board_offices.add_office(founder.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1")
        chair, = [election_rule.office_facts(row) for row in election_rule.offices(lo.organism_id)]
        self.assertEqual((chair["label"], chair["cited"], chair["who"]), ("Chair", "12.3", "The Board"))

    def test_main_refuses_the_same_office_twice(self):
        """TAR-1: organism_role_definition_service. A code that exists is refused by main, not written twice."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        board_offices.add_office(founder.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1")
        with self.assertRaises(definitions.S015RoleDefinitionRefused):
            board_offices.add_office(founder.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1")
