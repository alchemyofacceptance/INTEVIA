"""A rule, a number and a heading are read whole, or INTEVIA asks (direction 252). Every clause here is made up."""
from types import SimpleNamespace

from django.test import SimpleTestCase

from core import corrected_rules, voting_rules
from core.founding import constitution_import as pages
from src.intevia.services import constitution_reader as reader
from tests.test_constitution_reader import england_and_wales, pdf, word

ENGLAND = england_and_wales()
TITLE = "Constitution of Sedge Ferry Benevolent Society"
SIZE, MEETINGS, DECIDES, GENERAL = "Charity trustees", "Meetings of the charity trustees", "Decisions of the charity trustees", "General meetings"
KEYS = ("board_min", "board_max", "quorum", "majority", "casting_vote")
WHO, SECOND = reader.CASTING_UNSURE, reader.SECOND_UNSURE
MORE, ENDS, SOME = reader.MORE_SAID, reader.MAY_GO_ON, reader.SOME_TRUSTEES
RIGHT, ASKED = "right", "asked"

# Each clause: its heading, its words (a new line is a new Word paragraph), whether it is read right or asked about, what
# is offered with "yes", what is asked and why, and the numbers Step 3 then follows. In a rule Step 3 cannot hold, the
# whole of it is offered to be read, and nothing is followed. ALL stands for the clause's own words, whole.
ALL = object()
ASTRA = (
    ("C01", SIZE, "The maximum number of charity trustees is twenty-five.", RIGHT, ["25"], [], {}),
    ("C02", SIZE, "The minimum number of charity trustees is one hundred.", ASKED, [], [("100", "")], {}),
    ("C03", SIZE, "The maximum number of trustees is one-half of the number of members.", ASKED, [], [], {}),
    ("C04", SIZE, "There shall be at least five trustees. For the first year three shall suffice.", ASKED, [], [("5", MORE)], {}),
    ("C05", SIZE, "There shall be no more than three co-opted trustees.", ASKED, [], [("3", SOME)], {}),
    ("C06", MEETINGS, "The quorum is three charity trustees; but if there are more than nine trustees, it is one third of them.", ASKED, [ALL], [], {}),
    ("C07", MEETINGS, "The quorum is one third or three, whichever is the greater.", ASKED, [ALL], [], {}),
    ("C08", MEETINGS, "The quorum is four trustees;\nbut if more than twelve trustees hold office, it is six.", ASKED, [ALL], [], {}),
    ("C09", MEETINGS, "The quorum is three trustees. At a reconvened meeting two shall suffice.", ASKED, [ALL], [], {}),
    ("C10", "Meetings", "The quorum is twelve members at a general meeting; the quorum is four trustees at a Board meeting.", ASKED,
     ["The quorum is twelve members at a general meeting;", "the quorum is four trustees at a Board meeting."], [], {}),
    ("C11", MEETINGS, "The quorum is nine members at a general meeting. The quorum is three trustees at a Board meeting.", ASKED,
     ["The quorum is nine members at a general meeting.", "The quorum is three trustees at a Board meeting."], [], {}),
    ("C12", GENERAL, "The quorum is ten members. Decisions are made by a simple majority of the votes cast.", RIGHT,
     ["The quorum is ten members.", "simple majority of the votes cast"], [], {"MEMBERS": 10}),
    ("C13", DECIDES, "In the event of an equality of votes the Chair shall have a casting vote.", RIGHT, [reader.CHAIR_CASTS], [], {}),
    ("C14", DECIDES, "Neither the Chair nor any other trustee shall have a casting vote.", RIGHT, [reader.NOBODY_CASTS], [], {}),
    ("C15", DECIDES, "The person who chairs the meeting shall have a casting vote but not a second vote.", ASKED,
     [reader.WHO_CHAIRS_CASTS + reader.NOT_A_SECOND], [], {}),
    ("C16", DECIDES, "The Chair shall not, in any circumstances, have a casting vote.", RIGHT, [reader.NOBODY_CASTS], [], {}),
    ("C17", DECIDES, "On an equality of votes the Chair has a second vote.", ASKED, [], [("", SECOND)], {}),
    ("C18", DECIDES, "Only on matters of procedure shall the Chair have a casting vote.", ASKED, [], [("", WHO)], {}),
    ("C19", DECIDES, "Decisions shall be taken by a simple majority; except that the annual budget requires a two-thirds majority.", ASKED, [ALL], [], {}),
    ("C20", MEETINGS, "The quorum is five directors. If the Board has fewer than seven directors, three shall suffice.", ASKED, [ALL], [], {}),
)
OURS = (
    ("D01", SIZE, "The maximum number of trustees is twenty\nfive.", RIGHT, ["25"], [], {}),
    ("D02", SIZE, "The maximum number of trustees is twenty\nFive trustees may ask for a meeting.", ASKED, [], [("20", ENDS)], {}),
    ("D03", SIZE, "The maximum number of trustees is 2\n5.", ASKED, [], [("2", ENDS)], {}),
    ("D04", SIZE, "There shall be at least four trustees.\n(2) Until the first general meeting, two are enough.", ASKED, [], [("4", MORE)], {}),
    ("D05", SIZE, "There shall be no more than nine trustees; a tenth may be added by the members.", ASKED, [], [("9", SOME)], {}),
    ("D06", MEETINGS, "The quorum is twenty\nFive trustees may call a meeting.", ASKED, [], [("The quorum is twenty Five trustees may call a meeting.", ENDS)], {}),
    ("D07", MEETINGS, "The quorum is four trustees.\nHowever, a decision to sell land needs six.", ASKED, [ALL], [], {}),
    ("D08", MEETINGS, "During the first year two trustees are enough. The quorum is four trustees.", ASKED, [ALL], [], {}),
    ("D09", MEETINGS, "The quorum is four trustees.\nThis does not apply to urgent business.", ASKED, [ALL], [], {}),
    ("D10", MEETINGS, "The quorum is four trustees. All the trustees must be present to change the constitution.", ASKED, [ALL], [], {}),
    ("D11", MEETINGS, "Unless there are fewer than six trustees in office; the quorum is four.", ASKED, [ALL], [], {}),
    ("D12", MEETINGS, "The quorum is four trustees. In an emergency the Chair and one other may act.", ASKED, [ALL], [], {}),
    ("D13", MEETINGS, "The quorum is four trustees.\n(2) The trustees must meet at least twice each year.\n(3) Each trustee has one vote.\n(4) Two trustees may call a meeting.",
     RIGHT, ["The quorum is four trustees."], [], {"BOARD": 4}),
    ("D14", GENERAL, "The quorum is ten members.\nBOARD MEETINGS.\nThe quorum is four.", RIGHT, ["The quorum is ten members.", "The quorum is four."], [],
     {"MEMBERS": 10, "BOARD": 4}),
    ("D15", GENERAL, "The members meet yearly.\nMeetings of the Board.\nThe quorum is four.", RIGHT, ["The quorum is four."], [], {"BOARD": 4}),
    ("D16", DECIDES, "Decisions are made by a simple majority of the votes cast. For the budget two thirds is needed.", ASKED, [ALL], [], {}),
    ("D17", DECIDES, "The Chair has a casting vote. This may be used only on matters of procedure.", ASKED, [], [("", WHO)], {}),
    ("D18", DECIDES, "No trustee other than the Chair has a casting vote.", ASKED, [], [("", WHO)], {}),
    ("D19", DECIDES, "If a motion is not carried because the votes are equal, the Chair has a casting vote.", ASKED, [], [("", WHO)], {}),
    ("D20", DECIDES, "The Chair has a casting vote.\nThe Chair shall not have a casting vote on money.", ASKED, [], [("", WHO)], {}),
)


