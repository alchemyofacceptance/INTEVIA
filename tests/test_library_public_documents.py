"""Public Library boundary witnesses (database witnesses use the normal test seat)."""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from core import models
from src.intevia.services import library_public as public


class SwitchTests(SimpleTestCase):
    def test_switch_is_off_without_an_event(self):
        with patch.object(public, "scalar", return_value="CLOSED") as scalar:
            self.assertFalse(public.enabled())
            scalar.assert_called_once_with("SELECT public.library_public_position()")

    def test_only_founder_with_current_second_step_can_open_switch(self):
        home = SimpleNamespace(platform_root=True)
        actor = SimpleNamespace(pk=1, credential_id=2, access_state=models.Identity.AccessState.ACTIVE)
        request = SimpleNamespace(user=SimpleNamespace(pk=2, is_authenticated=True),
                                  intevia_identity=actor, session={public.SESSION_SECOND_STEP_KEY: "tag"})
        with patch.object(models.SecondStep.objects, "filter") as steps, patch.object(public, "database_now"),                 patch.object(public, "founder", return_value=False) as founder:
            steps.return_value.values_list.return_value.first.return_value = "tag"
            with self.assertRaises(public.Refused):
                public.switch_actor(request, home)
            founder.return_value = True
            self.assertIs(public.switch_actor(request, home), actor)
            request.session.clear()
            with self.assertRaises(public.Refused):
                public.switch_actor(request, home)

    def test_three_positions_separate_intake_and_display(self):
        for position, intake, display in (("CLOSED", False, False), ("OPEN", True, True), ("PAUSED", False, True)):
            with self.subTest(position=position), patch.object(public, "scalar", return_value=position):
                self.assertEqual(public.position(), position)
                self.assertEqual(public.accepting(), intake)
                self.assertEqual(public.enabled(), display)

    def test_slowdown_only_promises_what_is_true(self):
        from django.template.loader import render_to_string
        first = "INTEVIA is taking no new requests at the moment."
        second = "We have more to read than we can read with care."
        pending_words = "This is a temporary slowdown, and what you have already sent will be answered."
        public_words = "Your public documents stay public."
        for pending in (False, True):
            for visible in (False, True):
                with self.subTest(pending=pending, visible=visible):
                    html = render_to_string("core/components/library_public_slowdown.html",
                        {"slowdown": {"pending": pending, "public": visible}})
                    self.assertIn(first, html)
                    self.assertIn(second, html)
                    self.assertEqual(pending_words in html, pending)
                    self.assertEqual(public_words in html, visible)

    def test_switch_page_explains_all_positions_and_has_no_preselection(self):
        from django.template import engines
        from pathlib import Path
        import re
        body = Path("core/templates/core/library_public_switch.html").read_text(encoding="utf-8").split("{% block content %}")[1].split("{% endblock %}")[0]
        body = re.sub(r"{% url .*? %}|{% record_breadcrumb .*? %}|{% csrf_token %}", "", body)
        tpl = engines["django"].from_string("{% load tz %}" + body)
        for position in ("CLOSED", "OPEN", "PAUSED"):
            html = tpl.render({"position": position})
            self.assertIn("No new requests for now", html)
            self.assertIn("Librarians can answer requests already sent", html)
            self.assertNotIn(" checked", html)
            self.assertEqual(html.count('type="radio"'), 2)


