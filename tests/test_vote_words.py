"""Direction 375: a vote whose post holds INTEVIA's record is read to a person as a sentence."""

import json
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse

from core import models, support, vote_words
from src.intevia.services import (circle_commands, cq, discussion, discussion_posts, law_acts,
                                  member_navigation)
from tests import cq_settings_support as motions, election_support as fx, s015_0021_support, test_law_acts as laws
from tests import (committee_support, test_board_floor, test_circle_committee_dormancy, test_committees,
                   test_cq_settings_authority, test_education_course_visibility, test_election_proposal)
from tests.circle_reason_support import REASON
from tests.test_f0_ui import Markup
from tests.test_law_records import Document
from tests.test_uc1_office_page import signed_in

DATA = "&quot;organism&quot;"


def borrow(source):
    """A class's helpers without its tests, so that one flow can be read again here."""
    held = {name: value for name, value in vars(source).items()
            if not name.startswith(("test_", "__")) and name not in ("_classSetupFailed", "_class_cleanups")}
    return type("Borrowed" + source.__name__, (TransactionTestCase,), held)


def recorded(kind):
    """The latest vote of a kind: its Topic, its opening words, its author and its Circle."""
    with connection.cursor() as cursor:
        cursor.execute("""SELECT i.thread_uuid,i.actor_id,o.organism_id,c.circle_uuid FROM public.core_cqact i
            JOIN public.core_livingorganism o ON o.id=i.organism_id
            JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
            LEFT JOIN public.core_circle c ON c.id=b.circle_id
            WHERE i.operation='INITIATE' AND i.request->'attachment'->>'kind'=%s
            ORDER BY i.ordinal DESC LIMIT 1""", [kind])
        return cursor.fetchone()


def open_page(case, kind):
    thread, actor, org, circle = recorded(kind)
    person = models.Identity.objects.get(pk=actor)
    response = signed_in(person).get(reverse("discussion_topic", args=(org, circle, thread)))
    case.assertEqual(response.status_code, 200)
    return response.content.decode()


def organisation_name(scope):
    return member_navigation.member_navigation(**scope, include_offices=False)["organisation"]["full_name"]


def words(case, kind):
    """The sentence a reader would be given, where no page address leads to the deciding body's own Topic."""
    thread, actor, org, _circle = recorded(kind)
    found = vote_words.attached(thread)
    return vote_words.shown(found, found["text"], models.Identity.objects.get(pk=actor).credential, org)


def law(body, value):
    """A clause's rule on how many must take part, as the settings hold it."""
    return {"provision": "13", "body": body, "setting": "CQPT", "stage": "VOTE", "decision": "ALL_DECISIONS",
            "value": value}


class SettingsWordsTests(borrow(test_election_proposal.OneProposalTests)):
    def test_a_settings_vote_is_read_as_a_sentence(self):
        """A proposal to keep votes open for five days is read as a sentence naming the organisation and the change."""
        self.begin(seated=True, leaves=False)
        scope = {"credential": self.founder.credential, "organism_uuid": self.lo.organism_id}
        current = cq.settings(**scope)["version"]
        proposal = cq.settings_attachment(organism_uuid=self.lo.organism_id,
                                          predecessor=str(current) if current else None, changes={"vote_days": 5})
        # The members decide settings, so the Topic is theirs, on the board that belongs to no Circle.
        journey, _, topic = self.topic(scope, title="Keep votes open for five days", markdown=proposal["text"])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"], attachment=proposal)
        self.assertEqual(words(self, "SETTINGS"),
                         f"Change how {organisation_name(scope)} votes.\n\nA vote stays open for up to 5 days.")


    def test_the_service_refuses_an_edit_of_a_votes_own_record(self):
        """An attempt to edit the opening post of the tested settings vote is refused with the vote-words code."""
        self.begin(seated=True, leaves=False)
        scope = {"credential": self.founder.credential, "organism_uuid": self.lo.organism_id}
        current = cq.settings(**scope)["version"]
        proposal = cq.settings_attachment(organism_uuid=self.lo.organism_id,
                                          predecessor=str(current) if current else None, changes={"vote_days": 5})
        journey, _, topic = self.topic(scope, title="Keep votes open for five days", markdown=proposal["text"])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"], attachment=proposal)
        thread = journey["thread_uuid"]
        detail = discussion_posts.read_thread(**scope, thread_uuid=thread)
        post = detail["posts"][0]
        with self.assertRaises(discussion.DiscussionRefused) as refused:
            discussion_posts.edit_post(**scope, category_uuid=detail["topic"]["category_uuid"], thread_uuid=thread,
                post_uuid=post["post_uuid"], predecessor=post["version_uuid"], request_uuid=uuid4(),
                markdown="Keep votes open for longer.")
        self.assertEqual(refused.exception.code, "VOTE_WORDS")


