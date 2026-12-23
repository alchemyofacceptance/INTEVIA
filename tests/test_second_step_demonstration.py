"""Demonstration accounts: a public secret on a disposable database, and nothing that skips the second step."""
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase, override_settings

from core.accounts.second_step import codes, demonstration, service
from core.models import SecondStep
from src.intevia.services.clock import database_now
from tests import s015_0021_support as fixtures
from tests import second_step_support as second

PASSWORD = "governed-test-password"


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DemonstrationTests(TransactionTestCase):
    def run_part(self, *arguments):
        out = StringIO()
        call_command("second_step_demonstration", *arguments, stdout=out)
        return out.getvalue()

    def test_enrol_sheet_code_and_release_check(self):
        """Only a Coordinator is enrolled; only a public secret yields a code; the release check sees it."""
        from tests.test_sr_office_actions import SROfficeActionTests

        second.test_key(self)
        fixture = SROfficeActionTests()
        fixture._start_organism()
        actor = fixture.actor
        name = actor.credential.username
        member = fixtures.register_test_learner(username="fernhollow", password=PASSWORD)
        second.turn_on(self, member, PASSWORD)
        self.assertIn("No account on this site holds a demonstration secret.", self.run_part("check"))
        with patch.object(demonstration, "fixture_terms_permitted", return_value=False):
            with self.assertRaisesMessage(CommandError, "only on a disposable database"):
                self.run_part("enrol")
        self.assertFalse(SecondStep.objects.filter(identity=actor).exists())
        # A serving Coordinator no set-up command made gets no public secret.
        self.assertNotIn(name.casefold(), demonstration.known_usernames())
        self.assertIn("alpha-rowan", demonstration.known_usernames())
        self.assertIn("dec-founder", demonstration.known_usernames())
        self.assertEqual(demonstration.fixture_identities(), {})
        self.assertIn("No Organisation Coordinator needed it.", self.run_part("enrol"))
        self.assertFalse(SecondStep.objects.filter(identity=actor).exists())
        # A demonstration username is not enough: with no record of a set-up command, still nothing,
        # and the inspection counts the name without saying it.
        known = patch.object(demonstration, "known_usernames", return_value=frozenset({name.casefold()}))
        known.start()
        self.addCleanup(known.stop)
        named = self.run_part("enrol")
        self.assertIn("No Organisation Coordinator needed it.", named)
        self.assertIn("1 account(s) here have a demonstration username and no record", named)
        self.assertNotIn(name, named)
        self.assertFalse(SecondStep.objects.filter(identity=actor).exists())
        self.assertIn("1 account(s) here have a demonstration username and no record", self.run_part("check"))
        # The record decides. This stands in for the activation a set-up command leaves.
        made = patch.object(demonstration, "fixture_identities", return_value={actor.pk: name})
        made.start()
        self.addCleanup(made.stop)
        self.assertEqual(demonstration.unrecorded(), 0)
        self.assertEqual(self.run_part("enrol").strip(),
                         "Two-factor authentication is on for demonstration account " + name)
        self.assertIn("No Organisation Coordinator needed it.", self.run_part("enrol"))
        self.assertTrue(demonstration.holds_public_secret(actor))
        self.assertFalse(demonstration.holds_public_secret(member))
        sheet = self.run_part("sheet")
        self.assertIn(name, sheet)
        self.assertIn(demonstration.setup_key(name)[:4], sheet)
        self.assertNotIn("fernhollow", sheet)
        shown = self.run_part("code", name).strip()
        self.assertEqual(shown, codes.code(demonstration.secret_for(name), int(database_now().timestamp()) // 30))
        # The code is a real second step: the password is still asked, and the code is checked by the service.
        self.assertFalse(service.start_sign_in(actor, "not-the-password"))
        started = service.start_sign_in(actor, PASSWORD)
        self.assertTrue(service.check(actor, started.handle, shown))
        with self.assertRaisesMessage(CommandError, "does not hold a demonstration secret"):
            self.run_part("code", "fernhollow")
        with self.assertRaisesMessage(CommandError, "No person has that username"):
            self.run_part("code", "nobody-of-that-name")
        with self.assertRaisesMessage(CommandError, "1 account(s) on this site hold a public demonstration secret"):
            self.run_part("check")
        # Renamed since enrolment: the secret is still the public one of a known demonstration username.
        with patch.object(demonstration, "_username", side_effect=lambda person: person.credential.username + "-renamed"):
            self.assertEqual(demonstration.public_name(actor), name.casefold())
            self.assertFalse(demonstration.holds_public_secret(member))
            self.assertEqual(self.run_part("code", name).strip(), codes.code(
                demonstration.secret_for(name), int(database_now().timestamp()) // 30))
            self.assertIn(demonstration.setup_key(name)[:4], self.run_part("sheet"))
            with self.assertRaisesMessage(CommandError, "1 account(s) on this site hold a public demonstration secret"):
                self.run_part("check")
        # An account whose secret cannot be opened is not clean: the check refuses.
        with patch.object(demonstration.vault, "open_secret", side_effect=demonstration.vault.CannotOpen()):
            with self.assertRaisesMessage(CommandError, "could not be opened"):
                self.run_part("check")
        self.assertTrue(service.erase(actor))
        self.assertIn("No account on this site holds a demonstration secret.", self.run_part("check"))

    def test_a_set_up_commands_activation_is_the_record(self):
        """An account is a demonstration account by the activation its set-up command recorded, whatever its name."""
        from core.management.commands import setup_december_organisation as december

        other = fixtures.register_test_learner(username="dec-founder", password=PASSWORD)
        self.assertEqual(demonstration.fixture_identities(), {})
        self.assertEqual(demonstration.unrecorded(), 1, "The name alone is counted and gives nothing.")
        # Registered under the December command's own reference for one of its cast, with another name.
        person = fixtures.register_test_learner(
            username="not-a-demonstration-name", password=PASSWORD,
            correlation_id=december.scenario_id("register:dec-trustee-two"))
        self.assertEqual(demonstration.fixture_identities(), {person.pk: "dec-trustee-two"})
        self.assertNotIn(other.pk, demonstration.fixture_identities())
        self.assertEqual(demonstration.unrecorded(), 1)