class ReviewTests(SimpleTestCase):
    def test_librarian_author_publisher_requester_and_closed_refused(self):
        from core import library_public_service as review
        home = models.LivingOrganism(platform_root=False)
        document = models.LibraryDocument(organisation=home)
        record = models.LibraryPublicRequest(document=document, requester_id=1, version_id=2)
        activity = SimpleNamespace(project=SimpleNamespace(circle_id=4, circle=SimpleNamespace(pk=4)))
        with patch.object(public, "library_circle", return_value=activity.project.circle), \
             patch.object(review.flow, "has_place", return_value=True) as place, \
             patch.object(review, "database_now"), patch.object(public, "position", return_value=public.PAUSED) as mode, \
             patch.object(public, "published", return_value={"author_id": 2, "publisher_id": 3}):
            for identity in (1, 2, 3):
                self.assertFalse(review.allowed(activity, SimpleNamespace(pk=identity), record))
            self.assertTrue(review.allowed(activity, SimpleNamespace(pk=5), record))
            mode.return_value = public.CLOSED
            self.assertFalse(review.allowed(activity, SimpleNamespace(pk=5), record))
            mode.return_value = public.OPEN
            place.return_value = False
            self.assertFalse(review.allowed(activity, SimpleNamespace(pk=5), record))

    def test_review_decisions_not_preselected(self):
        from django.template.loader import get_template
        from pathlib import Path
        source = Path(get_template("core/library_public_review.html").origin.name).read_text(encoding="utf-8")
        self.assertIn('value="sign_off"', source)
        self.assertIn('value="send_back"', source)
        self.assertNotIn(" checked", source)


class VisitorTests(SimpleTestCase):
    def test_root_approval_must_have_happened_by_the_read(self):
        home = SimpleNamespace(platform_root=True)
        release = SimpleNamespace(document=SimpleNamespace(organisation=home), document_id=12, ended_at=None,
                                  version_id=7, digest="fake", approved_at=2)
        with patch.object(public, "privacy_held", return_value=False), \
             patch.object(public, "scalar", return_value=False) as listing, \
             patch.object(public, "published", return_value={"digest": "fake"}):
            self.assertFalse(public.release_visible(release, 1, public.CLOSED))
            self.assertTrue(public.release_visible(release, 2, public.CLOSED))
            listing.return_value = True
            self.assertFalse(public.release_visible(release, 2, public.CLOSED))
            listing.return_value = False
            self.assertTrue(public.release_visible(release, 2, public.CLOSED))

    def test_closed_blocks_ordinary_release_and_pause_preserves_it(self):
        from datetime import datetime, timezone
        home = SimpleNamespace(platform_root=False)
        record = SimpleNamespace(document=SimpleNamespace(organisation=home), document_id=12, ended_at=None,
            version_id=7, digest="fake", approved_at=datetime(2026, 12, 31, 12, tzinfo=timezone.utc))
        with patch.object(public, "privacy_held", return_value=False) as hold, \
             patch.object(public, "scalar", return_value=False), \
             patch.object(public, "eligible_document", return_value=True), \
             patch.object(public, "continuously_entitled", return_value=True), \
             patch.object(public, "published", return_value={"digest": "fake"}):
            self.assertFalse(public.release_visible(record, record.approved_at, public.CLOSED))
            self.assertTrue(public.release_visible(record, record.approved_at, public.OPEN))
            self.assertTrue(public.release_visible(record, record.approved_at, public.PAUSED))
            hold.return_value = True
            for mode in (public.CLOSED, public.OPEN, public.PAUSED):
                self.assertFalse(public.release_visible(record, record.approved_at, mode))

    def test_subscription_gap_removes_display_even_if_renewed(self):
        home = SimpleNamespace(platform_root=False)
        record = SimpleNamespace(document=SimpleNamespace(organisation=home), document_id=12, ended_at=None,
                                 version_id=7, approved_at=1, digest="fake")
        with patch.object(public, "privacy_held", return_value=False), \
             patch.object(public, "scalar", return_value=False), \
             patch.object(public, "eligible_document", return_value=True), \
             patch.object(public, "continuously_entitled", return_value=False):
            self.assertFalse(public.release_visible(record, 2, public.OPEN))
            self.assertFalse(public.release_visible(record, 2, public.PAUSED))


