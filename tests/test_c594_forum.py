"""Witness typed forum lists, reader-specific disclosure, paging and accessible controls."""
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.staticfiles import finders
from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core.discussion_pages import group_forum
from tests import test_discussion_posts as posts
from tests.test_f0_ui import Markup, installed_browser
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS, path, seated_board


def category_rows(**counts):
    return {"category_uuid": uuid4(), "topics": [
        {"topic_type": kind, "title": f"{kind.title()} {n}", "thread_uuid": uuid4()}
        for kind, count in counts.items() for n in range(count, 0, -1)]}


def forum_groups(category, query):
    group_forum([category], query)
    return category["groups"]


def group_html(groups):
    org, board = uuid4(), uuid4()
    return "".join(render_to_string("core/components/forum_group.html", {
        "group": group, "paging": group["paging"], "board_org": org, "board_circle": board}) for group in groups)


def browser_values(markup, before, after, *, query=""):
    sheet = Path(finders.find("core/f0.css")).as_uri()
    script = Path(finders.find("core/forum_groups.js")).as_uri()
    shared = Path(finders.find("core/f0.js")).as_uri()
    with TemporaryDirectory() as directory:
        file = Path(directory, "forum.html")
        file.write_text(f'<!doctype html><link rel="stylesheet" href="{sheet}"><main data-forum-reader="member-a">'
                        f'{markup}</main><script src="{shared}"></script><script>{before}</script><script src="{script}"></script>'
                        f'<output id="observation"></output><script>{after}</script>', encoding="utf-8")
        args = [installed_browser(), "--headless", "--disable-gpu", "--disable-dev-shm-usage", "--dump-dom",
                "--virtual-time-budget=1500", f"--user-data-dir={directory}/profile"]
        if os.name != "nt" and os.geteuid() == 0:
            args.append("--no-sandbox")
        result = subprocess.run([*args, file.as_uri() + query], check=True, capture_output=True, timeout=35)
    match = re.search(r'<output id="observation">([^<]+)</output>', result.stdout.decode("utf-8"))
    return json.loads(match[1]) if match else None


