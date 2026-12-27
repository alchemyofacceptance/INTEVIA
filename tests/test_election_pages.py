"""The election pages say in plain words how a vacant Board office is filled, and offer the way to begin."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import NoReverseMatch, reverse

from core import election_pages as pages

ORG, OFFICE, BOARD, BINDING = uuid4(), uuid4(), uuid4(), uuid4()
RULE = {"binding_uuid": BINDING, "version_id": 7, "version_number": 3, "provision": "Bylaw 7.2",
        "rule": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
SETTINGS = {"enabled": True, "preparation_days": 3, "clarity_stage": False, "clarity_days": 7, "vote_days": 7,
            "quorum_form": "MAJORITY", "quorum_value": None, "threshold_base": "VOTES_CAST", "threshold": "MAJORITY",
            "numerator": None, "denominator": None, "abstention": False}


class VacantOfficeTests(SimpleTestCase):
    def vacancy(self, *, rules=(RULE,), called=None, record=None, can_start=True, fills=()):
        readers = pages.election_pages
        with patch.object(readers, "office_rules", return_value=list(rules)), \
                patch.object(readers, "vacancy_rules", return_value=list(fills)), \
                patch.object(readers, "open_call", return_value=called), \
                patch.object(readers, "open_vacancy", return_value=record):
            return pages.office_vacancy(object(), ORG, OFFICE, {"code": "CHAIR", "label": "Chair"}, BOARD, can_start)

    def test_one_board_rule_names_the_bylaw_and_offers_the_call_to_a_person_who_can_start_a_topic(self):
        """A vacant office with one Board rule names its bylaw; only a person who can start a Board Topic is offered the call."""
        offered = self.vacancy()
        self.assertEqual((offered["state"], offered["rule"]), ("rule", "Bylaw 7.2 · Version 3"))
        self.assertEqual(offered["url"], reverse("election_call", args=(ORG, OFFICE)))
        self.assertIsNone(self.vacancy(can_start=False)["url"], "A reader who cannot start a Board Topic must not be offered the call.")
        page = render_to_string("core/components/office_vacancy.html", {"vacancy": offered})
        self.assertIn("Your organisation's rule says the Board elects this office.", page)
        self.assertIn(">Call an election</a>", page)

    def test_an_office_with_no_rule_is_told_to_add_one_and_is_offered_none(self):
        """With no readable rule the page says so, links to where the rule is added and offers no election."""
        silent = self.vacancy(rules=())
        self.assertEqual((silent["state"], silent["message"]), ("silent", pages.SILENT))
        try:
            expected = reverse("election_rule", args=(ORG,))
        except NoReverseMatch:
            expected = reverse("organisation_laws", args=(ORG,))
        self.assertEqual(silent["url"], expected)
        page = render_to_string("core/components/office_vacancy.html", {"vacancy": silent})
        self.assertIn("Add the rule to your bylaws.", page)
        self.assertNotIn("Call an election", page)

    def test_an_election_already_called_is_shown_and_cannot_be_called_twice(self):
        """Once an election is open for the office, the page links to it and no longer offers the call."""
        thread, when = uuid4(), datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
        called = self.vacancy(called={"thread_uuid": thread, "effective_at": when},
                              record={"effective_at": datetime(2026, 11, 30, tzinfo=timezone.utc)})
        self.assertEqual((called["state"], called["url"]),
                         ("called", reverse("discussion_topic", args=(ORG, BOARD, thread))))
        page = render_to_string("core/components/office_vacancy.html", {"vacancy": called})
        self.assertIn("Since <time", page)
        self.assertIn("An election has been called on", page)
        self.assertIn(">View the election</a>", page)
        self.assertNotIn("Call an election", page)

    def test_the_call_page_states_the_rule_and_the_true_source_of_its_periods(self):
        """The facts say who votes, what wins, the quorum and term, and that the periods come from the voting settings."""
        plan = {"body": "GOVERNANCE", "nomination": "C", "term": {"end": "2028-12-31T23:59:59+00:00"},
                "counting": {"quorum_form": "ABSOLUTE", "quorum_value": 3, "abstention": True}}
        facts = dict(pages.rule_facts(plan, SETTINGS, "Bylaw 7.2 · Version 3"))
        self.assertEqual((facts["Rule"], facts["Who votes"], facts["Term"]), ("Bylaw 7.2 · Version 3", "The Board", "Until 31 December 2028"))
        self.assertEqual(facts["Decided by"], "More than half of the votes cast. A tie elects nobody.")
        self.assertEqual(facts["Quorum"], "At least 3 of those who may vote must take part.")
        self.assertEqual(facts["Abstaining"], "A voter may abstain.")
        self.assertIn("up to 3 days", facts["Periods"])
        self.assertNotIn("clear on the list", facts["Periods"], "Clarity is off in these settings and must not be promised.")
        self.assertIn("These come from your organisation's voting settings.", facts["Periods"])
        self.assertEqual(facts["Notice"], "Your rule asks for no notice.")


CIRCLE, THREAD = uuid4(), uuid4()
ME, PRIYA, AMARA = uuid4(), uuid4(), uuid4()
WHEN = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def person(identity, name):
    return {"person": identity, "membership_uuid": uuid4(), "name": name}


def nominated(identity, name, *, by="Priya Nair", stood=False, accepted=False, withdrawn=False):
    return {"nomination": uuid4(), "person": identity, "name": name, "nominated_by": by, "stood": stood,
            "accepted": accepted, "withdrawn": withdrawn, "statement": "", "assignment": uuid4(), "effective_at": WHEN}


class NominationTests(SimpleTestCase):
    def panel(self, rows=(), *, route="C", phase="PREPARATION", holds_office=False):
        from types import SimpleNamespace

        request = SimpleNamespace(user=SimpleNamespace(pk=1), session=SimpleNamespace(session_key="session"))
        election = {"plan": {"place": "CHAIR", "nomination": route, "type": "OFFICE"}, "reader": ME, "phase": phase,
                    "deadline": WHEN, "holds_office": holds_office, "rows": list(rows),
                    "people": [person(ME, "Tom Okafor"), person(PRIYA, "Priya Nair"), person(AMARA, "Amara Bello")]}
        with patch.object(pages.election_pages, "nominations", return_value=election), \
             patch.object(pages.election_pages, "ballot", return_value=None):
            return pages.nominations_panel(request, ORG, CIRCLE, THREAD)

    def test_a_person_nominated_by_another_waits_until_they_accept_or_decline(self):
        """A nominee is shown as waiting, and only they are offered Accept nomination and Decline."""
        panel = self.panel([nominated(PRIYA, "Priya Nair", stood=True), nominated(ME, "Tom Okafor")])
        self.assertEqual([(row["name"], row["state"]) for row in panel["rows"]],
                         [("Priya Nair", "accepted"), ("Tom Okafor", "waiting")])
        self.assertNotIn("accept_url", panel["rows"][0], "Nobody may answer another person's nomination.")
        self.assertEqual(panel["rows"][1]["accept_url"], reverse("election_accept", args=(ORG, CIRCLE, THREAD)))
        page = render_to_string("core/components/election_nominations.html", {"election": panel})
        self.assertIn("<strong>Priya Nair nominated you for Chair.</strong> You are a candidate only if you accept.", page)
        self.assertIn("Not a candidate until they accept.", page)
        self.assertIn(">Accept nomination</button>", page)
        self.assertIn(">Decline</button>", page)

    def test_who_may_stand_and_who_may_nominate_another_follows_the_bylaws_route(self):
        """The form offers only what the bylaw's nomination route allows this reader."""
        own = "Myself · Tom Okafor"
        for route, holds_office, expected in (("C", False, [own]), ("B", False, None),
                                              ("B", True, ["Amara Bello", "Priya Nair"]),
                                              ("A", False, [own, "Amara Bello", "Priya Nair"])):
            with self.subTest(route=route, holds_office=holds_office):
                choices = self.panel(route=route, holds_office=holds_office).get("choices")
                self.assertEqual(sorted(label for _, label in choices) if choices else None,
                                 sorted(expected) if expected else None)
        taken = self.panel([nominated(ME, "Tom Okafor", stood=True)], route="C")
        self.assertNotIn("choices", taken, "A person already on the list must not be offered the form again.")

    def test_once_nominations_close_nobody_is_added_and_a_candidate_may_still_withdraw(self):
        """After nominations close the form is gone; a candidate keeps Withdraw my name until voting ends."""
        panel = self.panel([nominated(ME, "Tom Okafor", stood=True)], route="A", phase="VOTING")
        self.assertFalse(panel["open"])
        self.assertNotIn("choices", panel)
        self.assertEqual(panel["rows"][0]["withdraw_url"], reverse("election_decline", args=(ORG, CIRCLE, THREAD)))
        page = render_to_string("core/components/election_nominations.html", {"election": panel})
        self.assertIn(">Withdraw my name</button>", page)
        self.assertNotIn("Voting opens when nominations close", page)


