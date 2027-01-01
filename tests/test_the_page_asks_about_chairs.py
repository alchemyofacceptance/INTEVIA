"""The Board's page asks whether a committee's chair must be a trustee, and the whole road is walked by the pages alone (direction 322)."""
import re
from html import unescape
from threading import Barrier, Thread
from urllib.parse import parse_qs, urljoin, urlparse
from uuid import uuid4

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models
from src.intevia.services import circle_commands, discussion, law_acts
from tests import committee_support
from tests import test_are_you_yourself_on_that_board as asked
from tests import test_founding_birth as births
from tests import test_law_acts as law
from tests import test_the_clerk_opens_the_board as clerks
from tests.s015_0021_support import register_test_learner
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import switch_voting_on

text = asked.text
QUESTION = "Must the chair of each committee be a trustee?"
OPEN = board_seats.OPEN_LINE
BIRTH = "Birth this organisation"


class Reader:
    """A person at a browser: they follow links and press buttons by the words they read, and nothing else is sent."""

    def __init__(self, client, at):
        self.client = client
        self.go(at)

    def _shown(self, response):
        self.response, self.page = response, Markup(response.content.decode())
        self.at = response.request["PATH_INFO"]
        return self

    def go(self, address):
        return self._shown(self.client.get(urljoin(getattr(self, "at", "/"), unescape(address)), follow=True))

    def follow(self, words):
        links = [a for a in self.page.select("a") if " ".join(a["text"].split()) == words]
        assert links, (words, self.at, text(self.response)[:3000])
        return self.go(links[0]["attrs"]["href"])

    def press(self, words, **typed):
        """Send the form of the button with these words as it stands on the page, with what the person typed or chose."""
        button = next((b for b in self.page.select("button") if " ".join(b["text"].split()) == words), None)
        assert button is not None, (words, self.at, text(self.response)[:3000])
        form = next(parent for parent in button["parents"] if parent["tag"] == "form")
        sent, names = {}, set()
        for field in self.page.select("input", within=form):
            made, kind = field["attrs"], field["attrs"].get("type", "text")
            names.add(made.get("name"))
            if made.get("name") and (kind not in ("radio", "checkbox") or "checked" in made):
                sent[made["name"]] = made.get("value", "on" if kind in ("radio", "checkbox") else "")
        for field in self.page.select("textarea", within=form):
            names.add(field["attrs"]["name"])
            sent[field["attrs"]["name"]] = field["text"].strip("\n")
        for field in self.page.select("select", within=form):
            if not field["attrs"].get("name"):
                continue  # The editor’s link pickers are not submitted controls.
            options = self.page.select("option", within=field)
            names.add(field["attrs"]["name"])
            if options:
                sent[field["attrs"]["name"]] = next((o for o in options if "selected" in o["attrs"]), options[0])["attrs"].get("value", "")
        assert set(typed) <= names, (set(typed) - names, names)
        if button["attrs"].get("name"):
            sent[button["attrs"]["name"]] = button["attrs"].get("value", "")
        address = urljoin(self.at, unescape(form["attrs"].get("action") or self.at))
        return self._shown(self.client.post(address, {**sent, **typed}, follow=True))

    @property
    def said(self):
        return text(self.response)


def board_page(lo):
    return reverse("circle_page", args=[lo.organism_id, board_seats._board(lo)["circle"].circle_uuid])


def record(lo):
    """How often the Board was opened, by whom, and the answer kept with it."""
    return [(row["who"], row["said"]) for row in discussion._rows(
        """SELECT e.enterer_identity_id AS who, substring(e.evidence_reference from '[|]cr:(.*)$') AS said
           FROM public.core_circlestateevent e JOIN public.core_circle c ON c.id=e.circle_id
           WHERE c.parent_organism_id=%s AND c.kind='GOVERNANCE' AND e.action='ACTIVATE'""", [lo.pk])]


def without_an_answer(**more):
    """An organisation whose Birth was not asked about chairs, as every organisation founded on the web."""
    return clerks.Clerk(birth_chair_choice=None, **more)


