"""An election's own quorum stands alone, and a share copied wrongly can be put right (direction 213, box 2, migration 0241)."""
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from core import models, voting_rules
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_commands, cq, cq_reads, discussion
from tests import cq_authority_support as boards
from tests import cq_settings_support as motions
from tests import election_support as elections
from tests import test_board_corrects_copied_number as copied
from tests import test_cq_clarity as clarity
from tests import test_service_review_vote as sent_review
from tests.test_uc1_office_page import signed_in


class AnElectionsOwnQuorumTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def ballot_for(self, own):
        """A Board of four whose quorum is two trustees or nine tenths of them, whichever is greater: all four. An
        office's rule gives its own quorum. Returns the people, the election and the quorum its ballot opened with."""
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE", "counting": own}}
        lo, founder, scope, circle, citation = elections.owner(seats=4, elected=(), rules=rules, voting=False)
        office = elections.define_office(lo, founder, "CHAIR", "GOVERNANCE", "Chair", citation, board_members=True)
        cited = {"binding": str(citation["binding_uuid"]), "version": citation["version_id"], "provision": "Chair",
                 "body": str(circle.circle_uuid), "decision": "ALL_DECISIONS", "stage": "VOTE", "denominator": "the trustees"}
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={
            "enabled": True, "clarity_stage": False, "provisions": [
                cited | {"setting": "CQPT", "value": {"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True}},
                cited | {"setting": "CQPT_SHARE", "value": {"quorum_share_numerator": 9, "quorum_share_denominator": 10,
                                                            "quorum_share_rounding": "UP"}}]})
        people = [founder] + [boards.seat_trustee(lo, founder, circle, number) for number in (1, 2, 3)]
        circle_commands.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(lo, circle, founder, people[1])
        assignment = elections.office_proposal(lo, founder, people[2], office, self_proposed=True)
        election = elections.call(self, scope | {"circle_uuid": circle.circle_uuid, "credential": people[1].credential},
                                  citation, provision="Chair", place="CHAIR")
        elections.nominate(election, people[2], assignment=assignment.assignment_uuid)
        ballot = elections.end_preparation_by_rule(election)
        row, = discussion._rows("SELECT facts->'rules' AS rules FROM public.core_cqact WHERE act_uuid=%s", [ballot])
        return people, election, ballot, {key: value for key, value in row["rules"].items()
                                          if (key.startswith("quorum") or key == "waive_minimum") and value is not None}

    def test_three_trustees_elect_where_the_offices_own_rule_asks_for_three(self):
        """The Chair's rule says three trustees, so three are enough, though the Board's other votes need all four."""
        own = {"quorum_form": "ABSOLUTE", "quorum_value": 3}
        people, election, ballot, held = self.ballot_for(own)
        for person in people[:3]:
            elections.cast(election, ballot, person)
        clock.advance_to(cq_reads.vote_status(**election)["deadline"] + timedelta(seconds=1))
        cq.catch_up(credential=people[0].credential)
        count = cq_reads.vote_status(**election)["result"]["count"]
        self.assertEqual((count["required"], count["participated"], count["kind"]), (3, 3, "QUALIFIED"))
        self.assertEqual(held, own, "Nothing of the Board's quorum is kept with this ballot.")

    def test_an_office_whose_rule_says_more_than_half_comes_to_its_vote(self):
        """The Board's quorum is a number. An office's rule says more than half. Its vote opens, by its own rule. A rule
        that gives no quorum still follows the Board's whole quorum, its share with it."""
        self.assertEqual(self.ballot_for({"quorum_form": "MAJORITY"})[3], {"quorum_form": "MAJORITY"})
        self.assertEqual(self.ballot_for({"abstention": True})[3], {
            "quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True, "quorum_share_numerator": 9,
            "quorum_share_denominator": 10, "quorum_share_rounding": "UP"})


THIRD = "The quorum is two trustees or one third of the trustees, rounded up, whichever is greater."
HALF = "The quorum is two trustees or one half of the trustees, rounded up, whichever is greater."


class CopiedShare(copied.CopiedAsThree):
    """The copy gives a number or a share, whichever is greater, and voting is on by that rule."""

    def setUp(self):
        for name, words in (("COPIED", THIRD), ("RIGHT", self.right)):
            changed = mock.patch.object(copied, name, words)
            changed.start()
            self.addCleanup(changed.stop)
        super().setUp()

    def shares(self):
        return sorted((law["setting"], law["value"].get("quorum_value"), law["value"].get("quorum_share_numerator"),
                       law["value"].get("quorum_share_denominator")) for law in cq.settings(**self.scope)["settings"]["provisions"])

    def configure(self, scope, changes):
        said = voting_rules.say

        def the_whole_rule(lo, person, body, line, rule, clause=None):
            rule = voting_rules.suggested(lo)[("BOARD", "take_part")]["read"] or voting_rules.suggested(lo)[(
                "BOARD", "take_part")]["rule"] if (body, line) == ("BOARD", "take_part") else rule
            return said(lo, person, body, line, rule, clause)
        with mock.patch.object(voting_rules, "say", the_whole_rule):
            return super().configure(scope, changes)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ACopiedShareTests(CopiedShare, TransactionTestCase):
    right = HALF

    def test_a_third_copied_for_a_half_is_put_right_by_the_reviews_own_vote(self):
        """The copy says one third; the document says one half. The Board is told what the vote changes, carries the
        review, and main then holds one half. The number beside it, two, stays."""
        self.assertEqual(self.shares(), [("CQPT", 2, None, None), ("CQPT_SHARE", None, 1, 3)])
        self.check_every_article()
        page = signed_in(self.chair).get(self.own)
        self.assertContains(page, "the share in the Board&#x27;s quorum is counted as")
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        journey = self.place | {"thread_uuid": sent_review.review._thread(self.project, 1)}
        ballot = motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"], self.people)
        motions.settle(journey, ballot, self.people)
        self.assertEqual(self.shares(), [("CQPT", 2, None, None), ("CQPT_SHARE", None, 1, 2)])
        self.assertEqual(voting_rules.checked(self.lo)[("BOARD", "take_part")].rule["quorum_share_denominator"], 2)
        self.assertEqual(voting_rules.changes(self.founder.credential, self.lo, self.board.circle_uuid,
                                              cq.settings(**self.scope)["settings"]), {}, "Main holds what the Board's vote said.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class ACopiedRoundingTests(CopiedShare, TransactionTestCase):
    right = THIRD.replace("rounded up", "rounded down")

    def test_a_rounding_copied_wrongly_is_said_and_is_not_changed_by_the_vote(self):
        """Only the rounding was copied wrongly. The Board is told this vote cannot change it, and main keeps the share."""
        self.check_every_article()
        self.assertContains(signed_in(self.chair).get(self.own), "copied wrongly in how its share is rounded")
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        self.assertFalse(models.ReviewRuleVote.objects.exists())
