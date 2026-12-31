"""Support, box S8 (direction 168): the words "ask INTEVIA Support" are the way to the form, which knows where the person came from."""

from uuid import uuid4

from django.template import Context, Template
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from tests import test_law_acts as law
from tests.test_uc1_office_page import signed_in


class TheWordsAreTheLinkTests(SimpleTestCase):
    def test_a_sentence_that_says_ask_intevia_support_links_to_the_form_and_stays_escaped(self):
        """TAR-1: S8 link. In a refusal's sentence the words "ask INTEVIA Support" are the link to the form with the page's name; other text, and markup in it, stays as plain text."""
        shown = Template('{% load support_ui %}{{ line|ask_support:"reading" }}').render(Context(
            {"line": "If <b>this</b> continues, ask INTEVIA Support."}))
        self.assertEqual(shown, 'If &lt;b&gt;this&lt;/b&gt; continues, <a href="' + reverse("support_ask")
                         + '?from=reading">ask INTEVIA Support</a>.')
        plain = Template("{% load support_ui %}{{ line|ask_support }}").render(Context({"line": "Nothing was changed."}))
        self.assertEqual(plain, "Nothing was changed.")

    def test_a_refusal_to_join_a_circle_offers_the_form_and_no_email_address(self):
        """TAR-1: S9. The fifth line of a Circle refusal reads "If you need help, ask INTEVIA Support.", its words are the link, and no email address is printed."""
        from django.template.loader import render_to_string

        from core import circle_join
        shown = render_to_string("core/components/circle_join_notice.html",
                                 {"parts": ("One.", "Two.", "Three.", "Four.", circle_join._help_line(True))})
        self.assertIn('<a href="' + reverse("support_ask") + '">ask INTEVIA Support</a>.', shown)
        self.assertNotIn("@", shown)


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_SUPPORT_ADDRESS="help@example.invalid")
class TheSignInPageTests(TransactionTestCase):
    def test_a_person_who_cannot_sign_in_is_given_the_support_address(self):
        """TAR-1: C1-1827, WN7. The sign-in page says where to write when a person cannot sign in, since the form needs an account."""
        from django.test import Client
        page = Client().get(reverse("login"))
        self.assertContains(page, "If you cannot sign in, write to")
        self.assertContains(page, "mailto:help@example.invalid")


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheFormKnowsWhereYouCameFromTests(TransactionTestCase):
    def test_the_form_says_where_the_person_came_from_and_keeps_the_announcement(self):
        """TAR-1: S8 from, C1-1383. Opened from a Reading List refusal the form says so; opened from an announcement it sends a request that keeps which announcement; a made-up page name is not shown."""
        lo, founder = law.ordinary_birth(offering_choice="FREE")
        me, form = signed_in(founder), reverse("support_ask")
        self.assertContains(me.get(form + "?from=reading"), "You came here from: your Reading List")
        self.assertNotContains(me.get(form + "?from=<script>"), "You came here from")
        from tests.test_platform_announcements import team, announce
        announcement = str(announce(*team()).reference)
        self.assertEqual(me.get(form + "?from=announcement&about=" + str(uuid4())).status_code, 404)
        opened = me.get(form + "?from=announcement&about=" + announcement)
        self.assertContains(opened, "You came here from: an announcement from INTEVIA")
        self.assertContains(opened, announcement)
        sent = me.post(form, {"key": str(opened.context["form"].initial["key"]), "origin": opened.context["origin"],
                              "kind": "QUESTION", "about": "What changes for us?",
                              "words": "Does this change our terms?", "came_from": "announcement",
                              "about_record": announcement})
        self.assertEqual(sent.status_code, 302)
        made = models.SupportRequest.objects.get()
        self.assertEqual((made.came_from, made.about_record, made.living_organism), ("announcement", announcement, lo))


@override_settings(ALLOWED_HOSTS=['testserver'])
class VoteProblemSupportTests(TransactionTestCase):
    def test_vote_problem_form_preserves_which_case_and_its_reference(self):
        """The request keeps the same reference and which kind of vote problem the person came from."""
        lo, founder = law.ordinary_birth(offering_choice='FREE')
        client, page = signed_in(founder), reverse('support_ask')
        for place in ('vote', 'vote_confirm'):
            ref, key = str(uuid4()), uuid4()
            opened = client.get(page, {'from': place, 'about': ref})
            self.assertContains(opened, 'Support reference: ' + ref)
            sent = client.post(page, {'came_from': place, 'about_record': ref, 'key': str(key),
                                      'kind': 'QUESTION', 'about': 'Vote', 'words': 'Please help.'})
            self.assertEqual(sent.status_code, 302)
            made = models.SupportRequest.objects.get(request_uuid=key)
            self.assertEqual((made.came_from, made.about_record), (place, ref))
