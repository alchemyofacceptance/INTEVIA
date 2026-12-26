"""Row C1-804. A computer's clock can step back between two readings. An act of the database is still recorded."""

from contextlib import contextmanager
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands
from tests import s015_0021_support as support
from tests.test_circle_vacancy_episode import form_with_members
from tests.test_law_acts import ordinary_birth
from tests.test_uc4_organisation_assistance import choose

INSTANT = "public.intevia_clock_instant()"
REFUSED = "coordinates must satisfy state_at <= known_at <= now"


STEPS_BACK = """AS $clock$
DECLARE kept text[] := string_to_array(nullif(current_setting('one_act.kept', true), ''), '|'); reading timestamptz;
BEGIN
  IF kept[1] = public.intevia_clock_statement()::text THEN reading := kept[2]::timestamptz - interval '1 microsecond';
  ELSE reading := public.a_true_reading(); END IF;
  PERFORM set_config('one_act.kept', public.intevia_clock_statement()::text || '|' || reading::text, false);
  RETURN reading;
END $clock$"""


@contextmanager
def a_clock_that_steps_back():
    """Within one statement, every reading of the clock is a microsecond earlier than the last. It is put back exactly afterwards."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [INSTANT])
        true_clock, = cursor.fetchone()
        cursor.execute(true_clock.replace(INSTANT, "public.a_true_reading()"))
        cursor.execute(true_clock[:true_clock.index("AS $")].replace("LANGUAGE sql", "LANGUAGE plpgsql") + STEPS_BACK)
        try:
            yield
        finally:
            cursor.execute(true_clock)
            cursor.execute("DROP FUNCTION public.a_true_reading()")
            cursor.execute("SELECT set_config('one_act.kept', '', false)")


SHIFT = "public.intevia_test_clock_shift()"
BACK = f"{SHIFT} - CASE WHEN current_query() ILIKE 'commit%' THEN interval '10 seconds' ELSE interval '0' END"


@contextmanager
def a_clock_that_is_back_at_commit():
    """While a transaction is committed, the whole clock reads ten seconds earlier than it did. It is put back exactly afterwards."""
    with connection.cursor() as cursor:
        true_clocks = []
        for name in (INSTANT, "public.intevia_clock_statement()"):
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [name])
            true_clocks.append(cursor.fetchone()[0])
        for clock in true_clocks:
            assert clock.count(SHIFT) == 1, "The test clock has changed."
            cursor.execute(clock.replace(SHIFT, BACK))
        try:
            yield
        finally:
            for clock in true_clocks:
                cursor.execute(clock)


def refresh(cursor, owner):
    cursor.execute("SELECT public.s015_refresh_governed_cache('core_livingorganism',%s,%s,NULL)",
                   [owner.pk, owner.current_state_effective_at])


def folded(token, anchor):
    """The record's cache is the fold of its whole chain, at coordinates that take in every event."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.s015_requalify_governed_cache(%s,%s)", [token, anchor.pk])
        return cursor.fetchone()[0]


class OneActOneClockReadingTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_the_clock_steps_back_between_the_reads_and_the_act_is_recorded(self):
        """C1-804. With each reading in an act earlier than the last, an organisation's act is recorded and its cache takes in every event."""
        owner, founder = ordinary_birth()
        before = models.LivingOrganismEvent.objects.filter(living_organism=owner).count()
        with a_clock_that_steps_back():
            choose(owner, founder, False)
        owner.refresh_from_db()
        last = models.LivingOrganismEvent.objects.filter(living_organism=owner).order_by("sequence").last()
        self.assertEqual(last.sequence, before + 1)
        self.assertLessEqual(last.recorded_at, owner.state_known_at, "The cache must know the event just recorded.")
        self.assertTrue(folded("core_livingorganism", owner))

    def test_the_last_person_leaves_a_circle_and_it_closes_though_the_clock_steps_back(self):
        """C1-804. The Circle's own rules go by one reading too: when its last person leaves, the Circle is closed and not left open."""
        fixture, circle = form_with_members()
        place = models.CircleParticipation.objects.get(circle=circle, membership=fixture.fx.founder_member)
        with a_clock_that_steps_back():
            circle_commands.leave(
                credential=place.membership.identity.credential, organism_uuid=fixture.lo.organism_id,
                circle_uuid=circle.circle_uuid, participation_uuid=place.participation_uuid,
                request_uuid=uuid4(), confirmed=True)
        circle.refresh_from_db()
        self.assertEqual(circle.state, "CLOSED")
        self.assertTrue(folded("core_circle", circle))

    def test_the_clock_stays_back_through_commit_and_the_act_is_recorded(self):
        """Direction 226, finding 2. The clock falls ten seconds after an act and is still behind when the act is committed. The act stands, and so does a cache asked for in a statement of its own."""
        owner, founder = ordinary_birth()
        before = models.LivingOrganismEvent.objects.filter(living_organism=owner).count()
        with a_clock_that_is_back_at_commit():
            choose(owner, founder, False)
        self.assertEqual(models.LivingOrganismEvent.objects.filter(living_organism=owner).count(), before + 1)
        self.assertTrue(folded("core_livingorganism", owner))
        owner.refresh_from_db()
        with a_clock_that_is_back_at_commit(), transaction.atomic(), connection.cursor() as cursor:
            refresh(cursor, owner)
        self.assertTrue(folded("core_livingorganism", owner))

    def test_a_cache_known_in_the_future_is_refused_at_commit(self):
        """Direction 226, finding 2. The check at commit is as strict as before: a cache whose known_at has not come is refused there, though it holds every event."""
        owner, _ = ordinary_birth()
        with self.assertRaisesMessage(DatabaseError, "cache does not equal the fold at its stored coordinates"):
            with transaction.atomic(), connection.cursor() as cursor:
                # An ordinary refresh puts the check at commit in the queue. The future is then written past the guard
                # on writing, which refuses it first, so that the check at commit is asked alone.
                refresh(cursor, owner)
                cursor.execute("SET LOCAL session_replication_role = replica")
                cursor.execute("UPDATE public.core_livingorganism SET state_known_at = "
                               "public.intevia_clock_statement() + interval '2 seconds' WHERE id = %s", [owner.pk])
                cursor.execute("SET LOCAL session_replication_role = origin")
                self.assertFalse(folded("core_livingorganism", owner))
        self.assertTrue(folded("core_livingorganism", owner))

    def test_a_moment_that_has_not_come_is_still_refused(self):
        """C1-804. The guard is as strict as before: a known_at in the future is refused, and so is a state after what is known, given or not."""
        owner, _ = ordinary_birth()
        now = support.database_now()
        with connection.cursor() as cursor:
            for case, state_at, known_at in (
                ("known in the future", now, "now + interval '1 minute'"),
                ("known one second ahead", now, "now + interval '1 second'"),
                ("state after what is known", None, "now"),
                ("state in the future, known not given", None, "NULL"),
            ):
                moment = known_at.replace("now", "public.intevia_clock_statement()", 1)
                state = "%s" if state_at else "public.intevia_clock_statement() + interval '1 second'"
                with self.subTest(case=case), self.assertRaisesMessage(DatabaseError, REFUSED):
                    cursor.execute(f"SELECT public.s015_refresh_governed_cache('core_livingorganism',%s,{state},{moment})",
                                   [owner.pk, *([state_at] if state_at else [])])
        self.assertTrue(folded("core_livingorganism", owner))