class SettingsEffectTests(borrow(test_cq_settings_authority.CQSettingsAuthorityTests)):
    """Direction 400: the sentence, the edit and the quotation, each beside what the database does."""

    def prepared(self, text=None):
        _, scope, _, version = self.setup_board(3)
        proposal = cq.settings_attachment(organism_uuid=scope["organism_uuid"], predecessor=version,
                                          changes={"vote_days": 5})
        journey, category, topic = self.topic(scope, markdown=proposal["text"] if text is None else text)
        post = discussion_posts.read_thread(**journey)["posts"][0]

        def start():
            cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4(), attachment=proposal)
        return journey, category, post, start

    def edit(self, journey, category, post):
        discussion_posts.edit_post(**journey, category_uuid=category, post_uuid=post["post_uuid"],
                                   predecessor=post["version_uuid"], request_uuid=uuid4(), markdown="My amended words.")

    def test_an_author_can_edit_an_opening_that_only_begins_like_a_record(self):
        """189. An author's opening consisting of one brace can still be edited after the vote starts."""
        journey, category, post, start = self.prepared("{")
        start()
        self.edit(journey, category, post)
        self.assertEqual(discussion_posts.read_thread(**journey)["posts"][0]["markdown"], "My amended words.")

    def test_only_a_quotation_of_the_opening_is_put_in_words(self):
        """189. A quote of the opening shows its translated words; a quote of a reply keeps the copied record, and that reply can be edited."""
        journey, category, post, start = self.prepared()
        start()

        def reply(text, quote):
            return discussion_posts.reply(**journey, category_uuid=category, request_uuid=uuid4(), post_uuid=uuid4(),
                                          markdown=text, quote_version=quote)
        copy = reply(post["markdown"], post["version_uuid"])
        reply("A quotation of the reply", copy["version"])
        context = discussion_posts.read_thread(**journey)
        vote_words.put_on_topic(context, vote_words.attached(journey["thread_uuid"]), journey["credential"],
                                journey["organism_uuid"])
        first, second, third = context["posts"]
        self.assertIn("5 days", first["markdown"])
        self.assertEqual(second["quoted_markdown"], first["markdown"])
        self.assertEqual(third["quoted_markdown"], post["markdown"])
        self.edit(journey, category, second)

    def test_an_edit_cannot_cross_the_start_of_the_vote(self):
        """190. If the vote starts during an edit, the edit is refused and the opening keeps its original version."""
        journey, category, post, start = self.prepared()
        command = discussion_posts._command

        def between(**kwargs):
            start()
            return command(**kwargs)
        with patch.object(discussion_posts, "_command", side_effect=between):
            with self.assertRaises(discussion.DiscussionRefused) as held:
                self.edit(journey, category, post)
        self.assertEqual(held.exception.code, "VOTE_WORDS")
        self.assertEqual(discussion_posts.read_thread(**journey)["posts"][0]["version_uuid"], post["version_uuid"])
        self.assertTrue(vote_words.attached(journey["thread_uuid"]))

    def test_a_change_of_part_of_a_rule_is_said_whole(self):
        """193. A partial change shows the tested duration, quorum and fraction before and after the vote, and the changed values are applied."""
        previous = {"quorum_form": "ABSOLUTE", "quorum_value": 3, "threshold": "FRACTION",
                    "numerator": 2, "denominator": 3}
        _, scope, people, version = self.setup_board(3, changes=previous)
        delta = {"quorum_value": 4, "numerator": 3, "denominator": 4, "vote_days": 5}
        journey, wording = motions.propose(self, scope, delta, version)
        found = vote_words.attached(journey["thread_uuid"])
        read = vote_words.sentence(found, scope["credential"], scope["organism_uuid"])
        motions.settle(journey, motions.open_motion(journey, wording, people), people)
        values = cq.settings(**scope)["settings"]
        self.assertEqual({key: values[key] for key in delta}, delta)
        self.assertEqual(read, vote_words.sentence(found, scope["credential"], scope["organism_uuid"]))
        for said in ("5 days", "at least 4 people", "at least three quarters"):
            self.assertIn(said, read)

    def test_a_later_change_of_reporting_says_when_it_begins(self):
        """196. For the tested reporting change, the sentence gives the date and time at which the database changes to named results."""
        lo, scope, people, version = self.setup_board(3, beta=True, changes={"reporting": "TOTALS_ONLY"})
        start = (s015_0021_support.database_now() + timedelta(days=40)).replace(microsecond=0)
        journey, wording = motions.propose(self, scope, {"reporting": "NAMED"}, version, reporting_effective_from=start)
        read = vote_words.sentence(vote_words.attached(journey["thread_uuid"]), scope["credential"], scope["organism_uuid"])
        result = motions.settle(journey, motions.open_motion(journey, wording, people), people)
        self.assertEqual(result["disposition"], "APPLIED")
        with connection.cursor() as cursor:
            for when, expected in ((start - timedelta(seconds=1), "TOTALS_ONLY"), (start, "NAMED")):
                cursor.execute("SELECT public.cq_reporting_at(%s,%s)->>'value'", [lo.pk, when])
                self.assertEqual(cursor.fetchone()[0], expected)
        self.assertEqual(read.split("\n\n")[-1],
                         f"From {start.day} {start:%B %Y}, {start:%H:%M} UTC, results show who voted which way.")

    def test_removing_a_circles_reporting_rule_leaves_the_constitution_first(self):
        """197. Removing the Circle's own reporting rule leaves the tested constitutional rule in force; the sentence acknowledges the constitution."""
        lo, founder, scope = self.owner(beta=True)
        circle = circle_commands.form(**scope, circle_uuid=uuid4(), kind="GENERIC", purpose="Reserves",
                                      name="Reserves Circle", short_label="Reserves", request_uuid=uuid4())
        local = scope | {"circle_uuid": circle.circle_uuid}
        doc = Document(founder)
        clause = doc.service.create_successor_version(identity=doc.author, resource_id=doc.name,
            content="[#1] The Reserves Circle reports named participation.", evidence_reference="reserves:reporting")
        doc.transition("publish_library_resource")
        article = replace(laws.adoption(lo, doc, "ARTICLE"), version=clause.version_number)
        law_acts.OrganismLawService().adopt_law(laws.command(founder, article))
        initial = self.configure(scope, {"enabled": True, "clarity_stage": False, "reporting": "TOTALS_ONLY"})
        voters = [founder, laws.add_member(lo), laws.add_member(lo)]
        for voter in voters[1:]:
            membership = models.OrganismMembership.objects.get(living_organism=lo, identity=voter)
            asked = circle_commands.request_place(**(local | {"credential": voter.credential}),
                membership_uuid=membership.membership_uuid, request_uuid=uuid4(), join_message=REASON,
                consent="Serve on the reserves Circle")
            circle_commands.admit(**local, request_uuid=asked.request_uuid)
        change, wording = self.reporting_motion(local, "NAMED")
        motions.settle(change, motions.open_motion(change, wording, voters), voters)
        version = cq.settings(**local)["local_version"]
        self.configure(scope, {"provisions": [
            {"binding": str(article.proposal), "version": clause.pk, "provision": "1", "body": str(circle.circle_uuid),
             "decision": "ALL_DECISIONS", "stage": "VOTE", "denominator": "Eligible Reserves Circle members",
             "setting": "REPORTING", "value": {"reporting": "NAMED"}}]}, initial)
        journey, wording = self.reporting_motion(local, "INHERIT", version)
        read = vote_words.sentence(vote_words.attached(journey["thread_uuid"]), founder.credential, lo.organism_id)
        result = motions.settle(journey, motions.open_motion(journey, wording, voters), voters)
        self.assertEqual(result["disposition"], "APPLIED")
        self.assertEqual(cq.settings(**scope)["settings"]["reporting"], "TOTALS_ONLY")
        self.assertEqual(cq.settings(**local)["settings"]["reporting"], "NAMED")
        with self.subTest(circle="Reserves Circle"):
            self.assertEqual(read, "Remove the Reserves Circle's own rule on what results show.\n\n"
                             f"Its results then follow the setting of {organisation_name(scope)}, unless the constitution says otherwise.")
        with self.subTest(circle="Nominations and Elections"):
            self.assertEqual(vote_words._reporting({"reporting": "INHERIT"}, "River Trust", "Nominations and Elections"),
                             "Remove Nominations and Elections' own rule on what results show.\n\n"
                             "Its results then follow the setting of River Trust, unless the constitution says otherwise.")


