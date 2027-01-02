"""Education page witnesses for the shared editor, disclosure and exact discussion access."""

import re
from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import education_display as ui, education_forms as fields
from core.education_pages import address
from core.library_picker_form import DocumentTextForm
from src.intevia.services import discussion_posts as posts, education_questions, text_display
from tests import test_education_visibility_coordinator as vis
from tests.test_uc1_office_page import signed_in


class PresentationTests(SimpleTestCase):
    def test_figures(self):
        """U7-PAGE-01. Small differences cannot round to a false equality."""
        for count, figure, ratio, tone in (
                (999999, "0.99", "99.9%", "success"), (1000000, "1", "100%", "warning"),
                (1000001, "1.01", "100.1%", "error"), (0, "0", "0%", "success"),
                (1, "0", "under 0.1%", "success")):
            row = ui.measure("Text", count, 1000000, byte_count=True, ask="/ask/")
            self.assertEqual((row["value"], row["percent"], row["tone"]), (figure, ratio, tone))
            self.assertEqual(bool(row["ask"]), count > 1000000)
            if abs(count - 1000000) == 1:
                self.assertIn("less than 0.01 MB", row["note"])
        self.assertNotIn("percent", ui.measure("Text", None, 1000000))
        self.assertEqual(ui.measure("Text", None, None)["note"], "No figure available.")
        self.assertEqual(ui.measure("Courses", 0, None)["value"], "0")
        zero = ui.measure("Courses", 3, 0, ask="/ask/")
        self.assertEqual(zero["value"], "3")
        self.assertNotIn("percent", zero)
        self.assertFalse(zero["ask"])
        self.assertEqual(ui.measure("Text", 0, 500000000000, byte_count=True)["cap"], "500 GB")

    def test_disclosure(self):
        """U7-PAGE-02. One, all and no refusals, with one page note and no blocked label."""
        keys = [uuid4(), uuid4()]
        urls = [reverse("library_document", args=[k]) for k in keys]
        words = f"**Before** [Rose]({urls[0]})\n[Lily]({urls[1]}) after"
        for count in (1, 2, 0):
            html = text_display.teaching_text(words, {(k, None) for k in keys[count:]})
            self.assertEqual(html.count(text_display.BLOCKED_DOCUMENT), count)
            for i, name in enumerate(("Rose", "Lily")):
                self.assertEqual(name in html, i >= count)
                self.assertEqual(urls[i] in html, i >= count)
            self.assertIn("<strong>Before</strong>", html)
            self.assertIn("&#10;", html)
            self.assertIn("after", html)
            note = render_to_string("core/components/education_blocked.html",
                                    dict(blocked=ui.note([html, html]), ask="/ask/"))
            self.assertEqual(note.count("Some linked documents"), int(bool(count)))
            self.assertEqual(note.count("Ask about this session"), int(bool(count)))

    def test_tools(self):
        """U7-PAGE-03. Library, course, session and question widgets use the same seven commands."""
        session = fields.session([], {})
        for field in (DocumentTextForm.base_fields["content"], fields.definition(False, [])["description"],
                      fields.words("Your question", rich=True), session["objective"], session["materials"],
                      session["source_references"], session["teaching_text"]):
            html = field.widget.render("words", "")
            self.assertEqual(re.findall(r'data-command="([^"]+)"', html),
                             ["strong", "em", "bullet_line", "number_line", "heading", "document", "link"])
            self.assertEqual(html.count('class="text-editor-group"'), 3)

    def test_both_orders(self):
        """U7-PAGE-04. Mark removed and added entries as well as changes in position."""
        left, right = ui.compare(list(enumerate("ABCD")), [(0, "A"), (2, "C"), (1, "B"), (4, "E")])
        for column in (left, right):
            self.assertEqual([item["moved"] for item in column], [False, True, True, True])


