"""Saying a rule and switching voting on take turns, and a press acts on what was shown (direction 209, Alpha-9's 207)."""
import threading
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from src.intevia.services import circle_commands, cq
from tests import cq_authority_support as boards
from tests import test_board_discussion_count as counts, test_law_acts as law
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
        fixture.outside_answer(lo, lo.founder_identity)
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
        fixture.outside_answer(lo, people[0])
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
        fixture.outside_answer(lo, people[0])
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


@override_settings(ALLOWED_HOSTS=["testserver"])
class HandChoices(TransactionTestCase):
    """Prove the words and the stored requests agree, without relying on a mocked write."""

    def setUp(self):
        """Use an open form before voting, without a clause that would require another confirmation."""
        self.lo, self.scope, people, _ = fixture.board_with_a_confirmed_constitution(THREE)
        models.ConstitutionImport.objects.filter(living_organism=self.lo).update(approved_at=None)
        fixture.outside_answer(self.lo, people[0])
        self.founder = signed_in(people[0])
        self.url = reverse("voting_rules_by_hand", args=[self.lo.organism_id])

    def press(self, **chosen):
        """Submit the version and key actually shown to an Organisation Coordinator."""
        form = self.founder.get(self.url)
        self.assertEqual(form.status_code, 200)
        sent = dict(take_part="DEFAULT", carried="DEFAULT", base="DEFAULT", abstain="DEFAULT",
                    seen=form.context["seen"], key=form.context["key"])
        return self.founder.post(self.url, sent | chosen)

    def recorded(self):
        """Check actual names in the last settings act, including names whose values did not change."""
        with connection.cursor() as cursor:
            cursor.execute("""SELECT jsonb_object_keys(request->'changes') FROM public.core_cqact
                              WHERE act_uuid=%s""", [cq.settings(**self.scope)["version"]])
            return {row[0] for row in cursor.fetchall()}

    def test_equal_explicit_choices_survive_an_unrelated_write_and_reopen(self):
        """A minimum changes, votes cast and No equal stored values, and the majority stays unchosen."""
        answer = self.press(take_part="ABSOLUTE", take_part_value="6", base="VOTES_CAST", abstain="no")
        self.assertEqual(answer.status_code, 302)
        self.assertEqual(self.recorded(), {"quorum_form", "quorum_value", "threshold_base", "abstention"})
        self.assertEqual(self.press(carried="2/3").status_code, 302)
        self.assertEqual(self.recorded(), {"threshold", "numerator", "denominator"})
        opened = self.founder.get(self.url)
        form = opened.context["form"]
        self.assertEqual([form[key].value() for key in ("take_part", "take_part_value", "carried", "base", "abstain")],
                         ["ABSOLUTE", 6, "2/3", "VOTES_CAST", "no"])
        self.assertContains(opened, "Recorded by hand", count=4)
        overview = self.founder.get(reverse("voting_rules", args=[self.lo.organism_id]))
        self.assertEqual(overview.status_code, 200)
        for body in overview.context["bodies"]:
            self.assertEqual(body["lines"][2]["words"], "The votes cast")
            self.assertTrue(all(line["source"].startswith("Recorded by hand · ") for line in body["lines"][:4]))

    def test_empty_and_equal_presses_leave_no_act_but_switching_on_records_the_equal_choice(self):
        """Neither refusal can create an act, whereas enabling is a real change."""
        before = cq.settings(**self.scope)["version"]
        empty = self.press()
        self.assertContains(empty, "Nothing was recorded", status_code=409)
        self.assertEqual(cq.settings(**self.scope)["version"], before)
        equal = self.press(base="VOTES_CAST")
        self.assertContains(equal, "match the settings", status_code=409)
        self.assertEqual(equal.context["form"]["base"].value(), "VOTES_CAST")
        self.assertEqual(cq.settings(**self.scope)["version"], before)
        self.assertEqual(self.press(base="VOTES_CAST", switch_on="on").status_code, 302)
        self.assertEqual(self.recorded(), {"enabled", "threshold_base"})
        self.assertTrue(cq.settings(**self.scope)["settings"]["enabled"])

    def test_switch_alone_does_not_name_the_old_defaults(self):
        """Turning on voting with untouched lines must leave the Board free to follow its default."""
        self.assertEqual(self.press(switch_on="on").status_code, 302)
        self.assertEqual(self.recorded(), {"enabled"})
        overview = self.founder.get(reverse("voting_rules", args=[self.lo.organism_id]))
        board, members = overview.context["bodies"]
        self.assertEqual(board["lines"][0]["label"], "What counts as carried")
        self.assertEqual(board["lines"][1]["words"], "All trustees in office when the vote closes")
        self.assertEqual(members["lines"][2]["words"], "The votes cast")
        self.assertNotContains(overview, "Recorded by hand · ")

    def test_an_empty_press_keeps_the_prior_minimum_and_says_so(self):
        """An empty press after recording is different from accepting defaults on an empty record."""
        self.assertEqual(self.press(take_part="ABSOLUTE", take_part_value=6).status_code, 302)
        before = cq.settings(**self.scope)["version"]
        page = self.press()
        self.assertContains(page, "The rules recorded earlier still stand.", status_code=409)
        self.assertNotContains(page, "You left every rule", status_code=409)
        self.assertEqual(cq.settings(**self.scope)["version"], before)

    def test_the_same_request_shows_its_own_entry_even_after_another_change(self):
        """A receipt describes what this request wrote, without attributing somebody else's values to it."""
        view = self.founder.get(self.url)
        sent = dict(take_part="ABSOLUTE", take_part_value=6, base="DEFAULT", abstain="no",
                    carried="DEFAULT", seen=view.context["seen"], key=view.context["key"])
        self.assertEqual(self.founder.post(self.url, sent).status_code, 302)
        self.assertEqual(self.press(take_part="ABSOLUTE", take_part_value=4).status_code, 302)
        before = cq.settings(**self.scope)["version"]
        receipt = self.founder.post(self.url, sent)
        self.assertContains(receipt, "These rules were already recorded")
        self.assertContains(receipt, "At least 6 people")
        self.assertNotContains(receipt, "Nothing is recorded yet")
        other = self.founder.post(self.url, sent | {"take_part_value": 5})
        self.assertNotContains(other, "already recorded", status_code=409)
        self.assertEqual(cq.settings(**self.scope)["version"], before)

    def test_a_repeated_switch_reports_the_switch_even_when_the_form_is_closed(self):
        """An exact repeat must not be mistaken for a new attempt to change a live rule."""
        page = self.founder.get(self.url)
        sent = dict(take_part="DEFAULT", carried="DEFAULT", base="DEFAULT", abstain="DEFAULT",
                    switch_on="on", key=page.context["key"], seen=page.context["seen"])
        self.assertEqual(self.founder.post(self.url, sent).status_code, 302)
        version = cq.settings(**self.scope)["version"]
        self.assertContains(self.founder.post(self.url, sent), "Switched on")
        self.assertEqual(cq.settings(**self.scope)["version"], version)

    def test_preselected_old_page_cannot_make_choices_on_a_persons_behalf(self):
        """Even on the same settings version, old prefilled fields are not proof of a choice."""
        before = cq.settings(**self.scope)["version"]
        old = self.press(seen=str(before), take_part="MAJORITY", carried="MAJORITY",
                         base="VOTES_CAST", abstain="no", switch_on="on")
        self.assertContains(old, "This page has changed", status_code=409)
        self.assertEqual(old.context["form"]["base"].value(), "DEFAULT")
        self.assertEqual(cq.settings(**self.scope)["version"], before)


