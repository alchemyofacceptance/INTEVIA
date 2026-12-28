"""Replacing an organisation's Apply link: the old link stops, and nothing else changes."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.core.signing import Signer
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core.models import ApplyLinkReplacement
from src.intevia.services import organism_application_reads as reads
from tests import s015_0021_support as support
from tests.test_law_acts import ordinary_birth
from tests.test_uc1_office_page import signed_in

KEY = "fixture-apply-only"


@override_settings(APPLICATION_LINK_SIGNING_KEY=KEY, ALLOWED_HOSTS=["testserver"])
class ApplyLinkReplaceTests(TransactionTestCase):
    def setUp(self):
        self.reader = reads.OrganismApplicationReader(authority=None, clock=None)
        self.lo, self.owner = ordinary_birth(offering_choice="FREE")
        self.org = self.lo.organism_id
        self.visitor = support.register_test_learner(username="visitor-" + uuid4().hex)

    def _signed(self, text):
        return Signer(key=KEY, fallback_keys=(), salt="intevia.application.shared." + str(self.org)).sign(text)

    def test_a_replaced_link_stops_and_reads_as_a_garbled_one(self):
        """The first link works until the first replacement; after it only the newest link opens the application."""
        first = self.reader.application_link(self.org, self.owner)
        self.assertEqual(first, self._signed(str(self.org)), "A link from before any replacement is unchanged.")
        self.assertEqual(self.reader.read_apply_target(first, self.visitor).state, "READY")
        other_lo, other_owner = ordinary_birth(offering_choice="FREE")
        other = self.reader.application_link(other_lo.organism_id, other_owner)

        second = self.reader.replace_application_link(self.org, self.owner)
        self.assertEqual(second, self._signed(f"{self.org}:g1"))
        self.assertEqual(second, self.reader.application_link(self.org, self.owner),
                         "The settings page offers the new link.")
        row = ApplyLinkReplacement.objects.get()
        self.assertEqual((row.living_organism_id, row.serial, row.replaced_by_id),
                         (self.lo.pk, 1, self.owner.pk), "The row says which organisation, which link and who.")
        self.assertIsNotNone(row.replaced_at)
        with self.assertLogs(reads.__name__, level="WARNING") as refused:
            self.assertIsNone(self.reader.read_apply_target(first, self.visitor), "The old link opens nothing.")
        self.assertEqual([record.getMessage() for record in refused.records],
                         ["Apply link refused. The link has been replaced."], "The console says why.")
        self.assertIsNone(self.reader.read_apply_target(first + "x", self.visitor), "A garbled link reads the same.")
        self.assertEqual(self.reader.read_apply_target(second, self.visitor).state, "READY")
        self.assertEqual(self.reader.read_apply_target(other, self.visitor).state, "READY",
                         "Another organisation's link is untouched.")

        third = self.reader.replace_application_link(self.org, self.owner)
        self.assertEqual(third, self._signed(f"{self.org}:g2"))
        for stale in (first, second):
            self.assertIsNone(self.reader.read_apply_target(stale, self.visitor))
        self.assertEqual(self.reader.read_apply_target(third, self.visitor).state, "READY")
        # Only one spelling of each link verifies, and a link for a replacement not yet made opens nothing.
        for text in (f"{self.org}:g02", f"{self.org}:g2:", f"{self.org}:g", f"{self.org}:g0", f"{self.org}:g3",
                     f"{self.org}:G2", f"{uuid4()}:g2"):
            self.assertIsNone(self.reader.read_apply_target(self._signed(text), self.visitor), text)

    def test_only_the_organisation_coordinator_replaces_and_a_refusal_writes_nothing(self):
        """A visitor, an unknown organisation and a missing signing key are each refused with nothing written."""
        first = self.reader.application_link(self.org, self.owner)
        with self.assertRaises(reads.S015ApplicationRefused):
            self.reader.replace_application_link(self.org, self.visitor)
        with self.assertRaises(reads.S015ApplicationRefused):
            self.reader.replace_application_link(uuid4(), self.owner)
        with self.settings(APPLICATION_LINK_SIGNING_KEY=" "):
            with self.assertLogs(reads.__name__, level="WARNING") as refused:
                with self.assertRaisesRegex(reads.S015ApplicationRefused, "APPLICATION_LINK_SIGNING_KEY"):
                    self.reader.replace_application_link(self.org, self.owner)
            self.assertIn("Apply link not replaced. APPLICATION_LINK_SIGNING_KEY is not configured.",
                          [record.getMessage() for record in refused.records])
        self.assertFalse(ApplyLinkReplacement.objects.exists())
        self.assertEqual(self.reader.read_apply_target(first, self.visitor).state, "READY")

    def test_two_presses_at_once_take_two_serials(self):
        """Two replacements at the same moment each add a row, numbered in turn, and the later link is current."""
        barrier = Barrier(2)

        def press():
            try:
                barrier.wait(timeout=5)
                return reads.OrganismApplicationReader(authority=None, clock=None).replace_application_link(
                    self.org, self.owner)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            links = [future.result(timeout=20) for future in [pool.submit(press) for _ in range(2)]]
        self.assertCountEqual(links, [self._signed(f"{self.org}:g1"), self._signed(f"{self.org}:g2")])
        self.assertEqual(sorted(ApplyLinkReplacement.objects.values_list("serial", flat=True)), [1, 2])
        self.assertEqual(self.reader.application_link(self.org, self.owner), self._signed(f"{self.org}:g2"))

    def test_the_page_replaces_once_and_every_refusal_writes_nothing(self):
        """The Coordinator's page replaces the link on one press; a second press, a visitor and a failure change nothing."""
        client = signed_in(self.owner)
        settings = reverse("application_settings", args=[self.org])
        url = reverse("application_link_replace", args=[self.org])
        first = self.reader.application_link(self.org, self.owner)
        self.assertContains(client.get(settings), f'<a class="button secondary" href="{url}">Replace link</a>', html=True)
        self.assertEqual(signed_in(self.visitor).get(url).status_code, 403, "Only the Organisation Coordinator.")
        page = client.get(url)
        for words in ("Replace your Apply link", "Use this if the link has reached people you did not mean to invite.",
                      "The link you have shared stops working at once.",
                      "Applications already sent are kept, and you decide them as before.",
                      "You will need to share the new link with the people you want to invite.",
                      "Replace Apply link"):
            self.assertContains(page, words)
        press = {"intent": page.context["intent"]}
        self.assertEqual(signed_in(self.visitor).post(url, press).status_code, 403)
        with self.settings(APPLICATION_LINK_SIGNING_KEY=" "):
            failed = client.post(url, press)
        self.assertContains(failed, "We could not replace the Apply link.", status_code=503)
        self.assertContains(failed, "Nothing has changed.", status_code=503)
        self.assertNotContains(failed, "old link still works", status_code=503)
        self.assertContains(failed, 'class="notice refusal"', status_code=503)
        self.assertFalse(ApplyLinkReplacement.objects.exists())
        self.assertEqual(self.reader.read_apply_target(first, self.visitor).state, "READY")

        done = client.post(url, press)
        self.assertContains(done, "Your Apply link is replaced.")
        self.assertContains(done, "The old link no longer works.")
        self.assertContains(done, 'class="notice success"')
        self.assertContains(done, 'id="application-link"')
        self.assertNotContains(done, "Replace link")
        self.assertEqual(ApplyLinkReplacement.objects.count(), 1)
        self.assertIsNone(self.reader.read_apply_target(first, self.visitor))
        again = client.post(url, press)
        self.assertContains(again, "This Apply link has already been replaced.", status_code=409)
        self.assertContains(again, "This request made no change.", status_code=409)
        self.assertEqual(ApplyLinkReplacement.objects.count(), 1, "One page, one replacement.")
        # A second page drawn before the first press is as stale as a second press.
        with self.assertRaisesMessage(reads.S015ApplicationRefused, reads.APPLY_LINK_ALREADY_REPLACED):
            self.reader.replace_application_link(self.org, self.owner, expected=0)
        self.assertEqual(ApplyLinkReplacement.objects.count(), 1)

    def test_a_failed_replacement_does_not_promise_a_closed_apply_link_works(self):
        """With applications closed and the signing key missing, replacement changes nothing and does not say the old link works."""
        client = signed_in(self.owner)
        settings = reverse("application_settings", args=[self.org])
        url = reverse("application_link_replace", args=[self.org])
        first = self.reader.application_link(self.org, self.owner)
        self.assertEqual(self.reader.read_apply_target(first, self.visitor).state, "READY")
        form = client.get(settings)
        closed = client.post(settings, {"intent": form.context["intent"], "opened_off": "0", "listed_off": "0"})
        self.assertFalse(closed.context["opened"])
        self.assertIsNone(self.reader.read_apply_target(first, self.visitor))
        intent = client.get(url).context["intent"]
        with self.settings(APPLICATION_LINK_SIGNING_KEY=" "):
            failed = client.post(url, {"intent": intent})
        self.assertContains(failed, "We could not replace the Apply link.", status_code=503)
        self.assertContains(failed, "Nothing has changed.", status_code=503)
        self.assertNotContains(failed, "old link still works", status_code=503)
        self.assertFalse(ApplyLinkReplacement.objects.exists())
        self.assertIsNone(self.reader.read_apply_target(first, self.visitor))
        self.assertFalse(client.get(settings).context["opened"])

    def test_a_page_from_another_session_is_out_of_date_and_is_not_called_replaced(self):
        """Direction 139, box 4: a press that is not this session's offers the page afresh. Direction 213: it says only that nothing has changed, because this page cannot know that the link works."""
        client = signed_in(self.owner)
        url = reverse("application_link_replace", args=[self.org])
        stale = client.post(url, {"intent": "from-another-session"})
        self.assertContains(stale, "This page is out of date.", status_code=409)
        self.assertContains(stale, "Nothing has changed.", status_code=409)
        self.assertNotContains(stale, "still works", status_code=409)
        self.assertContains(stale, f'href="{url}"', status_code=409)
        self.assertNotContains(stale, "already been replaced", status_code=409)
        self.assertFalse(ApplyLinkReplacement.objects.exists())

    def test_a_link_can_be_replaced_while_applications_are_closed(self):
        """Closed applications offer no link, and the link shared before is dead when they reopen."""
        client = signed_in(self.owner)
        settings = reverse("application_settings", args=[self.org])
        url = reverse("application_link_replace", args=[self.org])
        first = self.reader.application_link(self.org, self.owner)
        form = client.get(settings)
        closed = client.post(settings, {"intent": form.context["intent"], "opened_off": "0", "listed_off": "0"})
        self.assertFalse(closed.context["opened"], "Applications must now be closed.")
        self.assertContains(closed, "A current Apply link can work again when applications reopen. "
                                    "A replaced link stays invalid.")
        self.assertContains(closed, f'<a class="button secondary" href="{url}">Replace link</a>', html=True)
        done = client.post(url, {"intent": client.get(url).context["intent"]})
        self.assertContains(done, "Your Apply link is replaced.")
        self.assertContains(done, "Applications are closed, so there is no link to share until you open them.")
        self.assertNotContains(done, 'id="application-link"')
        self.assertEqual(ApplyLinkReplacement.objects.count(), 1)
        form = client.get(settings)
        client.post(settings, {"intent": form.context["intent"], "opened_off": "0", "listed_off": "0", "opened": "1"})
        self.assertIsNone(self.reader.read_apply_target(first, self.visitor), "The old link stays dead on reopening.")
        self.assertEqual(self.reader.application_link(self.org, self.owner), self._signed(f"{self.org}:g1"))

    def test_an_open_but_unavailable_route_never_invites_sharing(self):
        """A missing prerequisite leaves the opening in place. Replacement must still retire the old link."""
        from unittest.mock import patch

        client = signed_in(self.owner)
        settings = reverse("application_settings", args=[self.org])
        copy = reverse("application_link", args=[self.org])
        replace = reverse("application_link_replace", args=[self.org])
        wait = "Wait until people can apply before sharing the link."
        old = self.reader.application_link(self.org, self.owner)
        intent = client.get(settings).context["copy_intent"]
        with patch.object(reads.OrganismApplicationReader, "_discover", return_value=[]):
            self.assertIsNone(self.reader.read_apply_target(old, self.visitor))
            self.assertContains(client.get(settings), wait)
            for accept in ("text/html", "application/json"):
                with self.subTest(accept=accept):
                    reply = client.post(copy, {"intent": intent}, HTTP_ACCEPT=accept)
                    self.assertEqual(reply.status_code, 409)
                    self.assertContains(reply, wait, status_code=409)
                    if accept == "application/json":
                        self.assertNotIn("link", reply.json())
                    else:
                        self.assertNotContains(reply, "mailto:", status_code=409)
            done = client.post(replace, {"intent": client.get(replace).context["intent"]})
            self.assertContains(done, "Your Apply link is replaced.")
            self.assertContains(done, wait)
            self.assertNotContains(done, "Share this link with people")
        self.assertIsNone(self.reader.read_apply_target(old, self.visitor))
        self.assertContains(client.get(settings), "Share this link with people")
