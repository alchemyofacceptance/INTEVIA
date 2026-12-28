"""The page's preview and the settings writer follow the Board's seated floor."""

from contextlib import contextmanager
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings

from core import models
from src.intevia.services import cq, cq_reads, discussion
from tests import cq_settings_support as ballots
from tests import test_cq_clarity as clarity
from tests import test_office_record_services as offices
from tests import test_uc1_office_page as sessions
from tests import test_uc2_pages as pages


@contextmanager
def board_settings_holder(owner, board):
    """Isolate the holder-dependent check with the real Board as the selected holder in the owned test database.

    The existing transfer route grants voting settings to a generic Circle, not a Governance Circle.
    Substitute only the holder reader for this fixture organisation, never the count or writer.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.cq4_holder(bigint,timestamptz)'::regprocedure)")
        original, = cursor.fetchone()
        anchor = " WHERE lo.id=p_lo"
        if original.count(anchor) != 1:
            raise AssertionError("Expected one holder-reader source anchor.")
        replacement = anchor + f""" AND p_lo<>{int(owner.pk)}
 UNION ALL
 SELECT b.board_uuid,b.circle_id,'CQ_DELEGATED_CIRCLE'::text,'fixture:board-settings'::text
 FROM public.core_discboard b
 WHERE p_lo={int(owner.pk)} AND b.organism_id=p_lo AND b.circle_id={int(board.pk)}"""
        cursor.execute(original.replace(anchor, replacement, 1))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(original)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=pages.FIXTURE_HASHERS)
class BoardDiscussionFloorPageTests(TransactionTestCase):
    """Use a real bound preparation form and the actual setting proposal and effect."""

    topic = clarity.CQClarityTests.topic

    def test_preparation_confirm_page_opens_with_two_of_three(self):
        """The preview promises a ballot with one conflict and the pressed form keeps that promise."""
        owner, board, founder, chair, author = pages.seated_board(chair_indices=(1,))
        local = {"organism_uuid": owner.organism_id, "circle_uuid": board.circle_uuid,
                 "credential": author.credential}
        journey, _, topic = self.topic(local, markdown="Open the community room on Saturdays.")
        cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4())
        cq.declare_conflict(**(journey | {"credential": founder.credential}),
                            basis="I supplied the estimate.", request_uuid=uuid4())
        client = sessions.signed_in(chair)
        url = pages.path(owner, board, topic["thread"])
        prompt = client.get(url + "?prepare=1")
        self.assertContains(prompt, "Proceed to vote")
        self.assertNotContains(prompt, "Proceed without a vote")
        endpoint, fields = pages.command_form(prompt, "vote_command")
        sent = client.post(endpoint, fields)
        self.assertEqual(sent.status_code, 303)
        status = cq_reads.vote_status(**journey)
        ballot = status["ballot"]
        self.assertEqual(status["phase"], "VOTING")
        opening, = discussion._rows("SELECT facts FROM public.core_cqact WHERE act_uuid=%s", [ballot])
        self.assertEqual({r["person"] for r in opening["facts"]["roster"]}, {chair.pk, author.pk})
        cq.answer(**(journey | {"credential": chair.credential}), ballot_uuid=ballot,
                  request_uuid=uuid4(), choice="QUALIFIED")
        cq.answer(**journey, ballot_uuid=ballot, request_uuid=uuid4(), choice="QUALIFIED")
        result = cq_reads.vote_status(**journey)["result"]["count"]
        self.assertEqual((result["kind"], result["board_total"], result["eligible"], result["qualified"]),
                         ("QUALIFIED", 3, 2, 2))

    def test_board_held_settings_cannot_be_changed_alone_when_one_trustee_is_suspended(self):
        """Three occupied seats still reserve the settings vote; the two active trustees can carry the change."""
        owner, board, founder, chair, third = pages.seated_board(chair_indices=(1,))
        general = {"organism_uuid": owner.organism_id, "credential": founder.credential}
        local = general | {"circle_uuid": board.circle_uuid, "credential": chair.credential}
        # The discussion board must exist before it can be selected as holder.
        discussion.ensure_board(**local, request_uuid=uuid4())
        previous = cq.settings(**general)["version"]
        offices.fixture_membership_state(owner, founder, third, models.OrganismMembership.State.SUSPENDED)
        with board_settings_holder(owner, board):
            row, = discussion._rows("""SELECT h.holder_circle,public.cq4_eligible(%s,public.intevia_clock_statement()) AS eligible
                   FROM public.cq4_holder(%s,public.intevia_clock_statement()) h""", [owner.pk, owner.pk])
            self.assertEqual((row["holder_circle"], row["eligible"]), (board.pk, 3))
            direct = uuid4()
            with self.assertRaises(cq.CQRefused) as refused:
                cq.change_settings(**(general | {"credential": chair.credential}), predecessor=previous,
                                   changes={"clarity_days": 10}, request_uuid=direct)
            self.assertEqual(refused.exception.code, "CQ_SETTINGS_VOTE")
            self.assertEqual(cq.settings(**general)["version"], previous)
            self.assertFalse(discussion._rows("SELECT 1 FROM public.core_cqact WHERE act_uuid=%s", [direct]))
            journey, wording = ballots.propose(self, local, {"clarity_days": 10}, previous)
            ballot = ballots.open_motion(journey, wording, [founder, chair])
            self.assertIsNotNone(ballot)
            result = ballots.settle(journey, ballot, [founder, chair])
            count = result["count"]
            self.assertEqual((count["kind"], count["board_total"], count["eligible"], count["qualified"]),
                             ("QUALIFIED", 3, 2, 2))
            self.assertEqual(result["disposition"], "APPLIED")
            current = cq.settings(**general)
            self.assertNotEqual(current["version"], previous)
            self.assertEqual(current["settings"]["clarity_days"], 10)
            carried_out = cq_reads.implementation_record(**journey, result_uuid=result["post_uuid"])["effect"]
            self.assertEqual(str(carried_out["settings_version"]), str(current["version"]))
