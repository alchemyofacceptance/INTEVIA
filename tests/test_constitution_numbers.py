"""The numbers INTEVIA acts on, read from the sentence that sets them (direction 222, box 1). Every clause here is made up."""

from datetime import date
from types import SimpleNamespace
from unittest import TestCase

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import corrected_rules, models, voting_rules
from core.founding import constitution_import
from src.intevia.services import constitution_reader as reader
from tests.test_constitution_reader import england_and_wales, pdf
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_germinate import germinating

TITLE = ["Constitution of Thistle Bank Garden Trust", "Adopted on 3 June 2022"]
MODEL = pdf([[*TITLE,
    "1 Name", "The name of the charity is Thistle Bank Garden Trust.",
    "2 General meetings of members", "(1) The trustees must call a general meeting if at least 10% of the members request it.",
    "(2) No business is done at a general meeting unless a quorum is present. If a quorum is not present within 15 minutes",
    "the meeting is closed. The quorum for general meetings is twelve members.",
    "(3) A general meeting may be called by shorter notice if a majority of the members agree.",
    "(4) A resolution is passed by a simple majority of votes cast at the meeting.",
    "(5) If the votes are equal, the chair of the meeting has no casting vote.",
    "3 Charity trustees", "(1) There must be at least [five] charity trustees.",
    "(2) The maximum number of charity trustees is 1215. The trustees may not appoint any charity trustee above it.",
    "4 Appointment of trustees", "(1) The trustees are elected by the members at the annual general meeting.",
    "(2) The members or the charity trustees may at any time appoint a new charity trustee to fill a vacancy.",
    "5 Meetings of the charity trustees", "(1) No decision shall be taken at a meeting unless a quorum is present. The quorum is",
    "[three] charity trustees, or the number nearest to one third of the total number of charity trustees, whichever is greater.",
    "(2) Questions arising at a meeting shall be decided by a majority of those eligible to vote.",
    "(3) In the case of an equality of votes, the person who chairs the meeting has a second or casting vote.",
    "6 Changing this constitution", "This constitution may be changed by 75% of the votes cast at a general meeting.",
]])


def one_clause(heading, *words, template=None):
    clause = reader.Clause("1", heading, 1, "\n".join(words))
    facts, unplaced = reader._facts("", "", [clause], template)
    return clause, facts, unplaced


def found(facts, key):
    return [(fact.label, fact.value) for fact in facts if fact.key == key and fact.value]


