"""A clause that a person changes, splits or adds is read for its rules again (direction 237, box 2). Every document is made up."""
import io

from unittest.mock import patch

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from core.founding import constitution_import as pages
from src.intevia.services import constitution_reader as reader
from tests import test_constitution_pages as shared
from tests.test_constitution_reader import pdf

MOSS = ["Constitution of the Moss Trust", "1 Name", "The name of the charity is Moss Trust."]
BOARD = pdf([[*MOSS, "2 Charity trustees", "There must be not less than three nor more than nine trustees.",
              "3 Meetings of the charity trustees", "The quorum is three charity trustees.", "4 Rules", "The trustees may make rules."]])
YES = {"checked": "yes"}


class NumbersInASplit(SimpleTestCase):
    def test_a_number_the_sentence_counts_with_is_no_clause_number(self):
        """P3. "5 trustees form a quorum" lost its 5, which became the clause's number."""
        for sentence in ("5 trustees form a quorum.", "4 Trustees form a quorum at every meeting of theirs.", "31 March is the end of the year.",
                         "60 days is enough.", "3.5 per cent is the most it pays.", "9 Rules are kept."):
            with self.subTest(sentence):
                self.assertEqual(reader.own_numbers([("They meet.", True), (sentence, False)], "3")[1], ("", ""))
        self.assertEqual(reader.own_numbers([("They meet.", True), ("4 Money The treasurer keeps it.", False), ("6 Closing", True), ("4 Trustees", True)], "3"),
                         [("", ""), ("4", "Money The treasurer keeps it."), ("6", "Closing"), ("", "")])

    def test_a_part_under_a_part_has_the_whole_of_its_number(self):
        """Part 2's owed 3. "(a)" under 3.1 is 3.1(a), and was offered as 3(a)."""
        lines = ["3.1 The trustees:", "(a) meet monthly; and", "(b) keep:", "(i) a book; and", "(ii) a list.", "(c) The Chair opens it.", "3.2 They vote.", "(1) By hand."]
        self.assertEqual([number for number, _ in reader.own_numbers([(line, True) for line in lines], "3")],
                         ["3.1", "3.1(a)", "3.1(b)", "3.1(b)(i)", "3.1(b)(ii)", "3.1(c)", "3.2", "3.2(1)"])
        self.assertEqual(reader.own_numbers([("They meet.", True), ("(2) They vote.", True)], "3(1)")[1][0], "3(2)")
        self.assertEqual([number for number, _ in reader.own_numbers([(f"({one}) it", True) for one in "abcdefghij"], "2")][-3:], ["2(h)", "2(i)", "2(j)"])

    def test_a_clause_that_begins_inside_a_line_can_be_reached(self):
        """Part 2's owed 2. "(a) They meet monthly. 4 Money The treasurer keeps it." is one line, and no word is lost."""
        words = "The trustees meet.\n(a) They meet monthly. 4 Money The treasurer keeps it.\nThe end."
        places = pages._places(words)
        self.assertEqual([place for place, _ in places], ["The trustees meet.", "(a) They meet monthly.", "4 Money The treasurer keeps it.", "The end."])
        self.assertEqual(pages._together(places), words)