class CircleWordsTests(borrow(test_education_course_visibility.VisibilityTests)):
    def test_a_course_visibility_vote_is_read_as_a_sentence(self):
        """The Course visibility Topic shows the complete Circle and audience decision without its stored proposal text."""
        self.prepare(True)
        journey, _ = self.propose(self.local)
        found = vote_words.attached(journey["thread_uuid"])
        html = open_page(self, "CIRCLE_COURSE_VISIBILITY")
        from html import escape
        navigation = member_navigation.member_navigation(**self.general, include_offices=False)
        circle_name = next(row["full_name"] for row in navigation["circles"] if row["circle_uuid"] == self.owner.circle_uuid)
        decision = f"Show the released Courses of {circle_name} to all members of {organisation_name(self.local)}."
        self.assertIn(escape(decision), html)
        self.assertNotIn(escape(found["text"]), html)
        self.assertNotIn(DATA, html)

    def test_a_circle_reporting_vote_is_read_as_a_sentence(self):
        """The tested Circle reporting Topic says results show totals only and does not show the tested record prefix."""
        self.prepare(True)
        proposal = cq.circle_reporting_attachment(organism_uuid=self.lo.organism_id,
            circle_uuid=self.owner.circle_uuid, predecessor=None, reporting="TOTALS_ONLY")
        journey, _, topic = self.topic(self.local, title="Choose what results show", markdown=proposal["text"])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"], attachment=proposal)
        html = open_page(self, "CIRCLE_REPORTING")
        self.assertIn("show totals only.", html)
        self.assertNotIn(DATA, html)

    def test_the_topic_says_what_the_vote_does_beside_a_motion_in_other_words(self):
        """191. A motion and the start of the recorded Course visibility change appear together; the submitted change is applied."""
        self.prepare(True)
        voters = self.voters()
        proposal = cq.circle_course_visibility_attachment(organism_uuid=self.lo.organism_id,
            circle_uuid=self.owner.circle_uuid, predecessor=None, choice="ON")
        text = "Keep all courses for this Circle alone."
        journey, _, post = self.topic(self.local, title="Choose access", markdown=text)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=post["version"], attachment=proposal)
        page = signed_in(self.actor).get(reverse("discussion_topic", args=(
            self.lo.organism_id, self.owner.circle_uuid, journey["thread_uuid"])))
        for words_shown in (text, "What this vote decides", "Show the released Courses of "):
            self.assertContains(page, words_shown)
        self.assertEqual(discussion_posts.read_thread(**journey)["posts"][0]["markdown"], text)
        result = motions.settle(journey, motions.open_motion(journey, post["version"], voters), voters)
        self.assertEqual(result["disposition"], "APPLIED")
        self.assertEqual(cq.circle_course_visibility(**self.local)["choice"], "ON")

    def test_a_rule_for_all_boards_names_the_circles_that_it_governs(self):
        """195. The database selects the tested clause for an ordinary Circle; the sentence names the Board, members and Circles."""
        self.prepare(True)
        journey, _, _ = self.topic(self.local)
        change = {"provisions": [law("ALL_BOARDS", {"quorum_form": "ABSOLUTE", "quorum_value": 5,
                                                    "waive_minimum": False})]}
        board = discussion._board_id(self.lo.organism_id, self.owner.circle_uuid)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.cq_applicable(%s::jsonb,%s,%s,'VOTE')->0->>'provision'",
                           [json.dumps(change), board, journey["thread_uuid"]])
            self.assertEqual(cursor.fetchone()[0], "13")
        read = vote_words._settings({"changes": change}, "River")
        for body in ("the Board votes", "the members vote", "a Circle votes"):
            self.assertIn(f"When {body} in Discussion", read)


