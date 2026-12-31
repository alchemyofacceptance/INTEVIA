"""Every page's footer names the release and links to the source code (rulings HN1 and IL2). No database."""
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from core import views


@override_settings(ALLOWED_HOSTS=["testserver"])
class SiteFooterTests(SimpleTestCase):
    def sign_in_page(self):
        with patch("django.contrib.auth.middleware.get_user", return_value=AnonymousUser()), \
                patch.object(views, "wrong_passwords_held", return_value=False):
            return self.client.get(reverse("login"))

    def test_a_visitor_reads_the_release_and_can_open_the_source_code(self):
        """Before signing in, a stranger sees "INTEVIA v1.0" and a link named "Source code" to the upstream repository."""
        page = self.sign_in_page()
        self.assertContains(page, "INTEVIA v1.0 · ")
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
            self.assertContains(self.sign_in_page(), "INTEVIA v1.0.3 · ")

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
