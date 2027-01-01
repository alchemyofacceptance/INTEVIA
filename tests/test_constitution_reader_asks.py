"""Where INTEVIA is not sure of a rule, it asks. It never offers a wrong number with "yes" (direction 237)."""
from types import SimpleNamespace

from django.test import SimpleTestCase

from core import voting_rules
from src.intevia.services import constitution_reader as reader
from tests.test_constitution_reader import england_and_wales, pdf

ENGLAND = england_and_wales()
SIZE = "Charity trustees"
MEETINGS = "Meetings of the charity trustees"


def read(*lines, template=ENGLAND):
    return reader.read(pdf([["Constitution of the Moss Trust", *lines]]), template)


def clause(heading, *words):
    """A made-up constitution whose clause 3 has these words."""
    return read("1 Name", "The name of the charity is Moss Trust.", "2 Objects", "The object is to protect moss.",
                "3 " + heading, *words, "4 Rules", "The trustees may make rules.")


def facts(reading, *keys):
    return [(fact.label, fact.value, fact.read_as) for fact in reading.facts if fact.key in keys and (fact.value or fact.read_as or fact.why)]


def projected(reading):
    """Read the confirmed facts into the two distinct kinds of vote."""
    said = [SimpleNamespace(pk=at, key=fact.key, label=fact.label, found=fact.value, entered="", confirmed=True, quote=fact.quote,
                            clause=SimpleNamespace(number=fact.clause, heading=reading.clauses[fact.at].heading,
                                                   section=reading.clauses[fact.at].section, left_out_note=""))
            for at, fact in enumerate(reading.facts) if fact.value and fact.at is not None]
    return voting_rules.read(said)


def followed(reading):
    """What Step 3 follows for Discussion and what it cannot hold."""
    answer = projected(reading)
    return ({key: entry["value"].get("quorum_value") for key, entry in answer["found"].items() if key[1] == "take_part"},
            [(gap["body"], gap["line"]) for gap in answer["gaps"]], [entry["fact"] is not None for entry in answer["unsure"]])


class WholeNumberTests(SimpleTestCase):
    def test_a_number_in_words_is_read_whole_or_not_offered(self):
        """S1. "Twenty-five" was read as 20 and "one hundred" as 1, and each was offered with yes."""
        for words, value, read_as in (("twenty-five", "25", ""), ("twenty five", "25", ""), ("thirty-one", "31", ""), ("nineteen", "19", ""),
                                      ("one hundred and five", "", "105"), ("three or more", "", "3")):
            with self.subTest(words):
                self.assertEqual(facts(clause(SIZE, f"The maximum number of charity trustees is {words}."), "board_max"),
                                 [("Largest Board", value, read_as)])
        for words in ("one-half of the number of members", "a dozen", "two dozen", "2,500", "three or four", "two thousand and five"):
            with self.subTest(words):
                self.assertEqual(facts(clause(SIZE, f"The maximum number of charity trustees is {words}."), "board_max"), [])
        self.assertEqual([reader._count(words) for words in ("twenty-one", "ninety nine", "a hundred", "two hundred and twelve", "twelve", "40", "some")],
                         ["21", "99", "100", "212", "12", "40", "some"])

    def test_no_decision_unless_so_many_take_part_is_a_quorum(self):
        """The rule written the other way round gives the Board's quorum; one matter, a majority or a bare "quorum" gives none."""
        said = "No decision can be made by the charity trustees unless at least three trustees take part in it."
        self.assertEqual([row[1] for row in facts(clause(MEETINGS, said), "quorum")], [said])
        self.assertEqual(followed(clause("Decisions", said))[0], {("BOARD", "take_part"): 3})
        for other in ("No decision to sell land can be made unless at least five trustees take part in it.",
                      "No decision can be made unless a majority of the trustees agree to it.",
                      "No decision can be made at a meeting unless a quorum takes part in it."):
            with self.subTest(other):
                self.assertEqual([row for row in facts(clause(MEETINGS, other), "quorum") if row[1]], [])

    def test_step_three_reads_the_same_whole_number(self):
        """S1. A quorum of twenty-five members is counted as 25."""
        self.assertEqual(voting_rules._quorum("The quorum is twenty-five members.")[0]["quorum_value"], 25)
        self.assertEqual(voting_rules._quorum("The quorum is twenty-five (20) members.")[0], None)

    def test_a_number_that_comes_after_its_noun_is_read(self):
        """"The number of trustees shall not be less than four" was passed over, beside another number that was offered."""
        for words, both in (("The number of trustees shall not be less than three nor more than twelve.", [("Smallest Board", "3", ""), ("Largest Board", "12", "")]),
                            ("The number of co-opted trustees must not exceed two.", [("Largest Board", "", "2")]),
                            ("There must be at least three trustees. The number of trustees must not be less than four.",
                             [("Smallest Board", "", "3"), ("Smallest Board", "", "4")])):
            with self.subTest(words):
                self.assertEqual(facts(clause(SIZE, words), "board_min", "board_max"), both)

    def test_a_number_for_some_trustees_is_never_the_boards(self):
        """Owed 1. The co-opted trustees, a committee, and a rule on a condition are not the size of the Board."""
        for words in ("No more than two co-opted trustees may serve at one time.", "No more than three trustees may be people who are not members.",
                      "Out of the charity trustees, no more than three charity trustees may be paid.", "The maximum number of co-opted trustees is two.",
                      "There shall be not more than six trustees elected by the members.", "There must be not more than nine ordinary trustees.", "There must be no more than four trustees if the trust has no land."):
            with self.subTest(words):
                found = [fact for fact in clause(SIZE, words).facts if fact.key == "board_max"]
                self.assertEqual([(fact.value, fact.why) for fact in found], [("", reader.SOME_TRUSTEES)])
        both = clause(SIZE, "Each committee must have at least two trustees among its members.",
                      "(2) The trustees number not less than five nor more than nine trustees.")
        self.assertEqual(facts(both, "board_min", "board_max"), [("Smallest Board", "5", ""), ("Largest Board", "9", "")])

    def test_two_numbers_for_one_thing_are_both_asked(self):
        """Neither of two different numbers for the largest Board is offered."""
        found = clause(SIZE, "(1) There must be not less than three nor more than nine trustees.", "(2) The maximum number of trustees is twelve.")
        self.assertEqual([(fact.value, fact.read_as, fact.why) for fact in found.facts if fact.key == "board_max"],
                         [("", "9", reader.TWO_NUMBERS), ("", "12", reader.TWO_NUMBERS)])


