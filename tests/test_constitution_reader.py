"""The constitution reader: clauses, exact words, facts with their source, and plain refusals."""

import io
from unittest import TestCase

from src.intevia.services import constitution_reader as reader


def pdf(pages):
    # A small PDF written by hand: one Helvetica text block for each page, a line for each string.
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        text = "BT /F1 11 Tf 14 TL 72 760 Td " + " ".join(
            "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*" for line in lines) + " ET"
        objects.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objects)} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()


HEADER = "Willow Lane Food Bank - Constitution"
CONSTITUTION = pdf([
    [HEADER, "Constitution of Willow Lane Food Bank", "Adopted on 4 March 2019", "Contents",
     "1 Name ..... 2", "2 Objects ..... 2", "3 Charity trustees ..... 2", "4 Meetings of the trustees ..... 3",
     "5 Amendment ..... 3", "Page 1"],
    [HEADER, "1 Name", "The name of the charity is Willow Lane Food Bank.", "2 Objects",
     "The objects of the charity are the relief of poverty in Willow Lane", "by the provision of food.",
     "3 Charity trustees", "(1) There must be at least three charity trustees.",
     "(2) The maximum number of charity trustees is nine.",
     "(3) The members elect the charity trustees at the annual general meeting.",
     "(4) A charity trustee serves for a term of three years.", "Page 2"],
    [HEADER, "4 Meetings of the trustees", "(1) The quorum is three charity trustees.",
     "(2) A trustee may resign by giving 28 days notice to the Secretary.", "5 Amendment",
     "This constitution may be amended by a resolution passed by a 75% majority of the members voting.", "Page 3"],
])


SHARES = pdf([
    [HEADER, "Constitution of Willow Lane Food Bank", "Adopted on 4 March 2019", "Page 1"],
    [HEADER, "1 Name", "The name of the charity is Willow Lane Food Bank.", "2 Charity trustees",
     "(1) There must be at least three charity trustees.",
     "(2) Two-thirds of the charity trustees retire at each annual general meeting.", "Page 2"],
    [HEADER, "3 Meetings of the trustees", "(1) The quorum is two-thirds of the charity trustees.",
     "(2) A resolution in writing is passed by two-thirds of all the trustees.", "Page 3"],
])


def word(paragraphs):
    import docx
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    held = io.BytesIO()
    document.save(held)
    return held.getvalue()


ELM_ROAD = pdf([[
    "Constitution of the", "Elm Road Youth Club", "Adopted on 2 May 2021",
    "1 Name", "The name of the charity is Elm Road Youth Club.",
    "2 Objects", "The object of the charity is to help young people in Elm Road.",
    "3 General meetings of members", "(1) An annual general meeting must be held not more than 15 months after the last.",
    "(2) Section 185 to 188 of the Charities Act 2011 apply to the charity.",
    "4 Charity trustees", "(1) There must be not less than two nor more than nine charity trustees.",
    "5 Reappointment of charity trustees", "(1) A trustee may serve a maximum of four terms.",
    "6 Liability of members to contribute to the assets of the charity if it is wound up",
    "No member is liable to contribute to the assets of the charity.",
    "7 Meetings and proceedings of charity trustees", "(1) At least three charity trustees must be present to decide.",
]])


def england_and_wales():
    # The seeded template's own data, read from its migration, so that no test needs the seeded row.
    from importlib import import_module
    return import_module("core.migrations.0186_constitution_templates").ENGLAND_AND_WALES