class WordMakesTheNumbers(SimpleTestCase):
    def word(self, style):
        import docx
        document = docx.Document()
        document.add_paragraph("Constitution of the Moss Trust")
        for heading, words in (("Name", "The name of the charity is Moss Trust."), ("Rules", "The trustees may make rules for the charity.")):
            document.add_paragraph(heading, style=style)
            document.add_paragraph(words)
        held = io.BytesIO()
        document.save(held)
        return reader.read(held.getvalue())

    def test_it_says_why_no_clause_was_found_and_what_to_do(self):
        """Part 1's owed 9. The numbers are not in the text of a file whose list Word numbers itself. A bullet is no number."""
        reading = self.word("List Number")
        self.assertEqual(reading.clauses, [])
        self.assertIn(reader.WORD_NUMBERS, reading.could_not)
        self.assertIn(reader.WORD_NUMBERS_HELP, reading.could_not)
        self.assertNotIn(reader.WORD_NUMBERS, self.word("List Bullet").could_not)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ReadAgain(TransactionTestCase):
    def facts(self, number, **more):
        return [(fact.key, fact.found, fact.confirmed) for fact in self.clause(number, **more).facts.order_by("pk")]

    def check_all(self):
        for _ in range(3):  # A question that a save brings is answered on the next round.
            for clause in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, checked=False):
                self.save(clause)

    def approve(self):
        page = self.at("founding-constitution-approve")
        copy = pages.open_reading(self.lo)
        sent = {"revision": self.client.get(page).context["revision"], **YES,
                **{f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}}
        return self.client.post(page, sent)

    def split(self, clause, *at):
        page = self.at("founding-constitution-divide", clause.position, "split")
        sent = {"at": [str(one) for one in at], "shown": self.client.get(page).context["shown"]}
        shown = self.client.post(page, sent)
        numbers = {f"{name}-{piece['at']}": piece[name] for piece in shown.context["pieces"][1:] for name in ("number", "heading")}
        return shown, self.client.post(page, {**sent, **numbers, "named": shown.context["named"]})

    def test_changed_words_ask_their_questions_again(self):
        """P2. The law said five and the Board's votes followed three. Now the clause is not checked until five is answered."""
        self.send(BOARD)
        self.check_all()
        meetings = self.clause("3")
        answer = self.save(meetings, words="The quorum is five charity trustees.")
        self.assertRedirects(answer, self.at("founding-constitution-clause", 3), fetch_redirect_response=False)
        self.assertContains(self.client.get(self.at("founding-constitution-clause", 3)), "The words changed, so INTEVIA read this clause again.")
        self.assertEqual([one for one in self.facts("3") if one[0] == "quorum"], [("quorum", "The quorum is five charity trustees.", None)])
        self.assertFalse(self.clause("3").checked)
        self.assertContains(self.approve(), "Check every clause before you approve. 1 still to check.", status_code=400)
        self.save(self.clause("2"), words="There must be not less than five nor more than twelve trustees.")
        self.check_all()
        self.assertEqual(self.approve().status_code, 302)
        self.assertEqual({key: pages.filled(self.lo)[0][key] for key in ("smallest", "seats")}, {"smallest": "5", "seats": "12"})
        # The Board is made after this step, at Germinate. Its rules are read as they will be then (finding 80).
        with patch.object(voting_rules, "has_board", return_value=True):
            reading = voting_rules.for_organisation(self.lo)["reading"]
        # The clause stands under the heading of meetings, so its number is the meeting's and no rule for Discussion.
        self.assertEqual([entry["value"]["quorum_value"] for entry in reading["meeting"][("BOARD", "take_part")]], [5])
        self.assertNotIn(("BOARD", "take_part"), reading["found"])

    def test_an_answer_whose_words_stand_is_kept(self):
        """A mistake put right in another sentence asks nothing again."""
        self.send(pdf([[*MOSS, "2 Charity trustees", "(1) There must be at least three charity trustees.", "(2) The trustees meets often.",
                        "3 Rules", "The trustees may make rules."]]))
        self.check_all()
        before = list(self.clause("2").facts.values_list("pk", "confirmed"))
        answer = self.save(self.clause("2"), words=self.clause("2").words.replace("meets", "meet"))
        self.assertRedirects(answer, self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.assertEqual((list(self.clause("2").facts.values_list("pk", "confirmed")), self.clause("2").checked), (before, True))

    def test_an_answer_that_fits_the_new_words_stands(self):
        """The words and the number are put right in one press. "Yes" to nine fits the new words; three, entered, is what they say."""
        self.send(pdf([[*MOSS, "2 Charity trustees", "There must be not less than two nor more than nine trustees.", "3 Rules", "The trustees may make rules."]]))
        smallest = self.clause("2").facts.get(key="board_min")
        answer = self.save(self.clause("2"), words="There must be not less than three nor more than nine trustees.",
                           **{f"fact-{smallest.pk}": "no", f"entered-{smallest.pk}": "3"})
        self.assertRedirects(answer, self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.check_all()
        self.assertEqual(self.approve().status_code, 302)
        self.assertEqual({key: pages.filled(self.lo)[0][key] for key in ("smallest", "seats")}, {"smallest": "3", "seats": "9"})

    def test_an_answer_given_before_this_release_does_not_pass_the_approval_page(self):
        """P2, for a copy that is already open: its words were changed and its answer was kept. Approval asks, and then goes through."""
        self.send(BOARD)
        self.check_all()
        models.ConstitutionClause.objects.filter(pk=self.clause("3").pk).update(words="The quorum is five charity trustees.")
        self.assertRedirects(self.approve(), self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.assertContains(self.client.get(self.at("founding-constitution-list")),
                            "Nothing was approved. Clause 3 has questions to answer, because the words changed after the answers were given.")
        self.assertIsNone(pages.approved(self.lo))
        self.check_all()
        self.assertEqual(self.approve().status_code, 302)
        self.assertIsNotNone(pages.approved(self.lo))

    def test_a_clause_from_a_split_is_read_for_its_rules(self):
        """Part 2's owed 1. Two clauses run into one. Each gets its own number, and each rule is asked in its own clause."""
        self.send(BOARD)
        trustees = self.clause("2")
        self.save(trustees, words=trustees.words + "\n3 General meetings\nThe quorum is ten members.\n4 Trustees' meetings\nThe quorum is four trustees.")
        shown, done = self.split(self.clause("2"), 1, 3)
        self.assertEqual([(piece["number"], piece["heading"]) for piece in shown.context["pieces"]],
                         [("2", "Charity trustees"), ("3", "General meetings"), ("4", "Trustees' meetings")])
        self.assertEqual(done.status_code, 302)
        said = {row.heading: [(fact.label, fact.found, fact.read_as, fact.confirmed) for fact in row.facts.all() if fact.key == "quorum"]
                for row in models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, position__in=(2, 3, 4))}
        self.assertEqual(said, {"Charity trustees": [], "General meetings": [("Quorum at members' meetings", "The quorum is ten members.", "", None)],
                                "Trustees' meetings": [("Quorum at Board meetings", "", "The quorum is four trustees.", None)]})
        self.assertEqual(sorted(fact[0] for fact in self.facts("2")), ["board_max", "board_min"])

    def test_the_number_of_a_rule_stays_in_the_law(self):
        """P3, through the page: INTEVIA gives no number, asks for one, and keeps "5 trustees" in the words."""
        self.send(pdf([[*MOSS, "2 Meetings of the charity trustees", "The trustees meet each month. 5 trustees form a quorum. The Chair opens each meeting.",
                        "3 Rules", "The trustees may make rules."]]))
        shown, done = self.split(self.clause("2"), 1)
        self.assertEqual((shown.context["pieces"][1]["number"], done.status_code), ("", 400))
        self.assertContains(done, pages.NO_NUMBER, status_code=400)
        page = self.at("founding-constitution-divide", 2, "split")
        self.client.post(page, {"at": "1", "named": "1", "number-1": "2A", "heading-1": "", "shown": self.client.get(page).context["shown"]})
        self.assertEqual(self.clause("2A").words, "5 trustees form a quorum. The Chair opens each meeting.")

    def test_an_added_clause_and_a_kept_one_are_read_for_their_rules(self):
        """Part 2's owed 1. A clause the person adds, and one INTEVIA doubted and the person keeps, ask what the others ask."""
        self.send(BOARD)
        page = self.at("founding-constitution-add")
        answer = self.client.post(page, {"number": "5", "heading": "Meetings of the members", "words": "The quorum is twenty-five members.",
                                         "after": "4", "shown": self.client.get(page).context["shown"]})
        self.assertRedirects(answer, self.at("founding-constitution-clause", 5), fetch_redirect_response=False)
        self.assertIn(("quorum", "The quorum is twenty-five members.", None), self.facts("5"))
        self.assertFalse(self.clause("5").checked)
        meetings = self.clause("3")
        meetings.facts.all().delete()
        models.ConstitutionClause.objects.filter(pk=meetings.pk).update(doubted="This may not be a clause.")
        self.assertRedirects(self.save(self.clause("3")), self.at("founding-constitution-clause", 3), fetch_redirect_response=False)
        self.assertIn(("quorum", "The quorum is three charity trustees.", None), self.facts("3"))
        self.assertEqual((self.clause("3").doubted, self.clause("3").by_person), ("", [pages.KEPT_AS_CLAUSE]))
        page = self.at("founding-constitution-add")
        plain = self.client.post(page, {"number": "6", "heading": "Thanks", "words": "The trustees thank their neighbours.", "after": "5",
                                        "shown": self.client.get(page).context["shown"]})
        self.assertRedirects(plain, self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.assertTrue(self.clause("6").checked)

    def test_a_clause_left_out_fills_nothing_and_is_not_counted(self):
        """Part 2's owed 6. "Checked 2 of 6" stood above "Checked (1)". And what was answered in a clause left out is no answer."""
        self.send(BOARD)
        self.check_all()
        leave = self.at("founding-constitution-divide", 2, "leave-out")
        self.client.post(leave, {"note": "We took it out.", "shown": self.client.get(leave).context["shown"]})
        page = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(page, "Checked 3 of 3")
        self.assertContains(page, "Checked <small>(3)</small>")
        self.assertContains(page, "Left out <small>(1)</small>")
        self.assertEqual(self.approve().status_code, 302)
        self.assertNotIn("smallest", pages.filled(self.lo)[0])

    def test_starting_again_is_asked_once(self):
        """Part 2's owed 5. One press asks, and says how many checked clauses are lost. The second sets the copy aside."""
        self.send(BOARD)
        self.check_all()
        listed = self.at("founding-constitution-list")
        asked = self.client.post(listed, {"act": "start_again"})
        self.assertContains(asked, "with the 4 clauses you have checked. You cannot return to it.")
        self.assertContains(asked, 'name="csrfmiddlewaretoken"')
        self.assertIsNotNone(pages.open_reading(self.lo))
        self.assertRedirects(self.client.post(listed, {"act": "start_again", "sure": "yes"}), self.at("founding-constitution"), fetch_redirect_response=False)
        self.assertIsNone(pages.open_reading(self.lo))

    def test_the_release_before_can_keep_a_clause_on_the_new_database(self):
        """Part 2's owed 8. Its code does not name "by_person", "section" or "why". The database gives each its default."""
        names = ("by_person", "section", "why")
        with connection.cursor() as cursor:
            cursor.execute("SELECT column_name, column_default FROM information_schema.columns WHERE table_schema = current_schema() AND "
                           "table_name IN ('core_constitutionclause', 'core_constitutionfact') AND column_name = ANY(%s)", [list(names)])
            held = dict(cursor.fetchall())
        self.assertEqual(sorted(held), sorted(names))
        self.assertTrue(all(held.values()), held)


for _name in ("setUp", "at", "send", "clause", "save"):
    setattr(ReadAgain, _name, getattr(shared.CheckingTheCopy, _name))