def law_that_says(law_class, required):
    """An Article or a Bylaw that states the rule, adopted by main's own command."""
    def adopt(lo, founder):
        document, _ = committee_support.first_version(founder, {"committees": {"chair_board_member": required}})
        done = law_acts.OrganismLawService().adopt_law(law.command(founder, law.adoption(lo, document, law_class)))
        assert done.status == "ADOPT", done.message
    return adopt


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheQuestionTests(TransactionTestCase):
    def test_the_chair_question_starts_blank_and_keeps_the_persons_answer(self):
        """No committee chair rule is chosen until the Coordinator gives an answer."""
        for chosen, kept, words in (({"chairs": "yes"}, "Y", "must be a trustee."), ({"chairs": "no"}, "N", "need not be a trustee.")):
            with self.subTest(kept):
                clerk = without_an_answer()
                here = Reader(clerk.client, board_page(clerk.lo))
                self.assertIn(QUESTION, here.said)
                self.assertEqual([(box["attrs"]["value"], "checked" in box["attrs"]) for box in here.page.select("input", name="chairs")],
                                 [("yes", False), ("no", False)])
                here.press("Open the Board", **chosen)
                self.assertIn(f"{OPEN} The chair of each committee {words}", here.said)
                self.assertNotIn(QUESTION, here.said)
                self.assertEqual(record(clerk.lo), [(clerk.person.pk, kept)])

    def test_it_is_asked_only_of_whoever_may_open_the_board_and_only_then(self):
        clerk = without_an_answer(voting=False)
        self.assertNotIn(QUESTION, Reader(clerk.client, board_page(clerk.lo)).said)
        switch_voting_on(clerk.client, clerk.lo)
        self.assertIn(QUESTION, Reader(clerk.client, board_page(clerk.lo)).said)
        self.assertNotIn(QUESTION, Reader(signed_in(clerk.trustees[0]), board_page(clerk.lo)).said)

    def test_no_answer_or_one_that_cannot_be_changes_nothing(self):
        clerk = without_an_answer()
        address = reverse("board_open", args=[clerk.lo.organism_id])
        for sent in ({}, {"chairs": ""}, {"chairs": "perhaps"}, {"chairs": "True"}, {"chairs": ["yes", "no"]}):
            with self.subTest(sent):
                said = text(clerk.client.post(address, sent, follow=True))
                self.assertIn(board_seats.CHAIRS_UNANSWERED, said)
                self.assertIn(QUESTION, said)
                self.assertEqual(clerk.recorded(), clerks.NOTHING)
        # Main's own command says the same in plain words, however it is reached.
        with self.assertRaisesMessage(circle_commands.CircleAccessRefused, "First say whether the chair of each committee must be a trustee"):
            clerk.activate()
        self.assertEqual(clerk.recorded(), clerks.NOTHING)

    def test_the_card_for_no_answer_has_each_sentence_in_a_line_of_its_own(self):
        """Direction 327. One sentence to a line in the card, and the question and its help stand the same way."""
        clerk = without_an_answer()
        page = Markup(clerk.client.post(reverse("board_open", args=[clerk.lo.organism_id]), {}, follow=True).content.decode())

        def lines(tag, within):
            return [" ".join(line["text"].split()) for line in page.select(tag, within=within)]
        card, = [aside for aside in page.select("aside", role="alert")]
        self.assertEqual(lines("p", card), ["The Board was not opened.",
                                            "First say whether the chair of each committee must be a trustee: Yes or No.",
                                            "Nothing has changed."])
        question, = page.select("fieldset")
        self.assertEqual(lines("strong", question), [QUESTION])
        self.assertEqual(lines("p", question), ["Yes: only a trustee may chair a committee.",
                                                "No: the chair may be somebody who is not a trustee.",
                                                "Your answer holds for all committees.",
                                                "If your constitution answers this, give its answer.",
                                                "INTEVIA has no page yet for changing it once the Board is open."])

    def test_an_article_or_a_bylaw_that_says_it_is_shown_and_nothing_is_asked(self):
        """The constitution governs (his ruling of 9 November). The page says what it says, and opens the Board by it."""
        for name, required, line in (("ARTICLE", True, "Your constitution says that the chair of each committee must be a trustee."),
                                     ("BYLAW", False, "A Bylaw of your organisation says that the chair of each committee need not be a trustee.")):
            with self.subTest(name):
                # The rule is adopted while the founder is the only member, as Birth records a constitution.
                clerk = without_an_answer(first=law_that_says(name, required))
                here = Reader(clerk.client, board_page(clerk.lo))
                self.assertNotIn(QUESTION, here.said)
                self.assertIn(line, here.said)
                read = Reader(clerk.client, board_page(clerk.lo)).follow("Read it in your constitution" if name == "ARTICLE" else "Read the Bylaw")
                self.assertEqual(read.response.status_code, 200)
                # A page opened before the rule was in force still sends an answer. It is not used, and the person is told.
                late = text(clerk.client.post(reverse("board_open", args=[clerk.lo.organism_id]), {"chairs": "yes"}, follow=True))
                self.assertIn("so your answer was not used. Nothing has changed.", late)
                self.assertEqual(record(clerk.lo), [])
                here.press("Open the Board")
                self.assertIn(OPEN, here.said)
                self.assertEqual(record(clerk.lo), [(clerk.person.pk, None)])

    def test_an_answer_given_at_birth_is_not_asked_again(self):
        """Born before this, with the answer in its Birth: it opens as before, on the answer it gave."""
        clerk = clerks.Clerk()
        here = Reader(clerk.client, board_page(clerk.lo))
        self.assertNotIn(QUESTION, here.said)
        late = text(clerk.client.post(reverse("board_open", args=[clerk.lo.organism_id]), {"chairs": "yes"}, follow=True))
        self.assertIn(board_seats.CHAIRS_BY_BIRTH, late)
        self.assertEqual(record(clerk.lo), [])
        here.press("Open the Board")
        self.assertIn(OPEN, here.said)
        self.assertEqual(record(clerk.lo), [(clerk.person.pk, "BN")])

    def test_pressed_again_with_the_same_and_with_another_answer(self):
        """One opening and one answer. A second press changes neither, and says so where it gave another answer."""
        clerk = without_an_answer()
        first, second = (Reader(clerk.client, board_page(clerk.lo)) for _ in range(2))
        third = Reader(clerk.client, board_page(clerk.lo))
        first.press("Open the Board", chairs="yes")
        self.assertIn(OPEN, second.press("Open the Board", chairs="yes").said)
        self.assertIn("The Board was open already, so your answer was not used. The chair of each committee must be a trustee. "
                      "Nothing has changed.", third.press("Open the Board", chairs="no").said)
        self.assertEqual(record(clerk.lo), [(clerk.person.pk, "Y")])

    def test_two_coordinators_at_the_same_moment_with_two_answers(self):
        clerk = without_an_answer(second=True)
        readers = {"Y": (clerk.person, Reader(clerk.client, board_page(clerk.lo)), "yes"),
                   "N": (clerk.second, Reader(signed_in(clerk.second), board_page(clerk.lo)), "no")}
        together, said = Barrier(2), {}

        def press(kept, reader, answer):
            try:
                together.wait(20)
                said[kept] = reader.press("Open the Board", chairs=answer).said
            finally:
                connections.close_all()
        both = [Thread(target=press, args=(kept, reader, answer)) for kept, (_, reader, answer) in readers.items()]
        [one.start() for one in both]
        [one.join(60) for one in both]
        (who, kept), = record(clerk.lo)
        self.assertEqual(who, readers[kept][0].pk)
        self.assertIn(OPEN, said[kept])
        self.assertIn("The Board was open already, so your answer was not used.", said["N" if kept == "Y" else "Y"])


