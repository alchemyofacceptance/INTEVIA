"""C1-644 (2) and (3): the home page's cards hold nothing the reader cannot open (privacy and disclosure).

The first classes need no database: they hold the cards' own assembly to the Board and Topic readers' answers.
The last two seat real Boards through the routes other tests use and read the cards for readers inside and outside.
What a reader merely sees (wording, headings, the look of the empty and failure states) is on the use-case sheet.
"""
import ast
import inspect
import sys
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest import mock
from uuid import uuid4

from django.db import transaction
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import home_discussions
from core.models import Circle, CircleParticipation, OrganismMembership
from src.intevia.services import circle_commands, cq, discussion, discussion_posts, elections, member_navigation
from src.intevia.services import organism_membership_service as memberships
from tests import cq_authority_support as seats
from tests import election_support
from tests import test_c1b_departure as departure
from tests import test_discussion_posts as post_support
from tests.s015_0021_support import database_now
from tests.test_law_acts import FIXTURE_BOARD_MINIMUM, add_member, ordinary_birth
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_ballot_reads import open_board_vote
from tests.test_uc2_pages import FIXTURE_HASHERS, activate_trustees

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def waiting_items(cards):
    """Every item "Waiting for you" holds, in order."""
    return [item for group in cards["waiting"] for item in group["items"]]


def discussion_items(cards):
    """Every item "Your discussions" holds, in order."""
    return [item for organisation in cards["organisations"] for group in organisation["groups"] for item in group["items"]]


def waiting_threads(cards, stage=None):
    """The threads "Waiting for you" holds, in order, in one stage's group or in all of them."""
    return [item["thread_uuid"] for group in cards["waiting"] if stage in (None, group["stage"]) for item in group["items"]]


def listed_threads(cards):
    """Every thread either card holds."""
    return set(waiting_threads(cards)) | {item["thread_uuid"] for item in discussion_items(cards)}


def card_counts(cards):
    """The counts each card shows beside its group headings: ("Waiting for you", "Your discussions")."""
    return ([group["count"] for group in cards["waiting"]],
            [group["count"] for organisation in cards["organisations"] for group in organisation["groups"]])


