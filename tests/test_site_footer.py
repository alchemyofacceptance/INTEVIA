"""The footer of a visitor's page, and the same links under You (rulings HN1 and IL2, direction 778)."""
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import views


@override_settings(ALLOWED_HOSTS=["testserver"])
@patch("core.accounts.join._terms", new=lambda: None)
class SiteFooterTests(SimpleTestCase):
    def sign_in_page(self):
        with patch("django.contrib.auth.middleware.get_user", return_value=AnonymousUser()), \
                patch.object(views, "wrong_passwords_held", return_value=False):
            return self.client.get(reverse("login"))

    def test_a_visitor_reads_the_release_and_can_open_the_source_code(self):
        """Before signing in, a stranger sees INTEVIA's version, linked to what has changed, and a link named "Source code" to the upstream repository."""
        page = self.sign_in_page()
        self.assertContains(page, f'aria-label="INTEVIA {settings.INTEVIA_RELEASE}, what has changed">INTEVIA {settings.INTEVIA_RELEASE}</a></p>')
        self.assertContains(page, '<a href="https://github.com/alchemyofacceptance/INTEVIA" rel="noopener">Source code</a>', html=True)

    def test_a_live_source_link_needs_an_address(self):
        """The same validation applies at both homes. A scheme alone cannot open a source page."""
        from django.core.exceptions import ImproperlyConfigured
        from tests import test_fly_database_binding as fixture

        env = fixture.web(fixture.db.target("test"))
        for wrong in ("https://", "https:///source", "https://example.org:99999", "https://example.org/a b"):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ImproperlyConfigured, "INTEVIA_SOURCE_URL"):
                fixture.settings(dict(env, INTEVIA_SOURCE_URL=wrong))
        fixture.settings(dict(env, INTEVIA_SOURCE_URL="https://example.org:8443/code"))

    def test_the_number_is_held_in_one_place(self):
        """A minor release changes one setting, and every footer follows it."""
        with override_settings(INTEVIA_RELEASE="v1.0.3"):
            self.assertContains(self.sign_in_page(), ">INTEVIA v1.0.3</a></p>")

    def test_a_site_starts_with_every_number_that_was_ruled_and_no_other(self):
        """Production starts as v1.0.0 and v1.1.0 (ruling AJR), a fault that Support reads names them, and another form stops the start."""
        from django.core.exceptions import ImproperlyConfigured
        from core import page_failure
        from tests import test_fly_database_binding as fixture

        env = fixture.web(fixture.production())
        for number, starts in (("v1.0", True), ("v1.0.0", True), ("v1.0.12", True), ("v1.1.0", True), ("v1.1", False),
                               ("v2.0.0", False), ("v1.0.01", False), ("1.0.0", False), ("v1.0.0\n", False)):
            base = fixture.separate_settings()
            base.INTEVIA_RELEASE = number
            with self.subTest(number=number), patch.object(fixture, "separate_settings", return_value=base):
                if starts:
                    fixture.settings(env)
                else:
                    with self.assertRaisesRegex(ImproperlyConfigured, "INTEVIA_RELEASE"):
                        fixture.settings(env)
                with override_settings(INTEVIA_RELEASE=number), patch.object(page_failure.support, "fault") as told:
                    page_failure.report(SimpleNamespace(), ValueError())
                self.assertEqual(told.call_args.kwargs["facts"]["INTEVIA"], number if starts else "unknown")

    def test_the_privacy_notice_is_linked_wherever_a_stranger_is_asked_for_something(self):
        """With its address set, the sign-in page, a guest's page, the page to open an account and the failure page link to it; with none, no page does."""
        from django.template.loader import render_to_string
        from core import page_failure
        from core.accounts.join import JoinForm

        address = "https://www.example.org/privacy"
        for value, count in (("", 0), (address, 1)):
            with self.subTest(value=value), override_settings(INTEVIA_PRIVACY_NOTICE_URL=value):
                sign_in = self.sign_in_page()
                request = sign_in.wsgi_request
                request.user = AnonymousUser()
                pages = {"sign in": sign_in.content.decode(),
                         "guest": render_to_string("core/guest_page.html", {"landing": True}, request=request),
                         "form refused": render_to_string("core/reading_input_error.html"),
                         "failure": page_failure.page_html(True, False)}
                self.assertEqual({name: page.count(f'href="{address}"') for name, page in pages.items()}, dict.fromkeys(pages, count))
                joining = render_to_string("core/accounts/join.html", {
                    "form": JoinForm(), "terms": SimpleNamespace(version_label="1", text_body="Words")}, request=request)
                self.assertEqual(joining.count(f'href="{address}"'), 2 * count)


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_SUPPORT_ADDRESS="help@example.invalid")
class FooterLinksTests(TransactionTestCase):
    def test_the_links_stand_at_a_visitors_foot_and_under_you_and_terms_only_while_in_force(self):
        """A visitor's band and a member's You page link the terms only while terms are in force, and a member's other pages have no foot."""
        from core.models import PlatformTermsVersion
        from tests import test_law_acts as law
        from tests.test_uc1_office_page import signed_in

        lo, founder = law.ordinary_birth(offering_choice="FREE")
        me, link, foot = signed_in(founder), f'href="{reverse("terms")}"', "<footer"
        you, sign_in = me.get(reverse("f0-you")), self.client.get(reverse("login"))
        for page in (you, sign_in):
            self.assertContains(page, link, 1)
            self.assertContains(page, settings.INTEVIA_COPYRIGHT, 1)
            self.assertContains(page, f'href="{settings.INTEVIA_SOURCE_URL}"', 1)
        self.assertContains(sign_in, 'href="mailto:help@example.invalid?subject=Feedback%20on%20INTEVIA"', 1)
        self.assertNotContains(you, foot)
        self.assertNotContains(me.get(reverse("organisation_home", args=[lo.organism_id])), foot)
        self.assertEqual(me.get(reverse("support_ask") + "?kind=SUGGESTION").context["form"]["kind"].value(), "SUGGESTION")
        self.assertContains(self.client.get(reverse("terms")), "Version " + PlatformTermsVersion.objects.latest("effective_from").version_label)
        with patch("core.accounts.join._terms", return_value=None), patch("core.accounts.terms._terms", return_value=None):
            self.assertNotContains(self.client.get(reverse("login")), link)
            self.assertNotContains(me.get(reverse("f0-you")), link)
            self.assertEqual(self.client.get(reverse("terms")).status_code, 404)