@override_settings(ALLOWED_HOSTS=["testserver"], APPLICATION_LINK_SIGNING_KEY="a-test-value-for-the-apply-link")
class TheWholeRoadByThePagesTests(TransactionTestCase):
    setUp = asked.OnThatBoardTests.setUp
    press = asked.OnThatBoardTests.press

    def test_from_germinate_to_the_first_carried_vote_by_the_pages_alone(self):
        """Every step is a link followed or a button pressed by its words. No command is called by hand."""
        terms = births.plan_terms()
        for said, answer in (("no", "yes"), ("not_yet", "no"), ("yes", "yes")):
            with self.subTest(said):
                self.setUp()
                founder = Reader(self.client, self.url)
                founder.name = self.person.display_name
                founder.press("Continue", constitution="yes")
                founder.press("Continue", title="Trust deed", date="2019-03-04", agreed="BOARD", board="yes")
                founder.press("Continue", smallest="3", seats="5")
                founder.press("Germinate", on_board=said)
                self.assertIn(" is germinated.", founder.said)
                founder.go(self.birth).press(BIRTH, plan="free", accept="on", applications="on")
                self.assertIn(" is born.", founder.said)
                members = [self.join(founder) for _ in range(2 if said == "yes" else 3)]
                for member in members:
                    self.seat(founder, member)
                founder.go(board_page(self.lo)).follow("Decisions outside a meeting").press("Record answer", answer="SILENT")
                founder.go(board_page(self.lo)).press("Switch voting on")
                self.assertIn("Voting is on.", founder.said)
                founder.press("Open the Board", chairs=answer)
                self.assertIn(f"{OPEN} {board_seats.chairs_words(answer == 'yes')}", founder.said)
                self.assertEqual(record(self.lo), [(self.person.pk, "Y" if answer == "yes" else "N")])
                self.vote(founder, members, said)

    def join(self, founder):
        """The person opens the Apply link and sends their reason. The Coordinator claims the application and accepts it."""
        person = register_test_learner(username="walk-" + uuid4().hex)
        founder.go(reverse("application_settings", args=[self.lo.organism_id])).press("Copy Apply link")
        letter = founder.page.select("a")
        link = next(parse_qs(urlparse(a["attrs"]["href"]).query)["body"][0] for a in letter if a["attrs"].get("href", "").startswith("mailto:"))
        applicant = Reader(signed_in(person), urlparse(link).path)
        applicant.name = person.display_name
        applicant.press("Send application", reason="I have helped with the Saturday sessions for two years, and I would like to help look after the work as well. " * 2)
        founder.go(reverse("application_queue", args=[self.lo.organism_id]))
        waiting = next(a for a in founder.page.select("a") if "/applications/" in a["attrs"].get("href", "") and "Waiting" in a["text"])
        founder.go(waiting["attrs"]["href"]).follow("Claim application").press("Claim application")
        founder.follow("Accept").press("Accept application")
        return applicant

    def seat(self, founder, member):
        """The Coordinator offers a seat on the Board's page, the member reads the offer and accepts, the Coordinator seats them."""
        founder.go(board_page(self.lo))
        named = next(o["attrs"]["value"] for o in founder.page.select("option") if o["text"].strip() == member.name)
        founder.press("Offer a seat", member=named, no_term="yes")
        member.go(reverse("organisation_home", args=[self.lo.organism_id])).follow("Read the offer").press("Accept the seat")
        founder.go(board_page(self.lo)).press("Seat this trustee")
        self.assertIn(" is a trustee.", founder.said)

    def vote(self, founder, members, said):
        """A trustee puts something forward, the others are clear on it, all three vote, and it is carried."""
        author, *others = members if said != "yes" else [*members, founder]
        author.go(board_page(self.lo)).follow("Start a Topic")
        category = next(o["attrs"]["value"] for o in author.page.select("option")
                        if o["text"].strip() == "Discussion")
        author.press("Start Topic", category=category, type="SUGGESTION", title="Open on Saturdays", markdown="We open on Saturdays.")
        topic = author.at
        author.press("Put to a Board vote")
        author.follow("Mark as prepared").press("Proceed to Clarity")
        for person in others:
            person.go(topic).press("I'm clear")
        for person in [author, *others]:
            person.go(topic).follow("Answer this vote").press("Submit answer", choice="QUALIFIED")
        names = {person.name for person in [author, *others]}
        for reader in {author, founder}:
            reader.go(topic)
            # The result says that it carried, and then who could vote (direction 492: both, as the sentence before did).
            self.assertIn("Carried.", reader.said)
            self.assertIn("3 trustees were in office when voting closed. All 3 could vote.", reader.said)
            self.assertEqual("Only Board members can contribute." in reader.said, reader is founder and said != "yes")
        author.go(topic)
        self.assertTrue(all(name in author.said for name in names))
        self.assertEqual(founder.name in author.said, said == "yes")
