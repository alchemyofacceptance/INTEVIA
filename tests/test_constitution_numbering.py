"""The clauses of a constitution found by the run of their numbers (direction 222, box 2). Every document here is made up."""

import textwrap
from datetime import date
from unittest import TestCase

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from core.founding import constitution_import, constitution_words
from src.intevia.services import constitution_reader as reader
from tests.test_constitution_reader import england_and_wales, pdf, word
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_germinate import germinating

# The shape of Scotland's usual form: each clause a sentence with its own number, 1 to 140 with 120A, small headings that
# stand above some of them, parts such as 4.1, a contents list that names no clause, and a page number at each page's top.
ABOVE = {1: "Type of organisation", 3: "Name", 30: "General meetings of members", 49: "Quorum at meetings of members",
         57: "Number of charity trustees", 80: "Decisions at board meetings", 109: "Quorum for board meetings", 121: "Minutes"}
SAID = {3: "The name of the organisation is Rowan Glen Community Hall.",
        4: "The purposes of the organisation are:\n4.1 to run a hall for the people of Rowan Glen; and\n4.2 to teach first aid.",
        49: "The quorum for a meeting of members is 15 members, present in person or by proxy.",
        57: "The maximum number of charity trustees is 12.", 58: "The minimum number of charity trustees is five, of whom no less than three must live in Rowan Glen.",
        99: "The members may direct the board to act by a resolution passed under clause 58 (requirement for two-thirds majority).",
        112: "All decisions at board meetings will be made by majority vote.",
        138: "References in this constitution to the Halls and Gardens (Rowan Glen) Act 1999\nshould be read as including any later Act that takes its place.",
        65: "Out of the charity trustees, no more than 3 may be people who are not members of the organisation, and each of those,",
        109: "No valid decision can be taken at a board meeting unless a quorum is present; the quorum for board meetings is 7 charity trustees, present in person.",
        117: "A chairperson has a second or casting vote if the votes for and against are equal at a board meeting."}


def rowan_glen():
    numbers = [str(number) for number in range(1, 121)] + ["120A"] + [str(number) for number in range(121, 141)]
    lines, words = [], {}
    for number in numbers:
        value = 0 if number == "120A" else int(number)
        said = "(i) A sub-committee must follow the rules the board gives it, and\n(ii) it must report every decision." if not value else SAID.get(
            value, f"The board must keep a full record of matter {'ABCDEFGHIJ'[value % 10]}, and may decide from time to time who looks after it, "
                   f"in which of the {'red blue green old new small long high low wide'.split()[value % 7]} books it is held and for how long, but "
                   f"only {'if the members agree.' if value % 3 else 'after asking the members.'}")
        if value in ABOVE:
            lines.append(ABOVE[value])
        wrapped = [piece for part in said.split("\n") for piece in textwrap.wrap(part, 84)]
        # The last clause is typed without its stop, as such documents sometimes are.
        lines += [f"{number}{'' if number == '140' else '.'} {wrapped[0]}", *wrapped[1:]]
        words[number] = said
    pages = [lines[at:at + 40] for at in range(0, len(lines), 40)]
    front = [["CONSTITUTION", "of", "Rowan Glen Community Hall"],
             ["2", "CONTENTS", "GENERAL", "type of organisation, name, purposes", "clauses 1 - 9", "MEMBERS", "meetings, quorum", "clauses 10- 56"]]
    return pdf(front + [[str(number), *page] for number, page in enumerate(pages, 3)]), numbers, words


ALDER = pdf([["2 Mill Lane", "Alderbeck", "AB1 2CD", "Tel 01234 567890", "Constitution of", "Alderbeck Rowing Club", "TABLE OF CONTENTS",
              "1. Name " + "." * 120, "2. Objects " + "." * 118, "3. Benefits and payments to trustees and others " + "." * 90, "4. Rules " + "." * 120],
             ["1. Name", "The name of the club is Alderbeck Rowing Club.", "2. Object[s]", "1. The object of the club is to teach rowing.",
              "2.The boats are held for the members.", "3. Accounting records, accounts, annual reports and returns,", "register maintenance",
              "1) The trustees must keep accounts.", "2) They must send them to the Commission."],
             ["a. on paper; or", "ii. by email.", "4. Rules", "The trustees may make rules, tmheeting rules among them."]])