def projected(reading):
    """Read the confirmed facts into the two distinct kinds of vote."""
    said = [SimpleNamespace(pk=at, key=fact.key, label=fact.label, found=fact.value, entered="", confirmed=True, quote=fact.quote,
                            clause=SimpleNamespace(number=fact.clause, heading=reading.clauses[fact.at].heading,
                                                   section=reading.clauses[fact.at].section, left_out_note=""))
            for at, fact in enumerate(reading.facts) if fact.value and fact.at is not None]
    return voting_rules.read(said)


def followed(reading):
    """Each body's Discussion number, unresolved owners, and gaps."""
    answer = projected(reading)
    return ({body: entry["value"]["quorum_value"] for (body, line), entry in answer["found"].items() if line == "take_part"},
            [entry["clause"] for entry in answer["unsure"]], answer["gaps"])


def of(reading, *keys):
    return [(fact.clause, fact.label, fact.value, fact.read_as) for fact in reading.facts if fact.key in keys and (fact.value or fact.read_as)]


class FortyClauses(SimpleTestCase):
    maxDiff = None

    def the_table(self, cases, template_off=()):
        for name, heading, words, reads, offered, asked, follows in cases:
            with self.subTest(name):
                reading = reader.read(word([TITLE, "1 Name", "The name of the charity is Sedge Ferry Benevolent Society.", "2 Objects",
                                            "The object of the charity is relief of poverty.", "3 " + heading, *words.split("\n"), "4 Records",
                                            "The Secretary keeps the minute book."]), None if name in template_off else ENGLAND)
                self.assertEqual(([one.number for one in reading.clauses], reading.clauses[2].words), (["1", "2", "3", "4"], words))
                here = [fact for fact in reading.facts if fact.at == 2 and fact.key in KEYS]
                self.assertEqual([fact.value for fact in here if fact.value], [" ".join(words.split()) if one is ALL else one for one in offered])
                self.assertEqual([(fact.read_as, fact.why) for fact in here if fact.read_as or fact.why], asked)
                numbers, _, gaps = followed(reading)
                meeting = {"D13": 4, "D14": 4, "D15": 4}.get(name)
                discussion = {body: number for body, number in follows.items() if body != "BOARD" or meeting is None}
                self.assertEqual(numbers, discussion)
                if meeting is not None:
                    self.assertEqual(projected(reading)["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], meeting)
                self.assertEqual(bool(gaps), reads == ASKED and any(fact.value and fact.key in ("quorum", "majority") for fact in here))

    def test_astras_twenty(self):
        """Her twenty clauses of direction 224, part 6: none offers a wrong rule, and what INTEVIA cannot hold sets nothing."""
        self.the_table(ASTRA, ("C20",))

    def test_twenty_more(self):
        """Twenty more: numbers over two paragraphs, counts that lean on a rule, titles inside a clause, limits on a casting vote."""
        self.the_table(OURS)


class WholeCastingVote(SimpleTestCase):
    def test_a_denial_and_a_limit_are_read_on_either_side_of_the_verb(self):
        """Finding 9. A comma ended the denial, a limit before the verb was dropped, and a second vote became a casting vote."""
        for words, said in (("The Chair shall never, at any time, have a casting vote.", (reader.NOBODY_CASTS, "")),
                            ("There shall be no casting vote.", (reader.NOBODY_CASTS, "")),
                            ("The chair has no casting vote on them.", (reader.NOBODY_CASTS, "")),
                            ("The Chair may use a casting vote only in the event of a tie.", (reader.CHAIR_CASTS, "")),
                            ("If the votes are equal, whoever is chairing has a casting vote in addition to any other vote.", (reader.WHO_CHAIRS_CASTS, "")),
                            ("The Chair has an additional vote and a second vote.", ("", SECOND)),
                            ("At its first meeting the Chair has a casting vote.", ("", WHO)), ("The Chair's casting vote is abolished.", ("", WHO)),
                            ("A casting vote shall not be used by the Chair.", ("", WHO)), ("The Vice Chair shall not have a casting vote.", ("", WHO)),
                            ("Nobody has a second vote but the Chair has a casting vote.", ("", WHO)), ("The Chair has a casting vote, but never on money.", ("", WHO)),
                            ("The Chair has a casting vote if a majority of the trustees present vote for it.", ("", WHO)),
                            ("The Chair, or in the absence of the Chair the Treasurer, has a casting vote.", ("", WHO))):
            with self.subTest(words):
                self.assertEqual(reader.casting_vote(words), said)


class WholeHeadings(SimpleTestCase):
    def under(self, title, make):
        lines = [TITLE, "1. The name of the charity is Sedge Ferry.", "2. The objects are to relieve poverty.", "Meetings of members",
                 "3. The quorum is thirteen members.", "4. Each member may speak once.", title, "5. The quorum is four.", "6. Each trustee has one vote."]
        return reader.read(make(lines), ENGLAND)

    def test_a_title_with_a_full_stop_ends_the_one_before_it(self):
        """Finding 2. "MEETINGS OF THE BOARD." was the end of clause 4, and the Board's four was given to the members."""
        for make in (word, lambda lines: pdf([lines])):
            for title in ("MEETINGS OF THE BOARD.", "Board meetings."):
                with self.subTest(title):
                    reading = self.under(title, make)
                    self.assertEqual(followed(reading)[:2], ({"MEMBERS": 13}, []))
                    self.assertEqual(projected(reading)["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 4)
                    self.assertEqual((reading.clauses[3].words, reading.clauses[4].heading), ("Each member may speak once.", title[:-1]))
            for title in ("The Council.", "Trustees of the charity.", "GOVERNANCE."):
                with self.subTest(title):
                    reading = self.under(title, make)
                    self.assertIn(title, reading.clauses[3].words)
                    self.assertEqual(followed(reading)[0], {}, "Direction 274: neither is offered, for either may change the other.")
                    self.assertEqual([(one.clause, one.value, one.read_as) for one in reading.facts if one.key == "quorum"],
                                     [("3", "", "The quorum is thirteen members."), ("5", "", "The quorum is four.")])

    def test_a_title_inside_a_clause_says_whose_rule_stands_under_it(self):
        """Finding 2, inside one clause. A title over one numbered paragraph is not taken to stand over the next: that is asked."""
        # In the first case the clause's own heading speaks of the other body alone, so that rule is asked about too (finding 81).
        for heading, words, numbers, asked in (
                (GENERAL, "(1) Board meetings. The quorum is four.\n(2) The quorum is ten.", ["Quorum at Board meetings", "Quorum at a meeting"], ["3", "3"]),
                (MEETINGS, "The trustees meet monthly.\nThe quorum is four.", ["Quorum at Board meetings"], []),
                (MEETINGS, "(1) Annual general meeting.\n(2) The quorum is four.", ["Quorum at a meeting"], ["3"]),
                ("Meetings", "General meetings.\nThe quorum is ten.\nBoard meetings.\nThe quorum is four.",
                 ["Quorum at members' meetings", "Quorum at Board meetings"], [])):
            with self.subTest(words):
                reading = reader.read(word([TITLE, "1 Name", "The name is Sedge Ferry.", "2 Area", "Wick is the area.", "3 " + heading, *words.split("\n"),
                                            "4 Records", "The Secretary keeps them."]), ENGLAND)
                self.assertEqual([label for _, label, _, _ in of(reading, "quorum")], numbers)
                self.assertEqual(followed(reading)[1], asked)

    def test_one_clause_that_starts_again_under_a_part_is_kept(self):
        """Finding 4. Part Two with one clause was swallowed by the last clause of Part One."""
        first = [TITLE, "Part One", "1. Name", "The name shall be Sedge Ferry.", "2. Area", "The charity works in Wick.", "3. Objects",
                 "The object is the relief of poverty."]
        for make in (word, lambda lines: pdf([lines])):
            for part in (["Part Two"], ["PART TWO."], ["Schedule 1", "How the trustees work"]):
                with self.subTest(part):
                    reading = reader.read(make([*first, *part, "1. Meetings of charity trustees", "The quorum is six trustees."]), ENGLAND)
                    self.assertEqual([one.number for one in reading.clauses], ["1", "2", "3", "1"])
                    self.assertIn(reader.STARTS_AGAIN, reading.clauses[3].unsure)
                    self.assertEqual(followed(reading)[0], {})
                    self.assertEqual(projected(reading)["meeting"][("BOARD", "take_part")][0]["value"]["quorum_value"], 6)

    def test_the_next_clause_may_say_more(self):
        """Finding 3, where each paragraph has a number of its own. "In the first year three shall suffice" leans on the clause above."""
        reading = reader.read(word([TITLE, "1. The name of the charity is Sedge Ferry.", "2. The objects are to relieve poverty.", "Meetings of trustees",
                                    "3. The quorum is five trustees.", "4. In the first year three shall suffice.", "5. Each trustee may speak once."]), ENGLAND)
        self.assertEqual([(fact.value, fact.read_as, fact.why) for fact in reading.facts if fact.key == "quorum"],
                         [("", "The quorum is five trustees.", reader.NEXT_CLAUSE)])


class NoLineIsLost(SimpleTestCase):
    REST = ["1. Name", "A member shall supply a name.", "2. Area", "Only residents may join.", "3. General meetings", "The quorum is ten members.",
            "4. Trustee meetings", "The quorum is four trustees."]

    def test_a_filled_in_line_keeps_its_number(self):
        """Finding 5. "Minimum number of trustees ........ 5" lost its 5, alone or under two titles that stand again."""
        line = "Minimum number of trustees ........ 5"
        alone = reader.read(pdf([[TITLE, "1. Name", "The name is Sedge Ferry.", "2. " + line, "3. Objects", "The object is the relief of poverty.",
                                  "4. Rules", "The Board makes rules."]]), ENGLAND)
        self.assertEqual([one.heading for one in alone.clauses], ["Name", line, "Objects", "Rules"])
        titles = reader.read(pdf([[TITLE, "1. Name", "2. Area", "3. " + line, "Rules", *self.REST]]), ENGLAND)
        self.assertIn("3. " + line, titles.before_the_first_clause.split("\n"))
        self.assertIn("INTEVIA left out a contents list of 2 lines.", titles.could_not)

    def test_a_row_of_a_contents_list_is_left_out_only_where_it_stands_again(self):
        """Finding 5. A row for a clause that is not there is the only place its words stand, and it is kept."""
        reading = reader.read(pdf([[TITLE, "1. Name ........ 1", "2. Area ........ 1", "3. General meetings ........ 2", "4. Trustee meetings ........ 2",
                                    "5. Gifts of land ........ 3", "Rules", *self.REST]]), ENGLAND)
        self.assertIn("5. Gifts of land ........ 3", reading.before_the_first_clause.split("\n"))
        self.assertIn("INTEVIA left out a contents list of 4 lines.", reading.could_not)
        self.assertEqual([one.number for one in reading.clauses], ["1", "2", "3", "4"])


class CorrectedAfterBirth(SimpleTestCase):
    def test_a_corrected_rule_is_found_whole_and_read_whole(self):
        """Finding 3 after Birth. The rule kept is one stretch of the document, and a corrected number that may go on is not read."""
        words = "The quorum is four trustees. The trustees meet monthly. In the first year two shall suffice."
        rule = reader.quorum_rules(words, MEETINGS)[0]["BOARD"]
        self.assertEqual(rule, words)
        fact = SimpleNamespace(pk=1, key="quorum", label="", found=rule, entered="", confirmed=True, quote=rule, clause=SimpleNamespace(number="3", heading=MEETINGS))
        now, touched = corrected_rules._corrected_fact(fact, [{"entered": words, "right": words.replace("four", "five")}])
        self.assertEqual((now.found, touched), (words.replace("four", "five"), True))
        self.assertEqual(corrected_rules._corrected_fact(fact, [{"entered": words, "right": "The quorum is twenty\nFive trustees may call a meeting."}]), (None, True))


class CountsAndNumbers(SimpleTestCase):
    def test_a_number_that_may_be_a_count_is_never_made_the_clauses_own(self):
        """Finding 7. "4 Board members shall constitute a quorum" became clause 4, and its sentence lost the 4."""
        for sentence in ("4 Board members shall constitute a quorum.", "4 Voting Members are required for a quorum.", "4 Independent People must attend."):
            with self.subTest(sentence):
                piece = pages._pieces(SimpleNamespace(number="3", heading=MEETINGS, words="The trustees meet monthly. " + sentence), [1])[1]
                self.assertEqual((piece["number"], piece["words"]), ("", sentence))

    def test_a_count_on_a_line_of_its_own_starts_no_clause(self):
        """Finding 7, as the file is read. The line went to a clause 4 of its own, before the true clause 4."""
        reading = reader.read(word([TITLE, "1 Name", "The name is Sedge Ferry.", "2 Area", "Wick is the area.", "3 " + MEETINGS, "They meet monthly.",
                                    "4 Board members form a quorum", "4 Records", "The Secretary keeps them.", "5 Money", "The Treasurer keeps it."]), ENGLAND)
        self.assertEqual([(one.number, one.heading) for one in reading.clauses][2:], [("3", MEETINGS), ("4", "Records"), ("5", "Money")])
        self.assertEqual(of(reading, "quorum"), [("3", "Quorum at Board meetings", "4 Board members form a quorum", "")])
