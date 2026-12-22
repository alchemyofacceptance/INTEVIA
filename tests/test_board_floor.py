"""The platform minimum constrains the Board without supplying its local constitution."""

from dataclasses import replace
from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import cq, discussion, law_acts, root_genesis
from tests import committee_support, cq_authority_support, election_support, root_genesis_support
from tests import s015_0021_support as support
from tests import test_election_mandates as mandates, test_law_acts as law


BELOW = "CIRCLE_G4_MAKEUP_BELOW_FLOOR"
WORDS = (
    "The Board could not be opened. This organisation's own rules allow a Board of fewer than three people. "
    "INTEVIA needs at least three. The Board stays closed. Ask an Organisation Coordinator to arrange a "
    "change to that rule, then try again."
)


def makeup(lo, at=None, known=None):
    at = at or support.database_now()
    return discussion._rows("SELECT public.c108_board_makeup(%s,%s,%s) AS rule",
                            [lo.pk, at, known or at])[0]["rule"]


class BoardFloorTests(TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic

    def inherit(self, root, minimum, law_class="ARTICLE", maximum=None):
        steward = root.founder_identity
        document = law.board_makeup_document(steward, minimum, maximum)
        proposal = replace(law.adoption(root, document, law_class), scope="PLATFORM")
        receipt = law_acts.OrganismLawService().adopt_law(law.command(steward, proposal))
        self.assertEqual((receipt.status, receipt.route), ("ADOPT", "FOUNDER_STEWARD"), receipt.message)

    def board(self, minimum):
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=max(3, minimum),
                                         board_minimum=minimum)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        scope = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        election_support.enable_voting(scope)
        cq_authority_support.seat_trustee(lo, founder, board, 1)
        return lo, founder, board, dict(scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())

    def refused(self, board, request):
        board.refresh_from_db()
        before = board.head_event_id
        self.assertEqual(makeup(board.parent_organism)["problem"], BELOW)
        with self.assertRaises(circles.CircleAccessRefused) as error:
            circles.activate(**request)
        self.assertEqual(str(error.exception), WORDS)
        board.refresh_from_db()
        self.assertEqual(board.head_event_id, before)
        self.assertNotEqual(board.state, "ACTIVE")
        self.assertFalse(models.CircleStateEvent.objects.filter(event_uuid=request["request_uuid"]).exists())

    def test_two_never_opens(self):
        """Two seated people cannot open under a local two, before adoption or under inherited one or three."""
        lo, founder, board, request = self.board(2)
        self.refused(board, request)
        root = root_genesis.execute(root_genesis_support.command())
        self.inherit(root, 1, "POLICY")
        self.refused(board, request)
        self.inherit(root, 3)
        self.refused(board, request)
        cq_authority_support.seat_trustee(lo, founder, board, 2)
        self.refused(board, request)

    def opens_at(self, minimum):
        root = root_genesis.execute(root_genesis_support.command())
        self.inherit(root, 3, maximum=3)
        lo, founder, board, request = self.board(minimum)
        expected = makeup(lo)
        self.assertEqual(set(expected), {"minimum", "maximum", "minimum_sources", "maximum_sources", "problem"})
        self.assertEqual((expected["minimum"], expected["maximum"], expected["maximum_sources"],
                          expected["problem"]), (minimum, None, [], None))
        source, = expected["minimum_sources"]
        self.assertEqual(law.query_one(
            "SELECT scope_key FROM public.core_organismlawbinding WHERE binding_uuid=%s AND version_id=%s",
            [source["binding"], source["version"]]), "LO:" + str(lo.organism_id))
        # The founder occupies seat zero and board() has already filled seat one.
        for number in range(2, minimum - 1):
            cq_authority_support.seat_trustee(lo, founder, board, number)
        with self.assertRaisesMessage(circles.CircleAccessRefused, "eligible trustees in distinct constitutional seats"):
            circles.activate(**request)
        cq_authority_support.seat_trustee(lo, founder, board, minimum - 1)
        self.assertEqual(circles.activate(**request), request["request_uuid"])
        board.refresh_from_db()
        self.assertEqual(board.state, "ACTIVE")
        self.assertIn(f"|min:{source['binding']}@{source['version']}|proof:", board.head_event.evidence_reference)

    def test_three_opens_at_three(self):
        """An inherited three and local three require three distinct trustees and cite only local evidence."""
        self.opens_at(3)

    def test_five_opens_at_five(self):
        """A local Article of five survives an inherited three and opens at five, never at four."""
        self.opens_at(5)

    def test_inherited_rank_and_cuts(self):
        """A higher floor binds across local ranks while malformed or conflicting controlling values refuse."""
        root = root_genesis.execute(root_genesis_support.command())
        self.inherit(root, 4, "POLICY")

        def adopt_local(lo, founder):
            self.assertEqual(makeup(lo)["problem"], "CIRCLE_G4_MAKEUP_MISSING")
            law.adopt_board_makeup(lo, founder, 3)

        lo, _ = law.ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=None,
                                   before_birthing=adopt_local)
        early = support.database_now()
        self.assertEqual(makeup(lo, early)["problem"], BELOW)
        self.inherit(root, "3", "BYLAW")
        self.assertEqual(makeup(lo)["problem"], "CIRCLE_G4_MAKEUP_INVALID")
        self.inherit(root, 3)
        later = support.database_now()
        self.assertIsNone(makeup(lo, later)["problem"])
        self.assertEqual(makeup(lo, early, later)["problem"], BELOW)
        self.assertEqual(makeup(lo, later, early)["problem"], BELOW)
        self.inherit(root, 5)
        self.assertEqual(makeup(lo)["problem"], "CIRCLE_G4_MAKEUP_INVALID")

    def test_restoration_reports_the_floor(self):
        """A restoration grant cannot bypass a later platform floor or expose an unmapped refusal."""
        self.topic_category_ids = {}
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=None)
        voters_board = discussion._board_id(lo.organism_id, None)
        document, version = committee_support.first_version(founder, {
            "board_makeup": {"minimum": 3}, "board_restoration": {"Restore": {"body": str(voters_board)}},
            "committees": {"chair_board_member": False},
        })
        proposal = law.adoption(lo, document, "ARTICLE")
        self.assertEqual(law_acts.OrganismLawService().adopt_law(law.command(founder, proposal)).status, "ADOPT")
        _, scope, local, people = mandates.ElectionMandateTests.activate_board(self, lo, founder)
        board = models.Circle.objects.get(circle_uuid=local["circle_uuid"])
        down = cq.stand_down_attachment(organism_uuid=lo.organism_id, circle_uuid=board.circle_uuid,
                                       lifecycle_uuid=board.head_event.event_uuid, board_uuid=voters_board)
        result = committee_support.decide_instrument(self, scope, down, people)["result"]
        restore = cq.restoration_attachment(
            organism_uuid=lo.organism_id, circle_uuid=board.circle_uuid, stand_down_uuid=result,
            board_uuid=voters_board, citation={"binding": str(proposal.proposal), "version": version.pk,
                                              "provision": "Restore"})
        grant = committee_support.decide_instrument(self, scope, restore, people)["result"]
        self.inherit(root_genesis.execute(root_genesis_support.command()), 4)
        self.refused(board, dict(scope, circle_uuid=board.circle_uuid, request_uuid=uuid4(),
                                 restoration_result_uuid=grant))
