"""What a constitution's clauses say of the Board's offices: which, where, chosen by whom, for how long."""

from types import SimpleNamespace
from unittest import TestCase

from src.intevia.services import constitution_reader as reader

ENGLAND_AND_WALES = {"words": {"trustee": ["charity trustees", "trustees"]}, "clauses": [
    {"key": "general_meetings", "headings": ["General meetings of members"], "tells": ["quorum"]},
    {"key": "trustees_meetings", "headings": ["Meetings and proceedings of charity trustees"],
     "tells": ["quorum", "officers"]}]}


def clause(number, heading, words, kind=""):
    return SimpleNamespace(number=number, heading=heading, kind=kind, page=None, words=words)


class OfficesFromTheClauses(TestCase):
    def test_the_board_elects_four_offices_named_in_one_part_for_a_year(self):
        """Four offices the trustees elect are found with their printed part, the Board as chooser and a year's term."""
        found = reader.offices([clause("14", "Officers", (
            "14.1 The Board has officers.\n"
            "14.2 The trustees shall elect from among their number a Chair, a Vice-Chair, a Treasurer and a Secretary.\n"
            "14.3 The officers hold office for a term of one year."))], ENGLAND_AND_WALES).found
        self.assertEqual([office.code for office in found], ["CHAIR", "VICE_CHAIR", "TREASURER", "SECRETARY"])
        self.assertEqual({(office.part, office.chosen_by, office.term_months, office.term_from) for office in found},
                         {("14.2", "BOARD", 12, "14.3")})
        self.assertEqual(found[0].unsure, [])

    def test_the_trustees_chair_is_found_and_the_chair_of_a_members_meeting_is_not_an_office(self):
        """The usual England and Wales wording gives one Chair, chosen by the trustees, from the trustees' own clause."""
        read = reader.offices([
            clause("11", "General meetings of members",
                   "(4) The members who are present at a general meeting shall elect a chair to preside at the meeting.",
                   "general_meetings"),
            clause("19", "Meetings and proceedings of charity trustees",
                   "(2) The charity trustees may appoint one of their number to chair their meetings.", "trustees_meetings"),
            clause("24", "Minutes", "The minutes are signed by the secretary.")], ENGLAND_AND_WALES)
        self.assertEqual([(office.code, office.part, office.chosen_by) for office in read.found], [("CHAIR", "19(2)", "BOARD")])
        self.assertEqual(read.mentioned, [("Secretary", "24")])

    def test_officers_elected_by_the_members_are_said_to_be_the_members_choice(self):
        """A list of officers elected in general meeting is the members' election, with the clause that says so."""
        found = reader.offices([
            clause("18", "Officers and trustees",
                   "(2) The charity shall have the following officers:\n(a) A chair,\n(b) A secretary,\n(c) A treasurer."),
            clause("19", "Appointment of trustees",
                   "(1) The charity in general meeting shall elect the officers and the other trustees.\n"
                   "(2) Each officer holds office until the next annual general meeting.")], ENGLAND_AND_WALES).found
        self.assertEqual({(office.part, office.chosen_by, office.chosen_from) for office in found},
                         {("18(2)", "MEMBERS", "19(1)")})
        self.assertEqual({office.term_months for office in found}, {None})
        self.assertIn("ends the term at a meeting", found[0].unsure[0])

    def test_an_office_with_no_chooser_in_the_words_is_left_to_be_asked(self):
        """Where no clause says who chooses an office, the chooser stays empty and the reason is given."""
        found = reader.offices([clause("9", "The committee", "There shall be a Chair and a Treasurer.")]).found
        self.assertEqual([(office.code, office.chosen_by) for office in found], [("CHAIR", ""), ("TREASURER", "")])
        self.assertEqual(found[0].unsure, ["INTEVIA found no words that say who chooses the Chair."])

    def test_a_constitution_that_names_no_office_gives_none(self):
        """Clauses about trustees alone yield no office."""
        read = reader.offices([clause("3", "Charity trustees", "There must be at least three charity trustees.")])
        self.assertEqual((read.found, read.mentioned), ([], []))
