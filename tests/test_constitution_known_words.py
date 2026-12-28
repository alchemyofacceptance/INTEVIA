"""INTEVIA offers "yes" only where it knows what every other sentence is about (direction 274). Every constitution here is made up."""
import threading
import time
from unittest import mock

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import models
from core.founding import constitution_import as pages
from src.intevia.services import constitution_reader as reader
from tests import test_constitution_pages as shared
from tests import test_constitution_read_again as again
from tests.test_constitution_answers_hold import MEETINGS, SIZE, file
from tests.test_constitution_reader import england_and_wales, pdf, word
from tests.test_constitution_reader_asks import followed
from tests.test_constitution_words_not_read import W

OPENING = ["Constitution of Sedge Ferry Society", "1 Name", "The name of the charity is Sedge Ferry Society.", "2 Objects",
           "The object of the charity is relief of poverty."]
DECISIONS, GENERAL = "Decisions of the charity trustees", "General meetings"
KEYS = {"quorum", "majority", "casting_vote", "board_min", "board_max"}


def read(heading, words, *after, make=word):
    """A constitution whose clause 3 has this heading and these words, with more clauses after it."""
    lines, number = [*OPENING, "3 " + heading, *words.split("\n")], 4
    for title, said in after:
        lines += [f"{number} {title}", *said.split("\n")]
        number += 1
    return reader.read(make([*lines, f"{number} Records", "The Secretary keeps the minute book."]), england_and_wales())


def of(reading, *keys):
    return [one for one in reading.facts if one.key in (keys or KEYS) and one.at is not None]


class WhatYesRestsOnTests(SimpleTestCase):
    def assert_asked(self, reading, key, shown):
        found = [one for one in of(reading, key) if one.clause == "3"]
        self.assertTrue(found, "The rule was read.")
        for one in found:
            self.assertEqual(one.value, "", "Nothing is offered with yes.")
            self.assertTrue(one.read_as, "What was read is still shown.")
            self.assertIn(shown, one.why)

    def test_a_sentence_beside_the_rule_that_is_not_known_takes_yes_away(self):
        """Finding 1. Each of these changes the rule in words that no list of limits held."""
        quorum, majority = "The quorum is three trustees.", "Decisions are made by a simple majority of votes cast."
        for heading, key, first, limit in (
                (DECISIONS, "majority", majority, "On money the trustees must all agree."),
                (DECISIONS, "majority", majority, "Nothing about the boathouse is settled until everybody is content."),
                (MEETINGS, "quorum", quorum, "The Chair must be one of them."),
                (MEETINGS, "quorum", quorum, "Members of staff are left out of the count."),
                (SIZE, "board_max", "There must be at most nine trustees.", "A seat is kept for the vicar.")):
            with self.subTest(limit):
                self.assert_asked(read(heading, first + "\n" + limit), key, limit.rstrip("."))

    def test_a_sentence_that_leans_on_the_rule_is_offered_with_it_and_followed_for_nothing(self):
        """Finding 1. Where the sentence stands in what is offered, "yes" is to all of it, and Step 3 does not follow the first number."""
        for limit in ("Changed to six at the meeting of 4 May 2024.", "From 2027 five are needed.", "Two of them shall be women."):
            with self.subTest(limit):
                reading = read(MEETINGS, "The quorum is three trustees.\n" + limit)
                self.assertEqual([one.value for one in of(reading, "quorum")], ["The quorum is three trustees. " + limit])
                self.assertEqual(followed(reading)[0], {})

    def test_the_ordinary_sentences_beside_a_rule_leave_yes(self):
        """The other side of the same rule: what INTEVIA knows to its last word asks nothing."""
        for heading, key, words in (
                (MEETINGS, "quorum", "The trustees must hold at least four meetings each year.\nThe quorum is three trustees."),
                (MEETINGS, "quorum", "The quorum is three trustees.\nThe trustees must elect one of their number to chair their meetings."),
                (GENERAL, "quorum", "There must be an annual general meeting, not more than 15 months after the last.\nThe quorum is ten members."),
                (GENERAL, "quorum", "At least 14 clear days’ notice of a general meeting must be given.\nThe quorum is ten members.\nEach member has one vote."),
                (SIZE, "board_max", "There must be at most nine trustees.\nOne third of the trustees must retire at each annual general meeting."),
                (DECISIONS, "majority", "Decisions are made by a simple majority of votes cast.\nMinutes must be kept of all meetings.")):
            with self.subTest(words):
                self.assertEqual([one.why for one in of(read(heading, words), key) if not one.value], [])

    def test_another_clause_on_the_same_matter_takes_yes_away(self):
        """Finding 2. The other clause is shown by its number and its words, wherever it stands."""
        quorum, size = (MEETINGS, "quorum", "The quorum is three trustees."), (SIZE, "board_max", "There must be at most nine trustees.")
        majority = DECISIONS, "majority", "Decisions are made by a simple majority of votes cast."
        for (heading, key, words), title, other in (
                (quorum, "Special business", "The quorum is six trustees."), (quorum, "Land", "To sell land the quorum is five trustees."),
                (quorum, "Money", "No payment above £500 is decided unless five trustees are present."),
                (size, "Number of trustees", "There must be at most twelve trustees."),
                (size, "Partners", "The parish council may appoint two additional trustees."),
                (size, "The vicar", "The vicar is a trustee ex officio."),
                (majority, "Large sums", "The trustees decide on more than £1,000 by a two-thirds majority."),
                (majority, "Schedule of changes", "In clause 3 for a simple majority read two thirds.")):
            with self.subTest(other):
                self.assert_asked(read(heading, words, (title, other)), key, f"Clause 4 seems to say more about this: “{other}”")

    def test_a_clause_on_another_matter_or_another_body_leaves_yes(self):
        """The members' ten and the trustees' three are two rules. Closing the charity has a majority of its own everywhere."""
        reading = read(MEETINGS, "The quorum is three trustees.", (GENERAL, "The quorum is ten members."))
        self.assertEqual([one.value for one in of(reading, "quorum")], ["The quorum is three trustees.", "The quorum is ten members."])
        reading = read(DECISIONS, "Decisions are made by a simple majority of votes cast.",
                       ("Closing the charity", "The charity may be closed by a two-thirds majority of the members at a general meeting."))
        self.assertEqual(of(reading, "majority")[0].value, "simple majority of votes cast")


