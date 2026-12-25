"""A quorum of a number or a share, whichever is greater: how main counts it (direction 172, box 2)."""

import json

from django.db import connection
from django.test import TransactionTestCase

USUAL = {"quorum_form": "MAJORITY", "quorum_value": None, "threshold": "MAJORITY", "numerator": None,
         "denominator": None, "threshold_base": "VOTES_CAST", "abstention": False}
# "Two trustees, or the number nearest to one third of the trustees, whichever is greater."
TWO_OR_A_THIRD = dict(USUAL, quorum_form="ABSOLUTE", quorum_value=2, waive_minimum=True, quorum_share_numerator=1,
                      quorum_share_denominator=3, quorum_share_rounding="NEAREST")


def counted(rules, trustees, in_favour):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.cq_count_decision(%s::jsonb,%s,%s,0,0)", [json.dumps(rules), trustees, in_favour])
        answer, = cursor.fetchone()
    return json.loads(answer) if isinstance(answer, str) else answer


class ANumberOrAShareWhicheverIsGreaterTests(TransactionTestCase):
    def test_with_nine_trustees_three_are_needed_and_with_four_trustees_two(self):
        """With 9 trustees one third is 3, which is greater than 2: two answering is too few, three is enough.
        With 4 trustees one third is nearest to 1, so the number, 2, is the greater."""
        self.assertEqual(counted(TWO_OR_A_THIRD, 9, 3)["required"], 3)
        self.assertEqual(counted(TWO_OR_A_THIRD, 9, 2)["kind"], "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        self.assertEqual(counted(TWO_OR_A_THIRD, 9, 3)["kind"], "QUALIFIED")
        self.assertEqual(counted(TWO_OR_A_THIRD, 4, 2)["required"], 2)
        self.assertEqual(counted(TWO_OR_A_THIRD, 4, 2)["kind"], "QUALIFIED")

    def test_the_share_is_rounded_as_the_clause_says(self):
        """One third of 10 trustees is 3 and a third: "rounded up" needs 4, "nearest" and "rounded down" need 3."""
        needed = {way: counted(dict(TWO_OR_A_THIRD, quorum_share_rounding=way), 10, 4)["required"]
                  for way in ("UP", "NEAREST", "DOWN")}
        self.assertEqual(needed, {"UP": 4, "NEAREST": 3, "DOWN": 3})

    def test_a_rule_with_no_share_is_counted_as_it_always_was(self):
        """An organisation whose quorum is more than half sees no change: of 9 trustees, 5 are needed."""
        self.assertEqual(counted(USUAL, 9, 5)["required"], 5)
