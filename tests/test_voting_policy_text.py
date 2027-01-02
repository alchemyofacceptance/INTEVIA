"""Direction 794, box 2: the text of a Board's voting Policy from its values, and the kept draft."""
import json
from itertools import product

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import voting_policy as policy
from tests import test_law_acts as laws
from tests.ilc_entry_support import appoint_coordinator

ACCEPTED = dict(clarity="on", clear="answers", days=5, abstain=True, total="all", carried="half",
                constitution=[dict(where="clause 8", lines=["The trustees may take decisions outside a meeting.",
                                                            "The chair has no casting vote on them."])])
# The words of page 05d of return 454 with the mends of return 456, which Carmian accepted (capture AGH).
PAGE = """Board voting rules in Discussion

These rules cover the Board’s votes in Discussion where the constitution leaves a choice.
The members’ own votes and elections keep their own rules.

Before the vote
Only the author can put a Suggestion forward.
The Board has up to 3 days to discuss the Suggestion before Clarity, and marking it as prepared starts Clarity sooner.

Clarity
Everyone who answers must be clear about the wording.
Trustees have 7 days to say that the wording is clear, or to ask a question.
As soon as every trustee is clear, the vote opens, without waiting for the 7 days to end.
An open question holds the vote.
If a question is still open when the 7 days end, the Chair, or whoever acts for the Chair, can extend once, and can then go ahead.
A trustee who stays silent, or whose question is still open, cannot vote, and the record says so.
They still count in the total.
The vote opens only if more than half of all trustees are clear.
If the wording changes, everyone must say again that they are clear.

The vote
A vote lasts up to 5 days.
A vote ends sooner once everyone who can vote has answered.
Trustees may abstain.

The count
More than half of all trustees in office when the vote closes must vote for a proposal to carry it.
The total includes trustees who stay silent, abstain, sit out or have a conflict.
A trustee with a conflict cannot vote.
A trustee who joins while a vote is open counts in the total, but cannot vote on it.
A trustee who leaves before the vote closes no longer counts, and neither does their answer.
The Board needs at least three trustees in office.
A tied Suggestion does not pass.

What the constitution decides
Constitution, clause 8
The trustees may take decisions outside a meeting.
The chair has no casting vote on them."""