class NumbersFromTheSentenceThatSetsThem(TestCase):
    def setUp(self):
        self.facts = reader.read(MODEL, england_and_wales()).facts

    def at(self, key, clause):
        return [fact for fact in self.facts if fact.key == key and fact.clause == clause]

    def test_the_quorum_is_the_sentence_that_sets_it(self):
        """ "Unless a quorum is present" sets nothing; the next sentence does, for members and for trustees, and
        INTEVIA then reads the trustees' one whole, brackets and all."""
        members, trustees = self.at("quorum", "2"), self.at("quorum", "5")
        self.assertEqual([(fact.label, fact.value) for fact in members],
                         [("Quorum at members' meetings", "The quorum for general meetings is twelve members.")])
        self.assertEqual([fact.label for fact in trustees], ["Quorum at Board meetings"])
        self.assertTrue(trustees[0].value.startswith("The quorum is [three] charity trustees"))
        setting, why = voting_rules._quorum(trustees[0].value)
        self.assertEqual((setting["quorum_value"], setting["share"]["quorum_share_rounding"], why), (3, "NEAREST", ""))

    def test_a_heading_is_known_by_its_meaning(self):
        """One "the" more, or "Changing" for "Amendment of", loses no clause; the trustees' clause is not the same as their meetings."""
        kinds = {}
        for heading in ("Meetings of the charity trustees", "Trustees' meetings", "Changing this constitution",
                        "Alterations to the rules", "The Trustees", "Charity Trustees' Meetings", "Rules", "Meetings"):
            clause = reader.Clause("1", heading, 1, "Words.")
            reader._kinds([clause], england_and_wales())
            kinds[heading] = clause.kind
        self.assertEqual(kinds, {
            "Meetings of the charity trustees": "trustees_meetings", "Trustees' meetings": "trustees_meetings",
            "Changing this constitution": "amendment", "Alterations to the rules": "amendment", "The Trustees": "trustees",
            "Charity Trustees' Meetings": "trustees_meetings", "Rules": "rules", "Meetings": ""})

    def test_each_body_keeps_its_own_majority_and_casting_vote(self):
        """The trustees' majority comes from their meetings clause; a request by 10% and shorter notice are no majority."""
        self.assertEqual([(fact.label, fact.value) for fact in self.at("majority", "2") + self.at("majority", "5")], [
            ("How the members decide", "simple majority of votes cast at the meeting"),
            ("How the Board decides", "a majority of those eligible to vote")])
        self.assertEqual([(fact.label, fact.value) for fact in self.at("casting_vote", "2") + self.at("casting_vote", "5")], [
            ("If the votes are equal at a members' meeting", "nobody has a casting vote"),
            ("If the votes are equal at a Board meeting", "whoever chairs the meeting has a casting vote")])
        self.assertEqual([fact.value for fact in self.at("majority", "6")], ["75% of the votes cast"])

    def test_one_clause_on_both_kinds_of_meeting_lends_neither_number_to_the_other(self):
        """A clause headed "Meetings" gives two quorums, each to its own body, and a third for one body is said to be doubtful."""
        clause, facts, _ = one_clause("Meetings of trustees and members", "The quorum at a general meeting is ten members.",
                                      "The quorum at a trustees' meeting is four trustees.")
        self.assertEqual(found(facts, "quorum"), [
            ("Quorum at members' meetings", "The quorum at a general meeting is ten members."),
            ("Quorum at Board meetings", "The quorum at a trustees' meeting is four trustees.")])
        for fact, body in zip([fact for fact in facts if fact.key == "quorum"], ("MEMBERS", "BOARD")):
            told = SimpleNamespace(label=fact.label, quote=fact.quote, found=fact.value, entered="", clause=clause)
            self.assertEqual(voting_rules._body(told), (body, True))
        clause, _, _ = one_clause("Board meetings", "The quorum is four trustees.", "The quorum for urgent business is two trustees.")
        self.assertTrue(any("more than one sentence" in note for note in clause.unsure))

    def test_whose_rule_it_is_stays_open_where_nothing_says(self):
        """With no word for whose meeting it is, INTEVIA takes no side, and the founder is asked at Step 3 as before."""
        clause, facts, _ = one_clause("Meetings", "The quorum is five.")
        self.assertEqual(found(facts, "quorum"), [("Quorum at a meeting", "The quorum is five.")])
        told = SimpleNamespace(label="Quorum at a meeting", quote="The quorum is five.", found="The quorum is five.", entered="", clause=clause)
        self.assertEqual(voting_rules._body(told), ("BOARD", False))

    def test_sentences_that_speak_of_a_quorum_and_set_none(self):
        """Being present, being counted, ceasing, resigning and adjourning are not the rule, alone or before it."""
        for sentence in ("If a quorum is not present within 15 minutes the meeting is closed.",
                         "A trustee is not counted in the quorum when 2 trustees have an interest.",
                         "If at any time a quorum ceases to be present, the 3 trustees left may only talk.",
                         "At an adjourned meeting the two members present are a quorum.",
                         "A trustee may resign if enough trustees remain to form a quorum for meetings."):
            with self.subTest(sentence):
                self.assertEqual(reader.quorum_sentences([sentence]), [])
        for sentence in ("Four trustees form a quorum.", "Quorum: 5 trustees.", "The quorum shall be one half of the trustees.",
                         "At least three trustees must be present to decide."):
            with self.subTest(sentence):
                self.assertEqual(reader.quorum_sentences(["No vote is taken unless a quorum is present.", sentence]), [sentence])

    def test_a_number_that_cannot_be_right_is_shown_and_never_offered(self):
        """1215 trustees, a largest Board below the smallest, and "twelve (15)" are kept as read, with nothing found."""
        size = self.at("board_max", "3")
        self.assertEqual([(fact.value, fact.read_as) for fact in size], [("", "1215")])
        self.assertIn("1215", size[0].quote)
        _, facts, _ = one_clause("Trustees", "There must be at least nine trustees.", "There must be no more than six trustees.")
        self.assertEqual([(fact.key, fact.value, fact.read_as) for fact in facts if fact.key.startswith("board")],
                         [("board_min", "", "9"), ("board_max", "", "6")])
        _, facts, _ = one_clause("Trustees", "The maximum number of trustees is twelve (15).")
        self.assertEqual([(fact.value, fact.read_as) for fact in facts if fact.key == "board_max"], [("", "12")])

    def test_something_usual_that_is_missing_is_said_where_it_would_stand(self):
        """A trustees' clause with no largest Board holds a place for it; with no clause for a thing, the list says its name."""
        _, facts, unplaced = one_clause("Charity trustees", "There must be at least four charity trustees.", template=england_and_wales())
        missing = [(fact.key, fact.label, fact.value, fact.read_as, fact.at) for fact in facts if not fact.value]
        self.assertEqual(missing, [("board_max", "Largest Board", "", "", 0)])
        self.assertEqual(unplaced, ["Quorum at Board meetings", "How the Board decides"])

    def test_brackets_are_read_and_said(self):
        """[five] is five, and the clause says that brackets may be blanks from a template."""
        reading = reader.read(MODEL, england_and_wales())
        self.assertEqual([fact.value for fact in reading.facts if fact.key == "board_min"], ["5"])
        self.assertEqual([clause.number for clause in reading.clauses if reader.BRACKETS in clause.unsure], ["3", "5"])

    def test_members_or_trustees_and_yearly_or_between_meetings(self):
        """Both may fill a vacancy, the members elect yearly, and "may not appoint" chooses nobody."""
        self.assertEqual([(fact.label, fact.value) for fact in self.at("chosen_by_members", "4") + self.at("vacancy", "4")], [
            ("Who elects trustees at the yearly meeting", "The members"),
            ("Who fills a vacancy between yearly meetings", "The members or the trustees")])
        self.assertEqual(self.at("vacancy", "3") + self.at("chosen_by_trustees", "3"), [])

    def test_a_clause_that_is_one_sentence_in_its_heading_still_tells(self):
        """Where the whole sentence became the heading, the quorum in it is found."""
        _, facts, _ = one_clause("The quorum for meetings of the Board is seven trustees, present in person")
        self.assertEqual([label for label, _ in found(facts, "quorum")], ["Quorum at Board meetings"])

    def test_a_corrected_clause_gives_the_sentence_that_was_corrected(self):
        """After Birth: the right words hold "a quorum is present" first and two majorities; each fact takes its own sentence."""
        right = ("No decision is taken unless a quorum is present. The quorum is four trustees. Questions are decided by a "
                 "majority of the votes cast. A decision in writing is agreed by two-thirds of all the trustees.")
        clause = SimpleNamespace(number="6", heading="Meetings of trustees")
        for key, quote, said in (("quorum", "The quorum is three trustees.", "The quorum is four trustees."),
                                 ("majority", "A decision in writing is agreed by three-quarters of all the trustees.",
                                  "two-thirds of all the trustees")):
            fact = SimpleNamespace(pk=1, key=key, label="", found=quote, entered="", confirmed=True, quote=quote, clause=clause)
            with self.subTest(key):
                now, touched = corrected_rules._corrected_fact(fact, [{"entered": quote, "right": right}])
                self.assertEqual((now.found, touched), (said, True))


