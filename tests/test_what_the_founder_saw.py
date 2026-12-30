"""What the Human Governor saw as he founded INTEVIA on his own PC (direction 307)."""
import re
import os
import select
import subprocess
import sys
import time
from unittest import skipUnless
from contextlib import nullcontext
from hashlib import sha256
from html import unescape
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, voting_rules, voting_rules_check, voting_rules_page
from core.founding import birth as founding_birth
from core.management.commands import found_intevia
from src.intevia.services import cq
from src.intevia.services.clock import database_now
from tests import test_founding_birth as births
from tests.test_found_intevia_check import founder_types
from tests import test_founding_conceive as conceiving

TERMS = Path(found_intevia.__file__).parents[2] / "platform_terms"
UNSEEN = "Nothing shows here while you type or paste. Paste in the way you always do in this window."


def read(html):
    """What a person reads on a page, line by line."""
    broken = re.sub(r"</?(?:div|p|h[1-6]|ul|li|br|blockquote|summary|details)\b[^>]*>", "\n", str(html))
    return [line.strip() for line in unescape(re.sub(r"<[^>]+>", "", broken)).split("\n") if line.strip()]


def shown(name, **context):
    from django.template import Context, Template
    return Template("{% load f0_ui %}{{ text|terms_text }}").render(Context(context | {"text": name}))


class TermsTests(SimpleTestCase):
    def test_every_word_of_the_approved_terms_is_shown_and_no_heading_mark(self):
        """The plan's terms and the account terms, from their pinned files: each line is there, in order, less its heading mark."""
        for name in ("plan_terms_text_b.md", "alpha_test_1.txt"):
            with self.subTest(name):
                text = (TERMS / name).read_text(encoding="utf-8")
                page = shown(text)
                self.assertEqual(read(page), [re.sub(r"^#+ ", "", line.strip()) for line in text.split("\n") if line.strip()])
                self.assertNotIn("#", unescape(page))
        self.assertIn("<h3>2. What it costs</h3>", shown((TERMS / "plan_terms_text_b.md").read_text(encoding="utf-8")))

    def test_no_sign_of_a_sum_a_limit_or_a_list_is_lost(self):
        """Finding 79. Each line is read as it is stored, sign for sign: only a heading that stands alone loses its mark."""
        for text in ("The fee in pence is 2*3*4.", "It applies for\n> 30 days.", "Balance\n- 20 GBP", "# 30 days\n\nmore", "# of days\n30", "# of days\n\n30", "# Per member\n\n30",
                     "Pay 5 \\* 3 pounds.", "- **Keep** it private\n- Ask us & wait", "2 < 3 > 1 | 4 | 5", "1. First\n12. Last",
                     "Read [the policy](/documents/9b2e7a52-6a37-4f0e-9d31-3b7a55d10c11/) first, or [ours](https://example.org/a)."):
            with self.subTest(text):
                self.assertEqual(read(shown(text)), [line for line in text.split("\n") if line])
        self.assertIn("<h2>Fees</h2><p>2 * 3</p>", shown("# Fees\n\n2 * 3"))


class NoticeWidthTests(SimpleTestCase):
    def test_the_reminder_is_as_wide_as_the_card_above_it(self):
        """The reminder template contains the class used for a form-width notice; actual width is not measured."""
        self.assertIn('class="notice info form-width"', render_to_string("core/accounts/reminder.html"))


class UnseenPromptTests(SimpleTestCase):
    def test_the_founders_proof_says_that_nothing_shows(self):
        """Before the password, and before each code."""
        out, order = StringIO(), []
        good = type("Answer", (), {"handle": "h", "reason": "wrong_code", "__bool__": lambda self: True})()
        wrong = type("Answer", (), {"reason": "wrong_code", "__bool__": lambda self: False})()

        def typed(prompt):
            order.append((prompt, out.getvalue().count(UNSEEN)))
            return "x"
        with patch("getpass.getpass", side_effect=typed), patch.object(found_intevia.second_step, "start_sign_in", return_value=good), \
                patch.object(found_intevia.second_step, "check", side_effect=[wrong, good]):
            found_intevia.prove(object(), out)
        self.assertEqual([said for _, said in order], [1, 2, 3])

    @skipUnless(os.name == "posix", "A POSIX terminal pair is required.")
    def test_founders_password_paste_shows_only_stars(self):
        """A real terminal masks a pasted password and removes a star on Backspace."""
        import pty
        import termios

        master, slave = pty.openpty()
        before = termios.tcgetattr(slave)
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import django; django.setup(); "
             "from core.management.commands.found_intevia import _secret; "
             "import sys; "
             "assert _secret(sys.stdout, 'Password: ') == 'example!'; "
             "print('ACCEPTED')"],
            stdin=slave, stdout=slave, stderr=slave)
        transcript = b""

        def until(marker):
            nonlocal transcript
            deadline = time.monotonic() + 15
            while marker not in transcript:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                    self.fail("The terminal did not reach its expected prompt.")
                transcript += os.read(master, 1024)

        try:
            until(b"Password: ")
            os.write(master, b"examplQ\x7fe!\n")
            until(b"ACCEPTED")
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertIn(b"*******\b \b**", transcript)
            self.assertNotIn(b"exampl", transcript)
            self.assertEqual(termios.tcgetattr(slave), before)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(master)
            os.close(slave)

    @skipUnless(os.name == "posix", "A POSIX terminal pair is required.")
    def test_interrupt_as_echo_turns_off_restores_the_terminal(self):
        """Ctrl+C as the terminal accepts the hidden mode leaves the original settings intact."""
        import pty
        import termios

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        original = termios.tcgetattr(slave)
        apply_mode = termios.tcsetattr

        def interrupt(fd, when, mode):
            apply_mode(fd, when, mode)
            if not mode[3] & termios.ECHO:
                raise KeyboardInterrupt

        with os.fdopen(os.dup(slave)) as reader, os.fdopen(os.dup(slave), "w") as writer, \
                patch.object(sys, "stdin", reader), patch.object(sys, "stderr", writer), \
                patch.object(termios, "tcsetattr", interrupt), self.assertRaises(KeyboardInterrupt):
            found_intevia._secret(StringIO(), "Proof: ")
        self.assertEqual(termios.tcgetattr(slave), original)

    def test_password_retries_stop_after_three_refusals(self):
        """Three refused passwords end the proof without a code prompt."""
        out = StringIO()
        wrong = type("Answer", (), {"reason": "holder_or_password", "__bool__": lambda self: False})()
        with patch.object(found_intevia.second_step, "start_sign_in", return_value=wrong) as start, \
                patch.object(found_intevia, "_secret", return_value="made-up"), \
                patch.object(found_intevia.second_step, "check") as check:
            with self.assertRaisesMessage(found_intevia.site.Refusal, "password was not accepted"):
                found_intevia.prove(object(), out)
        self.assertEqual(start.call_count, 3)
        self.assertEqual(out.getvalue().count("That password was not accepted. Try again."), 2)
        check.assert_not_called()

    def test_each_site_purpose_is_the_pinned_file(self):
        """Each site displays and keeps its pinned bytes, and a changed digest refuses."""
        for stage, (name, pin) in found_intevia.contract.SITE_PURPOSES.items():
            data = (found_intevia.INVOCATIONS / name).read_bytes()
            self.assertEqual(sha256(data).hexdigest(), pin)
            words = found_intevia._pinned_purpose(stage)
            out = StringIO()
            with patch("builtins.input", side_effect=["KPEE", "KEEP"]):
                self.assertEqual(found_intevia._keep_pinned_purpose(out, words).encode(), data)
            self.assertIn(words, out.getvalue())
            with patch.dict(found_intevia.contract.SITE_PURPOSES, {stage: (name, "0" * 64)}):
                with self.assertRaisesMessage(found_intevia.site.Refusal, "bytes do not match"):
                    found_intevia._pinned_purpose(stage)
        self.assertIsNone(found_intevia._pinned_purpose("pc"))

    def test_registering_a_person_says_so_too(self):
        """The command displays the warning that typed passwords are not shown before the tested password entries, and refuses entries that do not match."""
        out = StringIO()

        def typed(prompt):
            self.assertIn(UNSEEN, out.getvalue())
            return "one" if "again" not in prompt else "two"
        with patch("builtins.input", return_value="no"), patch("getpass.getpass", side_effect=typed), \
                patch("core.management.commands.provision_learner.PlatformTermsVersion") as terms:
            terms.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaisesMessage(CommandError, "did not match"):
                call_command("provision_learner", username="a", display_name="A", terms_version="x", stdout=out)


