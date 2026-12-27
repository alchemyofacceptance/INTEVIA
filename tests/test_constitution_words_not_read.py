"""What the constitution reader did not read is said, a split takes its rules, and no link leads nowhere (direction 212).

Every document here is made up, for the invented Larch Hill Garden Club."""

import io
from unittest import TestCase

from django.test import TransactionTestCase, override_settings
from django.utils.html import escape

from core import models
from core.founding import constitution_import
from src.intevia.services import constitution_reader as reader
from tests import test_constitution_import as pages
from tests.test_constitution_reader import pdf, word

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
OPENING = ["Constitution of the Larch Hill Garden Club", "1 Name", "The name of the charity is Larch Hill Garden Club."]


def run(words):
    return f'<w:r><w:t xml:space="preserve">{words}</w:t></w:r>'


def control(held, about=""):
    return f"<w:sdt><w:sdtPr>{about}</w:sdtPr><w:sdtContent>{held}</w:sdtContent></w:sdt>"


def larch_hill(*blocks, notes=()):
    """The opening paragraphs, then these blocks of Word's own XML, with any notes in their own parts."""
    import docx
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.oxml import parse_xml
    document = docx.Document(io.BytesIO(word(OPENING)))
    body = document.element.body
    for block in blocks:
        # Read inside a paragraph that names Word's own XML, then stood before the page's settings, in order.
        body.insert(len(body) - 1, parse_xml(f"<w:body {W}>{block}</w:body>")[0])
    for kind, told in notes:
        one = kind[:-1]
        rows = f'<w:{one} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{one}>' + "".join(
            f'<w:{one} w:id="{at}"><w:p>{run(words)}</w:p></w:{one}>' for at, words in enumerate(told, 1))
        document.part.relate_to(Part(
            PackURI(f"/word/{kind}.xml"), f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml",
            f"<w:{kind} {W}>{rows}</w:{kind}>".encode(), document.part.package),
            f"http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}")
    held = io.BytesIO()
    document.save(held)
    return held.getvalue()


BOX = ('<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
       '<mc:Choice Requires="wps"><w:txbxContent><w:p>{0}</w:p></w:txbxContent></mc:Choice>'
       '<mc:Fallback><w:txbxContent><w:p>{0}</w:p></w:txbxContent></mc:Fallback>'
       "</mc:AlternateContent></w:r></w:p>")


