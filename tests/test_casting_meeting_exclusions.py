from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import essential_answers, meeting_rules, models, voting_rules
from src.intevia.services import constitution_reader as reader, cq
from tests import test_voting_rules_with_database as fixture
from tests.test_uc1_office_page import signed_in

CASES = [
("D1", "The Chair has a casting vote except at meetings.", "BLOCK"),
("D2", "The Chair has one ordinary vote but no casting vote at a meeting.", "ASK"),
("D3", "The Chair has a casting vote, not at a meeting but for written resolutions.", "BLOCK"),
("01", "The Chair has a casting vote save at meetings.", "BLOCK"),
("02", "The Chair has a casting vote other than at any meeting.", "BLOCK"),
("03", "The Chair has a casting vote, except during a Board meeting.", "BLOCK"),
("04", "The Chair may use a casting vote, but never at a meeting.", "BLOCK"),
("05", "The Chair has a casting vote, but no casting vote at meetings.", "BLOCK"),
("06", "The Chair has an ordinary vote and no casting vote at a meeting.", "ASK"),
("07", "The Treasurer has one vote but no casting vote at a meeting.", "ASK"),
("08", "The person who chairs the meeting has a casting vote at meetings.", "MEETING"),
("09", "The Chair has a casting vote at meetings only.", "MEETING"),
("10", "The Chair has a casting vote at a meeting but not on written resolutions.", "MEETING"),
("11", "The Chair has a casting vote on written resolutions.", "BLOCK"),
("12", "The Chair has a casting vote at meetings and on written resolutions.", "BLOCK"),
("13", "The Chair has no casting vote outside meetings.", "CLEAR"),
("14", "There shall be no casting vote.", "CLEAR"),
("15", "The Chair shall not in any circumstances have a casting vote.", "CLEAR"),
("16", "If the votes are tied, the Chair has a casting vote.", "ASK"),
("17", "The President may have a casting vote.", "ASK"),
("18", "The Chair has a casting vote only on procedural questions.", "ASK"),
("19", "The Chair has a casting vote except at meetings where the budget is agreed.", "ASK"),
("20", "The Chair has no casting vote at meetings and outside meetings.", "CLEAR"),
("FILM", "The chair has no casting vote on them.", "CLEAR"),
]


def clause(words):
    return SimpleNamespace(pk=1, number="1", heading="Decisions of trustees", section="", words=words)


def status(row):
    return "BLOCK" if row["blocked"] else "ASK" if row["asked"] else "MEETING" if row["meeting"] else "CLEAR"


