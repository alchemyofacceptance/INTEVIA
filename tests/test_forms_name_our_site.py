"""A page with a form that sends is never sent out with "no-referrer": Chrome then names no site ("Origin: null") and Django refuses the form (direction 235)."""

import re
from pathlib import Path

from django.conf import settings
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver

from tests.s015_0021_support import register_test_learner
from tests.test_uc1_office_page import signed_in

ROOT = Path(__file__).resolve().parents[1]
CODE = ("core", "src", "intevia", "email_foundation")
SENDS = re.compile(r"<form\b[^>]*\bmethod=[\"']?post", re.IGNORECASE)
FORM_TAG = re.compile(r"<form\b[^>]*>", re.IGNORECASE)
NAMES_NOTHING = "no-referrer"
# Every place in the code that says "no-referrer", and why it may. Each is one line. A new one is a decision: the
# page must hold no form, or the words must be about a link and not about a page.
MAY_SAY_IT = {
    # The page a signed-out person sees at an Apply link, and the page that says the link is not current
    # (direction 484). The address of both holds the shared link. No form: held by
    # tests/test_birthing_card_presses.py and tests/test_application_entry.py.
    "core/application_entry.py": 2,
    # An attribute on one link to another site, in a person's own words.
    "src/intevia/services/text_display.py": 1,
}


def files(*suffixes):
    for folder in CODE:
        for path in sorted((ROOT / folder).rglob("*")):
            if path.suffix in suffixes and "vendor" not in path.parts and path.is_file():
                yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def addresses_without_parts(patterns, before=""):
    """Every address of the site that is one fixed address, as the site's own list gives it."""
    for item in patterns:
        words = before + str(item.pattern)
        if isinstance(item, URLResolver):
            yield from addresses_without_parts(item.url_patterns, words)
        elif isinstance(item, URLPattern) and not re.search(r"[<(\\^$*?\[]", words):
            yield "/" + words


class NoPageWithAFormNamesNothingTests(SimpleTestCase):
    def test_the_whole_site_names_itself_and_only_known_places_differ(self):
        """Direction 235. The site's own policy is Django's same-origin, and no code sets another for a page unless it is on the list here."""
        self.assertEqual(settings.SECURE_REFERRER_POLICY, "same-origin")
        self.assertEqual(settings.MIDDLEWARE[0], "django.middleware.security.SecurityMiddleware")
        said, other = {}, []
        for name, words in files(".py"):
            count = sum(NAMES_NOTHING in line for line in words.splitlines())
            if count:
                said[name] = count
            if "SECURE_REFERRER_POLICY" in words:
                other.append(name)
        self.assertEqual(said, MAY_SAY_IT, "A page that sends a form must not be sent out with no-referrer.")
        self.assertEqual(other, [], "The policy is Django's own, and no settings file changes it.")

    def test_no_template_or_script_takes_our_name_off_what_it_sends(self):
        """Direction 235. No page sets a policy in a meta tag, no form carries one, and no script posts under no-referrer."""
        wrong = []
        for name, words in files(".html"):
            if re.search(r"<meta\b[^>]*\bname=[\"']?referrer", words, re.IGNORECASE):
                wrong.append(name + ": a meta tag")
            wrong += [name + ": a form" for tag in FORM_TAG.findall(words) if "referrer" in tag.lower()]
        for name, words in files(".js"):
            for call in re.split(r"\bfetch\(", words)[1:]:
                options = call.split("});", 1)[0]
                if NAMES_NOTHING in options and re.search(r"method:\s*[\"']POST", options):
                    wrong.append(name + ": a script that posts")
        self.assertEqual(wrong, [])


@override_settings(ALLOWED_HOSTS=["testserver"], SETTINGS_MODULE="intevia.alpha_settings",
                   INTEVIA_ACCOUNT_PAGES_ENABLED=True, INTEVIA_ACCOUNT_JOIN_ENABLED=True)
class EveryFixedAddressTests(TransactionTestCase):
    def test_every_page_with_a_form_goes_out_under_our_own_name(self):
        """Direction 235. Each fixed address is opened signed out and signed in. Every page that holds a form which sends goes out with same-origin. A page added later is opened too."""
        person = register_test_learner(username="meadow")
        with_forms = set()
        for client in (Client(), signed_in(person)):
            for address in sorted(set(addresses_without_parts(get_resolver().url_patterns))):
                if address.startswith("/admin/"):
                    continue
                page = client.get(address)
                if page.streaming or not SENDS.search(page.content.decode("utf-8", "replace")):
                    continue
                with self.subTest(address=address):
                    self.assertEqual(page.headers.get("Referrer-Policy"), "same-origin")
                with_forms.add(address)
        # Confirming, the codes and two-factor need a person part-way through: tests/test_account_browser_forms.py.
        known = {"/login/", "/join/", "/join/check/", "/join/correct/", "/forgotten-password/", "/choose-password/",
                 "/you/", "/you/password/"}
        self.assertEqual(known - with_forms, set(), "The test must see the forms it is about.")