class BallotAndResultTests(SimpleTestCase):
    def panel(self, ballot, rows, *, phase="VOTING"):
        from types import SimpleNamespace

        request = SimpleNamespace(user=SimpleNamespace(pk=1), session=SimpleNamespace(session_key="session"))
        election = {"plan": {"place": "TREASURER", "nomination": "C", "type": "OFFICE"}, "reader": ME, "phase": phase,
                    "deadline": WHEN, "holds_office": False, "rows": rows, "people": [], "role": OFFICE}
        with patch.object(pages.election_pages, "nominations", return_value=election), \
                patch.object(pages.election_pages, "ballot", return_value=ballot):
            return pages.nominations_panel(request, ORG, CIRCLE, THREAD)

    def test_the_ballot_offers_the_candidates_by_name_and_promises_no_names_in_the_result(self):
        """A voter chooses among the candidates who accepted, and is told the result shows totals only."""
        rows = [nominated(PRIYA, "Priya Nair", stood=True), nominated(AMARA, "Amara Bello", stood=True)]
        ballot = {"phase": "VOTING", "ballot": uuid4(), "own_receipt": None, "may_vote": True, "abstention": False,
                  "eligible": 5, "participated": 2, "slate": [{"person": PRIYA}, {"person": AMARA}]}
        voting = self.panel(ballot, rows)["voting"]
        self.assertEqual(voting["options"], [(str(PRIYA), "Priya Nair"), (str(AMARA), "Amara Bello")])
        self.assertEqual((voting["count"], voting["legend"]), ("2 of 5 have voted.", "Your choice for Treasurer"))
        page = render_to_string("core/components/election_nominations.html", {"election": self.panel(ballot, rows)})
        self.assertIn("The result shows totals only. Nobody can see how you voted", page)
        self.assertIn(">Submit my vote</button>", page)
        voted = self.panel(dict(ballot, own_receipt=uuid4(), may_vote=False), rows)["voting"]
        self.assertTrue(voted["voted"])
        self.assertNotIn("options", voted, "A person who has voted must not be offered the ballot again.")

    def test_one_candidate_is_voted_for_or_against(self):
        """With a single candidate the ballot asks For or Against that person, and Abstain only where the rule allows it."""
        rows = [nominated(PRIYA, "Priya Nair", stood=True)]
        ballot = {"phase": "VOTING", "ballot": uuid4(), "own_receipt": None, "may_vote": True, "abstention": True,
                  "eligible": 3, "participated": 0, "slate": [{"person": PRIYA}]}
        self.assertEqual(self.panel(ballot, rows)["voting"]["options"],
                         [("QUALIFIED", "For Priya Nair"), ("NOT_QUALIFIED", "Against Priya Nair"), ("ABSTAIN", "Abstain")])

    def test_the_result_names_who_was_elected_the_office_the_term_and_the_totals(self):
        """A valid result says who is elected to which office and for what term, with totals and no voter's name."""
        rows = [nominated(PRIYA, "Priya Nair", stood=True), nominated(AMARA, "Amara Bello", stood=True)]
        count = {"kind": "QUALIFIED", "winner": str(PRIYA), "eligible": 5, "participated": 5, "required": 3,
                 "totals": {str(PRIYA): 3, str(AMARA): 2}}
        ballot = {"phase": "RESULT", "ballot": uuid4(), "result": {"count": count}, "slate": [],
                  "effect": {"term_start": WHEN, "term_end": datetime(2028, 12, 31, tzinfo=timezone.utc)}}
        result = self.panel(ballot, rows, phase="RESULT")["result"]
        self.assertEqual((result["valid"], result["outcome"]), (True, "Priya Nair is elected Treasurer."))
        self.assertEqual(result["totals"], ["Priya Nair: 3 votes", "Amara Bello: 2 votes"])
        self.assertEqual(result["office_url"], reverse("office_page", args=(ORG, OFFICE)))
        page = render_to_string("core/components/election_nominations.html", {"election": {"rows": [], "result": result}})
        self.assertIn("Priya Nair is elected Treasurer.", page)
        self.assertIn("to <time datetime=\"2028-12-31", page)
        self.assertIn("5 of 5 who could vote took part. The totals show no names.", page)

    def test_too_few_voters_makes_the_election_not_valid_and_elects_nobody(self):
        """An election short of its quorum is shown as not valid, with the numbers, and names no winner."""
        count = {"kind": "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION", "winner": None, "eligible": 5, "participated": 2,
                 "required": 3, "totals": {str(PRIYA): 2}}
        words = pages.result_words(count, {str(PRIYA): "Priya Nair"}, "Treasurer")
        self.assertEqual((words["valid"], words["lead"]), (False, "This election is not valid."))
        self.assertEqual(words["outcome"], "2 of 5 who could vote took part. At least 3 were needed. " + pages.NOBODY)
        self.assertEqual(words["totals"], [], "An election that is not valid must not show who led.")
        page = render_to_string("core/components/election_nominations.html", {"election": {"rows": [], "result": words}})
        self.assertIn("<strong>This election is not valid.</strong>", page)
        self.assertNotIn("is elected", page.replace("Nobody is elected", ""))
