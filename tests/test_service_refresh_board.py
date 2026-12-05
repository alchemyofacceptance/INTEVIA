"""Exercise the Board refresh when the trustee holding a voted task resigns."""

from django.test import TransactionTestCase

from src.intevia.services import cq, elections
from tests import service_refresh_support as refresh
from tests import test_service_work_board as board


class BoardRefreshTests(refresh.RefreshChecks, TransactionTestCase):
    # Reuse the checked election and vote builders without inheriting any
    # test methods. RefreshChecks supplies the founder's catalogue entry.
    topic = board.BoardWorkTests.topic
    activate_board = board.BoardWorkTests.activate_board
    seat_board = board.BoardWorkTests.seat_board
    delegate = board.BoardWorkTests.delegate
    refusal = cq.CQRefused

    def setUp(self):
        self.delegate(notice=True)
        self.cause = {"ending_place": self.seat.pk, "ending_office": None}
        self.ready_work()

    def depart(self):
        return elections.resign_board_place(
            **(self.general | {"credential": self.worker.credential}),
            participation_uuid=self.seat.participation_uuid, **self.article,
            provision="Trustee notice", request_uuid=self.key,
        )

    def check_source(self, result, end):
        self.assertEqual(
            (result["effect"], result["act"]), ("DATED", end.composed_from_event_uuid),
            "The trustee's dated notice must supply this seat ending.",
        )
        self.assertEqual(
            refresh.rows(
                """SELECT act_uuid, actor_id FROM public.core_cqact
                    WHERE operation='BOARD_RESIGN' AND organism_id=%s""",
                [self.owner.pk],
            ),
            [(result["act"], self.worker.pk)],
            "Only one resignation may be recorded and it must be this trustee's.",
        )

    def test_resignation(self):
        """P2C-04. A blocked trustee resignation takes effect only with its single handover on retry."""
        self.check_blocked_departure()

    def test_opposite_order(self):
        """P2C-05. A trustee holding the Activity gives way to the locked organisation."""
        self.check_opposite_order()

    def test_live_limit(self):
        """P2C-06. A successful Board drain leaves the caller's live lock limit intact."""
        self.check_live_limits()
