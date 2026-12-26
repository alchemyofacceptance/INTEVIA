"""Prove the follow-up writer compares the two actual category audiences at delivery."""
from uuid import uuid4

from django.test import TransactionTestCase

from src.intevia.services import care_discussion, cq, discussion
from tests import cq_authority_support as boards, cq_settings_support as ballots
from tests.office_record_support import a1_adopt_policy
from tests.test_c500_care_guidance import footprint, start_before_delivery
from tests import test_cq_clarity as clarity
from tests.test_policy_revision_pages import FIRST_TEXT, PAYMENT
from tests.test_uc2_pages import activate_trustees


class GuidanceAudienceTests(TransactionTestCase):
    def test_followup_refuses_a_wider_destination_and_admits_a_narrower_one(self):
        """TAR-1: CARE's follow-up is not posted where more people could read it than could read its source, and is
        posted where fewer can."""
        owner, organisation, trustees, board = boards.ordinary(3, board=True)
        founder, coordinator = trustees[:2]
        version, binding, _ = a1_adopt_policy(owner, founder, "payment-policy", FIRST_TEXT)
        discussion.set_probation_access(**organisation, enabled=True, request_uuid=uuid4())
        activate_trustees(organisation, board)
        boards.appoint_board_coordinator(owner, board, founder, coordinator)
        # The Board has no Chair, so the Organisation Coordinator acts for it, not the person seated (ruling XC3).
        scope = organisation | {"circle_uuid": board.circle_uuid, "credential": founder.credential}
        discussion.ensure_board(**scope, request_uuid=uuid4())

        category = uuid4()
        details = dict(**scope, category_uuid=category, name="Repair decisions", order=0, description="")
        discussion.create_category(**details, access="MEMBERS", request_uuid=uuid4())
        journey, _, opening = clarity.CQClarityTests.topic(self, scope, category_id=category, markdown=PAYMENT)
        cq.put_forward(**journey, version_uuid=opening["version"], request_uuid=uuid4())
        ballot = ballots.open_motion(journey, opening["version"], trustees)
        result = ballots.settle(journey, ballot, trustees)
        cause = uuid4()
        source = start_before_delivery(
            **(scope | {"credential": founder.credential}), title="Review the payment rule",
            binding=binding, head=version.pk, text_basis=version.pk, origin_kind="RESULT",
            origin_result=result["post_uuid"], origin_thread=journey["thread_uuid"], request_uuid=cause,
            wording="[#approval] Obtain two quotations.", author_ids=[founder.pk], affirm=True,
        )

        for access in ("PROBATIONARY", "COORDINATORS"):
            with self.subTest(destination=access):
                previous = discussion.category_history(**scope, category_uuid=category)[-1]["version_uuid"]
                discussion.revise_category(**details, predecessor=previous, access=access, request_uuid=uuid4())
                levels = discussion._rows("""
                    SELECT t.thread_uuid, c.access_level FROM public.discp_threads t
                    JOIN public.disc_categories c USING(category_uuid) WHERE t.thread_uuid IN (%s,%s)
                """, [source, journey["thread_uuid"]])
                actual = {row["thread_uuid"]: row["access_level"] for row in levels}
                expected = {source: "MEMBERS", journey["thread_uuid"]: access}
                self.assertEqual(actual, expected, f"Reading the two Topic categories should give {expected}; got {actual}.")
                before = footprint()
                receipt = care_discussion.deliver_followup("POLICY_SUGGESTED", cause)
                if access == "PROBATIONARY":
                    self.assertIsNone(receipt, f"Delivering from members to the wider probationary category should give no receipt; got {receipt}.")
                    self.assertEqual(footprint(), before,
                                     "Wider delivery should leave all receipt, post and event counts unchanged; the database footprint changed.")
                else:
                    rows = discussion._rows("""
                        SELECT g.receipt,g.cause,g.thread_uuid,p.creation_act FROM public.core_c500guidance g
                        JOIN public.core_discpost p ON p.creation_act=g.receipt WHERE g.cause=%s
                    """, [cause])
                    expected_row = dict(receipt=receipt, cause=cause, thread_uuid=journey["thread_uuid"], creation_act=receipt)
                    self.assertEqual(rows, [expected_row],
                                     f"Delivering to coordinators should link one native post to this cause and destination; got {rows}.")