class ForumDisplayTests(SimpleTestCase):
    def test_group_order_counts_and_empty_types(self):
        """R5. Only populated types appear in Topics, Questions, Suggestions order, with comma-formatted counts."""
        category = category_rows(SUGGESTION=2, TOPIC=1234, QUESTION=1)
        groups = forum_groups(category, QueryDict())
        self.assertEqual([(g["label"], g["count"]) for g in groups],
                         [("Topics", "1,234"), ("Questions", "1"), ("Suggestions", "2")])
        some = forum_groups(category_rows(QUESTION=1), QueryDict())
        self.assertEqual([g["label"] for g in some], ["Questions"])
        self.assertEqual(forum_groups(category_rows(), QueryDict()), [])

    def test_reader_disclosure_and_storage_failure(self):
        """R6. Open defaults, a reader's saved closure and size, another reader's independent state, and unavailable storage."""
        category = category_rows(TOPIC=23, SUGGESTION=12)
        groups = forum_groups(category, QueryDict())
        markup = group_html(groups)
        page = Markup(markup)
        self.assertTrue(all("open" in d["attrs"] for d in page.select("details")))
        anchor = groups[0]["paging"]["anchor"]
        query = "?" + groups[0]["paging"]["size_key"] + "=10"
        setup = f'const key = "intevia.forum.member-a.{anchor}"; localStorage.setItem(key+".closed","1");'
        probe = """
            const group = document.querySelector("details");
            const choice = group.querySelector("select");
            const initial = group.open;
            group.open = true;
            choice.value = "20";
            group.querySelector("form").dispatchEvent(new Event("submit", {cancelable:true}));
            setTimeout(() => {
                observation.textContent = JSON.stringify([initial, group.open,
                    localStorage.getItem(key+".closed"), localStorage.getItem(key+".size")]);
            }, 30);
        """
        self.assertEqual(browser_values(markup, setup, probe, query=query), [False, True, None, "20"])
        inspect = 'observation.textContent = JSON.stringify([...document.querySelectorAll("details")].map(d=>d.open));'
        other = setup + 'document.querySelector("main").dataset.forumReader="member-b";'
        self.assertEqual(browser_values(markup, other, inspect, query=query), [True, True])
        blocked = 'Object.defineProperty(window,"localStorage",{get(){throw new Error("unavailable")}});'
        self.assertEqual(browser_values(markup, blocked, inspect, query=query), [True, True])

    def test_address_beats_remembered_size(self):
        """R6. A fresh or sibling-only address restores this group's size; its explicit size or page keeps its linked view."""
        group, sibling = forum_groups(category_rows(TOPIC=23, SUGGESTION=23), QueryDict())
        markup = group_html([group, sibling])
        anchor = group["paging"]["anchor"]
        size_key = group["paging"]["size_key"]
        page_key = group["paging"]["page_key"]
        setup = f'localStorage.setItem("intevia.forum.member-a.{anchor}.size","20");'
        probe = f'observation.textContent=JSON.stringify(new URL(location.href).searchParams.get("{size_key}"));'
        self.assertEqual(browser_values(markup, setup, probe), "20")
        self.assertEqual(browser_values(markup, setup, probe, query="?" + sibling["paging"]["page_key"] + "=2"), "20")
        self.assertEqual(browser_values(markup, setup, probe, query="?" + size_key + "=10"), "10")
        self.assertIsNone(browser_values(markup, setup, probe, query="?" + page_key + "=2"))

    def test_group_control_placement_and_disclosure(self):
        """R6/R7. Selecting a size submits once with the group open; the control fits beside a short heading, wraps right, and hides on closure."""
        group, = forum_groups(category_rows(TOPIC=23), QueryDict())
        markup = group_html([group])
        probe = """
            const main = document.querySelector("main");
            const group = main.querySelector("details");
            const heading = group.querySelector("summary");
            const form = group.querySelector("form");
            const bounds = node => node.getBoundingClientRect();
            main.style.width = "390px";
            const aligned = bounds(form).top < bounds(heading).bottom;
            let submitted = 0;
            form.addEventListener("submit", event => { event.preventDefault(); submitted++; });
            const select = form.querySelector("select");
            select.value = "20";
            select.dispatchEvent(new Event("change", {bubbles:true}));
            const stillOpen = group.open;
            main.style.width = "240px";
            heading.querySelector("span").textContent = "Announcements and notices for the annual review (230)";
            const wrapped = bounds(form).top >= bounds(heading).bottom - 1;
            const rightAligned = Math.abs(bounds(form).right - bounds(main).right) < 1;
            heading.click();
            observation.textContent = JSON.stringify([submitted, form.querySelector("button").hidden, aligned, stillOpen, wrapped, rightAligned,
                !group.open && !form.checkVisibility()]);
        """
        self.assertEqual(browser_values(markup, "", probe, query="?" + group["paging"]["page_key"] + "=1"),
                         [1, True, True, True, True, True, True])

    def test_each_group_owns_its_control_and_page(self):
        """R7. HQ. The 23 and 12 groups each offer size and page links, the singleton has neither, and sibling addresses persist."""
        category = category_rows(TOPIC=23, QUESTION=1, SUGGESTION=12)
        other = category_rows(TOPIC=23)
        first = forum_groups(category, QueryDict())
        key = first[0]["paging"]["page_key"]
        query = QueryDict(f"{key}=2")
        group_forum([category, other], query)
        groups = category["groups"] + other["groups"]
        markup = Markup(group_html(groups))
        actual = [(len(markup.select("form", within=group)), len(markup.select("nav", within=group)))
                  for group in markup.select("details")]
        self.assertEqual(actual, [(1, 1), (0, 0), (1, 1), (1, 1)])
        self.assertEqual([g["paging"]["rows"][0]["title"] for g in groups],
                         ["Topic 13", "Question 1", "Suggestion 12", "Topic 23"])
        for detail in markup.select("details"):
            summary, = markup.select("summary", within=detail)
            self.assertFalse(markup.select("select", within=summary))
        self.assertEqual(len({g["paging"]["size_key"] for g in groups}), 4)
        sibling = groups[-1]["paging"]["size_key"]
        self.assertIn((sibling, "10"), groups[0]["paging"]["retained"])
        self.assertIn(sibling + "=10", groups[0]["paging"]["older"])

    def test_accessible_group_and_size_names(self):
        """R9. The disclosure speaks the type and count, and the size selector names its chosen value and type."""
        groups = forum_groups(category_rows(TOPIC=23), QueryDict())
        markup = Markup(group_html(groups))
        self.assertEqual([s["attrs"].get("aria-label") for s in markup.select("summary")], ["Topics, 23"])
        self.assertEqual([s["attrs"].get("aria-label") for s in markup.select("select")], ["Show 10 Topics at a time"])


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ForumReaderTests(TransactionTestCase):
    def test_trustee_pin_order_and_withheld_opening(self):
        """R5/R8. Each reader counts only admitted openings; an older pin leads page one, then newest first across pages."""
        owner, board, _, coordinator, trustee = seated_board(chair_indices=(1,))
        support = posts.DiscussionPostTests()
        args = support.board(owner, coordinator, board)
        pin = support.start(args, title="Early pinned business")
        for n in range(11):
            support.start(args, title=f"Business {n}")
        support.moderate(args, pin, "PIN")
        hidden = support.start(args, title="Withheld opening", topic_type="QUESTION")
        support.hide(args, hidden, True, as_coordinator=True)
        url = path(owner, board)
        client = signed_in(trustee)
        page = client.get(url)
        self.assertContains(page, "No Topics to show here.")
        def visible_groups(response):
            category = next(c for c in response.context["categories"] if c["category_uuid"] == args["category_uuid"])
            return category["groups"]
        topics, = visible_groups(page)
        self.assertNotContains(page, "Withheld opening")
        self.assertEqual((topics["count"], [r["title"] for r in topics["paging"]["rows"]]),
                         ("12", ["Early pinned business", *[f"Business {n}" for n in range(10, 1, -1)]]))
        later, = visible_groups(client.get(url, {topics["paging"]["page_key"]: 2}))
        self.assertEqual([r["title"] for r in later["paging"]["rows"]], ["Business 1", "Business 0"])
        privileged = visible_groups(signed_in(coordinator).get(url))
        self.assertEqual([(g["label"], g["count"]) for g in privileged], [("Topics", "12"), ("Questions", "1")])

    def test_last_visible_activity_precedes_creation_order(self):
        """R8 HP / X2. Pin, visible reply and edit order; Coordinator-hidden and author-hidden replies do not lift a thread for another trustee."""
        owner, board, _, coordinator, trustee = seated_board(chair_indices=(1,))
        support = posts.DiscussionPostTests()
        args = support.board(owner, coordinator, board)
        pin, old, recent = [support.start(args, title=title) for title in ("Pinned", "Older", "Newer")]
        support.moderate(args, pin, "PIN")
        url = path(owner, board)
        def titles(reader):
            response = signed_in(reader).get(url)
            category = next(c for c in response.context["categories"] if c["category_uuid"] == args["category_uuid"])
            return [r["title"] for r in category["groups"][0]["paging"]["rows"]]
        self.assertEqual(titles(trustee), ["Pinned", "Newer", "Older"])
        reply = support.reply(args, old)
        self.assertEqual(titles(trustee), ["Pinned", "Older", "Newer"], "A visible reply moves its thread.")
        support.hide(args, reply, True, as_coordinator=True)
        self.assertEqual(titles(trustee), ["Pinned", "Newer", "Older"])
        self.assertEqual(titles(coordinator), ["Pinned", "Older", "Newer"])
        author_reply = support.reply(args, old, markdown="The author will withdraw this reply.")
        self.assertEqual(titles(trustee), ["Pinned", "Older", "Newer"])
        support.hide(args, author_reply, True)
        self.assertEqual(titles(trustee), ["Pinned", "Newer", "Older"], "An author-hidden reply cannot lift a thread for another reader.")
        posts.posts.edit_post(**args, thread_uuid=old["thread"], post_uuid=old["post"],
                              predecessor=old["version"], request_uuid=uuid4(), markdown="Edited opening.")
        self.assertEqual(titles(trustee), ["Pinned", "Older", "Newer"])

    def test_film_suggestion_advances_on_public_vote_stages(self):
        """R8 HP / X2a. Preparation, Clarity, voting and the result lift the £84 Suggestion; a partial Clarity confirmation leaves the rival first."""
        from src.intevia.services import cq, cq_reads, discussion_posts
        from tests import cq_settings_support as ballots, test_c500_film_record as film
        from tests.test_c500_mandates import read_mandate

        fixture = film.FilmRecordTests()
        self.addCleanup(fixture.doCleanups)
        support = posts.DiscussionPostTests()
        def carry(journey, opening):
            scope = fixture.scope
            categories = posts.disc.board_categories(**scope)["categories"]
            category = next(c for c in categories if c["functional_code"] == "DISCUSSION")
            args = scope | {"category_uuid": category["category_uuid"]}
            rival = support.start(args, title="Next business", topic_type="SUGGESTION")
            def leader():
                rows = discussion_posts.category_topics(**args)
                return next(r["thread_uuid"] for r in rows if r["topic_type"] == "SUGGESTION" and r["title"])
            def put_rival_first():
                support.reply(args, rival)
                self.assertEqual(leader(), rival["thread"])
            def assert_film_first():
                self.assertEqual(leader(), journey["thread_uuid"])
            put_rival_first()
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening, attachment=read_mandate(journey))
            assert_film_first()
            put_rival_first()
            cq.mark_prepared(**journey, request_uuid=uuid4())
            assert_film_first()
            put_rival_first()
            confirmations = 0
            for trustee in fixture.trustees:
                reader = journey | {"credential": trustee.credential}
                version = cq.board_topic_vote(**reader).get("confirm_version")
                if version is not None:
                    cq.confirm_clarity(**reader, version_uuid=version, request_uuid=uuid4())
                    confirmations += 1
                    if confirmations == 1:
                        phase, = posts.disc._rows("SELECT phase FROM public.cq_phases WHERE thread_uuid=%s", [journey["thread_uuid"]])
                        self.assertEqual(phase["phase"], "CLARITY", "The first confirmation must leave Clarity open.")
                        self.assertEqual(leader(), rival["thread"], "A partial Clarity confirmation leaves the rival first.")
            self.assertGreaterEqual(confirmations, 2)
            assert_film_first()
            put_rival_first()
            ballot = cq_reads.vote_status(**journey)["ballot"]
            result = ballots.settle(journey, ballot, fixture.trustees)
            assert_film_first()
            return result["post_uuid"]
        fixture.carry = carry
        fixture.setUp()

    def test_unsettled_ballot_leaves_the_rival_first(self):
        """G2 / X2b. An open ballot with exactly one answer leaves the newer visible rival first; settlement lifts the film Suggestion."""
        from src.intevia.services import cq, cq_reads, discussion_posts
        from tests import cq_settings_support as ballots, test_c500_film_record as film
        from tests.test_c500_mandates import read_mandate

        fixture = film.FilmRecordTests()
        self.addCleanup(fixture.doCleanups)
        support = posts.DiscussionPostTests()

        def carry(journey, opening):
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening, attachment=read_mandate(journey))
            cq.mark_prepared(**journey, request_uuid=uuid4())
            for trustee in fixture.trustees:
                reader = journey | {"credential": trustee.credential}
                version = cq.board_topic_vote(**reader).get("confirm_version")
                if version is not None:
                    cq.confirm_clarity(**reader, version_uuid=version, request_uuid=uuid4())
            ballot = cq_reads.vote_status(**journey)["ballot"]
            categories = posts.disc.board_categories(**fixture.scope)["categories"]
            category = next(c for c in categories if c["functional_code"] == "DISCUSSION")
            args = fixture.scope | {"category_uuid": category["category_uuid"]}
            rival = support.start(args, title="Next business", topic_type="SUGGESTION")
            support.reply(args, rival)

            def leader():
                rows = discussion_posts.category_topics(**args)
                return next(r["thread_uuid"] for r in rows if r["topic_type"] == "SUGGESTION" and r["title"])

            self.assertEqual(leader(), rival["thread"])
            cq.answer(**(journey | {"credential": fixture.trustees[0].credential}), ballot_uuid=ballot,
                      request_uuid=uuid4(), choice="QUALIFIED")
            pending = cq_reads.vote_status(**journey, ballot_uuid=ballot)
            self.assertEqual((pending["phase"], pending["participated"], pending["result_uuid"]), ("VOTING", 1, None))
            self.assertEqual(leader(), rival["thread"], "An unsettled ballot leaves the rival first.")
            result = ballots.settle(journey, ballot, fixture.trustees[1:])
            self.assertEqual(leader(), journey["thread_uuid"])
            return result["post_uuid"]

        fixture.carry = carry
        fixture.setUp()

    def test_type_keys_match_the_postgresql_constraint(self):
        """X3. The forum groups exactly the types accepted by the installed thread table's topic_type CHECK."""
        from django.db import connection
        from core.ui import TOPIC_TYPES

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT pg_get_constraintdef(c.oid)
                FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid
                WHERE c.conrelid='public.core_discthread'::regclass AND c.contype='c'
                  AND a.attname='topic_type' AND c.conkey=ARRAY[a.attnum]
            """)
            (definition,), = cursor.fetchall()
        self.assertIn("= ANY (ARRAY[", definition)
        accepted = set(re.findall(r"'([^']+)'::text", definition))
        self.assertTrue(accepted, definition)
        self.assertEqual(set(TOPIC_TYPES), accepted, "Each database-accepted type must have exactly one forum group.")
