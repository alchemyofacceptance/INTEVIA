"""Direction 358. Earlier answers and the names attached to members' records."""
import ast
from datetime import date
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, policy_add, voting_rules as rules
from src.intevia.services import first_laws
from tests import ilc_entry_support as ilc, test_law_acts as law, test_policy_add as policies
from tests import test_voting_rules_with_database as fixtures, test_what_the_founder_saw as founder_saw
from tests.test_uc1_office_page import signed_in


def cut(person):
    # Owner fixture, as in the voting rule tests. The project's trigger records the cut.
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])


@override_settings(ALLOWED_HOSTS=["testserver"])
class AnswerHistoryTests(TransactionTestCase):
    def test_the_checker_is_shown_by_the_current_name_rule(self):
        """87. After the checker's name is cut, another Coordinator sees 'Checked by Former member' on the check page."""
        lo, _, (founder, other, _), _ = fixtures.board_with_a_confirmed_constitution()
        ilc.appoint_coordinator(lo, founder, other)
        fixtures.yes_to_every_suggestion(lo, founder)
        cut(founder)
        html = signed_in(other).get(reverse("voting_rules_check", args=[lo.organism_id]))
        self.assertTrue(b"Checked by Former member on " in html.content)

    def test_a_policy_preview_uses_the_same_name_as_the_law(self):
        """87. After the name is cut, the tested law line and policy preview show 'Former member'."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        data = policies.PolicyRecordTests.FORM
        binding = policy_add.record(founder.credential, lo.organism_id,
                                    data | {"key": uuid4(), "agreed_on": date(2024, 3, 5)}, "")
        cut(founder)
        preview = signed_in(founder).post(reverse("policy_add", args=[lo.organism_id]),
                                          data | {"key": str(uuid4()), "do": "check"})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(("by Former member on " in first_laws.line_for_binding(binding),
                          b"Former member entered it today" in preview.content), (True, True))

    def test_the_superseded_answer_keeps_its_speaker_and_day(self):
        """75. A superseded rounding answer appears once, and after its author's name is cut it is attributed to 'Former member'."""
        lo, _, (founder, other, reader), _ = fixtures.board_with_a_confirmed_constitution(
            quorum="The quorum is two trustees or one quarter of the trustees, whichever is the greater")
        ilc.appoint_coordinator(lo, founder, other)
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        rules._keep_answer(fact.pk, "rounding", "NEAREST", founder)
        old, = rules.chosen_lines(lo)
        said = old.replace("the share is rounded to the nearest", "the share was rounded to the nearest")
        mark = rules.rounding_asked(lo)[0]["mark"]
        form = {f"round-{fact.pk}": "UP", f"seen-{fact.pk}": mark}
        client = signed_in(other)
        for _ in range(2):
            client.post(reverse("voting_rules_rounding", args=[lo.organism_id]), form)
        self.assertEqual(rules.chosen(lo)["rounding"][fact.pk], "UP")
        url = reverse("voting_rules", args=[lo.organism_id])
        view = signed_in(reader)
        self.assertEqual(unescape(view.get(url).content.decode()).count(said), 1)
        cut(founder)
        after = unescape(view.get(url).content.decode())
        self.assertNotIn(said, after)
        self.assertIn("Said by Former member on ", after)

    def test_the_page_opens_where_the_question_about_rounding_cannot_be_read(self):
        """C1-2320 and ruling ADQ: a failed rounding-question read leaves the page open with the tested notice, which is absent on a normal read."""
        lo, _, people, _ = fixtures.board_with_a_confirmed_constitution()
        page = reverse("voting_rules", args=[lo.organism_id])
        with patch.object(rules, "rounding_asked", side_effect=DatabaseError("a controlled stop")), \
                self.assertLogs("core.voting_rules_page", "ERROR"):
            shown = signed_in(people[0]).get(page)
        self.assertEqual(shown.status_code, 200)
        self.assertNotContains(shown, "How is the share in clause")
        said = ("INTEVIA could not check one thing on this page",
                "INTEVIA could not read whether your constitution leaves the rounding of a share open.",
                "The rest of this page was read as usual.", "Open this page again later.")
        for words in said:
            self.assertContains(shown, words, count=1)
        # A page that was read, and has nothing to ask, does not say so.
        self.assertNotContains(signed_in(people[0]).get(page), said[0])


@override_settings(ALLOWED_HOSTS=["testserver"])
class SecondAnswerTests(TransactionTestCase):
    for name in ("setUp", "at", "germinate", "birth", "confirmed", "as_a_browser_sends", "press_birth",
                 "born", "sent", "votes", "card", "say"):
        locals()[name] = getattr(founder_saw.OneOwnerTests, name)

    def test_a_second_answer_is_not_called_the_first(self):
        """404. After Board, members and Board answers, the tested page calls the first two past answers and the last one current."""
        fact, = self.born(founder_saw.OPEN, **{"whose-{0}": "BOARD"})
        rules.keep(self.lo, self.person, {f"whose-{fact.pk}": "MEMBERS"})
        self.assertEqual(rules.chosen(self.lo)["whose"][fact.pk], "MEMBERS")
        self.say(self.card("MEMBERS"), say="read", whose="BOARD")
        page = self.votes()
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "was first taken as the members’ rule.")
        for words in ("was taken as the Board’s rule.", "was taken as the members’ rule.",
                      "is now taken as the Board’s rule"):
            self.assertContains(page, words)


class EarlierWordsTests(SimpleTestCase):
    def test_an_earlier_answer_about_rounding_is_said_in_the_past(self):
        """Direction 366, point 2: the three tested earlier rounding answers say 'was rounded'."""
        fact = SimpleNamespace(clause=SimpleNamespace(number=15), label="Quorum")
        rows = [SimpleNamespace(fact=fact, answer="rounding", value=value, unnamed=True, speaker_id=None)
                for value in ("NEAREST", "UP", "DOWN")]
        with patch.object(models.EarlierClauseAnswer.objects, "filter") as found, \
                patch("src.intevia.services.person_names.shown_names", return_value={}):
            found.return_value.select_related.return_value.order_by.return_value = rows
            lines = rules.earlier_lines(object())
        self.assertEqual([line.split(". ")[0] for line in lines],
                         ["Clause 15: the share was rounded to the nearest whole person",
                          "Clause 15: the share was rounded up", "Clause 15: the share was rounded down"])

    def test_an_earlier_answer_about_whose_rule_it_is_is_said_in_the_past(self):
        """Direction 396: the tested earlier Board answer is worded in the past."""
        fact = SimpleNamespace(clause=SimpleNamespace(number=15), label="Quorum")
        self.assertEqual(rules._answer_line(fact, "whose", "BOARD", "Said.", earlier=True),
                         f"Clause 15 (quorum) was taken as {rules.OWNED['BOARD']} rule. Said.")


class HelperNamesTests(SimpleTestCase):
    def test_the_two_rounding_helpers_have_distinct_names(self):
        """358. The voting-rules module has no duplicate top-level function names."""
        module = ast.parse(Path(rules.__file__).read_text(encoding="utf-8"))
        names = [node.name for node in module.body if isinstance(node, ast.FunctionDef)]
        self.assertEqual(len(set(names)), len(names))