class BoardWordsTests(borrow(test_board_floor.BoardFloorTests)):
    def decided(self, restore):
        flow = test_board_floor.BoardFloorTests
        original = self.inherit, self.refused
        # The flow is followed only as far as its two votes; the platform floor it goes on to test is not ours.
        self.inherit = self.refused = lambda *args, **kwargs: None
        root = test_board_floor.root_genesis
        kept = root.execute
        root.execute = lambda *args, **kwargs: None
        try:
            flow.test_restoration_reports_the_floor(self)
        finally:
            root.execute = kept
            self.inherit, self.refused = original

    def test_a_stand_down_vote_is_read_as_a_sentence(self):
        """The tested stand-down record is read as words beginning 'Stand down the Board of'."""
        self.decided(False)
        read = words(self, "BOARD_STAND_DOWN")
        self.assertTrue(read.startswith("Stand down the Board of "), read)

    def test_a_restoration_vote_is_read_as_a_sentence(self):
        """The tested restoration record is read as words beginning 'Restore the Board of'."""
        self.decided(True)
        read = words(self, "BOARD_RESTORE")
        self.assertTrue(read.startswith("Restore the Board of "), read)


class CommitteeWordsTests(borrow(test_committees.CommitteeTests)):
    def test_a_committee_vote_is_read_as_a_sentence(self):
        """The tested committee record yields readable words without an opening brace; its Topic shows their first part and not the tested record prefix."""
        test_committees.CommitteeTests.test_task_completion_ends_delegation_and_preserves_history(self)
        read = words(self, "COMMITTEE")
        self.assertNotEqual(read, vote_words.UNREADABLE)
        self.assertNotIn("{", read)
        html = open_page(self, "COMMITTEE")
        self.assertNotIn(DATA, html)
        self.assertIn(read.split(":")[0], html)


