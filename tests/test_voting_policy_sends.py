"""Direction 830, box 1: the check of a draft sends the Board's voting Policy to the Board, and a next one as the next version of the same law."""
import re
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_policy_pages, voting_policy_send
from src.intevia.services import cq, cq_reads, discussion, first_laws
from src.intevia.services import voting_policy as policy
from tests import test_voting_policy_counts as counts
from tests.test_the_coordinator_asks_the_board import opened
from tests.test_uc1_office_page import signed_in

STEPS = {"before": dict(clarity="on", clear="answers"), "vote": dict(days="5", abstain="yes"), "count": dict(total="all", carried="half")}


def written():
    return discussion._rows("""SELECT (SELECT count(*) FROM public.core_votingpolicytext) AS texts, (SELECT count(*) FROM public.core_discthread) AS topics,
        (SELECT count(*) FROM public.core_libraryresourceversion) AS versions, (SELECT count(*) FROM public.core_heldpolicyproposal) AS held,
        (SELECT count(*) FROM public.core_cqact WHERE thread_uuid IS NOT NULL) AS votes""")[0]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TheVotingPolicyIsSentTests(TransactionTestCase):
    for _name in ("topic", "board", "facts", "results", "begin", "answer", "close", "check_count", "open", "vote", "days"):
        locals()[_name] = vars(counts.TheVotingPolicyCountsTests)[_name] if _name in vars(counts.TheVotingPolicyCountsTests) else getattr(counts.TheVotingPolicyCountsTests, _name)

    def draft(self, client, lo, **change):
        for step, data in STEPS.items():
            page = reverse("voting_policy_step", args=[lo.organism_id, step])
            sent = {"seen": client.get(page).context["seen"], **{key: change.get(key, value) for key, value in data.items()}}
            self.assertEqual(client.post(page, sent).status_code, 303)
        self.check = reverse("voting_policy_check", args=[lo.organism_id])
        return client.get(self.check)

    def form(self, page):
        plan = page.context["plan"]
        return {"seen": plan.draft.saves, "tries": plan.tries, "basis": plan.basis}

    def sent(self, client, page):
        self.assertEqual(page.context["stops"], [])
        went = client.post(self.check, self.form(page))
        self.assertEqual(went.status_code, 303, went.context and went.context.get("problem"))
        return went["Location"]

    def journey(self, scope, board, address):
        return scope | {"circle_uuid": board.circle_uuid, "thread_uuid": UUID(re.search(r"/topics/([0-9a-f-]{36})", address).group(1))}

    def decide(self, journey, people, yes, no=0):
        ballot = self.open(journey, people)
        self.answer(journey, ballot, people, ["QUALIFIED"] * yes + ["NOT_QUALIFIED"] * no)
        return self.close(journey, ballot)

    def stopped(self, client, *said):
        before, page = written(), client.get(self.check)
        for words in said:
            self.assertContains(page, words)
        self.assertNotContains(page, "Send to the Board</button>")
        self.assertEqual(client.post(self.check, self.form(page)).status_code, 409)
        self.assertEqual(written(), before, "Nothing was sent.")
        return page

    def test_two_presses_make_one_vote_and_the_next_policy_is_the_next_version_of_the_same_law(self):
        """A Coordinator sends a draft, and a second press goes to the one vote. The Board adopts it, and its next Policy takes its place as version 2."""
        lo, scope, people, board = self.board(size=3)
        first = second = signed_in(people[0])
        page = self.draft(first, lo)
        address = self.sent(first, page)
        kept = written()
        self.assertEqual((kept["texts"], kept["topics"]), (1, 1))
        self.assertEqual(first.post(self.check, self.form(page))["Location"], address)
        self.assertEqual(written(), kept)
        waits = first.get(self.check)
        self.assertContains(waits, "This draft is with the Board.")
        self.assertNotContains(waits, "Send to the Board</button>")
        journey = self.journey(scope, board, address)
        self.assertEqual(self.decide(journey, people, 2, 1)["disposition"], "APPLIED")
        text = models.VotingPolicyText.objects.get()
        law, now = policy.law_now(lo), policy.adopted(lo)
        self.assertEqual((now["state"], now["version"], now["text"], law["number"]), ("IN_FORCE", 1, str(text.text_uuid), 1))
        self.assertEqual(text.compared_with["changes"][0], dict(rule="days", label="How long a vote lasts", old="7 days", new="5 days"))
        self.assertIn("days", [row["rule"] for row in text.advice])
        self.stopped(first, "Your Board has adopted these words already")
        suggestion = reverse("policy_suggestion", args=[lo.organism_id])
        page = reverse("organisation_law_version", args=[lo.organism_id, law["binding"], 1])
        for client, way in ((first, "Draft a change to this Policy"), (signed_in(people[2]), "An Organisation Coordinator can draft a change")):
            shown = client.get(page)
            self.assertContains(shown, way)
            self.assertNotContains(shown, "Suggest a Policy revision")
            self.assertNotContains(client.get(suggestion), "Board voting rules in Discussion")
        self.assertRedirects(first.get(suggestion, {"policy": law["binding"]}), reverse("voting_policy", args=[lo.organism_id]))
        self.assertContains(signed_in(people[2]).get(suggestion, {"policy": law["binding"]}), "This Policy is changed through its own draft.", status_code=409)
        page = self.draft(second, lo, days="3", carried="two_thirds")
        self.assertContains(page, "I wrote the changes shown here. The contributor list above is complete.")
        address = self.sent(second, page)
        self.assertEqual(second.post(self.check, self.form(page))["Location"], address)
        self.assertEqual(policy.adopted(lo)["version"], 1, "The first stays in force until the Board adopts the next.")
        journey = self.journey(scope, board, address)
        self.assertEqual(self.decide(journey, people, 3)["disposition"], "APPLIED")
        now, after = policy.adopted(lo), policy.law_now(lo)
        self.assertEqual((now["state"], now["version"], now["rules"]["vote_days"], after["reference"], after["number"]), ("IN_FORCE", 2, 3, law["reference"], 2))
        self.assertEqual(discussion._rows("""SELECT count(*) AS n FROM public.core_organismlawbinding b JOIN public.core_libraryresourceversion v ON v.id=b.version_id
            WHERE b.organism_id=%s AND v.content LIKE 'Board voting rules in Discussion%%' AND public.l_visible_window(b,public.intevia_clock_statement(),public.intevia_clock_statement())""",
                                           [lo.pk])[0]["n"], 1)
        _, ballot, _ = self.vote(scope, people, board, 2)
        self.assertEqual((self.days(ballot), self.facts(ballot)["rules"]["voting_policy"]["version"]), (3, 2))

    def test_a_coordinator_without_a_seat_sends_it_and_asks_again_after_a_lost_vote(self):
        """A Coordinator with no seat on the Board sends the first Policy, and puts the same words to it again after the Board did not adopt them; the next version is a trustee's to send."""
        clerk = opened(second=True)
        scope, people = clerk.scope(), clerk.trustees
        asked = []
        for yes, no in ((1, 2), (3, 0)):
            page = self.draft(clerk.client, clerk.lo) if not asked else clerk.client.get(self.check)
            self.assertContains(page, "You have no seat on the Board, so you cannot withdraw it after you send it.")
            if asked:
                self.assertContains(page, "The Board did not adopt these words on ")
                self.assertContains(page, "Put it to the Board’s vote again</button>")
            other = signed_in(clerk.second)
            seen = self.form(other.get(self.check))
            address = self.sent(clerk.client, page)
            self.assertEqual(other.post(self.check, seen)["Location"], address, "Two Coordinators make one vote.")
            self.assertNotIn(address, asked)
            asked.append(address)
            journey = self.journey(scope | {"credential": people[0].credential}, clerk.board, address)
            cq.mark_prepared(**journey, request_uuid=uuid4())
            for person in people:
                cq.confirm_clarity(**(journey | {"credential": person.credential}), request_uuid=uuid4(), version_uuid=cq.phase(**journey)["version"])
            ballot = cq_reads.vote_status(**journey)["ballot"]
            self.answer(journey, ballot, people, ["QUALIFIED"] * yes + ["NOT_QUALIFIED"] * no)
            self.close(journey, ballot)
        self.assertEqual(models.LawParticulars.objects.filter(organism=clerk.lo).count(), 1, "The same words are the same law.")
        self.assertEqual(policy.adopted(clerk.lo)["state"], "IN_FORCE")
        self.draft(clerk.client, clerk.lo, days="3")
        self.stopped(clerk.client, "only a trustee can put its next version to the Board", "You have no seat on the Board.")

    def test_a_lost_policy_never_comes_into_force_beside_a_later_one(self):
        """The page of a voting Policy that the Board did not adopt leads to the draft, and its old address asks the Board nothing, so the Board keeps one voting Policy."""
        lo, scope, people, board = self.board(size=3)
        for days, yes in (("9", 1), ("3", 3)):
            client = signed_in(people[0])
            address = self.sent(client, self.draft(client, lo, days=days))
            self.decide(self.journey(scope, board, address), people, yes, 3 - yes)
        client, before = signed_in(people[0]), written()
        lost, = first_laws.proposed(lo.organism_id)
        page = client.get(reverse("law_proposed", args=[lo.organism_id, lost["reference"]]))
        self.assertContains(page, "Open the draft of the voting Policy")
        self.assertNotContains(page, "vote again</button>")
        went = client.post(reverse("law_propose_again", args=[lo.organism_id, lost["reference"]]))
        self.assertRedirects(went, reverse("voting_policy", args=[lo.organism_id]), status_code=303)
        self.assertEqual(written(), before)
        self.assertEqual(policy.adopted(lo)["rules"]["vote_days"], 3)

    def test_the_text_leaves_to_the_constitution_how_many_must_take_part(self):
        """Nine trustees whose constitution asks for a quorum of three: the Policy gives no other number, and three votes carry, as the Board adopted."""
        lo, scope, people, board = counts.counting.board_with_clause([
            ("majority", "Decisions are made by a majority of the trustees present and voting"), ("quorum", "The quorum is three trustees")])
        discussion.ensure_board(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        client = signed_in(people[0])
        address = self.sent(client, self.draft(client, lo))
        text = models.VotingPolicyText.objects.get().text.split("\n")
        self.assertIn("The constitution sets how many trustees must take part.", text)
        self.assertNotIn("More than half of all trustees must take part.", text)
        self.assertEqual(self.decide(self.journey(scope, board, address), people, 9)["disposition"], "APPLIED")
        self.assertEqual(policy.adopted(lo)["state"], "IN_FORCE")
        _, _, result = self.vote(scope, people, board, 3)
        self.check_count(result, total=9, eligible=9, yes=3, required=3, denominator=3, kind="QUALIFIED")

    def test_what_stops_a_send_is_said_before_the_press(self):
        """A rule that changed since the draft began, first business, a clause the Policy cannot hold and numbers it cannot write each stop the send, with the way on, and an old page sends nothing."""
        lo, scope, people, board = self.board(size=3)
        client = signed_in(people[0])
        page = self.draft(client, lo)
        for step in ("vote",):
            address = reverse("voting_policy_step", args=[lo.organism_id, step])
            client.post(address, {"seen": client.get(address).context["seen"], "days": "4", "abstain": "no"})
        before = written()
        self.assertContains(client.post(self.check, self.form(page)), voting_policy_send.MOVED_ON, status_code=409)
        self.assertEqual(written(), before)
        held = cq.settings(**scope)
        held["settings"] |= {"vote_days": 10, "clarity_days": 9}
        with patch.object(voting_policy_send.first_business, "standing", return_value={"state": "NOT_ASKED"}), \
                patch.object(voting_policy_send.first_business, "link", return_value=("/first/", "Open the Board's first vote")):
            self.stopped(client, "Other motions wait until your Board&#x27;s first vote", "/first/")
        with patch.object(voting_policy_pages, "cut", return_value=("", {})):
            self.stopped(client, "Your constitution sets a voting rule that this Policy cannot hold yet.")
        with patch.object(cq, "settings", return_value=held):
            page = self.stopped(client, "How long a vote lasts: 10 days. It was: 7 days.", "Look at Step 2 again and save it.",
                                "In your organisation Clarity lasts up to 9 days.")
        self.assertEqual(len(page.context["stops"]), 2)

    def test_a_board_that_is_not_open_or_too_small_is_not_asked(self):
        """Before the Board is open the check says so, with the way to the Board."""
        from tests.test_the_clerk_opens_the_board import Clerk
        clerk = Clerk()
        self.draft(clerk.client, clerk.lo)
        self.stopped(clerk.client, "Your Board is not open, so it cannot decide.", "Go to your Board")

    def test_a_failure_leaves_nothing_behind(self):
        """Where the last of the four calls fails, no text, no law and no Topic is left, and the same page can be pressed again."""
        lo, scope, people, board = self.board(size=3)
        client = signed_in(people[0])
        page, before = self.draft(client, lo), written()
        with patch.object(cq, "put_forward", side_effect=DatabaseError):
            self.assertContains(client.post(self.check, self.form(page)), voting_policy_send.NOT_SENT, status_code=409)
        self.assertEqual(written(), before)
        self.sent(client, page)
        row = models.VotingPolicyText.objects.get()
        with connection.cursor() as cursor:
            cursor.execute("SELECT content FROM public.core_libraryresourceversion WHERE content LIKE 'Board voting rules%'")
            self.assertEqual(cursor.fetchone()[0], row.text, "Letter for letter.")

    def test_two_presses_at_one_moment_make_one_vote(self):
        """Two people, each on a connection of their own, press one page at the same moment, for the first Policy: one text, one law, one Topic and one vote."""
        from threading import Barrier, Thread
        clerk = opened(second=True)
        self.draft(clerk.client, clerk.lo)
        clients = [clerk.client, signed_in(clerk.second), signed_in(clerk.person)]
        forms, start, went = [self.form(client.get(self.check)) for client in clients], Barrier(3), []

        def press(client, form):
            try:
                start.wait()
                went.append(client.post(self.check, form)["Location"])
            finally:
                connection.close()
        threads = [Thread(target=press, args=pair) for pair in zip(clients, forms)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((len(went), len(set(went))), (3, 1))
        kept = written()
        self.assertEqual((kept["texts"], kept["topics"]), (1, 1))

    def test_everyone_of_the_votes_cast_is_stopped_by_one_vote_against(self):
        """Where everyone must agree and only the votes cast are counted, the check says what stops it, and not that all trustees must vote."""
        says = lambda **rule: voting_policy_pages._carries(counts.FILM | rule, 9)
        self.assertEqual(says(carried="everyone"), ["All trustees must vote for it."])
        self.assertEqual(says(carried="everyone", total="cast"), ["Everyone who votes must vote for it.", "One vote against stops it."])
        self.assertEqual(says(carried="everyone", total="part")[1], "One vote against stops it, and so does one abstention.")
