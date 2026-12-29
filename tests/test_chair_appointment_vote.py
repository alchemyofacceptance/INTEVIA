"""Direction 489: one named appointment and no trustee seat is ended by a Board vote."""
from hashlib import sha256
from uuid import UUID, uuid4
from urllib.parse import urlparse

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import chair_end_vote, models
from src.intevia.services import circle_commands, cq, cq_reads, discussion
from src.intevia.services.clock import database_now
from tests import cq_authority_support as boards, test_board_discussion_count as count
from tests import test_law_acts as laws
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class ChairAppointmentVoteTests(TransactionTestCase):
    facts = count.BoardDiscussionCountTests.facts
    results = count.BoardDiscussionCountTests.results
    answer = count.BoardDiscussionCountTests.answer
    close = count.BoardDiscussionCountTests.close

    def make(self):
        # A closed structured Board-size Article, no checked copy or other Article.
        self.lo, founder = laws.ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=3)
        self.board = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        self.people = [founder] + [boards.seat_trustee(self.lo, founder, self.board, n) for n in (1, 2)]
        self.chair = self.people[1]
        boards.appoint_board_chairs(self.lo, founder, self.chair)
        self.scope = {"credential": founder.credential, "organism_uuid": self.lo.organism_id}
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(self.scope["organism_uuid"])
        cq.change_settings(**self.scope, predecessor=None, request_uuid=uuid4(),
                           changes={"enabled": True, "clarity_stage": False})
        circle_commands.activate(**self.scope, circle_uuid=self.board.circle_uuid, request_uuid=uuid4())
        self.scope["circle_uuid"] = self.board.circle_uuid
        self.appointment = models.ContextualRoleAssignment.objects.get(membership__identity=self.chair,
            membership__living_organism=self.lo, role_definition__code="CHAIR")
        self.office = self.appointment.role_definition.role_uuid
        self.url = reverse("chair_end_vote", args=(self.lo.organism_id, self.office, self.appointment.assignment_uuid))
        self.client = signed_in(founder)

    def ask(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Ask the Board")
        token = response.context["command"]
        page = self.client.post(self.url, {"command": token})
        self.assertEqual(page.status_code, 302)
        replay = self.client.post(self.url, {"command": token})
        self.assertEqual(replay.url, page.url)
        thread = UUID(urlparse(page.url).path.rstrip("/").split("/")[-1])
        rows = discussion._rows("SELECT thread_uuid FROM public.core_chairappointmentvote WHERE assignment_id=%s",
                                [self.appointment.pk])
        self.assertEqual(rows, [{"thread_uuid": thread}])
        journey = self.scope | {"thread_uuid": thread}
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        self.assertIsNotNone(ballot)
        return journey, ballot

    def endings(self):
        return models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=self.appointment, action="END")

    def disposition(self, thread):
        rows = discussion._rows("SELECT outcome FROM public.core_chairappointmentdecision WHERE thread_uuid=%s",
                                [thread])
        return rows[-1]["outcome"]

    def test_two_other_trustees_carry_and_chair_stays_seated(self):
        """A declared conflict excludes the Chair's answer, not their place in the denominator."""
        self.make()
        journey, ballot = self.ask()
        cq.declare_conflict(**(journey | {"credential": self.chair.credential}),
                            request_uuid=uuid4(), basis="My own appointment.")
        with self.assertRaises(cq.CQRefused):
            self.answer(journey, ballot, [self.chair], ["QUALIFIED"])
        self.answer(journey, ballot, [self.people[0], self.people[2]], ["QUALIFIED", "QUALIFIED"])
        result = self.close(journey, ballot)
        self.assertEqual((result["count"]["kind"], result["count"]["board_total"]), ("QUALIFIED", 3))
        self.assertEqual(self.disposition(journey["thread_uuid"]), "ENDED")
        self.assertEqual(self.endings().count(), 1)
        self.assertTrue(discussion._rows("SELECT public.disc_board_place_ok(%s,%s,%s,public.intevia_clock_statement()) AS held",
                                         [self.lo.pk, self.board.pk, self.chair.pk])[0]["held"])
        self.assertEqual(models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.chair).state,"ACTIVE")

        # The Chair vote has an effect of its own even without a generic attachment.
        from core.law_pages import law_display_parts
        from src.intevia.services import office_record
        settled, = self.results(journey)
        reference = settled["act_uuid"]
        reader, org = self.scope["credential"], self.lo.organism_id
        record = cq_reads.result_post(**journey, result_uuid=reference, governance_only=True, detail=True)
        self.assertEqual(record["chair_ending"], "ENDED")
        with self.subTest(reader="vote"):
            self.assertFalse(record["carried_no_attached_act"])
        with self.subTest(reader="law"):
            self.assertEqual(law_display_parts(reader, org, f"[#payment-result] {reference}"),
                             [("payment-result", None)])
        with self.subTest(reader="office"):
            self.assertIsNone(office_record._decision_result(reader, org, reference, plain=True))

    def test_meeting_only_chair(self):
        """A saved invitation to vote cannot survive a correction to meeting only."""
        from core import outside_meeting
        self.make()
        token = self.client.get(self.url).context["command"]
        org = self.lo.organism_id
        url = outside_meeting.link(org)
        seen = self.client.get(url + "?change=1").context["seen"]
        self.assertEqual(self.client.post(url, dict(seen=seen, answer="NO", clause="9")).status_code, 302)
        page = self.client.get(self.url)
        self.assertEqual(chair_end_vote.offers(self.people[0].credential, org, self.office), [])
        stale = self.client.post(self.url, {"command":token})
        for response, status in ((page, 200), (stale, 409)):
            with self.subTest(status=status):
                self.assertContains(response, "The trustees can decide only at a meeting.", status_code=status)
                self.assertNotContains(response, "The Board will decide", status_code=status)
                self.assertNotContains(response, ">Ask the Board<", status_code=status)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_chairappointmentvote WHERE assignment_id=%s",
                                          [self.appointment.pk]))
        own = reverse("chair_step_down", args=(org, self.office, self.appointment.assignment_uuid))
        self.assertEqual(signed_in(self.chair).get(own).status_code, 200)

    def test_a_removed_name_leaves_the_words_of_the_vote(self):
        """Direction 499. The words name the Chair. Once INTEVIA removes their name, no page of the vote still says it."""
        self.make()
        name = discussion._rows("SELECT display_name FROM public.core_identityresolution WHERE identity_id=%s", [self.chair.pk])[0]["display_name"]
        journey, _ = self.ask()
        page = reverse("discussion_topic", args=(self.lo.organism_id, self.board.circle_uuid, journey["thread_uuid"]))
        words = "End the appointment as Chair of %s."
        self.assertContains(self.client.get(page), words % name)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [self.chair.pk])
        after = self.client.get(page)
        self.assertContains(after, words % "Former member")
        self.assertNotContains(after, words % name)

    def test_not_carried_does_not_end(self):
        """One affirmative answer is not the Board of three's majority."""
        self.make()
        journey, ballot = self.ask()
        self.answer(journey, ballot, self.people, ["QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"])
        self.assertEqual(self.close(journey, ballot)["count"]["kind"], "NOT_QUALIFIED_VOTE")
        self.assertEqual(self.disposition(journey["thread_uuid"]), "UNCHANGED")
        self.assertFalse(self.endings().exists())

    def test_old_vote_cannot_end_an_appointment_twice(self):
        """The actual holder's END takes effect first; the carried vote records no second END."""
        self.make()
        journey, ballot = self.ask()
        own = signed_in(self.chair)
        path = reverse("chair_step_down", args=(self.lo.organism_id, self.office, self.appointment.assignment_uuid))
        command = own.get(path).context["command"]
        self.assertContains(own.post(path, {"command": command}), "Your appointment as Chair has ended.")
        self.answer(journey, ballot, self.people, ["QUALIFIED"] * 3)
        self.assertEqual(self.close(journey, ballot)["count"]["kind"], "QUALIFIED")
        self.assertEqual(self.disposition(journey["thread_uuid"]), "APPOINTMENT_CHANGED")
        self.assertEqual(self.endings().count(), 1)

    def checked_clause(self):
        text = b"Fictional governing document for a test."
        file = models.ConstitutionFile.objects.create(living_organism=self.lo,sha256=sha256(text).hexdigest(),
            name="Fennimere fictional constitution",kind="docx",size=len(text),content=text,
            added_by=self.people[0],added_at=database_now())
        reading = models.ConstitutionImport.objects.create(living_organism=self.lo,file=file,jurisdiction="England and Wales",
            read_at=database_now(),approved_at=database_now(),approved_by=self.people[0])
        words = "The Chair may be removed only by a decision of the members at their annual meeting."
        models.ConstitutionClause.objects.create(reading=reading,position=1,number="7",words=words,words_read=words,checked=True)
        return words

    def test_a_copy_that_nobody_approved_does_not_stop_the_vote(self):
        """Direction 497. A founder's open, unapproved copy is a draft. Opening one neither refuses the Board's vote
        nor undoes a vote that carried: otherwise one person could keep a Chair in office against the Board."""
        self.make()
        text = b"A draft that its founder has opened and not approved."
        file = models.ConstitutionFile.objects.create(living_organism=self.lo, sha256=sha256(text).hexdigest(),
            name="Fennimere draft", kind="docx", size=len(text), content=text,
            added_by=self.people[0], added_at=database_now())
        models.ConstitutionImport.objects.create(living_organism=self.lo, file=file, jurisdiction="England and Wales",
                                                 read_at=database_now())
        journey, ballot = self.ask()
        self.answer(journey, ballot, self.people, ["QUALIFIED"] * 3)
        self.assertEqual(self.close(journey, ballot)["count"]["kind"], "QUALIFIED")
        self.assertEqual(self.disposition(journey["thread_uuid"]), "ENDED")
        self.assertEqual(self.endings().count(), 1)

    def test_checked_clause_refuses_unsupported_route(self):
        """The checked wording is shown verbatim; the previous confirmation cannot bypass it."""
        self.make()
        command = self.client.get(self.url).context["command"]
        words = self.checked_clause()
        page = self.client.get(self.url)
        self.assertContains(page,words)
        self.assertContains(page,"No vote will be started here.")
        self.assertContains(self.client.post(self.url,{"command":command}),words,status_code=409)
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_chairappointmentvote WHERE assignment_id=%s",
                                          [self.appointment.pk]))
        self.assertFalse(self.endings().exists())


    def test_constitution_arriving_during_vote_prevents_effect(self):
        """The constitution is read again at settlement, not merely from the confirmation page."""
        self.make()
        journey, ballot = self.ask()
        self.checked_clause()
        self.answer(journey, ballot, self.people, ["QUALIFIED"] * 3)
        self.assertEqual(self.close(journey, ballot)["count"]["kind"], "QUALIFIED")
        self.assertEqual(self.disposition(journey["thread_uuid"]), "CONSTITUTION_UNRESOLVED")
        self.assertFalse(self.endings().exists())


class ChairAppointmentVoteFormTests(SimpleTestCase):
    def test_step_down_confirmation_is_not_board_confirmation(self):
        """An actor-bound confirmation for the self-END route cannot start the Board's vote."""
        from core import chair_appointment
        from types import SimpleNamespace
        from django.http import QueryDict
        actor = SimpleNamespace(pk=1,access_epoch=2)
        org, office, assignment, head = [uuid4() for _ in range(4)]
        own = chair_appointment._token(actor,org,office,assignment,head)
        board = chair_end_vote._token(actor,org,office,assignment,head)
        request = SimpleNamespace(POST=QueryDict("command="+own))
        self.assertIsNone(chair_end_vote._checked(request,actor,org,office,assignment))
        request.POST = QueryDict("command="+board)
        self.assertIsNone(chair_appointment._checked(request,actor,org,office,assignment))
        self.assertEqual(chair_end_vote._checked(request,actor,org,office,assignment)["head"],str(head))
        self.assertIsNone(chair_end_vote._checked(request,actor,org,office,uuid4()))
