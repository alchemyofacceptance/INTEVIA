"""An ordinary charity's quorum has a true answer (direction 212, from the final review, point C.4)."""
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from intevia.test_postgresql_backend import clock
from src.intevia.services import circle_commands, cq, cq_reads
from tests import cq_authority_support as boards
from tests import cq_settings_support as ballots
from tests import test_cq_clarity as clarity
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

GREATER = "The quorum is two trustees, or the number nearest to one third of the trustees, whichever is greater"
BEFORE = "The trustees may act only when the quorum for their decisions is met. "
AFTER = ". Every question is decided by a majority of the votes cast."
READ = "At least 2 trustees, or one third of them, to the nearest whole person, whichever is greater"
MODEL = {"quorum_form": "ABSOLUTE", "quorum_value": 2, "quorum_share_numerator": 1, "quorum_share_denominator": 3,
         "quorum_share_rounding": "NEAREST"}


def charity(words=BEFORE + GREATER + AFTER, quorum=GREATER, trustees=3):
    """A Board of three, or of more. Clause 15 has a sentence before its quorum and one after it, as INTEVIA copied them."""
    birth = fixture.law.ordinary_birth
    with mock.patch.object(fixture.law, "ordinary_birth", lambda **asked: birth(**asked | {"board_seats": trustees})):
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(GREATER)
    people += [boards.seat_trustee(lo, people[0], board, number) for number in range(3, trustees)]
    clause = models.ConstitutionClause.objects.get(reading__living_organism=lo, number="15")
    models.ConstitutionClause.objects.filter(pk=clause.pk).update(words=words)
    if quorum is None:
        models.ConstitutionFact.objects.filter(clause=clause).delete()
    return lo, scope, people, board, clause


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheQuorumHasATrueAnswer(TransactionTestCase):
    def card(self, client, lo, line="BOARD.take_part"):
        page = client.get(reverse("voting_rules_check", args=[lo.organism_id]))
        return page, next(card for card in page.context["cards"] if card["id"] == line)

    def press(self, client, lo, card, **sent):
        return client.post(reverse("voting_rules_check", args=[lo.organism_id]), {"line": card["id"], "mark": card["mark"], **sent})

    def say_the_rest_and_switch_on(self, founder, lo):
        for line in ("BOARD.carried", "MEMBERS.take_part", "MEMBERS.carried"):
            _, card = self.card(founder, lo, line)
            self.assertEqual(self.press(founder, lo, card, say="yes").status_code, 302, line)
        fixture.switch_voting_on(founder, lo)

    def closed_with(self, scope, people, title, agree):
        """A Board vote in Discussion, which this many trustees agree with and nobody else answers."""
        journey, _, topic = clarity.CQClarityTests.topic(self, scope, title=title, markdown=title + ".")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        ballot = ballots.open_motion(journey, topic["version"], people)
        for person in people[:agree]:
            cq.answer(**journey | {"credential": person.credential}, ballot_uuid=ballot, request_uuid=uuid4(), choice="QUALIFIED")
        return journey

    def test_what_intevia_read_is_said_and_chosen_and_a_vote_is_counted_by_it(self):
        """INTEVIA asks, because the clause has several sentences. It says what it read and chooses nothing. The
        founder says that is the rule; voting goes on; main holds the number and the share; a vote carries by it."""
        lo, scope, people, board, clause = charity(trustees=11)
        founder = signed_in(people[0])
        with mock.patch("core.voting_rules_page._seats", return_value=11):
            self.assertContains(self.card(founder, lo)[0], "With your 11 trustees, 4 must take part.")
        page, card = self.card(founder, lo)
        self.assertEqual((card["rule"], card["checked"]), (None, None), "Nothing is chosen for the founder.")
        self.assertContains(page, voting_rules.ASK_SEVERAL)
        self.assertContains(page, READ)
        self.assertContains(self.press(founder, lo, card, say="yes"), "Choose each part", status_code=409)
        self.assertEqual(self.press(founder, lo, card, say="read").status_code, 302)
        check = voting_rules.checked(lo)[("BOARD", "take_part")]
        self.assertEqual((check.rule, check.clause_number, check.checked_by_id), (MODEL, "15", people[0].pk))
        self.say_the_rest_and_switch_on(founder, lo)
        held = cq.settings(**scope)["settings"]
        used = voting_rules.main_counts_by(held, "BOARD", board.circle_uuid)
        self.assertEqual((held["enabled"], {key: used[key] for key in MODEL}), (True, MODEL))
        # Eleven trustees: one third, to the nearest whole person, is four. Three are not enough, though the clause's
        # own number is two. The Board also needs a majority of eleven to carry.
        local = scope | {"circle_uuid": board.circle_uuid}
        circle_commands.activate(**local, request_uuid=uuid4())
        three, four, six = (self.closed_with(local, people, title, agree) for title, agree in (
            ("Buy a copier", 3), ("Buy a heater", 4), ("Buy shelving", 6)))
        clock.advance_to(max(cq_reads.vote_status(**vote)["deadline"] for vote in (three, four, six)) + timedelta(seconds=1))
        cq.catch_up(credential=people[0].credential)
        counted = [cq_reads.vote_status(**vote)["result"]["count"] for vote in (three, four, six)]
        # Four meets the constitutional quorum but not the new default majority of eleven.
        self.assertEqual([(count["participated"], count["required"], count["kind"]) for count in counted],
                         [(3, 4, "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION"),
                          (4, 4, "NOT_QUALIFIED_VOTE"), (6, 4, "QUALIFIED")])
        self.assertEqual([count["board_total"] for count in counted], [11, 11, 11])

    def test_the_founder_can_say_a_number_or_a_share_that_intevia_did_not_read(self):
        """The same choice by its parts: the number, the share and how it is rounded. A part left out is asked for."""
        lo, scope, people, board, clause = charity()
        founder = signed_in(people[0])
        _, card = self.card(founder, lo)
        parts = {"say": "change", "tp": "GREATER", "tp_value": "2", "tp_share": "1/3", "tp_round": "NEAREST"}
        self.assertContains(self.press(founder, lo, card, **parts | {"tp_round": ""}), "how the share is rounded", status_code=409)
        self.assertContains(self.press(founder, lo, card, **parts | {"tp_share": "1/2"}), "rounded up or down", status_code=409)
        self.assertEqual(self.press(founder, lo, card, **parts).status_code, 302)
        self.assertEqual(voting_rules.checked(lo)[("BOARD", "take_part")].rule, MODEL)
        _, card = self.card(founder, lo)
        self.assertEqual(self.press(founder, lo, card, **parts | {"tp_share": "PERCENT", "tp_share_percent": "40", "tp_round": "UP"}).status_code, 302)
        said = voting_rules.checked(lo)[("BOARD", "take_part")].rule
        self.assertEqual((said["quorum_share_numerator"], said["quorum_share_denominator"], said["quorum_share_rounding"]), (40, 100, "UP"))

    def test_a_quorum_that_is_something_else_can_be_said_and_voting_waits(self):
        """No choice is the charity's rule. It can say so on the quorum's card, as on the other, and voting waits."""
        lo, scope, people, board, clause = charity()
        founder = signed_in(people[0])
        page, card = self.card(founder, lo)
        self.assertEqual(self.press(founder, lo, card, say="change", tp="OTHER").status_code, 302)
        page, card = self.card(founder, lo)
        self.assertTrue(card["waiting"])
        self.assertContains(page, "You said your rule is something else.")
        self.assertIn(("BOARD", "take_part"), voting_rules.to_check(lo))

    def test_a_rule_in_a_clause_intevia_found_nothing_in_is_said_beside_that_clause(self):
        """INTEVIA found no quorum, though clause 15 gives one in other words. The founder names the clause; the page
        then shows its words, and main is sent the rule with that clause."""
        words = "No business may be done unless two trustees, or one third of them if that is more, are there."
        lo, scope, people, board, clause = charity(words, quorum=None)
        founder = signed_in(people[0])
        page, card = self.card(founder, lo)
        self.assertEqual(card["clauses"], [])
        parts = {"say": "change", "tp": "GREATER", "tp_value": "2", "tp_share": "1/3", "tp_round": "UP"}
        self.assertContains(self.press(founder, lo, card, **parts), "Choose the clause", status_code=409)
        self.assertEqual(self.press(founder, lo, card, **parts, clause=str(clause.pk)).status_code, 302)
        page, card = self.card(founder, lo)
        self.assertContains(page, words)
        self.assertEqual(voting_rules.checked(lo)[("BOARD", "take_part")].clause_number, "15")
        self.say_the_rest_and_switch_on(founder, lo)
        held = cq.settings(**scope)["settings"]
        used = voting_rules.main_counts_by(held, "BOARD", board.circle_uuid)
        self.assertEqual((held["enabled"], {key: used[key] for key in MODEL}), (True, MODEL | {"quorum_share_rounding": "UP"}))

    def test_by_hand_the_page_answers_and_says_what_it_cannot_hold(self):
        """By hand, a share nobody has checked is compared and shown, where the page said "Please try again" each
        time. The page says plainly that it cannot hold a share, and where the rule can be said."""
        lo, scope, people, board, clause = charity()
        founder, address = signed_in(people[0]), reverse("voting_rules_by_hand", args=[lo.organism_id])
        page = founder.get(address)
        self.assertContains(page, "This page cannot hold a number or a share, whichever is greater.")
        self.assertContains(page, reverse("voting_rules_check", args=[lo.organism_id]))
        sent = {"key": str(uuid4()), "seen": page.context["seen"], "take_part": "ABSOLUTE", "take_part_value": "3",
                "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no"}
        shown = founder.post(address, sent)
        self.assertContains(shown, READ, status_code=409)
        self.assertNotContains(shown, "Please try again", status_code=409)
        self.assertEqual(founder.post(address, sent | {"shown": shown.context["shown"]}).status_code, 302)
        self.assertEqual(cq.settings(**scope)["settings"]["quorum_value"], 3)
