"""Migration 0191: an open Board adopts a first Policy or Bylaw by one vote, and a lost vote leaves no law."""
from uuid import uuid4

from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import discussion as disc
from src.intevia.services import first_laws, library_policy
from tests import cq_authority_support as board_support
from tests import test_cq_authority as authority
from tests import test_law_acts as laws

HELD = "The active GOVERNANCE Circle holds Policy. Put this act to the Board."


class FirstLawTests(TransactionTestCase):
    def open_board(self):
        """TAR-1: fixture. Five seated trustees, voting on, the Board open, as tests/test_cq_authority.py l.560 to l.626."""
        lo, scope, people, circle = self.ordinary(5, board=True)
        founder, officer = people[:2]
        board_support.appoint_board_chairs(lo, founder, officer)
        self.configure(scope, {"enabled": True})
        board = scope | {"circle_uuid": circle.circle_uuid}
        circles.activate(**board, request_uuid=uuid4())
        board_support.appoint_board_coordinator(lo, circle, founder, officer)
        disc.ensure_board(**board, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in disc.board_categories(**board)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        return lo, scope, people, officer, board, category

    def published(self, scope, law_class, words):
        key = uuid4()
        version = first_laws.draft(**scope, key=key, law_class=law_class, content=words,
                                   family="MANAGEMENT" if law_class == "POLICY" else "")
        first_laws.publish(**scope, key=key, version=version)
        return version, first_laws.attachment(
            organism_uuid=scope["organism_uuid"], reference=version.resource.resource_id, law_class=law_class,
            text=version.content, proposal=uuid4())

    def adopted_by_one_vote(self, law_class, words):
        lo, scope, people, officer, board, category = self.open_board()
        version, adoption = self.published(scope, law_class, words)
        vote, ballot = self.ballot(board, adoption, people, officer=officer, category_id=category, title="Adopt it")
        result = self.qualification(vote, ballot, people)
        self.assertEqual((result["disposition"], self.binding_count(adoption)), ("APPLIED", 1))
        self.assertEqual(first_laws.proposed(lo.organism_id), [])

    def test_an_open_board_adopts_a_first_policy_by_one_vote(self):
        """TAR-1: 0191. The Coordinator publishes version 1; one Board vote makes it law."""
        self.adopted_by_one_vote("POLICY", "Reserves\n\nWe keep three months of spending.")

    def test_an_open_board_adopts_a_first_bylaw_by_one_vote(self):
        """TAR-1: 0191. A Bylaw goes the same way as a Policy."""
        self.adopted_by_one_vote("BYLAW", "Election of the Treasurer\n\nThe Board elects the Treasurer.")

    def test_a_lost_vote_leaves_it_published_not_law_and_labelled_so(self):
        """TAR-1: direction 117. After a lost vote nothing is in force and every reader is told "Not adopted"."""
        lo, scope, people, officer, board, category = self.open_board()
        version, adoption = self.published(scope, "POLICY", "Reserves\n\nWe keep three months of spending.")
        self.assertEqual(first_laws.proposed(lo.organism_id)[0]["label"], first_laws.PROPOSED)
        vote, ballot = self.ballot(board, adoption, people, officer=officer, category_id=category, title="Adopt it")
        for person in people:
            self.cast(vote, ballot, person, "NOT_QUALIFIED")
        self.closed(vote, ballot)
        row, = first_laws.proposed(lo.organism_id)
        self.assertTrue(row["label"].startswith("Not adopted on "))
        self.assertEqual(self.binding_count(adoption), 0)
        self.assertEqual(models.LibraryResource.objects.get(pk=version.resource_id).state, "published")

    def test_a_withdrawn_question_leaves_the_policy_to_be_put_again(self):
        """Direction 213, box 1. The Coordinator sends a new Policy, then withdraws the question before voting opens.
        Nobody is deciding, and the page says so. One press puts it to the Board again, and the vote makes it law."""
        from unittest.mock import patch
        from django.test import override_settings
        from django.urls import reverse
        from core import policy_add
        from src.intevia.services import cq
        from tests import cq_settings_support as motions
        from tests.test_uc1_office_page import signed_in
        lo, scope, people, officer, board, category = self.open_board()
        first = first_laws.send(**board, category_uuid=category, key=uuid4(), law_class="POLICY", family="MANAGEMENT",
                                content="Reserves\n\nWe keep three months of spending.", heading="Adopt: Reserves",
                                markdown="A new Management Policy is put to the Board. Read it in the vote below.")
        cq.withdraw(**board, thread_uuid=first, request_uuid=uuid4())
        row, = first_laws.proposed(lo.organism_id)
        self.assertFalse(row["at_vote"], "Nobody is deciding: the question was withdrawn.")
        self.assertRegex(row["label"], r"^Withdrawn on \d{1,2} [A-Z][a-z]+ \d{4}\. Not in force\.$")
        with override_settings(ALLOWED_HOSTS=["testserver"]):
            me, page = signed_in(people[0]), reverse("law_proposed", args=[lo.organism_id, row["reference"]])
            shown = me.get(page)
            self.assertNotContains(shown, "The Board is deciding")
            self.assertContains(shown, "The question was withdrawn before the Board voted.")
            self.assertContains(shown, "Put it to the Board's vote again")
            # Direction 213, box 2: the button stands only where its press can work.
            for name, found in (("asking_place", None), ("standing", {"board": True, "open": False})):
                with patch.object(policy_add, name, return_value=found):
                    self.assertNotContains(me.get(page), "Put it to the Board's vote again")
            self.assertEqual(me.post(reverse("law_propose_again", args=[lo.organism_id, row["reference"]])).status_code, 303)
        row, = first_laws.proposed(lo.organism_id)
        self.assertTrue(row["at_vote"])
        journey = board | {"thread_uuid": uuid4().__class__(str(row["vote"]["thread"]))}
        self.assertNotEqual(journey["thread_uuid"], first)
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        self.assertEqual(self.qualification(journey, ballot, people)["disposition"], "APPLIED")
        self.assertEqual(first_laws.proposed(lo.organism_id), [])

    def test_two_presses_to_put_a_law_again_open_the_same_new_vote(self):
        """Two ordinary presses of the same withdrawn Policy's button lead to one new question;
        a subsequent press still leads there, including where the clock gives the same time."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        from django.test import override_settings
        from django.urls import reverse
        from src.intevia.services import cq
        from tests.test_uc1_office_page import signed_in

        lo, scope, people, officer, board, category = self.open_board()
        first = first_laws.send(**board, category_uuid=category, key=uuid4(), law_class="POLICY", family="MANAGEMENT",
                                content="Reserves\n\nWe keep three months of spending.", heading="Adopt: Reserves",
                                markdown="A new Management Policy is put to the Board. Read it in the vote below.")
        cq.withdraw(**board, thread_uuid=first, request_uuid=uuid4())
        row, = first_laws.proposed(lo.organism_id)
        page = reverse("law_propose_again", args=[lo.organism_id, row["reference"]])
        start = Barrier(2, timeout=15)

        def press(client):
            try:
                start.wait()
                response = client.post(page)
                return response.status_code, response.get("Location")
            finally:
                connections.close_all()

        with override_settings(ALLOWED_HOSTS=["testserver"]):
            clients = [signed_in(people[0]), signed_in(people[0])]
            with ThreadPoolExecutor(2) as pool:
                calls = [pool.submit(press, client) for client in clients]
                replies = [call.result(timeout=45) for call in calls]
            self.assertEqual([status for status, _ in replies], [303, 303])
            self.assertEqual(replies[0][1], replies[1][1])
            row, = first_laws.proposed(lo.organism_id)
            self.assertTrue(row["at_vote"])
            self.assertNotEqual(row["vote"]["thread"], str(first))
            self.assertIn(str(row["vote"]["thread"]), replies[0][1])
            late = signed_in(people[0]).post(page)
            self.assertEqual((late.status_code, late.get("Location")), replies[0])
        questions = disc._rows(
            """SELECT count(*) AS n FROM public.core_cqact WHERE organism_id=%s AND operation='INITIATE'
               AND request#>>'{attachment,spec,resource}'=%s""", [lo.pk, row["reference"]])
        self.assertEqual(questions[0]["n"], 2, "One withdrawn vote, one new vote.")

    def test_a_second_version_is_still_refused_to_the_coordinator(self):
        """TAR-1: 0191's boundary. Only a first version may be published this way; a successor needs the Board."""
        lo, scope, people, officer, board, category = self.open_board()
        version, _ = self.published(scope, "POLICY", "Reserves\n\nWe keep three months of spending.")
        founder = people[0]
        second = library_policy.draft_policy(
            **scope, resource_reference=version.resource.resource_id, authors=[founder.identity_id],
            declare_own_authorship=True, content="Reserves\n\nWe keep six months of spending.",
            predecessor_version_id=version.pk, request_uuid=uuid4())
        with self.assertRaisesMessage(library_policy.PolicyRefused, HELD):
            library_policy.publish_policy(**scope, version_id=second.pk, request_uuid=uuid4())


    def test_the_coordinator_cannot_adopt_it_alone_while_the_board_is_open(self):
        """TAR-1: direction 132, point 3. Publishing a first version makes no law; the Coordinator's own adoption is refused in words, with no database error."""
        lo, scope, people, officer, board, category = self.open_board()
        version, adoption = self.published(scope, "POLICY", "Reserves\n\nWe keep three months of spending.")
        proposal = laws.law.LawProposal(
            organism=lo.organism_id, resource=version.resource.resource_id, proposal=uuid4(), operation="ADOPT",
            intent="ADOPT", law_class="POLICY", version=1)
        result = laws.law.OrganismLawService().adopt_law(laws.command(people[0], proposal))
        self.assertEqual(result.status, "REFUSED")
        self.assertTrue(result.message)
        self.assertEqual(laws.query_one(
            "SELECT count(*) FROM public.core_organismlawbinding WHERE binding_uuid=%s", [proposal.proposal]), 0)


for _name, _value in vars(authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(FirstLawTests, _name, _value)
