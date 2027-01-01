"""Two independent PostgreSQL connections for each overlap. No clock changes."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.db import connections, connection, IntegrityError
from django.http import Http404
from django.test import TransactionTestCase, override_settings

from core import board_confirmation, demonstration, demo_pages, models, removal, removal_press
from tests import test_demonstration as demo, test_removal_press as erase
from tests.test_founding_conceive import founder_with_terms
from tests.demo_board_fixture import founding, join, fx, patch
from src.intevia.services import cq, cq_reads, discussion


def together(left, right):
    barrier = Barrier(2, timeout=20)
    def job(fn):
        try:
            with connection.cursor() as c:
                c.execute("SET lock_timeout='15s'")
                c.execute("SELECT pg_backend_pid()")
                pid, = c.fetchone()
            barrier.wait()
            try:
                fn()
                return pid, "committed"
            except IntegrityError as e:
                return pid, e.__cause__.diag.constraint_name or e.__cause__.diag.message_primary
            except Http404:
                return pid, "already closed"
        finally:
            connections.close_all()
    with ThreadPoolExecutor(2) as ex:
        a, b = ex.submit(job, left), ex.submit(job, right)
        first, second = a.result(), b.result()
    assert first[0] != second[0]
    return first[1], second[1]


def start(person, terms):
    f = demo.fixture.law.formation
    key = uuid4().hex
    made = f.OrganismFormationService(clock=demo.fixture.law.support.database_now).found_living_organism(
        f.FoundLivingOrganismCommand(credential=person.credential, demonstration=True,
            name="Meadow Trust", purpose="Learning", request_reference="start:"+key,
            idempotency_key=key, accepted_terms_version_uuid=terms.terms_version_uuid))
    return models.LivingOrganism.objects.get(organism_id=made.living_organism_uuid)


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class Parallel(TransactionTestCase):
    sql = demo.DemoBoardTests.sql
    press = demo.DemoBoardTests.press

    def test_two_starts(self):
        person, terms = founder_with_terms()
        def make():
            start(models.Identity.objects.get(pk=person.pk), terms)
        pair = together(make, make)
        self.assertCountEqual(pair, ("committed","demo_one_open"))
        self.assertEqual(self.sql("SELECT count(*) FROM demo_room WHERE founder=%s AND closed IS NULL",[person.pk]),[(1,)])
        print("Two starts",pair)

    def test_close_and_vote(self):
        with founding(), patch.object(fx.law,"add_member",join):
            self.lo, scope, people, circle = fx.board_with_clause([("majority",fx.MAJORITY)],seats=4)
        self.owner = people[0]
        self.org = self.lo.organism_id
        scope = scope | {"circle_uuid":circle.circle_uuid}
        discussion.ensure_board(**scope,request_uuid=uuid4())
        self.board = discussion._board_id(self.org,circle.circle_uuid)
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"]=="DISCUSSION")
        self.thread = board_confirmation.open_vote(scope["credential"],self.org,(circle.circle_uuid,category))
        scope["thread_uuid"] = self.thread
        v = cq.phase(**scope)["version"]
        cq.mark_prepared(**scope,request_uuid=uuid4())
        for person in people[1:]:
            self.press(person,"CONFIRM",{"version":v},uuid4())
        args = dict(ballot=cq_reads.vote_status(**scope)["ballot"],choice="QUALIFIED")
        key = uuid4()
        self.assertEqual(removal.boards(self.owner), [])
        self.assertEqual(removal.posts(self.owner), [])
        def answer():
            from django.db import transaction
            with transaction.atomic():
                self.sql("SELECT s015_lock_organisms(ARRAY[%s]::uuid[])",[self.org])
                self.press(people[1],"ANSWER",args,key)
        pair = together(answer,lambda:demo_pages.close_room(self.org,self.lo,self.owner))
        self.assertIn(pair[0],("committed","closed demonstration"))
        self.assertEqual(pair[1],"committed")
        self.assertIsNotNone(demonstration.room(self.lo.pk)[1])
        count = int(pair[0]=="committed")
        for table, col in (("demo_press","k"),("core_cqact","act_uuid")):
            self.assertEqual(self.sql(f"SELECT count(*) FROM {table} WHERE {col}=%s",[key]),[(count,)])
        with self.assertRaises(IntegrityError):
            self.press(people[2],"ANSWER",args,uuid4())
        print("Vote and close",pair,"paired receipts",count)


class RemoveAndClose(TransactionTestCase):
    ready = erase.RemovalPressTests.ready
    granted = erase.RemovalPressTests.granted
    leave = erase.RemovalPressTests.leave
    def test_removal_and_close(self):
        person, terms = founder_with_terms()
        with patch.object(erase.states,"add_member",return_value=person):
            erase.RemovalPressTests.setUp(self)
        owner = start(self.asker, terms)
        checks = self.granted()
        pair = together(lambda:removal_press.carry_out(self.privacy,self.request,**checks),
                        lambda:demo_pages.close_room(owner.organism_id,owner,self.asker))
        self.asker.refresh_from_db()
        self.assertEqual(pair[0],"committed")
        self.assertIn(pair[1],("committed","already closed"))
        self.assertIsNotNone(demonstration.room(owner.pk)[1])
        self.assertEqual(self.asker.access_state,models.Identity.AccessState.DEACTIVATED)
        print("Removal and close",pair,"account deactivated, room closed")
