from uuid import uuid4

from django.db import connection, transaction, IntegrityError
from django.test import TransactionTestCase
from tests import test_election_rule_0184 as native


class OrdinaryTests(TransactionTestCase):
    topic = native.ElectionRule0184Tests.topic
    organisation = native.ElectionRule0184Tests.organisation
    nominated = native.ElectionRule0184Tests.nominated

    def test_refusal(self):
        lo, scope, people, role, citation = self.organisation({"notice_days": 14})
        election, _ = self.nominated(lo, scope, people, role, citation)
        with self.assertRaises(IntegrityError) as error, transaction.atomic(), connection.cursor() as cur:
            cur.execute("""INSERT INTO demo_wait(k,org,principal,thread,head,board,called,nominations)
                SELECT %s,organism_id,%s,thread_uuid,act_uuid,board_uuid,intevia_clock_statement(),deadline
                FROM cq_phases WHERE thread_uuid=%s""", [uuid4(), people[0].pk, election["thread_uuid"]])
        self.assertIn("only the demonstration founder", str(error.exception))
        print("PostgreSQL refused a waiver on the ordinary election.")
