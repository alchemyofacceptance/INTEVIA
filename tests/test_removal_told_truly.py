"""What a removal says and keeps, each true of this person alone (findings 94 to 107 and 117 to 121 of directions 369 and 382).

Most are tests from the original reviews, adapted to this folder. Each was reported to fail on the tree then reviewed.
"""
from datetime import timedelta
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_seats, models, removal, removal_decision, removal_pages, removal_press, support
from core.management.commands import setup_alpha_trustee as setup
from src.intevia.services import cq, person_names
from tests import test_board_chooses as chooses
from tests import test_education_date_offer as offers
from tests import test_election_office_nomination as nominations
from tests import test_removal_count as count
from tests import test_removal_decision as decisions
from tests import test_removal_press as press
from tests import test_root_organism as root
from tests import test_sr_office_guards as offices
from tests.test_uc1_office_page import signed_in

WITH_NOW = "Your request is with the Privacy Coordinator now."


def cut_name(person):
    """What a removal does to a name: its row goes, and every reader reads "Former member"."""
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])


def stays(person, **how):
    return removal_pages.stays(person, **{"boards": False, **how})


class TheRecordHoldsNoOtherLineTests(TransactionTestCase):
    by_hand = count.TheRecordTests.by_hand
    refused = count.TheRecordTests.refused

    def test_a_line_of_a_removal_that_never_happened_is_refused(self):
        """Finding 94. No request of that number was ever carried out, so no line says that it was."""
        self.refused("no matching completion", "carried-out", uuid4())

    def test_a_line_that_the_nightly_list_would_read_as_two_is_refused(self):
        """Finding 95. The list is read line by line, as Python splits lines, so one row is one line."""
        for name, split in (("new line", "\n"), ("U+0085", '"a\x85b",'), ("U+2028", '"a\u2028b",')):
            with self.subTest(name):
                said = '{"n":1,\n"v":4,"kind":"claim"}' if split == "\n" else '{"n":1,"w":' + split + '"v":4,"kind":"claim"}'
                self.refused("more than one physical line", "claim", None, said=said)


class WhatStaysTests(offers.AvailabilityFixture, TransactionTestCase):
    def test_somebody_who_only_offered_to_teach_is_not_told_that_they_taught(self):
        """Finding 100. They read of their offer, before a removal and after it, and of no Course that they taught."""
        volunteer = offers.reading_lists.ReadingListTests.colleague(self)
        release = offers.seal_release(**self.seal())
        offers.scheduling.offer_to_teach(scope=volunteer, course=self.plan.course, release=release.reference,
                                         csrf_checked=True, request=uuid4())
        person = models.Identity.objects.get(identity_id=volunteer.identity)
        for done, words in ((False, "Your offers to teach stay on record, without your name."),
                            (True, "Your offers to teach were kept on record, without your name.")):
            lines = stays(person, done=done)
            self.assertIn(words, lines)
            self.assertNotIn("Courses", " ".join(lines))

    def test_somebody_who_wrote_a_course_and_never_taught_it_reads_that_they_wrote_it(self):
        """Direction 369, point 4, and finding 117. They are named on it too, and nothing says that they taught."""
        offers.seal_release(**self.seal())
        writer = models.Course.objects.get().created_by
        self.assertFalse(models.DeliveryEducator.objects.exists())
        line, = [line for line in stays(writer) if "Courses" in line]
        self.assertTrue(line.startswith("Courses you were named to teach or wrote"), line)


class AnOfficeNotHeldTests(offices.SROfficeFixture, TransactionTestCase):
    def test_somebody_proposed_for_an_office_they_never_took_reads_of_their_answer(self):
        """Finding 98. They said yes and were never appointed. They held no office, and their answer stays."""
        with transaction.atomic(), connection.cursor() as cursor:
            self._nominate_member_for_treasurer(cursor, self.at, self.tag)
        lines = stays(models.OrganismMembership.objects.get(pk=self.member_id).identity)
        self.assertIn("If you were proposed for an office and did not take it, your answer stays on record.", lines)
        self.assertNotIn("offices you held", " ".join(lines).lower())


class TheNomineeTests(TransactionTestCase):
    def test_the_founders_nominee_reads_of_the_nomination(self):
        """Finding 98. A nominee need never hold an office."""
        organisation = root.RootOrganismTests.successful(self, root.support.command())
        nominee = models.RootGenesis.objects.get(organism_uuid=organisation.organism_id).nominee
        self.assertIn("Your nomination to succeed INTEVIA's founder stays on its founding record.", stays(nominee))
        self.assertIn("Your nomination to succeed INTEVIA's founder was kept on its founding record.", stays(nominee, done=True))