class WhatWasNotReadTests(TestCase):
    def test_the_words_inside_a_word_files_content_controls_are_read_in_their_place(self):
        """TAR-1: direction 212. A clause and a number that stand in content controls come back in order. Word's own
        contents list and a prompt nobody filled in are left out, and each is said."""
        contents = '<w:docPartObj><w:docPartGallery w:val="Table of Contents"/></w:docPartObj>'
        reading = reader.read(larch_hill(
            control(f"<w:p>{run('1 Name 2')}</w:p><w:p>{run('2 Objects 2')}</w:p>", contents),
            control(f"<w:p>{run('2 Objects')}</w:p><w:p>{run('The object is to teach gardening.')}</w:p>"),
            f"<w:p>{run('3 Charity trustees')}</w:p>",
            f"<w:p>{run('There must be at least ')}{control(run('four'))}{run(' charity trustees.')}</w:p>",
            f"<w:p>{run('The trustees meet in Larch Hill.')}{control(run('Click here to enter text.'), '<w:showingPlcHdr/>')}</w:p>"))
        self.assertEqual([(one.number, one.heading) for one in reading.clauses],
                         [("1", "Name"), ("2", "Objects"), ("3", "Charity trustees")])
        self.assertEqual(reading.clauses[1].words, "The object is to teach gardening.")
        self.assertEqual(reading.clauses[2].words,
                         "There must be at least four charity trustees.\nThe trustees meet in Larch Hill.")
        self.assertEqual([fact.read_as for fact in reading.facts if fact.key == "board_min"], ["4"])
        self.assertIn("INTEVIA left out the contents list that Word made.", reading.could_not)
        self.assertIn("This file has 1 place to fill in that nobody filled in, and INTEVIA left out the prompt Word shows there.",
                      reading.could_not)

    def test_a_custom_xml_wrapper_loses_neither_a_word_nor_the_last_clause(self):
        """Word may wrap ordinary paragraphs or runs in a custom XML element. Their text belongs in the copy."""
        def wrapped(held):
            return '<w:customXml w:element="clause">' + held + '</w:customXml>'

        reading = reader.read(larch_hill(
            f"<w:p>{run('2 Meetings')}</w:p>",
            f"<w:p>{run('The trustees shall ')}{wrapped(run('not'))}{run(' meet each month.')}</w:p>",
            wrapped(f"<w:p>{run('3 Dissolution')}</w:p>"
                    f"<w:p>{run('The remaining property shall go to another charity.')}</w:p>")))
        self.assertEqual([(clause.number, clause.heading, clause.words) for clause in reading.clauses], [
            ("1", "Name", "The name of the charity is Larch Hill Garden Club."),
            ("2", "Meetings", "The trustees shall not meet each month."),
            ("3", "Dissolution", "The remaining property shall go to another charity."),
        ])

    def test_a_heading_too_long_for_the_copy_loses_no_words(self):
        """A styled heading of more than 300 characters, which the copy cannot hold, stands whole in the words of its clause."""
        import docx
        heading = "Long heading " + ("describing the terms of the instrument " * 10) + "and no voting"
        document = docx.Document(io.BytesIO(word(OPENING)))
        document.add_heading("2 " + heading, 2)
        document.add_paragraph("The trustees may meet.")
        document.add_heading("3 Quorum", 2)
        document.add_paragraph("Three trustees form a quorum.")
        held = io.BytesIO()
        document.save(held)
        reading = reader.read(held.getvalue())
        second = reading.clauses[1]
        self.assertEqual(second.number, "2")
        self.assertEqual(second.heading, "")
        self.assertEqual(second.words, "2 " + heading + "\nThe trustees may meet.")
        self.assertEqual(second.section, "2 " + heading)
        self.assertEqual((reading.clauses[2].heading, reading.clauses[2].words),
                         ("Quorum", "Three trustees form a quorum."))

    def test_words_under_tracked_changes_smart_tags_and_fields_are_read_in_their_place(self):
        """Direction 213, box 3. An amended constitution saved with its changes still tracked keeps its amendments:
        words added are read where they stand, words struck out are not, and one sentence says so."""
        def ins(held):
            return f'<w:ins w:id="1" w:author="A trustee">{held}</w:ins>'
        gone = '<w:del w:id="2" w:author="A trustee"><w:r><w:delText xml:space="preserve">{} </w:delText></w:r></w:del>'
        reading = reader.read(larch_hill(
            f"<w:p>{run('2 Charity trustees')}</w:p>",
            f"<w:p>{run('There must be at least ')}{gone.format('three')}{ins(run('four '))}{run('charity trustees.')}</w:p>",
            f"<w:p>{run('They meet in ')}<w:smartTag w:uri=\"u\" w:element=\"place\">{run('Larch Hill')}</w:smartTag>{run('.')}</w:p>",
            f"<w:p>{run('They report by ')}<w:fldSimple w:instr=\"REF day\">{run('5 March')}</w:fldSimple>{run('.')}</w:p>",
            f"<w:p>{gone.format('They serve for life.')}</w:p>",
            ins(f"<w:p>{run('3 Quorum')}</w:p>"), ins(f"<w:p>{run('Three trustees are a quorum.')}</w:p>")))
        self.assertEqual([(one.number, one.heading) for one in reading.clauses],
                         [("1", "Name"), ("2", "Charity trustees"), ("3", "Quorum")])
        self.assertEqual(reading.clauses[1].words, "There must be at least four charity trustees.\n"
                                                   "They meet in Larch Hill.\nThey report by 5 March.")
        self.assertEqual(reading.clauses[2].words, "Three trustees are a quorum.")
        self.assertEqual([fact.read_as for fact in reading.facts if fact.key == "board_min"], ["4"])
        said = ("This file had tracked changes, and INTEVIA read it as if each one had been accepted: "
                "words added are in, and words struck out are left out.")
        self.assertEqual(reading.could_not.count(said), 1)
        self.assertNotIn(said, reader.read(larch_hill()).could_not)

    def test_a_number_nobody_sees_in_word_is_never_joined_to_the_one_that_is_seen(self):
        """Commission 214. A field inside another field's code, a number with a line through it, and a hidden one each
        stood before the 4, and the smallest Board was read as 34. A mark that comes from a style counts too."""
        def field(kind):
            return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'
        code = '<w:r><w:instrText xml:space="preserve"> IF </w:instrText></w:r>'
        nested = (field("begin") + code + field("begin") + code + field("separate") + run("3") + field("end") + code
                  + field("separate") + run("4") + field("end"))
        struck, hidden = "have a line through them", "hidden words"
        for held, said in ((nested, None), ("<w:strike/>", struck), ("<w:dstrike/>", struck), ("<w:vanish/>", hidden)):
            words = held if said is None else f"<w:r><w:rPr>{held}</w:rPr><w:t>3</w:t></w:r>{run('4')}"
            with self.subTest(held=held[:12]):
                reading = reader.read(larch_hill(
                    f"<w:p>{run('2 Charity trustees')}</w:p>",
                    f"<w:p>{run('There must be at least ')}{words}{run(' charity trustees.')}</w:p>",
                    f"<w:p>{run('They meet in May.')}</w:p>"))
                self.assertEqual(reading.clauses[1].words, "There must be at least 4 charity trustees.\nThey meet in May.")
                self.assertEqual([fact.value for fact in reading.facts if fact.key == "board_min"], ["4"])
                self.assertEqual(said is None or said in " ".join(reading.could_not), True)

    def test_a_style_strikes_words_out_and_a_field_with_no_end_loses_nothing(self):
        """The line may come from the paragraph's style and be taken off again by the words' own mark."""
        import docx
        from docx.enum.style import WD_STYLE_TYPE
        document = docx.Document(io.BytesIO(word(OPENING + ["2 Charity trustees"])))
        document.styles.add_style("Gone", WD_STYLE_TYPE.PARAGRAPH).font.strike = True
        paragraph = document.add_paragraph(style="Gone")
        paragraph.add_run("They serve for life.")
        paragraph.add_run("They serve for three years.").font.strike = False
        held = io.BytesIO()
        document.save(held)
        self.assertEqual(reader.read(held.getvalue()).clauses[1].words, "They serve for three years.")
        begun = '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        for field in (begun, begun + '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'):
            reading = reader.read(larch_hill(f"<w:p>{run('2 Quorum')}{field}</w:p>", f"<w:p>{run('Three trustees are a quorum.')}</w:p>"))
            self.assertEqual(reading.clauses[1].words, "Three trustees are a quorum.")
            self.assertIn("a field in it has no end", " ".join(reading.could_not))

    def test_a_line_through_words_that_a_style_takes_off_again_loses_no_word(self):
        """Commission 215. The paragraph's style strikes words out and the letters' style says they are not: "not" was dropped,
        and the rule was reversed. For the single line and for hidden words programs differ, so the words stay and it is said."""
        import docx
        from docx.enum.style import WD_STYLE_TYPE
        for mark, sure in (("double_strike", True), ("strike", False), ("hidden", False)):
            with self.subTest(mark=mark):
                document = docx.Document(io.BytesIO(word(OPENING + ["2 The Chair"])))
                setattr(document.styles.add_style("Gone", WD_STYLE_TYPE.PARAGRAPH).font, mark, True)
                setattr(document.styles.add_style("Kept", WD_STYLE_TYPE.CHARACTER).font, mark, False)
                paragraph = document.add_paragraph(style="Gone")
                for words in ("The Chair may ", "not", " vote."):
                    paragraph.add_run(words, style="Kept")
                held = io.BytesIO()
                document.save(held)
                reading = reader.read(held.getvalue())
                self.assertEqual(reading.clauses[1].words, "The Chair may not vote.")
                self.assertEqual("could not tell whether some words" in " ".join(reading.could_not), not sure)

    def test_text_boxes_footnotes_and_endnotes_with_words_are_said(self):
        """TAR-1: direction 212. Two text boxes, one footnote and two endnotes are each named once. A file with none
        of them, or with only Word's empty ones, says nothing of them."""
        said = reader.read(larch_hill(BOX.format(run("Adopted by the members.")), BOX.format(run("Page one of two.")),
                                      BOX.format(""), notes=(("footnotes", ["Amended in 2020."]),
                                                             ("endnotes", ["See the Act.", "And the rules."])))).could_not
        for sentence in ("INTEVIA did not read the words inside 2 text boxes.", "INTEVIA did not read the words of 1 footnote.",
                         "INTEVIA did not read the words of 2 endnotes."):
            self.assertIn(sentence, said)
        plain = " ".join(reader.read(larch_hill(notes=(("footnotes", []),))).could_not)
        self.assertNotRegex(plain, "text box|footnote|endnote")

    def test_pages_with_no_words_are_named(self):
        """TAR-1: direction 212. Pages 2 and 4 of five hold no words, as a photograph of a page does: both are named."""
        lines = [*OPENING, "The club was formed by its neighbours to share what they grow."]
        said = reader.read(pdf([lines, [], ["2 Objects", "The object is to teach gardening to all who ask."], ["4"],
                                ["3 Meetings", "The trustees meet at least four times in each year."]])).could_not
        self.assertIn("INTEVIA found no words on pages 2 and 4, which may be pictures of the page.", said)
        self.assertNotIn("no words on page", " ".join(reader.read(pdf([lines])).could_not))

    def test_a_clause_number_that_is_skipped_is_named(self):
        """TAR-1: direction 212. Each number the clauses pass over is named, in the document's own way of numbering."""
        def said(*headings):
            return [line for line in reader.read(pdf([[OPENING[0], *(line for heading in headings for line in (
                heading, "These are the words of the clause, for the club."))]])).could_not if "clause numbers" in line]
        self.assertEqual(said("1 Name", "2 Objects", "4 Money"),
                         ["The clause numbers go from 2 to 4, and INTEVIA did not find clause 3."])
        self.assertEqual(said("Article II - Objects", "Article III - Money", "Article IV - Changes"),
                         ["The clause numbers start at II, and INTEVIA did not find Article I."])
        # Several gaps are one line, and not a line for each (W29-37).
        self.assertEqual(said("1 Name", "2 Objects", "4 Money", "8 Changes"),
                         ["INTEVIA did not find 4 of the clause numbers: 3 and 5 to 7."])
        self.assertEqual(said("Article II - Objects", "Article III - Money", "Article V - Changes"),
                         ["INTEVIA did not find 2 of the clause numbers: I and IV."])
        self.assertEqual(said("1 Name", "2 Objects", "3 Money"), [])


