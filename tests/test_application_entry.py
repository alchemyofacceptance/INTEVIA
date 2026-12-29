"""Prove the application entry privacy, account and membership boundaries."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from core import application_entry as entry
from core import organisation_pages, session
from django.conf import settings
from django.db import DatabaseError
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from src.intevia.services.organism_application_authority import (
    ProductionGovernedRegistrationFactSource,
)
from tests.s015_0021_support import register_test_learner
from tests.test_uc1_office_page import assert_private, signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], APPLICATION_LINK_SIGNING_KEY="test-application-entry-only")
class ApplicationEntryTests(TransactionTestCase):
    def _account(self):
        self.form = {"username": "entry-" + uuid4().hex, "password": "governed-test-password"}
        return register_test_learner(**self.form)

    def _link(self):
        owner = uuid4()
        token = entry.reads._shared_link_signer(owner).sign(str(owner))
        return owner, token

    def _start(self, token):
        with patch.object(entry.reads.OrganismApplicationReader, "public_application", return_value={}):
            page = self.client.get(reverse("organisation_apply", args=[token]))
        self.assertEqual(page.status_code, 200, "A guest must reach the public invitation.")
        self.assertIn('<h1 class="record-heading page-title">Welcome</h1>', page.content.decode(),
                      "The invitation page must use the teal page title.")
        assert_private(self, page)
        login_url = page.context["application_login_url"]
        self.assertEqual(urlsplit(login_url).path, reverse("login"), "Only product sign-in may receive the return.")
        self.assertNotIn(token, page.content.decode(), "A public response must never echo the shared token.")
        self.assertNotIn(token, login_url, "The sign-in URL may carry only an opaque reference.")
        return login_url

    def test_bound_return(self):
        """U4C-A201. Anonymous entry discloses no target and sign-in returns only to the verified local Apply route."""
        self._account()
        owner, token = self._link()
        with (patch.object(entry.reads, "_decode_shared_link") as decode,
              patch.object(entry.reads.OrganismApplicationReader, "read_apply_target") as target):
            url = self._start(token)
            self.assertFalse(decode.called or target.called, "The public invitation must never read the private target.")
        self.assertNotIn(str(owner), url, "The application return must conceal the organisation identifier.")
        response = self.client.post(url + "&next=" + reverse("event-list"), self.form)
        handle = parse_qs(urlsplit(url).query)["application"][0]
        local = reverse("f0-organisation") + "?resume_application=" + handle
        self.assertRedirects(response, local, fetch_redirect_response=False,
                             msg_prefix="A supplied next value cannot choose the destination after sign-in.")
        row = (owner, "Local group", uuid4(), "Fixture question", 900, "READY")
        with patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[row]):
            resumed = self.client.get(local)
        self.assertEqual(resumed.status_code, 200, "A current registered account may resume this local journey.")
        self.assertEqual(resumed.context["continue_url"], reverse("organisation_apply", args=[token]),
                         "Only the verified original target may be continued.")
        assert_private(self, resumed)

    def test_unverified_return(self):
        """U4C-A202. A broken signature and a reference from a different session cannot confer a return."""
        person = self._account()
        _, token = self._link()
        valid_url = self._start(token)
        handle = parse_qs(urlsplit(valid_url).query)["application"][0]
        other = signed_in(person)
        foreign = other.get(reverse("f0-organisation"), {"resume_application": handle})
        self.assertEqual(foreign.status_code, 404, "The handle must belong to this session even for the same account.")
        self.assertNotIn(token, foreign.content.decode(), "A different session cannot recover the stored target.")
        broken = token + "x"
        url = self._start(broken)
        result = self.client.post(url, self.form)
        self.assertEqual(result.status_code, 302, "A broken link must not prevent legitimate sign-in.")
        refused = self.client.get(result.url)
        self.assertEqual(refused.status_code, 404, "A changed signature must never produce a continuation.")
        self.assertNotIn(broken, refused.content.decode(), "A rejected return cannot echo its input.")
        self.assertEqual(self.client.get(reverse("organisation_apply", args=[broken])).status_code, 404,
                         "Direct signed-in entry must verify the same signature.")
        assert_private(self, refused)

    def test_registration_lost(self):
        """U4C-A203. A session that loses governed registration cannot use any application entry point."""
        client = signed_in(self._account())
        _, token = self._link()
        urls = [reverse("organisation_directory"), reverse("my_applications"),
                reverse("organisation_apply", args=[token])]
        self.assertEqual(client.get(urls[0]).status_code, 200, "Start with a genuine registered account.")
        with patch.object(ProductionGovernedRegistrationFactSource, "reference_at", return_value=None):
            for url in urls:
                refused = client.get(url)
                self.assertEqual(refused.status_code, 403, "The destination must recheck current registration.")
                self.assertNotIn(token, refused.content.decode(), "An access refusal must suppress the target.")
                assert_private(self, refused)
            for name in ("f0-organisation", "f0-explore"):
                page = client.get(reverse(name))
                for url in urls[:2]:
                    self.assertNotIn('href="' + url + '"', page.content.decode(),
                                     "Loss of registration must also withdraw both application actions.")

    def test_session_expired(self):
        """U4C-A204. Expired identity binding stops the shared journey before any application lookup."""
        client = signed_in(self._account())
        saved = client.session
        saved[session.SESSION_STARTED_AT_KEY] -= session.SESSION_ABSOLUTE_AGE_SECONDS + 1
        saved.save()
        client.cookies[settings.SESSION_COOKIE_NAME] = saved.session_key
        from tests import test_law_acts as laws

        lo, founder = laws.ordinary_birth(offering_choice="FREE")
        token = entry.reads.OrganismApplicationReader(authority=None, clock=None).application_link(
            lo.organism_id, founder)
        with patch.object(entry.reads.OrganismApplicationReader, "public_application") as public, \
                patch.object(entry.reads, "_decode_shared_link") as decode:
            refused = client.get(reverse("organisation_apply", args=[token]))
        self.assertEqual(refused.status_code, 403, "An expired session must fail closed on the shared route.")
        self.assertFalse(public.called or decode.called, "Expired access must be settled before resolving the target.")
        self.assertNotIn(session.SESSION_IDENTITY_KEY, client.session, "Discard the expired identity binding.")
        assert_private(self, refused)
        fresh = Client().get(reverse("organisation_apply", args=[token]))
        self.assertEqual(fresh.status_code, 200, "Ordinary signed-out entry is distinct from stale access.")
        self.assertContains(fresh, "You can apply to join")

    def test_membership_read_failure(self):
        """U4C-A205. A failed read or complete loss of the returned labels is never a successful empty list."""
        client = signed_in(self._account())
        url = reverse("f0-organisation")
        with patch.object(organisation_pages, "_memberships", side_effect=DatabaseError("fixture")):
            failed = client.get(url)
        self.assertEqual(failed.status_code, 503, "A membership read error cannot become successful discovery.")
        assert_private(self, failed)
        with (patch.object(organisation_pages, "_memberships", return_value=[uuid4(), uuid4()]),
              patch.object(organisation_pages.navigation, "member_organisation_name",
                           side_effect=organisation_pages.navigation.NavigationUnavailable())):
            disappeared = client.get(url)
        self.assertEqual(disappeared.status_code, 503, "Disappearing labels must not prove zero memberships.")
        assert_private(self, disappeared)
        self.assertEqual(client.get(url).status_code, 200, "An actual empty membership list remains legitimate.")

    def test_directory_boundaries(self):
        """U4C-B201. Signed boundaries and distinct actions protect identity even when names collide across pages."""
        person = self._account()
        client = signed_in(person)
        directory = reverse("organisation_directory")
        keys = sorted(uuid4() for _ in range(11))
        label = "<North & South>"
        rows = [(key, label if i in (0, 10) else f"Group {i}", uuid4(), "PRIVATE-QUESTION", 900, "READY")
                for i, key in enumerate(keys)]

        def eligible(reader, boundary, target, listed, take):
            self.assertTrue(listed and target is None, "Only currently listed rows may feed either directory read.")
            return [row for row in rows if boundary is None or row[0] > boundary][:take]

        with patch.object(entry.reads.OrganismApplicationReader, "_discover", side_effect=eligible):
            first = client.get(directory)
            assert_private(self, first)
            second = client.get(first.context["more"])
            displayed = first.context["entries"] + second.context["entries"]
            signer = entry.reads._apply_signer("selection", person)
            self.assertEqual([entry.reads._decode_organisation(signer, item.selection) for item in displayed],
                             keys, "The two pages must preserve every distinct identity exactly once in source order.")
            self.assertTrue(first.context["duplicate"] and second.context["duplicate"],
                            "Equal names must be detected across the boundary without merging their actions.")
            for page in (first, second):
                self.assertNotIn(label, page.content.decode(), "A name must never become raw markup.")
                self.assertNotIn("PRIVATE-QUESTION", page.content.decode(), "The directory must exclude questions.")
            self.assertEqual(len(first.context["entries"]), 10, "The lookahead row must stay outside this page.")
            self.assertRedirects(client.get(directory, {"after": displayed[0].selection}), directory,
                                 fetch_redirect_response=False, msg_prefix="A selection cannot act as a cursor.")
            rows[9] = (*rows[9][:-1], "ACTIVE")
            boundary = client.get(directory)
            home = reverse("organisation_home", args=[keys[9]])
            self.assertIn(f'<li><a href="{home}">', boundary.content.decode(),
                          "An active member at the page boundary must receive the home action.")
            following = client.get(boundary.context["more"])
            self.assertEqual(following.status_code, 200, "A member boundary must still admit the next page.")
            self.assertTrue(following.context["duplicate"], "The repeated name must still be marked.")
            rows.pop(9)
            self.assertRedirects(client.get(first.context["more"]), directory, fetch_redirect_response=False,
                                 msg_prefix="Removal of the signed boundary must force a fresh first page.")

    def test_directory_failure(self):
        """U4C-B202. A failed directory read cannot certify absence or publish a partial list."""
        client = signed_in(self._account())
        url = reverse("organisation_directory")
        with patch.object(entry.reads.OrganismApplicationReader, "read_application_directory",
                          side_effect=DatabaseError("fixture-list-detail")):
            failed = client.get(url)
        self.assertEqual(failed.status_code, 503, "A failed read must not look like successful directory evidence.")
        self.assertNotIn("fixture-list-detail", failed.content.decode(), "Never disclose the read exception.")
        assert_private(self, failed)
        with patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[]):
            empty = client.get(url)
        self.assertEqual(empty.status_code, 200, "A confirmed empty directory remains a valid read.")
        self.assertEqual(empty.context["entries"], (), "Only the successful read may certify an empty page.")

    def test_selection_and_shared_link(self):
        """U4C-B203. A directory choice cannot outlive listing or act as another account's shared invitation."""
        person = self._account()
        client = signed_in(person)
        owner, shared = self._link()
        selection = entry.reads._apply_signer("selection", person).sign(str(owner))
        other = entry.reads._apply_signer("selection", self._account()).sign(str(owner))
        row = (owner, "Local group", uuid4(), "PRIVATE-QUESTION", 900, "READY")
        listed_now = True

        def visible(reader, boundary, target, listed, take):
            self.assertEqual((reader.pk, target), (person.pk, owner), "Resolve only this account and target.")
            return [row] if listed_now or not listed else []

        with patch.object(entry.reads.OrganismApplicationReader, "_discover", side_effect=visible):
            url = reverse("organisation_apply", args=[selection])
            self.assertEqual(client.get(url).status_code, 200, "A live listed selection must reach the Apply route.")
            self.assertEqual(client.get(reverse("organisation_apply", args=[other])).status_code, 404,
                             "An action from another account cannot grant access.")
            listed_now = False
            self.assertEqual(client.get(url).status_code, 404, "A delisted choice must lose its directory authority.")
            ready = client.get(reverse("organisation_apply", args=[shared]))
            self.assertEqual(ready.status_code, 200, "A valid shared invitation can still reach an unlisted opening.")
            self.assertNotIn(selection, ready.content.decode(), "An unlisted opening must never issue a directory action.")
            assert_private(self, ready)

    def test_unavailable_equivalence(self):
        """U4C-B204. Ineligible and failed reads cannot disclose a target by differing from a forged link."""
        client = signed_in(self._account())
        owner, token = self._link()
        url = reverse("organisation_apply", args=[token])
        forged = client.get(reverse("organisation_apply", args=[token + "x"]))
        with patch.object(entry.reads.OrganismApplicationReader, "_discover",
                          side_effect=[[], DatabaseError("fixture-target-detail")]):
            closed, unavailable = client.get(url), client.get(url)
        for response in (forged, closed, unavailable):
            self.assertEqual(response.status_code, 404, "All unusable targets must share the same status.")
            self.assertIn('<h1 class="record-heading page-title">Organisation</h1>', response.content.decode(),
                          "An unavailable target must use the teal page title.")
            self.assertEqual(response.content, forged.content, "The response must not identify the kind of failure.")
            self.assertNotIn(str(owner), response.content.decode(), "An unusable target cannot identify the owner.")
            self.assertNotIn("fixture-target-detail", response.content.decode(), "Do not return diagnostics.")
            assert_private(self, response)

    def test_return_and_live_disposition(self):
        """U4C-B205. Recheck the signed return and suppress any second attempt for an applicant or member."""
        self._account()
        owner, token = self._link()
        login_url = self._start(token)
        result = self.client.post(login_url, self.form)
        with patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[]):
            closed = self.client.get(result.url)
        self.assertEqual(closed.status_code, 404, "A signature alone cannot continue a closed target after login.")
        self.assertNotIn(token, closed.content.decode(), "A closed target must have no continuation.")
        url = reverse("organisation_apply", args=[token])
        for state in ("APPLIED", "MEMBER"):
            row = (owner, "<West & East>", uuid4(), "PRIVATE-QUESTION", 900, state)
            with patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[row]):
                response = self.client.get(url)
            self.assertEqual(response.context["state"], state, "Preserve the live outcome instead of permitting a retry.")
            self.assertIn('<h1 class="record-heading page-title">Apply to join ', response.content.decode(),
                          "A known target must use the teal page title.")
            self.assertNotIn("<West & East>", response.content.decode(), "Escape the name in the outcome and path.")
            self.assertNotIn("PRIVATE-QUESTION", response.content.decode(), "The outcome cannot expose the question.")
            self.assertNotIn(token, response.content.decode(), "The prior outcome must not offer a second Apply action.")
            assert_private(self, response)

    def test_directory_member_home(self):
        """U4CF-F1-02. An active member sees the organisation home where another reader sees Apply."""
        from core.application_office import org_name
        from django.utils.html import escape
        from tests.test_law_acts import ordinary_birth

        lo, owner = ordinary_birth(offering_choice="FREE")
        member = signed_in(owner)
        org = lo.organism_id
        settings = reverse("application_settings", args=[org])
        form = member.get(settings)
        saved = member.post(settings, {"intent": form.context["intent"], "opened_off": "0", "opened": "1",
                                       "listed_off": "0", "listed": "1"})
        self.assertTrue(saved.context["opened"] and saved.context["listed"], "The organisation must be listed.")
        directory = reverse("organisation_directory")
        page = member.get(directory)
        assert_private(self, page)
        html = page.content.decode()
        self.assertIn('<h1 class="record-heading page-title">Find an organisation</h1>', html,
                      "The directory must use the teal page title.")
        home = reverse("organisation_home", args=[org])
        name = escape(org_name(org))
        self.assertIn(f'<li><a href="{home}"><span><strong>{name}</strong><small>You’re a member</small>', html,
                      "The active member’s row must identify membership and open this organisation.")
        self.assertNotIn(f'{name}</strong><small>Apply to join</small>', html, "Do not invite a member to reapply.")
        visitor = self._account()
        other = signed_in(visitor).get(directory)
        assert_private(self, other)
        apply = entry.reads._apply_signer("selection", visitor).sign(str(org))
        url = reverse("organisation_apply", args=[apply])
        row = f'<li><a href="{url}"><span><strong>{name}</strong><small>Apply to join</small>'
        self.assertTrue(row in other.content.decode(), "A visitor must still have their own Apply address and label.")
        self.assertNotIn(f'{name}</strong><small>You’re a member</small>', other.content.decode(),
                         "Keep membership personal.")
