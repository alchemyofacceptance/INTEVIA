"""The Board corrects its own copied number (direction 162, box 3). Two walks, each on a real database."""

from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import corrected_clauses, corrected_rules, models, policy_add, service_projects, voting_rules
from src.intevia.services import cq
from src.intevia.services import discussion_posts as posts
from tests import cq_settings_support as motions
from tests import test_service_project_review as begun
from tests import test_service_review_vote as sent_review
from tests.test_uc1_office_page import signed_in

COPIED = "The quorum is three trustees."
RIGHT = "The quorum is four trustees."
RECORDS = "The Chair records each vote."


class CopiedAsThree(sent_review.VoteFixture):
    """A Board of three whose copy says a quorum of three, confirmed by the founder, and counted by from the start."""

    #: The founder says the members' rules too, below, so this constitution has voting members.
    members_vote = "YES"

    def setUp(self):
        # The copy's first article is given the quorum's words for this walk, and put back afterwards.
        words = mock.patch.dict(begun.WORDS, {"1": "1.1 " + COPIED + "\n1.2 " + RECORDS})
        words.start()
        self.addCleanup(words.stop)
        super().setUp()

    def configure(self, scope, changes):
        """Voting is switched on with the constitution's rules, as the Coordinator's press does it."""
        copy = models.ConstitutionImport.objects.get(living_organism=self.lo)
        models.ConstitutionFact.objects.create(reading=copy, clause=copy.clauses.get(number="1"), key="quorum",
                                               label="Quorum", found=COPIED, quote=COPIED, confirmed=True)
        # The founder says the rule is right, beside the whole article, before anything is sent (direction 196).
        voting_rules.say(self.lo, self.founder, "BOARD", "take_part", {"quorum_form": "ABSOLUTE", "quorum_value": 3},
                         copy.clauses.get(number="1"))
        for body, line in voting_rules.REQUIRED:
            if (body, line) != ("BOARD", "take_part"):
                voting_rules.say(self.lo, self.founder, body, line, voting_rules.usual_rule(line))
        rules = voting_rules.changes(self.founder.credential, self.lo, self.board.circle_uuid,
                                     cq.settings(**scope)["settings"])
        self.assertTrue(rules, "The copy's quorum of three should be one of main's provisions.")
        return super().configure(scope, changes | rules)

    def quorum(self):
        return [law["value"]["quorum_value"] for law in cq.settings(**self.scope)["settings"]["provisions"]
                if law["setting"] == "CQPT"]

    def check_every_article(self, wrong="quorum"):
        kit = self.people[2]
        for row in self.rows:
            service_projects.take(row, kit)
        marked = {"quorum": {"1": {"label": "clause 1.1", "entered": "1.1 " + COPIED, "right": "1.1 " + RIGHT}},
                  # The other clause of the same article: who records the vote, and nothing about the quorum.
                  "other": {"2": {"label": "clause 1.2", "entered": "1.2 " + RECORDS,
                                  "right": "1.2 The Secretary records each vote."}}}.get(wrong, {})
        service_projects.complete(self.rows[0], kit, {"looked": True, "clauses": marked})
        service_projects.complete(self.rows[1], kit, {"looked": True, "clauses": {}})
        service_projects.complete(self.rows[2], kit, {"looked": True, "left_out_right": True, "reason": ""})


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheBoardCorrectsItsOwnCopiedNumberTests(CopiedAsThree, TransactionTestCase):
    def test_three_is_marked_wrong_the_board_votes_and_the_next_vote_needs_four(self):
        """A clause copied as three is marked wrong and the right words say four. The Board is told before the Chair
        sends, votes once, and INTEVIA then counts the Board's votes by four."""
        self.assertEqual(self.quorum(), [3])
        self.check_every_article()
        told = "If this carries, the Board&#x27;s quorum is counted as 4 and no longer as 3 (clause 1)."
        self.assertContains(signed_in(self.chair).get(self.own), told)
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        journey = self.place | {"thread_uuid": sent_review.review._thread(self.project, 1)}
        ballot = motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"],
                                     self.people)
        # This vote is counted by the rule it opened with: three trustees answer, and it carries.
        self.assertEqual(self.quorum(), [3])
        motions.settle(journey, ballot, self.people)
        self.assertTrue(sent_review.review.latest(self.project)["result"]["carried"])
        self.assertEqual(self.quorum(), [4])
        # The founder's check was said beside the copied words. Those words are corrected now, so it no longer
        # stands; the Board's own vote, which read the rule beside the whole corrected clause, is the check.
        check = voting_rules.checked(self.lo)[("BOARD", "take_part")]
        self.assertEqual((check.rule, check.by_vote, check.pk), ({"quorum_form": "ABSOLUTE", "quorum_value": 4}, True, None))
        self.assertIn(RIGHT, check.clause_words)
        self.assertNotIn(COPIED, check.clause_words)
        self.assertEqual(models.VotingRuleCheck.objects.get(body="BOARD", line="take_part").rule["quorum_value"], 3)
        self.assertEqual(voting_rules.changes(self.founder.credential, self.lo, self.board.circle_uuid,
                                              cq.settings(**self.scope)["settings"]), {}, "Main holds what the Board's vote said.")
        topic = signed_in(self.people[2]).get(reverse("discussion_topic", args=(
            self.lo.organism_id, self.board.circle_uuid, sent_review.review._thread(self.project, 1))))
        self.assertContains(topic, "Clause 1 would then read, whole:")
        # 410. The vote also puts the copy right, so the rule alone is never given as what it decides.
        self.assertNotContains(topic, "What this vote decides")
        page = signed_in(self.people[2]).get(reverse("voting_rules", args=[self.lo.organism_id]))
        self.assertContains(page, "At least 4 people")
        self.assertNotContains(page, corrected_clauses.STILL_COUNTED)

    def test_a_preview_of_a_corrected_clause_shows_the_rule_that_is_sent(self):
        """Direction 382 (finding 127). With voting off, the page shows the rule of the right words, and does not say that votes are counted."""
        self.check_every_article()
        signed_in(self.chair).post(self.send)
        journey = self.place | {"thread_uuid": sent_review.review._thread(self.project, 1)}
        motions.settle(journey, motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"],
                                                    self.people), self.people)
        held = cq.settings(**self.scope)
        sent = [law["value"] for law in held["settings"]["provisions"] if law["setting"] == "CQPT"]
        held["settings"].update(enabled=False, provisions=[])
        with mock.patch.object(cq, "settings", return_value=held):
            page = signed_in(self.people[2]).get(reverse("voting_rules", args=[self.lo.organism_id]))
        line = page.context["bodies"][0]["lines"][0]
        self.assertEqual((line["words"], line["clause"], sent[0]["quorum_value"]), ("At least 4 people", "1", 4))
        self.assertContains(page, "The Board corrected this clause on")
        self.assertNotContains(page, "votes are counted by the right words")

    def test_where_main_refuses_the_corrected_rule_nothing_is_sent_and_the_chair_is_told(self):
        """Direction 182: main is asked after the note of the sending is kept. If it says no, no Topic, no vote and no note are left, and the Chair reads why."""
        from unittest import mock

        from core import corrected_rules
        self.check_every_article()
        with mock.patch.object(corrected_rules, "_main_takes", return_value=False):
            answer = signed_in(self.chair).post(self.send, follow=True)
        self.assertContains(answer, "the review was not sent")
        self.assertIsNone(sent_review.review.latest(self.project))
        self.assertFalse(models.ReviewRuleVote.objects.exists())
        self.assertEqual(self.quorum(), [3])

    def test_an_ordinary_board_topic_cannot_carry_such_a_change(self):
        """With no clause marked as copied wrongly, a Board Topic that asks for a quorum of four is refused by main,
        and the quorum stays three: a voting rule is the members' to change."""
        self.check_every_article(wrong=None)
        self.ask_for_four_in_an_ordinary_topic()

    def test_with_another_clause_of_the_article_marked_an_ordinary_topic_cannot_change_the_quorum(self):
        """Direction 174: clause 1.2 is marked as copied wrongly, and clause 1.1 sets the quorum. A Board Topic that
        asks for a quorum of four is refused, and the review's own page offers no change to the quorum."""
        self.check_every_article(wrong="other")
        self.assertNotContains(signed_in(self.chair).get(self.own), "If this carries")
        self.ask_for_four_in_an_ordinary_topic()

    def ask_for_four_in_an_ordinary_topic(self):
        current = cq.settings(**self.scope)
        four = [dict(law, value=dict(law["value"], quorum_value=4)) if law["setting"] == "CQPT" else law
                for law in current["settings"]["provisions"]]
        asked = cq.settings_attachment(organism_uuid=str(self.lo.organism_id), predecessor=str(current["version"]),
                                       changes={"provisions": four})
        circle, category = policy_add.board_place(self.chair.credential, self.lo.organism_id)[:2]
        thread = uuid4()
        journey = self.place | {"thread_uuid": thread, "credential": self.chair.credential}
        topic = posts.start_topic(**journey, category_uuid=category, post_uuid=uuid4(), request_uuid=uuid4(),
                                  title="Our quorum should be four", markdown="Count our votes by four.",
                                  topic_type="SUGGESTION")
        with self.assertRaises(cq.CQRefused) as refused:
            cq.put_forward(**journey, version_uuid=topic["version"], request_uuid=uuid4(), attachment=asked)
            motions.open_motion(journey, topic["version"], self.people)
        self.assertEqual(refused.exception.code, "CQ_BODY")
        self.assertEqual(self.quorum(), [3])


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheCheckSaidWhoseRuleItIsTests(CopiedAsThree, TransactionTestCase):
    """The rule stands under a heading of the members' decisions, and speaks of trustees. The founder said beside the
    clause that it is the Board's."""

    def configure(self, scope, changes):
        models.ConstitutionClause.objects.filter(reading__living_organism=self.lo, number="1").update(heading="Decisions of the members")
        return super().configure(scope, changes)

    def test_the_boards_vote_corrects_a_rule_that_a_person_said_is_the_boards(self):
        """Finding 300. The review read whose rule it is from the clause's words alone, told the Board that INTEVIA
        could not read a number in the right words, and kept counting by the copied three."""
        self.assertEqual(voting_rules.owners(self.lo)[1]["whose"], {models.ConstitutionFact.objects.get(key="quorum").pk: ("BOARD",)})
        self.check_every_article()
        page = signed_in(self.chair).get(self.own)
        self.assertNotContains(page, "INTEVIA could not read a number")
        self.assertContains(page, "If this carries, the Board&#x27;s quorum is counted as 4 and no longer as 3 (clause 1).")
        self.assertEqual(signed_in(self.chair).post(self.send).status_code, 302)
        journey = self.place | {"thread_uuid": sent_review.review._thread(self.project, 1)}
        ballot = motions.open_motion(journey | {"credential": self.chair.credential}, cq.phase(**journey)["version"],
                                     self.people)
        motions.settle(journey, ballot, self.people)
        self.assertEqual(self.quorum(), [4])

    def test_right_words_that_are_the_members_rule_never_change_the_boards(self):
        """Finding 300, the other side. The right words speak of a general meeting and its members. What was said beside
        the copied words does not make them the Board's, and the Board's quorum is not offered as four."""
        words = "The quorum at a general meeting is four members."
        with mock.patch(f"{__name__}.RIGHT", words):
            self.check_every_article()
        self.assertNotContains(signed_in(self.chair).get(self.own), "If this carries, the Board")

    def test_right_words_that_are_the_members_rule_are_given_as_the_reason(self):
        """Finding 302 (ruling ADR). The right words set a rule for the members, and the Board was told that INTEVIA
        could not read a number in them. Where nothing is read, the old reason still stands."""
        with mock.patch(f"{__name__}.RIGHT", "The quorum at a general meeting is four members."):
            self.check_every_article()
        page = signed_in(self.chair).get(self.own)
        self.assertContains(page, "Clause 1 was copied wrongly. Its right words set a rule for your members, and not for "
                                  "the Board. This vote does not change how the Board&#x27;s votes are counted.")
        self.assertNotContains(page, "INTEVIA could not read")
        with mock.patch.object(corrected_rules, "_corrected_fact", return_value=(None, True)):
            self.assertContains(signed_in(self.chair).get(self.own), corrected_rules.NOT_READ)
