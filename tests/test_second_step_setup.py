"""Turning two-factor authentication on from the You tab, and the rule for an Organisation Coordinator."""
import base64
import re
from uuid import UUID

from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core.accounts.second_step import service, setup, sign_in
from core.models import IdentityTransition, SecondStep
from core.session import SESSION_SECOND_STEP_KEY
from django.core import mail as django_mail
from email_foundation import address_change
from email_foundation.models import AddressRecord
from src.intevia.services.clock import database_now
from tests import s015_0021_support as fixtures
from tests import second_step_support as second

PASSWORD = "governed-test-password"


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_ACCOUNT_PAGES_ENABLED=True,
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SecondStepSetupTests(TransactionTestCase):
    def setUp(self):
        second.test_key(self)
        self.person = fixtures.register_test_learner(username="aldermoor", password=PASSWORD)
        AddressRecord.objects.create(identity=self.person, verified_address="aldermoor@example.invalid",
                                     verified_at=database_now())
        self.login, self.you = reverse("login"), reverse("f0-you")
        self.setup, self.scan, self.finish = (reverse("second-step-" + n) for n in ("setup", "scan", "finish"))
        self.client.post(self.login, {"username": "aldermoor", "password": PASSWORD})

    def test_three_pages_turn_it_on(self):
        """The card and the row lead to three pages. It is on only at Finish, and the inbox is told."""
        you = self.client.get(self.you)
        for words in ("Protect your account", "INTEVIA strongly recommends two-factor authentication.",
                      "After your password, you enter a code from an app.", "Free authenticator apps are available.",
                      "Set it up", "How to set it up", "Two-factor authentication", "Off"):
            self.assertContains(you, words)
        self.assertContains(you, 'href="%s"' % self.setup)
        self.assertContains(you, 'href="%s"' % setup.help_url())
        self.assertContains(self.client.get(self.setup), "Set up two-factor authentication")
        wrong = self.client.post(self.setup, {"password": "not-the-password"})
        self.assertContains(wrong, "Check your current password.", status_code=400)
        self.assertEqual(self.client.get(self.scan).get("Location"), self.setup)
        go = self.client.post(self.setup, {"password": PASSWORD})
        self.assertEqual((go.status_code, go["Location"]), (302, self.scan))
        page = self.client.get(self.scan)
        self.assertContains(page, "The key holds no zero, one or eight. If you see one, it is the letter O, I or B.")
        self.assertContains(page, "Scan this with your authenticator app")
        self.assertContains(page, "<svg")
        secret = service.pending_secret(self.person, UUID(self.client.session[setup.SETUP])).secret
        key = base64.b32encode(secret).decode("ascii").rstrip("=")
        self.assertContains(page, " ".join(re.findall(".{1,4}", key)))
        miss = self.client.post(self.scan, {"code": "000000" if second.code(secret) != "000000" else "111111"})
        self.assertContains(miss, sign_in.WORDS["wrong_code"], status_code=400)
        shown = self.client.post(self.scan, {"code": second.code(secret)})
        self.assertContains(shown, "Save your recovery codes")
        codes = [code for code, _ in shown.context["codes"]]
        self.assertEqual(len(set(codes)), 10)
        for code in codes:
            # Shown in groups of four. The form carries each code whole.
            self.assertContains(shown, "<code>%s</code>" % setup.grouped(code))
            self.assertContains(shown, 'value="%s"' % code)
        self.assertEqual(setup.grouped("ABCDEFGHIJKLMNOP"), "ABCD EFGH IJKL MNOP")
        self.assertFalse(sign_in.is_on(self.person))
        issue = self.client.session[setup.SETUP]
        self.assertContains(shown, 'name="issue" value="%s"' % issue)
        self.assertContains(shown, "After Finish we cannot show these again.")
        unticked = self.client.post(self.finish, {"shown": codes, "issue": issue})
        self.assertContains(unticked, setup.TICK, status_code=400)
        self.assertContains(unticked, setup.grouped(codes[0]), status_code=400)
        self.assertFalse(sign_in.is_on(self.person))
        self.assertEqual(django_mail.outbox, [])
        done = self.client.post(self.finish, {"saved": "yes", "shown": codes, "issue": issue})
        self.assertEqual((done.status_code, done["Location"]), (302, self.you))
        # You says so once, straight after the first Finish: the next page would use the message up.
        after = self.client.get(self.you)
        self.assertContains(after, setup.DONE)
        self.assertNotContains(after, "Protect your account")
        self.assertContains(after, "On")
        # A second Finish by the person who has just finished: it is on, and nothing is said of time.
        again = self.client.post(self.finish, {"saved": "yes", "shown": codes, "issue": issue}, follow=True)
        self.assertContains(again, "Two-factor authentication is on.")
        self.assertNotContains(again, "ran out of time")
        self.assertNotContains(again, setup.STALE)
        row = SecondStep.objects.get(identity=self.person)
        self.assertIsNotNone(row.sealed)
        self.assertEqual(self.client.session[SESSION_SECOND_STEP_KEY], str(row.session_tag))
        self.assertNotIn(setup.SETUP, self.client.session)
        mail, = django_mail.outbox
        self.assertEqual((mail.to[0], mail.subject),
                         ("aldermoor@example.invalid", address_change.NOTICES[address_change.TWO_FACTOR_ON][0]))
        self.assertEqual(IdentityTransition.objects.filter(identity=self.person).order_by("pk").last().action,
                         service.Event.ENABLE)
        self.assertContains(self.client.get(self.setup), "Two-factor authentication is on.")
        self.assertEqual(self.client.get(self.scan).get("Location"), self.setup)

    def test_a_refused_set_up_code_is_never_sent_back_in_the_page(self):
        """After a refusal on the scan page, what was typed is nowhere in the reply; the refusal and hint stay."""
        self.client.post(self.setup, {"password": PASSWORD})
        secret = service.pending_secret(self.person, UUID(self.client.session[setup.SETUP])).secret
        wrong = "918273" if second.code(secret) != "918273" else "918274"
        miss = self.client.post(self.scan, {"code": wrong})
        self.assertContains(miss, sign_in.WORDS["wrong_code"], status_code=400)
        self.assertContains(miss, sign_in.CLOCK_HINT, status_code=400)
        self.assertNotContains(miss, wrong, status_code=400)
        long = self.client.post(self.scan, {"code": "typed-marker-too-long"})
        self.assertContains(long, "Enter the 6-digit code.", status_code=400)
        self.assertNotContains(long, "typed-marker", status_code=400)
        self.assertContains(long, 'name="code"', status_code=400)

    def test_the_square_code_keeps_its_size_and_quiet_border(self):
        """The icon rule must not shrink the square code: no camera reads it at icon size (capture TQ4)."""
        from pathlib import Path

        from django.contrib.staticfiles import finders

        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        found = re.search(r"\.second-step-square svg\{([^}]*)\}", sheet)
        self.assertIsNotNone(found, "The compiled stylesheet must exempt .second-step-square svg from the icon size.")
        rule = found.group(1)
        for part in ("width:100%", "height:auto", "aspect-ratio:1", "stroke:none", "stroke-width:1",
                     "stroke-linecap:butt", "stroke-linejoin:miter"):
            self.assertIn(part, rule, "The square code's rule lost " + part + ".")
        self.assertIn(".second-step-square{max-width:17.8125rem}", sheet)
        square = str(setup._square("otpauth://totp/INTEVIA%3Aaldermoor?secret=" + "A" * 32 + "&issuer=INTEVIA"))
        box = re.search(r'viewBox="0 0 (\d+) (\d+)"', square)
        self.assertIsNotNone(box, "The square code must carry a viewBox so it scales and stays square.")
        self.assertEqual(box.group(1), box.group(2))
        self.assertNotIn("width=", square.split(">", 1)[0])
        # The first dark module sits four modules in from the left and the top: the quiet border.
        self.assertIn('d="M4 4.5h7', square)
        self.assertIn('d="M0 0h%sv' % (int(box.group(1)) // 5), square)

    def test_set_up_returns_to_the_page_inside_intevia_that_sent_the_person(self):
        """Birthing sends ?next=/birth/. Set-up ends there. An address outside INTEVIA is dropped."""
        birth = reverse("founding-conceive")
        for outside in ("https://elsewhere.example/birth/", "//elsewhere.example/birth/", "birth/"):
            with self.assertLogs("intevia.accounts", "WARNING") as heard:
                self.client.get(self.setup, {"next": birth})
                self.client.get(self.setup, {"next": outside})
            self.assertIn("second_step_way_back_outside_intevia", heard.output[0])
            self.assertNotIn(setup.WAY_BACK, self.client.session, outside)
        self.client.get(self.setup, {"next": birth})
        self.assertEqual(self.client.session[setup.WAY_BACK], birth)
        self.client.post(self.setup, {"password": PASSWORD})
        secret = service.pending_secret(self.person, UUID(self.client.session[setup.SETUP])).secret
        shown = self.client.post(self.scan, {"code": second.code(secret)})
        codes = [code for code, _ in shown.context["codes"]]
        done = self.client.post(self.finish, {"saved": "yes", "shown": codes,
                                              "issue": self.client.session[setup.SETUP]})
        self.assertEqual((done.status_code, done["Location"]), (302, birth))
        self.assertTrue(sign_in.is_on(self.person))
        self.assertNotIn(setup.WAY_BACK, self.client.session)

    def _to_the_codes(self):
        self.client.post(self.setup, {"password": PASSWORD})
        secret = service.pending_secret(self.person, UUID(self.client.session[setup.SETUP])).secret
        shown = self.client.post(self.scan, {"code": second.code(secret)})
        return [code for code, _ in shown.context["codes"]], self.client.session[setup.SETUP]

    def test_finish_acknowledges_only_the_codes_on_its_own_page(self):
        """A codes page from an earlier start, or carrying other codes, is refused and nothing is turned on."""
        old_codes, old_issue = self._to_the_codes()
        other = ["A" * 16] * 10
        # Each case starts again, so the first page is always from an earlier start. Six starts: under the limit of 8.
        cases = {
            "an earlier page, whole": lambda codes, issue: {"saved": "yes", "shown": old_codes, "issue": old_issue},
            "this page with the earlier codes": lambda codes, issue: {"saved": "yes", "shown": old_codes, "issue": issue},
            "unticked, with the earlier codes": lambda codes, issue: {"shown": old_codes, "issue": issue},
            "nine of its ten": lambda codes, issue: {"saved": "yes", "shown": codes[:9], "issue": issue},
            "ten other well-shaped strings": lambda codes, issue: {"saved": "yes", "shown": other, "issue": issue},
        }
        for name, data in cases.items():
            with self.subTest(case=name):
                codes, issue = self._to_the_codes()
                self.assertNotEqual(issue, old_issue)
                reply = self.client.post(self.finish, data(codes, issue), follow=True)
                self.assertContains(reply, setup.STALE)
                for code in old_codes + codes:
                    self.assertNotContains(reply, setup.grouped(code))
                self.assertFalse(sign_in.is_on(self.person))
                if name == "an earlier page, whole":
                    # The reply came from the older page. The newer set-up is a different, live one and is kept.
                    self.assertEqual(self.client.session[setup.SETUP], issue)
                else:
                    self.assertNotIn(setup.SETUP, self.client.session)
        self.assertEqual(django_mail.outbox, [])

    def test_an_older_tab_cannot_cancel_or_spoil_a_newer_set_up(self):
        """Cancel and a stale Finish from an older page leave the newer set-up whole, and it can still be finished."""
        cancel = reverse("second-step-cancel")
        old_codes, old_issue = self._to_the_codes()
        codes, issue = self._to_the_codes()
        self.assertNotEqual(issue, old_issue)
        self.assertEqual(self.client.post(cancel, {"issue": old_issue})["Location"], self.setup)
        self.assertEqual(self.client.session[setup.SETUP], issue)
        self.assertEqual(str(SecondStep.objects.get(identity=self.person).pending), issue)
        stale = self.client.post(self.finish, {"saved": "yes", "shown": old_codes, "issue": old_issue}, follow=True)
        self.assertContains(stale, setup.STALE)
        self.assertEqual(self.client.session[setup.SETUP], issue)
        self.assertFalse(sign_in.is_on(self.person))
        done = self.client.post(self.finish, {"saved": "yes", "shown": codes, "issue": issue})
        self.assertEqual((done.status_code, done["Location"]), (302, self.you))
        self.assertTrue(sign_in.is_on(self.person))

    def test_cancel_clears_the_pending_change(self):
        """Cancel on the scan page and on the codes page is a POST that ends the change in the session and the record."""
        cancel = reverse("second-step-cancel")
        self.client.post(self.setup, {"password": PASSWORD})
        page = self.client.get(self.scan)
        self.assertContains(page, 'action="%s"' % cancel)
        self.assertContains(page, 'form="second-step-cancel"')
        self.assertEqual(self.client.get(cancel)["Location"], self.setup)
        self.assertIn(setup.SETUP, self.client.session, "Opening the address changes nothing: only a POST cancels.")
        issue = self.client.session[setup.SETUP]
        self.assertContains(page, 'name="issue" value="%s"' % issue)
        self.assertEqual(self.client.post(cancel)["Location"], self.setup)
        self.assertIn(setup.SETUP, self.client.session, "A Cancel that names no set-up cancels none.")
        self.assertEqual(self.client.post(cancel, {"issue": issue})["Location"], self.setup)
        self.assertNotIn(setup.SETUP, self.client.session)
        self.assertIsNone(SecondStep.objects.get(identity=self.person).pending)
        codes, issue = self._to_the_codes()
        self.client.post(cancel, {"issue": issue})
        row = SecondStep.objects.get(identity=self.person)
        self.assertEqual((row.pending, row.pending_digests, row.sealed), (None, [], None))
        late = self.client.post(self.finish, {"saved": "yes", "shown": codes, "issue": issue})
        self.assertEqual(late["Location"], self.setup)
        self.assertFalse(sign_in.is_on(self.person))

    def test_a_coordinator_is_confined_until_it_is_on(self):
        """A Coordinator with it off reaches set-up, the address pages, the one help page and Sign out."""
        from core import models
        from core.management.commands import setup_alpha_trustee as alpha
        from src.intevia.services import library_how_pages, root_genesis
        from tests import root_genesis_support
        from tests.test_sr_office_actions import SROfficeActionTests

        root_genesis.execute(root_genesis_support.command())
        alpha.publish_library_pages(models.RootGenesis.objects.get(), alpha.library_drafts(), declare=True)
        fixture = SROfficeActionTests()
        fixture._start_organism()
        actor, client = fixture.actor, Client()
        reason = "As an Organisation Coordinator you need two-factor authentication before you go on."
        sign_out = 'action="%s"' % reverse("logout")
        reply = client.post(self.login, {"username": actor.credential.username, "password": PASSWORD})
        self.assertEqual((reply.status_code, reply["Location"]), (302, self.setup))
        for name in ("shell", "f0-you", "event-list"):
            reply = client.get(reverse(name))
            self.assertEqual((reply.status_code, reply.get("Location")), (302, self.setup))
        # No confirmed address yet: the reason, the way to confirm, Sign out, and no way back to this page.
        first = client.get(self.setup)
        for words in (reason, "Confirm your email address first.", "Check your email", sign_out, "Sign out"):
            self.assertContains(first, words)
        self.assertNotContains(first, "Go back")
        check = client.get(reverse("account-check"))
        self.assertEqual(check.status_code, 200)
        self.assertContains(check, sign_out)
        # The one help page opens. No other Library document does.
        help_page = client.get(setup.help_url())
        self.assertContains(help_page, library_how_pages.PAGES[library_how_pages.TWO_FACTOR][0])
        for other in (library_how_pages.LIBRARY, library_how_pages.INDEX):
            reply = client.get(reverse("library_document", args=[other]))
            self.assertEqual((reply.status_code, reply.get("Location")), (302, self.setup))
        # With a confirmed address: the reason still, the password form, Sign out, and no Cancel to nowhere.
        AddressRecord.objects.create(identity=actor, verified_address="coordinator@example.invalid",
                                     verified_at=database_now())
        ready = client.get(self.setup)
        for words in (reason, 'name="password"', sign_out):
            self.assertContains(ready, words)
        self.assertNotContains(ready, "Cancel")
        with self.settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False):
            self.assertEqual(client.get(reverse("shell")).status_code, 200)
        # Sign out works from here.
        leaving = Client()
        leaving.post(self.login, {"username": actor.credential.username, "password": PASSWORD})
        leaving.post(reverse("logout"))
        self.assertTrue(leaving.get(self.setup)["Location"].startswith(self.login))
        _, _, tag = second.turn_on(self, actor, PASSWORD)
        second.pass_session(client, tag)
        self.assertEqual(client.get(reverse("shell")).status_code, 200)
        self.assertNotContains(client.get(reverse("f0-you")), reason)
        self.assertEqual(self.client.get(reverse("shell")).status_code, 200)