class QuestionTests(TransactionTestCase):
    def login(self, identity):
        """A bound INTEVIA session, as the house helper makes it (VC fix VCF2)."""
        self.client = signed_in(identity)

    start = vis.CoordinatorTests.start
    command = vis.CoordinatorTests.command
    common = vis.CoordinatorTests.common
    decide = vis.CoordinatorTests.decide

    def test_outside_circle(self):
        """U7-PAGE-05. One exact opening, repeat, own reply and no neighbouring reader."""
        self.start()
        self.decide("ON", None)
        vis.discussion.ensure_board(**self.local, request_uuid=uuid4())
        self.placement, definition = vis.curriculum.placed_course(self.lo, self.actor, self.owner)
        self.identity = uuid4()
        private = reverse("library_document", args=[uuid4()])
        self.words = vis.SessionSource("Title", "Aim", f"[Hidden]({private})", "First", "Notes", "Sources", "none")
        saved = vis.record_session(**self.command())
        revision = vis.revise_collection(**self.common(), readings=())
        # Seed an earlier release with an inaccessible source. Restore checks before any read.
        with patch("src.intevia.services.education_session_commands._check_readings"):
            release = vis.seal_release(**self.common(), definition_id=definition.pk,
                                       collection=revision.reference, versions=(saved.reference,))
        asker = vis.fixtures.add_member(self.lo)
        self.login(asker)
        org = self.lo.organism_id
        params = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                      group=self.placement.introduced_in.curriculum.curriculum_uuid,
                      release=release.reference, version=saved.reference)
        page = self.client.get(address(org, "published", **params))

        with patch("core.education_lessons.outside_board", return_value=True):
            blocked = self.client.get(address(org, "published", **params))
            self.assertContains(blocked, "Questions to the Board from outside it aren't open yet.")
            self.assertNotContains(blocked, "Ask about this session")
            direct = address(org, "ask", **params)
            self.assertEqual(self.client.get(direct).status_code, 404)
        self.assertContains(page, "Ask about this session")
        self.assertNotContains(page, private)
        url = address(org, "ask", **params)
        initial = self.client.get(url)
        self.assertContains(initial, "Start discussion")
        self.assertContains(initial, "Study · Title")
        post = dict(do="save", ticket=initial.context["ticket"], question="Can you help?")
        with patch("core.education_lessons.outside_board", return_value=True):
            self.assertEqual(self.client.post(url, post).status_code, 404)
        result = self.client.post(url, post)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(self.client.post(url, post).url, result.url)
        rows = education_questions.topics(self.lo, asker)
        self.assertEqual(rows[0]["title"], "Title")
        self.assertEqual([r["circle_id"] for r in rows], [self.owner.pk])
        self.assertEqual(len(education_questions.messages(self.lo, asker, rows[0]["thread"])), 1)
        opened = self.client.get(result.url)
        self.assertContains(opened, "Can you help?")
        self.assertEqual(opened.context["about"][1], "Study · Title")
        self.assertURLEqual(opened.context["about"][2], address(org, "published", **params))
        reply = self.client.post(result.url, dict(do="save", ticket=opened.context["ticket"], reply="Found it."))
        self.assertEqual(reply.status_code, 303)
        self.assert_bound_rights(asker, rows[0], result.url)
        self.login(self.actor)
        review = self.client.get(result.url)
        self.assertEqual(review.context["about"], opened.context["about"])
        self.assertContains(review, "Found it. Updated.")
        self.assertContains(review, "Can you help? Updated.")
        self.login(vis.fixtures.add_member(self.lo))
        self.assertEqual(self.client.get(result.url).status_code, 404)

    def assert_bound_rights(self, asker, row, url):
        """S3 and FN1. Exercise the native calls separately from the Education controls."""
        from django.db import connection

        key = row["thread"]
        args = dict(self.local, category_uuid=row["category"])
        outsider = args | {"credential": asker.credential}
        own = education_questions.messages(self.lo, asker, key)
        parent = [self.lo.organism_id, self.owner.circle_uuid]
        for route, parts in (("board_discussion", parent), ("discussion_topic", parent + [key])):
            self.assertEqual(self.client.get(reverse(route, args=parts)).status_code, 404)
        with self.assertRaises(vis.discussion.DiscussionUnavailable):
            posts.category_topics(**outsider)
        with self.assertRaises(vis.discussion.DiscussionUnavailable):
            posts.read_thread(**(self.local | {"credential": asker.credential}), thread_uuid=key)

        # Another learner's genuine question shares the category even with just one Coordinator.
        neighbour = vis.fixtures.add_member(self.lo)
        other_key = education_questions.ask(lo=self.lo, actor=neighbour, circle=self.owner,
            course=row["course"], version=row["session_version"], release=row["release_ref"],
            about_label=row["about_label"], title="Other", text="Unrelated", request=uuid4())
        opening = education_questions.messages(self.lo, neighbour, other_key)[0]
        other = dict(thread=other_key, post=opening["post_uuid"], version=opening["version_uuid"])
        answer = posts.reply(**args, thread_uuid=key, request_uuid=uuid4(), post_uuid=uuid4(), markdown="Yes.")
        cases = [
            (posts.start_topic, dict(thread_uuid=uuid4(), post_uuid=uuid4(), title="More", topic_type="QUESTION", markdown="More")),
            (posts.reply, dict(thread_uuid=other["thread"], post_uuid=uuid4(), markdown="Other")),
            (posts.reply, dict(thread_uuid=key, post_uuid=uuid4(), markdown="Quote", quote_version=own[0]["version_uuid"])),
            (posts.edit_post, dict(thread_uuid=key, post_uuid=answer["post"], predecessor=answer["version"], markdown="Changed")),
            (posts.edit_post, dict(thread_uuid=other["thread"], post_uuid=other["post"], predecessor=other["version"], markdown="Changed")),
            (posts.moderate_thread, dict(thread_uuid=key, operation="CLOSE")),
            (posts.set_post_hidden, dict(thread_uuid=key, post_uuid=own[0]["post_uuid"], hidden=True)),
        ]
        for call, fields in cases:
            with self.subTest(native=call.__name__, thread=fields["thread_uuid"]):
                with self.assertRaises(vis.discussion.DiscussionRefused) as failure:
                    call(**outsider, request_uuid=uuid4(), **fields)
                self.assertEqual(failure.exception.code, "DISC_UNAVAILABLE")
        self.assertEqual(len(own), 2)
        self.assertContains(self.client.get(url), ">Edit</a>", count=2)
        for item in own:
            edit = address(self.lo.organism_id, "question", thread=key, edit=item["post_uuid"])
            form = self.client.get(edit)
            payload = dict(ticket=form.context["ticket"], do="save", body=item["markdown"] + " Updated.")
            self.assertEqual(self.client.post(edit, payload).status_code, 303)
        wrong = address(self.lo.organism_id, "question", thread=key, edit=answer["post"])
        self.assertEqual(self.client.get(wrong).status_code, 404)
        # Advance only the observed cut, never the Clock or the persisted post.
        items = education_questions.messages(self.lo, asker, key)
        edit = address(self.lo.organism_id, "question", thread=key, edit=items[0]["post_uuid"])
        ticket = self.client.get(edit).context["ticket"]
        for item in items:
            item["read_at"] = item["effective_at"] + posts.EDIT_WINDOW
        with patch.object(education_questions, "messages", return_value=items):
            self.assertNotContains(self.client.get(url), ">Edit</a>")
            self.assertEqual(self.client.post(edit, dict(do="save", ticket=ticket, body="Late")).status_code, 404)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT public.edu_asker(a.payload,a.actor_id,p.effective_at+interval '899 seconds'),
                       public.edu_asker(a.payload,a.actor_id,p.effective_at+interval '900 seconds'),
                       public.edu_asker(a.payload,a.actor_id,p.effective_at+interval '901 seconds')
                FROM public.discp_posts p JOIN public.core_discpostversion v USING(version_uuid)
                JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid
                WHERE p.thread_uuid=%s AND a.operation='EDIT' AND a.actor_id=%s
            """, [key, asker.pk])
            self.assertEqual(cursor.fetchall(), [(True, False, False)] * 2)

    def prepare_course(self, name="Title"):
        self.start()
        self.placement, self.definition = vis.curriculum.placed_course(self.lo, self.actor, self.owner)
        self.identity = uuid4()
        self.words = vis.SessionSource(name, "Aim", "Text", "First", "Notes", "Sources", "none")
        self.saved = vis.record_session(**self.command())
        self.login(self.actor)
        self.org = self.lo.organism_id
        self.location = dict(course=self.placement.course.course_id, circle=self.owner.circle_uuid,
                             group=self.placement.introduced_in.curriculum.curriculum_uuid)

    def test_use_question(self):
        """U7-PAGE-07. A7, DD2 and FJ. Only a measured red course offers the organisation route."""
        self.prepare_course()
        vis.discussion.ensure_board(**self.general, request_uuid=uuid4())
        url = address(self.org, "ask-use", **self.location)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.identity = uuid4()
        self.words = vis.SessionSource("Afterword", "Aim", "a" * 1_000_001, "Next", "Notes", "Sources", "none")
        vis.record_session(**self.command())
        dashboard = address(self.org, "usage")
        totals = self.client.get(dashboard)
        self.assertContains(totals, "Ask about Education use")
        self.assertNotContains(totals, "New additions to this course stop")
        page = self.client.get(url)
        self.assertContains(page, "Ask about Education use")
        result = self.client.post(url, dict(do="save", ticket=page.context["ticket"], question="Can we make room?"))
        self.assertEqual(result.status_code, 303)
        self.assertEqual([(x["circle_id"], x["title"]) for x in education_questions.topics(self.lo, self.actor)],
                         [(None, "Study")])
        question = self.client.get(result.url)
        self.assertContains(question, "Can we make room?")
        self.assertEqual(question.context["about"][:2], (None, page.context["about"][1]))
        self.assertURLEqual(question.context["about"][2], page.context["about"][2])
        self.login(vis.fixtures.add_member(self.lo))
        for target in (dashboard, url, result.url):
            self.assertEqual(self.client.get(target).status_code, 404)

    def test_wrong_target(self):
        """U7-PAGE-08. A native Coordinator starting a real topic cannot bind an unrelated Course."""
        from django.db import IntegrityError, connection, transaction

        self.prepare_course()
        vis.discussion.ensure_board(**self.local, request_uuid=uuid4())
        # Let the private START through so the original deferred Course guard is tested.
        from tests.discussion_support import add_circle_coordinator
        add_circle_coordinator(self.lo, self.actor, self.owner)
        with self.assertRaisesMessage(IntegrityError, "DISC_UNAVAILABLE"):
            with transaction.atomic():
                education_questions.ask(lo=self.lo, actor=self.actor, course=uuid4(), circle=self.owner,
                    version=self.saved.reference, release=None, about_label="Study · Title", title="Title", text="Who?", request=uuid4())
                with connection.cursor() as cursor:
                    cursor.execute("SET CONSTRAINTS education_question_guard IMMEDIATE")
        self.assertFalse(education_questions.topics(self.lo, self.actor))

    def test_pages(self):
        """U7-PAGE-09. A1 to A7 on one Course, with the actual saved and released versions."""
        self.prepare_course()
        revision = vis.revise_collection(**self.common(), readings=())
        vis.seal_release(**self.common(), definition_id=self.definition.pk,
                         collection=revision.reference, versions=(self.saved.reference,))
        for task, words in (("courses", "Courses"), ("manage", "Manage courses"), ("course", "Study"),
                            ("sessions", "Title"), ("readings", "Reading list"), ("releases", "Release 1"),
                            ("usage", "Education use")):
            with self.subTest(task=task):
                params = {} if task in {"courses", "manage", "usage"} else self.location
                self.assertContains(self.client.get(address(self.org, task, **params)), words)

    def test_title_and_refusals(self):
        """U7-PAGE-10. FK2 retains the source name, X8 refuses a bad ticket and D2 offers retry."""
        from django.db import Error

        title = "E" * 91
        self.prepare_course(title)
        url = address(self.org, "ask", version=self.saved.reference, **self.location)
        page = self.client.get(url)
        self.assertEqual(page.context["form"]["topic"].value(), title)
        self.assertContains(page, "Study · " + title)
        post = dict(do="save", question="Why?", topic=title, ticket=page.context["ticket"])
        self.assertContains(page, "Up to 90 characters. The full name stays in About.")
        self.assertContains(self.client.post(url, post), "Shorten the discussion title to 90 characters or fewer. The full name stays in About.")
        self.assertEqual(self.client.post(url, post | {"ticket": "invalid"}).status_code, 409)
        vis.discussion.ensure_board(**self.local, request_uuid=uuid4())
        self.assertEqual(self.client.post(url, post | {"topic": title[:90]}).status_code, 303)
        self.assertEqual(education_questions.topics(self.lo, self.actor)[0]["title"], title[:90])
        with patch("core.education_contacts.figures", side_effect=Error()):
            self.assertContains(self.client.get(address(self.org, "usage")), "Try again")

    def test_vacancy(self):
        """U7-PAGE-11. A visible vacancy offers a choice without starting it and signals recovery once."""
        from types import SimpleNamespace
        from core.education_courses import CourseRefused, courses, vacancy
        from core.education_pages import Page

        p = Page.__new__(Page)
        p.actor, p.org = SimpleNamespace(identity_id=uuid4()), uuid4()
        p.request = SimpleNamespace(method="GET", session={})
        group = SimpleNamespace(owner=uuid4(), owner_name="Learning", has_coordinator=False,
                                grant=None, curricula=())
        with patch("core.education_courses.can_begin", return_value=True):
            for _ in range(2):
                p.context = dict(cards=[], notices=[], actions=[])
                vacancy(p, group)
                self.assertIn("Choose a Coordinator", str(p.context["actions"]))
                self.assertIn("Learning has no Coordinator", str(p.context["notices"]))
                self.assertNotIn("A choice is under way", str(p.context))

        key = str(group.owner)
        flag = f"education.vacancy.{p.actor.identity_id}.{key}"
        p.owners, p.groups, p.circles = {key: ("scope", group)}, {}, {}
        p.circle = p.group = p.course = None
        p.user, p.name = object(), "Organisation"

        def visit(task, page=1):
            p.task, p.q = task, {"page": str(page)}
            p.context = dict(cards=[], notices=[], actions=[])
            p.request.session.clear()
            with patch.object(p, "page"), \
                    patch("core.education_contacts.may_measure", return_value=False), \
                    patch("core.education_enrolment.open_courses", return_value=0), \
                    patch("core.education_courses.can_begin", return_value=True):
                courses(p)

        for task in ("courses", "manage"):
            visit(task)
            self.assertEqual([n[0] for n in p.context["notices"]], ["error"],
                             "The sole vacant Circle must explain the block before its first curriculum.")
            self.assertIn("Learning has no Coordinator.", str(p.context["notices"]), "The Circle was not named.")
            self.assertIn("Choose a Coordinator", str((p.context["actions"], p.context.get("button_groups"))),
                          "The choice was missing.")
            self.assertTrue(p.request.session.get(flag), "The visible page pause was forgotten.")

        for index in range(10):
            circle = uuid4()
            item = SimpleNamespace(name=f"Working {index}", description="")
            working = SimpleNamespace(owner=circle, owner_name=item.name, has_coordinator=True,
                                      grant=uuid4(), curricula=(item,))
            p.owners[str(circle)] = (None, working)
            p.groups[str(uuid4())] = (str(circle), item, {})
        visit("manage")
        self.assertFalse(p.context["notices"] or p.request.session, "An empty mixed vacancy was shown.")
        last = SimpleNamespace(name="Last", description="")
        group.curricula = (last,)
        p.groups[str(uuid4())] = (key, last, {})
        visit("courses")
        self.assertFalse(p.context["notices"] or p.request.session, "Courses recorded a hidden pause.")
        visit("manage")
        self.assertFalse(p.context["notices"] or p.request.session, "Page one recorded a page two pause.")
        visit("manage", 2)
        card, = p.context["cards"]
        self.assertIn("Learning has no Coordinator.", card["pause"], "The visible pause was lost.")
        self.assertIn("Choose a Coordinator", str(card["links"]), "The local choice was lost.")
        self.assertTrue(p.request.session.get(flag), "The visible curriculum pause was forgotten.")

        group.has_coordinator, group.grant = True, uuid4()
        locked = (object(), p.actor, object())
        with patch("core.education_courses.auth.lock_scope", return_value=locked) as lock, \
                patch("core.education_courses.auth.qualify", side_effect=CourseRefused()) as check:
            with self.assertRaises(CourseRefused, msg="Recovery skipped the current authority check."):
                vacancy(p, group)
            self.assertNotIn(flag, p.request.session, "A refusal must not trap later visits.")
            vacancy(p, group)
            lock.assert_called_once_with("scope")
            check.assert_called_once_with("default", *locked)
            self.assertFalse(p.context["notices"], "A failed check still announced a recovery.")
            check.side_effect = None
            p.request.session[flag] = True
            vacancy(p, group)
            vacancy(p, group)
            self.assertEqual([n[1] for n in p.context["notices"]], ["The Circle has a Coordinator again"],
                             "A successful recovery must be shown once.")

    def test_free_race(self):
        """U7-PAGE-12. Losing the grant preserves all seven fields without creating another curriculum."""
        from tests import test_education_reading_list as lists

        self.start("FREE")
        self.scope = lists.Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                                 self.lo.organism_id, self.owner.circle_uuid)
        peer = lists.ReadingListTests.colleague(self)
        second = vis.curriculum.circle(self.lo, self.actor)
        self.login(self.actor)
        url = address(self.lo.organism_id, "add", circle=self.owner.circle_uuid)
        initial = self.client.get(url)
        work = dict(title="Climate", description="Read", objectives="Compare", audience="Everyone",
                    delivery_mode="EDUCATOR_LED", educator="", reason="Start a course")
        picker = self.client.post(url, dict(do="educators", ticket=initial.context["ticket"], **work))
        self.assertContains(picker, "Member of " + picker.context["circle"]["full_name"],
                            msg_prefix="The chooser must name the owning Circle.")
        names = {key: name for key, name, _ in picker.context["people"]}
        chosen = self.client.post(url, dict(do=f"educator:{peer.identity}", ticket=picker.context["ticket"], **work))
        work["educator"] = str(peer.identity)
        later = vis.curriculum.grant(self.lo, self.actor, second, prior=self.teaching)
        vis.curriculum.placed_course(self.lo, self.actor, second)
        lost = self.client.post(url, dict(do="save", ticket=chosen.context["ticket"], **work))
        self.assertContains(lost, "Course permissions changed", msg_prefix="Explain the change of authority.")
        for field, expected in work.items():
            self.assertEqual(lost.context["form"][field].value(), expected, "A field disappeared after grant loss.")
        self.assertEqual(vis.curriculum.models.CoursePlacement.objects.count(), 1, "Another course was saved.")
        self.assertIsNone(lost.context["save"], "The old form still offered a save.")
        self.assertEqual(lost.context["educator_label"], names[work["educator"]],
                         "The chosen Educator disappeared from the recovery page.")
        self.assertFalse(lost.context["form"]["educator"].errors,
                         "Recovery treated the signed selection as an invalid choice.")
        self.assertContains(lost, 'value="remove-educator"', msg_prefix="The retained choice needs Remove.")
        removed = self.client.post(url, dict(do="remove-educator", ticket=lost.context["ticket"], **work))
        self.assertEqual(removed.context["form"]["educator"].value(), "", "Remove left the old selection.")
        self.assertNotContains(removed, 'value="remove-educator"', msg_prefix="An empty choice still had Remove.")
        vis.curriculum.grant(self.lo, self.actor, self.owner, prior=later)
        back = self.client.post(url, dict(do="restore", ticket=lost.context["ticket"], **work))
        for field, expected in work.items():
            self.assertEqual(back.context["form"][field].value(), expected, "Handback dropped a course field.")
        self.assertEqual(back.context["save"], "Save course", "The restored form must require another save.")
        self.assertEqual(vis.curriculum.models.CoursePlacement.objects.count(), 1, "Handback saved a draft.")

    def test_duplicate_reading(self):
        """U7-PAGE-13. A5, D1. Repeated selection links back to the single retained reading."""
        from tests import test_education_reading_list as rl

        self.prepare_course()
        doc = rl.reads._publish(rl.publishing._args(self.lo, self.actor))
        url = address(self.org, "readings", **self.location)
        page = self.client.get(url)
        for _ in range(2):
            page = self.client.post(url, dict(do="pick:" + str(doc.document_key), ticket=page.context["ticket"]))
        self.assertContains(page, "This reading is already on the list")
        self.assertContains(page, 'href="#step-0"')
        self.assertContains(page, 'id="step-0"', count=1)

    def test_first_question(self):
        """U7-PAGE-14. S4. No board at preview. The genuine sealer provisions, the outsider only asks."""
        from src.intevia.services import education_session_commands as commands
        from src.intevia.services.education_circle_authority import Scope

        # A Circle's birth opens its discussion; this journey needs a Circle that has none yet.
        with patch("src.intevia.services.circle_commands._open_circle_discussion"):
            self.prepare_course()
        board = vis.discussion._board_id(self.org, self.owner.circle_uuid)

        def exists():
            return bool(vis.discussion._rows("SELECT 1 FROM public.core_discboard WHERE board_uuid=%s", [board]))

        self.assertFalse(exists())
        revision = vis.revise_collection(**self.common(), readings=())
        ref = str(self.saved.reference)
        args = dict(scope=Scope(self.actor.credential, self.actor.identity_id, self.actor.access_epoch,
                                self.org, self.owner.circle_uuid),
                    heads=commands.Heads(self.location["course"], None, revision.reference),
                    definition=self.definition.lineage_reference, versions=(commands.Selection(ref, ref),),
                    request=uuid4(), reason="Ready")
        proposal = commands.prepare_release(**args)
        self.assertFalse(exists())
        release = commands.confirm_release(**args, confirmation=proposal.confirmation, confirmed=True, csrf_checked=True)
        self.assertTrue(exists())
        self.decide("ON", None)
        asker = vis.fixtures.add_member(self.lo)
        self.login(asker)
        url = address(self.org, "ask", release=release.reference, version=self.saved.reference, **self.location)
        page = self.client.get(url)
        self.assertContains(page, "Study · Title")
        response = self.client.post(url, dict(do="save", ticket=page.context["ticket"], question="First?"))
        self.assertEqual(response.status_code, 303)
        self.assertContains(self.client.get(response.url), "First?")
