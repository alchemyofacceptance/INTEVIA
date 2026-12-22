"""Check the Beta mix and which curriculum survives a change of offering."""

from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import education_authority as authority
from src.intevia.services import education_session_commands as sessions
from tests.test_education_authority_allocation import AllocationFixture


class BetaAllocationTests(AllocationFixture, TransactionTestCase):
    def test_p05_beta(self):
        """U8-AUTH-P05b. Beta warns at the limit and counts each further Course and run."""
        self.mixed_count("COMPLIMENTARY_BETA")

    def test_p05_heads(self):
        """U8-AUTH-P05c. With two live heads, expiry preserves only the selected curriculum and its count."""
        self.organisation("COMPLIMENTARY_BETA")
        self.decide(self.scope, authority.prepare_decision(self.scope, self.grant))
        additional = self.decide(self.other, authority.prepare_decision(self.other, self.grant))
        args = self.compose()
        self.confirm(args, sessions.prepare_release(**args))
        first = self.first
        offer = self.run_offer(first.course)
        key = uuid4()
        self.schedule(offer, key)
        self.two_heads(first, offer, key, additional.decision)
