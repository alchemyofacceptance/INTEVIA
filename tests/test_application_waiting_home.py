"""Check personal Home disclosure, paging, receipt isolation and personal application response privacy."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from django.contrib.auth.models import User
from django.db import DatabaseError, connection
from django.http import HttpResponse
from django.template import Template
from django.template.loader import render_to_string
from django.template.loader_tags import ExtendsNode
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from core import application_office as office
from core import application_personal as personal
from core import cache, home_discussions as cards, views
from src.intevia.services import application_notices as notices
from src.intevia.services import organism_application_reads as reads


class WaitingHomeTests(TestCase):
    def request(self, route="shell", args=(), query=None):
        request = RequestFactory().get(reverse(route, args=args), data=query or {})
        request.user = User(pk=1)
        request.intevia_identity = reads.Identity(pk=1, identity_id=UUID(int=1), credential_id=1)
        request.resolver_match = resolve(request.path_info)
        return request

    def offices(self, *orgs):
        source = office.reader()
        self.enterContext(patch.object(office, "reader", return_value=source))
        self.enterContext(patch.object(reads.OrganismApplicationReader, "_discovery_account"))
        self.enterContext(patch.object(source, "read_candidate_offices", return_value=orgs))
        self.enterContext(patch.object(source, "_coordinator_settings"))
        self.enterContext(patch.object(office, "org_name", return_value="Alder Beck"))
        self.enterContext(patch.object(views.EventReadService, "home", return_value=SimpleNamespace(events=[], display_name="Reader")))
        self.enterContext(patch.object(cards.discussion_posts, "visible_boards", return_value=[]))
        return self.enterContext(patch.object(source, "read_application_queue"))

    def page(self, start, stop, cursor=None):
        at = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
        return reads.ApplicationQueuePage(tuple(
            reads.QueuedApplication(UUID(int=i), at, "WAITING", reads.QueueName("RESOLVED", f"Applicant <{i}>"),
                                    None, False, None, False) for i in range(start, stop)
        ), cursor)

    def home(self, query=None):
        request = self.request(query=query)
        match = request.resolver_match
        # Keep the actual shell, its component includes and URL resolution.
        # Substitute only the surrounding site chrome.
        base = Template("{% block content %}{% endblock %}")

        def component(req, template, context):
            self.assertEqual(template, "core/shell.html", "The signed-in request must reach personal Home.")
            with patch.object(ExtendsNode, "get_parent", return_value=base):
                return HttpResponse(render_to_string(template, context))

        with patch.object(views, "render", side_effect=component) as render:
            response = match.func(request)
        self.assertEqual(response.status_code, 200, "The signed-in Home must remain available.")
        self.check_headers(response)
        return render.call_args.args[2]["discussions"], response.content.decode()

    def test_waiting_pages(self):
        """W04. Independent pages preserve admitted counts, direct case links and the separate discussion audience."""
        org = UUID(int=100)
        queue = self.offices(org)
        queue.return_value = self.page(1, 12)
        cards.discussion_posts.visible_boards.return_value = [{"organism_uuid": org, "circle_uuid": UUID(int=200)}]
        at = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
        items = [
            dict(organism_uuid=org, organisation="River", stage=stage, waiting="Open", deadline=None,
                 title=f"{stage} {i:02}", url=f"/topic/{stage}/{i}/", type="SUGGESTION", live=True,
                 type_label="Suggestion", board="Board", started_at=at)
            for stage, _ in cards.STAGES for i in range(1, 12)
        ]
        board = self.enterContext(patch.object(cards, "_board_items", return_value=items))
        data, html = self.home()
        self.assertIn('id="waiting-applications"', html, "Eleven cases need a paging destination.")
        groups = data["waiting"]
        self.assertEqual([g["stage"] for g in groups], ["PREPARATION", "CLARITY", "VOTING", "APPLICATIONS"],
                         "Applications must follow the three voting stages.")
        self.assertEqual([(g["count"], len(g["items"])) for g in groups], [(11, 10)] * 4,
                         "Counts cover all admitted items while each first page contains ten.")
        self.assertEqual(html.count('class="list-pages"'), 4, "Every long group needs its own navigation.")
        self.assertEqual(html.count('data-list-size'), 4, "Each long group needs its own size control.")
        self.assertIn("Applicant &lt;1&gt;", html, "An applicant name must be escaped.")
        self.assertIn('id="your-discussions-heading"', html, "The discussion card should still be present.")
        self.assertNotIn("Applicant", html.split('id="your-discussions-heading"')[-1],
                         "An application must never enter Your discussions.")
        query = {"preparation_page": "2", "clarity_size": "all", "applications_page": "2"}
        changed, rendered = self.home(query)
        prep, clarity, voting, applications = changed["waiting"]
        self.assertEqual([len(g["items"]) for g in (prep, clarity, voting, applications)], [1, 11, 10, 1],
                         "Paging one stage must not move another.")
        self.assertIn("applications_page=2", voting["paging"]["older"], "The vote link must keep the case page.")
        self.assertIn(("clarity_size", "all"), applications["paging"]["retained"],
                      "Changing the case size must preserve Clarity's size.")
        self.assertEqual(data["organisations"], changed["organisations"], "Your discussions must stay intact.")
        url = reverse("office_application", args=[org, UUID(int=11)])
        self.assertIn(f'href="{url}"', rendered, "The case must link directly to its own office, without #vote.")
        self.assertNotIn("Applicant &lt;1&gt;", rendered, "Off-page names must not be in the response.")
        self.assertIn("#vote", voting["items"][0]["url"], "Voting must retain the Topic destination.")
        board.return_value = []
        queue.return_value = self.page(1, 11)
        single, html = self.home({"applications_page": "2"})
        self.assertEqual(len(single["waiting"][0]["items"]), 10, "A stale page must return to the first ten.")
        self.assertNotIn('id="waiting-applications"', html, "Ten cases must have no paging destination.")
        self.assertNotIn("data-list-size", html, "Exactly ten cases need no paging controls.")
        queue.return_value = self.page(1, 1)
        self.assertEqual(self.home()[1].count(cards.WAITING_EMPTY), 1, "A complete empty read says so once.")

    def test_home_preserves_notices(self):
        """W05. Repeated Home reads neither claim nor consume the one, several or withdrawn office notices."""
        org = UUID(int=100)
        queue = self.offices(org)
        queue.return_value = self.page(1, 3)
        read = self.enterContext(patch.object(notices, "read_notices"))
        reserve = self.enterContext(patch.object(notices, "reserve_notice", return_value=None))
        gateway = self.enterContext(patch.object(office.actions, "gateway"))
        with CaptureQueriesContext(connection) as queries:
            for _ in range(2):
                data, _html = self.home()
                self.assertEqual(data["waiting"][0]["count"], 2, "Reading Home must leave both cases waiting.")
        self.assertFalse(read.called or reserve.called or gateway.called,
                         "Home must not enter the receipt or command paths.")
        for statement in queries:
            self.assertNotRegex(statement["sql"].upper(), r"\b(INSERT|UPDATE|DELETE|MERGE|CALL)\b",
                                "Personal Home must not change application records.")
        req = self.request("application_queue", [org])
        waiting = {item.application_uuid: item.applicant for item in queue.return_value.items}
        at = queue.return_value.items[0].submitted_at
        delivered = [notices.ApplicationNotice(UUID(int=i + 30), org, key, "NEW_APPLICATION", "WAITING", at)
                     for i, key in enumerate(waiting)]
        read.return_value = delivered[:1]
        one = office._notices(req, org, "Alder", waiting, on_queue=False)
        self.assertEqual(one["url"], reverse("office_application", args=[org, UUID(int=1)]),
                         "One new application must still open its case.")
        read.return_value = delivered
        many = office._notices(req, org, "Alder", waiting, on_queue=False)
        self.assertEqual(many["url"], reverse("application_queue", args=[org]),
                         "Several new applications must still open the queue.")
        self.assertNotIn("url", office._notices(req, org, "Alder", waiting, on_queue=True),
                         "The queue must not link to itself.")
        reserve.side_effect = [notices.PresentedNotice(UUID(int=3), org, "WITHDRAWN", at, "Alder"), None]
        warning = office._notices(req, org, "Alder", waiting, on_queue=True)
        self.assertEqual(warning["kind"], "warning", "Withdrawal must take priority over new work.")
        self.assertNotIn("url", warning, "A withdrawn application has no notice destination.")
        self.assertEqual(office._notices(req, org, "Alder", waiting, on_queue=True)["kind"], "success",
                         "The withdrawal must give way to the remaining new work.")

    def test_failure_and_privacy(self):
        """W06. Failed reads preserve independent work, with no partial, logged or cacheable personal disclosure."""
        bad, good = UUID(int=100), UUID(int=200)
        queue = self.offices(bad, good)
        queue.side_effect = [self.page(1, 2, UUID(int=1)), DatabaseError("sensitive detail"), self.page(2, 3)]
        with self.assertLogs(office.actions.log, level="WARNING") as logs:
            data, html = self.home()
        self.assertIn("DatabaseError", str(logs.output), "The console needs the failure cause.")
        self.assertNotIn("sensitive detail", str(logs.output), "The console must omit private exception text.")
        self.assertNotIn("Applicant &lt;1&gt;", html, "A failed later batch must hide the entire office.")
        self.assertIn("Applicant &lt;2&gt;", html, "A separately verified office must remain visible.")
        failure = "Applications to join could not all be shown just now."
        self.assertEqual(html.count(failure), 1, "Incomplete work must be identified once.")
        self.assertEqual(data["waiting"][0]["count"], 1, "The warning cannot count as work.")
        queue.side_effect = DatabaseError()
        html = self.home()[1]
        self.assertNotIn(cards.WAITING_EMPTY, html, "Failed offices do not prove an empty queue.")
        self.assertEqual(html.count(failure), 1, "Several failed offices share one warning.")
        self.assertIn(cards.DISCUSSIONS_EMPTY, html, "Independent discussions must remain available.")
        queue.side_effect = [self.page(1, 1), self.page(2, 3), self.page(1, 1), self.page(1, 1)]
        with patch.object(cards, "cards", side_effect=DatabaseError()):
            html = self.home()[1]
            self.assertEqual(html.count("Your discussions could not be shown just now."), 1,
                             "Discussion failure must be reported once.")
            self.assertIn("Applicant &lt;2&gt;", html, "Discussion failure must not hide application work.")
            self.assertNotIn(cards.WAITING_EMPTY, self.home()[1], "An incomplete read cannot establish emptiness.")
        self.check_personal_pages()

    def check_personal_pages(self):
        key = UUID(int=1)
        item = SimpleNamespace(application_uuid=key, status="WAITING", organisation_name="River",
                               submitted_at=datetime(2026, 12, 13, 9, tzinfo=timezone.utc))
        source = self.enterContext(patch.object(personal, "reader")).return_value
        source.read_my_applications.return_value = SimpleNamespace(attempts=[item], next_before=None)
        source.read_my_application.return_value = SimpleNamespace(question_text="Why?", answer="Private reason")
        self.enterContext(patch.object(personal, "_personal_notices", return_value=None))
        self.enterContext(patch.object(personal, "attempt", return_value=item))
        self.enterContext(patch.object(personal.actions, "intent", return_value="test"))
        self.enterContext(patch.object(personal, "render", side_effect=lambda *a: HttpResponse("Personal")))
        for route in ("my_applications", "my_application", "withdraw_application"):
            with self.subTest(route=route):
                req = self.request(route, [] if route == "my_applications" else [key])
                match = req.resolver_match
                result = match.func(req, **match.kwargs)
                self.assertEqual(result.status_code, 200, "The personal request must reach its successful response.")
                self.check_headers(result)
                self.check_headers(cache.appearance_privacy(lambda request: HttpResponse(status=403))(req))
                if route == "my_applications":
                    self.check_headers(personal.listing(req))

    def check_headers(self, response):
        directives = {part.strip().lower() for part in response.get("Cache-Control", "").split(",")}
        self.assertTrue({"private", "no-store"} <= directives, "Personal application responses must forbid storage.")
        self.assertIn("cookie", response.get("Vary", "").lower(), "Personal content must vary by account cookie.")