class CommitteeEffectTests(TransactionTestCase):
    """Direction 400: a committee's act, put to the vote on the Board's own Discussion or on the committee's."""

    def committee(self):
        case = test_circle_committee_dormancy.CircleCommitteeDormancyTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        circle, binding = case.form_mandate()
        return case, circle, binding

    def chair(self):
        """The Board's own vote to make a member the Chair of a committee that has lost its Chair."""
        case, circle, binding = self.committee()
        case.lose_chair(circle)
        return case, committee_support.step(case.board, binding, "FILL_CHAIR", person=str(case.member.identity_id),
                                            assignment=str(uuid4()))

    def test_the_boards_own_discussion_shows_the_name_that_the_board_keeps(self):
        """192. The Board's Topic renders its kept name; the unattached proposal is read as 'Former member'."""
        case, proposal = self.chair()
        journey = committee_support.start(case, case.board, proposal)
        asked = support.ask_removal(case.member, key=uuid4())
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [case.member.pk])
        models.Identity.objects.filter(pk=case.member.pk).update(display_name="")
        models.KeptName.objects.create(identity=case.member, living_organism=case.lo, name="Ellen Ash",
                                       request=asked, at=support._now())
        for found, name in ((proposal, "Former member"), (vote_words.attached(journey["thread_uuid"]), "Ellen Ash")):
            self.assertIn(f"Make {name} the Chair",
                          vote_words.sentence(found, case.founder.credential, case.lo.organism_id))
        page = signed_in(case.founder).get(reverse("discussion_topic", args=(
            case.lo.organism_id, case.board["circle_uuid"], journey["thread_uuid"])))
        self.assertContains(page, "Make Ellen Ash the Chair of Nominations and Elections.")

    def test_a_boards_result_says_what_the_proposal_would_do_beside_the_motion(self):
        """191. The tested Topic and qualified result show the motion and the full named committee Chair decision."""
        case, proposal = self.chair()
        text, topic = "Put off appointing a Chair.", case.topic
        case.topic = lambda *args, **kwargs: topic(*args, **(kwargs | {"markdown": text}))
        result = committee_support.decide_instrument(case, case.board, proposal, case.voters)
        thread, _, org, board = recorded("COMMITTEE")
        client = signed_in(case.founder)
        for route, tail, heading in (("discussion_result", [result["result"]], "What was decided"),
                                     ("discussion_topic", [], "What this vote decides")):
            with self.subTest(route=route):
                page = client.get(reverse(route, args=(org, board, thread, *tail)))
                if route == "discussion_result":
                    self.assertEqual(page.context["result"]["count"]["kind"], "QUALIFIED")
                self.assertIn(heading, [node["text"] for node in Markup(page.content.decode()).select("h2")])
                for said in (text, f"Make {case.member.display_name} the Chair of Nominations and Elections."):
                    self.assertContains(page, said)

    def test_a_report_that_cannot_be_read_says_so(self):
        """198. A missing, blank or object-shaped finding is unreadable; the tested written finding appears at the end of the sentence."""
        case, circle, binding = self.committee()
        scope = case.general | {"circle_uuid": circle.circle_uuid}
        for value in (None, "   ", {"item": str(uuid4())}, "All invoices received."):
            with self.subTest(shape=type(value).__name__):
                journey = committee_support.start(case, scope, committee_support.step(
                    scope, binding, "REPORT", area="reserves", finding=value))
                found = vote_words.attached(journey["thread_uuid"])
                read = vote_words.shown(found, found["text"], case.founder.credential, case.lo.organism_id)
                if value == "All invoices received.":
                    self.assertTrue(read.endswith(value), read)
                else:
                    self.assertEqual(read, vote_words.UNREADABLE)


