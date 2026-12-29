"""A public Apply link starts a private journey to the current question."""

from uuid import UUID

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import application_entry
from core.accounts.second_step import service, setup
from core.models import Identity
from src.intevia.services import organism_application_reads as reads
from tests import second_step_support as second
from tests import test_account_pages as accounts
from tests import test_law_acts as laws


@override_settings(ALLOWED_HOSTS=["testserver"], SETTINGS_MODULE="intevia.alpha_settings",
                   INTEVIA_ACCOUNT_PAGES_ENABLED=True, INTEVIA_ACCOUNT_JOIN_ENABLED=True,
                   APPLICATION_LINK_SIGNING_KEY="invitation-test-only" * 4,
                   INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid",
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WelcomeTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.owner = laws.ordinary_birth(offering_choice="FREE")
        self.org = self.lo.organism_id
        self.reader = reads.OrganismApplicationReader(authority=None, clock=None)
        self.link = self.reader.application_link(self.org, self.owner)
        self.url = reverse("organisation_apply", args=[self.link])

    def test_join_returns_after_saving_codes(self):
        """A new holder can open the current question without copying the shared link into another address."""
        second.test_key(self)
        accounts.AccountPagesTests.setUp(self)
        page = self.client.get(self.url)
        self.assertContains(page, "Create account")
        self.assertContains(page, "Sign in")
        self.assertContains(page, "What happens next")
        self.assertNotContains(page, self.link)
        self.assertNotContains(page, str(self.org))
        self.assertEqual(page["Referrer-Policy"], "no-referrer")
        join = page.context["create_url"]
        opened = self.client.get(join)
        response = self.client.post(join, self.fields | {"request_id": opened.context["request_id"]})
        self.assertEqual(response.url, reverse("account-check"))
        person = Identity.objects.get(credential__username=self.fields["username"])
        proof = accounts.AccountPagesTests._proof(self, person)
        confirmed = self.client.post(reverse("account-confirm"), proof)
        self.assertEqual(confirmed.url, reverse("second-step-setup"))
        self.assertNotIn(self.link, self.client.session[setup.WAY_BACK])
        self.client.get(confirmed.url)
        scan = self.client.post(confirmed.url, {"password": self.fields["password"]})
        issue = self.client.session[setup.SETUP]
        current = service.pending_secret(person, UUID(issue))
        shown = self.client.post(scan.url, {"code": second.code(current.secret)})
        codes = [value for value, _ in shown.context["codes"]]
        done = self.client.post(reverse("second-step-finish"), {"saved": "yes", "shown": codes, "issue": issue})
        self.assertNotIn(self.link, done.url)
        self.assertNotIn(setup.WAY_BACK, self.client.session)
        resumed = self.client.get(done.url)
        self.assertEqual(resumed.context["continue_url"], self.url)
        from tests.test_f0_ui import Markup
        page = Markup(resumed.content.decode())
        button, = [link for link in page.select("a") if link["text"].strip() == "Continue to application"]
        self.assertEqual(button["attrs"]["href"], self.url)
        application = self.client.get(button["attrs"]["href"])
        self.assertEqual(application.status_code, 200)
        self.assertTrue(application.context["question"])
        self.assertTrue(application.context["heading"].startswith("Apply to join "))

    def test_joining_off_still_offers_sign_in(self):
        """A site which cannot create accounts must explain this before sign-in."""
        with self.settings(INTEVIA_ACCOUNT_JOIN_ENABLED=False):
            page = self.client.get(self.url)
            self.assertContains(page, "You cannot open an account here yet.")
            self.assertNotContains(page, "Create account")
            self.assertNotContains(page, reverse("account-join"))
            self.assertContains(page, page.context["application_login_url"])

    def test_broken_and_replaced_links_never_start_a_return(self):
        """A signature alone cannot disclose a welcome or start an application."""
        self.reader.replace_application_link(self.org, self.owner)
        for url in (self.url, self.url + "x" if not self.url.endswith("/") else self.url[:-1] + "x/"):
            page = self.client.get(url)
            self.assertContains(page, "There’s no application to open here.", status_code=404)
            self.assertNotIn(application_entry._RETURNS, self.client.session)
            self.assertEqual(page["Referrer-Policy"], "no-referrer")

    def settings_client(self):
        from tests import test_uc1_office_page as offices

        return offices.signed_in(self.owner), reverse("application_settings", args=[self.org])

    def test_directory_default_and_private_preview(self):
        """Directory visibility supplies the initial choice, but an explicit choice is independent."""
        from core import application_office

        client, url = self.settings_client()
        page = client.get(url)
        name = application_office.org_name(self.org)
        self.assertFalse(page.context["listed"])
        self.assertFalse(page.context["visible"])
        self.assertNotContains(self.client.get(self.url), name)
        listed = client.post(url, {"intent": page.context["intent"], "opened_off": "0", "listed_off": "0",
                                   "opened": "1", "listed": "1"})
        self.assertTrue(listed.context["visible"])
        self.assertContains(self.client.get(self.url), name)
        saved = client.post(url, {"intent": listed.context["welcome_intent"], "welcome_off": "0", "why": "Private."})
        self.assertContains(saved, "Apply page saved.")
        guest = self.client.get(self.url)
        self.assertContains(guest, "Apply to join an organisation on INTEVIA")
        self.assertNotContains(guest, name)
        self.assertNotContains(guest, "Private.")
        self.assertTrue(saved.context["listed"])

    def test_copy_is_escaped_and_independent(self):
        """Only the chosen words reach the page and preview, leaving the founding record untouched."""
        from core.models import LOFoundingContentVersion

        record = LOFoundingContentVersion.objects.get(living_organism=self.lo, version=1)
        original = record.purpose
        client, url = self.settings_client()
        page = client.get(url)
        why = '<meadow> & "all"'.ljust(255, "!")
        data = {"intent": page.context["welcome_intent"], "welcome_off": "0", "visible": "1", "why": why}
        saved = client.post(url, data)
        self.assertContains(saved, "Apply page saved.")
        self.assertNotContains(saved, why)
        guest = self.client.get(self.url)
        self.assertNotContains(guest, why)
        self.assertContains(guest, "&lt;meadow&gt; &amp; &quot;all&quot;", count=2)
        self.assertContains(guest, 'property="og:title" content="Apply to join ' + record.name)
        self.assertNotContains(guest, original)
        record.refresh_from_db()
        self.assertEqual(record.purpose, original)
        self.assertEqual(client.post(url, data).status_code, 409)
        for value in ("Two\nlines", "Too long" * 32, "Two\u2028lines"):
            refused = client.post(url, data | {"intent": saved.context["welcome_intent"], "why": value})
            self.assertContains(refused, "one line of up to 255 characters", status_code=409)
        self.assertEqual(client.get(url).context["why"], why)

    def test_vote_blocks_both_changes(self):
        """A newly required vote prevents a Coordinator using an earlier form to publish either field."""
        from unittest.mock import patch
        from core import application_settings
        from core.models import ApplyWelcome

        client, url = self.settings_client()
        intent = client.get(url).context["welcome_intent"]
        with patch.object(application_settings, "_rule", return_value=application_settings._VOTE):
            self.assertNotContains(client.get(url), "Save Apply page")
            response = client.post(url, {"intent": intent, "welcome_off": "0", "visible": "1", "why": "Meadows."})
            self.assertEqual(response.status_code, 409)
        self.assertFalse(ApplyWelcome.objects.filter(living_organism=self.lo).exists())

    def applicant(self):
        from tests import s015_0021_support as support
        from tests import test_uc1_office_page as offices

        person = support.register_test_learner(username="guest")
        return offices.signed_in(person), person

    def test_a_replacement_during_joining_stops_the_old_form(self):
        """An old Apply return must not silently become a general account opening."""
        accounts.AccountPagesTests.setUp(self)
        join = self.client.get(self.url).context["create_url"]
        data = self.fields | {"request_id": self.client.get(join).context["request_id"]}
        self.reader.replace_application_link(self.org, self.owner)
        self.assertEqual(self.client.post(join, data).status_code, 404)
        self.assertFalse(Identity.objects.filter(credential__username=self.fields["username"]).exists())

    def test_closure_stops_an_open_question_and_a_pending_return(self):
        """A link open in two browsers stops for the signed-in applicant and for someone halfway through sign-in."""
        from urllib.parse import parse_qs, urlsplit
        from core.models import Application

        client, person = self.applicant()
        login = self.client.get(self.url).context["application_login_url"]
        handle = parse_qs(urlsplit(login).query)["application"][0]
        self.client.force_login(person.credential)
        from core.session import bind_identity_session
        from types import SimpleNamespace

        session = self.client.session
        bind_identity_session(SimpleNamespace(session=session), person)
        session.save()
        self.assertIn(handle, session[application_entry._RETURNS])
        data = {"intent": client.get(self.url).context["intent"], "reason": "Meadow " * 32}
        officer, url = self.settings_client()
        close = officer.post(url, {"intent": officer.get(url).context["intent"], "opened_off": "0", "listed_off": "0"})
        self.assertFalse(close.context["opened"])
        returned = self.client.get(reverse("f0-organisation"), {"resume_application": handle})
        self.assertEqual(returned.status_code, 404)
        self.assertNotContains(returned, "Continue to application", status_code=404)
        self.assertEqual(client.post(self.url, data).status_code, 404)
        self.assertFalse(Application.objects.filter(applicant=person).exists())

    def test_replacement_between_read_and_write(self):
        """The writer still checks the serial after the page has admitted an otherwise valid press."""
        from unittest.mock import patch
        from core.models import Application
        from src.intevia.services.organism_application_service import OrganismApplicationService

        client, person = self.applicant()
        data = {"intent": client.get(self.url).context["intent"], "reason": "Meadow " * 32}
        submit = OrganismApplicationService.submit_application
        new = []

        def interleaved(service, command, **kwargs):
            new.append(self.reader.replace_application_link(self.org, self.owner))
            return submit(service, command, **kwargs)

        with patch.object(OrganismApplicationService, "submit_application", interleaved):
            self.assertEqual(client.post(self.url, data).status_code, 409)
        self.assertFalse(Application.objects.filter(applicant=person).exists())
        self.assertEqual(client.post(self.url, data).status_code, 404)
        fresh = reverse("organisation_apply", args=[new[0]])
        data["intent"] = client.get(fresh).context["intent"]
        self.assertContains(client.post(fresh, data), "You applied to join")
        self.assertEqual(Application.objects.filter(applicant=person).count(), 1)

    def test_application_wait_keeps_the_reason_and_sends_nothing(self):
        """After the hourly allowance the applicant can read the wait and keep the entered reason."""
        from core.accounts.common import entry_wait
        from core.models import Application

        client, person = self.applicant()
        page = client.get(self.url)
        for _ in range(10):
            self.assertIsNone(entry_wait(page.wsgi_request, "apply", account=str(person.identity_id)))
        reason = "A place to meet our neighbours. " * 8
        stopped = client.post(self.url, {"intent": page.context["intent"], "reason": reason})
        self.assertContains(stopped, "Too many application attempts", status_code=429)
        self.assertContains(stopped, "Try again in", status_code=429)
        self.assertTrue(0 < int(stopped["Retry-After"]) <= 3600)
        self.assertEqual(stopped.context["answer"], reason)
        self.assertFalse(Application.objects.filter(applicant=person).exists())

    def test_join_wait_explains_when_to_try_again(self):
        """An address that has used its short allowance must see why no account opened and when to retry."""
        from core.accounts.common import entry_wait

        accounts.AccountPagesTests.setUp(self)
        page = self.client.get(reverse("account-join"))
        for _ in range(8):
            self.assertIsNone(entry_wait(page.wsgi_request, "join", account="guest", destination=self.fields["email"]))
        stopped = self.client.post(reverse("account-join"), self.fields | {"request_id": page.context["request_id"]})
        self.assertContains(stopped, "Too many attempts to open an account", status_code=429)
        self.assertContains(stopped, "Try again in", status_code=429)
        self.assertTrue(0 < int(stopped["Retry-After"]) <= 900)
        self.assertFalse(Identity.objects.filter(credential__username=self.fields["username"]).exists())


class EntryWindowTests(TransactionTestCase):
    def test_each_hour_and_day_ends_at_the_first_counted_press(self):
        """An expired hour cannot reset the day, and refused presses cannot move the time to retry."""
        from datetime import timedelta
        from unittest.mock import patch

        from django.test import RequestFactory
        from core.accounts import common

        start = common.database_now()
        for purpose in ("join", "apply"):
            request = RequestFactory().post("/")
            def press(minute):
                with patch.object(common, "database_now", return_value=start + timedelta(minutes=minute)):
                    return common.entry_wait(request, purpose, account="one", destination="test@example.invalid")
            for hour in (0, 60):
                for i in range(10):
                    self.assertIsNone(press(hour + (16 if i >= 8 else 0)))
                self.assertEqual(press(hour + 17)[2], 43 * 60)
            for _ in range(5):
                self.assertIsNone(press(120))
            self.assertEqual(press(120)[2], 22 * 3600)
            self.assertEqual(press(1439)[2], 60)
            self.assertIsNone(press(1440))

    def test_network_budgets_are_shared_across_people(self):
        """Changing account or inbox cannot obtain another network allowance for either journey."""
        from datetime import timedelta
        from unittest.mock import patch

        from django.test import RequestFactory
        from core.accounts import common

        start = common.database_now()
        request = RequestFactory().post("/")
        # Joining: one address keeps its 15 minutes and has no hour or day, so a full hall is not shut out (direction 488).
        def join(minute, i):
            with patch.object(common, "database_now", return_value=start + timedelta(minutes=minute)):
                return common.entry_wait(request, "join", account=f"j{i}", destination=f"j{i}@example.invalid")
        for i in range(30):
            self.assertIsNone(join(0, i))
        self.assertEqual(join(0, 1000)[2], 15 * 60)
        for block in range(1, 5):
            for i in range(30):
                self.assertIsNone(join(16 * block, 100 * block + i))
        for purpose, hourly, daily in (("apply", 60, 200),):
            def press(minute, i):
                with patch.object(common, "database_now", return_value=start + timedelta(minutes=minute)):
                    return common.entry_wait(request, purpose, account=str(i), destination=f"{i}@example.invalid")
            for i in range(daily):
                minute = 60 * (i // hourly) + (16 if i % hourly >= 25 else 0)
                self.assertIsNone(press(minute, i))
                if i == hourly - 1:
                    self.assertEqual(press(20, daily + 1)[2], 40 * 60)
            self.assertEqual(press(360, daily + 2)[2], 18 * 3600)
            self.assertIsNone(press(1440, daily + 3))