class PurposeTests(SimpleTestCase):
    def ask(self, *answers):
        out = StringIO()
        with patch("builtins.input", side_effect=founder_types(list(answers), out)):
            return found_intevia._purpose(out), out.getvalue()

    def test_hidden_control_marks_refuse_the_whole_paste_before_keep(self):
        """Hidden control marks refuse the whole paste before KEEP is asked."""
        for mark in ("\x1b[200~", "\x00", "\x7f", "\x85"):
            with self.subTest(mark=repr(mark)):
                out, left = StringIO(), iter(["First " + mark, "wordEND 6138", "remaining paste", "END 6138"])
                with patch.object(found_intevia, "_number", return_value="6138"), \
                        patch("builtins.input", side_effect=lambda prompt="": next(left)):
                    with self.assertRaises(found_intevia.site.Refusal) as refused:
                        found_intevia._purpose(out)
                self.assertIn("hidden marks", str(refused.exception))
                self.assertIn("nothing was recorded", str(refused.exception).lower())
                self.assertIn("new Command Prompt", str(refused.exception))
                self.assertNotIn("KEEP", out.getvalue())
                self.assertEqual(list(left), [])
        self.assertEqual(self.ask("First\tline", "Second line", "END <number>", "KEEP <number>")[0], "First\tline\nSecond line")

    def test_his_own_words_are_asked_for_shown_and_kept(self):
        """Two paragraphs, pasted at once, with an empty line between them. Not one character is changed."""
        words, said = self.ask("  First words, as typed.", "", "Second  words.", "END <number>", "KEEP <number>")
        self.assertEqual(words, "  First words, as typed.\n\nSecond  words.")
        self.assertIn(words, said)

    def test_a_paste_cannot_end_the_words_or_answer_for_the_founder(self):
        """Finding 78. The words of the paste itself say END and KEEP: all of them are the purpose, and the founder still answers."""
        paste = ["Open a reading room.", "  END  ", "KEEP", "Keep it free for children.", "END"]
        words, said = self.ask(*paste, "END <number>", "KEEP <number>")
        self.assertEqual(words, "\n".join(paste))
        self.assertIn("END is kept as a line of your purpose.", said)
        self.assertEqual(self.ask(*paste, "END <number>", "KEEP", "KEEP <number>")[0], "\n".join(paste))
        for answer in ("KEEP", "KEEP 0000", "yes"):
            with self.subTest(answer), self.assertRaisesMessage(found_intevia.site.Refusal, "The purpose was not kept."):
                self.ask(*paste, "END <number>", answer, answer, answer)

    def test_a_paste_without_a_last_new_line_loses_nothing(self):
        """The founder's END then stands behind the paste's last words, on the same line."""
        self.assertEqual(self.ask("First.", "Last words.END <number>", "KEEP <number>")[0], "First.\nLast words.")

    def test_a_word_in_capitals_does_not_end_the_words(self):
        """Finding 108. WEEKEND and the very number shown stand in the purpose. The line is kept, the founder is told, and END ends it."""
        with patch.object(found_intevia, "_number", side_effect=["2026", "7314", "6138"]):
            words, said = self.ask("Run our SUMMER WEEKEND 2026", "for everyone", "in townEND 2026", "KEEP 6138")
        self.assertEqual(words, "Run our SUMMER WEEKEND 2026\nfor everyone\nin town")
        self.assertEqual(said.count(found_intevia.END_IN_A_WORD.format(end="2026")), 1)

    def test_the_number_is_never_a_year(self):
        """Finding 108. A purpose may name a year, so no year is drawn as the number that ends it."""
        with patch.object(found_intevia.secrets, "randbelow", side_effect=[1026, 900, 5138]):
            self.assertEqual(found_intevia._number(), "6138")

    def test_the_length_is_that_of_the_stored_words_and_is_said_before_keep(self):
        """Finding 83. 2,001 letters typed as 4,002 signs are kept. 4,000 signs that are stored as 4,001 are refused at once."""
        self.assertEqual(len(self.ask("e\u0301" * 2001, "END <number>", "KEEP <number>")[0]), 2001)
        with self.assertRaisesMessage(found_intevia.site.Refusal, "The purpose is 4001 characters long. It can have 4000."):
            self.ask("1" * 3999 + "\u0344", "END <number>")

    def test_a_line_the_window_may_have_cut_is_not_kept(self):
        """A window on Linux hands over 4,095 bytes of a line and drops the rest. Such a line is refused, with what to do."""
        with patch.object(found_intevia.os, "name", "posix"), patch("sys.stdin") as window:
            window.isatty.return_value = True
            self.assertEqual(len(self.ask("x" * 4000, "END <number>", "KEEP <number>")[0]), 4000)
            with self.assertRaisesMessage(found_intevia.site.Refusal, "One line is too long for this window"):
                self.ask("\u20ac" * 1365, "END <number>")

    def test_a_last_line_the_window_cut_is_not_kept(self):
        """Finding 122. The line that carries END is measured whole: here its words alone are under the limit."""
        with patch.object(found_intevia.os, "name", "posix"), patch("sys.stdin") as window:
            window.isatty.return_value = True
            with self.assertRaisesMessage(found_intevia.site.Refusal, "One line is too long for this window"):
                self.ask("\u20ac" * 1364 + "END <number>", "END <number>")

    def test_a_refused_paste_leaves_no_line_for_the_windows_shell(self):
        """Direction 382. Every pasted line is read before a purpose is refused, wherever the fault or the number stands in it."""
        cut, more = "\u20ac" * 1365, "x" * 4001
        for name, lines in (("cut", [cut, "rm notes.txt", "END 6138"]), ("long", [more, "rm notes.txt", "END 6138"]),
                            ("cut, and the number in a word", ["Open.", cut, "the weekEND 6138", "rm notes.txt", "END 6138"]),
                            ("long, and the number in a word", [more, "the weekEND 6138", "rm notes.txt", "END 6138"])):
            left, out = iter(lines), StringIO()
            with self.subTest(name), patch.object(found_intevia.os, "name", "posix"), patch("sys.stdin") as window, \
                    patch.object(found_intevia, "_number", return_value="6138"), \
                    patch("builtins.input", side_effect=lambda prompt="": next(left)):
                window.isatty.return_value = True
                with self.assertRaises(found_intevia.site.Refusal):
                    found_intevia._purpose(out)
                self.assertEqual(list(left), [])
                self.assertEqual("Type END 6138 on its own line to stop." in out.getvalue(), "word" in name)

    def test_a_pasted_line_is_not_taken_for_the_answer(self):
        """Finding 122. The number stands at the end of a word in the middle of a paste: the lines after it stay in the purpose."""
        with patch.object(found_intevia, "_number", side_effect=["6138", "7314", "7315"]):
            words, _ = self.ask("Run the weekEND 6138", "for all", "END 6138", "KEEP 7315")
        self.assertEqual(words, "Run the weekEND 6138\nfor all")

    def test_no_words_and_too_many_stop_the_founding(self):
        """The founding command refuses the tested purpose consisting of blank and whitespace-only lines and a purpose of 4,001 characters, with the appropriate explanation."""
        for answers, reason in ((("", " ", "END <number>"), "No purpose was given."),
                                (("x" * 4001, "END <number>"), "It can have 4000.")):
            with self.subTest(reason), self.assertRaisesMessage(found_intevia.site.Refusal, reason):
                self.ask(*answers)


