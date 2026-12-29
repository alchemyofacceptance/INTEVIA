"""The Board votes on what it reads: a law's question is made from its one published version, a change of date is about one
entry of the record, and two members of one name can be told apart (direction 347, findings 63, 68 and 64)."""
import json
import re
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, election_rule, election_rules, models
from src.intevia.services import cq, cq_reads, discussion, first_laws
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_election_rule_form as rule_form
from tests import test_election_rules_together as together
from tests import test_law_acts as law
from tests.test_any_trustee_marks_it_prepared import by
from tests.test_the_clerk_opens_the_board import Clerk, seat, text
from tests.test_the_coordinator_asks_the_board import Asking, ENDS, NOTHING, POLICY, RULE, RULE_WORDS, ask, category, opened, place, written
from tests.test_uc1_office_page import signed_in

RESERVES = dict(law_class="POLICY", content="Reserves\n\nWe keep three months of spending.", family="MANAGEMENT",
                heading="Adopt: Reserves", markdown=POLICY)
ELECTION = dict(law_class="BYLAW", content=RULE, heading="Adopt: Election of the Chair", markdown=RULE_WORDS)
APART = r"joined (first|second) of two on \d{1,2} [A-Z][a-z]+ \d{4}"


def two_of_one_name(clerk, name="Sam Reed"):
    """Two new members whose names read the same."""
    def named(execute, sql, params, many, context):
        if sql.startswith(("INSERT INTO core_identity ", "INSERT INTO core_identityresolution ")):
            params = tuple(name if isinstance(value, str) and value.startswith("U21g ") else value for value in params)
        return execute(sql, params, many, context)
    with connection.execute_wrapper(named):
        return [law.add_member(clerk.lo) for _ in range(2)]


