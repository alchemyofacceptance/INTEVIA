"""Send to the Board: one press publishes a first version and opens the Board's vote, or leaves nothing."""
import json
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase

from core import models, policy_add
from src.intevia.services import discussion, first_laws
from tests import test_first_law as fixtures

WORDS = "Reserves\n\nWe keep three months of spending."


class WritingFormTests(SimpleTestCase):
    def test_writing_a_new_policy_asks_for_no_date_agreed(self):
        """TAR-1: direction 117 box 2. A Policy the Board has yet to vote on has no date it was agreed."""
        form = policy_add.PolicyForm({"title": "Reserves", "wording": "We keep three months.", "key": str(uuid4())},
                                     writing=True)
        self.assertTrue(form.is_valid(), form.errors.as_text())
        self.assertNotIn("agreed_on", form.fields)


class PutAgainPageTests(SimpleTestCase):
    def test_a_second_press_leads_to_the_existing_question_without_writing(self):
        """An admitted seated Coordinator who presses the old button is led to the new question."""
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.http import HttpResponse
        from django.test import RequestFactory
        from django.urls import reverse
        from src.intevia.services import organism_command_support

        org, circle, category, thread = (uuid4() for _ in range(4))
        request = RequestFactory().post("/")
        request.user = SimpleNamespace(is_authenticated=True)
        row = {"at_vote": True, "vote": {"thread": str(thread)}, "lost": None}
        with (
            patch.object(policy_add.transaction, "atomic", side_effect=nullcontext),
            patch.object(policy_add.discussion, "_actor") as actor,
            patch.object(organism_command_support, "_lock_registered_organism") as lock,
            patch.object(policy_add, "standing", return_value={"board": True, "open": True}),
            patch.object(policy_add, "board_place", return_value=(circle, category)),
            patch.object(first_laws, "proposed", return_value=[row]),
            patch.object(first_laws, "put") as write,
            patch.object(policy_add.forms, "_unavailable", return_value=HttpResponse(status=404)),
        ):
            response = policy_add.again(request, org, "policy-test")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
        actor.assert_called_once_with(request.user)
        lock.assert_called_once_with("default", org)
        write.assert_not_called()


class SendToTheBoardTests(TransactionTestCase):
    open_board = fixtures.FirstLawTests.open_board

    def send(self, scope, board, category, **changes):
        return first_laws.send(**({**scope, "circle_uuid": board["circle_uuid"], "category_uuid": category,
                                   "key": uuid4(), "law_class": "POLICY", "content": WORDS, "family": "MANAGEMENT",
                                   "heading": "Adopt: Reserves", "markdown": "A new Management Policy is put to the Board. Read it in the vote below."}
                                  | changes))

    def test_one_press_publishes_it_and_opens_the_boards_vote(self):
        """TAR-1: direction 117 box 2. After the press the Policy is proposed, not in force, with its vote open."""
        lo, scope, people, officer, board, category = self.open_board()
        thread = self.send(scope, board, category)
        row, = first_laws.proposed(lo.organism_id)
        self.assertEqual((row["label"], row["vote"]["thread"], row["title"]),
                         (first_laws.PROPOSED, str(thread), "Reserves"))

    def test_a_second_press_opens_the_vote_that_is_there(self):
        """Direction 213, box 2. "Send to the Board", pressed twice, opens the one vote. Pressed again with other
        words, it says what was sent and sends nothing. "Start a new one" sends those words as a new Policy."""
        from django.test import override_settings
        from django.urls import reverse
        from django.utils.html import strip_tags
        from tests.test_uc1_office_page import signed_in
        lo, scope, people, officer, board, category = self.open_board()
        me, page = signed_in(people[0]), reverse("policy_add", args=[lo.organism_id])
        press = {"title": "Reserves", "wording": "We keep three months of spending.", "family": "MANAGEMENT",
                 "key": str(uuid4()), "do": "record", "road": "TO_THE_BOARD"}
        with override_settings(ALLOWED_HOSTS=["testserver"]):
            first, second = me.post(page, press), me.post(page, press)
            self.assertEqual((first.status_code, second.status_code), (303, 303), "The second press did not open the vote.")
            self.assertEqual(second["Location"], first["Location"])
            told = me.post(page, press | {"wording": "We keep nine months of spending."})
            self.assertContains(told, "This Policy was already sent to the Board", status_code=409)
            self.assertContains(told, f'href="{first["Location"]}"', status_code=409)
            self.assertContains(told, "We keep three months of spending.", status_code=409)
            self.assertNotContains(told, "Nothing was recorded", status_code=409)
            self.assertEqual(len(first_laws.proposed(lo.organism_id)), 1)
            fresh = [me.post(page, press | {"wording": "We keep nine months of spending.", "do": "fresh"}) for _ in range(2)]
            self.assertEqual((fresh[0].status_code, fresh[0]["Location"]), (303, fresh[1]["Location"]))
            self.assertNotEqual(fresh[0]["Location"], first["Location"])
            self.assertEqual(len(first_laws.proposed(lo.organism_id)), 2)
            vote = strip_tags(me.get(first["Location"]).content.decode())
            self.assertIn("Policy proposed for adoption", vote)
            self.assertNotRegex(vote, r"policy-[0-9a-f]{8}")

    def test_a_failure_leaves_nothing_published(self):
        """TAR-1: direction 117 box 2. A Topic that cannot be opened undoes the draft and the publication."""
        lo, scope, people, officer, board, category = self.open_board()
        before = models.LibraryResource.objects.count()
        with self.assertRaises(discussion.DiscussionRefused):
            self.send(scope, board, category, heading="")
        self.assertEqual((models.LibraryResource.objects.count(), first_laws.proposed(lo.organism_id)), (before, []))

    def test_the_election_rule_goes_to_the_board_as_a_bylaw(self):
        """TAR-1: direction 117 box 2. The recorded rule is sent as a Bylaw and listed under its own title."""
        lo, scope, people, officer, board, category = self.open_board()
        from core import election_rule
        from tests.test_election_rule_form import TREASURER, cleaned
        office = TREASURER | {"nomination": "Read the office record."}
        data = cleaned()
        rule = election_rule.bylaw(data, office)
        self.send(scope, board, category, law_class="BYLAW", content=json.dumps(rule), family="",
                  heading="Adopt: Election of the Treasurer", markdown=election_rule.topic_words(election_rule.words(data, office), []))
        row, = first_laws.proposed(lo.organism_id)
        self.assertEqual((row["class_label"], row["title"]), ("Bylaw", "Election of the Treasurer"))


for _name, _value in vars(fixtures.authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(SendToTheBoardTests, _name, _value)
