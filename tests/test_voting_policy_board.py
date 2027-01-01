"""Direction 830, box 2: what the Board sees of a proposed voting Policy, and the three ends of its vote."""
import re
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import voting_policy_board
from src.intevia.services import cq, cq_reads
from src.intevia.services import voting_policy as policy
from tests import test_law_acts as law
from tests import test_voting_policy_sends as sends
from tests.test_the_coordinator_asks_the_board import opened
from tests.test_uc1_office_page import signed_in

WOULD = "Board votes in Discussion would last up to 5 days instead of 7."
NOW = "Board votes in Discussion now last up to 5 days instead of 7."
STILL = "Board votes in Discussion still last up to 7 days."
RULE_LINE = "Counted by the Board’s voting Policy, version 1, adopted on "


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WhatTheBoardSeesTests(TransactionTestCase):
    for _name in ("topic", "board", "facts", "results", "begin", "answer", "close", "check_count", "open", "vote", "days", "draft", "form", "sent", "journey", "decide"):
        locals()[_name] = vars(sends.TheVotingPolicyIsSentTests)[_name]

    def result(self, client, lo, board, journey):
        act = self.results(journey)[-1]["act_uuid"]
        return client.get(reverse("discussion_result", args=[lo.organism_id, board.circle_uuid, journey["thread_uuid"], act]), follow=True)

    def says(self, page, yes=(), no=()):
        words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.content.decode()))
        for line in yes:
            self.assertIn(line, words)
        for line in no:
            self.assertNotIn(line, words)
        return words

    def test_the_change_comes_first_and_an_adopted_policy_is_named_everywhere(self):
        """A trustee reads the change, the advice and the text by a link; once adopted, the result, the text, the rules page and the law's page say so, with the advice that stood there."""
        lo, scope, people, board = self.board(size=3)
        sender, trustee = signed_in(people[0]), signed_in(people[1])
        address = self.sent(sender, self.draft(sender, lo))
        journey = self.journey(scope, board, address)
        text = reverse("voting_policy_text", args=[lo.organism_id, journey["thread_uuid"]])
        own = self.says(sender.get(address), ["Sent to the Board", "You put version 1 of the Policy to the Board on", "Withdraw Suggestion", WOULD])
        self.assertLess(own.index(WOULD), own.index("Opening post"))
        self.says(trustee.get(address), [WOULD, "INTEVIA does not recommend 5 days.", "Otherwise the choice is your Board’s.", "Read the whole Policy · Version 1"],
                  ["You put version 1", "Withdraw Suggestion", "The motion wording can still change", "A vote lasts up to 5 days."])
        self.says(trustee.get(text), ["Proposed. Not in force.", "A vote lasts up to 5 days.", "the Chair, or whoever acts for the Chair, can extend once"])
        cq.mark_prepared(**journey, request_uuid=uuid4())
        clarity = trustee.get(address)
        self.says(clarity, ["As soon as every trustee is clear, the vote opens, without waiting for the time to end."])
        self.assertNotRegex(clarity.content.decode(), r'<div class="notice vote-feedback">\s*</div>')
        for person in people[1:]:
            cq.confirm_clarity(**(journey | {"credential": person.credential}), request_uuid=uuid4(), version_uuid=cq.phase(**journey)["version"])
        ballot = cq_reads.vote_status(**journey)["ballot"]
        self.says(trustee.get(address), ["This vote follows today’s rules, and not the proposed ones.", "Why"])
        self.answer(journey, ballot, people, ["QUALIFIED"] * 3)
        self.close(journey, ballot)
        self.says(self.result(trustee, lo, board, journey), ["The Board adopted its voting Policy", "What took effect", NOW, "Board Policy · Version 1", "INTEVIA’s advice on the record",
                                                            "INTEVIA does not recommend 5 days."], ["Suggest a Policy revision", "What stays in force"])
        self.says(trustee.get(address), [NOW, "In force since "], [WOULD])
        self.says(trustee.get(text), ["In force since ", "Open the law’s own page"], ["Proposed."])
        rules = trustee.get(reverse("voting_rules", args=[lo.organism_id]))
        self.says(rules, ["The Board adopted its voting Policy on ", "Board Policy · Version 1", "On · 7 days", "By the Board’s vote", NOW, "INTEVIA’s advice that stood there:"])
        self.assertContains(rules, reverse("organisation_law_version", args=[lo.organism_id, policy.law_now(lo)["binding"], 1]))
        other, _, _ = self.vote(scope, people, board, 1, no=1)
        self.says(self.result(signed_in(people[1]), lo, board, other), [RULE_LINE], ["The Board adopted its voting Policy", "INTEVIA’s advice on the record"])

    def test_a_lost_vote_says_what_stays_and_the_way_on(self):
        """A Policy that the Board did not adopt says what stays in force; the Coordinator gets the way to ask again, and nobody else does."""
        lo, scope, people, board = self.board(size=3)
        sender, trustee = signed_in(people[0]), signed_in(people[1])
        journey = self.journey(scope, board, self.sent(sender, self.draft(sender, lo)))
        self.decide(journey, people, 1, 2)
        lost = ["The Board did not adopt this voting Policy", "What stays in force", STILL, "This Policy did not come into force."]
        self.says(self.result(sender, lo, board, journey), [*lost, "What you can do next", "Put it to the Board’s vote again", "Back to Topic"], [NOW, "What took effect"])
        self.says(self.result(trustee, lo, board, journey), lost, ["What you can do next", NOW])
        self.says(trustee.get(reverse("voting_policy_text", args=[lo.organism_id, journey["thread_uuid"]])), ["Not adopted on "], ["Proposed."])

    def test_a_carried_vote_that_changed_nothing_never_looks_like_an_adoption(self):
        """A carried vote that put nothing in force says so, on its result and on its text, and no rule is said to have changed."""
        clerk = opened()
        address = self.sent(clerk.client, self.draft(clerk.client, clerk.lo))
        self.says(clerk.client.get(address), ["You have no seat on the Board, so you cannot withdraw it or vote on it.", "Any trustee can mark it as prepared."], ["Withdraw Suggestion"])
        journey = self.journey(clerk.scope(clerk.trustees[0]), clerk.board, address)
        ballot = self.open(journey, [clerk.person, *clerk.trustees])
        with connection.cursor() as cursor:
            # The database then finds that the words voted on no longer say this law (0304).
            cursor.execute("SELECT pg_get_functiondef('public.disc_law_said(bigint,text,text,text,text)'::regprocedure)")
            original, = cursor.fetchone()
            cursor.execute("""CREATE OR REPLACE FUNCTION public.disc_law_said(p_lo bigint,p_resource text,p_version text,p_title text,p_words text)
                RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT false $$""")
            try:
                self.answer(journey, ballot, clerk.trustees, ["QUALIFIED"] * 3)
                settled = self.close(journey, ballot)
            finally:
                cursor.execute(original)
        self.assertEqual(settled["disposition"], "NO_EFFECT")
        nothing = self.result(signed_in(clerk.trustees[1]), clerk.lo, clerk.board, journey)
        self.says(nothing, ["The vote was carried, but nothing came into force", "What stays in force", STILL], [NOW, "The Board adopted its voting Policy", "What took effect"])
        self.says(clerk.client.get(address), [STILL], [NOW])
        self.says(clerk.client.get(reverse("voting_policy_text", args=[clerk.lo.organism_id, journey["thread_uuid"]])), ["but not in force."], ["In force since"])
        self.assertIsNone(policy.adopted(clerk.lo))

    def test_the_sender_withdraws_it_during_preparation_and_nobody_else_can(self):
        """The trustee who sent it takes it back before Clarity, by a page that asks once; another trustee and a later moment are refused."""
        lo, scope, people, board = self.board(size=3)
        sender, trustee = signed_in(people[0]), signed_in(people[1])
        page = self.draft(sender, lo)
        journey = self.journey(scope, board, self.sent(sender, page))
        address = reverse("voting_policy_withdraw", args=[lo.organism_id, board.circle_uuid, journey["thread_uuid"]])
        self.says(trustee.get(address), ["You cannot withdraw it here now."])
        self.assertEqual(trustee.post(address, {"key": uuid4()}).status_code, 409)
        shown = sender.get(address)
        self.says(shown, ["Withdraw this Suggestion?", "Your draft is kept"])
        self.assertEqual(sender.post(address, {"key": shown.context["key"]}).status_code, 303)
        self.says(sender.get(reverse("discussion_topic", args=[lo.organism_id, board.circle_uuid, journey["thread_uuid"]])), ["Withdrawn on ", STILL], ["Sent to the Board"])
        again = self.journey(scope, board, self.sent(sender, sender.get(self.check)))
        opening = sender.get(reverse("discussion_topic", args=[lo.organism_id, board.circle_uuid, again["thread_uuid"]]))
        self.says(opening, ["This Policy is put to the Board again, with the same words. The first Suggestion was withdrawn on "], ["Withdrawn on ", "It is put to the Board again"])
        cq.mark_prepared(**again, request_uuid=uuid4())
        later = reverse("voting_policy_withdraw", args=[lo.organism_id, board.circle_uuid, again["thread_uuid"]])
        self.says(sender.get(later), ["You cannot withdraw it here now."])

    def test_the_words_of_a_next_version_stay_with_the_board_after_a_lost_vote(self):
        """A member reads a first version, and a next one while the Board decides; after the Board did not adopt the next one, a member without a seat is not shown its words."""
        lo, scope, people, board = self.board(size=3)
        sender, member = signed_in(people[0]), signed_in(law.add_member(lo))
        first = self.journey(scope, board, self.sent(sender, self.draft(sender, lo)))
        self.says(member.get(reverse("voting_policy_text", args=[lo.organism_id, first["thread_uuid"]])), ["Proposed. Not in force."])
        self.decide(first, people, 3)
        address = self.sent(sender, self.draft(sender, lo, days="3"))
        second = self.journey(scope, board, address)
        self.says(signed_in(people[1]).get(address), ["Board votes in Discussion would last up to 3 days instead of 5.", "Version 2"], ["Suggest different words"])
        self.decide(second, people, 1, 2)
        text = reverse("voting_policy_text", args=[lo.organism_id, second["thread_uuid"]])
        self.assertEqual(member.get(text).status_code, 404)
        self.says(signed_in(people[1]).get(address), ["What stays in force", "Board votes in Discussion still last up to 5 days.", "Not adopted on "], ["Suggest different words"])
        self.says(member.get(address), [voting_policy_board.NOT_SHOWN], ["still last up to"])
        self.says(self.result(member, lo, board, second), ["The Board did not adopt this voting Policy", voting_policy_board.NOT_SHOWN], ["still last up to"])
        self.says(signed_in(people[1]).get(text), ["Not adopted on ", "A vote lasts up to 3 days."])
        self.assertEqual(policy.adopted(lo)["version"], 1)

    def test_an_old_vote_never_says_an_old_rule_as_the_rule_of_today(self):
        """Once the Board has adopted version 2, the pages of version 1 and of a lost vote before it say what held then, and where the rules of today stand."""
        lo, scope, people, board = self.board(size=3)
        sender, trustee, votes = signed_in(people[0]), signed_in(people[1]), []
        for days, yes in (("5", 3), ("3", 1), ("2", 3)):
            votes.append(self.journey(scope, board, self.sent(sender, self.draft(sender, lo, days=days))))
            self.decide(votes[-1], people, yes, 3 - yes)
        today = "“How your organisation votes” shows the rules of today."
        for journey, then in zip(votes, ("then lasted up to 5 days instead of 7.", "still lasted up to 5 days.", "now last up to 2 days instead of 5.")):
            topic = trustee.get(reverse("discussion_topic", args=[lo.organism_id, board.circle_uuid, journey["thread_uuid"]]))
            for page in (topic, self.result(trustee, lo, board, journey)):
                self.says(page, [f"Board votes in Discussion {then}", today], [NOW, "still last up to", "continue to apply"])
            if journey == votes[1]:
                self.says(self.result(trustee, lo, board, journey), ["The rules stayed as they were that day."], ["All the rules of that day went on."])
        self.says(trustee.get(reverse("voting_rules", args=[lo.organism_id])), ["then lasted up to 5 days instead of 7.", "now last up to 2 days instead of 5."], [NOW])

    def test_the_words_of_a_next_version_stay_with_the_board_while_it_decides(self):
        """While the Board decides on a next version, a member without a seat is shown neither its change, nor the advice on it, nor a link that does not open."""
        lo, scope, people, board = self.board(size=3)
        sender, member = signed_in(people[0]), signed_in(law.add_member(lo))
        self.decide(self.journey(scope, board, self.sent(sender, self.draft(sender, lo))), people, 3)
        address = self.sent(sender, self.draft(sender, lo, days="3"))
        journey = self.journey(scope, board, address)
        text, change = reverse("voting_policy_text", args=[lo.organism_id, journey["thread_uuid"]]), "would last up to 3 days instead of 5."
        for phase in ("PREPARATION", "VOTING"):
            self.assertEqual(cq.phase(**journey)["phase"], phase)
            shown = member.get(address)
            self.says(shown, [voting_policy_board.NOT_VOTED_ON, "Proposed. Not in force."], [change, "INTEVIA does not recommend 3 days.", "One proposed change"])
            self.assertNotContains(shown, text)
            self.assertEqual(member.get(text).status_code, 404)
            trustee = signed_in(people[1])
            self.says(trustee.get(address), [change, "INTEVIA does not recommend 3 days."], [voting_policy_board.NOT_VOTED_ON])
            self.assertEqual(trustee.get(text).status_code, 200)
            if phase == "PREPARATION":
                self.open(journey, people)

    def test_a_withdrawn_next_version_is_never_said_to_have_been_voted_on(self):
        """The sender takes back a next version: nobody is told that the Board voted on its words."""
        lo, scope, people, board = self.board(size=3)
        sender = signed_in(people[0])
        self.decide(self.journey(scope, board, self.sent(sender, self.draft(sender, lo))), people, 3)
        address = self.sent(sender, self.draft(sender, lo, days="3"))
        cq.withdraw(**self.journey(scope, board, address), request_uuid=uuid4())
        for client in (sender, signed_in(people[1]), signed_in(law.add_member(lo))):
            self.says(client.get(address), ["Withdrawn on ", voting_policy_board.NOT_VOTED_ON], ["that the Board voted on"])
