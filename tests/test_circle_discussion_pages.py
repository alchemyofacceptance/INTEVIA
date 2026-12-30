"""The discussion pages take any Circle; outside the Board they show no voting and none of the Board's words."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import discussion as disc
from src.intevia.services import discussion_posts as posts
from tests import discussion_support
from tests import test_law_acts as fixtures
from tests.test_uc1_office_page import signed_in

BOARD_WORDS = ("Board discussion", "Board votes", "Board members", "Board Chair", "Board Coordinator")


@override_settings(ALLOWED_HOSTS=["testserver"])
class CircleDiscussionPageTests(TransactionTestCase):
    def setUp(self):
        self.lo, self.owner = fixtures.ordinary_birth()
        self.circle, self.member = discussion_support.independent_circle(self.lo, self.owner, name="River stewards",
                                                                         short_label="River")
        self.kwargs = {"org": self.lo.organism_id, "circle": self.circle.circle_uuid}
        self.args = {"credential": self.member.credential, "organism_uuid": self.lo.organism_id,
                     "circle_uuid": self.circle.circle_uuid}
        category = next(c for c in disc.board_categories(**self.args)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        self.args["category_uuid"] = self.category = category["category_uuid"]

    def start(self, **changes):
        return posts.start_topic(**(self.args | {"thread_uuid": uuid4(), "post_uuid": uuid4(), "request_uuid": uuid4(),
                                                 "title": "Where we meet", "markdown": "By the weir."} | changes))

    def plain(self, reply):
        for words in BOARD_WORDS:
            self.assertNotContains(reply, words)

    def test_a_circle_member_reads_the_discussion_a_topic_and_the_start_form(self):
        """The three pages open for a Circle member, name the Circle's discussion and offer no Suggestion."""
        client = signed_in(self.member)
        topic = self.start()
        index = client.get(reverse("board_discussion", kwargs=self.kwargs))
        self.assertContains(index, '<h1 class="page-title record-heading">Circle discussion</h1>', html=True)
        self.assertContains(index, "Where we meet")
        self.assertContains(index, "Start a Topic")
        self.assertFalse(index.context["governance_board"])
        self.plain(index)
        page = client.get(reverse("discussion_topic", kwargs=self.kwargs | {"thread": topic["thread"]}))
        self.assertContains(page, "By the weir.")
        self.assertContains(page, "Reply to this Topic")
        self.assertContains(page, "Back to Circle discussion")
        self.plain(page)
        form = client.get(reverse("discussion_start_form", kwargs=self.kwargs), {"category": str(self.category)})
        self.assertEqual(form.status_code, 200)
        self.assertEqual([value for value, _ in form.context["types"]], ["TOPIC", "QUESTION"],
                         "A Suggestion leads to a vote, and votes are the Board's alone for now.")
        self.plain(form)

    def test_a_suggestion_in_a_circle_shows_no_voting_control(self):
        """If a Suggestion reaches a Circle's discussion by another road, its page is a plain Topic page."""
        try:
            topic = self.start(topic_type="SUGGESTION", title="A plan")
        except disc.DiscussionRefused:
            self.skipTest("The service itself refuses a Suggestion outside the Board.")
        page = signed_in(self.member).get(reverse("discussion_topic", kwargs=self.kwargs | {"thread": topic["thread"]}))
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context.get("vote"))
        self.plain(page)

    def test_a_member_outside_the_circle_gets_the_unavailable_page(self):
        """Only the Circle's members reach its pages; everyone else gets the page the Board's addresses give."""
        topic = self.start()
        for person in (fixtures.add_member(self.lo), self.owner):
            client = signed_in(person)
            for url in (reverse("board_discussion", kwargs=self.kwargs),
                        reverse("discussion_topic", kwargs=self.kwargs | {"thread": topic["thread"]}),
                        reverse("discussion_start_form", kwargs=self.kwargs)):
                self.assertEqual(client.get(url).status_code, 404, url)

    def test_the_circle_page_links_to_its_discussion_for_its_members_alone(self):
        """A Circle member's Circle page links to the discussion; a member outside the Circle sees no link."""
        page, index = reverse("circle_page", kwargs=self.kwargs), reverse("board_discussion", kwargs=self.kwargs)
        inside = signed_in(self.member).get(page)
        self.assertContains(inside, reverse("discussion_start_form", kwargs=self.kwargs))
        self.assertNotContains(inside, "Open the discussion")
        self.assertContains(inside, "Circle discussion")
        self.assertContains(inside, "Nobody has started a Topic yet.")
        self.plain(inside)
        topic = self.start()
        populated = signed_in(self.member).get(page)
        self.assertContains(populated, "1 Topic.")
        self.assertContains(populated, index)
        self.assertContains(populated, reverse("discussion_topic", kwargs=self.kwargs | {"thread": topic["thread"]}))
        self.assertContains(populated, "Where we meet")
        form = signed_in(self.member).get(reverse("discussion_start_form", kwargs=self.kwargs))
        self.assertEqual(form.status_code, 200)
        self.assertCountEqual([c["category_uuid"] for c in form.context["categories"]],
                              [c["category_uuid"] for c in disc.board_categories(**{k: v for k, v in self.args.items()
                               if k != "category_uuid"})["categories"] if c["can_start_topic"]])
        outside = signed_in(fixtures.add_member(self.lo)).get(page)
        self.assertNotContains(outside, index)
