"""The presses of the Birthing card and of the Board's page as a browser sends them, each with its own token (direction 226, finding 3)."""

import re
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.founding import constitution_words, governing_document
from tests import test_founding_birth as births
from tests.test_uc1_office_page import signed_in
from tests.test_voting_rules_with_database import board_with_a_confirmed_constitution, yes_to_every_suggestion

# The helper and the first test are A29 A3's, word for word (tests/test_presses_carry_their_token.py, release 3).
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
    def pressed(self, client, home, address, fields, expected, **headers):
        """Refused without the token, and accepted with the one the form itself carries."""
        self.assertEqual(client.post(address, fields, **headers).status_code, 403, "Without the token the press is refused.")
        token = token_in(client.get(home).content.decode(), address)
        self.assertIsNotNone(token, f"The form that goes to {address} carries no token.")
        reply = client.post(address, dict(fields, csrfmiddlewaretoken=token), **headers)
        self.assertEqual(reply.status_code, expected)
        return reply

    def test_the_three_presses_of_the_birthing_card_are_accepted(self):
        """Direction 226, finding 3. Record your governing document, record your constitution's words and copy the Apply link are each accepted from the organisation's home."""
        births.BirthTests.setUp(self)
        births.BirthTests.germinated(self, constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04",
                                     board="yes", on_board="yes", smallest="3", seats="5")
        with patch.object(governing_document, "record", side_effect=RuntimeError("stopped")):
            self.client.post(self.url, births.BirthTests.press(self, applications="on"))
        org, client = [self.lo.organism_id], self.client
        home = reverse("organisation_home", args=org)
        self.assertContains(client.get(home), 'class="card field-stack page-width founding-card"')
        client.handler.enforce_csrf_checks = True
        intent = re.search(r'name="intent" value="([^"]+)"', client.get(home).content.decode())[1]
        reply = self.pressed(client, home, reverse("application_link", args=org), {"intent": intent}, 200,
                             HTTP_ACCEPT="application/json")
        self.assertTrue(reply.json()["link"])
        # No copy was brought here, so the card is shown the state in which it is owed. The press goes to its own page.
        with patch.object(constitution_words, "owed", return_value=True):
            self.pressed(client, home, reverse("founding-record-constitution", args=org), {}, 302)
        self.pressed(client, home, reverse("founding-record-document", args=org), {}, 302)
        self.assertNotContains(client.get(home), governing_document.NOT_RECORDED)

    def test_switching_voting_on_is_accepted(self):
        """TAR-1: Django's test client skips the check of the token. Here it is on, as it is for a browser."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        client = signed_in(people[0])
        client.handler.enforce_csrf_checks = True
        from tests.test_voting_rules_with_database import outside_answer
        outside_answer(lo, people[0])
        yes_to_every_suggestion(lo, people[0])
        here = reverse("circle_page", args=[lo.organism_id, models.Circle.objects.get(
            parent_organism=lo, kind="GOVERNANCE").circle_uuid])
        shown = re.search(r'name="shown" value="([0-9a-f]*)"', client.get(here).content.decode())[1]
        self.pressed(client, here, reverse("board_voting_on", args=[lo.organism_id]), {"shown": shown}, 302)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ApplyEntryTests(TransactionTestCase):
    def test_the_page_an_apply_link_opens_sends_its_address_nowhere(self):
        """Direction 226. Its address holds the shared link. It has no form, so it may keep the strictest rule."""
        page = self.client.get(reverse("organisation_apply", kwargs={"token": "synthetic-shared-link"}))
        self.assertEqual((page.status_code, page["Referrer-Policy"]), (404, "no-referrer"))
        self.assertNotContains(page, "<form", status_code=404)