@override_settings(ALLOWED_HOSTS=["testserver"])
class HandChoicesReachTheVote(TransactionTestCase):
    """From the page, through the press, to the counted vote: what is chosen by hand is what the Board counts by."""

    topic = counts.BoardDiscussionCountTests.topic
    facts = counts.BoardDiscussionCountTests.facts
    results = counts.BoardDiscussionCountTests.results
    begin = counts.BoardDiscussionCountTests.begin
    answer = counts.BoardDiscussionCountTests.answer
    close = counts.BoardDiscussionCountTests.close
    check_count = counts.BoardDiscussionCountTests.check_count

    def nine(self):
        """A Board of nine that has not opened, so that its rules can still be recorded by hand."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=9)
        board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        people = [founder] + [boards.seat_trustee(lo, founder, board, n) for n in range(1, 9)]
        return lo, {"credential": founder.credential, "organism_uuid": lo.organism_id}, people, board

    def press(self, lo, person, **chosen):
        """One press on a freshly opened page, with every line left alone that is not named here."""
        fixture.outside_answer(lo, person)
        client, address = signed_in(person), reverse("voting_rules_by_hand", args=[lo.organism_id])
        shown = client.get(address).context
        sent = dict.fromkeys(("take_part", "carried", "base", "abstain"), "DEFAULT") | {
            "seen": shown["seen"], "key": shown["key"]} | chosen
        answer = client.post(address, sent)
        if answer.status_code == 409 and answer.context.get("shown"):
            answer = client.post(address, sent | {"shown": answer.context["shown"]})
        return answer

    def open_board(self, scope, board):
        """Open the Board, so that it can vote."""
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())

    def test_six_recorded_by_hand_must_take_part_of_all_nine(self):
        """Six and nothing else: five For are too few to take part, and a sixth person's answer lets five carry."""
        lo, scope, people, board = self.nine()
        self.assertEqual(self.press(lo, people[0], take_part="ABSOLUTE", take_part_value="6").status_code, 302)
        self.assertEqual(self.press(lo, people[0], switch_on="on").status_code, 302)
        self.open_board(scope, board)
        for against, kind in ((0, "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION"), (1, "QUALIFIED")):
            with self.subTest(against=against):
                journey, ballot = self.begin(scope, people, board, clear=range(1, 6))
                rules = self.facts(ballot)["rules"]
                self.assertEqual((rules["total"], rules["threshold_base"], rules["quorum_form"], rules["quorum_value"]),
                                 ("SEATED_AT_CLOSE", "ELIGIBLE", "ABSOLUTE", 6))
                self.answer(journey, ballot, people[:5 + against], ["QUALIFIED"] * 5 + ["NOT_QUALIFIED"] * against)
                self.check_count(self.close(journey, ballot), total=9, eligible=6, yes=5, no=against, required=6,
                                 kind=kind, denominator=9 if against else None)

    def test_the_votes_cast_chosen_with_the_switch_is_what_the_board_counts_from(self):
        """The choice equals the value held before, and still stands against the Board's new default."""
        lo, scope, people, board = self.nine()
        self.assertEqual(self.press(lo, people[0], base="VOTES_CAST", switch_on="on").status_code, 302)
        self.open_board(scope, board)
        journey, ballot = self.begin(scope, people, board, clear=range(1, 5))
        self.assertEqual(self.facts(ballot)["rules"]["threshold_base"], "VOTES_CAST")
        self.answer(journey, ballot, people[:5], ["QUALIFIED"] * 3 + ["NOT_QUALIFIED"] * 2)
        self.check_count(self.close(journey, ballot), total=9, eligible=5, yes=3, no=2, required=5, denominator=5,
                         kind="QUALIFIED")

    def test_a_line_left_alone_never_switches_voting_on_without_its_checked_clause(self):
        """Clause 15 asks for a quorum, and the founder said it is right. A press that leaves that line alone is refused
        by name and keeps the check. The Board's page then switches voting on with the clause."""
        for quorum, value in ((THREE, 3), ("The quorum is more than half of the trustees", None)):
            with self.subTest(quorum=quorum):
                lo, scope, people, board = fixture.board_with_a_confirmed_constitution(quorum)
                fixture.yes_to_every_suggestion(lo, people[0])
                before = voting_rules.checked(lo)[("BOARD", "take_part")]
                self.assertIsNotNone(before.clause_id)
                for chosen in ({}, {"abstain": "yes"}):
                    refused = self.press(lo, people[0], switch_on="on", **chosen)
                    self.assertContains(refused, "Clause 15</a> gives your rule for this line: how many must take part.", status_code=409)
                    self.assertContains(refused, "<p>Nothing was recorded.</p>", status_code=409)
                    self.assertContains(refused, "<p>You left it at INTEVIA's default.</p>", status_code=409)
                    self.assertContains(refused, "#board-take-part", status_code=409)
                    self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
                self.assertEqual(voting_rules.checked(lo)[("BOARD", "take_part")].pk, before.pk)
                fixture.switch_voting_on(signed_in(people[0]), lo)
                held = cq.settings(**scope)["settings"]
                self.assertEqual((held["enabled"], held["provisions"][0]["provision"], held["provisions"][0]["value"]["quorum_value"]),
                                 (True, "15", value))

    def test_a_basis_chosen_alone_does_not_drop_a_checked_share(self):
        """Two thirds is checked beside its clause. Choosing only what it is counted from must not turn it into a majority."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution(THREE)
        fixture.yes_to_every_suggestion(lo, people[0])
        clause = voting_rules.checked(lo)[("BOARD", "take_part")].clause
        two_thirds = {"threshold": "FRACTION", "numerator": 2, "denominator": 3, "threshold_base": "VOTES_CAST"}
        voting_rules.say(lo, people[0], "BOARD", "carried", two_thirds, clause)
        self.assertContains(self.press(lo, people[0], base="ELIGIBLE"), "what counts as carried", status_code=409)
        self.assertEqual(voting_rules.checked(lo)[("BOARD", "carried")].rule["numerator"], 2)
        chosen = self.press(lo, people[0], base="ELIGIBLE", carried="2/3")
        self.assertEqual(chosen.status_code, 302)
        said = voting_rules.checked(lo)[("BOARD", "carried")].rule
        self.assertEqual((said["numerator"], said["denominator"], said["threshold_base"]), (2, 3, "ELIGIBLE"))
