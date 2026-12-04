"""Checks at the boundary between decision evidence and public copy."""

import re
from unittest import TestCase

from django.db import connection
from django.test import TestCase as DatabaseTestCase

from src.intevia.services import decision_words


class DecisionWordsTests(TestCase):
    def test_unrecognised_reasons_are_never_echoed(self):
        """U2A-01. No unrecognised reason or diagnostic crosses a decision reader."""
        for present in (decision_words.public_reason, decision_words.vote_reason):
            for reason in ("unrecognised diagnostic", "CQ_THREE with extra detail",
                           "These CQ settings are already in force. Extra detail", {"reason": "detail"}):
                with self.subTest(reader=present.__name__, kind=type(reason).__name__):
                    self.assertEqual(present(reason), "The cause is unknown.",
                                     "An unmatched reason must not disclose database details.")

    def test_legacy_reasons_are_exact_and_scoped(self):
        """U2A-02. Only the released decision reason is translated, in its own context."""
        for reason, expected in (
            ("This collective route opens when DISCUSSION provides the governed CQ vote.",
             "This decision needs a governed vote. That route is unavailable here."),
            ("This protected law needs a collective vote. Its CQ route awaits DISCUSSION.",
             "This protected law needs a vote. That route is unavailable here."),
            ("This act needs the effective LO Coordinator, recorded in that capacity.",
             "A current Organisation Coordinator must act in that recorded role."),
            ("The sole eligible member must act as the recorded LO Coordinator.",
             "The only eligible member must act as the recorded Organisation Coordinator."),
            ("Use the effective LO Coordinator’s route for this law.",
             "Use the current Organisation Coordinator’s route for this law."),
            ("CQ is active. Put this act to the GOVERNANCE Circle.",
             "Voting is on. Put this decision to the Governance Circle."),
            ("This referral needs its competent body or its sole unrecused LO Coordinator.",
             "This referral needs the body authorised to decide it or the only Organisation Coordinator who has not stood aside."),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(decision_words.public_reason(reason), expected,
                                 "A legacy law refusal must retain its particular meaning.")
        self.assertIsNone(decision_words.public_reason(None), "Success must not acquire a refusal.")
        for reason, expected in (
            ("This work passed to the LO Coordinator(s) when the Board stood down. This request cannot change it. Its custody record is unchanged. Ask an LO Coordinator to pick it up or arrange reassignment.",
             "This work passed to an Organisation Coordinator when the Board stood down. This request cannot change it. Its custody record is unchanged. Ask an Organisation Coordinator to pick it up or arrange reassignment."),
            ("Switching voting off was refused. Voting stays on while the Board is active. Nothing changed. Put Board stand-down to the members or the body named in the constitution. Your LO Coordinator(s) can help.",
             "Switching voting off was refused. Voting stays on while the Board is active. Nothing changed. Put Board stand-down to the members or the body named in the constitution. An Organisation Coordinator can help."),
            ("These CQ settings are already in force.",
             "These voting settings are already in force."),
            ("Subscriber access is required to select this CQ option. An option already chosen stays in force.",
             "You need subscriber access to choose this voting option. A choice already in force still applies."),
            ("CQ_THREE", "Fewer than three eligible members remain. Voting cannot open."),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(decision_words.vote_reason(reason), expected,
                                 "An authorised result must explain its particular effect.")
                self.assertEqual(decision_words.public_reason(reason), "The cause is unknown.",
                                 "Vote-only evidence must not become a law refusal.")


class DecisionProducerTests(DatabaseTestCase):
    def test_installed_sentences_have_a_public_reading(self):
        """U2A-06. Each installed decision producer keeps its admitted sentences at the authorised reader."""
        from src.intevia.services import cq

        readers = {
            "l_assess": (decision_words.public_reason,),
            "c500_assess_version": (decision_words.public_reason, decision_words.vote_reason),
            "cmt_message": (decision_words.vote_reason,),
            "cmt_form_plan": (decision_words.vote_reason,),
            "cmt_work_plan": (decision_words.vote_reason,),
            "cq4_circle_plan": (decision_words.vote_reason,),
            "cq4_plan": (decision_words.vote_reason,),
            "elect_settings_plan": (decision_words.vote_reason,),
            "cq_input": (decision_words.vote_reason,),
            "cq3_policy_problem": (decision_words.public_reason,),
        }
        # Installed bodies include the edits made by later migrations, not just
        # the first CREATE FUNCTION or the Python vocabulary being checked.
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT p.proname, p.prosrc
                  FROM pg_catalog.pg_proc p
                  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'public' AND p.proname::text = ANY(%s)
            """, [list(readers)])
            bodies = cursor.fetchall()
        self.assertCountEqual([name for name, body in bodies], list(readers),
                              "A missing or ambiguous producer leaves its public wording unchecked.")

        # Include CASE branches, escaped apostrophes and the Level 1 caution.
        # Ignore SQL comments, field names and codes. Never execute the bodies.
        tokens = re.compile(r"--[^\n]*|/\*.*?\*/|'((?:''|[^'])*)'", re.DOTALL)
        for name, body in bodies:
            sentences = {word.replace("''", "'") for word in tokens.findall(body)
                         if " " in word or word.endswith((".", "!", "?"))}
            self.assertTrue(sentences, f"No authored wording was found in {name}. Check the producer format.")
            for sentence in sorted(sentences):
                expected = decision_words._LAW_WORDS.get(sentence, sentence)
                if sentence in decision_words._LEGACY_CODES:
                    expected = cq.MESSAGES[decision_words._LEGACY_CODES[sentence]]
                for reader in readers[name]:
                    with self.subTest(producer=name, reader=reader.__name__, sentence=sentence):
                        self.assertEqual(reader(sentence), expected,
                                         f"{name} lost its recorded explanation or next action at {reader.__name__}.")