class TheBoardTests(TransactionTestCase):
    ready, leave = press.RemovalPressTests.ready, press.RemovalPressTests.leave
    privacy_is, removed = decisions.ANameLeavesAVoteTests.privacy_is, decisions.ANameLeavesAVoteTests.removed

    def test_somebody_who_changed_a_voting_setting_is_not_told_that_they_voted(self):
        """Finding 99. They read of what they did, and of no vote that they gave."""
        organisation, founder = chooses.laws.ordinary_birth(board_seats=4)
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(organisation.organism_id)
        cq.change_settings(credential=founder.credential, organism_uuid=organisation.organism_id, predecessor=None,
                           changes={"enabled": True, "clarity_stage": False}, request_uuid=uuid4())
        lines = " ".join(stays(founder, boards=True))
        self.assertNotIn("Votes you gave", lines)
        self.assertIn("Other things you did about votes stay on record", lines)

    def test_a_short_name_leaves_a_boards_vote_and_every_other_word_stands(self):
        """Finding 96. "Bo" also stands in "Board". Only the name goes, in both places where INTEVIA wrote it."""
        self.organisation, founder, self.asker, member, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        self.privacy_is(founder)
        decisions.named(self.asker, "Bo")
        thread = board_seats.ask_board(founder.credential, founder, self.organisation, board_seats._board(self.organisation),
                                       "fill", member.pk, no_term=True)

        def read():
            with connection.cursor() as cursor:
                cursor.execute("SELECT s.words, " + person_names.seat_vote_words_sql("s.thread_uuid", "s.words")
                               + " FROM public.core_boardvotesubject s WHERE s.thread_uuid=%s", [thread])
                return cursor.fetchone()
        stored, shown = read()
        self.assertEqual(stored, shown)
        self.removed()
        self.assertEqual(read(), (stored, board_seats.subject_words("fill", "Former member", 4, 4, no_term=True)[1]))

    def test_a_name_that_two_members_had_leaves_every_page_of_the_vote_that_told_them_apart(self):
        """Finding 266. The Board votes on one of two members of one name, so its words end by saying which of them this is.
        Once that person is removed, the Topic, its result and the Board's page hold the name nowhere. The other member keeps it."""
        from tests import cq_settings_support as ballots
        name = "Quillon Marchbanks"
        self.organisation, founder, self.asker, member, _, _ = chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        self.privacy_is(founder)
        namesake = chooses.laws.add_member(self.organisation)
        for person in (self.asker, namesake):
            decisions.named(person, name)
        owner, board = self.organisation, board_seats._board(self.organisation)
        circle = board["circle"].circle_uuid
        people = [row.membership.identity for row in models.CircleParticipation.objects.filter(
            circle=board["circle"], seat_id__isnull=False).select_related("membership__identity").order_by("pk")]
        thread = board_seats.ask_board(founder.credential, founder, owner, board, "fill", member.pk, no_term=True)
        stored = models.BoardVoteSubject.objects.get(thread_uuid=thread).words
        self.assertIn(f"This is the {name} who joined ", stored)
        scope = dict(credential=founder.credential, organism_uuid=owner.organism_id, circle_uuid=circle, thread_uuid=thread)
        version, = [row["version_uuid"] for row in board_seats._rows(
            "SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s", [thread])]
        result = ballots.settle(scope, ballots.open_motion(scope, version, people), people)
        pages = [reverse("discussion_topic", args=[owner.organism_id, circle, thread]),
                 reverse("discussion_result", args=[owner.organism_id, circle, thread, result["post_uuid"]]),
                 reverse("circle_page", args=[owner.organism_id, circle])]
        for page in pages[:2]:
            self.assertContains(signed_in(founder).get(page), f"This is the {name} who joined ")
        self.removed()
        for page in pages[:2]:
            with self.subTest(page):
                read = signed_in(founder).get(page)
                self.assertNotContains(read, name)
                self.assertNotContains(read, "who joined ")
                self.assertContains(read, "Former member takes the seat only once they accept it.")
        self.assertEqual(models.BoardVoteSubject.objects.get(thread_uuid=thread).words, stored)
        # On the Board's page the name can stand once more, for the member who is still here.
        self.assertNotContains(signed_in(founder).get(pages[2]), f"Appoint a trustee: {name}")
        namesake.refresh_from_db()
        self.assertEqual(namesake.display_name, name)
        # The Topic also derives a fresh description beside the vote. It cannot give back the day.
        decisions.named(namesake, "Former member")
        self.assertNotIn("(joined ", " ".join(board_seats.outcome(owner.organism_id, thread)))

    def test_the_name_of_a_coordinator_who_asked_without_a_seat_leaves_the_vote(self):
        """Finding 266. "... asked without a seat on the Board" and "Asked by ..." read "Former member" once that person is removed."""
        from tests import test_the_coordinator_asks_the_board as asks
        name = "Quillon Marchbanks"
        clerk = asks.opened()
        decisions.named(clerk.person, name)
        thread = asks.ask(clerk, "fill", asks.newcomer(clerk), no_term=True)
        page = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, thread])
        reader = signed_in(clerk.trustees[0])
        self.assertContains(reader.get(page), f"{name} asked without a seat on the Board.")
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.core_cqact a WHERE a.thread_uuid=%s AND to_jsonb(a)::text LIKE %s", [thread, f"%{name}%"])
            self.assertEqual(cursor.fetchone()[0], 0, "No act of the vote holds the name itself.")
        cut_name(clerk.person)
        read = reader.get(page)
        self.assertNotContains(read, name)
        self.assertContains(read, "Former member asked without a seat on the Board.")
        self.assertContains(read, "Asked by Former member as Organisation Coordinator.")


