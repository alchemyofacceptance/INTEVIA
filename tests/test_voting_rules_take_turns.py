"""Saying a rule and switching voting on take turns, and a press acts on what was shown (direction 209, Alpha-9's 207)."""
import threading
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from src.intevia.services import cq
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

THREE = "The quorum is three trustees"


def says_four(client, lo):
    """On the page where each rule is checked, the quorum said to be three is changed to four."""
    address = reverse("voting_rules_check", args=[lo.organism_id])
    card = next(one for one in client.get(address).context["cards"] if one["id"] == "BOARD.take_part")
    return client.post(address, {"line": card["id"], "mark": card["mark"], "say": "change", "tp": "ABSOLUTE", "tp_value": "4"})


def meanwhile(act):
    """Main's settings command, held back until a second person, on their own connection, has done ``act``."""
    real, answers = cq.change_settings, []

    def other():
        try:
            answers.append(act())
        finally:
            connection.close()

    def held(**sent):
        if not answers:
            second = threading.Thread(target=other)
            second.start()
            second.join(60)
        return real(**sent)
    return mock.patch.object(cq, "change_settings", held), answers


@override_settings(ALLOWED_HOSTS=["testserver"])
class TakingTurns(TransactionTestCase):
    def by_the_board_page(self, client, lo):
        return fixture.switch_voting_on(client, lo)

    def by_hand(self, client, lo):
        address = reverse("voting_rules_by_hand", args=[lo.organism_id])
        sent = {"key": str(uuid4()), "seen": client.get(address).context["seen"], "take_part": "ABSOLUTE", "take_part_value": "3", "carried": "MAJORITY",
                "base": "VOTES_CAST", "abstain": "no", "switch_on": "on"}
        first = client.post(address, sent)
        return client.post(address, sent | {"shown": first.context["shown"]}) if first.status_code == 409 else first

    def test_voting_is_never_on_by_a_quorum_that_was_replaced_while_it_was_switched_on(self):
        """Alpha-9's case, on both roads. While voting is being switched on by a quorum of three, a second person says
        it is four. Whichever comes first, what main counts by is what was last said to be right."""
        for road in (self.by_the_board_page, self.by_hand):
            with self.subTest(road=road.__name__):
                lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
                fixture.yes_to_every_suggestion(lo, people[0])
                founder, second = signed_in(people[0]), signed_in(people[0])
                pause, answers = meanwhile(lambda: says_four(second, lo))
                with pause:
                    road(founder, lo)
                held = cq.settings(**scope)["settings"]
                self.assertEqual((held["enabled"], len(answers)), (True, 1))
                self.assertEqual(voting_rules.differences(lo, board.circle_uuid, held), [])
                self.assertContains(answers[0], "Nothing was changed.", status_code=409)

    def test_an_old_board_page_does_not_switch_voting_on_by_a_rule_that_changed_since(self):
        """The Board's page shows how votes will be counted. The quorum is then changed to four. The old page's press
        switches nothing on and says so; the page as it is now shows four, and its press counts by four."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        fixture.yes_to_every_suggestion(lo, people[0])
        founder, page = signed_in(people[0]), reverse("circle_page", args=[lo.organism_id, board.circle_uuid])
        drawn = founder.get(page)
        self.assertContains(drawn, "At least 3 people")
        self.assertEqual(says_four(signed_in(people[0]), lo).status_code, 302)
        pressed = fixture.switch_voting_on(founder, lo, drawn)
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
        self.assertContains(pressed, "changed since this page was shown")
        self.assertContains(pressed, "At least 4 people")
        fixture.switch_voting_on(founder, lo)
        held = cq.settings(**scope)["settings"]
        self.assertEqual((held["enabled"], held["provisions"][0]["value"]["quorum_value"]), (True, 4))

    def test_an_old_page_does_not_replace_a_rule_said_since(self):
        """Two people have the page open. One says the quorum is four. The other's page still offers three: its press
        keeps nothing, and the page comes back with what was said."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        address = reverse("voting_rules_check", args=[lo.organism_id])
        founder = signed_in(people[0])
        old = next(card for card in founder.get(address).context["cards"] if card["id"] == "BOARD.take_part")
        self.assertEqual(says_four(signed_in(people[0]), lo).status_code, 302)
        pressed = founder.post(address, {"line": old["id"], "mark": old["mark"], "say": "yes"})
        self.assertContains(pressed, "has changed since this page was shown", status_code=409)
        self.assertContains(pressed, "At least 4 people", status_code=409)
        self.assertEqual(voting_rules.checked(lo)[("BOARD", "take_part")].rule["quorum_value"], 4)

    def test_an_old_page_by_hand_does_not_replace_newer_rules_by_hand(self):
        """There is no imported constitution, so rules by hand are the organisation's word. Two people have the page
        open. One records two thirds. The other's old page, still at more than half, switches nothing on until it
        has shown them what is held now."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        models.ConstitutionImport.objects.filter(living_organism=lo).update(approved_at=None)
        founder, address = signed_in(people[0]), reverse("voting_rules_by_hand", args=[lo.organism_id])
        half = {"key": str(uuid4()), "take_part": "MAJORITY", "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no"}
        old = founder.get(address).context.get("seen", "")
        recorded = founder.post(address, half | {"carried": "2/3", "seen": old})
        self.assertEqual(recorded.status_code, 302)
        pressed = founder.post(address, half | {"key": str(uuid4()), "seen": old, "switch_on": "on"})
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
        self.assertContains(pressed, "At least two thirds", status_code=409)
        again = founder.post(address, half | {"key": str(uuid4()), "seen": pressed.context["seen"], "switch_on": "on"})
        held = cq.settings(**scope)["settings"]
        self.assertEqual((again.status_code, held["enabled"], held["threshold"]), (302, True, "MAJORITY"))

    def test_a_card_never_carries_the_mark_of_a_rule_it_does_not_show(self):
        """Alpha-9's 210. The quorum becomes four while another page is being drawn, after the page has read three.
        That page shows three, so its press keeps nothing, and four still stands."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        fixture.yes_to_every_suggestion(lo, people[0])
        founder, said, address = signed_in(people[0]), [], reverse("voting_rules_check", args=[lo.organism_id])
        real, three = voting_rules.waiting, voting_rules.checked(lo)[("BOARD", "take_part")]

        def then_four(organisation):
            if not said:
                said.append(voting_rules.say(lo, three.checked_by, "BOARD", "take_part",
                                             {"quorum_form": "ABSOLUTE", "quorum_value": 4}, three.clause))
            return real(organisation)
        with mock.patch.object(voting_rules, "waiting", then_four):
            card = next(one for one in founder.get(address).context["cards"] if one["id"] == "BOARD.take_part")
        self.assertEqual((len(said), card["checked"]["words"]), (1, "At least 3 people"))
        pressed = founder.post(address, {"line": card["id"], "mark": card["mark"], "say": "yes"})
        self.assertContains(pressed, "has changed since this page was shown", status_code=409)
        self.assertEqual(voting_rules.checked(lo)[("BOARD", "take_part")].rule["quorum_value"], 4)

    def test_an_old_page_by_hand_sent_back_for_a_mistake_is_still_an_old_page(self):
        """Alpha-9's 210. An old page is first sent with its number left out, and comes back asking for it. Sent again
        with the number, it still switches nothing on until it has shown the two thirds that is held now."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        models.ConstitutionImport.objects.filter(living_organism=lo).update(approved_at=None)
        founder, address = signed_in(people[0]), reverse("voting_rules_by_hand", args=[lo.organism_id])
        half = {"key": str(uuid4()), "take_part": "MAJORITY", "carried": "MAJORITY", "base": "VOTES_CAST", "abstain": "no"}
        old = founder.get(address).context["seen"]
        self.assertEqual(founder.post(address, half | {"carried": "2/3", "seen": old}).status_code, 302)
        entry = half | {"key": str(uuid4()), "take_part": "ABSOLUTE", "switch_on": "on"}
        back = founder.post(address, entry | {"seen": old})
        self.assertEqual(back.status_code, 400)
        pressed = founder.post(address, entry | {"take_part_value": "3", "seen": back.context["seen"]})
        self.assertContains(pressed, "At least two thirds", status_code=409)
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
