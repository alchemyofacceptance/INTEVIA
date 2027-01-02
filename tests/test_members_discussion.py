from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core import home_discussions
from src.intevia.services import discussion as boards, discussion_posts as posts
from src.intevia.services.clock import database_now
from tests import test_discussion_editor as editor
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_the_clerk_opens_the_board import appoint_second_coordinator
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class MembersDiscussionTests(TransactionTestCase):
    def test_born_with_a_discussion(self):
        """A member with no Circle starts a Question, replies, edits and finds the conversation on Home."""
        lo, founder = ordinary_birth(offering_choice="FREE")
        member = add_member(lo)
        client = signed_in(member)
        place = (lo.organism_id, None)
        room = reverse("board_discussion", args=place)
        self.assertContains(client.get(room), "You can read and write here.")
        form = client.get(reverse("discussion_start_form", args=place))
        self.assertEqual([k for k, label in form.context["types"]], ["TOPIC", "QUESTION"])
        post = reverse("discussion_start", args=place)
        sent = dict(command=form.context["command"], category=str(form.context["category"]["category_uuid"]),
                    type="QUESTION", title="Which day for the seed swap?", markdown="Can we meet on Sunday?")
        self.assertEqual(client.post(post, sent | {"type": "SUGGESTION"}).status_code, 400)
        response = client.post(post, sent)
        self.assertEqual(response.status_code, 303)
        url = response["Location"].split("#")[0]
        thread = resolve(url).kwargs["thread"]
        topic = (*place, thread)
        reply = reverse("discussion_reply", args=topic)
        page = client.get(url)
        fields = editor.DiscussionEditorRoadTests.hidden(self, page, reply)
        self.assertEqual(client.post(reply, fields | {"markdown": "Sunday at ten?"}).status_code, 303)
        scope = dict(credential=member.credential, organism_uuid=lo.organism_id, thread_uuid=thread)
        last = posts.read_thread(**scope)["posts"][-1]
        args = (*topic, last["post_uuid"])
        save = reverse("discussion_edit", args=args)
        fields = editor.DiscussionEditorRoadTests.hidden(self, client.get(reverse("discussion_edit_form", args=args)), save)
        self.assertEqual(client.post(save, fields | {"markdown": "Sunday at eleven?"}).status_code, 303)
        self.assertContains(client.get(url), "Sunday at eleven?")
        self.assertContains(client.get(reverse("discussion_index", args=[place[0]])), sent["title"])
        cards = home_discussions.cards(member.credential)
        self.assertIn(url, [item["url"] for org in cards["organisations"] for group in org["groups"] for item in group["items"]])

    def test_members_who_cannot_write_are_told_why(self):
        from core.models import OrganismMembership
        from tests.test_office_record_services import fixture_membership_state
        lo, founder = ordinary_birth()
        for state in (OrganismMembership.State.RESTRICTED, OrganismMembership.State.SUSPENDED):
            member = add_member(lo)
            fixture_membership_state(lo, founder, member, state)
            page = signed_in(member).get(reverse("board_discussion", args=[lo.organism_id, None]))
            self.assertContains(page, "You can read here.")
            self.assertContains(page, "Your membership permits reading only.")
            self.assertNotContains(page, "Every member can read and write here.")
            writer = signed_in(founder).get(reverse("board_discussion", args=[lo.organism_id, None]))
            self.assertNotContains(writer, "Every member can read and write here.")
            self.assertContains(writer, "You can read and write here.")
            self.assertNotContains(page, "You can read and write here.")
            self.assertNotContains(page, "Members can reply.")
            self.assertNotContains(page, "Start a Topic")

    def test_two_coordinators(self):
        """Two Coordinators can start a private Topic and the remaining one keeps the record without a new start."""
        lo, founder = ordinary_birth()
        org = lo.organism_id
        member = add_member(lo)
        room = reverse("board_discussion", args=[org, None])
        new = reverse("discussion_start_form", args=[org, None])
        self.assertNotContains(signed_in(founder).get(room), "Coordination")
        second, end_first = appoint_second_coordinator(lo, founder)
        client = signed_in(second)
        scope = dict(credential=second.credential, organism_uuid=org)
        category = next(c for c in boards.board_categories(**scope)["categories"] if c["functional_code"] == "COORDINATION")
        self.assertContains(client.get(new), "Coordination")

        def start():
            return posts.start_topic(**scope, request_uuid=uuid4(), category_uuid=category["category_uuid"],
                                     thread_uuid=uuid4(), post_uuid=uuid4(), title="Office handover", markdown="Our notes.")

        thread = start()["thread"]
        url = reverse("discussion_topic", args=[org, None, thread])
        other = signed_in(member)
        for link in [room, new, reverse("discussion_index", args=[org])]:
            page = other.get(link)
            self.assertNotContains(page, "Coordination")
            self.assertNotContains(page, "Office handover")
        self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(other.get(new, {"category": category["category_uuid"]}).status_code, 404)
        _, visible = posts.organisation_discussions(credential=member.credential, organism_uuid=org)
        self.assertEqual(next(r["topic_count"] for r in visible if r["circle_uuid"] is None), 0)
        posts.reply(credential=founder.credential, organism_uuid=org, category_uuid=category["category_uuid"],
                    thread_uuid=thread, request_uuid=uuid4(), post_uuid=uuid4(), markdown="Handover complete.")
        self.assertIn("Office handover", str(home_discussions.cards(founder.credential)))
        end_first()
        self.assertNotIn("Office handover", str(home_discussions.cards(founder.credential)))
        self.assertContains(client.get(url), "Our notes.")
        self.assertNotContains(client.get(new), "Coordination")
        self.assertEqual(signed_in(founder).get(url).status_code, 404)
        with self.assertRaises(boards.DiscussionRefused):
            start()

    def test_the_boards_earlier_coordination(self):
        """A Board's Chair still reads and answers what stands in its Coordination category, and starts nothing there."""
        lo, board, _, chair, coordinator = editor.seated_board(chair_indices=(1,), coordinator_index=2)
        org, circle = lo.organism_id, board.circle_uuid
        scope = dict(credential=chair.credential, organism_uuid=org, circle_uuid=circle)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT c.category_uuid FROM public.disc_categories c JOIN public.core_discboard b USING (board_uuid)
                              WHERE b.circle_id=%s AND c.functional_code='COORDINATION'""", [board.pk])
            category, = cursor.fetchone()
            cursor.execute("SELECT pg_get_functiondef('public.disc_two_coordinators(bigint,bigint,bigint,timestamptz)'::regprocedure)")
            rule, = cursor.fetchone()

        def start():
            return posts.start_topic(**scope, request_uuid=uuid4(), category_uuid=category, thread_uuid=uuid4(),
                                     post_uuid=uuid4(), title="Agenda notes", markdown="Kept on the record.")

        def put(text):
            with connection.cursor() as cursor:
                cursor.execute(text)

        self.addCleanup(put, rule)
        put(rule.replace("count(*)>1", "true OR count(*)>1"))
        thread = start()["thread"]
        put(rule)
        room = reverse("board_discussion", args=[org, circle])
        url = reverse("discussion_topic", args=[org, circle, thread])
        self.assertContains(signed_in(chair).get(room), "Agenda notes")
        self.assertContains(signed_in(chair).get(url), "Kept on the record.")
        posts.reply(**scope, request_uuid=uuid4(), category_uuid=category, thread_uuid=thread, post_uuid=uuid4(), markdown="Answered.")
        self.assertNotContains(signed_in(coordinator).get(room), "Agenda notes")
        with self.assertRaises(boards.DiscussionRefused):
            start()

    def test_earlier_birth(self):
        """Two runs open one missing discussion without replacing it or changing its contents."""
        with patch.object(boards, "ensure_board"):
            lo, founder = ordinary_birth()
        args = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        call_command("open_members_discussions", dry_run=True, stdout=StringIO())
        with self.assertRaises(boards.DiscussionUnavailable):
            boards.board_categories(**args)
        call_command("open_members_discussions", stdout=StringIO())
        board = boards.board_categories(**args)["board"]
        output = StringIO()
        call_command("open_members_discussions", stdout=output)
        self.assertIn("Missing at start: 0", output.getvalue())
        self.assertEqual(boards.board_categories(**args)["board"], board)

    def test_moderation(self):
        """An Organisation Coordinator hides one reply or closes and hides the whole Topic with a recorded reason."""
        lo, founder = ordinary_birth()
        member = add_member(lo)
        org = lo.organism_id
        scope = dict(credential=member.credential, organism_uuid=org)
        category = next(c for c in boards.board_categories(**scope)["categories"] if c["functional_code"] == "DISCUSSION")
        args = scope | {"category_uuid": category["category_uuid"], "thread_uuid": uuid4()}
        opening = posts.start_topic(**args, request_uuid=uuid4(), post_uuid=uuid4(), title="Plans", markdown="A plan")
        reply = posts.reply(**args, request_uuid=uuid4(), post_uuid=uuid4(), markdown="A reply")
        url = reverse("discussion_topic", args=[org, None, opening["thread"]])
        reader, officer = signed_in(member), signed_in(founder)
        self.assertNotContains(reader.get(url), "Hide this Topic")
        self.assertContains(officer.get(url), "Do not repeat the personal detail here.")
        self.assertContains(officer.get(url), "visible to Organisation Coordinators and the author")
        another = signed_in(add_member(lo))
        home = reverse("shell")
        before = database_now()
        for item in (reply, opening):
            action = reverse("hide_member_post", args=[org, opening["thread"], item["post"]])
            fields = editor.DiscussionEditorRoadTests.hidden(self, officer.get(url), action)
            data = fields | {"reason": "Personal details"}
            self.assertEqual(reader.post(action, data).status_code, 404)
            self.assertEqual(officer.post(action, data).status_code, 303)
            self.assertContains(officer.get(url), "Personal details")
            self.assertContains(reader.get(home), "A post of yours was hidden in the Members’ discussion.")
            self.assertContains(reader.get(home), "Reason: Personal details")
            self.assertNotContains(another.get(home), "Personal details")
            from core import home_notices
            notices = [row for row in home_notices.read(member) if row["kind"] == "post_hidden"]
            self.assertEqual(len(notices), 1)
            self.assertEqual(reader.post(reverse("open_notice", args=[notices[0]["notice"]])).status_code, 302)
            self.assertNotContains(reader.get(home), "Reason: Personal details")
            if item == reply:
                self.assertNotContains(reader.get(url), "A reply")
                self.assertContains(reader.get(url), "A plan")
        self.assertEqual(reader.get(url).status_code, 404)
        self.assertTrue(posts.read_thread(**scope, thread_uuid=opening["thread"])["topic"]["closed"])
        history = posts.moderation_history(credential=founder.credential, organism_uuid=org, thread_uuid=opening["thread"])
        self.assertEqual([row["operation"] for row in history], ["HIDE", "CLOSE", "HIDE"])
        after = database_now()
        self.assertTrue(all(before <= row["recorded_at"] <= after for row in history))