class RootReadTests(SimpleTestCase):
    def test_root_visitor_admission_requires_live_exact_release(self):
        from src.intevia.services import library_document_reads as reads
        self.assertIn("release.version_id=v.id", reads._PUBLICATIONS)
        self.assertIn("release.ended_at IS NULL", reads._PUBLICATIONS)
        self.assertIn("release.digest=detail.digest", reads._PUBLICATIONS)
        self.assertIn("report.held_at IS NOT NULL", reads._PUBLICATIONS)

    def test_public_review_form_never_preselects_answer(self):
        from django.template.loader import get_template
        from pathlib import Path
        template = Path(get_template("core/library_public_request.html").origin.name).read_text(encoding="utf-8")
        self.assertIn('value="make_public"', template)
        self.assertIn('value="send"', template)
        self.assertNotIn(" checked", template)


from django.test import TransactionTestCase, override_settings


@override_settings(ALLOWED_HOSTS=["testserver"])
class ClosedBoundaryTests(TransactionTestCase):
    def test_initial_closed_new_addresses_for_visitor_and_ordinary_member(self):
        """A real PostgreSQL witness for the initial position; no reverse migration."""
        from django.urls import reverse
        from tests import root_genesis_support, test_law_acts as laws
        from tests.test_uc1_office_page import signed_in
        from tests.test_library_document_reads import _publish
        from tests.test_library_document_publication import _args
        from src.intevia.services import root_genesis

        root = root_genesis.execute(root_genesis_support.command())
        home, owner = laws.ordinary_birth()
        saved = _publish(_args(home, owner))
        self.assertEqual(public.position(), public.CLOSED)
        for client in (self.client, signed_in(owner)):
            urls = (
                reverse("library_public_list"),
                reverse("library_public_document", args=[saved.document_key, saved.version_number]),
                reverse("library_public_report", args=[saved.document_key, saved.version_number]),
                reverse("library_public_request", args=[home.organism_id, saved.document_key, saved.version_number]),
                reverse("library_public_switch", args=[root.organism_id]),
                reverse("library_public_hold", args=[999999]),
            )
            for url in urls:
                self.assertEqual(client.get(url).status_code, 404, url)
            ask = reverse("library_public_request", args=[home.organism_id, saved.document_key, saved.version_number])
            self.assertEqual(client.post(ask, {"action": "send", "digest": saved.digest,
                "declare1": "yes", "declare2": "yes", "declare3": "yes"}).status_code, 404)
            switch = reverse("library_public_switch", args=[root.organism_id])
            self.assertEqual(client.post(switch, {"choice": "OPEN", "predecessor": ""}).status_code, 404)
        self.assertFalse(models.LibraryPublicRequest.objects.exists())
        self.assertFalse(models.LibraryPublicSwitch.objects.exists())


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhoReadsWhatTests(TransactionTestCase):
    def setUp(self):
        from uuid import uuid4
        from src.intevia.services import root_genesis
        from src.intevia.services.root_circles import birth_inventory
        from tests import root_genesis_support, test_law_acts as laws
        from tests.test_uc1_office_page import signed_in

        self.root = root_genesis.execute(root_genesis_support.command())
        self.founder = self.root.founder_identity
        root_genesis_support.prepare_root_beta(self.root, self.founder)
        birth_inventory(credential=self.founder.credential, organism_uuid=self.root.organism_id, request_uuid=uuid4())
        self.home, self.owner = laws.ordinary_birth()
        self.librarian, self.writer = signed_in(self.founder), signed_in(self.owner)
        opened = patch.object(public, "position", return_value=public.OPEN)
        opened.start()
        self.addCleanup(opened.stop)

    def ask(self, saved, home, client, action="send"):
        from django.urls import reverse
        url = reverse("library_public_request", args=[home.organism_id, saved.document_key, saved.version_number])
        answer = client.post(url, {"action": action, "digest": saved.digest, "declare1": "yes", "declare2": "yes", "declare3": "yes"})
        self.assertEqual(answer.status_code, 302)
        return url

    def test_a_librarian_reads_only_while_asked_or_signed_off(self):
        from django.urls import reverse
        from tests.test_library_document_publication import _args
        from tests.test_library_document_reads import _publish

        def begin():
            saved = _publish(_args(self.home, self.owner))
            url = self.ask(saved, self.home, self.writer)
            record = models.LibraryPublicRequest.objects.get(version_id=saved.version_id)
            project = record.activity.project
            work = reverse("service_activity", args=[self.root.organism_id, project.circle.circle_uuid, project.project_uuid,
                                                     record.activity.activity_uuid])
            self.assertContains(self.librarian.get(work), saved.draft.title)
            return saved, url, record, work

        gone = "This edition is no longer available to read."
        saved, url, record, work = begin()
        self.writer.post(url, {"action": "withdraw", "record": record.pk})
        self.assertContains(self.librarian.get(work), gone)
        self.assertNotContains(self.librarian.get(work), saved.draft.title)

        saved, url, record, work = begin()
        self.librarian.post(work, {"do": "take", "independent": "yes"})
        shown = self.librarian.get(work).context["shown"]
        self.librarian.post(work, {"do": "answer", "independent": "yes", "shown": shown, "decision": "sign_off", "digest": record.digest})
        self.assertContains(self.librarian.get(work), saved.draft.title)
        address = reverse("library_document_version", args=[saved.document_key, saved.version_number])
        label = '<span class="audience-label">%s</span>'
        self.assertContains(self.writer.get(address), label % "Public", html=True)
        from django.db import DatabaseError
        with patch.object(public, "public_now", side_effect=DatabaseError()):
            uncertain = self.writer.get(address)
            self.assertEqual(uncertain.status_code, 200)
            self.assertTrue(b"Public access could not be checked" in uncertain.content)
            self.assertNotContains(uncertain, label % "Members only", html=True)
        release = models.LibraryPublicRelease.objects.get(request=record)
        self.writer.post(url, {"action": "take_back", "record": release.pk})
        self.assertContains(self.writer.get(address), label % "Members only", html=True)
        self.assertContains(self.librarian.get(work), gone)

    def test_a_signed_in_reader_of_intevias_document_keeps_the_reading_list(self):
        from uuid import uuid4
        from django.urls import reverse
        from src.intevia.services import root_publication
        from tests.test_library_document_publication import _args
        from tests.test_library_document_reads import _publish

        root_publication.declare(credential=self.founder.credential, organism_uuid=self.root.organism_id, request_uuid=uuid4(),
                                 accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
        saved = _publish(_args(self.root, self.founder))
        self.ask(saved, self.root, self.librarian, "make_public")
        page = self.writer.get(reverse("library_document", args=[saved.document_key]))
        self.assertContains(page, "Add to my Reading List")
        self.assertContains(page, "Write a Study Note")
        self.assertContains(page, "Report a concern about this document")
        self.assertNotContains(self.client.get(reverse("library_document", args=[saved.document_key])), "Reading List")

        address = reverse("library_public_document", args=[saved.document_key, saved.version_number])
        counts = models.LibraryDocumentViewCount.objects.filter(document__document_key=saved.document_key)
        before = counts.get().views
        self.assertEqual(self.client.head(address).status_code, 200)
        self.assertEqual(self.client.get(address, HTTP_SEC_PURPOSE="prefetch").status_code, 200)
        self.assertEqual(counts.get().views, before)
        visitor = self.client.get(address)
        self.assertEqual(visitor.status_code, 200)
        with self.subTest("count"):
            self.assertEqual(counts.get().views, before + 1)
        with self.subTest("details"):
            self.assertTrue(b'Show details' in visitor.content and b'Published' in visitor.content)
        # A Coordinator who is not the Founder still takes back every root edition.
        with patch.object(public, "coordinator", return_value=True), patch.object(public, "founder", return_value=False):
            request_page = self.librarian.get(reverse("library_public_request", args=[
                self.root.organism_id, saved.document_key, saved.version_number]))
            self.assertEqual(request_page.status_code, 200)
            self.assertTrue(b'All public versions' in request_page.content)
