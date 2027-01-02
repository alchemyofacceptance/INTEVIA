"""Direction 501: signed exact pages and the real request address."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import resolve, reverse
from django.utils.html import escape

from core import models, privacy_office as office, privacy_office_pages as pages, support
from src.intevia.services import root_circles
from tests import root_genesis_support
from tests.test_law_acts import add_member
from tests import test_privacy_office_501 as records
from tests.test_uc1_office_page import assert_private, signed_in


def seen():
    return {"root_id": 11, "holder": 23, "head": 43, "holder_identity": 1,
            "founder_identity": 1, "nominee_identity": 2, "nominee_member": 5,
            "proposal": uuid4(), "revision": uuid4()}


class PrivacyOfficePageWordsTests(SimpleTestCase):
    def test_signature_binds_the_actor_operation_and_epoch(self):
        """No database: actual signer and transport parser; no I/O."""
        actor = SimpleNamespace(pk=1, access_epoch=7)
        original = seen()
        token = pages.envelope(actor, original, "TAKE_BACK")
        said = pages.decode(actor, token)
        self.assertEqual((said["holder"], said["head"], said["operation"], said["revision"]),
                         (23, 43, "TAKE_BACK", str(original["revision"])))
        for other, bad in [(SimpleNamespace(pk=2, access_epoch=7), token),
                           (SimpleNamespace(pk=1, access_epoch=8), token), (actor, token+"x")]:
            with self.assertRaisesMessage(support.Refused, office.CHANGED):
                pages.decode(other, bad)

    def test_real_template_says_what_each_press_does(self):
        """No database: render actual template with two fixture people and no membership navigation."""
        actor = SimpleNamespace(pk=2, access_epoch=7, display_name="Robin Meadow", colour_mode="light")
        request = RequestFactory().get(reverse("privacy_office"))
        request.resolver_match = resolve(request.path)
        request.intevia_identity = actor
        request.user = SimpleNamespace(is_authenticated=True)
        with patch("core.service_projects.names", return_value={1:"Alex Reed",2:"Robin Meadow"}),              patch("core.templatetags.f0_ui._frame_memberships", return_value=[]),              override_settings(INTEVIA_ACCOUNT_PAGES_ENABLED=False):
            markup = render_to_string("core/privacy_office.html", pages.page_context(actor, seen()), request=request)
        self.assertIn("If you accept, you take the office at once and answer its waiting requests.", markup)
        self.assertIn("If you decline, the current holder keeps the office.", markup)
        self.assertIn("Accept the appointment", markup)
        self.assertIn("Decline the appointment", markup)
        self.assertNotIn("Take back the office", markup)
        self.assertNotIn("Resign from this office", markup)


@override_settings(ALLOWED_HOSTS=["testserver"])
class PrivacyOfficePageTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        from src.intevia.services import root_genesis
        self.root = root_genesis.execute(root_genesis_support.command())
        self.founder = models.RootGenesis.objects.get(organism_uuid=self.root.organism_id).founder
        # INTEVIA's organisation is born and its Circles opened by its founder alone, before anybody joins it.
        root_genesis_support.prepare_root_beta(self.root, self.founder)
        root_circles.birth_inventory(credential=self.founder.credential, organism_uuid=self.root.organism_id, request_uuid=uuid4())
        self.nominee = add_member(self.root)
        self.member = models.OrganismMembership.objects.get(living_organism=self.root, identity=self.nominee)
    press = records.PrivacyOfficeRecordsTests.press
    holder = records.PrivacyOfficeRecordsTests.holder

    def test_signed_page_accepts_once_then_a_former_holder_loses_direct_address(self):
        """One root, one inventory, one request and a few page calls; no slow clock or sending email."""
        circle = support.root_circle(support.PRIVACY_HOME)
        self.assertIsNotNone(circle)
        asker = add_member(self.root)
        req = support.ask_removal(asker,key=uuid4())
        target = reverse("support_team_request", args=[self.root.organism_id,circle.circle_uuid,req.request_uuid])
        page = reverse("privacy_office")
        founder, nominee, outsider = signed_in(self.founder), signed_in(self.nominee), signed_in(asker)
        self.assertEqual(outsider.get(page).status_code, 404)
        self.assertEqual(founder.get(target).status_code, 200)
        self.assertEqual(nominee.get(target).status_code, 404)
        first = founder.get(page)
        assert_private(self,first)
        nominating = first.context["propose"]
        named = founder.post(page,{"press":nominating,"nominee":self.member.pk},follow=True)
        self.assertContains(named, escape(pages.DONE["PROPOSE"]))
        self.assertNotContains(founder.get(page), escape(pages.DONE["PROPOSE"]))
        waiting = nominee.get(page)
        accept = waiting.context["accept"]
        decline = waiting.context["decline"]
        self.assertEqual(outsider.post(page,{"press":accept}).status_code,409)
        self.assertRedirects(nominee.post(page,{"press":accept}),page)
        self.assertContains(nominee.post(page,{"press":accept},follow=True), escape(pages.DONE["ACCEPT"]))
        self.assertContains(nominee.post(page,{"press":decline}), escape(office.CHANGED),status_code=409)
        self.holder(self.nominee)
        self.assertEqual(founder.get(target).status_code,404)
        self.assertEqual(founder.post(target,{"act":"not-them"}).status_code,404)
        req.refresh_from_db()
        self.assertNotEqual(req.status,"CLOSED")
        queue = reverse("support_team", args=[self.root.organism_id,circle.circle_uuid])
        self.assertEqual(founder.get(queue).status_code,404)
        self.assertContains(nominee.get(queue),support.REMOVAL_ABOUT)
        self.assertEqual(nominee.get(target).status_code,200)
        self.assertEqual(outsider.get(target).status_code,404)
        own = reverse("support_request",args=[req.request_uuid])
        self.assertEqual(outsider.get(own).status_code,200)
        self.assertContains(founder.get(reverse("support_requests")),"INTEVIA Privacy Coordinator")
        resign = nominee.get(page).context["resign"]
        self.assertContains(nominee.post(page,{"press":resign},follow=True),escape(pages.DONE["RESIGN"]))
        self.assertContains(nominee.post(page,{"press":resign},follow=True),escape(pages.DONE["RESIGN"]))
        self.assertEqual(nominee.get(page).status_code,404)
        self.assertEqual(nominee.get(target).status_code,404)
        self.assertEqual(founder.get(target).status_code,200)
