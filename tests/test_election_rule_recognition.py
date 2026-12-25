"""The election rule says who may record a holder appointed before INTEVIA, and main can read it."""
import json

from django.test import SimpleTestCase, TransactionTestCase

from core import election_rule
from src.intevia.services import discussion
from tests import election_support as fx
from tests import test_election_rule_form as rule_form
from tests import test_law_acts as law

ENTRY = {"type": "OFFICE", "place": "TREASURER", "authority": "office:LO_COORDINATOR", "term": "APPOINTMENT_RECORD"}


class RuleSaysWhoRecordsTests(SimpleTestCase):
    def test_the_rule_names_the_coordinator_and_always_an_end_date_and_says_so_in_words(self):
        """Rulings WC6 and WC7: the Bylaw files the entry under the office's own name, and the check page says it."""
        answers = rule_form.cleaned()
        self.assertEqual(election_rule.bylaw(answers, rule_form.TREASURER)["recognitions"], {"Treasurer": ENTRY})
        self.assertIn(election_rule.HELD_BEFORE, election_rule.words(answers, rule_form.TREASURER))


class MainReadsTheEntryTests(TransactionTestCase):
    def test_main_finds_the_entry_in_a_law_in_force(self):
        """Direction 134 box 1: with the rule's three sections in force, main's own reader returns the entry."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        wording = election_rule.bylaw(rule_form.cleaned(), rule_form.TREASURER)
        cited = fx.provision(founder, lo, wording["elections"], vacancies=wording["vacancies"],
                             recognitions=wording["recognitions"])
        spec = {"binding": str(cited["binding_uuid"]), "version": cited["version_id"], "provision": "Treasurer"}
        rows = discussion._rows("""
            SELECT public.elect_continuity_clause(lo.id,%s::jsonb,'recognitions',public.intevia_clock_statement()) AS entry
              FROM public.core_livingorganism lo WHERE lo.organism_id=%s""", [json.dumps(spec), lo.organism_id])
        entry = rows[0]["entry"]
        self.assertEqual(json.loads(entry) if isinstance(entry, str) else entry, ENTRY)