class ElectionPageWordsTests(borrow(test_election_proposal.OneProposalTests)):
    def test_an_election_topic_offers_no_change_of_wording(self):
        """The nominee's election Topic shows the decision heading; neither the nominee nor the proposer is offered the tested wording-edit text."""
        self.nominated()
        html = self.mine.get(self.place).content.decode()
        author = signed_in(self.proposer).get(self.place).content.decode()
        self.assertIn("What this election decides", html)
        for page in (html, author):
            self.assertNotIn("Edit wording", page)
            self.assertNotIn("wording can still change", page)


class ElectionCardAndEditTests(borrow(test_election_proposal.OneProposalTests)):
    def opening(self):
        return discussion_posts.read_thread(**self.scope)["posts"][0]

    def test_the_election_card_names_the_office_it_decides(self):
        """The nomination page renders the Chair decision and retains the exact original opening words."""
        self.nominated()
        page = self.mine.get(self.place)
        self.assertEqual((page.context["vote"]["wording_heading"], page.context["vote"]["markdown"]),
                         ("What this election decides", "Who holds the office of Chair."))
        self.assertEqual(self.opening()["markdown"], "Nominations for Chair are open. The Board's page has the button, and says who can nominate.")
        self.assertContains(page, "Who holds the office of Chair.")

    def test_the_service_refuses_an_edit_of_an_elections_opening_post(self):
        """The election opening author's edit request is refused in the service and on the page with its reason."""
        self.nominated()
        post = self.opening()
        topic = discussion_posts.read_thread(**self.scope)["topic"]
        with self.assertRaises(discussion.DiscussionRefused) as refused:
            discussion_posts.edit_post(**(self.scope | {"credential": self.proposer.credential}),
                category_uuid=topic["category_uuid"], post_uuid=post["post_uuid"],
                predecessor=post["version_uuid"], request_uuid=uuid4(), markdown="Let us postpone this election.")
        self.assertEqual(refused.exception.code, "VOTE_WORDS")
        page = signed_in(self.proposer).get(reverse("discussion_edit_form", args=(
            self.lo.organism_id, self.board.circle_uuid, self.scope["thread_uuid"], post["post_uuid"])))
        self.assertEqual(page.status_code, 409)
        self.assertContains(page, "This vote is decided by its own record, whatever its words say. So its words cannot be edited.", status_code=409)