class HomeCardAssemblyTests(SimpleTestCase):
    """The assembly adds nothing to what the Board's own readers return."""

    def setUp(self):
        self.org, self.circle = uuid4(), uuid4()
        self.visible, self.hidden_title, self.unreturned = uuid4(), uuid4(), uuid4()
        self.vote = {"phase": "VOTING", "read_at": NOW, "deadline": NOW + timedelta(days=7),
                     "ballot": {"eligible": 3, "answered": 1, "own_answer": None, "may_answer": True}}
        self.readers = {
            "visible_boards": [{"board_uuid": uuid4(), "organism_uuid": self.org, "circle_uuid": self.circle}],
            "board_categories": {"categories": [{"category_uuid": uuid4()}], "reads_without_board_place": False,
                                 "circle_kind": "GOVERNANCE"},
            "category_topics": [self.topic(self.visible, "Door repair"), self.topic(self.hidden_title, None)],
            "own_thread_ids": {self.visible, self.hidden_title, self.unreturned},
            "board_live_suggestions": {self.visible: "VOTING", self.hidden_title: "VOTING", self.unreturned: "VOTING"},
            # Only the Topic the Board's reader returned with a title has a vote panel to wait on.
            "board_topic_vote": lambda thread_uuid, **_: self.vote if thread_uuid == self.visible else None,
            "member_organisation_name": {"full_name": "Alder Beck Community Trust", "short_label": "Alder Beck"},
        }

    def topic(self, thread, title, kind="SUGGESTION"):
        return {"thread_uuid": thread, "topic_type": kind, "title": title, "created_at": NOW}

    def cards(self, refuse=None):
        """Read the cards; ``refuse`` is (reader name, exception, organisation or None for every organisation)."""
        # Home reads each board at once (discussion_posts.board_topics). The real one runs here, over these readers.
        def reader(name):
            def read(**scope):
                if refuse and refuse[0] == name and refuse[2] in (None, scope.get("organism_uuid")):
                    raise refuse[1]
                answer = self.readers[name]
                return answer(**scope) if callable(answer) else answer
            return read
        patches = [
            mock.patch.object(home_discussions.transaction, "atomic", nullcontext),
            mock.patch.object(discussion_posts, "visible_boards", reader("visible_boards")),
            mock.patch.object(discussion, "_actor", lambda credential: credential),
            mock.patch.object(discussion, "_admitted_board",
                              lambda actor, organism, circle, governance_only: {"organism_uuid": organism}),
            mock.patch.object(discussion, "_listing",
                              lambda actor, board, organism: board | reader("board_categories")(**board)),
            mock.patch.object(discussion_posts, "_topics", lambda actor, board, categories, only=None: {
                category["category_uuid"]: reader("category_topics")(**board) for category in categories}),
            mock.patch.object(discussion_posts, "_own_threads", lambda actor, listing, threads:
                              reader("own_thread_ids")(organism_uuid=listing["organism_uuid"], thread_uuids=threads)),
            mock.patch.object(cq, "board_live_suggestions", reader("board_live_suggestions")),
            mock.patch.object(cq, "board_topic_vote", reader("board_topic_vote")),
            mock.patch.object(member_navigation, "member_organisation_name", reader("member_organisation_name")),
            mock.patch.object(home_discussions, "reverse", lambda name, args: "/" + "/".join(map(str, args))),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return home_discussions.cards(object())

    def test_home_uses_the_same_seated_clarity_total_as_the_topic(self):
        """The new Board count must not shrink on Home merely because someone has a conflict."""
        panel = {"phase": "CLARITY", "board_clarity": True, "deadline": NOW,
                 "count": {"confirmed": 2, "eligible": 3, "board_total": 5},
                 "own_clear": False, "confirm_version": uuid4()}
        state = home_discussions._vote_state(panel)
        self.assertEqual(state["status"], "Clarity · 2 of 5 trustees are clear")
        self.assertTrue(state["waiting"].startswith("2 of 5 trustees are clear"))

    def test_a_circle_topic_is_listed_under_its_circles_name_and_never_waits(self):
        """Outside the Board, Home lists only the reader's own Topics, names the Circle, and reads no vote."""
        self.readers["board_categories"] = dict(self.readers["board_categories"], circle_kind="GENERIC")
        other = uuid4()
        self.readers["category_topics"] = [self.topic(self.visible, "Where we meet", "TOPIC"),
                                           self.topic(other, "Someone else's plan", "SUGGESTION")]
        self.readers["own_thread_ids"] = {self.visible}
        self.readers["board_live_suggestions"] = lambda **_: self.fail("A Circle that is not the Board has no votes to read.")
        named = mock.patch.object(home_discussions, "_circle_names", return_value={self.circle: "River stewards"})
        named.start()
        self.addCleanup(named.stop)
        cards = self.cards()
        self.assertEqual(cards["waiting"], [])
        (organisation,) = cards["organisations"]
        (group,) = organisation["groups"]
        self.assertEqual((group["type"], [(item["title"], item["board"]) for item in group["items"]]),
                         ("TOPIC", [("Where we meet", "River stewards")]))

    def test_only_topics_the_board_reader_returned_with_a_title_are_listed(self):
        """A thread the Board's Topic reader did not return, or returned without its title, is in neither card: no id, no title, no count."""
        cards = self.cards()
        for name, items in (("Waiting for you", waiting_items(cards)), ("Your discussions", discussion_items(cards))):
            with self.subTest(card=name):
                self.assertEqual([item["thread_uuid"] for item in items], [self.visible],
                                 "The card must hold only the Topic the Board's own reader returned with a title.")
                self.assertEqual([item["title"] for item in items], ["Door repair"],
                                 "The card must show only that Topic's title.")
        self.assertEqual(card_counts(cards), ([1], [1]), "Each card's count must cover the one listed Topic and no other.")

    def test_the_contribution_helper_is_asked_only_about_title_admitted_topics(self):
        """The reader's-own-posts helper is given only the Topics the Board's reader returned with a title, never a withheld one."""
        asked = []
        self.readers["own_thread_ids"] = lambda thread_uuids, **_: asked.append(list(thread_uuids)) or set(thread_uuids)
        self.cards()
        self.assertEqual(asked, [[self.visible]],
                         "The helper must be asked once, about the title-admitted Topic and no other thread.")

    def test_a_reader_without_a_board_place_is_not_given_every_suggestion(self):
        """Without a Board place the reader is shown the Topic they took part in and none of the Board's other Suggestions."""
        own_topic = uuid4()
        self.readers["board_categories"]["reads_without_board_place"] = True
        self.readers["category_topics"] = [self.topic(self.visible, "Door repair"), self.topic(own_topic, "My question", "TOPIC")]
        self.readers["own_thread_ids"] = {own_topic}
        cards = self.cards()
        self.assertEqual([item["thread_uuid"] for item in discussion_items(cards)], [own_topic],
                         "Reading a Board on membership alone must list the reader's own Topic and not the Board's Suggestions.")
        self.assertEqual(cards["waiting"], [], "Nothing of that Board may wait on a reader without a place on it.")

    def test_a_preparation_item_waits_only_on_its_author(self):
        """A Suggestion in Preparation is under "Waiting for you" only for its author, and only while "mark prepared" is admitted."""
        self.readers["board_live_suggestions"] = {self.visible: "PREPARATION"}
        panel = {"phase": "PREPARATION", "read_at": NOW, "deadline": NOW + timedelta(days=2),
                 "is_author": True, "confirmation": {"destination": "CLARITY"}}
        self.readers["board_topic_vote"] = panel
        self.assertEqual(waiting_threads(self.cards(), "PREPARATION"), [self.visible],
                         "The control: the author must find their Suggestion waiting to be marked prepared.")
        # An empty preview is what a reader gets when "mark prepared" is not admitted; it is still a mapping.
        for change in ({"is_author": False}, {"confirmation": {}}):
            with self.subTest(change=change):
                self.readers["board_topic_vote"] = panel | change
                cards = self.cards()
                self.assertEqual(waiting_threads(cards), [],
                                 "A Preparation item must not wait on anyone but its author while the act is admitted.")
                self.assertEqual(listed_threads(cards), {self.visible},
                                 "The Suggestion itself stays in \"Your discussions\" for a Board member.")

    def test_order_does_not_follow_a_phase_the_vote_read_withholds(self):
        """Once the vote read withholds its panels, two contributed Suggestions keep start order whatever their phases."""
        older, newer = uuid4(), uuid4()
        self.readers["category_topics"] = [self.topic(older, "Older Suggestion") | {"created_at": NOW - timedelta(days=9)},
                                           self.topic(newer, "Newer Suggestion")]
        self.readers["own_thread_ids"] = {older, newer}
        clarity = {"phase": "CLARITY", "read_at": NOW, "deadline": NOW + timedelta(days=3),
                   "count": {"eligible": 3, "confirmed": 1}, "own_clear": True}
        order = lambda cards: [item["thread_uuid"] for item in discussion_items(cards)]
        self.readers["board_live_suggestions"] = {older: "CLARITY"}
        self.readers["board_topic_vote"] = clarity
        self.assertEqual(order(self.cards()), [older, newer],
                         "The control: while the reader sits on the Board, the Suggestion in Clarity comes first.")
        self.readers["board_categories"]["reads_without_board_place"] = True
        self.readers["board_topic_vote"] = None
        for phases in ({older: "CLARITY"}, {older: "VOTING"}, {newer: "CLARITY"}, {}):
            with self.subTest(phases=phases):
                self.readers["board_live_suggestions"] = phases
                cards = self.cards()
                self.assertEqual(order(cards), [newer, older],
                                 "With the panels withheld the order must be the start order, whatever the phases are.")
                self.assertEqual({(item["stage"], item["live"], item["status"]) for item in discussion_items(cards)},
                                 {(None, False, None)},
                                 "A withheld panel must give no stage, no priority and no status line.")
                self.assertEqual(cards["waiting"], [], "A withheld panel must never wait on the reader.")

    def test_a_vote_no_one_can_answer_says_why_and_never_waits(self):
        """Past its deadline, paused or ended, a vote shows its own line, keeps start order and waits on no one."""
        older, newer = uuid4(), uuid4()
        self.readers["category_topics"] = [self.topic(older, "Older Suggestion") | {"created_at": NOW - timedelta(days=9)},
                                           self.topic(newer, "Newer Suggestion")]
        self.readers["own_thread_ids"] = {older, newer}
        self.readers["board_live_suggestions"] = {older: "VOTING"}
        self.readers["board_topic_vote"] = lambda thread_uuid, **_: vote if thread_uuid == older else None
        order = lambda cards: [item["thread_uuid"] for item in discussion_items(cards)]
        vote = self.vote
        self.assertEqual(order(self.cards()), [older, newer], "The control: an open vote comes first.")
        cases = {
            "Voting closed · Result pending": self.vote | {"read_at": NOW + timedelta(days=8)},
            "Voting paused · Coordinator being restored": self.vote | {"ballot": self.vote["ballot"] | {"recovery": "PAUSED"}},
            "Voting ended · Organisation closed": self.vote | {"ballot": self.vote["ballot"] | {"recovery": "ENDED"}},
        }
        for line, vote in cases.items():
            with self.subTest(line=line):
                cards = self.cards()
                self.assertEqual(order(cards), [newer, older], "A vote no one can answer must not take first place.")
                self.assertEqual([item["status"] for item in discussion_items(cards) if item["thread_uuid"] == older],
                                 [line], "The line must say why the vote cannot be answered (C1-654 (a); capture AC).")
                self.assertEqual(cards["waiting"], [], "A vote no one can answer must never wait on the reader.")

    def test_an_election_takes_no_status_and_never_waits(self):
        """An election's Suggestion is listed by its title with no status line, no priority and nothing waiting."""
        panels = {
            "PREPARATION": {"phase": "PREPARATION", "read_at": NOW, "deadline": NOW + timedelta(days=2),
                            "is_author": True, "confirmation": {"destination": "CLARITY"}},
            "CLARITY": {"phase": "CLARITY", "read_at": NOW, "deadline": NOW + timedelta(days=3),
                        "count": {"eligible": 3, "confirmed": 1}, "own_clear": False, "confirm_version": uuid4()},
        }
        for phase, panel in panels.items():
            self.readers["board_live_suggestions"] = {self.visible: phase}
            self.readers["board_topic_vote"] = panel
            self.assertEqual(waiting_threads(self.cards(), phase), [self.visible],
                             "The control: the same panel without the election mark must wait on the reader.")
            with self.subTest(election=phase):
                self.readers["board_topic_vote"] = panel | {"election": True}
                cards = self.cards()
                item, = discussion_items(cards)
                self.assertEqual((item["thread_uuid"], item["status"], item["stage"], item["live"]),
                                 (self.visible, None, None, False),
                                 "An election must keep its title in \"Your discussions\" with no status and no priority.")
                self.assertEqual(cards["waiting"], [], "An election must never wait on the reader.")

    def test_a_board_that_refuses_the_reader_leaves_the_other_boards_whole(self):
        """When one Board refuses the reader part-way, it leaves no name, address or count, and a readable Board before it is kept in full."""
        refusing_org, refusing_circle = uuid4(), uuid4()
        self.readers["visible_boards"] = [*self.readers["visible_boards"],
                                          {"board_uuid": uuid4(), "organism_uuid": refusing_org, "circle_uuid": refusing_circle}]
        self.readers["member_organisation_name"] = lambda organism_uuid, **_: {
            "full_name": "Refusing Trust" if organism_uuid == refusing_org else "Alder Beck Community Trust", "short_label": ""}
        for name in ("board_categories", "category_topics", "own_thread_ids", "board_live_suggestions", "board_topic_vote"):
            with self.subTest(refusing=name):
                cards = self.cards(refuse=(name, discussion.DiscussionUnavailable(), refusing_org))
                self.assertEqual(([item["thread_uuid"] for item in waiting_items(cards)],
                                  [item["thread_uuid"] for item in discussion_items(cards)], card_counts(cards)),
                                 ([self.visible], [self.visible], ([1], [1])),
                                 "The readable Board must survive in full when a later Board refuses.")
                self.assertEqual([organisation["name"] for organisation in cards["organisations"]], ["Alder Beck Community Trust"],
                                 "The refusing Board's organisation must leave no heading.")
                for mark in ("Refusing Trust", str(refusing_org), str(refusing_circle)):
                    self.assertNotIn(mark, repr(cards), "The refusing Board must leave no name, address or identifier.")

    def test_an_organisation_that_withholds_its_name_contributes_nothing(self):
        """A Board whose organisation does not name itself to the reader leaves no heading, item, address or identifier."""
        self.assertEqual(listed_threads(self.cards()), {self.visible}, "The control: the admitted organisation's Topic is listed.")
        cards = self.cards(refuse=("member_organisation_name", member_navigation.NavigationUnavailable(), None))
        self.assertEqual((cards["waiting"], cards["organisations"]), ([], []),
                         "No heading and no item may stand for an organisation the reader is not admitted to.")
        for mark in (str(self.org), str(self.circle), str(self.visible), "Door repair"):
            self.assertNotIn(mark, repr(cards), "Nothing of that organisation's Board may be left in the cards.")


class HomeCardStatementTests(SimpleTestCase):
    """The phase statement behind the cards, read as text (it needs a database to run)."""

    def test_the_phase_statement_applies_the_open_vote_counts_audience_check(self):
        """The statement that tells the cards a Suggestion's phase applies the same vote-audience check as the Board's open-vote counts."""
        tree = ast.parse(inspect.getsource(cq))
        check = "public.disc_audience(b.organism_id,b.circle_id,%s,cat.access_level,"
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in ("board_live_suggestions", "board_open_vote_counts"):
                texts = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
                found[node.name] = any(check in text and "disc_read_audience" not in text for text in texts if "SELECT" in text)
        self.assertEqual(found, {"board_live_suggestions": True, "board_open_vote_counts": True},
                         "A reader outside the Board's vote audience must be told no Suggestion's phase.")


    def test_the_contribution_statement_looks_only_within_the_topics_it_is_given(self):
        """The statement that finds the reader's own posts is limited to the thread ids its caller passes."""
        tree = ast.parse(inspect.getsource(discussion_posts))
        node, = (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_own_threads")
        statement, = (n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "SELECT" in n.value)
        self.assertIn("AND p.thread_uuid=ANY(%s::uuid[])", " ".join(statement.split()),
                      "The statement must not look at a thread outside the title-admitted list it was given.")
        self.assertEqual(statement.count("%s"), 4, "The statement takes the Board, the reader, the categories and the given threads.")


class HomeCardPageTests(SimpleTestCase):
    """Output escaping in the cards' markup, and the guard around their read (HG capture L of 2 Dec 2026)."""

    def test_titles_and_names_are_escaped(self):
        """A Topic's title and an organisation's name reach the page as text, never as markup, in both cards."""
        item = {"url": "/topic", "title": "<script>alert(1)</script>", "organisation": "<b>Trust</b>", "board": "Board",
                "type_label": "Suggestion", "status": "Clarity · 1 of 3 are clear", "waiting": "You have not confirmed yet",
                "started_at": NOW}
        cards = {"waiting": [{"stage": "CLARITY", "label": "Clarity", "count": 1, "items": [item]}],
                 "waiting_empty": "", "discussions_empty": "",
                 "organisations": [{"name": "<b>Trust</b>", "groups": [{"label": "Suggestions", "count": 1, "items": [item]}]}]}
        markup = render_to_string("core/components/home_discussions.html", {"discussions": cards})
        self.assertNotIn("<script>", markup, "A title must not reach the page as markup.")
        self.assertNotIn("<b>", markup, "An organisation's name must not reach the page as markup.")
        self.assertEqual(markup.count("&lt;script&gt;alert(1)&lt;/script&gt;"), 2,
                         "The title must be shown as its own text, once in each card.")
        self.assertEqual(markup.count("&lt;b&gt;Trust&lt;/b&gt;"), 2,
                         "The organisation's name must be shown as its own text: on the waiting item and as the card's heading.")

    def test_a_failed_read_is_logged_with_its_cause_and_returns_no_cards(self):
        """When the cards cannot be read, the guard gives the page no cards and logs the failure with the exception that caused it."""
        causes = []
        with mock.patch.object(home_discussions.transaction, "atomic", nullcontext), \
             mock.patch.object(home_discussions, "cards", side_effect=RuntimeError("no read")), \
             mock.patch.object(home_discussions.logger, "exception",
                               side_effect=lambda *args, **kwargs: causes.append(sys.exc_info()[1])):
            self.assertIsNone(home_discussions.cards_or_none(object()), "A failed read must give the page no cards.")
        self.assertEqual([(type(cause), str(cause)) for cause in causes], [(RuntimeError, "no read")],
                         "The failure must be logged once, while its own exception is the one being handled.")


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class HomeCardFailureTests(TransactionTestCase):
    """The home page when the cards' read fails in the database."""

    def test_a_failed_cards_read_is_rolled_back_and_the_home_page_is_served(self):
        """A database error inside the cards' read is rolled back to its own start: the page is served and the same connection reads again."""
        case = open_board_vote()
        client = signed_in(case.people[0])
        with transaction.atomic(), \
             mock.patch.object(home_discussions, "cards", side_effect=lambda credential: discussion._rows("SELECT 1/0")), \
             mock.patch.object(home_discussions.logger, "exception") as logged:
            response = client.get(reverse("shell"))
            after = discussion._rows("SELECT 1 AS ok")
        self.assertEqual(response.status_code, 200, "The home page must still be served when the cards cannot be read.")
        self.assertEqual(after, [{"ok": 1}],
                         "After the fallback, a real read on the same connection inside the enclosing transaction must succeed.")
        self.assertEqual(logged.call_count, 1, "The database error must be logged once.")
        self.assertIn('id="home-discussions-unavailable"', response.content.decode(),
                      "The page must carry the fallback in the cards' place.")


class HomeCardPrivacyTests(TransactionTestCase):
    """Both cards, read for real readers of a real Board."""

    def cards(self, person):
        return home_discussions.cards(person.credential)

    def assert_all_open(self, case_scope, person, cards):
        for thread in listed_threads(cards):
            detail = discussion_posts.read_thread(**(case_scope | {"credential": person.credential, "thread_uuid": thread}))
            self.assertIsNotNone(detail["topic"]["title"], "Every listed Topic must open for this reader with its title.")

    def assert_nothing_of(self, cards, *marks):
        """Neither card holds an item, a heading or any of the given names, addresses and identifiers."""
        self.assertEqual((cards["waiting"], cards["organisations"]), ([], []),
                         "Neither card may hold an item or an organisation's heading.")
        for mark in marks:
            self.assertNotIn(str(mark), repr(cards), "Neither card may hold this name, address or identifier.")

    def resigned_trustee_with_a_topic(self):
        """A Board of three; one trustee starts a Topic, another a Suggestion; then the first one's Board place ends."""
        owner, founder = ordinary_birth(offering_choice="FREE", board_seats=4, board_minimum=None)
        notice = election_support.provision(founder, owner, {}, board_minimum=FIXTURE_BOARD_MINIMUM,
                                            resignations={"Leaving office": {"place": "trustee-3", "effect": "ON_NOTICE"}})
        board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        trustees = [seats.seat_trustee(owner, founder, board, number) for number in range(1, 4)]
        activate_trustees({"organism_uuid": owner.organism_id, "credential": founder.credential}, board)
        author, leaving = trustees[0], trustees[-1]
        board_scope = {"organism_uuid": owner.organism_id, "circle_uuid": board.circle_uuid}
        category, = (row for row in discussion.board_categories(**board_scope, credential=author.credential)["categories"]
                     if row["functional_code"] == "DISCUSSION")
        suggestion, own_topic = uuid4(), uuid4()
        discussion_posts.start_topic(**board_scope, credential=author.credential, category_uuid=category["category_uuid"],
                                     thread_uuid=suggestion, post_uuid=uuid4(), request_uuid=uuid4(), topic_type="SUGGESTION",
                                     title="Community room", markdown="Discuss the repair.")
        discussion_posts.start_topic(**board_scope, credential=leaving.credential, category_uuid=category["category_uuid"],
                                     thread_uuid=own_topic, post_uuid=uuid4(), request_uuid=uuid4(), topic_type="TOPIC",
                                     title="Key holders", markdown="Who holds the keys?")
        self.assertEqual(listed_threads(self.cards(leaving)), {suggestion, own_topic},
                         "The control: while seated, the trustee's cards hold every Suggestion of the Board and their own Topic.")
        place = CircleParticipation.objects.get(circle=board, membership__identity=leaving)
        elections.resign_board_place(organism_uuid=owner.organism_id, credential=leaving.credential,
                                     participation_uuid=place.participation_uuid, provision="Leaving office",
                                     request_uuid=uuid4(), **notice)
        return owner, board_scope, author, leaving, suggestion, own_topic

    def test_trustees_see_the_open_vote_and_outsiders_see_nothing(self):
        """A Board's open vote is on its trustees' cards and leaves no item, heading or identifier on a member's or a stranger's."""
        case = open_board_vote()
        board_scope = {key: case.scope[key] for key in ("organism_uuid", "circle_uuid")}
        for trustee in case.people:
            cards = self.cards(trustee)
            self.assertEqual(listed_threads(cards), {case.thread}, "A trustee's cards must hold the Board's Suggestion.")
            self.assertEqual(waiting_threads(cards, "VOTING"), [case.thread],
                             "The control: a trustee who has not answered must find this vote waiting.")
            self.assert_all_open(board_scope, trustee, cards)
        marks = (case.thread, board_scope["organism_uuid"], board_scope["circle_uuid"])
        self.assert_nothing_of(self.cards(add_member(case.owner)), *marks)
        _, stranger = ordinary_birth()
        self.assert_nothing_of(self.cards(stranger), *marks)
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The contribution statement must refuse a stranger."):
            discussion_posts.own_thread_ids(**board_scope, credential=stranger.credential, thread_uuids=[case.thread])
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The phase statement must refuse a stranger."):
            cq.board_live_suggestions(**board_scope, credential=stranger.credential)

    def test_a_member_without_a_board_place_is_told_no_phase(self):
        """A member who only reads the Board is told no Suggestion's phase, while a trustee is told the open vote's."""
        case = open_board_vote()
        board_scope = {key: case.scope[key] for key in ("organism_uuid", "circle_uuid")}
        self.assertEqual(cq.board_live_suggestions(**board_scope, credential=case.people[0].credential),
                         {case.thread: "VOTING"}, "The control: a trustee must be told the open vote's phase.")
        member = add_member(case.owner)
        listing = discussion.board_categories(**board_scope, credential=member.credential, governance_only=True)
        self.assertTrue(listing["reads_without_board_place"] and listing["categories"],
                        "The control: the member must be able to read the Board without a place on it.")
        self.assertEqual(cq.board_live_suggestions(**board_scope, credential=member.credential), {},
                         "A reader outside the Board's vote audience must be told no Suggestion's phase.")

    def test_a_suggestion_in_preparation_waits_only_on_its_author(self):
        """A Suggestion put forward and not yet marked prepared waits on its author and on no other trustee."""
        owner, scope, people, board = seats.ordinary(3, board=True)
        founder, author, other = people
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(), changes={"enabled": True, "clarity_stage": False})
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        seats.appoint_board_coordinator(owner, board, founder, author)
        support = post_support.DiscussionPostTests()
        args = support.board(owner, author, board)
        topic = support.start(args, topic_type="SUGGESTION", markdown="Approve one payment.")
        cq.put_forward(**(support.read_args(args) | {"thread_uuid": topic["thread"]}), request_uuid=uuid4(),
                       version_uuid=topic["version"])
        self.assertEqual(waiting_threads(self.cards(author), "PREPARATION"), [topic["thread"]],
                         "The control: the author must find their Suggestion waiting to be marked prepared.")
        for trustee in (founder, other):
            cards = self.cards(trustee)
            self.assertEqual(waiting_threads(cards), [], "A Suggestion in Preparation must wait on its author only.")
            self.assertEqual(listed_threads(cards), {topic["thread"]},
                             "The other trustees still find the Suggestion under \"Your discussions\".")

    def test_a_trustee_who_resigns_the_board_keeps_only_their_own_topic(self):
        """After a trustee's Board place ends, the Board's Suggestions leave their cards and the Topic they started stays."""
        owner, board_scope, author, leaving, suggestion, own_topic = self.resigned_trustee_with_a_topic()
        cards = self.cards(leaving)
        self.assertEqual(listed_threads(cards), {own_topic},
                         "Once the place has ended, only the Topic the former trustee took part in may remain (capture L).")
        self.assertNotIn(str(suggestion), repr(cards), "The Board's Suggestion must leave no address or identifier.")
        own = lambda threads: discussion_posts.own_thread_ids(**board_scope, credential=leaving.credential, thread_uuids=threads)
        self.assertEqual((own([own_topic, suggestion]), own([suggestion]), own([])), ({own_topic}, set(), set()),
                         "The contribution statement must answer only within the Topics it is given.")
        self.assertEqual(listed_threads(self.cards(author)), {suggestion},
                         "The control: the seated author's cards still hold the Board's Suggestion.")

    def test_a_contributor_who_leaves_the_organisation_is_shown_nothing(self):
        """After a contributor's membership ends, their own Topic's title, address and count leave both cards and both statements refuse them."""
        owner, board_scope, author, leaving, suggestion, own_topic = self.resigned_trustee_with_a_topic()
        before = self.cards(leaving)
        self.assertEqual(([item["title"] for item in discussion_items(before)], card_counts(before)[1]), (["Key holders"], [1]),
                         "The control: before leaving, the contributor's own Topic is listed by its title and counted.")
        membership = OrganismMembership.objects.get(living_organism=owner, identity=leaving)
        service = memberships.OrganismMembershipService(authority=seats.authority(), clock=database_now)
        service.leave_organism(departure.DepartureTests().command(membership))
        self.assert_nothing_of(self.cards(leaving), "Key holders", own_topic, suggestion,
                               board_scope["organism_uuid"], board_scope["circle_uuid"])
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The contribution statement must refuse a former member."):
            discussion_posts.own_thread_ids(**board_scope, credential=leaving.credential, thread_uuids=[own_topic])
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The phase statement must refuse a former member."):
            cq.board_live_suggestions(**board_scope, credential=leaving.credential)

    def test_a_member_who_leaves_the_organisation_is_refused_by_both_statements(self):
        """After a member's membership ends, both statements behind the cards refuse them and both cards are empty."""
        case = open_board_vote()
        reader = add_member(case.owner)
        membership = OrganismMembership.objects.get(living_organism=case.owner, identity=reader)
        service = memberships.OrganismMembershipService(authority=seats.authority(), clock=database_now)
        service.leave_organism(departure.DepartureTests().command(membership))
        board_scope = {key: case.scope[key] for key in ("organism_uuid", "circle_uuid")}
        self.assert_nothing_of(self.cards(reader), case.thread, board_scope["organism_uuid"], board_scope["circle_uuid"])
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The contribution statement must refuse a former member."):
            discussion_posts.own_thread_ids(**board_scope, credential=reader.credential, thread_uuids=[case.thread])
        with self.assertRaises(discussion.DiscussionUnavailable, msg="The phase statement must refuse a former member."):
            cq.board_live_suggestions(**board_scope, credential=reader.credential)
