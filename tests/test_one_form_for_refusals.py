"""One form for every refusal (ruling EM1), the part that is joined: sentences are parted without breaking a name, and signing in wrongly is the one card. No database."""
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core.templatetags.f0_ui import sentences


class OneFormForRefusalsTests(SimpleTestCase):
    def test_a_name_is_never_broken_in_two(self):
        """A title, an initial and a clause's number do not end a sentence."""
        self.assertEqual(sentences("Dr. J. Smith of St. Mary's Trust is not a member. Nothing was changed."),
                         ["Dr. J. Smith of St. Mary's Trust is not a member.", "Nothing was changed."])
        self.assertEqual(sentences("Clause 12. was refused. Ask INTEVIA Support."), ["Clause 12. was refused.", "Ask INTEVIA Support."])

    def test_signing_in_wrongly_is_a_card_that_says_what_to_do(self):
        """The sign-in refusal is the same card as every other, with its next step."""
        from django.contrib.auth.models import AnonymousUser
        from django.core.exceptions import NON_FIELD_ERRORS
        from django.forms.utils import ErrorDict
        from django.test import RequestFactory

        from core.forms import ProductAuthenticationForm
        request = RequestFactory().get("/login/")
        request.user = AnonymousUser()
        form = ProductAuthenticationForm(request=request)
        form._errors = ErrorDict({NON_FIELD_ERRORS: form.error_class(["Unable to sign in with those credentials."])})
        page = render_to_string("core/login.html", {"form": form}, request=request)
        self.assertIn('<aside class="notice refusal" role="alert">', page)
        self.assertInHTML("<p>Unable to sign in with those credentials.</p>", page)
        self.assertInHTML("<p>Check your username and password, and try again.</p>", page)