class ElectionListTitleTests(borrow(test_election_proposal.OneProposalTests)):
    def test_lists_and_cards_read_an_office_code_title_as_a_sentence(self):
        """The Board page and Home show 'Elect a Chair', while the stored Topic title remains 'Elect to CHAIR'."""
        self.begin(seated=True, leaves=False)
        scope = fx.call(self, self.on_board(self.founder), self.citation, provision="Chair", place="CHAIR")
        client = signed_in(self.founder)
        board = client.get(reverse("board_discussion", args=(self.lo.organism_id, self.board.circle_uuid)))
        home = client.get(reverse("shell"))
        for page in (board, home):
            self.assertContains(page, "Elect a Chair")
            self.assertNotContains(page, "Elect to CHAIR")
        self.assertEqual(discussion_posts.read_thread(**scope)["topic"]["title"], "Elect to CHAIR")


class CitedClauseWordsTests(borrow(test_election_proposal.OneProposalTests)):
    def test_a_settings_vote_on_a_cited_clause_is_said_in_words(self):
        """A tested quorum change is read as an organisation heading, a rule and its cited constitutional clause."""
        self.begin(seated=True, leaves=False)
        scope = {"credential": self.founder.credential, "organism_uuid": self.lo.organism_id}
        current = cq.settings(**scope)["version"]
        rule = {"binding": str(self.citation["binding_uuid"]), "version": self.citation["version_id"],
                "provision": "12", "body": str(self.board.circle_uuid), "decision": "ALL_DECISIONS", "stage": "VOTE",
                "denominator": "Those who may vote on the Board", "setting": "CQPT",
                "value": {"quorum_form": "ABSOLUTE", "quorum_value": 3, "waive_minimum": False}}
        proposal = cq.settings_attachment(organism_uuid=self.lo.organism_id,
                                          predecessor=str(current) if current else None, changes={"provisions": [rule]})
        found = {"kind": "SETTINGS", "spec": proposal["spec"], "text": proposal["text"]}
        self.assertEqual(
            vote_words.sentence(found, self.founder.credential, self.lo.organism_id),
            f"Change how {organisation_name(scope)} votes.\n\n"
            "When the Board votes in Discussion, how many must take part: at least 3 people.\n\n"
            "The rule comes from clause 12 of the constitution.")


class LeastNumberTests(TransactionTestCase):
    def test_a_share_names_the_least_number_that_the_count_requires(self):
        """194. With three eligible and two participating, the tested majority and 51% rules require three unless the minimum is waived; their sentences say when the minimum applies."""
        for form, number in (("MAJORITY", None), ("PERCENT", 51)):
            for waive in (False, True):
                with self.subTest(form=form, waive=waive):
                    rule = {"quorum_form": form, "quorum_value": number, "waive_minimum": waive}
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT public.cq_count_decision(%s::jsonb,3,2,0,0)->>'required'", [json.dumps(rule)])
                        self.assertEqual(int(cursor.fetchone()[0]), 2 if waive else 3)
                    read = vote_words._settings({"changes": {"provisions": [law("LO", rule)]}}, "River")
                    self.assertEqual(", with a minimum of 3 people." in read, not waive)
            own = vote_words._settings({"changes": {"quorum_form": form, "quorum_value": number}}, "River")
            self.assertIn(", with a minimum of 3 people.", own)