@override_settings(ALLOWED_HOSTS=["testserver"])
class NumbersOnTheClausePage(TransactionTestCase):
    def test_a_doubtful_number_is_asked_and_cannot_be_agreed_to(self):
        """The page shows 1215 as read with no "yes"; "yes" is refused, 15 is kept, and Germinate would be filled with 15."""
        person, terms = founder_with_terms()
        organisation = germinating(person, terms)
        client = ready_client(self, person)
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES", version=1, defaults=dict(
            label="England and Wales", in_effect_from=date(2026, 1, 1), offered=True, content=england_and_wales()))
        client.post(reverse("founding-constitution", args=[organisation.organism_id]), {
            "place": "ENGLAND_AND_WALES", "file": SimpleUploadedFile("c.pdf", MODEL, "application/pdf")})
        clause = models.ConstitutionClause.objects.get(reading__living_organism=organisation, number="3")
        least, most = clause.facts.get(key="board_min"), clause.facts.get(key="board_max")
        self.assertEqual((most.found, most.read_as), ("", "1215"))
        address = reverse("founding-constitution-clause", args=[organisation.organism_id, clause.position])
        page = client.get(address)
        self.assertContains(page, "INTEVIA read <strong>1215</strong>. That looks wrong, so INTEVIA has not used it.")
        self.assertNotContains(page, f'name="fact-{most.pk}" value="yes"')
        sent = {"number": "3", "heading": clause.heading, "words": clause.words, "shown": page.context["shown"], f"fact-{least.pk}": "yes"}
        self.assertContains(client.post(address, {**sent, f"fact-{most.pk}": "yes"}), "Answer each thing", status_code=400)
        self.assertEqual(client.post(address, {**sent, f"entered-{most.pk}": "15"}).status_code, 302)
        most.refresh_from_db()
        self.assertEqual((most.confirmed, most.entered), (False, "15"))
        models.ConstitutionImport.objects.update(approved_at="2026-12-25T12:00Z", approved_by=person)
        answers, _ = constitution_import.filled(organisation)
        self.assertEqual((answers["smallest"], answers["seats"]), ("5", "15"))