class FiguresTests(SimpleTestCase):
    def raised(self, first, after, held='<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:t>2</w:t></w:r>'):
        from tests.test_constitution_words_not_read import larch_hill, run
        return reader.read(larch_hill(f"<w:p>{run('2 Charity trustees')}</w:p>", f"<w:p>{run(first)}{held}{run(after)}</w:p>",
                                      f"<w:p>{run('3 Records')}</w:p>", f"<w:p>{run('The Secretary keeps the minute book.')}</w:p>"), england_and_wales())

    def test_a_raised_figure_in_word_is_no_digit_of_the_number(self):
        """Finding 3. "at most 3" with a raised 2 was offered as 32."""
        self.assertTrue(W)
        reading = self.raised("There must be at most 3", " trustees.")
        fact, = of(reading, "board_max")
        self.assertEqual((fact.value, fact.read_as), ("", "3"))
        self.assertIn(reader.NOTE_MARK, fact.why)
        self.assertNotIn("32", reading.clauses[1].words)

    def test_a_number_that_no_board_has_is_asked_in_a_pdf(self):
        """Finding 3. A PDF does not say which figure is raised. A Board of 91 is asked about; one of nine is offered."""
        for number, offered in (("91", False), ("32", False), ("9", True), ("12", True)):
            with self.subTest(number):
                fact, = of(read(SIZE, f"There must be at most {number} trustees.", make=lambda lines: pdf([lines])), "board_max")
                self.assertEqual((fact.value, fact.read_as), (number, "") if offered else ("", number))
        fact, = of(read(MEETINGS, "The quorum is 32 trustees.", make=lambda lines: pdf([lines])), "quorum")
        self.assertEqual(fact.value, "")
        self.assertIn(reader.A_NOTES_MARK, fact.why)