class ConstitutionReaderTests(TestCase):
    def test_contents_page_and_page_headers_do_not_become_clauses(self):
        """A file with a contents page and a header on every page gives its five clauses once, in order, with their pages."""
        reading = reader.read(CONSTITUTION)
        self.assertEqual([(c.number, c.heading, c.page) for c in reading.clauses], [
            ("1", "Name", 2), ("2", "Objects", 2), ("3", "Charity trustees", 2),
            ("4", "Meetings of the trustees", 3), ("5", "Amendment", 3)])
        self.assertEqual(reading.title, "Constitution of Willow Lane Food Bank")
        everything = " ".join(c.words for c in reading.clauses)
        self.assertNotIn(HEADER, everything)
        self.assertNotIn("Page 2", everything)

    def test_words_are_copied_exactly_with_only_the_line_break_mended(self):
        """A sentence broken across two lines comes back as the same words, and each numbered part keeps its own line."""
        clauses = {c.number: c for c in reader.read(CONSTITUTION).clauses}
        self.assertEqual(clauses["2"].words,
                         "The objects of the charity are the relief of poverty in Willow Lane by the provision of food.")
        self.assertEqual(clauses["4"].words.split("\n"), [
            "(1) The quorum is three charity trustees.",
            "(2) A trustee may resign by giving 28 days notice to the Secretary."])

    def test_each_fact_names_the_clause_and_page_it_came_from(self):
        """The Board's size, the term, who elects and how the constitution changes are each found with their clause and page."""
        facts = {fact.key: fact for fact in reader.read(CONSTITUTION).facts}
        self.assertEqual((facts["board_min"].value, facts["board_min"].clause, facts["board_min"].page), ("3", "3", 2))
        self.assertEqual((facts["board_max"].value, facts["board_max"].clause), ("9", "3"))
        self.assertEqual((facts["chosen_by_members"].value, facts["chosen_by_members"].clause), ("The members", "3"))
        self.assertIn("three years", facts["term"].value)
        self.assertEqual((facts["quorum"].clause, facts["resignation_notice"].clause, facts["amendment"].clause),
                         ("4", "4", "5"))
        self.assertEqual(facts["date"].value, "4 March 2019")
        self.assertEqual(facts["board_min"].quote, "(1) There must be at least three charity trustees.")

    def test_a_share_of_all_the_trustees_is_a_majority_and_a_quorum_or_retirement_is_not(self):
        """Direction 174: "passed by two-thirds of all the trustees" is found with what it is counted from, without
        the word "majority". Trustees who retire, and a quorum, are not read as a majority. It is for resolutions in writing, so it is asked."""
        majorities = [(fact.read_as, fact.clause) for fact in reader.read(SHARES).facts if fact.key == "majority"]
        self.assertEqual(majorities, [("two-thirds of all the trustees", "3")])

    def test_a_word_file_with_articles_in_roman_numerals(self):
        """A Word file headed "Article I", "Article II" gives those clauses, and says it has no page numbers."""
        reading = reader.read(word([
            "Bylaws of the Harbour Choir", "Article I - Name", "The name of the society is the Harbour Choir.",
            "Article II - Directors", "Section 1. The board shall consist of not fewer than five directors.",
            "Section 2. Each director shall hold office for a term of two years."]))
        self.assertEqual([(c.number, c.heading, c.page) for c in reading.clauses],
                         [("Article I", "Name", None), ("Article II", "Directors", None)])
        self.assertIn("Section 2. Each director shall hold office for a term of two years.", reading.clauses[1].words)
        self.assertIn("A Word file does not say which page a clause is on.", reading.could_not)

    def test_a_file_it_cannot_read_is_refused_in_one_plain_sentence(self):
        """A scan, a locked file, a damaged file, another kind of file and an oversize file each get their own sentence."""
        from pypdf import PdfWriter
        blank, locked = io.BytesIO(), io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.write(blank)
        writer.encrypt("a test password", algorithm="RC4-128")
        writer.write(locked)
        cases = (("SCAN", blank.getvalue()), ("PASSWORD", locked.getvalue()), ("DAMAGED", b"%PDF-1.4\nnothing more"),
                 ("NOT_A_DOCUMENT", b"Dear trustees, the constitution is attached."),
                 ("TOO_LARGE", b"%PDF-1.4\n" + b" " * reader.MAX_BYTES))
        for code, data in cases:
            with self.subTest(code), self.assertRaises(reader.Refused) as refused:
                reader.read(data)
            self.assertEqual(refused.exception.code, code)
        self.assertEqual(reader.REFUSALS["SCAN"],
                         "This file is a picture of the page, so INTEVIA cannot read its words.")

    def test_a_doubtful_clause_says_so_and_nothing_is_invented(self):
        """Where a number is skipped the next clause says so, and a numbered sentence is never taken for a heading."""
        reading = reader.read(pdf([[
            "Rules of the Allotment Society", "1 Name", "The society is the Allotment Society.",
            "2 Committee", "The committee may do the following.", "3. It may let plots to members.",
            "4. It may set the rent each year.", "4 Money", "The treasurer keeps the accounts of the society."]]))
        self.assertEqual([c.number for c in reading.clauses], ["1", "2", "4"])
        self.assertIn("3. It may let plots to members.", reading.clauses[1].words)
        self.assertTrue(any("jumps from 2 to 4" in note for note in reading.clauses[2].unsure))

    def test_a_sentence_that_begins_section_is_not_a_new_clause(self):
        """In a file that numbers its clauses plainly, "Section 185 to 188 of the Act" stays inside its clause."""
        clauses = reader.read(ELM_ROAD).clauses
        self.assertEqual([c.number for c in clauses], ["1", "2", "3", "4", "5", "6", "7"])
        self.assertIn("(2) Section 185 to 188 of the Charities Act 2011 apply to the charity.", clauses[2].words)

    def test_a_long_heading_is_still_a_heading(self):
        """A heading of seventeen words is kept whole, and the words under it stay under it."""
        clause = reader.read(ELM_ROAD).clauses[5]
        self.assertEqual(clause.heading,
                         "Liability of members to contribute to the assets of the charity if it is wound up")
        self.assertEqual(clause.words, "No member is liable to contribute to the assets of the charity.")

    def test_the_boards_size_is_read_only_from_the_clause_on_trustees(self):
        """"Not more than 15 months", "four terms" and a quorum of three are not the Board; "two nor more than nine" is."""
        for template in (england_and_wales(), None):
            with self.subTest(template="England and Wales" if template else "Somewhere else"):
                board = [(fact.key, fact.value, fact.clause) for fact in reader.read(ELM_ROAD, template).facts
                         if fact.key.startswith("board_")]
                self.assertEqual(board, [("board_min", "2", "4"), ("board_max", "9", "4")])

    def test_a_title_on_two_lines_and_the_charitys_own_name(self):
        """The title is read across its two lines, and the charity's name is taken from clause 1 with its source."""
        reading = reader.read(ELM_ROAD, england_and_wales())
        self.assertEqual(reading.title, "Constitution of the Elm Road Youth Club")
        name = next(fact for fact in reading.facts if fact.key == "charity_name")
        self.assertEqual((name.value, name.clause, name.page), ("Elm Road Youth Club", "1", 1))
        self.assertEqual([c.kind for c in reading.clauses][:4], ["name", "objects", "general_meetings", "trustees"])
