"""Direction 184, box 2: real terms on the Alpha on one PC, so the founding can be rehearsed there by the live road."""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase
from psycopg import ConnectionInfo

from core import models
from core.management.commands import found_intevia, issue_pc_terms
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import LearnerRegistrationService


def run(*options):
    output = StringIO()
    try:
        call_command("issue_pc_terms", *options, stdout=output)
    except CommandError as refusal:
        return output.getvalue(), str(refusal)
    return output.getvalue(), ""


class PcTermsTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_the_pc_records_the_approved_words_as_real_terms_and_refuses_anywhere_else(self):
        """TAR-1: direction 184. Anywhere but the Alpha on one PC the command refuses and records nothing. On that PC it records the approved ALPHA-TEST-1 words as real terms under the label PC-ALPHA-1, which the account page then offers, and Text B as the plan's terms; a second issue records nothing more."""
        output, refusal = run("--issue")
        self.assertIn(found_intevia.NOT_THIS_PC, refusal)
        self.assertFalse(models.PlatformTermsVersion.objects.exists())
        with patch.object(found_intevia, "_this_pc"):
            # The session check runs for real: on a PC the database is in Docker, and names another address.
            with patch.object(ConnectionInfo, "hostaddr", "172.17.0.2"):
                self.assertIn(found_intevia.NOT_THIS_PC, run("--issue")[1])
            self.assertIn("READY", run("--check")[0])
            output, refusal = run("--issue")
            self.assertEqual(refusal, "")
            self.assertIn("ISSUED  site=intevia-alpha-on-this-pc  label=PC-ALPHA-1", output)
            terms = models.PlatformTermsVersion.objects.get()
            self.assertEqual((terms.version_label, terms.is_fixture), ("PC-ALPHA-1", False))
            self.assertIn("INTEVIA Alpha terms for the test environment only", terms.text_body)
            now = database_now()
            offered = LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)
            self.assertEqual(offered.pk, terms.pk, "The account page should offer these terms.")
            self.assertIn("CURRENT", run("--check")[0])
            self.assertIn("REFUSED", run("--issue")[1])
            self.assertEqual(models.PlatformTermsVersion.objects.count(), 1)
            output, refusal = run("--issue", "--kind", "plan")
            self.assertEqual(refusal, "")
            plan = models.OrganismEntitlementPolicyText.objects.get()
            self.assertEqual((plan.policy_version, plan.text_sha256), (1, issue_pc_terms.PLAN.pin))
            self.assertTrue(plan.accepted_text.startswith("# INTEVIA Beta: the subscription plan"))
