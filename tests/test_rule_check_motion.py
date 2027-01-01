from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation as confirmation, models, rules_in_force, voting_rules
from src.intevia.services import cq, discussion
from tests import cq_settings_support as votes
from tests.test_board_discussion_count import MAJORITY, board_with_clause
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class NamedMotion(TransactionTestCase):
    def test_only_the_rules_in_the_carried_motion_are_confirmed(self):
        """A later answer remains unconfirmed even when every trustee votes for the original motion."""
        lo, scope, people, board = board_with_clause([("majority", MAJORITY)], seats=3)
        scope = scope | {"circle_uuid": board.circle_uuid}
        discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        args = (scope["credential"], lo.organism_id, (board.circle_uuid, category))
        thread = confirmation.open_vote(*args)
        self.assertEqual(thread, confirmation.open_vote(*args))
        journey = scope | {"thread_uuid": thread}
        client = signed_in(people[1])
        url = reverse("discussion_topic", args=[lo.organism_id, board.circle_uuid, thread])
        page = client.get(url)
        self.assertContains(page, confirmation.RULE_HEADING)
        self.assertContains(page, MAJORITY)
        self.assertContains(page, "It does not say")
        self.assertContains(page, "chosen by")
        self.assertFalse(any(line["confirmed"] for line in rules_in_force.read(lo)))
        items = models.RuleCheckItem.objects.filter(thread_uuid=thread)
        original = list(items.values_list("as_named", flat=True))
        item = items.get(body="BOARD", line="carried")
        self.assertEqual(item.as_named["clauses"][0]["number"], "15")
        with self.assertRaises(ValidationError):
            items.update(as_named={})
        with self.assertRaises(ValidationError):
            item.delete()
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("UPDATE public.core_rulecheckitem SET as_named='{}' WHERE id=%s", [item.pk])
        ballot = votes.open_motion(journey, cq.phase(**journey)["version"], people)
        voting_rules.say(lo, people[1], "BOARD", "carried", voting_rules.usual_rule("carried"))
        self.assertContains(client.get(url), "It does not confirm a later answer.")
        votes.settle(journey, ballot, people)
        self.assertTrue(confirmation.rounds_of([thread])[0]["result"]["carried"])
        self.assertEqual(original, list(items.values_list("as_named", flat=True)))
        lines = {(r["body"], r["line"]): r for r in rules_in_force.read(lo)}
        self.assertFalse(lines["BOARD", "carried"]["confirmed"])
        self.assertTrue(lines["BOARD", "outside"]["confirmed"])
        self.assertContains(client.get(url), "Confirmed by the Board on")
