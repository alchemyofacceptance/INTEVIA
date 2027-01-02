"""The import waits for the switches, one reading for one person, and no reading outlives the site (direction 294). Every document is made up."""
import os
import runpy
import subprocess
import sys
import threading
from html import unescape
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from core.founding import constitution_import as pages
from src.intevia.services import constitution_reader as reader
from tests import test_constitution_pages as shared
from tests import test_constitution_read_again as again
from tests import test_founding_birth as births
from tests import test_founding_conceive as conceiving
from tests.test_constitution_answers_hold import MEETINGS, SIZE, file
from tests.test_constitution_reader import england_and_wales

ROOT = Path(__file__).resolve().parents[1]
SHUT = override_settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=False)
OFFERS = ("Read it from its file", "Check and approve it", "INTEVIA can read your constitution", "Correct what INTEVIA read")


def words(answer):
    return unescape(answer.content.decode())


class TheSettingTests(SimpleTestCase):
    def base(self, **env):
        with mock.patch.dict(os.environ, env):
            if not env:
                os.environ.pop("INTEVIA_CONSTITUTION_IMPORT", None)
            return runpy.run_path(str(ROOT / "intevia/settings.py"))["INTEVIA_CONSTITUTION_IMPORT_OPEN"]

    def test_it_is_shut_unless_a_machine_says_open(self):
        """Nobody has set it: shut. Anything but the one word: shut."""
        self.assertEqual([self.base(), self.base(INTEVIA_CONSTITUTION_IMPORT="on"), self.base(INTEVIA_CONSTITUTION_IMPORT="true"),
                          self.base(INTEVIA_CONSTITUTION_IMPORT="open")], [False, False, False, True])

    def test_a_fly_site_opens_only_where_the_setting_names_its_own_stage(self):
        """The Fly settings, read as Fly reads them: shut with nothing set, with a PC's word and with the other site's; open with the site's own."""
        from tests import test_fly_database_binding as fly
        for stage, said in ((stage, said) for stage in (fly.production(), fly.db.target("test", "test:volume"))
                            for said in ("", "open", "test", "production")):
            with self.subTest(stage.stage, said=said), \
                    mock.patch.dict(os.environ, fly.web(stage) | ({"INTEVIA_CONSTITUTION_IMPORT": said} if said else {}), clear=True), \
                    mock.patch.dict(sys.modules), mock.patch.object(Path, "is_file", return_value=True), mock.patch.object(os, "access", return_value=True):
                # The certificate file that Production reads stands on Fly's machine, and on no Windows PC.
                sys.modules["intevia.settings"] = fly.separate_settings()
                self.assertIs(runpy.run_module("intevia.fly_settings")["INTEVIA_CONSTITUTION_IMPORT_OPEN"], said == stage.stage)

    def test_a_site_whose_settings_do_not_name_it_is_shut(self):
        from core.founding import progress
        for value in ("open", 1, None, False):
            with self.subTest(value), override_settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=value):
                self.assertFalse(progress.import_open())


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheLockTests(TransactionTestCase):
    def kept(self):
        """Everything the import can write for this organisation, as it stands."""
        ours = dict(reading__living_organism=self.lo)
        return (list(models.ConstitutionFile.objects.filter(living_organism=self.lo).values_list("pk", "sha256")),
                list(models.ConstitutionImport.objects.filter(living_organism=self.lo).order_by("pk").values()),
                list(models.ConstitutionClause.objects.filter(**ours).order_by("pk").values()),
                list(models.ConstitutionFact.objects.filter(**ours).order_by("pk").values()))

    def refused(self, answer, step):
        self.assertRedirects(answer, self.at(step), fetch_redirect_response=False)
        self.assertIn(pages.SHUT, words(self.client.get(self.at(step))))

    def germinated(self):
        page = self.at("founding-germinate")
        self.client.post(page, {"command": self.client.get(page).context["command"], "act": "germinate", "constitution": "yes", "agreed": "BOARD",
                                "title": "Trust deed", "date": "2019-03-04", "board": "yes", "on_board": "yes", "smallest": "3", "seats": "5"})

    def born(self):
        page, terms = self.at("founding-birth"), births.plan_terms()
        return self.client.post(page, {"command": self.client.get(page).context["command"], "plan": "beta", "accept": "on", "care": "on",
                                       "terms_version": str(terms.policy_version)}, follow=True)

    def test_no_file_is_read_and_nothing_is_kept(self):
        """The upload, by its page and by a direct press, for a founder who has nothing yet."""
        with SHUT, mock.patch.object(reader, "read_apart", side_effect=AssertionError("A file was read.")):
            self.refused(self.client.get(self.at("founding-constitution")), "founding-germinate")
            self.refused(self.send(file(MEETINGS, "The quorum is three trustees.")), "founding-germinate")
        self.assertEqual(self.kept(), ([], [], [], []))

    def test_every_door_of_an_open_copy_is_shut(self):
        """A copy was open when the import was shut. Each page and each press, with all that it needs, changes nothing."""
        self.send(file(MEETINGS, "The quorum is three trustees.\nThe trustees meet monthly."))
        self.check_all()
        copy, clause = pages.open_reading(self.lo), self.clause("3")
        listed = self.at("founding-constitution-list")
        presses = [(listed, {"act": "start_again", "sure": "yes"})]
        page = self.at("founding-constitution-clause", clause.position)
        presses.append((page, {"number": "3", "heading": clause.heading, "words": "The quorum is nine trustees.", "shown": self.client.get(page).context["shown"],
                               **{f"fact-{fact.pk}": "yes" for fact in clause.facts.all()}}))
        page = self.at("founding-constitution-add")
        presses.append((page, {"number": "9", "heading": "More", "words": "More words.", "after": "1", "shown": self.client.get(page).context["shown"]}))
        for act, more in (("leave-out", {"note": "Said twice."}), ("join", {}), ("split", {"at": "1", "named": "1", "number-1": "4", "heading-1": "More"}),
                          ("put-back", {})):
            page = self.at("founding-constitution-divide", clause.position, act)
            presses.append((page, {**more, "shown": (self.client.get(page).context or {}).get("shown", "")}))
        page = self.at("founding-constitution-approve")
        presses.append((page, {"revision": self.client.get(page).context["revision"], **again.YES,
                               **{f"fact-{fact.pk}": "yes" for fact in copy.facts.filter(clause__isnull=True)}}))
        before = self.kept()
        with SHUT:
            for address, sent in presses:
                with self.subTest(address):
                    self.refused(self.client.get(address), "founding-germinate")
                    self.refused(self.client.post(address, sent), "founding-germinate")
                    self.assertEqual(self.kept(), before)
        self.client.post(*presses[-1])
        self.assertIsNotNone(pages.approved(self.lo), "The same press, with the import open, approves.")

    def test_the_functions_that_write_refuse_a_direct_call(self):
        """Past the pages: what saves a file's copy, and what holds a copy for a change, refuse by themselves."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        copy, before = pages.open_reading(self.lo), self.kept()
        with SHUT:
            with self.assertRaises(pages.ImportShut), pages._held(copy):
                self.fail("The copy was held.")
            with self.assertRaises(pages.ImportShut):
                pages._keep(self.lo, self.person, "a.pdf", b"bytes", "ENGLAND_AND_WALES", None, None, None)
        self.assertEqual(self.kept(), before)

    def test_a_stranger_learns_nothing(self):
        """Another person's address is "not found" as before, and does not say that the import is shut."""
        person, _ = conceiving.founder_with_terms()
        with SHUT:
            answer = conceiving.ready_client(self, person).get(self.at("founding-constitution"))
        self.assertEqual(answer.status_code, 404)
        self.assertNotIn(pages.SHUT, words(answer))

    def test_an_approved_copy_stays_and_is_read_by_all_that_read_it(self):
        """Approved, then shut: Germinate is still filled, the votes still follow it, and Birth records its words."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        self.check_all()
        self.approve()
        filled = pages.filled(self.lo)
        with SHUT:
            self.assertEqual(pages.filled(self.lo), filled)
            shown = words(self.client.get(self.at("founding-germinate")))
            self.assertIn("From your constitution.", shown)
            for said in (*OFFERS[:1], pages.TYPE_IT):
                self.assertNotIn(said, shown)
            self.germinated()
            # The organisation has a Board only now, so only now is a rule the Board's.
            # The clause stands under "Meetings", so its number is kept for the Board's meetings, and not for Discussion.
            read = voting_rules.for_organisation(self.lo)["reading"]
            self.assertEqual([rule["value"]["quorum_value"] for rule in read["meeting"][("BOARD", "take_part")]], [3])
            self.assertNotIn(("BOARD", "take_part"), read["found"])
            birth = words(self.client.get(self.at("founding-birth")))
            self.assertIn("Read from your constitution, as you confirmed it.", birth)
            self.assertNotIn(pages.BY_HAND, birth)
            self.assertIn(" is born.", words(self.born()))
            self.assertEqual(self.client.get(reverse("constitution_document", args=[self.lo.organism_id])).status_code, 200)
            from core.founding import constitution_words
            self.assertTrue(constitution_words.recorded(self.person.credential, self.lo))

    def test_birth_from_beginning_to_end_with_a_constitution(self):
        """A new founder says "Yes, we have a constitution". No page offers the import, each step can be passed, and voting's rules can be entered."""
        person, _ = conceiving.founder_with_terms()
        self.client = conceiving.ready_client(self, person)
        with SHUT:
            page = reverse("founding-conceive")
            self.client.post(page, conceiving.answers(self.client.get(page).context["command"], name="Walk " + uuid4().hex[:12]))
            self.lo = models.LivingOrganism.objects.get(founder_identity=person)
            germinate = self.at("founding-germinate")
            asked = self.client.post(germinate, {"command": self.client.get(germinate).context["command"], "act": "answer", "constitution": "yes"})
            self.assertIn(pages.TYPE_IT, words(asked))
            self.walked(asked)
            self.germinated()
            birth = self.client.get(self.at("founding-birth"))
            self.assertIn(pages.BY_HAND, words(birth))
            self.walked(birth, self.client.get(self.at("founding-continue")))
            born = self.born()
            self.assertIn(" is born.", words(born))
            home = self.client.get(reverse("organisation_home", args=[self.lo.organism_id]))
            self.walked(born, home, self.client.get(reverse("shell")))
            # What Birth says to do meanwhile can be done, by the names it uses.
            settings = self.client.get(reverse("organisation_settings", args=[self.lo.organism_id]))
            self.assertIn("How your organisation votes", words(settings))
            votes = self.client.get(reverse("voting_rules", args=[self.lo.organism_id]))
            self.assertIn("Record the rules by hand", words(votes))
            self.assertIn("Copy in what your constitution says", words(self.client.get(reverse("voting_rules_by_hand", args=[self.lo.organism_id]))))

    def walked(self, *shown):
        for page in shown:
            self.assertEqual(page.status_code, 200)
            for offer in (*OFFERS, pages.WAITING, "Check the constitution of", "/constitution/clauses/"):
                self.assertNotIn(offer, words(page))

    def test_a_founder_whose_copy_was_open_is_left_at_no_step(self):
        """Each page says that the copy is kept and that the founder can go on. Birth is reached and passed."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        with SHUT:
            first = self.client.get(self.at("founding-germinate") + "?")
            asked = self.client.post(self.at("founding-germinate"), {"command": first.context["command"], "act": "answer", "constitution": "yes"})
            self.germinated()
            shown = [asked, self.client.get(self.at("founding-continue")), self.client.get(self.at("founding-birth")), self.born(),
                     self.client.get(reverse("organisation_setting_up", args=[self.lo.organism_id]))]
            for page in shown:
                self.assertIn(pages.KEPT_SHUT, words(page))
            self.walked(*shown, self.client.get(reverse("shell")))
        self.assertIsNotNone(pages.open_reading(self.lo), "The copy is there when the import opens.")
        self.assertIn(pages.WAITING, words(self.client.get(self.at("founding-continue"))))


@override_settings(ALLOWED_HOSTS=["testserver"])
class AnswersStillSaidTests(TransactionTestCase):
    def add(self, number, heading, said):
        page = self.at("founding-constitution-add")
        self.client.post(page, {"number": number, "heading": heading, "words": said, "after": "4", "shown": self.client.get(page).context["shown"]})

    def answer_said(self):
        return words(self.client.get(self.at("founding-constitution-clause", self.clause("3").position)))

    def test_a_typed_answer_is_still_said_after_a_second_change_elsewhere(self):
        """Owed 2. Nine was typed. One clause was added, then another, before anybody answered. Then the first was left out."""
        self.send(file(SIZE, "There must be at most nine trustees.\nThe parish council sends whom it likes."))
        fact = self.clause("3").facts.get(key="board_max")
        self.save(self.clause("3"), **{f"entered-{fact.pk}": "9", **{f"fact-{one.pk}": "none" for one in self.clause("3").facts.all()}, f"fact-{fact.pk}": ""})
        self.add("5", "Partners", "The parish council may appoint two additional trustees.")
        self.assertIn("Your answer was “9”.", self.answer_said())
        self.add("6", "Number of trustees", "There must be at most twelve trustees.")
        self.assertIn("Your answer was “9”.", self.answer_said())
        self.assertIn("at most twelve trustees", self.answer_said())
        page = self.at("founding-constitution-divide", self.clause("5").position, "leave-out")
        self.client.post(page, {"note": "Gone.", "shown": self.client.get(page).context["shown"]})
        self.assertIn("Your answer was “9”.", self.answer_said())
        self.assertIsNone(self.clause("3").facts.get(key="board_max").confirmed)

    def test_and_after_a_clause_is_joined_to_its_own(self):
        """Owed 2. The second change is in the clause itself: the next one, with words INTEVIA does not know, is joined to it."""
        self.send(file(SIZE, "There must be at most nine trustees."))
        self.check_all()
        self.add("5", "Number of trustees", "There must be at most twelve trustees.")
        self.assertIn("Your answer was “9”.", self.answer_said())
        page = self.at("founding-constitution-divide", self.clause("4").position, "join")
        self.client.post(page, {"shown": self.client.get(page).context["shown"]})
        self.assertIn("The Secretary keeps the minute book.", self.clause("3").words)
        self.assertIn("Your answer was “9”.", self.answer_said())


for _case in (TheLockTests, AnswersStillSaidTests):
    for _name in ("setUp", "at", "send", "clause", "save"):
        setattr(_case, _name, getattr(shared.CheckingTheCopy, _name))
    for _name in ("check_all", "approve"):
        setattr(_case, _name, getattr(again.ReadAgain, _name))
del _case  # Left standing, it would make the loader collect its class a second time.


class OneReadingForOnePersonTests(SimpleTestCase):
    def test_a_second_reading_of_the_same_person_is_told_at_once_and_another_person_is_not_kept_out(self):
        """Owed 3. One person's slow file and his second press do not take both places."""
        begun, go_on, said = threading.Event(), threading.Event(), []

        def slow(given, seconds):
            if b"SLOW" in given:
                begun.set()
                go_on.wait(20)
            return {"refused": "SCAN"}

        def press(data, person):
            try:
                reader.read_apart(data, person=person)
            except reader.Refused as refused:
                said.append((person, refused.code))
        with mock.patch.object(reader, "_asked_apart", slow):
            first = threading.Thread(target=press, args=(b"SLOW", 1))
            first.start()
            try:
                self.assertTrue(begun.wait(10))
                press(b"quick", 1)
                press(b"quick", 2)
                self.assertEqual(said, [(1, "YOURS"), (2, "SCAN")])
            finally:
                go_on.set()
                first.join()
            press(b"quick", 1)
        self.assertEqual(said[2:], [(1, "SCAN"), (1, "SCAN")], "When the first is done, the same person can read again.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class OneReadingOnThePagesTests(TransactionTestCase):
    def test_the_page_says_so_and_keeps_what_was_typed(self):
        """Owed 3, on the clause page and on the upload page. Another founder's reading stops nobody."""
        self.send(file(MEETINGS, "The quorum is three trustees."))
        with mock.patch.object(reader, "_READERS", {self.person.pk}):
            answer = self.save(self.clause("3"), words="The quorum is five trustees. Kept as typed.")
        self.assertContains(answer, reader.REFUSALS["YOURS"], status_code=400)
        self.assertContains(answer, "Kept as typed.", status_code=400)
        self.assertEqual(self.clause("3").words, "The quorum is three trustees.")
        with mock.patch.object(reader, "_READERS", {self.person.pk + 1}):
            self.assertEqual(self.save(self.clause("3"), words="The quorum is five trustees.").status_code, 302)
        models.ConstitutionImport.objects.filter(living_organism=self.lo).update(set_aside_at="2026-12-25T12:00Z")
        with mock.patch.object(reader, "_READERS", {self.person.pk}):
            self.assertContains(self.send(file(MEETINGS, "The quorum is three trustees.")), reader.REFUSALS["YOURS"], status_code=400)


for _name in ("setUp", "at", "send", "clause", "save"):
    setattr(OneReadingOnThePagesTests, _name, getattr(shared.CheckingTheCopy, _name))

# A site of one line: it reads words that take long, and gives the reading process its own way to say that it lives.
SITE = """
import subprocess, sys
sys.path.insert(0, sys.argv[1])
import constitution_reader as reader
plain = subprocess.Popen
def told(*given, **more):
    process = plain(*given, **{**more, "stderr": None})
    sys.stdout.write("reading\\n")
    sys.stdout.flush()
    return process
subprocess.Popen = told
words = "The quorum is three trustees. For the first year two shall suffice. " * 12000
reader.read_again_apart("A title", "", [reader.Clause("2", "Meetings of the trustees", None, words)])
"""


class TheReadingEndsTests(SimpleTestCase):
    SERVICES = str(ROOT / "src/intevia/services")

    def test_it_ends_when_the_site_is_gone(self):
        """Owed 4. The site is killed in the middle. What both can write to is closed only when the last of them has ended."""
        site = subprocess.Popen([sys.executable, "-c", SITE, self.SERVICES], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(site.stdout.close)
        self.assertEqual(site.stdout.readline().strip(), b"reading")
        ended = threading.Event()
        threading.Thread(target=lambda: (site.stderr.read(), ended.set(), site.stderr.close()), daemon=True).start()
        self.assertFalse(ended.wait(2), "It is still reading.")
        site.kill()
        site.wait()
        self.assertTrue(ended.wait(8), "The reading went on after the site was gone.")

    def test_it_ends_at_its_own_limit(self):
        """Owed 4. Nobody stops it and its way in stays open: it stops itself."""
        given = b'null\n' + b"not a document" + b" " * 1000
        held = subprocess.Popen([sys.executable, "-I", self.SERVICES + "/constitution_reader.py", "1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(held.stdout.close)
        self.addCleanup(held.stdin.close)
        try:
            held.stdin.write(b"%d\n" % (len(given) + 1) + given)  # One letter short: it waits for the rest.
            held.stdin.flush()
            held.wait(timeout=15)
        except subprocess.TimeoutExpired:
            held.kill()
            held.wait()
            self.fail("It went on past its limit.")

    def test_a_reading_that_is_done_leaves_its_answer(self):
        """The control: a file is read as before, and the process is gone when the answer is here."""
        reading = reader.read_apart(file(MEETINGS, "The quorum is three trustees."), england_and_wales())
        self.assertEqual([one.value for one in reading.facts if one.key == "quorum"], ["The quorum is three trustees."])
