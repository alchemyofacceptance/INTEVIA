"""Your Board's offices: what the constitution names is offered with its clause, and the next thing is said."""
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase

from core import board_offices, election_rule
from src.intevia.services import constitution_reader as reader
from tests import test_law_acts as law


def clause(number, heading, words):
    return SimpleNamespace(number=number, heading=heading, kind="", page=None, words=words)


BOARD_ELECTS = [clause("14", "Officers", "14.2 The trustees shall elect from among their number a Chair and a Treasurer.\n"
                                         "14.3 The officers hold office for a term of one year.")]
MEMBERS_ELECT = [clause("18", "Officers", "(2) The charity shall have the following officers:\n(a) A chair."),
                 clause("19", "Appointment", "(1) The charity in general meeting shall elect the officers.")]


class WhatThePageOffersTests(SimpleTestCase):
    def test_an_office_the_board_chooses_is_offered_and_one_it_already_has_is_not(self):
        """Direction 130 box 2: the Treasurer is offered with its clause; the Chair the Board already has is left out."""
        rows = board_offices.suggestions(reader.offices(BOARD_ELECTS), {"CHAIR"})
        self.assertEqual([(row["code"], row["kind"], row["part"], row["clause"]) for row in rows],
                         [("TREASURER", "board", "14.2", "14")])
        self.assertEqual(rows[0]["words"], "Your constitution names a Treasurer in clause 14.2. Your Board chooses it.")

    def test_an_office_the_members_elect_is_said_plainly_and_cannot_be_ticked(self):
        """Ruling VY3: a clause that says the members elect the Chair is told as that, never as a Board election."""
        row, = board_offices.suggestions(reader.offices(MEMBERS_ELECT), set())
        self.assertEqual(row["kind"], "members")
        self.assertIn("Clause 19(1) says the members elect it.", row["words"])

    def test_the_rule_page_starts_from_what_the_clause_says_of_the_office(self):
        """Direction 130 box 2: the election rule's link carries the office, its clause and the term the clause gives."""
        link = board_offices.rule_link(uuid4(), {"code": "CHAIR", "cited": "14"}, None, reader.offices(BOARD_ELECTS))
        self.assertEqual(parse_qs(urlsplit(link).query), {
            "clause": ["14"], "term_length": ["1"], "term_unit": ["years"], "term_length_from": ["14.3"],
            "office": ["CHAIR"]})

    def test_answers_filled_in_on_the_rule_page_are_kept_on_the_way_to_the_offices_page(self):
        """Owed row C1-1753: the rule page's values and their sources are carried; anything else is dropped."""
        kept = board_offices.carried({"term_length": "2", "term_length_from": "14.3", "office": "CHAIR", "next": "/x"})
        self.assertEqual(kept, {"term_length": "2", "term_length_from": "14.3"})


class TheNextThingTests(TransactionTestCase):
    def test_an_office_with_no_election_rule_says_the_one_thing_to_do_next(self):
        """Direction 130 box 2: a new Chair with no rule says the Board adopts its election rule next, with the way there."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        board_offices.add_office(founder.credential, lo.organism_id, uuid4(), "CHAIR", "14", "1")
        row, = election_rule.offices(lo.organism_id)
        needs = board_offices.step(founder.credential, lo.organism_id, row, [], "/the-rule/")
        self.assertEqual(needs, {"words": board_offices.NEEDS_RULE.format(label="Chair"),
                                 "label": "State the election rule", "url": "/the-rule/"})
