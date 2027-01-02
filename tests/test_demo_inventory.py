"""Cross-organisation reads and a forward-only trial of the actual name triggers."""
from unittest.mock import patch
from uuid import uuid4
from importlib import import_module

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import connection, transaction, IntegrityError
from django.test import TransactionTestCase, RequestFactory, override_settings

from core import demonstration, waiting_email_sending as mail
from src.intevia.services import education_session_commands as lessons, library_policy as policy
from tests.demo_board_fixture import founding, join, fx


class Inventory(TransactionTestCase):
    def test_legacy_names(self):
        # Temporary names shadow the two target tables on this connection only.
        # Reuse the INSERT/UPDATE trigger statements from 0730 against pre-existing rows.
        sql = import_module("core.migrations.0730_demonstration").SQL
        with transaction.atomic(), connection.cursor() as cur:
            for table in ("core_lofoundingcontentversion","core_circlebirthdescription"):
                cur.execute(f"CREATE TEMP TABLE {table}(living_organism_id bigint, name text, short_label text) ON COMMIT DROP")
                cur.execute(f"INSERT INTO {table} VALUES (-1,'Old [DEMO] Club','Old [DEMO]')")
                pos = sql.index("CREATE TRIGGER aa_demo_names BEFORE INSERT OR UPDATE ON "+table)
                cur.execute(sql[pos:sql.index(";",pos)+1])
                cur.execute(f"SELECT name,short_label FROM {table}")
                self.assertEqual(cur.fetchall(),[("Old [DEMO] Club","Old [DEMO]")])
                with self.assertRaisesMessage(IntegrityError,"reserved name"), transaction.atomic():
                    cur.execute(f"INSERT INTO {table} VALUES (-2,'New [demo] Club','New')")
                with self.assertRaisesMessage(IntegrityError,"reserved name"), transaction.atomic():
                    cur.execute(f"UPDATE {table} SET name=name")
        print("Existing organisation and Circle names survived. Later reserved writes refused.")

    def test_subject_and_names(self):
        with founding(), patch.object(fx.law,"add_member",join):
            owner, _, people, _ = fx.board_with_clause([("majority",fx.MAJORITY)],seats=4)
        founder, peer = people[:2]
        users = admin.site._registry[get_user_model()].get_queryset(RequestFactory().get("/"))
        self.assertFalse(users.filter(pk=peer.credential_id).exists())
        self.assertTrue(users.filter(pk=founder.credential_id).exists())
        with self.assertRaises(policy.PolicyRefused):
            policy._authors([peer.identity_id])
        with self.assertRaises(lessons.CourseRefused):
            lessons._credits(None,[peer.identity_id],[])
        self.assertEqual(policy._authors([founder.identity_id]),[founder.pk])
        self.assertEqual(lessons._credits(None,[founder.identity_id],[])[0],(founder.pk,))
        real, demo = uuid4(), uuid4()
        items = [dict(ballot=real,organism_uuid=uuid4(),organisation="Old [DEMO]"),
                 dict(ballot=demo,organism_uuid=owner.organism_id,organisation="Short label")]
        with patch.object(mail.home_discussions,"cards",return_value={"waiting":[{"items":items}]}):
            votes, _ = mail.what_waits(founder)
        self.assertEqual(votes,{mail._mark("vote",real)})
        print("Account list and both author lists exclude subjects. Email used the room mark, independent of label.")

    def test_measures(self):
        from src.intevia.services import root_circles, root_genesis, timed_events_measures
        from tests import root_genesis_support as roots
        from core import models
        from tests.test_demo_parallel import start, founder_with_terms
        root = root_genesis.execute(roots.command())
        steward = models.RootGenesis.objects.get(organism_uuid=root.organism_id).founder
        roots.prepare_root_beta(root, steward)
        root_circles.birth_inventory(credential=steward.credential, organism_uuid=root.organism_id,
                                     request_uuid=uuid4())
        owner = start(*founder_with_terms())
        def totals():
            data = timed_events_measures.read(credential=steward.credential)
            data.pop("sampled_at")
            return data
        baseline = totals()
        with connection.cursor() as cur:
            cur.execute("""INSERT INTO core_tepace(organism_id,consumer,probes,last_failure_class,last_failure_code)
                           VALUES(%s,'ELECT',42,'ERROR','test')""",[owner.pk])
            cur.execute("INSERT INTO core_temeter(organism_id,errors) VALUES(%s,41)",[owner.pk])
            self.assertEqual(totals(),baseline)
            cur.execute("UPDATE demo_room SET closed=public.intevia_clock_statement() WHERE org=%s",[owner.pk])
            self.assertEqual(totals(),baseline)
        print("Open and closed practice probes, failures and skips left Technology totals unchanged.")

    def test_office_scope(self):
        from core.accounts.second_step import service
        from core.demo_pages import close_room
        from src.intevia.services.clock import database_now
        with founding(), patch.object(fx.law, "add_member", join):
            owner, _, people, _ = fx.board_with_clause([("majority", fx.MAJORITY)], seats=4)
        founder = people[0]
        self.assertFalse(fx.law.models.OrganismMembership.objects.filter(identity=founder).exclude(living_organism=owner).exists())
        before = service.required(founder, database_now())
        close_room(owner.organism_id, owner, founder)
        after = service.required(founder, database_now())
        print("Second step required solely from practice before and after closing", before, after)
        self.assertEqual((before, after), (False, False))


    @override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_constitution_credit_waits_for_approval(self):
        """A real upload and the founder's later approval have different UTC days."""
        from datetime import timedelta
        from core import demo_steps, models
        from intevia.test_postgresql_backend.clock import advance
        from tests.test_constitution_import import ConstitutionImportTests as imports
        from tests.test_constitution_reader import ELM_ROAD

        # Use the same actual upload/check/approve pages as ordinary founding.
        self.address = imports.address.__get__(self)
        self.shown = imports.shown.__get__(self)
        with founding():
            imports.setUp(self)
        self.assertRedirects(imports.send(self, ELM_ROAD), self.list, fetch_redirect_response=False)
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        self.assertIsNone(demo_steps.steps_for(self.person)["constitution_imported"])
        imports.check_all(self)
        self.assertIsNone(demo_steps.steps_for(self.person)["constitution_imported"])
        from core.session import SESSION_SECOND_STEP_KEY
        from tests.second_step_support import pass_session
        from tests.test_uc1_office_page import signed_in
        tag = self.client.session[SESSION_SECOND_STEP_KEY]
        advance(timedelta(days=1))
        # A day's move expires the original browser session; sign in again
        # with the same test-only second-step fixture, not a fabricated approval.
        self.client = signed_in(self.person)
        pass_session(self.client, tag)
        self.assertEqual(self.client.get(self.address("founding-constitution-approve")).status_code, 200)
        self.assertEqual(imports.approve(self).status_code, 302)
        copy.refresh_from_db()
        self.assertGreater(copy.approved_at.date(), copy.read_at.date())
        self.assertEqual(demo_steps.steps_for(self.person)["constitution_imported"], copy.approved_at.date())
        from src.intevia.services.public_courses import demonstration_steps_pending_join
        self.assertEqual(demonstration_steps_pending_join(self.person)["constitution_imported"], copy.approved_at.date())
        print("Read and checked without credit; the later actual approval day gives credit.")