class TheNameInAVoteTests(TransactionTestCase):
    def removed_reader(self, shown):
        sql = person_names.seat_vote_words_sql("v.thread_uuid", "v.words")
        for table, stand_in in (
                ("public.core_boardvotesubject about_", "(SELECT 1 AS thread_uuid, 1 AS membership_id, %s::text AS act, %s::text AS words) about_"),
                # No vote about a Chair's appointment here: its words are told apart by their own table.
                ("public.core_chairappointmentvote vote_", "(SELECT 1 AS thread_uuid, NULL::uuid AS version_uuid, "
                 "NULL::bigint AS assignment_id WHERE false) vote_"),
                ("public.core_organismmembership whose_", "(SELECT 1 AS id, 1 AS identity_id, 1 AS living_organism_id) whose_"),
                ("public.core_identityresolutionsevered gone_", "(SELECT 1 AS identity_id) gone_"),
                (person_names.seat_name_sql("whose_.identity_id", "whose_.id"), shown)):
            self.assertIn(table, sql)
            sql = sql.replace(table, stand_in)
        return sql

    def test_a_kept_trustee_name_does_not_keep_the_day_in_a_vote_or_a_quote(self):
        """AEU. A kept name survives, a copied identifying sentence goes, and withheld words stay withheld."""
        sql = self.removed_reader("'Alder North'")
        plain = board_seats.subject_words("renew", "Alder North", 2, 4, no_term=True)[1]
        stored = plain + " This is the Alder North who joined on 4 March 2026."
        extra = " Other wording about somebody who joined on 4 March 2026."
        for text, expected in ((stored, plain), (stored + extra, plain + extra), (plain, plain), (None, None)):
            with self.subTest(text=text), connection.cursor() as cursor:
                cursor.execute(f"SELECT {sql} FROM (SELECT 1 AS thread_uuid, %s::text AS words) v",
                               ["renew", stored, text])
                self.assertEqual(cursor.fetchone()[0], expected)

    def test_the_final_distinction_alone_is_omitted_where_the_name_contains_ordinary_words(self):
        """AEU. The final identifying sentence goes, including in a copied vote; the rest stands, with or without a kept name."""
        from datetime import date
        name = "Alder who joined North"
        how = dict(last_day=date(2027, 5, 12), term_ends_on=date(2027, 5, 12),
                   was="On the record it ends on 12 May 2026.")
        sql = self.removed_reader("v.shown")
        for shown in (name, "Former member"):
            for act in ("fill", "end", "renew", "change"):
                stored = board_seats.subject_words(act, name, 2, 4, **how, apart="joined on 4 March 2026")[1]
                plain = board_seats.subject_words(act, shown, 2, 4, **how)[1]
                extra = " Other wording stands."
                for text, expected in ((stored, plain), (stored + extra, plain + extra), (None, None)):
                    with self.subTest(act=act, kept=shown == name, text=text), connection.cursor() as cursor:
                        cursor.execute(
                            f"SELECT {sql} FROM (SELECT 1 AS thread_uuid, %s::text AS words, %s::text AS shown) v",
                            ["renew" if act == "change" else act, stored, text, shown])
                        self.assertEqual(cursor.fetchone()[0], expected)

    def test_the_same_vote_without_its_distinguishing_sentence_keeps_every_other_word(self):
        """AEU and finding 96. An opening version containing the vote without its last sentence changes only the name positions."""
        sql = self.removed_reader("'Former member'")
        for act in ("fill", "renew"):
            stored = board_seats.subject_words(act, "Bo", 2, 4, no_term=True, apart="joined on 4 March 2026")[1]
            earlier = board_seats.subject_words(act, "Bo", 2, 4, no_term=True)[1]
            expected = board_seats.subject_words(act, "Former member", 2, 4, no_term=True)[1]
            with self.subTest(act=act), connection.cursor() as cursor:
                cursor.execute(f"SELECT {sql} FROM (SELECT 1 AS thread_uuid, %s::text AS words) v",
                               [act, stored, earlier])
                self.assertEqual(cursor.fetchone()[0], expected)

    def test_the_name_alone_goes_from_the_words_of_a_vote_whatever_the_name_is(self):
        """Finding 96. Without a distinguishing sentence every word outside the name stands."""
        self.check_words((None,))

    def test_removal_omits_only_the_identifying_sentence_and_renders_the_name_as_before(self):
        """AEU. All four seat decisions keep every other word even for names that resemble the wording."""
        self.check_words(("joined on 4 March 2026", "joined first of two on 4 March 2026", "joined number 6 of 6 on 14 May 2026"))

    def check_words(self, endings):
        from datetime import date
        day = date(2027, 5, 12)
        how = dict(last_day=day, term_ends_on=day, was="On the record it ends on 12 May 2026.")
        sql = self.removed_reader("'Former member'")
        for name in ("Bo", "May", "a", "4", "Ann (Annie) Lee", "Ann [x", "J. R. Hart.", "100% Sam %s", "Zoë Núñez", "A\\1 B\\", "S*m+?",
                     "Ann O'Dea", "Ann Ann", "Ann takes the seat", "Ann takes the seat only once they accept it.",
                     "Ann as a trustee, in seat 3 of 4. The", (" as a trustee, in seat 1 of 2." * 3)[1:]):
            for act, apart in product(("fill", "end", "renew", "change"), endings):
                with self.subTest(name=name, act=act, apart=apart), connection.cursor() as cursor:
                    words = board_seats.subject_words(act, name, 2, 4, **how, apart=apart)[1]
                    cursor.execute(f"SELECT {sql} FROM (SELECT 1 AS thread_uuid, %s::text AS words) v",
                                   ["renew" if act == "change" else act, words, words])
                    self.assertEqual(cursor.fetchone()[0], board_seats.subject_words(act, "Former member", 2, 4, **how)[1])