def carried(clerk, thread):
    """The three trustees prepare it, are clear and vote for it. Returns the result."""
    clerk.thread = thread
    theirs = by(clerk, clerk.trustees[0])
    cq.mark_prepared(**theirs, request_uuid=uuid4())
    version = cq.phase(**theirs)["version"]
    for person in clerk.trustees:
        cq.confirm_clarity(**by(clerk, person), request_uuid=uuid4(), version_uuid=version)
    return ballots.settle(theirs, cq_reads.vote_status(**theirs)["ballot"], clerk.trustees)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheBoardVotesOnWhatItReadsTests(TransactionTestCase):
    def send(self, clerk, **law_):
        return first_laws.send(**clerk.scope(), category_uuid=category(clerk), key=uuid4(), **law_)

    def refused(self, clerk, act):
        before = written(clerk)
        with self.assertRaises(NOTHING):
            with transaction.atomic():
                act()
        self.assertEqual(written(clerk), before)

    def test_the_database_refuses_a_law_question_that_says_something_else(self):
        """Finding 63. Another Policy's name, another family, or seven days where the rule says fourteen: nothing is written."""
        clerk = opened()
        fourteen = json.loads(RULE)
        fourteen["elections"]["9.1"]["nomination_days"] = 14
        with patch.object(first_laws, "says_it", create=True, return_value=None):  # The service's own check is out of the way.
            for wrong in (RESERVES | {"heading": "Adopt: Travel expenses"}, RESERVES | {"family": "CORE"},
                          ELECTION | {"content": json.dumps(fourteen)}, ELECTION | {"markdown": "The members elect the Chair."}):
                self.refused(clerk, lambda: self.send(clerk, **wrong))
            for right in (RESERVES, ELECTION, ELECTION | {"content": json.dumps(fourteen), "markdown": RULE_WORDS.replace("7 days", "14 days")}):
                self.assertTrue(board_seats.asked_without_a_seat(self.send(clerk, **right)))

    def test_a_coordinator_with_a_seat_is_refused_it_too(self):
        """Finding 63. The same command from a Coordinator who sits on the Board: the words are held to the version for them as well."""
        clerk = Clerk()
        seat(clerk.lo, clerk.client, clerk.person)
        clerk.press()
        clerk.org = clerk.lo.organism_id
        with self.assertRaises(discussion.DiscussionRefused):
            self.send(clerk, **(RESERVES | {"heading": "Adopt: Travel expenses"}))
        self.assertEqual(first_laws.proposed(clerk.org), [])
        self.assertIsNone(board_seats.asked_without_a_seat(self.send(clerk, **RESERVES)))

    def test_the_page_and_the_database_say_a_rule_in_the_same_words(self):
        """Finding 63. Every kind of answer the page takes: the words it shows are the ones the database makes from the law."""
        clerk = opened()
        unknown = {"nomination": "Read the office record."}
        treasurer = rule_form.TREASURER | unknown
        own = {"different": "on", "different_clause": "12.4"}
        made = [(election_rule.bylaw(data, treasurer), election_rule.words(data, treasurer)) for data in (rule_form.cleaned(**answers) for answers in (
            {}, {"term_length": "18", "term_unit": "months", "notice_days": "1", "nomination_days": "1", "second": "yes"},
            {"term_length": "", "notice_days": "", "vacancy": "BOARD_CQ", "nomination_days": "30"},
            own | {"win": "2/3", "base": "PARTICIPANTS", "abstention": "no", "quorum": "ABSOLUTE", "quorum_value": "5"},
            own | {"win": "3/5", "base": "ELIGIBLE", "quorum": "PERCENT", "quorum_value": "60", "term_length": "1"}))]
        several = together.filled([office | unknown for office in (together.CHAIR, together.SECRETARY, together.TREASURER)],
                                  ["CHAIR", "SECRETARY", "TREASURER"])
        self.assertTrue(several.is_valid(), several.errors.as_text())
        made.append((election_rules.bylaw(several.cleaned_data), election_rules.words(several.cleaned_data)))
        for wording, lines in made:
            key = uuid4()
            first_laws.draft(credential=clerk.person.credential, organism_uuid=clerk.org, key=key, law_class="BYLAW",
                             content=json.dumps(wording, ensure_ascii=False, sort_keys=True))
            said = first_laws.question(clerk.org, first_laws.reference("BYLAW", key))
            self.assertEqual((said["title"], said["words"].split("\n\n")), ("Adopt: " + wording["title"], lines))

    def test_the_check_of_a_clause_stands_before_the_terms_and_agrees_with_them(self):
        """Finding 63. The page's own check is kept. "This proposal says" another term than the law does is refused."""
        clerk = opened()
        three = json.loads(RULE)
        three["elections"]["9.1"]["term"] = {"months": 36}
        words = RULE_WORDS.replace("Your constitution sets no end to the term.", "A term lasts 3 years, from the day the result is declared.")
        check = "Your clause 9.1 says one year. You have put {}."
        send = lambda said: self.send(clerk, **(ELECTION | {"content": json.dumps(three), "markdown": election_rule.topic_words(
            words.split("\n\n"), [check.format(said)])}))
        with patch.object(first_laws, "says_it", create=True, return_value=None):
            self.refused(clerk, lambda: send("two years"))
            self.refused(clerk, lambda: send("three years. Nominations stay open 2 days"))
            self.assertTrue(send("three years"))

    def test_a_law_whose_words_no_longer_say_it_does_not_come_into_force(self):
        """Finding 63. The Policy's family is changed while the Board votes. The vote carries and puts nothing in force, and says why."""
        clerk = opened()
        changed, kept = self.send(clerk, **RESERVES), self.send(clerk, **(RESERVES | {"content": "Travel\n\nBy train.", "heading": "Adopt: Travel"}))
        models.LawParticulars.objects.filter(resource__versions__content__startswith="Reserves").update(family="CORE")
        result = carried(clerk, changed)
        self.assertEqual((result["count"]["kind"], result["disposition"]), ("QUALIFIED", "NO_EFFECT"))
        page = text(signed_in(clerk.trustees[0]).get(reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, changed])))
        self.assertIn("The vote carried. " + first_laws.WORDS_MOVED, page)
        self.assertEqual(carried(clerk, kept)["disposition"], "APPLIED")
        row, = first_laws.proposed(clerk.org)
        self.assertEqual((row["title"], row["at_vote"], row["label"][:15]), ("Reserves", False, "Not adopted on "))

    def test_a_change_of_date_holds_the_entry_it_changes(self):
        """Finding 68. A draft from before a renewal states the wrong date and is refused. The page's question holds the newest entry."""
        clerk = opened()
        member = place(clerk, clerk.trustees[0])
        draft = Asking(clerk, member, act="change")
        first = board_seats.renew_term(clerk.person, clerk.lo, draft.board, member, draft.seat, date(2030, 1, 5), False,
                                       members_chose_on=database_now().date())
        for more in ({}, {"changes_term": first}):
            self.refused(clerk, lambda: draft.topic().subject(act="renew", **more).forward())
        subject = models.BoardVoteSubject.objects.get(thread_uuid=ask(clerk, "change", member, term_ends_on=ENDS))
        self.assertEqual(subject.changes_term, first)
        self.assertIn("On the record it ends on 5 January 2030. It will end on 5 January 2031.", subject.words)

    def test_a_change_of_date_gives_way_to_a_newer_entry(self):
        """Finding 68. The entry it was about is no longer the newest, whatever the clock says, so the vote changes nothing."""
        clerk = opened()
        member = place(clerk, clerk.trustees[0])
        board = board_seats._board(clerk.lo)
        seat = next(seat for seat, holder in board["held"] if holder == member)
        day = database_now().date()
        board_seats.renew_term(clerk.person, clerk.lo, board, member, seat, date(2030, 1, 5), False, members_chose_on=day)
        thread = ask(clerk, "change", member, term_ends_on=ENDS)
        started = models.BoardVoteSubject.objects.get(thread_uuid=thread).started_at
        newer = board_seats.renew_term(clerk.person, clerk.lo, board, member, seat, date(2032, 1, 5), False, members_chose_on=day)
        models.BoardSeatTerm.objects.filter(pk=newer.pk).update(recorded_at=started)  # Two entries of one moment.
        carried(clerk, thread)
        self.assertIsNone(board_seats.ready(clerk.lo, board_seats._board(clerk.lo), clerk.person, "change", member))
        self.assertIn(board_seats.OVERTAKEN, " ".join(board_seats.outcome(clerk.org, thread)))

    def test_two_members_of_one_name_are_told_apart_from_the_list_to_the_seat(self):
        """Finding 64. In the list, the question, the ballot, the result and the offer. A member with a name of their own reads as before."""
        clerk = opened()
        _, chosen = two_of_one_name(clerk)
        alone, member = place(clerk, law.add_member(clerk.lo)), place(clerk, chosen)
        page = clerk.client.get(clerk.page).content.decode()
        listed = dict(re.findall(r'<option value="(\d+)">([^<]+)</option>', page))
        self.assertRegex(listed[str(member)], rf"^Sam Reed \({APART}\)$")
        self.assertEqual(len(set(listed.values())), len(listed))
        self.assertNotIn("joined", listed[str(alone)])
        said = listed[str(member)][len("Sam Reed ("):-1]
        self.assertRegex(said, "^joined second of two on ")
        clerk.client.post(reverse("board_seat_offer_make", args=[clerk.org]), {"member": member, "no_term": "yes", "start_vote": "yes"})
        subject = models.BoardVoteSubject.objects.get(living_organism=clerk.lo)
        self.assertEqual(subject.membership_id, member)
        self.assertTrue(subject.words.endswith(f" This is the Sam Reed who {said}."))
        topic = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, subject.thread_uuid])
        trustee = signed_in(clerk.trustees[0])
        for reader in (trustee, clerk.client):
            shown = text(reader.get(topic))
            self.assertIn(f"Appoint a trustee: Sam Reed ({said})", shown)
            self.assertIn(f"This is the Sam Reed who {said}.", shown)
        result = carried(clerk, subject.thread_uuid)
        self.assertIn(f"choosing Sam Reed ({said}) as a trustee", " ".join(board_seats.outcome(clerk.org, subject.thread_uuid)))
        shown = clerk.client.get(clerk.page).content.decode()
        self.assertIn(f"Offer the seat to Sam Reed ({said})", shown)
        clerk.client.post(reverse("board_seat_offer_make", args=[clerk.org]), {"member": member, "decision": result["post_uuid"]})
        self.assertIn(f"<strong>Sam Reed ({said})</strong>", clerk.client.get(clerk.page).content.decode())

    def test_the_database_refuses_a_question_that_does_not_say_which(self):
        """Finding 64. The name alone, or what tells the other one apart, is refused. A long name keeps what tells them apart."""
        clerk = opened()
        long = "Bartholomew Featherstonehaugh-Cholmondeley of Upper Slaughter"
        first, second = (place(clerk, person) for person in two_of_one_name(clerk, long))
        asking = Asking(clerk, second)
        self.refused(clerk, lambda: asking.topic().subject().forward())
        apart = board_seats._apart(clerk.lo, [first, second])
        of = lambda member: board_seats.subject_words("fill", long, asking.board["seats"].index(asking.seat) + 1,
                                                      len(asking.board["seats"]), None, ENDS, apart=apart[member])
        asking.words = of(first)
        self.refused(clerk, lambda: asking.topic().subject().forward())
        asking.words = of(second)
        with transaction.atomic():
            asking.topic().subject().forward()
        self.assertTrue(asking.words[0].endswith(f" ({apart[second]})"))
        self.assertLessEqual(len(asking.words[0]), 90)

    def test_a_reader_who_chooses_nobody_is_told_no_more_than_the_names(self):
        """Finding 64. Two trustees of one name: the Coordinator, who asks about them, reads which is which. A member reads the names."""
        clerk = opened()
        for person in clerk.trustees[:2]:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE public.core_identityresolution SET display_name='Sam Reed' WHERE identity_id=%s", [person.pk])
        member = signed_in(law.add_member(clerk.lo))
        self.assertRegex(text(clerk.client.get(clerk.page)), rf"Sam Reed \({APART}\)")
        page = member.get(clerk.page)
        # "People in this Circle" is a list of people, and says which is which to every member, as the People page does.
        page.content = re.sub(r'<section[^>]*"people-heading".*?</section>', "", page.content.decode(), count=1, flags=re.S)
        shown = text(page)
        self.assertNotRegex(shown, APART)
