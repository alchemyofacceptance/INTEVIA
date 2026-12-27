"""Release 3 repaired (direction 236), the pages of Support: each test failed before the repair."""
import re
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import law_flag, models, support, support_look
from tests import test_cq_decisions as decisions
from tests import test_law_flag as flags
from tests import test_support_look as looks
from tests.test_uc1_office_page import signed_in


class SignInWordsTests(SimpleTestCase):
    def test_too_many_codes_does_not_say_to_check_the_password(self):
        """Owed 1. The password was right. The card says to wait, and nothing that contradicts it."""
        from django.contrib.auth.models import AnonymousUser
        from django.forms.utils import ErrorDict
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        from core.accounts.second_step import sign_in
        from core.forms import ProductAuthenticationForm
        request = RequestFactory().get("/login/")
        request.user = AnonymousUser()
        form = ProductAuthenticationForm(request=request, data={"username": "a", "password": "b"})
        form._errors, form.cleaned_data = ErrorDict(), {}
        form.add_error(None, sign_in.SLOW_DOWN)
        card = re.search(r'<aside class="notice refusal".*?</aside>', render_to_string("core/login.html", {"form": form}, request=request), re.S)
        self.assertEqual(re.findall(r"<p>(.*?)</p>", card.group(0)), [sign_in.SLOW_DOWN])


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportRepairedTests(TransactionTestCase):
    setUp = looks.SupportLookTests.setUp
    leave = decisions.CQDecisionTests.leave

    def test_a_spoiled_form_says_that_nothing_was_sent(self):
        """Owed 2."""
        page = signed_in(self.asker).post(reverse("support_ask"), {"key": "not-a-key", "kind": "QUESTION", "about": "a", "words": "x"})
        self.assertContains(page, "This could not be sent.", status_code=400)
        self.assertContains(page, 'role="alert"', status_code=400)

    def test_somebody_who_has_left_reads_nothing_of_the_organisation_today(self):
        """Owed 7. Neither who holds an office now, nor that Support is looking."""
        from src.intevia.services.person_names import shown
        own = reverse("support_request", args=[self.made.request_uuid])
        me = signed_in(self.asker)
        self.assertContains(me.get(own), "Ask " + shown(self.tess))
        look = support_look.let_in(self.tess, self.made, key=uuid4())
        self.assertContains(me.get(own), "INTEVIA Support can look at")
        self.leave(self.organisation, self.asker)
        self.assertNotContains(me.get(own), "INTEVIA Support can look at")
        support_look.stop(self.tess, look)
        self.assertNotContains(me.get(own), "Ask " + shown(self.tess))
        self.assertIsNone(support_look.card(self.asker, self.made))
        self.assertEqual(support_look.card(self.tess, self.made)["state"], "can", "Its Coordinator still can.")

    def test_one_person_cannot_send_without_end(self):
        """Owed 9. The sign-in page's own limit. The ninth is refused with words, and the words typed are kept."""
        me, ask = signed_in(self.asker), reverse("support_ask")
        first = {"key": str(uuid4()), "kind": "QUESTION", "about": "one", "words": "x"}
        with patch.object(support, "_tell"):
            sent = [me.post(ask, {"key": str(uuid4()), "kind": "QUESTION", "about": f"n{one}", "words": "x"}).status_code for one in range(7)]
            self.assertEqual(sent + [me.post(ask, first).status_code], [302] * 8)
            self.assertEqual(me.post(ask, first).status_code, 302, "A second press of one form is the same request.")
            ninth = me.post(ask, first | {"key": str(uuid4()), "words": "My long account of it"})
        self.assertContains(ninth, "Please try again in 15 minutes.", status_code=400)
        self.assertContains(ninth, "My long account of it", status_code=400)

    def test_the_card_does_not_speak_of_people_who_are_not_there(self):
        """Owed 10."""
        me, own = signed_in(self.tess), support.ask(self.tess, key=uuid4(), kind="PROBLEM", about="A", words="B", organisation=self.organisation)
        page = reverse("support_request", args=[own.request_uuid])
        self.assertContains(me.get(page), "the people working on this request can read")
        with patch.object(support, "nobody_yet", lambda *a: True):
            empty = me.get(page)
        self.assertNotContains(empty, "the people working on this request")
        self.assertContains(empty, "whoever takes this request can read")


class LawFlagRepairedTests(TransactionTestCase):
    setUp = flags.LawFlagTests.setUp

    def flag(self):
        return law_flag.flag(self.member, self.organisation, self.law["binding"], self.law["version_number"], key=uuid4(), words="Wrong.")

    def test_the_organisations_record_never_loses_a_line(self):
        """Owed 8. Closed, opened again and closed again: each line stays."""
        made = self.flag()
        support.take(self.devi, made)
        law_flag.read(self.devi, made)
        known = models.LawFlag.objects.get()
        law = f"{known.law_name}, version {known.version_number}"
        read = f"INTEVIA read {law}, because a member flagged it"
        shut, again = f"INTEVIA can no longer read {law} by that flag", f"INTEVIA can read {law} by that flag again"
        lines = lambda: [row["strong"] for _, _, row in sorted(law_flag.record_rows(self.organisation), key=lambda row: row[0])]
        support.close(self.member, made)
        self.assertEqual(lines(), [read, shut])
        support.reopen(self.devi, made, why="One more look.")
        self.assertEqual(lines(), [read, shut, again])
        support.close(self.devi, made)
        self.assertEqual(lines(), [read, shut, again, shut])

    def test_a_flag_sent_while_nobody_is_there_says_it_is_kept(self):
        """Owed 10."""
        page = reverse("support_request", args=[self.flag().request_uuid]) + "?flagged=1"
        me = signed_in(self.member)
        with patch.object(support, "nobody_yet", lambda *a: True):
            self.assertNotContains(me.get(page), "have been sent to INTEVIA Support")
            self.assertContains(me.get(page), "are kept, for the INTEVIA Support team to read.")

    def test_a_flag_has_the_same_limit(self):
        """Owed 9."""
        page = reverse("law_flag", args=[self.organisation.organism_id, self.law["binding"], self.law["version_number"]])
        me = signed_in(self.member)
        codes = [me.post(page, {"key": str(uuid4()), "words": "Wrong."}).status_code for _ in range(9)]
        self.assertEqual(codes, [302] * 8 + [400])
