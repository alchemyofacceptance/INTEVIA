from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from tests import test_discussion_editor as editor
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class DiscussionSaveTests(TransactionTestCase):
    setUp = editor.DiscussionEditorRoadTests.setUp
    hidden = editor.DiscussionEditorRoadTests.hidden

    def test_signed_save_statement_bound(self):
        """A signed reply uses the same bounded number of database statements at five and fifty posts."""
        fixtures = editor.post_fixtures.DiscussionPostTests()
        topic = fixtures.start(self.args)
        args = (*self.org_circle, topic["thread"])
        url = reverse("discussion_reply", args=args)
        page = reverse("discussion_topic", args=args)
        counts = []
        for size in (5, 50):
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM public.core_discpost WHERE thread_uuid=%s", [topic["thread"]])
                current, = cursor.fetchone()
            for _ in range(current, size):
                fixtures.reply(self.args, topic)
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM public.core_discpost WHERE thread_uuid=%s", [topic["thread"]])
                self.assertEqual(cursor.fetchone(), (size,))
            fields = self.hidden(self.client.get(page), url)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.post(url, fields | {"markdown": "An answer", "quote": ""})
            self.assertEqual(response.status_code, 303)
            self.assertEqual(sum("discp_execute(" in row["sql"] for row in queries), 1)
            counts.append(len(queries))
        self.assertLessEqual(max(counts), 75)
        self.assertEqual(counts[0], counts[1])

    def test_exact_event_bytes(self):
        """The complete organisation envelope equals the original catalogue reader at each cut and time zone."""
        fixtures = editor.post_fixtures.DiscussionPostTests()
        topic = fixtures.start(self.args)
        fixtures.reply(self.args, topic)
        with transaction.atomic(), connection.cursor() as cursor:
            for zone in ("UTC", "Asia/Kathmandu", "America/New_York"):
                cursor.execute("SELECT set_config('TimeZone',%s,true)", [zone])
                cursor.execute("""
                    WITH cuts AS (
                        SELECT effective_at AS at_time, recorded_at AS known
                        FROM public.core_livingorganismevent WHERE living_organism_id=%s
                        UNION ALL SELECT '-infinity', '-infinity'
                        UNION ALL SELECT 'infinity', 'infinity'
                    )
                    SELECT public.s015_event_set_preimage('core_livingorganism',o.id,c.at_time,c.known),
                           public.s015_canonical_envelope('core_livingorganism',o.organism_id,ARRAY(
                               SELECT public.s015_canonical_event_record(
                                   'public.core_livingorganismevent'::regclass,to_jsonb(e))
                               FROM public.core_livingorganismevent e
                               WHERE e.living_organism_id=o.id AND e.effective_at<=c.at_time
                                 AND e.received_at<=c.known AND e.recorded_at<=c.known
                               ORDER BY e.effective_at,e.occurred_at,e.received_at,e.recorded_at,
                                        e.sequence,e.event_uuid))
                    FROM cuts c CROSS JOIN public.core_livingorganism o WHERE o.id=%s
                """, [self.owner.pk, self.owner.pk])
                pairs = cursor.fetchall()
                self.assertGreater(len(pairs), 2)
                self.assertTrue(all(new == original for new, original in pairs), zone)

    def test_organisation_projection(self):
        """The indexed organisation read agrees with the full reducer for independent effective and known cuts."""
        with connection.cursor() as cursor:
            cursor.execute("""
                WITH cuts AS (
                    SELECT effective_at AS t FROM public.core_livingorganismevent WHERE living_organism_id=%s
                    UNION SELECT recorded_at FROM public.core_livingorganismevent WHERE living_organism_id=%s
                    UNION SELECT '-infinity' UNION SELECT 'infinity'
                )
                SELECT public.s015_fold_effective_state('core_livingorganism',%s,a.t,b.t),
                       public.s015_reduce_projection('core_livingorganism',
                           public.s015_eligible_event_ids('core_livingorganism',%s,a.t,b.t))
                FROM cuts a CROSS JOIN cuts b
            """, [self.owner.pk] * 4)
            pairs = cursor.fetchall()
            self.assertTrue(any(old is None for _, old in pairs))
            self.assertTrue(any(old is not None for _, old in pairs))
            self.assertTrue(all(new == old for new, old in pairs))
