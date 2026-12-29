"""A form drawn by an include that ends in "only" must be handed the security token, or its press answers 403 (direction 221)."""

import re
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support, support_look
from tests import test_circle_vacancy_episode as vacancy
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import board_with_a_confirmed_constitution, yes_to_every_suggestion

TEMPLATES = Path(__file__).resolve().parents[1] / "core" / "templates"
INCLUDE = re.compile(r"""{% include ['"]([^'"]+)['"]([^%]*)%}""")


def token_in(page, action):
    """The token inside the one form that goes to this address, or None."""
    form = re.search(r'<form[^>]*action="' + re.escape(action) + r'"[^>]*>(.*?)</form>', page, re.DOTALL)
    held = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form[1]) if form else None
    return held[1] if held else None


class EveryIncludedFormTests(SimpleTestCase):
    def test_no_include_leaves_the_token_behind(self):
        """TAR-1: "only" hands an included page nothing it is not given, the token among them."""
        pages = {path.relative_to(TEMPLATES).as_posix(): path.read_text(encoding="utf-8") for path in TEMPLATES.rglob("*.html")}
        forms = {name for name, words in pages.items() if "{% csrf_token %}" in words}
        lost = [f"{name} includes {found[1]}" for name, words in pages.items() for found in INCLUDE.finditer(words)
                if found[1] in forms and re.search(r"\bonly\b", found[2]) and "csrf_token=csrf_token" not in found[2]]
        self.assertEqual(lost, [])


@override_settings(ALLOWED_HOSTS=["testserver"])
class PressesAsABrowserSendsThemTests(TransactionTestCase):
    def test_letting_support_look_and_switching_voting_on_are_accepted(self):
        """TAR-1: Django's test client skips the check of the token. Here it is on, as it is for a browser."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        founder = people[0]
        client = signed_in(founder)
        client.handler.enforce_csrf_checks = True
        # Voting, on the Board's page.
        from tests.test_voting_rules_with_database import outside_answer
        outside_answer(lo, people[0])
        yes_to_every_suggestion(lo, founder)
        page = client.get(reverse("circle_page", args=[lo.organism_id, models.Circle.objects.get(
            parent_organism=lo, kind="GOVERNANCE").circle_uuid])).content.decode()
        press = reverse("board_voting_on", args=[lo.organism_id])
        shown = re.search(r'name="shown" value="([0-9a-f]*)"', page)[1]
        self.assertEqual(client.post(press, {"shown": shown}).status_code, 403, "Without the token the press is refused.")
        self.assertEqual(client.post(press, {"shown": shown, "csrfmiddlewaretoken": token_in(page, press)}).status_code, 302)
        # Let Support look, on the page an Organisation Coordinator is given.
        circle = vacancy.form_with_members()[1]
        with patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: circle, support.TECHNOLOGY_CIRCLE: None}):
            asked = support.ask(people[1], key="5f0c7f0e-4c3e-4b7e-9d55-1f2b0a6c9d11", kind="PROBLEM", about="Voting",
                                words="Help.", organisation=lo)
            here = reverse("support_look_let", args=[asked.request_uuid])
            for act in ("let-look", "stop-look"):
                page = client.get(here).content.decode()
                key = re.search(r'name="look" value="([^"]+)"', page)
                sent = client.post(here, {"act": act, "look": key[1] if key else "", "csrfmiddlewaretoken": token_in(page, here)})
                self.assertEqual(sent.status_code, 302, act)
            self.assertIsNone(support_look.current(asked))
