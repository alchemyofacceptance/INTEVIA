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

    def test_a_result_says_whose_answers_counted_it_and_a_confirmed_answer_is_closed(self):
        """Before the Board confirms its rules a result names who gave the answers; after a yes it names the day, the Coordinator can change none alone, and a later copy confirms nothing."""
        from datetime import timedelta
        from core import whose_rules
        from intevia.test_postgresql_backend.clock import advance
        from src.intevia.services.person_names import shown
        lo, scope, people, board = board_with_clause([("majority", MAJORITY)], seats=3)
        scope = scope | {"circle_uuid": board.circle_uuid}
        discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        def vote():
            thread = confirmation.open_vote(scope["credential"], lo.organism_id, (board.circle_uuid, category))
            journey = scope | {"thread_uuid": thread}
            votes.settle(journey, votes.open_motion(journey, cq.phase(**journey)["version"], people), people)
            result = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s AND operation='SETTLE'", [thread])[0]["act_uuid"]
            return reverse("discussion_result", args=[lo.organism_id, board.circle_uuid, thread, result])
        client, rules = signed_in(people[0]), reverse("voting_rules", args=[lo.organism_id])
        self.assertContains(client.get(rules), "Your Board has not confirmed these rules")
        first = client.get(vote())
        self.assertContains(first, "INTEVIA has a rule of its own for this vote: every trustee in office must vote for it.")
        self.assertNotContains(first, "Constitution, clause")
        self.assertContains(client.get(rules), "Your Board confirmed these rules on")
        self.assertContains(client.get(reverse("board_minutes", args=[lo.organism_id])), "INTEVIA has a rule of its own for this vote")
        self.assertContains(client.get(reverse("voting_rules_check", args=[lo.organism_id])), "can no longer change them alone")
        outside = reverse("outside_meeting", args=[lo.organism_id])
        page = client.get(outside + "?change=1")
        self.assertNotContains(page, "Record answer")
        count = models.VotingRuleCheck.objects.count()
        self.assertEqual(client.post(outside, {"seen": page.context["seen"], "answer": "SILENT"}).status_code, 409)
        self.assertEqual(models.VotingRuleCheck.objects.count(), count)
        ballot = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE organism_id=%s AND operation IN ('PROCEED','OPEN_VOTE')", [lo.pk])[0]["act_uuid"]
        rule = {key: value for line in rules_in_force.read(lo) if line["body"] == "BOARD" and line["line"] in rules_in_force.FIELDS
                for key, value in line["value"].items()}
        reader, record = whose_rules.Reader(lo, [ballot]), {"ballot": ballot, "rule": rule}
        self.assertEqual(reader.say(record), f"Counted by the answers of {shown(people[0])}. The Board had not confirmed them when voting opened.")
        reader.opened[str(ballot)] = reader.motions[-1][0] + timedelta(minutes=1)
        self.assertIn("Counted by the rules that the Board confirmed on", reader.say(record))
        self.assertIn("They are not all the rules that the Board confirmed on", reader.say(record | {"rule": rule | {"vote_days": 9}}))
        advance(timedelta(minutes=5))
        old = models.ConstitutionImport.objects.get(living_organism=lo)
        old.pk, old.approved_at = None, discussion._rows("SELECT public.intevia_clock_statement() AS at")[0]["at"]
        old.save()
        self.assertFalse(any(line["confirmed"] for line in rules_in_force.read(lo)))
