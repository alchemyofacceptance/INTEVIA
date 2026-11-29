"""A trustee reaches the clause and declaration using only choices on released pages."""

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.policy_suggestions import _wording
from src.intevia.services import discussion
from tests.test_policy_revision_pages import FIRST_TEXT, PAYMENT, SECOND_TEXT, board_result, hidden_fields
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


class WordingTests(SimpleTestCase):
    def test_content_preserves_heading_and_clause_without_adding_a_reference(self):
        text = "# Duties\r\n" + FIRST_TEXT
        result = _wording(text, [dict(key="approval", value=SECOND_TEXT, required=True)])
        self.assertEqual(result, "# Duties\r\n[#approval] " + SECOND_TEXT)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class EntryTests(TransactionTestCase):
    def test_decided_origin_through_chooser_and_confirmed_discard(self):
        org, actor, first, binding, _, result_url, key = board_result(self)
        client = signed_in(actor)
        chooser = result_url + "suggest-policy/"
        self.assertContains(client.get(result_url), chooser)
        offered = client.get(chooser)
        self.assertContains(offered, PAYMENT)
        url = chooser + "?policy=" + str(binding)
        self.assertContains(offered, url)
        form = client.get(url)
        self.assertNotContains(form, 'name="payment"')
        entry = hidden_fields(form) | dict(title="Discuss the change", text_0=SECOND_TEXT)
        warning = client.post(url, entry | {"action": "choose"})
        self.assertContains(warning, "Discard your wording and choose another Policy?")
        kept = client.post(url, entry | {"action": "keep"})
        self.assertContains(kept, SECOND_TEXT)
        self.assertEqual(client.post(url, entry | {"action": "discard"}).url, chooser)
        self.assertContains(client.post(url, entry | {"action": "submit"}), SECOND_TEXT, status_code=400)
        posted = client.post(url, entry | {"action": "submit", "affirm": "yes"})
        self.assertEqual(posted.status_code, 303)
        row, = discussion._rows("SELECT wording,origin_result FROM public.core_heldpolicyproposal WHERE origin_result=%s", [key])
        self.assertEqual(row["origin_result"], key)
        self.assertEqual(row["wording"], "[#approval] " + SECOND_TEXT)

    def test_current_policy_entry_and_private_topic(self):
        owner, actor, v, binding, _, _, _ = board_result(self)
        org = owner.organism_id
        client = signed_in(actor)
        law = reverse("organisation_law_version", args=(org, binding, 1))
        target = reverse("policy_suggestion", args=(org,)) + "?policy=" + str(binding)
        self.assertContains(client.get(law), target)
        page = client.get(target)
        response = client.post(target, hidden_fields(page) | dict(action="submit", title="Discuss the repair",
                               text_0=SECOND_TEXT, affirm="yes"))
        self.assertEqual(response.status_code, 303)
        self.assertContains(client.get(response.url), "Withdraw my Suggestion")
        self.assertContains(client.get(response.url), SECOND_TEXT)