@override_settings(ALLOWED_HOSTS=["testserver"])
class ThePagesTests(TransactionTestCase):
    setUp = press.RemovalPressTests.setUp
    ready, leave, granted = press.RemovalPressTests.ready, press.RemovalPressTests.leave, press.RemovalPressTests.granted
    read = decisions.DecisionPageTests.read

    def link(self):
        return removal_decision.path(self.request).partition("#")[2]

    def mine(self, **query):
        return signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]), query)

    def test_votes_are_not_said_to_be_nameless_where_the_boards_could_not_be_read(self):
        """Finding 101. Nobody knows then which Boards keep the name. The page says that it could not read it, and no more."""
        self.granted()
        real = removal.held_for_page
        with patch.object(removal, "kept_boards", side_effect=RuntimeError), patch.object(removal, "was_trustee", return_value=True), \
                patch.object(removal, "held_for_page", lambda person, request: real(person, request) | {"votes": 1}):
            told = removal_decision.decision(self.request, removal_decision.open_link(self.request))["stays"]
        self.assertNotIn("Votes you gave", " ".join(told))
        self.assertEqual(told.count(removal.STAYS_UNREAD[0]), 1)

    def test_the_general_close_does_not_end_a_request_to_remove_data(self):
        """Finding 102. It would leave the grant standing and let the person ask a second time."""
        self.granted()
        with self.assertRaisesMessage(support.Refused, "withdrawn or decided on its own page"):
            support.close(self.asker, self.request)
        self.assertEqual(support.ask_removal(self.asker, key=uuid4()).pk, self.request.pk)

    def test_a_refused_request_to_remove_data_is_not_opened_again(self):
        """Finding 102. The person asks again, and a new request is made."""
        self.ready()
        removal.decide(self.privacy, self.request, removal.REFUSED, [(removal.Ground.LEGAL_CLAIM, None, "")], kept="The letter.")
        with patch.object(support, "may_work", return_value=True), self.assertRaisesMessage(support.Refused, "cannot be opened again"):
            support.reopen(self.privacy, self.request, why="A reply")
        self.assertIsNone(support.open_removal(self.asker))

    def test_the_page_of_a_withdrawn_request_does_not_say_that_a_closed_account_works(self):
        """Finding 103. They took one back, asked again, and that removal was carried out."""
        self.granted()
        link, number = self.link(), self.request.number
        removal.withdraw(self.asker, self.request)
        self.assertContains(self.read(link), "You can sign in to INTEVIA as before.")
        self.request = support.ask_removal(self.asker, key=uuid4())
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertNotContains(self.read(link, number), "You can sign in to INTEVIA as before.")

    def test_a_grant_gives_a_date_as_an_aim_and_says_that_they_must_leave_first(self):
        """Finding 104. The press refuses while they are in an organisation. Once they have left, that line goes."""
        self.granted()
        for lines in (removal.for_the_person(self.request), removal_decision.decision(self.request, removal_decision.open_link(self.request))["stands"]):
            self.assertIn("You must leave every organisation first.", lines)
            self.assertTrue([line for line in lines if line.startswith("INTEVIA aims to remove your personal data by ")], lines)
        self.leave()
        self.assertNotIn("You must leave every organisation first.", removal.for_the_person(self.request))

    def test_the_form_says_what_ends_the_right_to_take_it_back(self):
        """Finding 104. A refusal ends it, and somebody who cannot leave alone is told whom to ask."""
        removal.withdraw(self.asker, self.request)
        page = signed_in(self.asker).get(reverse("support_removal"))
        self.assertContains(page, "You can take your request back while it is open, even after those seven days.")
        self.assertContains(page, "If you cannot leave one by yourself, ask one of its Organisation Coordinators for help.")
        self.assertNotContains(page, "You leave each one yourself")

    def test_an_old_address_does_not_say_that_a_granted_request_waits(self):
        """Finding 105. The address keeps "?waived=1" for as long as somebody keeps it."""
        self.granted()
        self.assertNotContains(self.mine(waived="1"), WITH_NOW)

    def test_nobody_is_said_to_have_the_request_while_the_office_is_empty(self):
        """Finding 105. They gave up their days, and that alone is said."""
        self.ready()
        with patch.object(support, "nobody_yet", return_value=True):
            page = self.mine(waived="1")
        self.assertNotContains(page, WITH_NOW)
        self.assertContains(page, "You have given up your days to think again.")

    def test_a_request_that_waits_for_an_empty_office_says_that_it_waits(self):
        """Finding 118. The words beside its number are those of the list of requests, and nobody is said to act at once."""
        with patch.object(support, "nobody_yet", return_value=True):
            thinking = self.mine()
            self.ready()
            waiting = self.mine()
        self.assertContains(thinking, "You can give those days up.")
        self.assertNotContains(thinking, "can then act on your request at once")
        self.assertContains(waiting, "Waiting for a Privacy Coordinator")
        self.assertNotContains(waiting, "With the Privacy Coordinator")

    def test_days_that_ran_out_are_not_said_to_be_given_up(self):
        """Finding 118. An address with "?waived=1" is no proof that they gave up anything."""
        with patch.object(support, "_now", return_value=self.request.created_at + timedelta(days=8)), \
                patch.object(support, "nobody_yet", return_value=False):
            page = self.mine(waived="1")
        self.assertContains(page, "Your request is with the INTEVIA Privacy Coordinator.")
        self.assertNotContains(page, "You have given up your days to think again.")

    def test_a_request_can_be_taken_back_while_it_is_open_and_no_page_says_longer(self):
        """Finding 119. INTEVIA can also close it with no decision, and then it cannot be taken back."""
        page = self.mine()
        for line in (*removal.TAKE_BACK, "You can take this request back yourself while it is open.", "You can still take the request back while it is open."):
            self.assertContains(page, line)
        self.assertNotContains(page, "until INTEVIA refuses it")
        removal.not_them(self.privacy, self.request)
        with self.assertRaises(support.Refused):
            removal.withdraw(self.asker, self.request)

    def test_organisations_that_could_not_be_read_are_not_said_to_be_there(self):
        """Finding 120. They have left every one. The page and the private page both say that INTEVIA could not check."""
        self.granted()
        self.leave()
        with patch.object(removal, "memberships", side_effect=RuntimeError):
            page = self.mine()
            private = removal_decision.decision(self.request, removal_decision.open_link(self.request))["stands"]
            for lines in (removal.for_the_person(self.request), private):
                self.assertNotIn(removal.MUST_LEAVE, lines)
                self.assertIn("INTEVIA could not check whether you still belong to an organisation.", lines)
        self.assertNotContains(page, "You can leave an organisation from its own page.")

    def test_a_closed_account_is_not_told_to_ask_again(self):
        """Finding 121. Its data has been removed, and nobody can sign in to it."""
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        with self.assertRaises(support.Refused) as refused:
            support.reopen(self.privacy, self.request, why="A reply")
        self.assertEqual(str(refused.exception), "A closed request to remove personal data cannot be opened again. Nothing was changed.")

    def test_the_path_of_a_request_taken_back_early_ends_there(self):
        """Finding 105. The seven days did not run out, and the day they took it back stands on both paths."""
        removal.withdraw(self.asker, self.request)
        for mine, said in ((True, "You withdrew the request"), (False, "They withdrew the request")):
            rows = [row["strong"] for row in removal.path(self.request, self.request.created_at + timedelta(days=9), for_person=mine)]
            self.assertIn(said, rows)
            self.assertFalse([row for row in rows if "could think again" in row], rows)

    def test_the_record_is_not_said_to_be_emailed_where_it_went_to_nobody(self):
        """Finding 106 / D630: the record has one copy instruction and no promise of an email."""
        checks = self.granted()
        self.leave()
        with patch.object(support, "privacy_coordinators", return_value=[]):
            self.assertFalse(removal_press.carry_out(self.privacy, self.request, **checks)["record_kept"])
        page = removal_pages.coordinator(count.TheRecordTests.asked(self, "?unsent=1&record=unsent"), self.request, "/here", "/up", [],
                                         lambda lines, at: lines)
        self.assertContains(page, "Copy this line and keep it outside INTEVIA.", count=1)
        self.assertNotContains(page, "INTEVIA tries once to email it")
        self.assertNotContains(page, "If the email")
        self.assertNotContains(page, "INTEVIA emails it")

    def test_a_request_asked_afterwards_is_not_called_an_earlier_one(self):
        """Finding 107."""
        support.ask(self.asker, key=uuid4(), kind="QUESTION", about="A question", words="A question.")
        for done, words in ((False, "Your other requests to Support stay, with"), (True, "Your other requests to Support were kept, with")):
            self.assertTrue([line for line in stays(self.asker, request=self.request, done=done) if line.startswith(words)])


