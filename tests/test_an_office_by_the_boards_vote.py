"""A Board that votes and has no Chair gets the office by its own vote (direction 797)."""
import re
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_offices, models
from src.intevia.services import collective_voice, cq, cq_reads
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards, test_uc2_pages as uc2
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class OfficeByVoteTests(TransactionTestCase):
    def seat(self):
        # No Chair: the founder, a trustee, does the Chair's part.
        self.lo, scope, self.people, self.board = boards.ordinary(3, board=True)
        uc2.activate_trustees(scope, self.board)
        self.founder, self.trustee, self.org = self.people[0], self.people[1], self.lo.organism_id

    def carry(self, response):
        thread = UUID(re.findall(r"[0-9a-f-]{36}", response.url)[-1])
        scope = {"organism_uuid": self.org, "circle_uuid": self.board.circle_uuid, "thread_uuid": thread}
        cq.mark_prepared(credential=self.founder.credential, **scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(credential=self.trustee.credential, **scope)["ballot"]
        for person in self.people:
            cq.answer(credential=person.credential, **scope, ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())

    def test_the_board_votes_the_chair_and_the_coordinator_adds_it(self):
        """No office is added while voting is on until the Board's vote carries, and then only the office it named, once."""
        self.seat()
        page = reverse("board_offices", args=[self.org])
        founder, trustee = signed_in(self.founder), signed_in(self.trustee)
        shown = trustee.get(page)
        self.assertContains(shown, "Ask the Board to add this office")
        form = shown.context["form"]
        clause = form["clause"].field.choices[0][0] if hasattr(form["clause"].field, "choices") else "12.3"
        posted = {"do": "ask-other", "office": "CHAIR", "own_name": "", "clause": clause, "key": form["key"].value()}
        asked = trustee.post(page, posted)
        self.assertEqual(asked.status_code, 302, asked.content.decode()[-3000:] if asked.content else "")
        self.assertContains(trustee.get(asked.url), "Add the office of Chair to the Board of")
        self.assertContains(founder.get(page), "The Board is deciding whether to add the Chair.")
        with self.assertRaises(Exception):
            board_offices.add_office(self.founder.credential, self.org, self.org, "CHAIR", clause, board_offices.constitution(self.org)[0])
        self.carry(asked)
        voted, = founder.get(page).context["votes"]["voted"]
        self.assertNotContains(trustee.get(page), "Add the Chair</button>")
        self.assertContains(founder.post(page, {"do": "voted", "act": voted["act"]}, follow=True), "The Chair is added to your Board&#x27;s offices.")
        office, = models.OrganismRoleDefinition.objects.filter(living_organism=self.lo, code="CHAIR")
        self.assertEqual((office.kind, office.appointing_body_reference), ("BOARD_OFFICE", "body:GOVERNANCE"))
        self.assertEqual(founder.post(page, {"do": "voted", "act": voted["act"]}).status_code, 404)
        with self.assertRaises(Exception):
            board_offices.add_office(self.founder.credential, self.org, self.org, "TREASURER", clause, board_offices.constitution(self.org)[0])

    def test_a_vote_that_only_confirms_asks_nobody_for_reasons(self):
        """Home asks for the reasons of the Board's decisions, and not of a vote that confirmed the constitution."""
        self.seat()
        page = reverse("board_offices", args=[self.org])
        form = signed_in(self.trustee).get(page).context["form"]
        asked = signed_in(self.trustee).post(page, {"do": "ask-other", "office": "CHAIR", "clause": "12.3", "key": form["key"].value()})
        self.carry(asked)
        waiting = [row for person in self.people for row in collective_voice.waiting_for(person.pk)]
        self.assertTrue(waiting)
        version = models.LibraryResourceVersion.objects.order_by("pk").first()
        models.BoardConfirmationItem.objects.create(thread_uuid=waiting[0]["thread"], living_organism=self.lo,
                                                    resource=version.resource, version=version, at=database_now())
        self.assertEqual([row for person in self.people for row in collective_voice.waiting_for(person.pk)], [])