class LimitsTests(SimpleTestCase):
    def ask(self, seconds=reader.AGAIN_SECONDS):
        clause = reader.Clause("3", MEETINGS, None, "The quorum is three trustees.")
        with mock.patch.object(reader, "AGAIN_SECONDS", seconds):
            return reader.read_again_apart("Constitution", "", [clause], england_and_wales())

    def test_words_are_read_apart_as_they_are_read_here(self):
        """Finding 4. The same answer as before, from a process of its own."""
        clause = reader.Clause("3", MEETINGS, None, "The quorum is three trustees.")
        self.assertEqual(self.ask(), reader.read_again("Constitution", "", [clause], england_and_wales()))

    def test_words_too_slow_to_read_are_stopped(self):
        with self.assertRaises(reader.Refused) as refused:
            self.ask(seconds=0.001)
        self.assertEqual(refused.exception.code, "SLOW_WORDS")

    def test_a_site_that_reads_already_does_not_wait_long(self):
        """Two readings go on at once and a third waits. A fourth is answered at once, so one of the site's four threads is free."""
        said = []

        def third():
            try:
                self.ask()
            except reader.Refused as refused:
                said.append(refused.code)
        with mock.patch.object(reader, "_READING", threading.BoundedSemaphore(1)), mock.patch.object(reader, "WAIT_SECONDS", 1):
            reader._READING.acquire()
            waits = threading.Thread(target=third)
            waits.start()
            time.sleep(0.2)
            began = time.monotonic()
            with self.assertRaises(reader.Refused) as refused:
                self.ask()
            self.assertLess(time.monotonic() - began, 0.5)
            waits.join()
        self.assertEqual((refused.exception.code, said), ("BUSY", ["BUSY"]))


@override_settings(ALLOWED_HOSTS=["testserver"])
class SavedWordsTests(TransactionTestCase):
    def quorum(self, number="3"):
        return [(fact.found, fact.entered, fact.confirmed) for fact in self.clause(number).facts.filter(key="quorum")]

    def add(self, heading, words):
        page = self.at("founding-constitution-add")
        return self.client.post(page, {"number": "5", "heading": heading, "words": words, "after": "4", "shown": self.client.get(page).context["shown"]})

    def test_a_typed_answer_is_asked_again_when_another_clause_speaks(self):
        """Finding 2. Three was typed for clause 3. A clause that is added says six, and three is asked again."""
        self.send(file(MEETINGS, "Business requires three trustees in attendance."))
        fact = self.clause("3").facts.get(key="quorum")
        self.save(self.clause("3"), **{f"entered-{fact.pk}": "The quorum is three trustees.", f"fact-{fact.pk}": ""})
        self.assertTrue(self.clause("3").checked)
        self.assertEqual(self.add("Special business", "The quorum is six trustees.").status_code, 302)
        self.assertFalse(self.clause("3").checked)
        self.assertIsNone(self.quorum()[0][2])
        page = self.client.get(self.at("founding-constitution-clause", self.clause("3").position))
        self.assertContains(page, "The quorum is six trustees.")

    def test_words_too_long_or_too_slow_are_kept_on_the_page_and_nothing_is_saved(self):
        """Finding 4. The page answers with a sentence, what was typed is still there, and the copy stands as it did."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        clause, typed = self.clause("3"), "The quorum is five trustees. Kept as typed."
        with mock.patch.object(reader, "AGAIN_SECONDS", 0.001):
            answer = self.save(clause, words=typed)
        self.assertContains(answer, "Kept as typed.", status_code=400)
        self.assertContains(answer, reader.REFUSALS["SLOW_WORDS"], status_code=400, html=False)
        self.assertEqual(self.clause("3").words, "The quorum is three trustees.")
        with mock.patch.object(reader, "MOST_WORDS", 20):
            answer = self.save(clause, words=typed)
            self.assertContains(answer, "Kept as typed.", status_code=400)
            added = self.add("Rules", typed)
        self.assertContains(added, "Kept as typed.", status_code=400)
        self.assertEqual((self.clause("3").words, models.ConstitutionClause.objects.filter(reading__living_organism=self.lo).count()), ("The quorum is three trustees.", 4))

    def test_a_copy_that_could_not_be_compared_is_shown_and_not_approved(self):
        """A copy from an earlier reader is compared when it is opened. Where that takes too long, it is said, and approval waits."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        self.check_all()
        models.ConstitutionImport.objects.filter(living_organism=self.lo).update(read_by="earlier")
        with mock.patch.object(reader, "AGAIN_SECONDS", 0.001):
            self.assertContains(self.client.get(self.at("founding-constitution-list")), "cannot be approved yet")
            self.assertContains(self.approve(), "cannot be approved yet", status_code=400)
        self.assertIsNone(pages.approved(self.lo))
        self.approve()
        self.assertIsNotNone(pages.approved(self.lo))


for _name in ("setUp", "at", "send", "clause", "save"):
    setattr(SavedWordsTests, _name, getattr(shared.CheckingTheCopy, _name))
for _name in ("check_all", "approve"):
    setattr(SavedWordsTests, _name, getattr(again.ReadAgain, _name))
