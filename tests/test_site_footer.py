"""Every page's footer names the release and links to the source code (rulings HN1 and IL2). No database."""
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