@override_settings(ALLOWED_HOSTS=["testserver"])
class CheckYourConstitutionTests(TransactionTestCase):
    MEETINGS = pdf([[*OPENING, "2 Charity trustees", "(1) There must be at least three charity trustees.",
                     "(2) The maximum number of charity trustees is nine.", "(3) The quorum is four charity trustees.",
                     "5 Changes", "The members may change the rules of the club at any general meeting."]])

    def rows(self, number):
        return models.ConstitutionFact.objects.filter(reading__living_organism=self.lo, clause__number=number)

    def test_what_was_not_read_is_said_before_the_check_and_before_the_approval(self):
        """TAR-1: direction 212. The same sentence stands on "Check your constitution" and on the approval page."""
        self.send(self.MEETINGS)
        for name in ("founding-constitution-list", "founding-constitution-approve"):
            with self.subTest(name):
                self.assertContains(self.client.get(self.address(name)),
                                    "The clause numbers go from 2 to 5, and INTEVIA did not find clauses 3 and 4.")

    def test_a_split_takes_each_rule_to_the_clause_that_holds_its_words(self):
        """TAR-1: direction 212. The founder corrects the quorum and splits the clause before the largest Board: the
        smallest Board stays with clause 2, and the largest Board and the quorum go to clause 3, to be answered there."""
        self.send(self.MEETINGS, place="ELSEWHERE")  # Read by its numbers and headings, the quorum with them.
        clause = models.ConstitutionClause.objects.get(reading__living_organism=self.lo, number="2")
        page = self.address("founding-constitution-clause", clause.position)
        self.client.post(page, {
            "number": "2", "heading": clause.heading, **self.shown(page), **{f"fact-{fact.pk}": "yes" if fact.found else "none" for fact in clause.facts.all()},
            "words": clause.words.replace("The quorum is four charity trustees.", "The quorum is five of the charity trustees.")})
        split = self.address("founding-constitution-divide", clause.position, "split")
        self.client.post(split, {"at": "1", "named": "1", "number-1": "3", "heading-1": "Meetings", **self.shown(split)})
        self.assertEqual(sorted(self.rows("2").values_list("key", flat=True)), ["board_min"])
        self.assertEqual(sorted(self.rows("3").values_list("key", flat=True)), ["board_max", "quorum"])
        second = self.client.get(self.address("founding-constitution-clause", clause.position + 1))
        self.assertContains(second, "Largest Board")
        self.assertNotContains(second, "Smallest Board")

    def test_the_birth_page_offers_a_correction_only_where_one_can_be_made(self):
        """TAR-1: direction 212. With the copy approved, the Birth page has no link that leads back with no word, and says
        who puts a copied word right after Birth. With a copy still open, its link opens the list."""
        self.send(self.MEETINGS)
        self.check_all()
        self.approve()
        birth = self.address("founding-birth")
        self.germinate(title="Constitution of the Larch Hill Garden Club", date="2021-05-02")
        born = self.client.get(birth)
        self.assertNotContains(born, "Correct what INTEVIA read")
        self.assertContains(born, escape(constitution_import.PUT_RIGHT_LATER))
        models.ConstitutionImport.objects.filter(living_organism=self.lo).update(
            approved_at=None, approved_by=None, statement="")
        still_open = self.client.get(birth)
        self.assertContains(still_open, "Correct what INTEVIA read")
        self.assertNotContains(still_open, escape(constitution_import.PUT_RIGHT_LATER))
        self.assertEqual(self.client.get(self.list).status_code, 200)


for _name in ("setUp", "send", "shown", "address", "check_all", "approve", "germinate"):
    setattr(CheckYourConstitutionTests, _name, getattr(pages.ConstitutionImportTests, _name))
