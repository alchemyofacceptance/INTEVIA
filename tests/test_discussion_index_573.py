from datetime import datetime, timedelta, timezone
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.discussion_pages import _discussion_groups
from src.intevia.services import discussion, discussion_posts
from tests import discussion_support
from tests import test_board_discussion_opening as opening
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


class DiscussionGroupsTests(SimpleTestCase):
    def test_three_groups(self):
        """The thirty-day cut, newest-first order and absent groups follow visible activity."""
        now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
        def row(label, days, count=1):
            return dict(label=label, audience_at=now, latest=now-timedelta(days=days) if count else None,
                        topic_count=count)
        rows = [row("Earlier", 31), row("Boundary", 30), row("Empty", 0, 0), row("Latest", 1)]
        groups = _discussion_groups(rows)
        self.assertEqual([(g["heading"], [r["label"] for r in g["rows"]]) for g in groups],
                         [("Lately", ["Latest", "Boundary"]), ("Earlier", ["Earlier"]), ("No Topics yet", ["Empty"])])
        self.assertEqual([g["heading"] for g in _discussion_groups(rows[:1])], ["Earlier"])


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class DiscussionIndexTests(TransactionTestCase):
    def start(self):
        self.lo, scope, self.trustees, self.board = opening.seated()
        opening.activate(scope, self.board)
        self.url = reverse("discussion_index", args=[self.lo.organism_id])

    def test_hidden_topic_leaves_no_trace(self):
        """A hidden Topic is absent from both the title and the count even for its Circle Coordinator."""
        self.start()
        circle, reader = discussion_support.independent_circle(self.lo, self.trustees[0], name="River stewards",
                                                                short_label="River")
        scope = dict(credential=reader.credential, organism_uuid=self.lo.organism_id, circle_uuid=circle.circle_uuid)
        category = next(c for c in discussion.board_categories(**scope)["categories"] if c["functional_code"] == "DISCUSSION")
        def post(title):
            return discussion_posts.start_topic(**scope, category_uuid=category["category_uuid"], thread_uuid=uuid4(),
                                                post_uuid=uuid4(), request_uuid=uuid4(), title=title, markdown="Words")
        visible, hidden = post("Visible river plans"), post("Hidden river plans")
        discussion_posts.set_post_hidden(**scope, category_uuid=category["category_uuid"], thread_uuid=hidden["thread"],
                                         post_uuid=hidden["post"], request_uuid=uuid4(), hidden=True, as_coordinator=True)
        page = signed_in(reader).get(self.url)
        self.assertContains(page, "Visible river plans")
        self.assertNotContains(page, "Hidden river plans")
        rows = [r for g in page.context["groups"] for r in g["rows"]]
        river = next(r for r in rows if r["circle_uuid"] == circle.circle_uuid)
        self.assertEqual((river["topic_count"], river["thread_uuid"]), (1, visible["thread"]))
        card = signed_in(reader).get(reverse("circle_page", args=[self.lo.organism_id, circle.circle_uuid]))
        self.assertContains(card, "Visible river plans")
        self.assertNotContains(card, "Hidden river plans")
        self.assertContains(card, "1 Topic.")

    def test_departed_member_has_no_index(self):
        """A departed member gets the same unavailable answer as on the organisation's own pages."""
        self.start()
        reader = add_member(self.lo)
        client = signed_in(reader)
        self.assertEqual(client.get(self.url).status_code, 200)
        leave = reverse("organisation_leave", args=[self.lo.organism_id])
        form = client.get(leave)
        self.assertEqual(client.post(leave, {"word": "LEAVE", "command": form.context["command"]}).status_code, 302)
        self.assertEqual(client.get(self.url).status_code, 404)

    def test_members_before_the_board(self):
        """The members’ discussion stands first even before its first Topic."""
        self.start()
        result = signed_in(self.trustees[0]).get(self.url)
        self.assertEqual(result.status_code, 200)
        rows = [r for group in result.context["groups"] for r in group["rows"]]
        self.assertEqual([r["circle_uuid"] for r in rows], [None, self.board.circle_uuid])
        self.assertContains(result, "Members’ discussion")
        self.assertNotContains(result, "Whole organisation")


class ScopedFooterTests(SimpleTestCase):
    def test_admitted_page_footers_keep_all_five_domains_in_the_named_organisation(self):
        """An admitted organisation's footer has five destinations in that organisation, even with two memberships."""
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.test import RequestFactory
        from django.urls import resolve
        from core.templatetags import f0_ui

        org, other, key = uuid4(), uuid4(), uuid4()
        expected = {
            "library": reverse("organisation_library", args=[org]),
            "education": reverse("education_org", args=[org]),
            "events": reverse("event-list") + f"?org={org}",
            "service": reverse("service_org", args=[org]),
            "discussion": reverse("discussion_index", args=[org]),
        }
        for name, args in (("organisation_home", [org]), ("board_meeting", [org, key]),
                           ("education_task", [org, "courses"]), ("organisation_law_version", [org, key, 1]),
                           ("circle_page", [org, key]), ("library_document", [key]),
                           ("event-detail", ["fictional-event"])):
            with self.subTest(route=name):
                path = reverse(name, args=args)
                request = RequestFactory().get(path, {"org": org} if name == "event-detail" else {})
                request.resolver_match = resolve(path)
                request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
                request.intevia_identity = SimpleNamespace(display_name="Reader")
                facts = {"request": request} if name == "event-detail" else {"request": request, "library_org": org}
                with patch.object(f0_ui, "_frame_memberships", return_value=[other, org]), \
                     patch.object(f0_ui, "_boards", return_value=[]), \
                     patch.object(f0_ui.organisation_chips, "read", return_value=([], False)):
                    frame = f0_ui.ui_frame(facts)
                self.assertTrue(frame["show_domains"])
                self.assertEqual({d["slug"]: d["url"] for d in frame["domains"]}, expected)
                self.assertTrue(all(d["enabled"] for d in frame["domains"]))

    def test_holding_pages_explain_today_and_give_a_way_on(self):
        """Every reachable domain holding page gives plain present-day words and an onward action."""
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.test import RequestFactory
        from django.urls import resolve
        from core import ui_views
        from core.templatetags import f0_ui
        from core.ui import DOMAINS
        from tests.test_f0_ui import Markup

        for scope in ("you", "organisation"):
            for slug in DOMAINS:
                if (scope, slug) == ("organisation", "events"):
                    continue
                path = reverse("f0-domain", args=[scope, slug])
                request = RequestFactory().get(path)
                request.resolver_match = resolve(path)
                request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
                request.intevia_identity = SimpleNamespace(display_name="Reader")
                with patch.object(f0_ui, "_frame_memberships", return_value=[]):
                    response = ui_views.domain(request, scope, slug)
                self.assertEqual(response.status_code, 200)
                page = Markup(response.content.decode())
                main, = page.select("main")
                self.assertTrue(page.select("a", within=main, classes=("button", "primary")))
                for forbidden in ("website slice", "peek 6", "F0 does not"):
                    self.assertNotIn(forbidden, main["text"])