class WholeRuleTests(SimpleTestCase):
    def test_a_quorum_is_shown_past_its_semicolon_and_not_followed_in_part(self):
        """S3. "Three; but if there are more than nine trustees, one third" was followed as three for every size of Board."""
        for lines in (["The quorum is three charity trustees; but if there are more than nine trustees, it is one third of them."],
                      ["(1) The quorum is three charity trustees. If there are more than nine trustees, it is one third of them."],
                      ["(1) The quorum is two charity trustees. Where there are more than six trustees the quorum is four charity trustees."],
                      ["(1) The quorum is:", "(a) three trustees, if there are fewer than ten trustees; or", "(b) five trustees."],
                      ["The quorum is three trustees, unless there are fewer than five trustees in office."]):
            with self.subTest(lines[0]):
                reading = clause(MEETINGS, *lines)
                self.assertEqual(facts(reading, "quorum"), [("Quorum at Board meetings", " ".join(lines), "")])
                found, gaps, _ = followed(reading)
                self.assertEqual((found, gaps), ({}, [("BOARD", "take_part")]))

    def test_what_a_semicolon_only_parts_stays_apart(self):
        """A quorum, a majority and a casting vote in one sentence are three rules, and each is still read."""
        reading = clause(MEETINGS, "The quorum is three trustees; questions are decided by a majority of the votes cast; if the votes are equal, "
                                   "the person who chairs has a second or casting vote.")
        self.assertEqual(facts(reading, "quorum", "majority", "casting_vote"), [
            ("Quorum at Board meetings", "The quorum is three trustees;", ""), ("How the Board decides", "a majority of the votes cast", ""),
            ("If the votes are equal at a Board meeting", "whoever chairs the meeting has a casting vote", "")])
        self.assertEqual(followed(reading)[0], {})
        self.assertEqual(projected(reading)["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 3)
        self.assertEqual(projected(reading)["meeting"][("BOARD", "carried")][0]["value"]["threshold"], "MAJORITY")

    def test_a_committees_quorum_is_not_the_boards(self):
        """Owed 2. The Board's own quorum is offered, and the committee's is not."""
        for first in ("(1) The quorum for a finance committee meeting is two trustees.",
                      "(1) A committee of the trustees may meet when it wishes. Its quorum is two trustees."):
            with self.subTest(first):
                reading = clause(MEETINGS, first, "(2) The quorum is five trustees.")
                self.assertEqual([(label, value or read_as) for label, value, read_as in facts(reading, "quorum")],
                                 [("Quorum at Board meetings", "(2) The quorum is five trustees.")])
                self.assertEqual(bool(facts(reading, "quorum")[0][1]), "Its" not in first, "Direction 274: whose quorum \"Its\" is, INTEVIA does not know.")
                self.assertIn(reader.COMMITTEE_QUORUM, reading.clauses[2].unsure)

    def test_a_majority_for_one_matter_is_not_how_the_board_decides(self):
        """Owed 3. Selling land and choosing the Chair have their own majorities. INTEVIA says so, and follows none of them."""
        for words in ("A decision to sell land must be agreed by a two-thirds majority of the trustees.",
                      "The Chair is elected by a two-thirds majority of the trustees.",
                      "The chair may adjourn a meeting if a majority of the trustees present agree."):
            with self.subTest(words):
                reading = clause(MEETINGS, words)
                self.assertEqual([label for label, _, _ in facts(reading, "majority")], ["How the Board decides one matter"])
                self.assertEqual(followed(reading)[1], [("BOARD", "carried")])
        self.assertEqual(facts(clause(MEETINGS, "A decision is not carried by a simple majority of the votes cast."), "majority"), [])
        self.assertEqual([label for label, _, _ in facts(clause(MEETINGS, "The trustees carry out any decision taken by a three-quarters majority of "
                                                                "the members."), "majority")], ["How a meeting decides"])

    def test_a_casting_vote_is_told_apart(self):
        """Owed 4. The Chair, whoever chairs, nobody, and "a casting vote but not a second vote"."""
        for words, value in (("The Chair has a casting vote.", reader.CHAIR_CASTS), ("The Chair has a second or casting vote.", reader.CHAIR_CASTS),
                             ("The person who chairs the meeting has a casting vote.", reader.WHO_CHAIRS_CASTS),
                             ("The person who chairs shall have a casting vote, but not a second vote.", reader.WHO_CHAIRS_CASTS + reader.NOT_A_SECOND),
                             ("The Chair does not have a second vote, but has a casting vote.", reader.CHAIR_CASTS + reader.NOT_A_SECOND),
                             ("The Chair shall not have a second or casting vote.", reader.NOBODY_CASTS), ("Nobody has a casting vote.", reader.NOBODY_CASTS),
                             ("The Vice Chair has a casting vote.", ""), ("There is a casting vote.", ""),
                             ("The Chair has a casting vote only on money.", ""), ("The Chair shall not have a casting vote unless the trustees agree.", "")):
            with self.subTest(words):
                self.assertEqual(reader.casting_vote(words), (value, "" if value else reader.CASTING_UNSURE))
        self.assertIsNone(reader.casting_vote("The Chair has no second vote."))


class WhichClauseTests(SimpleTestCase):
    def under(self, *above, last="The chair opens each meeting of the members.", quorum="The quorum is 4 charity trustees, present in person."):
        fill = "The board must keep a full record of this matter and decide who looks after it."
        return read("1. The trust is called the Moss Trust.", "2. The trust protects moss in every glen.", "3. " + fill, "Meetings of members",
                    "4. The board must call a meeting of the members each year.", "5. The quorum is 20 members, present in person.", "6. " + last,
                    *above, "7. " + quorum, "8. Decisions are made by majority vote.", "9. " + fill, "10. " + fill, template=None)

    def test_a_small_heading_ends_the_one_before_it(self):
        """S2. With a colon, long, or after a line with no stop, "Board meetings" still ends "Meetings of members"."""
        for above, more in ((["Board meetings"], {}), (["Board meetings:"], {}),
                            (["Decisions at the meetings of the board of charity trustees of the trust"], {}),
                            (["Board meetings"], {"last": "The people who may speak are (a) members, and (b) guests"})):
            with self.subTest(above[0], **more):
                reading = self.under(*above, **more)
                found, _, _ = followed(reading)
                self.assertEqual(found, {("MEMBERS", "take_part"): 20})
                self.assertEqual(projected(reading)["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 4)

    def test_where_the_body_is_not_certain_step_three_asks(self):
        """S2. A line that may be a heading, or a heading over a rule for the other body, lends nothing to the members."""
        for above, quorum in ((["board meetings of every kind"], "The quorum is 4."), (["Board meetings", "They are held in the hall."], "The quorum is 4."),
                              ([], "The quorum is 4 charity trustees, present in person.")):
            with self.subTest(above):
                reading = self.under(*above, quorum=quorum)
                self.assertEqual([fact.label for fact in reading.facts if fact.key == "quorum" and fact.clause == "7"], ["Quorum at a meeting"])
                self.assertTrue(followed(reading)[2])

    def test_a_part_that_starts_its_numbers_again_loses_no_clause(self):
        """S4. Clauses 1 to 3 of Part Two were swallowed by clause 3 of Part One."""
        words = ["The trustees manage the affairs of the charity.", "They keep a record of it."]
        second = [line for at, heading in enumerate(("Members", "General meetings", "Trustees' meetings", "Money", "Closing"), 1) for line in (
            f"{at} {heading}", *({"General meetings": ["The quorum is ten members."], "Trustees' meetings": ["The quorum is four trustees."]}.get(heading, [])), *words)]
        for title in ("Part B - How it works", "PART TWO: RULES FOR MEETINGS", "Rules"):
            with self.subTest(title):
                reading = read("1 Name", *words, "2 Objects", *words, "3 Trustees", *words, title, *second)
                self.assertEqual([one.number for one in reading.clauses], ["1", "2", "3", "1", "2", "3", "4", "5"])
                self.assertIn(reader.STARTS_AGAIN, reading.clauses[3].unsure)
                self.assertEqual(facts(reading, "quorum"), [("Quorum at members' meetings", "The quorum is ten members.", ""),
                                                            ("Quorum at Board meetings", "The quorum is four trustees.", "")])

    def test_a_list_inside_a_clause_is_still_a_list(self):
        """S4, the other way round. Officers numbered 1 to 3 inside clause 2 are no clauses, and what may be one is said."""
        reading = read("1 Name", "The trust is the Moss Trust.", "2 Officers", "The officers are:", "1 Chair", "2 Treasurer", "3 Secretary",
                       "3 Money", "The trustees keep it safe.", "4 Rules", "Rules may be made.")
        self.assertEqual([one.number for one in reading.clauses], ["1", "2", "3", "4"])

    def test_a_clause_is_left_out_only_where_it_stands_again(self):
        """S5. Three short clauses above "Rules" were left out as a contents list. A true contents list still is."""
        rest = ["Rules", "1. Members", "Anyone may join.", "2. General meetings", "The quorum is ten members.", "3. Trustees' meetings",
                "The quorum is four trustees.", "4. Money", "The trustees keep it safe."]
        reading = read("1. Name: the Moss Trust", "2. Area: Glen Moss", "3. Trustees: at least five trustees", *rest)
        self.assertEqual([one.heading for one in reading.clauses[:3]], ["Name: the Moss Trust", "Area: Glen Moss", "Trustees: at least five trustees"])
        self.assertFalse([line for line in reading.could_not if "contents" in line])
        listed = read("1. Members", "2. General meetings", "3. Trustees' meetings", "4. Money", *rest)
        self.assertEqual([one.number for one in listed.clauses], ["1", "2", "3", "4"])
        self.assertIn("INTEVIA left out a contents list of 4 lines.", listed.could_not)

    def test_lines_to_sign_on_are_no_contents_list(self):
        """Owed 5. A row of dots to sign on does not make the last clause a contents list, and its rules are read."""
        reading = read("1. Name", "The trust is the Moss Trust.", "2. Rules", "Rules may be made.", "3. Trustees' meetings",
                       "The quorum is four trustees.", "Signed ....................", "Signed ....................", "Date .....................")
        self.assertEqual((reading.clauses[2].doubted, facts(reading, "quorum")), ("", [("Quorum at Board meetings", "The quorum is four trustees.", "")]))

    def test_a_letter_the_file_cannot_give_is_shown_and_said(self):
        """Owed 10. A NUL in a PDF's words gave an error page on upload. It is shown as a sign, and the clause says so."""
        reading = clause(MEETINGS, "The quorum\x00 is four trustees.")
        self.assertIn("quorum\ufffd is", reading.clauses[2].words)
        self.assertTrue([note for note in reading.clauses[2].unsure if "could not read a letter" in note])
        self.assertNotIn("\x00", str(reading))

    def test_a_clause_heading_at_the_top_of_two_pages_is_not_a_page_header(self):
        """"1 Name" opens the constitution and, on page 2, its schedule. Both were taken out as a header."""
        reading = reader.read(pdf([
            ["1 Name", "The charity is called the Moss Trust.", "2 Objects", "The object is to protect moss.", "3 Money", "The treasurer keeps the accounts."],
            ["1 Name", "The library is called the Moss Library.", "2 Books", "Any member may borrow a book.", "3 Rules", "The librarian may make rules."]]), ENGLAND)
        self.assertEqual([one.number for one in reading.clauses], ["1", "2", "3", "1", "2", "3"])
