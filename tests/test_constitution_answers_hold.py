"""An answer holds only for the words it was given to, and nothing leaves the copy in silence (direction 266). Every clause here is made up."""
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import models, voting_rules
from core.founding import constitution_import as pages
from core.founding import constitution_words
from src.intevia.services import constitution_reader as reader
from tests import test_constitution_pages as shared
from tests import test_constitution_read_again as again
from tests.test_constitution_reader import england_and_wales, pdf, word

SEDGE = ["Constitution of Sedge Ferry Benevolent Society", "1 Name", "The name of the charity is Sedge Ferry Benevolent Society.",
         "2 Objects", "The object of the charity is relief of poverty."]
END = ["4 Records", "The Secretary keeps the minute book."]
MEETINGS, SIZE = "Meetings of the charity trustees", "Charity trustees"


def file(heading, words):
    return pdf([[*SEDGE, "3 " + heading, *words.split("\n"), *END]])


@override_settings(ALLOWED_HOSTS=["testserver"])
class AnswersHold(TransactionTestCase):
    def quorum(self, number="3"):
        return [(fact.found, fact.entered, fact.confirmed) for fact in self.clause(number).facts.filter(key="quorum")]

    def finish(self):
        """Every clause is checked with yes, or "it does not say", until the copy is approved. Gives the
        number Step 3 holds for each body, at a meeting or in Discussion: these clauses stand under a heading of meetings."""
        for _ in range(4):
            self.check_all()
            self.approve()
            if pages.approved(self.lo):
                break
        self.assertIsNotNone(pages.approved(self.lo))
        # The Board is made after this step, at Germinate. Its rules are read as they will be then (finding 80).
        with patch.object(voting_rules, "has_board", return_value=True):
            reading = voting_rules.for_organisation(self.lo)["reading"]
        held = [(key, entry) for key, entries in reading["meeting"].items() for entry in entries] + [*reading["found"].items()]
        return {body: entry["value"]["quorum_value"] for (body, line), entry in held if line == "take_part" and entry.get("value")}

    def divide(self, number, act, **sent):
        page = self.at("founding-constitution-divide", self.clause(number).position, act)
        return self.client.post(page, {"shown": self.client.get(page).context["shown"], "note": "Repeated in error.", **sent})

    def clause_page(self, number):
        return self.client.get(self.at("founding-constitution-clause", self.clause(number).position))

    def test_a_number_that_was_entered_is_asked_again_when_its_words_change(self):
        """Finding 6. Three was entered for "requires three trustees in attendance". The words became five, and three reached Step 3."""
        self.send(file(MEETINGS, "Business requires three trustees in attendance."))
        fact = self.clause("3").facts.get(key="quorum")
        answer = {f"entered-{fact.pk}": "The quorum is three trustees.", f"fact-{fact.pk}": ""}
        self.save(self.clause("3"), **answer)
        self.assertTrue(self.clause("3").checked)
        self.save(self.clause("3"), words="Business requires five trustees in attendance.", **answer)
        self.assertEqual(self.quorum(), [("", "", None)])
        self.assertFalse(self.clause("3").checked)
        self.assertContains(self.clause_page("3"), "The words changed after you answered, so INTEVIA asks again. Your answer was “The quorum is three trustees.”")
        self.assertEqual(self.finish(), {})

    def test_a_number_entered_with_the_new_words_is_theirs(self):
        """Finding 6, the other way. Words and number put right in one press are asked once, and not again."""
        self.send(file(MEETINGS, "Business requires three trustees in attendance."))
        fact = self.clause("3").facts.get(key="quorum")
        self.save(self.clause("3"), **{f"entered-{fact.pk}": "The quorum is three trustees.", f"fact-{fact.pk}": ""})
        self.save(self.clause("3"), words="Business requires five trustees in attendance.",
                  **{f"entered-{fact.pk}": "The quorum is five trustees.", f"fact-{fact.pk}": ""})
        self.assertEqual(self.quorum(), [("", "The quorum is five trustees.", False)])
        self.check_all()
        self.assertEqual(self.approve().status_code, 302)
        fact.refresh_from_db()
        self.assertEqual(fact.given_to, MEETINGS + "\nBusiness requires five trustees in attendance.")

    def test_a_heading_that_changes_asks_whose_rule_it_is(self):
        """Finding 6. The Board's heading became Finance Committee, and its three was still the Board's."""
        self.send(file(MEETINGS, "The quorum is three."))
        self.check_all()
        self.save(self.clause("3"), heading="Finance Committee", words="The finance committee meets quarterly. The quorum is three.")
        self.assertFalse(self.clause("3").checked)
        self.assertContains(self.clause_page("3"), pages.AGAIN_HEADING + " Your answer was “The quorum is three.”")
        self.assertEqual(self.finish(), {})

    def test_a_small_heading_that_changes_asks_in_every_clause_under_it(self):
        """Finding 6, where clauses have no headings. The heading stands on clause 3 and gives clauses 4 and 5 their body."""
        self.send(pdf([["Constitution of Sedge Ferry Society", "1. The name of the charity is Sedge Ferry.", "2. The objects are to relieve poverty.",
                                       "Board meetings", "3. The Chair opens each meeting.", "4. The quorum is four.", "5. Each person may speak once.",
                                       "6. The minutes are kept."]]))
        self.check_all()
        self.assertEqual(self.quorum("4"), [("The quorum is four.", "", True)])
        self.save(self.clause("3"), heading="Meetings of members")
        self.assertFalse(self.clause("4").checked)
        self.assertEqual([(fact.label, fact.confirmed) for fact in self.clause("4").facts.filter(key="quorum")], [("Quorum at members' meetings", None)])
        page = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(page, "Clause 4 has questions to answer again, because of what this clause now says.")

    def test_a_limit_added_beside_a_rule_asks_again(self):
        """Finding 6. The rule's own sentence stands, and a new one says when it holds."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        self.check_all()
        self.save(self.clause("3"), words="These rules hold only in the winter.\nThe quorum is three trustees.")
        self.assertEqual(self.quorum(), [("", "", None)])
        self.assertContains(self.clause_page("3"), pages.AGAIN_WORDS)
        self.assertContains(self.clause_page("3"), "“These rules hold only in the winter.”")

    def test_a_copy_read_before_this_release_is_compared_before_it_is_approved(self):
        """Finding 8. Twenty was confirmed for "twenty-five" by the release before, and filled Step 2. What still fits is not asked."""
        self.send(pdf([[*SEDGE[:3], "2 " + SIZE, "The maximum number of charity trustees is twenty-five.", "3 " + MEETINGS, "The quorum is four trustees.", *END]]))
        self.save(self.clause("2"))
        self.save(self.clause("3"))
        copy = pages.open_reading(self.lo)
        before = self.clause("2").facts.get(key="board_max")
        models.ConstitutionFact.objects.filter(pk=before.pk).update(found="20")
        copy.facts.update(given_to="")
        models.ConstitutionImport.objects.filter(pk=copy.pk).update(read_by="")
        page = self.client.get(self.at("founding-constitution-list"))
        self.assertContains(page, "Clause 2 has questions to answer before you approve. Your other answers stand.")
        self.assertEqual([(fact.found, fact.confirmed) for fact in self.clause("2").facts.filter(key="board_max")], [("25", None)])
        self.assertContains(self.clause_page("2"), pages.AGAIN_READER + " Your answer was “20”.")
        self.assertEqual((self.clause("3").checked, self.quorum()), (True, [("The quorum is four trustees.", "", True)]))
        self.assertNotContains(self.client.get(self.at("founding-constitution-list")), "INTEVIA reads constitutions better")
        self.finish()
        self.assertEqual(pages.filled(self.lo)[0]["seats"], "25")

    def test_an_older_copy_is_compared_wherever_it_is_opened_and_an_approved_one_never(self):
        """Finding 8. The approval page itself compares, so no address goes round it. An approved copy keeps every answer."""
        self.send(file(SIZE, "The maximum number of charity trustees is twenty-five."))
        self.check_all()
        models.ConstitutionFact.objects.filter(key="board_max").update(found="20", given_to="")
        models.ConstitutionImport.objects.update(read_by="")
        self.assertEqual(self.approve().status_code, 400)
        self.assertIsNone(pages.approved(self.lo))
        self.finish()
        models.ConstitutionFact.objects.filter(key="board_max").update(found="20", given_to="")
        models.ConstitutionImport.objects.update(read_by="")
        for name in ("founding-constitution-list", "founding-constitution-approve"):
            self.client.get(self.at(name))
        self.assertEqual((pages.filled(self.lo)[0]["seats"], pages.approved(self.lo).read_by), ("20", ""))

    def test_a_clause_that_was_left_out_is_split_into_parts_that_stay_out(self):
        """Finding 10. The second half came back without "Put back", and gave the Board a quorum of four."""
        self.send(file(MEETINGS, "Meetings take place each month. The quorum is four trustees."))
        self.check_all()
        self.divide("3", "leave-out")
        done = self.divide("3", "split", at="1", named="1", **{"number-1": "3A", "heading-1": MEETINGS})
        self.assertRedirects(done, self.at("founding-constitution-list"), fetch_redirect_response=False)
        self.assertContains(self.client.get(self.at("founding-constitution-list")), "Every part is still left out, with your note.")
        self.assertEqual([self.clause(number).left_out_note for number in ("3", "3A")], ["Repeated in error."] * 2)
        self.assertEqual(self.finish(), {})
        self.assertNotIn("four trustees", constitution_words.wording(pages.approved(self.lo)))

    def test_each_part_can_be_put_back_and_is_read(self):
        """Finding 10. Only the part that is put back is in the copy, and its rule is asked then."""
        self.send(file(MEETINGS, "Meetings take place each month. The quorum is four trustees."))
        self.check_all()
        self.divide("3", "leave-out")
        self.divide("3", "split", at="1", named="1", **{"number-1": "3A", "heading-1": MEETINGS})
        self.divide("3A", "put-back")
        self.assertEqual((self.clause("3A").left_out_note, self.clause("3A").checked), ("", False))
        self.assertEqual(self.finish(), {"BOARD": 4})
        words = constitution_words.wording(pages.approved(self.lo))
        self.assertIn("four trustees", words)
        self.assertNotIn("each month", words)

    def test_joining_a_clause_that_is_in_to_one_that_is_out_asks_which(self):
        """Finding 10. A quorum of five was joined to a clause left out, and both left the approved words in silence."""
        for out, into, joined in (("2", "3", "in"), ("2", "3", "out"), ("3", "3", "in"), ("3", "3", "out")):
            with self.subTest(out=out, joined=joined):
                self.send(file(MEETINGS, "The quorum is five trustees."))
                self.check_all()
                self.divide(out, "leave-out")
                page = self.at("founding-constitution-divide", self.clause(into).position, "join")
                asked = self.client.get(page)
                self.assertContains(asked, "One of these clauses is left out. What shall the joined clause be?")
                self.assertNotContains(asked, " checked>")
                self.assertContains(asked, 'name="csrfmiddlewaretoken"')
                refused = self.divide(into, "join")
                self.assertContains(refused, "Say whether the joined clause is in INTEVIA&#x27;s copy or left out.", status_code=400)
                self.assertEqual(pages.open_reading(self.lo).clauses.count(), 4)
                self.assertEqual(self.divide(into, "join", joined=joined).status_code, 302)
                both = self.clause("2")
                self.assertEqual((bool(both.left_out_note), "five trustees" in both.words, "relief of poverty" in both.words), (joined == "out", True, True))
                self.assertEqual(both.checked, joined == "out")
                models.ConstitutionImport.objects.filter(living_organism=self.lo, set_aside_at__isnull=True).update(set_aside_at="2026-12-25T12:00Z")

    def clause(self, number, **more):
        return models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, number=number, **more).latest("reading__pk")

    def test_a_limit_put_in_another_clause_asks_there_again(self):
        """The owed item, through the page. Five was confirmed. A clause added after it says three for the first year."""
        self.send(file(SIZE, "There must be at least five trustees."))
        self.check_all()
        page = self.at("founding-constitution-add")
        self.client.post(page, {"number": "5", "heading": "The first year", "words": "For the first year three shall suffice.", "after": "4",
                                "shown": self.client.get(page).context["shown"]})
        self.assertFalse(self.clause("3").checked)
        said = self.clause_page("3")
        self.assertContains(said, "Clause 5 seems to say more about this: “For the first year three shall suffice.” So it asks you.")
        self.assertContains(said, pages.AGAIN_ELSEWHERE + " Your answer was “5”.")

    def test_a_limit_that_changes_or_goes_is_followed(self):
        """The owed item, and finding 6. Five was entered beside a limit of three. The limit became two: it is asked again."""
        self.send(pdf([[*SEDGE[:3], "2 " + SIZE, "There must be at least five trustees.", "3 The first year", "For the first year three shall suffice.", *END]]))
        smallest = self.clause("2").facts.get(key="board_min")
        self.save(self.clause("2"), **{f"entered-{smallest.pk}": "5", f"fact-{smallest.pk}": ""})
        self.save(self.clause("3"))
        self.save(self.clause("3"), words="For the first year two shall suffice.")
        self.assertFalse(self.clause("2").checked)
        self.assertContains(self.clause_page("2"), "“For the first year two shall suffice.” So it asks you.")
        smallest = self.clause("2").facts.get(key="board_min")
        self.save(self.clause("2"), **{f"entered-{smallest.pk}": "5", f"fact-{smallest.pk}": ""})
        self.divide("3", "leave-out")
        self.assertTrue(self.clause("2").checked, "With no limit left, five is what the clause itself says.")
        self.finish()
        self.assertEqual(pages.filled(self.lo)[0]["smallest"], "5")

    def test_nobody_is_asked_twice_for_nothing(self):
        """Finding 6. A line break, a heading in capitals, a new number or a spelling put right changes no answer."""
        self.send(file(MEETINGS, "The quorum is three trustees. The trustees meets monthly."))
        self.check_all()
        before = list(self.clause("3").facts.order_by("pk").values_list("pk", "found", "confirmed", "entered"))
        for more in ({"words": "The quorum is three trustees.\nThe trustees meets monthly."}, {"heading": MEETINGS.upper() + "."},
                     {"words": "The quorum is three trustees.\nThe trustees meet monthly."}, {"number": "3A"}):
            with self.subTest(more):
                self.save(self.clause("3"), **more)
                number = more.get("number", "3")
                self.assertTrue(self.clause(number).checked)
                self.assertEqual(list(self.clause(number).facts.order_by("pk").values_list("pk", "found", "confirmed", "entered")), before)

    def test_the_release_before_can_keep_a_copy_on_the_new_database(self):
        """The three new columns are plain data, and the database gives each its default."""
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT column_name, column_default FROM information_schema.columns WHERE table_schema = current_schema() AND "
                           "table_name IN ('core_constitutionimport', 'core_constitutionfact') AND column_name IN ('given_to', 'asked_again', 'read_by')")
            held = dict(cursor.fetchall())
        self.assertEqual((sorted(held), all(held.values())), (["asked_again", "given_to", "read_by"], True))


for _name in ("setUp", "at", "send", "save"):
    setattr(AnswersHold, _name, getattr(shared.CheckingTheCopy, _name))
for _name in ("check_all", "approve"):
    setattr(AnswersHold, _name, getattr(again.ReadAgain, _name))


class AnotherClause(SimpleTestCase):
    def rule(self, rule, limit):
        reading = reader.read(word([*SEDGE[:3], "2 " + rule[0], rule[1], "3 Special rules", limit, *END]), england_and_wales())
        return [(fact.key, fact.value, fact.read_as, fact.why) for fact in reading.facts if fact.at == 1 and fact.key == rule[2] and (fact.value or fact.read_as)]

    def test_a_limit_in_a_clause_of_its_own_is_asked_about(self):
        """The owed item. "At least five trustees" was offered with yes, while clause 3 let three suffice in the first year."""
        size, quorum = (SIZE, "There must be at least five trustees.", "board_min"), (MEETINGS, "The quorum is four trustees.", "quorum")
        casting = ("Decisions of the trustees", "The Chair has a casting vote.", "casting_vote")
        for rule, was, limits in (
                (size, "5", ("For the first year three shall suffice.", "Until the first annual general meeting there may be three trustees.",
                             "Despite clause 2, the Board may have fewer trustees in the first year.")),
                (quorum, quorum[1], ("For the first year three shall suffice.", "In the first year the quorum is two trustees.", "Clause 2 does not apply in the first year.",
                                     "The trustees may act with three of them during the first year.", "While the hall is closed, the trustees may meet with half that number.")),
                (casting, reader.CHAIR_CASTS, ("The Chair uses a casting vote only on matters of procedure.", "No casting vote may be used at an election."))):
            for limit in limits:
                with self.subTest(limit):
                    self.assertEqual(self.rule(rule, limit), [(rule[2], "", was, reader.ELSEWHERE.format(number="3", said=limit))])

    def test_a_clause_on_another_matter_asks_nothing(self):
        """Nobody is asked for nothing: retiring, signing, a committee and the members' own meetings leave the Board's rules alone."""
        for limit in ("Three trustees retire at the first annual general meeting.", "A cheque signed by two trustees is enough.", "Each committee needs two trustees.",
                      "A first meeting of members needs twelve members present.", "If two members ask for the accounts, they are shown."):
            with self.subTest(limit):
                self.assertEqual(self.rule((SIZE, "There must be at least five trustees.", "board_min"), limit), [("board_min", "5", "", "")])
                self.assertEqual(self.rule((MEETINGS, "The quorum is four trustees.", "quorum"), limit), [("quorum", "The quorum is four trustees.", "", "")])