class NumbersThatRunThroughTheDocument(TestCase):
    def test_a_document_with_no_headings_gives_every_clause(self):
        """All 141 clauses, 120A among them, each with its own words, and a heading only where one stands above it."""
        data, numbers, words = rowan_glen()
        reading = reader.read(data)
        self.assertEqual([clause.number for clause in reading.clauses], numbers)
        for clause in reading.clauses:
            self.assertEqual(clause.words.replace("\n", " "), words[clause.number].replace("\n", " "), clause.number)
            self.assertEqual(clause.heading, ABOVE.get(int(clause.number), "") if clause.number != "120A" else "")
        self.assertFalse([line for line in reading.could_not if "did not find clause" in line])
        self.assertEqual(reading.title, "CONSTITUTION of Rowan Glen Community Hall")
        self.assertIn("4.1 to run a hall", reading.clauses[3].words.split("\n")[1])

    def test_the_numbers_of_a_document_with_no_headings_are_read(self):
        """The Board's size and each body's own quorum are found in clauses that have no heading at all."""
        facts = {(fact.key, fact.clause): fact for fact in reader.read(rowan_glen()[0]).facts}
        size = facts["board_max", "57"], facts["board_min", "58"]
        self.assertEqual([(one.value, one.read_as) for one in size], [("", "12"), ("", "5")], "Read, and asked (direction 274): who may be one is limited.")
        self.assertIn("three must live in Rowan Glen", size[1].why)
        self.assertIn("no more than 3 may be people who are not members", size[0].why)
        self.assertEqual([(fact.label, fact.clause) for (key, _), fact in facts.items() if key == "quorum"],
                         [("Quorum at members' meetings", "49"), ("Quorum at Board meetings", "109")])
        self.assertEqual(facts["casting_vote", "117"].label, "If the votes are equal at a Board meeting")
        decides = facts["majority", "112"]
        self.assertEqual((decides.label, decides.value, decides.read_as, voting_rules._majority(decides.quote)[1]), ("How the Board decides", "", "majority vote", ""))
        self.assertIn("Clause 99 seems to say more about this", decides.why)
        self.assertNotIn(("majority", "99"), facts, "Another clause's majority, only spoken of, is no rule of this one.")
        self.assertEqual(reader.read(rowan_glen()[0]).clauses[-2].section, "Minutes", "The small heading above is known, and is not the clause's own.")

    def test_an_address_and_a_contents_list_are_not_clauses(self):
        """"2 Mill Lane" is kept and doubted, the rows of the contents list that stand again are left out and said, and clause 1 carries no doubt."""
        reading = reader.read(ALDER, england_and_wales())
        self.assertEqual([(clause.number, clause.heading, clause.doubted) for clause in reading.clauses], [
            ("2", "Mill Lane", reader.BEFORE_ONE), ("1", "Name", ""), ("2", "Object[s]", ""),
            ("3", "Accounting records, accounts, annual reports and returns, register maintenance", ""), ("4", "Rules", "")])
        self.assertIn("Alderbeck", reading.clauses[0].words)
        # "2. Objects" is not clause 2's "Object[s]", and no clause has the words of row 3: both rows are kept (direction 252).
        self.assertIn("INTEVIA left out a contents list of 2 lines.", reading.could_not)
        self.assertIn("3. Benefits and payments to trustees and others", reading.clauses[0].words)
        self.assertFalse([line for line in reading.could_not if "clause numbers" in line])
        self.assertEqual(reading.clauses[1].unsure, [])
        self.assertEqual(reading.title, "Constitution of Alderbeck Rowing Club")

    def test_parts_inside_a_clause_keep_their_lines_and_start_nothing(self):
        """ "1." under clause 2 stays in it; "1)", "a." and "ii." each keep a line; clause 3 stands on pages 2 and 3."""
        clauses = {clause.number: clause for clause in reader.read(ALDER).clauses if not clause.doubted}
        self.assertEqual(clauses["2"].words.split("\n"), ["1. The object of the club is to teach rowing.", "2.The boats are held for the members."])
        self.assertEqual(clauses["3"].words.split("\n"), ["1) The trustees must keep accounts.", "2) They must send them to the Commission.",
                                                          "a. on paper; or", "ii. by email."])
        self.assertEqual((clauses["3"].page, clauses["3"].last_page), (2, 3))
        self.assertEqual(voting_rules._quorum("3) The quorum is four trustees.")[0]["quorum_value"], 4)

    def test_scrambled_letters_are_said_and_ordinary_words_are_not(self):
        """ "tmheeting" is no English word's beginning. Long and unusual words raise no doubt."""
        rules = reader.read(ALDER).clauses[-1]
        self.assertTrue(any("“tmheeting”" in note for note in rules.unsure))
        for words in ("The trusteeship lengthwise rhythmic strengths of a phthisis pneumonia tsunami mnemonic", "write to www.example.org or a@bcdfghjk.org",
                      "yttrium psychology schwa"):
            with self.subTest(words):
                self.assertIn(reader._scrambled(words), ("", "phthisis"))

    def test_a_schedule_that_starts_again_is_still_kept_and_doubted(self):
        """Numbers that begin again after the last clause are a second run, and its first clause says so."""
        reading = reader.read(pdf([["Rules of the Fern Club", "1 Name", "The club is the Fern Club.", "2 Members", "Anyone may join the club.",
                                    "3 Money", "The treasurer keeps the money.", "1 Standing orders", "The Chair opens each meeting on time.",
                                    "2 Speaking", "Each member may speak once to a question."]]))
        self.assertEqual([clause.number for clause in reading.clauses], ["1", "2", "3", "1", "2"])
        self.assertIn("The numbering starts again here. Check that this belongs to the constitution.", reading.clauses[3].unsure)

    def test_a_list_that_runs_on_from_the_clauses_is_doubted(self):
        """ "1 Chair, 2 Treasurer, 3 Secretary" in clause 2, the last one: "3 Secretary" is asked about and not taken as sure."""
        reading = reader.read(pdf([["Rules of the Fern Club", "1 Name", "The club is the Fern Club.", "2 Committee", "The committee has",
                                    "1 Chair", "2 Treasurer", "3 Secretary", "and they meet each month."]]))
        self.assertEqual([(clause.number, clause.doubted) for clause in reading.clauses], [("1", ""), ("2", ""), ("3", reader.IN_A_LIST)])

    def test_a_word_file_with_plain_numbers_reads_the_same_way(self):
        """A Word file has no pages, and its unheaded clauses are found by their run too."""
        reading = reader.read(word(["Constitution of the Moss Trust", "1. The trust is called the Moss Trust.", "2. The trust protects moss.",
                                    "3. The quorum at a trustees' meeting is three trustees.", "3A. The trustees may co-opt one person.",
                                    "4. The trust may be closed by its members."]))
        self.assertEqual([(clause.number, clause.heading, clause.page) for clause in reading.clauses],
                         [(number, "", None) for number in ("1", "2", "3", "3A", "4")])
        self.assertEqual(reading.clauses[3].words, "The trustees may co-opt one person.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class AClauseWithNoHeading(TransactionTestCase):
    def test_it_is_saved_shown_approved_and_recorded(self):
        """A clause with a number and words alone passes every page, and becomes words of the constitution under its number."""
        person, terms = founder_with_terms()
        organisation = germinating(person, terms)
        client = ready_client(self, person)
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES", version=1, defaults=dict(
            label="England and Wales", in_effect_from=date(2026, 1, 1), offered=True, content=england_and_wales()))

        def at(name, *more):
            return reverse(name, args=[organisation.organism_id, *more])

        data = pdf([["Constitution of the Moss Trust", "1. The trust is called the Moss Trust.", "2. The trust protects moss."],
                    ["3. The trust may work with other trusts that protect", "moss, in any place and for as long as it likes.",
                     "3A. The trust may own land.", "4. The trust may be closed by its members."]])
        client.post(at("founding-constitution"), {"place": "ELSEWHERE", "file": SimpleUploadedFile("moss.pdf", data, "application/pdf")})
        copy = models.ConstitutionImport.objects.get(living_organism=organisation)
        rows = list(copy.clauses.all())
        self.assertEqual([(row.number, row.heading) for row in rows], [("1", ""), ("2", ""), ("3", ""), ("3A", ""), ("4", "")])
        for row in rows:
            page = at("founding-constitution-clause", row.position)
            shown = client.get(page)
            self.assertContains(shown, f"Clause {row.number}</h1>")
            sent = {"number": row.number, "heading": "", "words": row.words, "shown": shown.context["shown"]}
            sent.update({f"fact-{fact.pk}": "yes" if fact.found else "none" for fact in row.facts.all()})
            self.assertEqual(client.post(page, sent).status_code, 302)
        approval = client.get(at("founding-constitution-approve"))
        sent = {f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}
        client.post(at("founding-constitution-approve"), {**sent, "revision": approval.context["revision"], "checked": "yes"})
        copy.refresh_from_db()
        self.assertIsNotNone(copy.approved_at)
        self.assertIn("[#3A]\nThe trust may own land.", constitution_words.wording(copy))
        self.assertIn("[#3A]\n", constitution_words.wording(constitution_import.approved(organisation)))

    def test_every_page_of_a_clause_is_named(self):
        """ "Page 4", "pages 4 and 5", "pages 4 to 7", and nothing for a Word file or an older reading's missing last page."""
        said = [models.ConstitutionClause(page=first, last_page=last).pages for first, last in ((4, 4), (4, 5), (4, 7), (4, None), (None, None))]
        self.assertEqual(said, ["page 4", "pages 4 and 5", "pages 4 to 7", "page 4", ""])