class VotingPolicyRulesTests(TransactionTestCase):
    def test_the_count_does_what_the_words_say(self):
        """The values of a Policy give rules that the count itself knows, and the count carries a proposal exactly where the words say so."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT settings FROM public.cq_platform_defaults")
            defaults = cursor.fetchone()[0]
            defaults = json.loads(defaults) if isinstance(defaults, str) else defaults

            def carried(values, yes, no=0, abstain=0, size=9):
                rules = defaults | policy.rules(ACCEPTED | values) | dict(total="SEATED_AT_CLOSE", waive_minimum=True)
                cursor.execute("SELECT public.cq_count_decision(%s::jsonb,%s,%s,%s,%s)->>'kind'", [json.dumps(rules), size, yes, no, abstain])
                return cursor.fetchone()[0] == "QUALIFIED"

            self.assertLessEqual(set(policy.rules(ACCEPTED)), set(defaults), "Every rule is one that the count reads.")
            # (the values, yes, no, abstaining, carried) for nine trustees
            cases = [(dict(), 5, 0, 0, True), (dict(), 4, 0, 5, False), (dict(), 5, 4, 0, True),
                     (dict(carried="three_fifths"), 5, 0, 0, False), (dict(carried="three_fifths"), 6, 0, 0, True),
                     (dict(carried="two_thirds"), 5, 0, 0, False), (dict(carried="two_thirds"), 6, 3, 0, True),
                     (dict(carried="three_quarters"), 6, 0, 0, False), (dict(carried="three_quarters"), 7, 0, 0, True),
                     (dict(carried="everyone"), 8, 0, 0, False), (dict(carried="everyone"), 9, 0, 0, True),
                     (dict(carried="percent", carried_percent=60), 5, 0, 0, False), (dict(carried="percent", carried_percent=60), 6, 0, 0, True),
                     (dict(total="cast"), 3, 2, 0, True), (dict(total="cast"), 3, 1, 0, False), (dict(total="cast"), 2, 3, 0, False),
                     (dict(total="cast", carried="two_thirds"), 3, 2, 0, False), (dict(total="cast", carried="two_thirds"), 4, 2, 0, True),
                     (dict(total="part"), 3, 0, 2, True), (dict(total="part"), 2, 0, 3, False), (dict(total="part"), 3, 0, 1, False)]
            for values, yes, no, abstain, said in cases:
                with self.subTest(values=values, yes=yes, no=no, abstain=abstain):
                    self.assertEqual(carried(values, yes, no, abstain), said)
        found = policy.rules(ACCEPTED | dict(clear="all", days=5, abstain=False))
        self.assertEqual((found["cdpt_percent"], found["vote_days"], found["abstention"], found["clarity_stage"]), (100, 5, False, True))
        without = {key: value for key, value in ACCEPTED.items() if key != "clear"} | dict(clarity="off")
        self.assertIs(policy.rules(without)["clarity_stage"], False)
        every = policy.text(ACCEPTED | dict(clear="all"))
        self.assertIn("If one trustee says nothing in Clarity, no vote can open.", every)
        self.assertNotIn("can then go ahead", every)
        self.assertNotIn("cannot vote, and the record says so", every)
        for total in ("cast", "part"):
            self.assertIn("More than half of all trustees must take part.", policy.text(ACCEPTED | dict(total=total)))
            self.assertIn("\nA trustee who joins while a vote is open cannot vote on it.\n", policy.text(ACCEPTED | dict(total=total)))
            for clear in (dict(), dict(clear="percent", clear_percent=75)):
                self.assertNotIn("still count in the total", policy.text(ACCEPTED | dict(total=total) | clear), "Only the whole Board as the total counts them.")
        self.assertNotIn("must take part.", policy.text(ACCEPTED))
        with self.assertRaises(policy.PolicyRefused):
            policy.rules(ACCEPTED | dict(days=40))


class VotingPolicyTextTests(TransactionTestCase):
    def test_one_place_writes_the_text_and_every_choice_changes_it(self):
        """The accepted values give the accepted page word for word, every other choice gives another text, the same values the same text, and a value outside the lists gives none."""
        self.assertEqual(policy.text(ACCEPTED), PAGE)
        self.assertEqual(policy.text(dict(reversed(ACCEPTED.items()))), PAGE)
        seen = {}
        clear = [dict(clarity="off")] + [dict(clarity="on", clear=c) for c in ("answers", "all")] + [dict(clarity="on", clear="percent", clear_percent=75)]
        carried = [dict(carried=c) for c in ("half", "three_fifths", "two_thirds", "three_quarters", "everyone")] + [dict(carried="percent", carried_percent=60)]
        for first, days, abstain, total, share in product(clear, (1, 5, 7), (True, False), ("all", "cast", "part"), carried):
            values = dict(first, days=days, abstain=abstain, total=total, **share)
            words = policy.text(values)
            self.assertNotIn(words, seen, (values, seen.get(words)))
            seen[words] = values
            self.assertIn(f"A vote lasts up to {days} day{'' if days == 1 else 's'}.", words)
        self.assertEqual(len(seen), 4 * 3 * 2 * 3 * 6)
        outside = [dict(days=0), dict(days=29), dict(days="5"), dict(days=5.5), dict(abstain="yes"), dict(total="some"), dict(carried="most"),
                   dict(carried="percent"), dict(carried_percent=60), dict(carried="percent", carried_percent=50), dict(clear="percent"),
                   dict(clear_percent=75), dict(clarity="off"), dict(clarity="maybe"), dict(other=1), dict(constitution="clause 8"),
                   dict(constitution=[dict(where="clause 8\nA tied Suggestion passes.", lines=["x"])]),
                   dict(constitution=[dict(where="clause 8", lines=["one\ntwo"])])]
        for change in outside:
            with self.subTest(change=change), self.assertRaises(policy.PolicyRefused):
                policy.text(ACCEPTED | change)
        for missing in ("clarity", "clear", "days", "abstain", "total", "carried"):
            with self.subTest(missing=missing), self.assertRaises(policy.PolicyRefused):
                policy.text({key: value for key, value in ACCEPTED.items() if key != missing})

    def test_a_kept_text_is_the_databases_own_and_is_never_changed(self):
        """A kept text holds the words that the database wrote from its values, whatever words were offered, takes the next version, and cannot be changed or removed."""
        home, _ = laws.ordinary_birth()
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO public.core_votingpolicytext
                (text_uuid, living_organism_id, version, policy_values, advice, compared_with, text, digest, written_at)
                VALUES (gen_random_uuid(), %s, 99, %s::jsonb, '[]', '{}', 'A vote lasts up to 7 days.', 'x', now())""",
                           [home.pk, policy._json(ACCEPTED)])
        first = models.VotingPolicyText.objects.get()
        self.assertEqual((first.text, first.version, len(first.digest)), (PAGE, 1, 64))
        second = policy.write(home, ACCEPTED | dict(days=7), advice=["INTEVIA does not recommend 5 days."], compared_with=dict(days=7))
        second.refresh_from_db()
        self.assertEqual((second.version, policy.says(second)), (2, True))
        self.assertIn("A vote lasts up to 7 days.", second.text)
        for change in ("UPDATE public.core_votingpolicytext SET text='A vote lasts up to 1 day.'", "DELETE FROM public.core_votingpolicytext",
                       "TRUNCATE public.core_votingpolicytext"):
            with self.subTest(change=change), self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(change)
        with self.assertRaises(policy.PolicyRefused):
            policy.write(home, ACCEPTED | dict(days=40))
        self.assertEqual(models.VotingPolicyText.objects.count(), 2)

    def test_the_draft_is_kept_for_the_coordinators_and_an_old_page_does_not_overwrite_a_newer_save(self):
        """One draft is kept for an organisation: a Coordinator leaves and comes back, a second Coordinator goes on, an old page is refused and told, and nobody else saves."""
        home, founder = laws.ordinary_birth()
        second, member = laws.add_member(home), laws.add_member(home)
        appoint_coordinator(home, founder, second)
        self.assertIsNone(policy.draft(home))
        first = policy.save(home, founder, dict(clarity="on", clear="answers"), steps=["before"])
        self.assertEqual((first.saves, first.steps, first.saved_by), (1, ["before"], founder))
        back = policy.draft(home)
        self.assertEqual((back.policy_values, back.send_key), (dict(clarity="on", clear="answers"), first.send_key))
        on = policy.save(home, second, back.policy_values | dict(days=5, abstain=True), steps=["vote", "before"], seen=back.saves)
        self.assertEqual((on.saves, on.steps, on.saved_by, on.send_key), (2, ["before", "vote"], second, first.send_key))
        with self.assertRaises(policy.PolicyRefused) as old:
            policy.save(home, founder, dict(clarity="off"), steps=["before"], seen=1)
        self.assertEqual((old.exception.code, old.exception.cause), ("NEWER", policy.NEWER))
        for person, values, code in ((member, dict(days=5), "OFFICE"), (founder, dict(days=40), "VALUE"), (founder, dict(nine=9), "VALUE")):
            with self.subTest(code=code), self.assertRaises(policy.PolicyRefused) as refused:
                policy.save(home, person, values, seen=2)
            self.assertEqual(refused.exception.code, code)
        kept = policy.draft(home)
        self.assertEqual((kept.saves, kept.policy_values, models.VotingPolicyDraft.objects.count()),
                         (2, dict(clarity="on", clear="answers", days=5, abstain=True), 1))