class ReaderTests(SimpleTestCase):
    def test_a_record_is_compared_whole_and_by_type(self):
        """189. The tested incomplete and differently typed text does not match the record; equivalent complete text does."""
        spec = {"changes": {"abstention": True}}
        found = {"kind": "SETTINGS", "spec": spec, "text": json.dumps(spec)}
        for text in ("{", '{"changes": …', '{"changes":{"abstention":1}}'):
            self.assertFalse(vote_words._data(found, text), text)
        self.assertTrue(vote_words._data(found, '{"changes":{"abstention":true}}'))

    def test_an_election_without_a_readable_office_says_so(self):
        """198. Four tested missing or invalid office values make both the election title and its decision sentence unreadable."""
        for spec in ({"place": "_"}, {"place": "-1"}, {"place": None}, {}):
            with self.subTest(spec=spec):
                found = {"kind": "ELECTION", "spec": spec}
                self.assertEqual(vote_words.title(found, "Elect to _"), vote_words.UNREADABLE)
                self.assertEqual(vote_words.sentence(found, None, None), vote_words.UNREADABLE)

    def test_both_course_visibility_sentences_write_courses_with_a_capital(self):
        """The tested on and off Course visibility sentences both say 'released Courses'."""
        for choice, start in (("ON", "Show"), ("OFF", "Stop showing")):
            self.assertEqual(vote_words._courses({"choice": choice}, org="Org", circle="Circle"),
                             f"{start} the released Courses of Circle to all members of Org.")

    def test_a_list_of_titles_is_read_with_one_query(self):
        """Three coded titles and one ordinary title together cause one lookup in the tested reader."""
        rows = [{"title": "Elect to CHAIR", "thread_uuid": uuid4()} for _ in range(3)]
        with patch.object(vote_words.discussion, "_rows", return_value=[]) as query:
            vote_words.retitle(rows)
            vote_words.retitle([{"title": "Our Chair", "thread_uuid": uuid4()}])
        self.assertEqual(query.call_count, 1)

    def test_a_cited_rule_is_never_half_said(self):
        """The reader refuses the tested change that would drop a rule held by a clause."""
        held = [{"setting": "CQPT", "body": "LO"}]
        spec = {"organism": "x", "predecessor": "y", "changes": {"provisions": []}}
        with patch.object(vote_words.discussion, "_rows", return_value=[{"held": held}]):
            with self.assertRaises(ValueError):
                vote_words._settings(spec, org="Org")

    def test_an_unknown_kind_shows_no_data(self):
        """The tested unknown record kind is shown as the unreadable notice."""
        found = {"kind": "NEW_KIND", "spec": {"organism": "x"}, "text": '{"organism": "x"}'}
        self.assertEqual(vote_words.shown(found, found["text"], None, None), vote_words.UNREADABLE)

    def test_what_a_person_wrote_is_not_changed(self):
        """The tested ordinary sentence and different data-shaped words are returned unchanged."""
        found = {"kind": "SETTINGS", "spec": {"organism": "x"}, "text": '{"organism": "x"}'}
        for written in ("Please vote for this.", '{"my": "own"}'):
            self.assertEqual(vote_words.shown(found, written, None, None), written)

    def test_an_election_titled_by_code_reads_as_a_sentence(self):
        """The tested Chair and Assistant code titles are read with their names and the appropriate articles."""
        for place, title in (("CHAIR", "Elect a Chair"), ("ASSISTANT", "Elect an Assistant")):
            found = {"kind": "ELECTION", "spec": {"place": place}}
            self.assertEqual(vote_words.title(found, "Elect to " + place), title)
