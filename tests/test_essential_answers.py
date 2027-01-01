from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import essential_answers, voting_rules
from src.intevia.services import cq
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class EssentialAnswers(TransactionTestCase):
    def test_the_switch_needs_both_casting_answers(self):
        """Losing one of two answers keeps voting off even if the remaining answer is valid."""
        from core import models
        from tests.cq_settings_support import record_outside_answer
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        founder = people[0]
        copy = essential_answers.constitution_import.approved(lo)
        for pos, person in ((98, "Chair"), (99, "President")):
            models.ConstitutionClause.objects.create(reading=copy, position=pos, number=str(pos), heading="Voting",
                                                     checked=True, words=f"The {person} has a casting vote.")
        record_outside_answer(lo.organism_id)
        for (body, line), item in voting_rules.suggested(lo).items():
            if body == "BOARD":
                voting_rules.say(lo, founder, body, line, item["rule"], next(iter(item["clauses"]), None))
        panel = essential_answers.panel(lo)
        self.assertEqual(len(panel["asked"]), 2)
        sent = dict(mark=panel["mark"], members="NO", abstain="NO", participates="SILENT", where_0="MEETING", where_1="SILENT")
        complete = essential_answers.save(lo, founder, panel, sent).rule
        partial = dict(complete, casting=complete["casting"][:1])
        voting_rules._write_check(lo, body="BOARD", line="essentials", rule=partial, checked_by=founder)
        with self.subTest(route="by hand"):
            client = signed_in(founder)
            address = reverse("voting_rules_by_hand", args=[lo.organism_id])
            data = dict(key=str(uuid4()), seen=client.get(address).context["seen"], take_part="ABSOLUTE", take_part_value="3",
                        carried="MAJORITY", base="VOTES_CAST", abstain="no", switch_on="on")
            self.assertContains(client.post(address, data), essential_answers.TIE_ASK, status_code=409)
        with self.subTest(route="database"):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.change_settings(**scope, changes={"enabled": True}, predecessor=cq.settings(**scope)["version"], request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_ESSENTIALS")
        voting_rules._write_check(lo, body="BOARD", line="essentials", rule=complete, checked_by=founder)
        fixture.switch_voting_on(signed_in(founder), lo)
        self.assertTrue(cq.settings(**scope)["settings"]["enabled"])

    def test_no_switch_before_all_essential_answers(self):
        """Neither switch nor a direct settings write can open an incomplete or uncountable imported rule set."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        founder = people[0]
        client = signed_in(founder)
        route = reverse("voting_rules_check", args=[lo.organism_id])
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(lo.organism_id)
        for (body, line), item in voting_rules.suggested(lo).items():
            if body == "BOARD":
                voting_rules.say(lo, founder, body, line, item["rule"], next(iter(item["clauses"]), None))
        page = client.get(route)
        self.assertContains(page, "May a trustee abstain?")
        self.assertNotContains(page, 'value="YES" checked')
        mark = page.context["essential"]["mark"]
        sent = dict(mark=mark, essentials="save", members="NO", abstain="YES")
        self.assertEqual(client.post(route, sent).status_code, 409)
        self.assertFalse(essential_answers.answers(lo))

        def refused():
            with self.assertRaises(cq.CQRefused) as denied:
                cq.change_settings(**scope, changes={"enabled": True}, predecessor=cq.settings(**scope)["version"],
                                   request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_ESSENTIALS")
            self.assertFalse(cq.settings(**scope)["settings"]["enabled"])

        refused()
        blocked = client.post(route, sent | {"participates": "NO"}, follow=True)
        self.assertContains(blocked, "INTEVIA counts every abstention as taking part.")
        refused()
        self.assertEqual(client.post(route, sent | {"participates": "YES"}).status_code, 409)
        sent.update(mark=blocked.context["essential"]["mark"], participates="YES")
        response = client.post(route, sent, follow=True)
        self.assertEqual([c["body"] for c in response.context["cards"]], ["BOARD", "BOARD"])
        refused()
        fixture.switch_voting_on(client, lo)
        actual = cq.settings(**scope)["settings"]
        self.assertTrue(actual["enabled"])
        self.assertTrue(actual["abstention"])

    def test_a_clause_that_ends_in_a_space_the_page_takes_off_can_still_switch_voting_on(self):
        """Where every page says the rules are checked, the switch does not refuse them for a space at a clause's end."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        founder = people[0]
        copy = essential_answers.constitution_import.approved(lo)
        for clause in copy.clauses.all():
            clause.words += "\u00a0\u2003\x0c"
            clause.save(update_fields=["words"])
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(lo.organism_id)
        for (body, line), item in voting_rules.suggested(lo).items():
            if body == "BOARD":
                voting_rules.say(lo, founder, body, line, item["rule"], next(iter(item["clauses"]), None))
        panel = essential_answers.panel(lo)
        essential_answers.save(lo, founder, panel, dict(mark=panel["mark"], members="NO", abstain="NO", participates="YES"))
        self.assertEqual((essential_answers.problem(lo), list(voting_rules.to_check(lo))), ("", []))
        fixture.switch_voting_on(signed_in(founder), lo)
        self.assertTrue(cq.settings(**scope)["settings"]["enabled"])

    def test_discussion_cannot_use_a_casting_vote(self):
        """A casting vote outside meetings prevents both routes to enablement even after the other checks."""
        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        from core import models
        copy = essential_answers.constitution_import.approved(lo)
        models.ConstitutionClause.objects.create(
            reading=copy, position=98, number="98", heading="Decisions outside a meeting", checked=True,
            words="If the votes are equal, the chair has a casting vote.")
        fixture.yes_to_every_suggestion(lo, people[0])
        self.assertEqual(essential_answers.problem(lo), essential_answers.TIE_BLOCK)
        self.assertContains(signed_in(people[0]).get(reverse("voting_rules_check", args=[lo.organism_id])),
                            essential_answers.TIE_BLOCK)
        with self.assertRaises(cq.CQRefused) as refused:
            cq.change_settings(**scope, changes={"enabled": True}, predecessor=cq.settings(**scope)["version"],
                               request_uuid=uuid4())
        self.assertEqual(refused.exception.code, "CQ_ESSENTIALS")

    def test_a_casting_vote_that_names_no_meeting_is_asked_about_and_the_switch_follows_the_answer(self):
        """Four clauses that name no meeting are asked where the casting vote holds, four that name one are not, and only "outside meetings too" keeps voting off."""
        from types import SimpleNamespace
        from core import models, rules_in_force
        chair, equal = "If the votes are equal, the chair has a casting vote.", "In the case of an equality of votes"
        second = equal + ", the chair shall have a second or casting vote."
        rows = [("Decisions of the trustees", chair, True), ("Voting", second, True), ("Proceedings of trustees", second, True),
                ("The Chair", "The Chair has a casting vote.", True),
                ("Meetings of the trustees", chair, False),
                ("Decisions of the trustees", "At a meeting of the trustees, if the votes are equal, the person chairing the meeting has a casting vote.", False),
                ("Proceedings of trustees", equal + " at a meeting, the chair of the meeting shall have a second or casting vote.", False),
                ("The Chair", "The Chair has a casting vote at meetings of the trustees.", False)]
        answered = dict(copy=1, members="NO", abstain="NO", participates="SILENT")
        for number, (heading, words, asked) in enumerate(rows, 1):
            tie, = essential_answers.casting([SimpleNamespace(pk=number, number=str(number), heading=heading, words=words, section="")])
            self.assertEqual((tie["asked"], tie["meeting"], tie["blocked"], tie["where"]), (asked, not asked, False, None), words)
            self.assertEqual(tie["question"], "Where does the Chair’s casting vote hold?" if asked else "", words)
            for where, stops in (("MEETING", ""), ("SILENT", ""), ("OUTSIDE", essential_answers.TIE_OUTSIDE), (None, essential_answers.TIE_ASK)):
                said = [dict(source=number, words=words, where=where)] if asked else []
                self.assertEqual(essential_answers.reason(answered | {"casting": said}), stops if asked else "", (words, where))
        president, = essential_answers.casting([SimpleNamespace(pk=9, number="9", heading="Voting", section="",
                                                                words="If the votes are equal, the President shall have a casting vote.")])
        self.assertEqual(president["question"], "Where does the casting vote of the President hold?")

        lo, scope, people, board = fixture.board_with_a_confirmed_constitution()
        founder, client, route = people[0], signed_in(people[0]), reverse("voting_rules_check", args=[lo.organism_id])
        clause = models.ConstitutionClause.objects.create(reading=essential_answers.constitution_import.approved(lo), position=98,
                                                          number="98", heading=rows[0][0], checked=True, words=chair)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(lo.organism_id)
        for (body, line), item in voting_rules.suggested(lo).items():
            if body == "BOARD":
                voting_rules.say(lo, founder, body, line, item["rule"], next(iter(item["clauses"]), None))
        page = client.get(route)
        self.assertContains(page, "Where does the Chair’s casting vote hold?")
        for value in essential_answers.WHERE:
            self.assertNotContains(page, f'value="{value}" checked')
        sent = dict(mark=page.context["essential"]["mark"], essentials="save", members="NO", abstain="NO", participates="SILENT")
        self.assertEqual(client.post(route, sent).status_code, 409, "Nothing is ticked beforehand, and nothing is assumed.")

        def refused():
            with self.assertRaises(cq.CQRefused) as denied:
                cq.change_settings(**scope, changes={"enabled": True}, predecessor=cq.settings(**scope)["version"], request_uuid=uuid4())
            self.assertEqual(denied.exception.code, "CQ_ESSENTIALS")

        outside = client.post(route, sent | {"where_0": "OUTSIDE"}, follow=True)
        self.assertContains(outside, essential_answers.TIE_OUTSIDE)
        refused()
        # The switch reads the answer itself, and not a mark that the page left beside it.
        kept = dict(essential_answers.latest(lo).rule)
        del kept["casting_block"]
        voting_rules._write_check(lo, body="BOARD", line="essentials", rule=kept, checked_by=founder)
        refused()
        again = client.get(route + "?answers=change")
        saved = client.post(route, sent | {"mark": again.context["essential"]["mark"], "where_0": "MEETING"}, follow=True)
        self.assertContains(saved, essential_answers.TIE_FOLLOWS)
        self.assertEqual(essential_answers.problem(lo), "")
        fixture.switch_voting_on(client, lo)
        self.assertTrue(cq.settings(**scope)["settings"]["enabled"])
        tie = next(line for line in rules_in_force.read(lo) if (line["body"], line["line"]) == ("BOARD", "tie"))
        self.assertEqual((tie["source"], tie["by"], [c["number"] for c in tie["clauses"]]), ("check", founder.pk, ["98"]))
        self.assertIn("The casting vote in clause 98 holds at meetings only", tie["words"])


class MixedClauses(SimpleTestCase):
    def test_denial_outside_meetings_does_not_stop_discussion(self):
        """A denial of a casting vote outside meetings is not a grant of that vote."""
        from types import SimpleNamespace
        for words in ("The Chair has no casting vote outside meetings.",
                      "The Chair does not have a casting vote outside a meeting.",
                      "Outside meetings, the Chair has no casting vote.",
                      "The Chair has no casting vote on written resolutions.",
                      "The Chair has no casting vote at meetings and outside meetings.",
                      "The Chair has a casting vote at meetings but not outside meetings."):
            tie, = essential_answers.casting([SimpleNamespace(pk=1, number="1", heading="Voting", words=words, section="")])
            with self.subTest(words=words):
                self.assertEqual((tie["asked"], tie["blocked"]), (False, False))

    def test_both_places_is_not_an_unanswered_question(self):
        """An express grant in both places cannot be answered as meetings only."""
        from types import SimpleNamespace
        for places in ("at meetings and outside meetings", "at or outside a meeting",
                       "outside meetings and at meetings", "in Discussion and at meetings",
                       "at meetings and on written resolutions"):
            words = f"The Chair has a casting vote {places}."
            tie, = essential_answers.casting([SimpleNamespace(pk=1, number="1", heading="Voting", words=words, section="")])
            with self.subTest(places=places):
                self.assertEqual((tie["asked"], tie["blocked"]), (False, True))

    def test_the_greater_quorum_keeps_its_rounding_at_the_meeting(self):
        """The greater quorum uses both limbs and only an unambiguous rounding instruction."""
        from core import meeting_rules
        share = "one third of the trustees in office, rounded up to a whole number"
        for pair in (f"{share}, or three", f"three or {share}"):
            sentence = f"The quorum is {pair}, whichever is greater."
            line = meeting_rules.read([dict(id=4, heading="Meetings of trustees", section="", omitted="",
                                            words=sentence, facts=[])])["quorum"]
            self.assertEqual(line["citations"], [{"clause": 4, "scope": "MEETING"}])
            rule = line["value"]
            values = {**rule, **rule["share"]}
            self.assertEqual([voting_rules.needed(values, size) for size in (5, 9, 10)], [3, 3, 4])
            self.assertEqual(voting_rules._quorum(sentence.replace("up", "down"))[0]["share"]["quorum_share_rounding"], "DOWN")
        incomplete = "The quorum is three or one half of the trustees, whichever is greater."
        self.assertIsNone(voting_rules._quorum(incomplete)[0])
        self.assertIsNone(voting_rules._quorum(incomplete, "NEAREST")[0])
        self.assertIsNone(voting_rules._quorum(incomplete.replace("greater", "greater unless adjourned"))[0])

    def test_birth_does_not_lend_the_general_meeting_rule_to_discussion(self):
        """Birthing keeps a general meeting's quorum and majority together under meetings alone."""
        from unittest.mock import patch
        from tests.test_voting_rules_from_constitution import fact
        heading = "General meetings of members"
        quorum = fact("quorum", "The quorum is five members.", "5", heading)
        majority = fact("majority", "two thirds of the votes cast", "5", heading)
        quorum.pk, majority.pk = 1, 2
        majority.quote = "A decision needs two thirds of the votes cast."
        with patch.object(voting_rules, "owners", return_value=([quorum, majority], {}, True, set())), \
             patch.object(voting_rules.answers, "kept", return_value=None), \
             patch.object(voting_rules.constitution_import, "approved", return_value=None):
            shown = voting_rules.for_organisation(object())["bodies"][-1]
        self.assertEqual([line["words"] for line in shown["meeting_lines"]],
                         ["At least 5 people", "At least two thirds", "The votes cast"])
        self.assertFalse(any("Clause 5" in line["source"] for line in shown["lines"]))
