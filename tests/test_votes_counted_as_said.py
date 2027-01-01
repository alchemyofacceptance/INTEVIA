"""What a person said is right and what main counts a vote by are one rule (direction 206, Alpha-9's commission 204)."""
from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import election_rule, models, voting_rules
from src.intevia.services import cq, discussion
from tests import test_election_rule_beside as beside
from tests import test_election_rule_form as rule_form
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

THREE = "The quorum is three trustees"
HALF = "More than half, counted from: the votes cast"
QUARTERS = "At least three quarters, counted from: the votes cast"


def by_hand(lo, client, **changes):
    """The Organisation Coordinator records the rules by hand, reading what the page shows them first."""
    address = reverse("voting_rules_by_hand", args=[lo.organism_id])
    sent = {"key": str(uuid4()), "seen": client.get(address).context["seen"], "take_part": "MAJORITY", "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no", **changes}
    answer = client.post(address, sent)
    return client.post(address, sent | {"shown": answer.context["shown"]}) if answer.status_code == 409 else answer


def carries(settings, board, yes, no):
    """Main's own counting of a ballot of the Board's three, by the settings main holds."""
    import json
    rules = voting_rules.main_counts_by(settings, "BOARD", board.circle_uuid)
    row, = discussion._rows("SELECT public.cq_count_decision(%s::jsonb,3,%s,%s,0)->>'kind' AS kind",
                            [json.dumps({key: value for key, value in rules.items() if value is not None}), yes, no])
    return row["kind"] == "QUALIFIED"


@override_settings(ALLOWED_HOSTS=["testserver"])
class CountedByWhatWasSaid(TransactionTestCase):
    def setUp(self):
        for one in (mock.patch("core.voting_rules_page._seats", return_value=3),):
            one.start()
            self.addCleanup(one.stop)

    def test_an_earlier_rule_by_hand_never_counts_a_vote_the_founder_said_another_rule_for(self):
        """Alpha-9's case. Three quarters is saved by hand with voting off. The founder then says "More than half" is
        right. Voting is not switched on: the page shows both, works its example by the rule main would use, and
        asks. Once the founder says which is right, main holds that rule, and two votes to one carry."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        founder, check = signed_in(people[0]), reverse("voting_rules_check", args=[lo.organism_id])
        by_hand(lo, founder, carried="3/4")
        self.assertEqual(cq.settings(**scope)["settings"]["threshold"], "FRACTION")
        fixture.yes_to_every_suggestion(lo, people[0])
        pressed = fixture.switch_voting_on(founder, lo)
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"], "Voting must not go on by a rule the founder did not say.")
        for page in (pressed, founder.get(check)):
            self.assertContains(page, HALF)
            self.assertContains(page, QUARTERS)
            self.assertContains(page, "With your 3 trustees, if all 3 vote, 3 must agree.")
            self.assertNotContains(page, "2 must agree")
        asked = next(row for row in page.context["settle"] if row["id"] == "BOARD.carried")
        sent = {"settle": asked["id"], "mark": asked["mark"], "right": "said"}
        self.assertEqual(founder.post(check, sent | {"mark": "0" * 24}).status_code, 409)
        self.assertEqual(founder.post(check, sent).status_code, 302)
        version = cq.settings(**scope)["version"]
        record, = discussion._rows(
            "SELECT request->'changes' AS changes FROM public.core_cqact WHERE act_uuid=%s", [version])
        self.assertEqual(record["changes"], {"threshold": "MAJORITY", "numerator": None, "denominator": None,
                                             "threshold_base": "VOTES_CAST"},
                         "The unchanged votes-cast basis is also a person's choice on the record.")
        self.assertEqual(founder.post(check, sent).status_code, 409, "A second press does nothing more.")
        self.assertContains(founder.get(check), "With your 3 trustees, if all 3 vote, 2 must agree.")
        fixture.switch_voting_on(founder, lo)
        held = cq.settings(**scope)["settings"]
        self.assertEqual((held["enabled"], held["threshold"], carries(held, board, 2, 1)), (True, "MAJORITY", True))

    def test_rules_by_hand_after_the_checks_are_shown_beside_what_was_said_and_become_what_is_said(self):
        """The founder has said "More than half". Three quarters, abstaining allowed, is then entered by hand with
        voting on. Nothing is recorded until the page has shown both. Then what was entered is what the founder
        said and what main counts by. A rule changed with no vote while voting is on is shown to every member."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        founder, address = signed_in(people[0]), reverse("voting_rules_by_hand", args=[lo.organism_id])
        fixture.yes_to_every_suggestion(lo, people[0])
        fixture.outside_answer(lo, people[0])
        from core import essential_answers
        panel = essential_answers.panel(lo)
        essential_answers.save(lo, people[0], panel, dict(mark=panel["mark"], members="YES",
                                                        abstain="YES", participates="YES"))
        sent = {"key": str(uuid4()), "seen": founder.get(address).context["seen"], "take_part": "ABSOLUTE", "take_part_value": "3", "carried": "3/4", "base": "VOTES_CAST",
                "abstain": "yes", "switch_on": "on"}
        first = founder.post(address, sent)
        self.assertContains(first, HALF, status_code=409)
        self.assertContains(first, QUARTERS, status_code=409)
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
        self.assertEqual(founder.post(address, sent | {"shown": first.context["shown"]}).status_code, 302)
        held = cq.settings(**scope)
        self.assertEqual((held["settings"]["enabled"], carries(held["settings"], board, 2, 1)), (True, False))
        self.assertEqual(voting_rules.differences(lo, board.circle_uuid, held["settings"]), [])
        said = voting_rules.checked(lo)[("BOARD", "carried")]
        self.assertEqual((said.rule["numerator"], said.rule["abstention"], said.checked_by_id), (3, True, people[0].pk))
        voting_rules.say(lo, people[0], "BOARD", "carried", voting_rules.usual_rule("carried"))
        page = signed_in(people[1]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertContains(page, HALF)
        self.assertContains(page, QUARTERS)

    def test_an_election_that_follows_the_organisations_votes_says_when_its_clause_counts_from_everyone(self):
        """Alpha-9's case. The clause needs a majority of all the trustees; the organisation counts the votes cast.
        With "different" left unticked, both forms say so, send nothing unread, and the Topic says it to the Board."""
        words = beside.NINE.replace("of the votes cast", "of all the trustees")
        with mock.patch.object(beside, "NINE", words):
            lo, people, board = beside.a_chair_from_clause_nine()
        models.ConstitutionFact.objects.filter(clause__number="9", key="majority").update(found="simple majority of all the trustees")
        founder, org = signed_in(people[0]), lo.organism_id
        clause = "Your clause 9 says the vote is counted from everyone who may vote."
        shared = {**rule_form.ANSWERS, "key": str(uuid4())}
        for name, answers in (("election_rule", {**shared, "clause": "9", "office": "CHAIR"}), ("election_rules", {**shared, "offices": "CHAIR"})):
            address = reverse(name, args=[org])
            shown = founder.post(address, {**answers, "do": "check"})
            self.assertContains(shown, clause)
            self.assertContains(shown, "You have put three years.")
            self.assertContains(founder.post(address, {**answers, "do": "vote"}), election_rule.LOOK_AGAIN, status_code=409)
        sent = founder.post(address, {**answers, "do": "vote", "shown": shown.context["shown"]})
        topic = founder.get(sent["Location"].split("#")[0])
        self.assertContains(topic, clause)
        self.assertContains(topic, "This proposal says three years.")
        self.assertNotContains(topic, "You have put")