class CastingMeetingExclusionsTests(SimpleTestCase):
    def test_a_meeting_exclusion_never_becomes_permission_to_cast_only_at_meetings(self):
        for name, words, expected in CASES:
            with self.subTest(name=name, words=words):
                row, = essential_answers.casting([clause(words)])
                self.assertEqual(status(row), expected)
                if name in ("D1", "D3", "01", "02", "03", "04", "05"):
                    self.assertFalse(row["meeting"])
                    self.assertEqual(row["answer"], "")
                    self.assertEqual(reader.casting_vote(words), ("", reader.CASTING_UNSURE))
        for _, words, _ in CASES[:3]:
            rule = meeting_rules.read([dict(id=1, heading="Decisions of trustees", section="", words=words,
                                            omitted="", checked=True, facts=[])])["casting"]
            self.assertTrue(rule["unclear"])
            self.assertIsNone(rule["value"])
            self.assertEqual(rule["citations"], [{"clause": 1, "scope": "BOTH"}])
        self.assertEqual(reader.casting_vote(CASES[-1][1]), (reader.NOBODY_CASTS, ""))
        more = "The Chair has a casting vote except at meetings of the charity trustees."
        self.assertEqual(status(essential_answers.casting([clause(more)])[0]), "BLOCK")
        earlier = "The Chair has a casting vote on written resolutions but no casting vote at a meeting."
        self.assertEqual(status(essential_answers.casting([clause(earlier)])[0]), "BLOCK")
        named = "The President has a casting vote except at meetings."
        self.assertEqual(status(essential_answers.casting([clause(named)])[0]), "BLOCK")
        uncertain_denial = "The President has no casting vote except at meetings."
        self.assertEqual(status(essential_answers.casting([clause(uncertain_denial)])[0]), "ASK")
        leading = "Except at meetings, the Chair has a casting vote."
        self.assertEqual(status(essential_answers.casting([clause(leading)])[0]), "BLOCK")
        # Reversing the polarity does not turn a denial outside meetings into a grant outside them.
        inverse = "The Chair has no casting vote except at meetings."
        self.assertIsNone(reader.casting_meeting_scope(inverse))
        row, = essential_answers.casting([clause(inverse)])
        self.assertFalse(row["blocked"])

    def test_a_grant_that_may_hold_away_from_a_meeting_is_asked_about_and_never_taken_as_meetings_only(self):
        """A casting vote with an exception, a limit or a second sentence about meetings is put to a person; a plain rule for meetings, and a denial everywhere else, ask nothing."""
        for words in ("The Chair has a casting vote except at general meetings.", "Except at an annual general meeting, the Chair has a casting vote.",
                      "Unless at a meeting, the Chair has a casting vote.", "The Chair has a casting vote not only at a meeting but also on written resolutions.",
                      "The Chair’s casting vote is not confined to meetings.", "The Chair has a casting vote. This does not apply at meetings.",
                      "The Chair has a casting vote in every decision taken otherwise than at a meeting.",
                      "The Chair has a casting vote, which cannot be used at a meeting.", "The Chair has a casting vote at any time, including at a meeting."):
            with self.subTest(words=words):
                row, = essential_answers.casting([clause(words)])
                self.assertEqual((status(row), list(dict(row["options"]))), ("ASK", ["MEETING", "SILENT", "OUTSIDE"]))
        for words in ("The Chair has no casting vote except at a general meeting.", "Other than at a meeting, nobody has a casting vote.",
                      "The Chair has a casting vote at a meeting but not on written resolutions.",
                      "In the case of an equality of votes at a meeting, the person who chairs the meeting has a second or casting vote."):
            with self.subTest(words=words):
                row, = essential_answers.casting([clause(words)])
                self.assertEqual(status(row), "MEETING")

    def test_a_next_sentence_that_takes_it_away_from_meetings_gives_no_holder_there(self):
        """"This does not apply at meetings" leaves a Board meeting with no holder to take for granted; a next sentence about another matter changes nothing."""
        for after, holder in (("This does not apply at meetings.", None), ("This applies to every decision.", {"holder": "CHAIR"})):
            with self.subTest(after=after):
                read = meeting_rules.read([dict(id=1, number="9", heading="Decisions of the trustees", section="", omitted=False, facts=[],
                                                words="The Chair has a casting vote. " + after)])
                self.assertEqual(read["casting"]["value"], holder)

    def test_a_denial_at_a_meeting_does_not_offer_meetings_only_as_an_answer(self):
        words = CASES[1][1]
        kept = {"casting": [{"source": 1, "words": words, "where": "MEETING"}]}
        row, = essential_answers.casting([clause(words)], kept)
        self.assertEqual(status(row), "ASK")
        self.assertIsNone(row["where"])
        self.assertNotIn("MEETING", dict(row["options"]))
        panel = dict(copy=1, mark="fixture", ties=[row], asked=[row], questions=[])
        with patch.object(voting_rules, "_write_check") as write:
            with self.assertRaisesMessage(ValueError, essential_answers.TIE_UNSAID):
                essential_answers.save(None, None, panel, {"mark": "fixture", "where_0": "MEETING"})
            write.assert_not_called()
            essential_answers.save(None, None, panel, {"mark": "fixture", "where_0": "OUTSIDE"})
            rule = write.call_args.kwargs["rule"]
            self.assertTrue(rule["casting_block"])
            self.assertEqual(essential_answers.reason(rule), essential_answers.TIE_OUTSIDE)


@override_settings(ALLOWED_HOSTS=["testserver"])
class CastingExclusionsGateTests(TransactionTestCase):
    def test_the_explicit_outside_grants_keep_the_voting_switch_off_after_answers(self):
        lo, scope, people, _ = fixture.board_with_a_confirmed_constitution()
        founder = people[0]
        copy = essential_answers.constitution_import.approved(lo)
        for position, (_, words, _) in enumerate(CASES[:3], 98):
            models.ConstitutionClause.objects.create(
                reading=copy, position=position, number=str(position), heading="Decisions of trustees",
                checked=True, words=words)
        panel = essential_answers.panel(lo)
        self.assertEqual([status(row) for row in panel["ties"][-3:]], ["BLOCK", "ASK", "BLOCK"])
        asked, = panel["asked"]
        sent = dict(mark=panel["mark"], members="NO", abstain="NO", participates="SILENT")
        essential_answers.save(lo, founder, panel, sent | {asked["key"]: "SILENT"})
        fixture.yes_to_every_suggestion(lo, founder)
        self.assertEqual(essential_answers.problem(lo), essential_answers.TIE_BLOCK)
        page = signed_in(founder).get(reverse("voting_rules_check", args=[lo.organism_id]))
        self.assertContains(page, essential_answers.TIE_BLOCK)
        self.assertNotContains(page, "Clause 98 · Meetings only")
        self.assertNotContains(page, "Clause 100 · Meetings only")
        with self.assertRaises(cq.CQRefused) as refused:
            cq.change_settings(**scope, changes={"enabled": True}, predecessor=cq.settings(**scope)["version"],
                               request_uuid=uuid4())
        self.assertEqual(refused.exception.code, "CQ_ESSENTIALS")
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