@override_settings(ALLOWED_HOSTS=["testserver"])
class PagesTests(TransactionTestCase):
    def setUp(self):
        self.person, self.terms = conceiving.founder_with_terms()
        self.client = conceiving.ready_client(self, self.person)
        page = reverse("founding-conceive")
        self.offered = self.client.get(page)
        self.client.post(page, conceiving.answers(self.offered.context["command"], name="Alder " + uuid4().hex[:8]))
        self.lo = models.LivingOrganism.objects.get(founder_identity=self.person)

    def at(self, name):
        return reverse(name, args=[self.lo.organism_id])

    def germinate(self, **sent):
        if sent.get("board") == "yes":
            sent.setdefault("on_board", "yes")
        page = self.at("founding-germinate")
        self.client.post(page, {"command": self.client.get(page).context["command"], "act": "germinate", **sent})
        return self.client.get(self.at("founding-birth"))

    def birth(self):
        terms = births.plan_terms()
        page = self.at("founding-birth")
        return self.client.post(page, {"command": self.client.get(page).context["command"], "plan": "free", "accept": "on", "care": "on",
                                       "terms_version": str(terms.policy_version)}, follow=True)

    def test_home_offers_a_button_and_birth_leads_on(self):
        """2 and 3, for an organisation that owes nothing after Birth. And 4: no word of a Board that does not exist."""
        home = self.client.get(reverse("shell"))
        self.assertRegex(home.content.decode(), rf'<a class="button[^"]*primary[^"]*" href="{self.at("founding-continue")}"[^>]*>\s*Continue birthing Alder')
        check = self.germinate(constitution="no", votes="no")
        self.assertNotContains(check, "When the Board votes")
        self.assertNotContains(check, "on your Board, more than half")
        self.assertContains(check, "When the members vote in Discussion")
        born = self.birth()
        self.assertContains(born, " is born.")
        home = reverse("organisation_home", args=[self.lo.organism_id])
        self.assertRegex(born.content.decode(), rf'<a class="button[^"]*primary[^"]*" href="{home}"[^>]*>\s*Go to your organisation')
        self.assertEqual(self.client.get(home).status_code, 200)
        with patch("core.founding.governing_document.owed", return_value=True):
            owed = self.client.get(self.at("founding-continue")).content.decode()
        self.assertIn(f'<a class="button secondary" href="{home}">Go to your organisation</a>', owed, "One primary button: the press still owed.")

    def confirmed(self, *clauses, board):
        """Germinate, with these clauses (heading, sentence) confirmed as the quorum. Returns the Birth page and the facts."""
        self.germinate(constitution="yes", agreed="MEMBERS", title="Rules", date="2020-05-01",
                       **({"board": "yes", "on_board": "yes", "smallest": "3", "seats": "5"} if board else {"board": "no", "votes": "no"}))
        now = database_now()
        kept = models.ConstitutionFile.objects.create(living_organism=self.lo, sha256="0" * 64, name="ours.pdf", kind="pdf", size=1,
                                                      content=b"%", added_at=now, added_by=self.person)
        copy = models.ConstitutionImport.objects.create(living_organism=self.lo, file=kept, jurisdiction="ENGLAND_AND_WALES", title="Rules",
                                                        read_at=now, approved_at=now, approved_by=self.person)
        facts = []
        for number, (heading, words) in enumerate(clauses, 1):
            clause = models.ConstitutionClause.objects.create(reading=copy, position=number, number=str(number), heading=heading,
                                                              words=words + ".", checked=True)
            facts.append(models.ConstitutionFact.objects.create(reading=copy, clause=clause, key="quorum", label="Quorum", found=words,
                                                                quote=words, confirmed=True))
        return self.client.get(self.at("founding-birth")), facts

    def as_a_browser_sends(self, page):
        """The answers that a browser sends for a page nobody touched: every box that is drawn ticked."""
        return {name: value for name, value in re.findall(
            r'<input type="(?:radio|checkbox)" name="((?:whose|round)-\d+)" value="(\w+)" checked', page.content.decode())}

    def press_birth(self, page, **answered):
        terms = births.plan_terms()
        sent = {"command": self.client.get(self.at("founding-birth")).context["command"], "plan": "free", "accept": "on", "care": "on",
                "terms_version": str(terms.policy_version)}
        self.assertContains(self.client.post(self.at("founding-birth"), sent | self.as_a_browser_sends(page) | answered, follow=True), " is born.")

    def test_without_a_board_nothing_is_asked_ticked_or_recorded_for_one(self):
        """Finding 80. A clause of no sure owner is asked about and left open; a trustees' clause is shown as one that cannot fit."""
        page, (members, trustees) = self.confirmed(
            ("Written resolutions", "The quorum is 10 members"),
            ("Proceedings of trustees", "The quorum is two trustees or one third of the trustees, whichever is the greater"), board=False)
        self.assertContains(page, "Is clause 1 your members")
        self.assertNotContains(page, "The Board&#x27;s")
        self.assertNotContains(page, 'value="BOARD"')
        self.assertNotContains(page, f'name="round-{trustees.pk}"')
        self.assertContains(page, "Your organisation has no Board, so INTEVIA does not count by this rule.")
        self.press_birth(page, **{f"round-{trustees.pk}": "UP", f"whose-{trustees.pk}": "BOARD"})
        self.assertFalse(models.VotingRuleChoice.objects.exists(), "Nobody chose anything.")

    def test_with_a_board_an_answer_left_alone_is_not_recorded_as_the_founders(self):
        """Finding 80, where there is a Board: nothing is ticked, nothing is kept, and the voting page says that nobody has said."""
        page, (fact,) = self.confirmed(("Written resolutions", "The quorum is 10 people"), board=True)
        self.assertContains(page, "Whose rule is clause 1?")
        self.assertContains(page, "You can leave this open.")
        self.assertNotContains(page, "At least 10 people")
        self.press_birth(page)
        self.assertFalse(models.VotingRuleChoice.objects.filter(fact=fact).exists())
        self.assertContains(self.client.get(reverse("voting_rules", args=[self.lo.organism_id])), "Nobody has said whose rule this is")

    def test_an_answer_the_founder_chose_is_recorded_and_shown_ticked(self):
        """The control of finding 80: a choice is kept under the founder's name, and the page then shows the rule."""
        page, (fact,) = self.confirmed(("Written resolutions", "The quorum is 10 people"), board=True)
        voting_rules.keep(self.lo, self.person, {f"whose-{fact.pk}": "MEMBERS"})
        again = self.client.get(self.at("founding-birth"))
        self.assertEqual(self.as_a_browser_sends(again), {f"whose-{fact.pk}": "MEMBERS"})
        self.assertContains(again, "At least 10 people")
        self.press_birth(again)
        row = models.VotingRuleChoice.objects.get(fact=fact)
        self.assertEqual((row.whose, row.whose_by), ("MEMBERS", self.person))

    def test_birth_explains_both_disagreements_and_leaves_open_rules_unused(self):
        """AES. Only opposing bodies get a specific reason, with one stop and no presumed answer."""
        members = "The quorum at a general meeting is ten members."
        board = "The quorum at a Board meeting is four trustees."
        other = "The quorum is five people"
        _, facts = self.confirmed(("Board meetings", members), ("General meetings", board),
                                  ("Quorum", other), board=True)
        for fact, label in zip(facts, ("Quorum at members' meetings", "Quorum at Board meetings", "Quorum at a meeting")):
            fact.label = label
            fact.save(update_fields=["label"])
        page = self.client.get(self.at("founding-birth"))
        for fact in facts:
            self.assertContains(page, f'name="whose-{fact.pk}"')
        self.assertEqual(self.as_a_browser_sends(page), {})
        self.assertFalse(page.context["voting"]["reading"]["found"])
        self.assertContains(page, f'"{members}" The heading of this clause speaks of the Board. This sentence speaks of the members.')
        self.assertContains(page, f'"{board}" The heading of this clause speaks of the members. This sentence speaks of the Board.')
        self.assertContains(page, f'"{other}". INTEVIA could not tell from the clause.')
        self.assertNotContains(page, '.". INTEVIA')
        self.assertNotContains(page, '.". The heading')

    def test_a_clause_whose_heading_and_sentence_disagree_is_shown_and_asked(self):
        """Finding 81. The heading names the Board too, and the sentence speaks of a general meeting alone."""
        page, (fact,) = self.confirmed(("General meetings of members and Board meetings",
                                        "The quorum for a general meeting is 10 members"), board=False)
        self.assertContains(page, "The quorum for a general meeting is 10 members")
        self.assertContains(page, f'name="whose-{fact.pk}"')
        self.assertNotContains(page, "INTEVIA found no voting rule")

    def test_a_founder_who_has_left_is_offered_no_way_in(self):
        """Finding 82. "Go to your organisation" stands only where that person can open it."""
        self.germinate(constitution="no", votes="no")
        self.assertContains(self.birth(), "Go to your organisation")
        leave = reverse("organisation_leave", args=[self.lo.organism_id])
        self.client.post(leave, {"word": "LEAVE", "command": self.client.get(leave).context["command"]})
        self.assertEqual(self.client.get(self.at("organisation_home")).status_code, 404)
        self.assertNotContains(self.client.get(self.at("founding-continue")), "Go to your organisation")

    def test_a_board_that_exists_is_still_shown_at_birth(self):
        """For an existing five-person Board, the germination page includes the Board voting explanation and says that more than half is three."""
        check = self.germinate(constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", smallest="3", seats="5")
        self.assertContains(check, "When the Board votes in Discussion")
        self.assertContains(check, "With 5 people on your Board, more than half is 3.")

    def test_intevias_own_terms_are_shown_so_at_conceive_and_on_the_join_page(self):
        """The founding and join pages both display the supplied example terms' headings and the beginning of its paragraph."""
        body = "# INTEVIA's terms\n\n## 2. What it costs\n\nNothing during the Beta."
        terms = models.PlatformTermsVersion(terms_version_uuid=uuid4(), version_label="Made up", text_body=body, is_fixture=True)
        with patch("core.founding.conceive.terms_in_force", return_value=terms), patch("core.accounts.join._terms", return_value=terms):
            pages = [self.client.get(reverse("founding-conceive"))]
            with self.settings(SETTINGS_MODULE="intevia.alpha_settings", INTEVIA_ACCOUNT_PAGES_ENABLED=True,
                               INTEVIA_ACCOUNT_JOIN_ENABLED=True, INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid"):
                pages.append(Client().get(reverse("account-join")))
        for page in pages:
            self.assertContains(page, '<div id="terms"><div class="document-text"><h2>INTEVIA&#x27;s terms</h2><h3>2. What it costs</h3><p>Nothing')

    def test_the_terms_accepted_are_the_stored_ones(self):
        """The text, its version and its digest are the same after the page showed it and the person accepted it."""
        text = (TERMS / "plan_terms_text_b.md").read_text(encoding="utf-8")
        digest = sha256(text.encode()).hexdigest()
        row = models.OrganismEntitlementPolicyText.objects.create(policy_version=1000, accepted_text=text, text_sha256=digest)
        with patch.object(births, "plan_terms", return_value=row):
            check = self.germinate(constitution="no", votes="no")
            self.assertContains(check, "<h4>2. What it costs</h4>")
            self.assertNotContains(check, "## 2.")
            self.assertContains(self.birth(), " is born.")
        row.refresh_from_db()
        self.assertEqual((row.accepted_text, row.text_sha256), (text, digest))


OPEN = ("Voting", "The quorum is 10 people")


@override_settings(ALLOWED_HOSTS=["testserver"])
class OneOwnerTests(TransactionTestCase):
    """Whose rule a clause is, is the same wherever a person reads it, and nothing is lost in silence (direction 370)."""
    setUp, at, germinate, birth = PagesTests.setUp, PagesTests.at, PagesTests.germinate, PagesTests.birth
    confirmed, as_a_browser_sends, press_birth = PagesTests.confirmed, PagesTests.as_a_browser_sends, PagesTests.press_birth

    def born(self, *clauses, board=True, **answered):
        page, facts = self.confirmed(*clauses, board=board)
        self.press_birth(page, **{name.format(*(fact.pk for fact in facts)): value for name, value in answered.items()})
        return facts

    def sent(self, **answered):
        terms = births.plan_terms()
        return {"command": self.client.get(self.at("founding-birth")).context["command"], "plan": "free", "care": "on",
                "terms_version": str(terms.policy_version), **answered}

    def votes(self):
        return self.client.get(self.at("voting_rules"))

    def card(self, body="BOARD"):
        return next(card for card in voting_rules_check.cards(self.lo) if card["id"] == body + ".take_part")

    def say(self, card, **sent):
        return voting_rules_check.keep(self.lo, self.person, card, {"mark": card["mark"], **sent})

    def by_hand(self):
        form = voting_rules_page.ByHandForm({"take_part": "MAJORITY", "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no"})
        self.assertTrue(form.is_valid())
        return voting_rules_page.by_hand_differences(self.lo, form.cleaned_data, voting_rules.checked(self.lo))

    def test_a_clause_that_names_both_bodies_is_asked_about(self):
        """Finding 110. In the sentence or in the heading, with a Board or without one, INTEVIA takes no side."""
        for clause, board in ((("Quorum", "The quorum is 10 members including two trustees"), False),
                              (("Board and general meetings", "The quorum is 10 people"), True)):
            with self.subTest(clause):
                self.setUp()
                page, (fact,) = self.confirmed(clause, board=board)
                self.assertContains(page, f'name="whose-{fact.pk}"')
                self.assertNotContains(page, "This rule is for a Board")
                self.assertNotContains(page, "At least 10 people")

    def test_two_open_clauses_are_asked_about_with_their_owner(self):
        """Finding 111. INTEVIA asks which clause, and whose vote. A press that does not say whose keeps nothing."""
        self.born(("Written resolutions", "The quorum is 10 people"), ("Voting", "The quorum is 12 people"))
        card, page = self.card(), self.client.get(self.at("voting_rules_check"))
        self.assertContains(page, "Which clause does this rule come from?")
        self.assertContains(page, "Whose vote is this rule for?")
        self.assertContains(page, voting_rules.ASK_WHOSE)
        with self.assertRaisesMessage(ValueError, "Say whose vote this rule is for."):
            self.say(card, say="change", clause=str(card["clauses"][0]["pk"]), tp="MAJORITY")
        self.assertFalse(models.VotingRuleCheck.objects.exists())

    def test_what_was_checked_is_the_owner_on_every_page(self):
        """Finding 112. Checked as the members' rule, the clause is theirs on the voting page, by hand and in what main is sent,
        and it leaves the Board's card."""
        fact, = self.born(OPEN)
        self.assertEqual([row.get("nobodys") for row in self.by_hand()], [True])
        self.say(self.card(), say="read", whose="MEMBERS")
        page = self.votes()
        self.assertContains(page, voting_rules.HEADINGS["MEMBERS"][1], count=1)
        self.assertNotContains(page, voting_rules.HEADINGS["BOARD"][1])
        self.assertNotContains(page, voting_rules.NOBODYS[:-1])
        self.assertEqual([row["body"] for row in self.by_hand()], ["Your members"])
        self.assertEqual({law["body"] for law in voting_rules.as_switched_on(self.lo, "b", {})["provisions"]}, {"LO"})
        self.assertFalse(self.card()["found"])

    def test_a_later_check_is_the_newer_word_on_an_answer_of_birth(self):
        """Finding 112. The founder said the members', and then checked it as the Board's: the page names one owner, and says how."""
        fact, = self.born(OPEN, **{"whose-{0}": "MEMBERS"})
        card = self.card("MEMBERS")
        self.assertEqual(card["whose_before"], ["At Birth this was said to be the members’ rule."])
        self.say(card, say="read", whose="BOARD")
        page = self.votes()
        self.assertContains(page, "Clause 1 (quorum) was first taken as the members’ rule.")
        self.assertContains(page, "Clause 1 (quorum) is now taken as the Board’s rule, as it was checked.")
        self.assertContains(page, voting_rules.HEADINGS["BOARD"][1], count=1)
        self.assertNotContains(page, voting_rules.HEADINGS["MEMBERS"][1])

    def test_a_clause_checked_for_both_bodies_stands_under_both(self):
        """Finding 112, its control. Two people's checks are two owners, and neither hides the other."""
        fact, = self.born(OPEN)
        for body in ("BOARD", "MEMBERS"):
            voting_rules.say(self.lo, self.person, body, "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        for body in ("BOARD", "MEMBERS"):
            self.assertContains(self.votes(), voting_rules.HEADINGS[body][1], count=1)

    def test_a_trustees_clause_checked_for_the_members_too_stays_the_boards(self):
        """The Board's own line is not checked yet, so its clause does not leave it: nothing is lost in silence."""
        fact, = self.born(("Proceedings of trustees", "The quorum is four trustees"))
        voting_rules.say(self.lo, self.person, "MEMBERS", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 4}, fact.clause)
        for body in ("BOARD", "MEMBERS"):
            self.assertContains(self.votes(), voting_rules.HEADINGS[body][1], count=1)
        self.assertTrue(self.card()["found"])
        voting_rules.say(self.lo, self.person, "BOARD", "take_part", voting_rules.usual_rule("take_part"))
        self.assertNotContains(self.votes(), voting_rules.HEADINGS["BOARD"][1])
        self.assertEqual([self.card(body)["found"] for body in ("BOARD", "MEMBERS")], [False, True])

    def test_a_check_of_one_line_does_not_answer_for_the_other(self):
        """Finding 112. The clause's quorum is checked. Its majority is still nobody's."""
        fact, = self.born(OPEN)
        words = "Decisions require a simple majority"
        majority = models.ConstitutionFact.objects.create(reading=fact.reading, clause=fact.clause, key="majority", label="Majority",
                                                          found=words, quote=words, confirmed=True)
        voting_rules.say(self.lo, self.person, "MEMBERS", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        self.assertEqual(list(voting_rules.placed(self.lo)[1]), [majority.pk])

    def test_a_rule_for_a_board_that_does_not_exist_counts_nowhere(self):
        """Finding 113. An old Board check stays on the record. It is not compared, sent to main or shown as how votes are counted."""
        fact, = self.born(("Trustees", "The quorum is four trustees"), board=False)
        voting_rules._write_check(self.lo, body="BOARD", line="take_part", clause=fact.clause, checked_by=self.person, clause_number="1",
                                  rule={"quorum_form": "ABSOLUTE", "quorum_value": 4}, clause_words=voting_rules.clause_words(fact.clause))
        self.assertEqual((voting_rules.checked(self.lo), self.by_hand()), ({}, []))
        self.assertEqual(voting_rules.as_switched_on(self.lo, None, {})["provisions"], [])
        for line in voting_rules.CHECKED_LINES:
            voting_rules.say(self.lo, self.person, "MEMBERS", line, voting_rules.usual_rule(line))
        self.assertEqual([body["body"] for body in voting_rules.shown_before_on(self.lo, None, {})[0]], ["Your members"])
        self.assertTrue(models.VotingRuleCheck.objects.filter(body="BOARD").exists())

    def test_voting_that_is_on_does_not_answer_for_a_clause_that_nobody_placed(self):
        """Finding 112. The notice stays, and no longer promises an answer that this page cannot take."""
        self.born(OPEN)
        held = cq.settings(credential=self.person.credential, organism_uuid=self.lo.organism_id)
        held["settings"]["enabled"] = True
        with patch.object(voting_rules_page.cq, "settings", return_value=held):
            page = self.votes()
        self.assertContains(page, voting_rules.NOBODYS[:-1])
        self.assertContains(page, "INTEVIA does not count votes by it.")
        self.assertNotContains(page, "until your Organisation Coordinator says")

    def test_a_voting_page_that_cannot_be_read_says_so(self):
        """Finding 114. The same fault gives the same page in all three places, with no rule left out in silence."""
        self.born(OPEN)
        for fault in ("no_board_lines", "to_check", "clauses_to_name"):
            for name in ("voting_rules", "voting_rules_check", "voting_rules_by_hand"):
                with patch.object(voting_rules, fault, side_effect=DatabaseError("made up")) as called:
                    page = self.client.get(self.at(name))
                if called.called:
                    with self.subTest(name, fault=fault):
                        self.assertContains(page, "INTEVIA could not open this page.", status_code=503)

    def test_a_check_that_cannot_be_saved_says_so(self):
        """Finding 114. The page stays, with the rule, and says that nothing was kept."""
        self.born(OPEN)
        card = self.card()
        with patch.object(voting_rules, "say", side_effect=DatabaseError("made up")):
            page = self.client.post(self.at("voting_rules_check"), {"line": card["id"], "mark": card["mark"], "say": "read", "whose": "MEMBERS"})
        self.assertContains(page, voting_rules_check.NOT_SAVED, status_code=503)

    def test_birth_says_when_the_rules_cannot_be_read(self):
        """Finding 114. Birth does not say that no rule was found, and does not wait for the rules."""
        self.confirmed(OPEN, board=True)
        with patch.object(voting_rules, "for_organisation", side_effect=DatabaseError("made up")):
            page = self.client.get(self.at("founding-birth"))
        self.assertNotContains(page, "INTEVIA found no voting rule")
        self.assertContains(page, "INTEVIA could not read your voting rules.")
        self.assertContains(page, "Birth this organisation")

    def test_answers_that_are_not_saved_are_none_of_them_kept_and_the_founder_is_told(self):
        """Finding 115. One of two answers is written, and the second fails."""
        page, facts = self.confirmed(OPEN, ("Written resolutions", "The quorum is 12 people"), board=True)
        keep, written = voting_rules._keep_answer, []

        def fails(*args):
            if written:
                raise DatabaseError("made up")
            written.append(keep(*args))
        sent = self.sent(accept="on", **{f"whose-{fact.pk}": "MEMBERS" for fact in facts})
        with patch.object(voting_rules, "_keep_answer", side_effect=fails):
            born = self.client.post(self.at("founding-birth"), sent, follow=True)
        self.assertEqual(len(written), 1)
        for line in founding_birth.NOT_KEPT:  # Each a paragraph of its own: no mark of a new line is shown (finding 128).
            self.assertContains(born, f"<p>{line}</p>", html=True)
        self.assertContains(born, " is born.")
        self.assertFalse(models.VotingRuleChoice.objects.exists())

    def test_a_saved_answer_is_shown_as_saved_and_not_as_a_box_to_clear(self):
        """Finding 116. No Board: the first press left the plan's terms unticked, and its answer is on the record."""
        page, (fact,) = self.confirmed(OPEN, board=False)
        self.assertContains(page, f'type="checkbox" name="whose-{fact.pk}"')
        again = self.client.post(self.at("founding-birth"), self.sent(**{f"whose-{fact.pk}": "MEMBERS"}))
        self.assertContains(again, "It is recorded as your members' rule.", status_code=400)
        self.assertNotContains(again, f'name="whose-{fact.pk}"', status_code=400)
        self.assertEqual(voting_rules.chosen(self.lo)["whose"], {fact.pk: "MEMBERS"})

    def test_before_voting_is_on_a_rule_of_the_constitution_is_not_said_to_change_by_a_vote(self):
        """Finding 338. The preview marks a rule with its clause, and says who changes it, as the page does once voting is on.
        Where no rule has a clause, or there is no Board, every rule is decided by vote."""
        vote = "After that, these rules are decided by vote."
        fact, = self.born(OPEN)
        self.assertContains(self.votes(), vote)
        voting_rules.say(self.lo, self.person, "MEMBERS", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        page = self.votes()
        self.assertContains(page, "Constitution, clause 1")
        self.assertNotContains(page, vote)
        for line in ("The Organisation Coordinator switches voting on.", "After that, your constitution sets the rules marked with a clause.",
                     "They change when the constitution changes.", "The others are decided by vote."):
            self.assertContains(page, f"<p>{line}</p>", html=True)
        # Without a Board, voting is switched on by hand, and main then cites no clause: every rule is decided by vote.
        self.setUp()
        fact, = self.born(OPEN, board=False)
        voting_rules.say(self.lo, self.person, "MEMBERS", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        self.assertContains(self.votes(), vote)

    def on(self):
        """The settings of the organisation, as they are read once voting is on."""
        held = cq.settings(credential=self.person.credential, organism_uuid=self.lo.organism_id)
        held["settings"]["enabled"] = True
        return patch.object(voting_rules_page.cq, "settings", return_value=held)

    def test_a_check_moves_the_clause_to_the_card_of_its_owner(self):
        """Finding 123. The founder said the Board's, and the check says the members': card, by hand and voting page agree."""
        fact, = self.born(OPEN, **{"whose-{0}": "BOARD"})
        self.say(self.card(), say="read", whose="MEMBERS")
        self.assertEqual([self.card(body)["found"] for body in ("BOARD", "MEMBERS")], [False, True])
        self.assertEqual([row["body"] for row in self.by_hand()], ["Your members"])

    def test_a_clause_checked_for_both_bodies_is_on_both_cards_and_in_both_previews(self):
        """Findings 123 and 127. Two people's checks: each card has the clause, and each preview has the rule that is sent."""
        fact, = self.born(OPEN)
        for body in ("BOARD", "MEMBERS"):
            voting_rules.say(self.lo, self.person, body, "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        self.assertEqual([self.card(body)["found"] for body in ("BOARD", "MEMBERS")], [True, True])
        self.assertEqual([(body["lines"][0]["words"], body["lines"][0]["clause"]) for body in self.votes().context["bodies"]],
                         [("At least 10 people", "1"), ("At least 10 people", "1")])

    def test_a_clause_left_open_is_on_the_card_of_the_body_its_heading_names(self):
        """Finding 314. Both cards show it and ask whose it is. Neither says that INTEVIA found nothing, or offers a usual rule."""
        nothing = "INTEVIA found nothing in your constitution about this."
        for heading, words, owner, other in (("Management Committee", "The quorum is three members", "BOARD", "MEMBERS"),
                                             ("Members' decisions", "The quorum is three trustees", "MEMBERS", "BOARD")):
            for said, left in ((owner, other), (other, owner)):
                with self.subTest(heading, said=said):
                    self.setUp()
                    fact, = self.born((heading, words))
                    page = self.client.get(self.at("voting_rules_check"))
                    # The two majorities, of which this constitution says nothing.
                    self.assertContains(page, nothing, 1)
                    self.assertContains(page, "INTEVIA found no rule for the Board's votes in Discussion.", 1)
                    for body in ("BOARD", "MEMBERS"):
                        card = self.card(body)
                        self.assertEqual([clause["pk"] for clause in card["clauses"]], [fact.clause_id])
                        self.assertEqual((card["ask"], card["ask_whose"], card["rule"]), (voting_rules.ASK_WHOSE, True, None))
                    self.say(self.card(owner), say="change", whose=said, tp="ABSOLUTE", tp_value="3")
                    self.assertEqual((self.card(said)["found"], self.card(left)["found"]), (True, False))

    def test_a_body_with_a_rule_of_its_own_is_not_asked_about_an_open_clause(self):
        """Finding 314, beside it. The Board's own clause stands as INTEVIA read it, and the open one is asked on the members' card."""
        own, open_ = self.born(("Trustees' decisions", "The quorum is four trustees"), ("Trustees' decisions", "The quorum is ten members"))
        self.assertEqual([clause["pk"] for clause in self.card()["clauses"]], [own.clause_id])
        self.assertEqual(self.card()["rule"], {"quorum_form": "ABSOLUTE", "quorum_value": 4})
        self.assertEqual([clause["pk"] for clause in self.card("MEMBERS")["clauses"]], [open_.clause_id])

    def test_without_a_board_the_preview_is_the_members_checked_rule(self):
        """Findings 123 and 127, with no Board: one card, one preview, and both are the members'."""
        fact, = self.born(OPEN, board=False)
        voting_rules.say(self.lo, self.person, "MEMBERS", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 10}, fact.clause)
        self.assertTrue(self.card("MEMBERS")["found"])
        self.assertEqual([(body["heading"], body["lines"][0]["words"]) for body in self.votes().context["bodies"]],
                         [(voting_rules.HEADINGS["MEMBERS"][0], "At least 10 people")])

    def test_our_rule_is_something_else_names_an_owner_and_counts_nothing(self):
        """Finding 123. The clause goes to the members' card, which waits, and no rule stands for a vote."""
        fact, = self.born(OPEN)
        self.say(self.card(), say="other", whose="MEMBERS")
        card = self.card("MEMBERS")
        self.assertEqual((card["waiting"], [clause["pk"] for clause in card["clauses"]]), (True, [fact.clause_id]))
        self.assertNotIn(("MEMBERS", "take_part"), voting_rules.checked(self.lo))

    def test_a_special_majority_that_nobody_placed_is_shown(self):
        """Finding 124. A majority for one kind of decision has no owner: it stands on the voting page and beside the rules by hand."""
        quorum, = self.born(OPEN)
        words = "Amending the constitution requires a two thirds majority"
        fact = models.ConstitutionFact.objects.create(reading=quorum.reading, clause=quorum.clause, key="majority", label="Majority",
                                                      found=words, quote=words, confirmed=True)
        self.assertIn(fact.pk, voting_rules.placed(self.lo)[1])
        self.assertIn(words, [row["said"] for row in self.by_hand()])
        self.assertContains(self.votes(), words)

    def test_an_unplaced_quorum_is_not_called_silence(self):
        """Finding 124. Voting is on and a clause has no owner: no line says that the constitution does not say."""
        self.born(OPEN)
        with self.on():
            page = self.votes()
        self.assertContains(page, "INTEVIA does not count votes by it.")
        self.assertNotContains(page, "Your constitution does not say.")

    def test_a_fault_in_one_reading_is_said_by_each_page_that_uses_it(self):
        """Finding 125. The Board's size, who the Coordinator is, and the comparison: a fault is never an answer."""
        self.born(OPEN)
        self.say(self.card(), say="read", whose="MEMBERS")
        both = ("voting_rules", "voting_rules_check")
        for name, target, fault, pages in (("seats", voting_rules.answers, "kept", both), ("Coordinator", board_seats, "_coordinator", ("voting_rules",)),
                                           ("comparison", voting_rules, "differences", ("voting_rules",))):
            for page in pages:
                with self.subTest(name, page=page), self.on() if name == "comparison" else nullcontext(), \
                        patch.object(target, fault, side_effect=DatabaseError("made up")) as hit:
                    self.assertContains(self.client.get(self.at(page)), "INTEVIA could not open this page.", status_code=503)
                    self.assertTrue(hit.called)

    def test_a_fault_in_the_comparison_by_hand_records_nothing(self):
        """Finding 125. The press is told that it could not be done, and is not told that nothing differs."""
        self.born(OPEN)
        form = self.client.get(self.at("voting_rules_by_hand"))
        sent = dict(take_part="MAJORITY", carried="MAJORITY", base="VOTES_CAST", abstain="no", key=str(form.context["key"]), seen=form.context["seen"])
        with patch.object(voting_rules_page, "by_hand_differences", side_effect=DatabaseError("made up")) as hit:
            self.assertEqual(self.client.post(self.at("voting_rules_by_hand"), sent).status_code, 503)
        self.assertTrue(hit.called)

    def test_of_two_clauses_the_one_answered_at_birth_is_named(self):
        """Finding 126. Two clauses stand on the card, and the founder answered for one."""
        self.born(OPEN, ("Written resolutions", "The quorum is 12 people"), **{"whose-{0}": "BOARD"})
        self.assertEqual(self.card()["whose_before"], ["At Birth clause 1 was said to be the Board\u2019s rule."])
