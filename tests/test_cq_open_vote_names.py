"""An open named vote shows each person's name as it is now, never a stored copy."""

from django.db import connection
from django.test import TransactionTestCase

from src.intevia.services import cq_reads, person_names
from tests.test_uc2_ballot_reads import open_board_vote


class OpenVoteNameTests(TransactionTestCase):
    def test_a_cut_name_reads_former_member_while_the_vote_is_open(self):
        """Once a trustee's name row is cut, the open vote's participation shows "Former member" for that person."""
        case = open_board_vote()
        before = cq_reads.vote_status(**case.scope)
        self.assertEqual(before["reporting_rule"]["value"], "NAMED")
        cut = case.people[-1]
        self.assertIn(cut.display_name, [entry["name"] for entry in before["participation"]])
        # Owner power, named (item 121): no service cuts a name yet, so the row is removed directly,
        # as the closed-vote witness does.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [cut.pk])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)",
                           [cut.pk])
            self.assertTrue(cursor.fetchone()[0])
        after = {str(entry["identity"]): entry["name"] for entry in cq_reads.vote_status(**case.scope)["participation"]}
        self.assertEqual(after[str(cut.identity_id)], person_names.FORMER_MEMBER)
        self.assertNotIn(cut.display_name, after.values())
        self.assertEqual(len(after), len(before["participation"]))