class ANominationNeverAnsweredTests(TransactionTestCase):
    _sample, _signed_in = nominations.OfficeNominationTests._sample, nominations.OfficeNominationTests._signed_in

    def test_somebody_nominated_who_never_answered_reads_that_the_nomination_stays(self):
        """Direction 388. It is said where the name is gone from it, and not where the Board's own vote keeps the name."""
        org, board, office = self._sample()
        _, founder, asks = self._signed_in(setup.PEOPLE["founder"][0])
        _, nominee, _ = self._signed_in(setup.PEOPLE["trustee-two"][0])
        sent = {"key": str(uuid4()), "seen": "none", "last": "none", "person": str(nominee.identity_id)}
        self.assertEqual(asks.post(reverse("election_nominate", args=(org, office)), sent).status_code, 303)
        line = "If somebody nominated you for an office, that nomination stays on record, without your name."
        request = support.ask_removal(nominee, key=uuid4())
        self.assertNotIn(line, removal_pages.stays(nominee, boards=True, request=request), "Their Board keeps the name there.")
        models.RemovalGround.objects.create(request=request, ground=removal.Ground.NAME_OFF_DANGER, at=support._now(),
                                            living_organism=models.LivingOrganism.objects.get(organism_id=org))
        self.assertIn(line, removal_pages.stays(nominee, boards=False, request=request))
        self.assertNotIn(line, removal_pages.stays(founder, boards=False), "They nominated somebody, and nobody nominated them.")
