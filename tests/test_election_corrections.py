"""Three things put right in the election pages (direction 108, box 5)."""

import json
from datetime import datetime, timezone
from html import unescape
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from core import discussion_pages
from core import election_pages as pages
from core import vote_words
from src.intevia.services import cq_reads

ORG, OFFICE, BOARD, THREAD, PRIYA, AMARA = (uuid4() for _ in range(6))
WHEN = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


class ElectionCorrectionTests(SimpleTestCase):
    def test_a_vacancy_the_bylaw_fills_by_appointment_says_so_and_offers_no_election(self):
        """Where the recorded instruction appoints, the office page names who appoints and does not say that INTEVIA holds no rule."""
        record = {"effective_at": WHEN, "instruction": {"route": "APPOINTMENT", "authority": "office:CHAIR"}}
        readers = pages.election_pages
        with patch.object(readers, "office_rules", return_value=[]), patch.object(readers, "vacancy_rules", return_value=[]), \
                patch.object(readers, "open_call", return_value=None), patch.object(readers, "open_vacancy", return_value=record):
            vacancy = pages.office_vacancy(object(), ORG, OFFICE, {"code": "SECRETARY", "label": "Secretary"}, BOARD, True)
        self.assertEqual(vacancy["state"], "appointment")
        page = unescape(render_to_string("core/components/office_vacancy.html", {"vacancy": vacancy}))
        self.assertIn("Your organisation's rule says this vacancy is filled by appointment, by the Chair.", page)
        self.assertNotIn(pages.SILENT, page)
        self.assertNotIn("Call an election", page)

    def test_the_ballot_states_the_majority_and_the_quorum_its_vote_was_opened_with(self):
        """A voter reads, beside the ballot, what share wins and how many must take part, from the rule fixed at opening."""
        rows = [{"nomination": uuid4(), "person": person, "name": name, "statement": "", "assignment": None, "stood": True,
                 "accepted": False, "withdrawn": False, "nominated_by": name, "effective_at": WHEN}
                for person, name in ((PRIYA, "Priya Nair"), (AMARA, "Amara Bello"))]
        election = {"plan": {"place": "TREASURER", "nomination": "C", "type": "OFFICE"}, "reader": PRIYA, "phase": "VOTING",
                    "deadline": WHEN, "holds_office": False, "rows": rows, "people": [], "role": OFFICE,
                    "settings": {"quorum_form": "MAJORITY", "threshold": "MAJORITY"}}
        ballot = {"phase": "VOTING", "ballot": uuid4(), "own_receipt": None, "may_vote": True, "abstention": False,
                  "eligible": 5, "participated": 0, "slate": [{"person": PRIYA}, {"person": AMARA}],
                  "rule": {"quorum_form": "ABSOLUTE", "quorum_value": 4, "threshold": "FRACTION", "numerator": 2,
                           "denominator": 3, "threshold_base": "VOTES_CAST", "abstention": False}}
        request = SimpleNamespace(user=SimpleNamespace(pk=1), session=SimpleNamespace(session_key="session"))
        with patch.object(pages.election_pages, "nominations", return_value=election), \
                patch.object(pages.election_pages, "ballot", return_value=ballot):
            panel = pages.nominations_panel(request, ORG, BOARD, THREAD)
        page = render_to_string("core/components/election_nominations.html", {"election": panel})
        self.assertIn("How this election will be decided", page)
        self.assertIn("At least two thirds of the votes cast. A tie elects nobody.", page)
        self.assertIn("At least 4 of those who may vote must take part.", page)

    def test_the_result_page_of_an_election_says_who_was_elected_and_never_carried(self):
        """Main's result page, opened for an election, is headed Election result and names the person elected."""
        result = uuid4()
        address = reverse("discussion_result", args=(ORG, BOARD, THREAD, result))
        request = RequestFactory().get(address)
        request.user = AnonymousUser()
        request.resolver_match = resolve(address)
        count = {"kind": "QUALIFIED", "winner": str(PRIYA), "eligible": 3, "participated": 3, "required": 2,
                 "totals": {str(PRIYA): 2, str(AMARA): 1}}
        record = {"post_uuid": result, "ballot": str(uuid4()), "event_kind": "ELECTION", "count": count,
                  "markdown": f"Carried. 3 of 3 eligible took part. 2 required. Elected member: {PRIYA}.",
                  "effective_at": WHEN, "recorded_at": WHEN, "closed_at": "2026-12-23T12:00:00+00:00",
                  "deciding_body": {"full_name": "Board of Trustees", "short_label": "Board"}, "wording": None,
                  "carried_no_attached_act": False}
        words = pages.result_words(count, {str(PRIYA): "Priya Nair", str(AMARA): "Amara Bello"}, "Treasurer")
        context = {"result": record, **discussion_pages._result_context(record), "is_election": True, "election_result": words}
        page = render_to_string("core/discussion_result.html", context, request=request)
        self.assertIn("Election result", page)
        self.assertIn("Priya Nair is elected Treasurer.", page)
        self.assertIn("Priya Nair: 2 votes", page)
        self.assertNotIn("Carried", page)
        self.assertNotIn(str(PRIYA), page, "The page must show the person's name and never their identifier.")
        unread = render_to_string("core/discussion_result.html", dict(context, election_result=None), request=request)
        self.assertNotIn("Carried", unread)


class ResultPostNameTests(SimpleTestCase):
    def test_an_election_result_post_names_the_person_elected(self):
        """Direction 366, point 4: a prepared result post ends with the elected person's shown name, not their identifier."""
        row = {"count": {"kind": "QUALIFIED", "winner": str(PRIYA), "eligible": 3, "participated": 3, "required": 2},
               "event_kind": "ELECTION", "ballot": str(uuid4()), "post_uuid": str(uuid4()), "invalid_provisions": None}
        with patch.object(cq_reads.disc, "_rows", return_value=[{"name": "Priya Nair"}]):
            words = cq_reads._present(row)["markdown"]
        self.assertTrue(words.endswith(" Elected member: Priya Nair."), words)
        self.assertNotIn(str(PRIYA), words)


class ElectionProposalInWordsTests(SimpleTestCase):
    def test_an_election_proposal_is_read_as_words(self):
        """Direction 372, point 1: one Chair election's stored proposal is shown as 'Who holds the office of Chair.'"""
        data = ('{"binding": "b", "organism": "o", "place": "CHAIR", "provision": "Chair", "version": 2}')
        found = {"kind": "ELECTION", "spec": json.loads(data), "text": data}
        self.assertEqual(vote_words.shown(found, data, None, None), "Who holds the office of Chair.")
