from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import first_business
from intevia.test_postgresql_backend.clock import advance
from src.intevia.services import cq, cq_reads
from tests import test_board_discussion_count as counted, test_collective_voice as voice
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in

MAJORITY = "All decisions of the trustees are made by a majority of the votes cast"


def home(person):
    page = Markup(signed_in(person).get(reverse("shell")).content.decode())
    return " ".join(" ".join(node["text"].split()) for node in page.select("main"))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=voice.FIXTURE_HASHERS, INTEVIA_FIRST_BUSINESS=True)
class TheBoardsFirstBusiness(TransactionTestCase):
    def motion(self, scope, board, person):
        made = counted.BoardDiscussionCountTests("test_the_default_counts_silent_and_conflicted_trustees")
        journey, _, topic = made.topic(scope | {"circle_uuid": board.circle_uuid, "credential": person.credential})
        self.journey = journey
        return lambda: cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])

    def test_other_motions_wait_for_the_first_vote_and_no_longer(self):
        """A Board that read its constitution from a file can put no other motion until its first vote has ended, and Home asks for that vote."""
        lo, scope, people, board = counted.board_with_clause([("majority", MAJORITY)], seats=3, check_page=True)
        founder, second, third = people
        asking = "Ask your Board to confirm its constitution and its rules"
        self.assertIn(asking, home(founder))
        self.assertNotIn(asking, home(second), "Only somebody who may ask the Board is asked to.")
        other = self.motion(scope, board, second)
        with self.assertRaises(cq.CQRefused) as refused:
            other()
        self.assertEqual(refused.exception.code, first_business.CODE)
        reader = signed_in(second)
        place = [lo.organism_id, board.circle_uuid, self.journey["thread_uuid"]]
        command = reader.get(reverse("discussion_topic", args=place)).context["vote"]["command"]
        page = reader.post(reverse("discussion_put_forward", args=place), {"vote_command": command})
        self.assertContains(page, "This motion waits for the Board", status_code=409)
        self.assertContains(page, "Other motions wait until your Board", status_code=409)
        self.assertContains(page, reverse("organisation_laws", args=[lo.organism_id]), status_code=409)
        response = signed_in(founder).post(reverse("board_confirmation_ask", args=[lo.organism_id]))
        self.assertEqual(response.status_code, 303)
        self.assertNotIn(asking, home(founder), "The row goes once the Board has been asked.")
        thread = first_business.standing(lo)["thread"]
        with self.assertRaises(cq.CQRefused):
            other()
        first = scope | {"circle_uuid": board.circle_uuid, "thread_uuid": thread}
        cq.mark_prepared(**first, request_uuid=uuid4())
        made = counted.BoardDiscussionCountTests("test_the_default_counts_silent_and_conflicted_trustees")
        if cq.phase(**first)["phase"] == "CLARITY":
            from uuid import UUID
            from src.intevia.services import discussion
            version = UUID(discussion._rows("SELECT request->>'version' AS said FROM public.core_cqact WHERE thread_uuid=%s "
                                            "AND operation='INITIATE'", [thread])[0]["said"])
            for person in (second, third):
                cq.confirm_clarity(**(first | {"credential": person.credential}), request_uuid=uuid4(), version_uuid=version)
        ballot = cq_reads.vote_status(**first)["ballot"]
        from core import board_confirmation
        waits = lambda person: home(person).split("Your discussions")[0]
        self.assertIn(board_confirmation.RULE_HEADING, waits(third), "The vote itself waits on a trustee's Home.")
        made.answer(first, ballot, [third], ["NOT_QUALIFIED"])
        self.assertNotIn(board_confirmation.RULE_HEADING, waits(third), "It goes once the trustee has answered.")
        made.answer(first, ballot, [founder, second], ["QUALIFIED", "QUALIFIED"])
        made.close(first, ballot)
        self.assertIsNone(first_business.standing(lo), "One trustee said no. The first vote has ended, and nothing waits.")
        other()
        self.assertIn("Ask your Board again to confirm its constitution and its rules", home(founder))
        self.assertNotIn("Ask your Board again", home(second))
        with override_settings(INTEVIA_FIRST_BUSINESS=False, INTEVIA_CONSTITUTION_IMPORT_OPEN=False):
            self.assertIsNone(first_business.standing(lo))

    def test_a_board_nobody_asks_is_not_held_for_ever_and_another_organisation_is_never_held(self):
        """Where nobody asks the Board, the wait ends by itself after seven days; an organisation with no constitution from a file never waits."""
        lo, scope, people, board = counted.board_with_clause([("majority", MAJORITY)], seats=3, check_page=True)
        other = self.motion(scope, board, people[1])
        with self.assertRaises(cq.CQRefused):
            other()
        advance(timedelta(days=first_business.WAIT_DAYS, minutes=1))
        other()
        plain = voice.seated_decision()
        self.assertIsNone(first_business.standing(plain.owner))

    def test_a_coordinator_with_no_seat_can_ask_the_board_about_the_copy_and_its_rules(self):
        """An Organisation Coordinator with no seat on the Board can ask it to confirm the constitution read from a file, with the rules named."""
        from datetime import date
        from core import models
        from core.founding import constitution_words
        from src.intevia.services import law_acts, library_policy
        from src.intevia.services.clock import database_now
        from tests.test_the_clerk_opens_the_board import Clerk
        from tests.test_voting_rules_with_database import switch_voting_on, yes_to_every_suggestion

        def copy(lo, founder):
            scope, now = {"credential": founder.credential, "organism_uuid": lo.organism_id}, database_now()
            kept = models.ConstitutionFile.objects.create(living_organism=lo, sha256="0" * 64, name="constitution.pdf", kind="pdf",
                                                          size=1, content=b"%", added_at=now, added_by=founder)
            reading = models.ConstitutionImport.objects.create(living_organism=lo, file=kept, jurisdiction="ENGLAND_AND_WALES",
                                                               title="Our constitution", read_at=now, approved_at=now, approved_by=founder)
            row = models.ConstitutionClause.objects.create(reading=reading, position=1, number="15", heading="Decisions of the trustees",
                                                           words=MAJORITY + ".", checked=True)
            models.ConstitutionFact.objects.create(reading=reading, clause=row, key="majority", label="Majority", found=MAJORITY,
                                                   quote=MAJORITY, confirmed=True)
            made = constitution_words.names(lo.organism_id)
            version = library_policy.draft_own_document(
                **scope, route="COORDINATOR_ROUTE", request_uuid=made["draft"], resource_reference=made["reference"],
                content=f"[#15] Decisions of the trustees\n{MAJORITY}.", agreed_by="MEMBERS", agreed_on=date(2019, 5, 1))
            library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk, request_uuid=made["publication"])
            receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
                credential=scope["credential"], idempotency_key=made["adoption"].hex, request_reference="law:" + made["adoption"].hex,
                proposal=law_acts.LawProposal(organism=lo.organism_id, resource=made["reference"], proposal=made["binding"],
                                              law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1)))
            assert receipt.status == "ADOPT", receipt.message

        clerk = Clerk(voting=False, first=copy)
        yes_to_every_suggestion(clerk.lo, clerk.person)
        switch_voting_on(clerk.client, clerk.lo)
        clerk.press()
        self.assertEqual(first_business.standing(clerk.lo)["state"], "NOT_ASKED")
        asked = clerk.client.post(reverse("board_confirmation_ask", args=[clerk.lo.organism_id]))
        self.assertEqual(asked.status_code, 303)
        self.assertTrue(models.RuleCheckItem.objects.filter(living_organism=clerk.lo).exists())
        self.assertEqual(first_business.standing(clerk.lo)["state"], "VOTING")
