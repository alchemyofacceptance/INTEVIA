"""Exercise monthly Circle shares through governed places, signed-in reads and real decision records."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings

from core import models
from intevia.test_postgresql_backend import clock
from src.intevia.services import (
    _circle_activity,
    circle_commands,
    cq,
    cq_reads,
    discussion,
    discussion_posts,
)
from src.intevia.services import member_navigation as navigation
from tests import committee_support, cq_settings_support, test_cq_decisions
from tests.s015_0021_support import database_now
from tests.test_circle_people import rename, url
from tests.test_discussion_office_links import discussion_category
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import assert_private, signed_in
from tests.test_uc1_record_names import form_generic


def next_month(stamp):
    return (stamp.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=32)).replace(day=1)


@contextmanager
def closing_at(boundary):
    # Follow the existing Clarity calendar fixture. Change only the deadline calculator
    # during the last response. Actual answers, records, clocks and settlement stay real.
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SELECT pg_get_functiondef('public.cq_deadline(timestamptz,integer)'::regprocedure)")
        original = cur.fetchone()[0]
        cur.execute("""CREATE OR REPLACE FUNCTION public.cq_deadline(p_start timestamptz,p_days integer)
                    RETURNS timestamptz LANGUAGE sql IMMUTABLE STRICT AS $$
                    SELECT TIMESTAMPTZ '""" + boundary.astimezone(UTC).isoformat() + "' $$", params=None)
        try:
            with transaction.atomic():
                yield
        finally:
            cur.execute(original, params=None)


@override_settings(ALLOWED_HOSTS=["testserver"])
class CircleActivityTests(TransactionTestCase):
    def start(self):
        self.lo, self.founder = ordinary_birth(offering_choice="FREE")
        self.scope = {"credential": self.founder.credential, "organism_uuid": self.lo.organism_id}
        self.circle = form_generic(self.lo, self.founder, "River group", short_label="River")
        self.path = url(self.lo, self.circle)

    def voters(self):
        self.start()
        self.case = test_cq_decisions.CQDecisionTests()
        self.case.configure(self.scope, {"enabled": True})
        self.local = self.scope | {"circle_uuid": self.circle.circle_uuid}
        self.people = [self.founder, add_member(self.lo), add_member(self.lo)]
        for person in self.people[1:]:
            committee_support.join(self.scope, self.circle, person)
        self.reader = self.people[1]
        self.midnight = next_month(database_now())

    def vote(self, deadline=None):
        if deadline is None:
            journey, self.category = self.case.confirmed(self.local, self.people)
            ballot = cq_reads.vote_status(**journey)["ballot"]
        else:
            journey, _ = self.case.confirmed(self.local, self.people[:-1])
            with closing_at(deadline):
                ballot = cq_settings_support.confirm_last(journey, self.people[-1])
            self.assertEqual(cq_reads.vote_status(**journey)["deadline"], deadline,
                             "The real ballot must carry the requested deadline.")
        return journey, ballot

    def activity(self, person, circle=None):
        response = signed_in(person).get(url(self.lo, circle or self.circle))
        self.assertEqual(response.status_code, 200, "An admitted reader must reach the selected Circle.")
        assert_private(self, response)
        tree = Markup(response.content.decode())
        blocks = tree.select("section", **{"aria-labelledby": "circle-activity-heading"})
        self.assertEqual(len(blocks), 1, "Show one activity section on the Circle page.")
        block = blocks[0]
        self.assertFalse(tree.select("a", within=block), "Activity must not provide a route to individual answers.")
        return block["text"]

    def projection(self, person):
        return navigation.member_navigation(
            credential=person.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.circle.circle_uuid,
            include_activity=True,
        )["activity"]

    def test_distinct_members(self):
        """M01: two closed Circle votes count each answering member once and disclose only a monthly share."""
        clock.advance_to(next_month(database_now()) + timedelta(days=1))
        self.voters()
        participants = self.people.copy()
        for index, person in enumerate(participants):
            rename(person, f"River participant {index}")
        for attempt in range(2):
            if attempt:
                leaving = self.people.pop()
                place = models.CircleParticipation.objects.get(circle=self.circle, membership__identity=leaving)
                circle_commands.leave(
                    credential=leaving.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.circle.circle_uuid,
                    participation_uuid=place.participation_uuid, request_uuid=uuid4(), confirmed=True,
                )
                replacement = add_member(self.lo)
                rename(replacement, "River participant 3")
                committee_support.join(self.scope, self.circle, replacement)
                self.people.append(replacement)
                participants.append(replacement)
            journey, ballot = self.vote()
            choices = ("QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED" if attempt else "QUALIFIED")
            for person, choice in zip(self.people, choices, strict=True):
                self.case.cast(journey, ballot, person, choice)
            self.assertEqual(cq_reads.vote_status(**journey)["phase"], "RESULT",
                             "Both ballots must close on their own real answers.")
        text = self.activity(self.reader)
        self.assertEqual(text, self.activity(self.founder), "Readers with the same open Topics must see the same share.")
        self.assertIn("4 of 4 members", text, "Count the union of both votes, including the former member.")
        self.assertNotIn("River participant", text, "The activity section must not reproduce names from People.")
        for person in participants:
            self.assertNotIn(str(person.identity_id), text, "An answer identity must never reach the activity section.")
        shared = self.projection(self.reader)
        self.assertEqual(set(shared), {"years"}, "The activity projection must contain no voter roster.")
        for year in shared["years"]:
            self.assertEqual(set(year), {"year", "months"}, "A year may expose only its label and months.")
            for row in year["months"]:
                self.assertEqual(set(row), {"month", "size", "answered", "has_votes", "unavailable", "has_events", "coming"},
                                 "Expose counts and availability only for each month.")
        sibling = form_generic(self.lo, self.founder, "Other group", short_label="Other")
        other = self.activity(self.reader, sibling)
        self.assertIn("No Circle votes closed this month.", other, "The sibling must not inherit these results.")
        self.assertNotIn("0 of", other, "A month without a vote has no turnout.")

    def deadline_share(self, before):
        # Put the real opening well inside one month. Settle in the following month.
        clock.advance_to(next_month(database_now()) + timedelta(days=1))
        self.voters()
        close = self.midnight - timedelta(microseconds=before)
        journey, ballot = self.vote(close)
        self.case.cast(journey, ballot, self.people[0])
        self.case.cast(journey, ballot, self.people[1], "NOT_QUALIFIED")
        self.assertFalse(self.projection(self.reader)["years"][0]["months"][0]["has_votes"],
                         "A live ballot must not count as a closed vote.")
        clock.advance_to(self.midnight + timedelta(hours=2))
        due = self.activity(self.reader)
        self.assertIn("A vote result is still due.", due, "Do not present an unsettled share as zero.")
        self.assertEqual(cq_reads.vote_status(**journey)["phase"], "AWAITING_SETTLEMENT",
                         "Reading activity must never settle a vote.")
        cq.catch_up(credential=self.founder.credential)
        status = cq_reads.vote_status(**journey, ballot_uuid=ballot)
        self.assertEqual(status["phase"], "RESULT", "The actual ballot must have a recorded result.")
        facts = self.case.facts(status["result_uuid"])["facts"]
        self.assertEqual(datetime.fromisoformat(facts["closed_at"]), close, "Use the exact recorded closing instant.")
        self.assertEqual(facts["count"]["participated"], 2, "Exactly two members answered before the deadline.")
        text = self.activity(self.reader)
        self.assertIn("2 of 3 members", text, "An unanswered place belongs only in the size.")
        self.assertEqual(text.count("No Circle votes closed this month."), 1,
                         "Only the month without a close gets the empty line.")
        self.assertNotIn("0 of", text, "The empty month must not imply nobody answered.")
        rows = [m for year in self.projection(self.reader)["years"] for m in year["months"]]
        earlier = (self.midnight - timedelta(days=1)).date().replace(day=1)
        self.assertEqual([m["month"] for m in rows], [self.midnight.date(), earlier],
                         "Use the two UTC months in descending order.")
        return [m["answered"] for m in rows]

    def test_midnight(self):
        """M02: a vote closing exactly at UTC midnight on the first belongs only to the new month."""
        self.assertEqual(self.deadline_share(0), [2, 0], "Midnight belongs to the start of the new month.")

    test_midnight.ISOLATION_FULL_CAPTURE = True

    def test_before_midnight(self):
        """M03: a close just before midnight stays in its earlier month despite a later settlement."""
        self.assertEqual(self.deadline_share(1), [0, 2], "The catch-up time must not move the answers.")

    test_before_midnight.ISOLATION_FULL_CAPTURE = True

    def test_places_over_time(self):
        """M04: monthly size counts overlapping places once and leaves earlier months intact after departure."""
        clock.advance_to(next_month(database_now()) + timedelta(days=1))
        self.start()
        member = add_member(self.lo)
        place = committee_support.join(self.scope, self.circle, member)
        boundary = next_month(database_now())
        clock.advance_to(boundary + timedelta(hours=2))
        circle_commands.leave(
            credential=member.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.circle.circle_uuid,
            participation_uuid=place.participation_uuid, request_uuid=uuid4(), confirmed=True,
        )
        newcomer = add_member(self.lo)
        committee_support.join(self.scope, self.circle, newcomer)
        clock.advance_to(next_month(boundary) + timedelta(hours=2))
        rows = [m for year in self.projection(member)["years"] for m in year["months"]]
        self.assertEqual([m["size"] for m in rows], [2, 3, 2],
                         "Keep the earlier member, count both during the change and exclude the ended place later.")
        text = self.activity(member)
        self.assertEqual(text.count("No Circle votes closed this month."), 3,
                         "Each month without a vote needs its own line.")
        self.assertNotIn("No Circle votes have closed yet.", text, "Do not repeat the empty-history message.")

    def test_probation(self):
        """M05: a Welcome introduction never grants a probationary reader the monthly aggregate."""
        self.start()
        person = add_member(self.lo)
        fixture_membership_state(self.lo, self.founder, person, "PROBATIONARY")
        discussion_category(self.lo, self.founder, self.circle.circle_uuid)
        discussion.set_probation_access(**self.scope, enabled=True, request_uuid=uuid4())
        discussion.open_circle_welcome(**self.scope, circle_uuid=self.circle.circle_uuid, request_uuid=uuid4())
        with patch.object(_circle_activity, "read", wraps=_circle_activity.read) as read:
            page = signed_in(person).get(self.path)
            self.assertContains(page, "Care for the local river", msg_prefix="Keep the existing Welcome introduction.")
            self.assertNotContains(page, "Circle activity", msg_prefix="The Welcome page grants no activity figures.")
            self.assertFalse(read.called, "Do not read monthly records for a probationary viewer.")

    def test_scope(self):
        """M06: the aggregate is fetched only for an opted-in, admitted Circle and its actual parent."""
        self.start()
        other, outsider = ordinary_birth()
        client = signed_in(outsider)
        with patch.object(_circle_activity, "read", wraps=_circle_activity.read) as read:
            for parent in (self.lo, other):
                denial = client.get(url(parent, self.circle))
                self.assertNotContains(denial, "Circle activity", status_code=404,
                                       msg_prefix="Do not reveal another organisation’s activity.")
            home = navigation.member_navigation(**self.scope, include_activity=True)
            ordinary = navigation.member_navigation(**self.scope, circle_uuid=self.circle.circle_uuid)
            self.assertNotIn("activity", home, "A directory has no activity projection.")
            self.assertNotIn("activity", ordinary, "Other readers must explicitly request the projection.")
            self.assertFalse(read.called, "No monthly query may start on an unadmitted or unselected read.")

    def test_read_failure(self):
        """M07: loss of monthly evidence gives a safe refusal and never a false zero or an empty history."""
        self.start()
        with patch.object(_circle_activity, "read", side_effect=DatabaseError("fixture database detail")):
            text = self.activity(self.founder)
        self.assertIn("The records are unavailable.", text, "Say when activity records could not be read.")
        for fragment in ("No Circle votes", "0 of", "fixture database detail"):
            self.assertNotIn(fragment, text, "Do not invent an empty month or disclose a driver message.")

    def test_board_readers(self):
        """M08: read-only Board visitors keep monthly activity without acquiring the People list."""
        self.lo, self.founder = ordinary_birth(board_seats=1)
        self.circle = models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE")
        for state in ("RESTRICTED", "SUSPENDED"):
            reader = add_member(self.lo)
            fixture_membership_state(self.lo, self.founder, reader, state)
            response = signed_in(reader).get(url(self.lo, self.circle))
            self.assertContains(response, "Circle activity", msg_prefix="Keep the Board’s activity section.")
            self.assertNotContains(response, "people-heading", msg_prefix="Do not include the Board’s People list.")
            self.assertContains(response, "No Circle votes closed this month.",
                                msg_prefix="The Board has no closed vote.")
            self.assertIn("· 1 member", self.activity(reader), "A reader does not add a Board seat.")

    def test_topic_visibility(self):
        """M09: a closed vote leaves no activity clue for a reader who cannot open its Topic."""
        clock.advance_to(next_month(database_now()) + timedelta(days=1))
        self.voters()
        outsider = add_member(self.lo)
        empty, before = self.activity(self.reader), self.activity(outsider)
        journey, ballot = self.vote()
        for person in self.people:
            self.case.cast(journey, ballot, person)
        self.assertIn("3 of 3 members", self.activity(self.reader), "Establish the reader’s visible result first.")
        self.assertEqual(self.activity(outsider), before, "Organisation membership alone cannot disclose the vote.")
        opening = discussion_posts.read_thread(**journey)["posts"][0]
        discussion_posts.set_post_hidden(**journey, category_uuid=self.category, post_uuid=opening["post_uuid"],
                                         hidden=True, as_coordinator=True, request_uuid=uuid4())
        rows = discussion_posts.category_topics(
            **(self.local | {"credential": self.reader.credential}), category_uuid=self.category,
        )
        self.assertEqual([r["title"] for r in rows if r["thread_uuid"] == journey["thread_uuid"]], [None],
                         "Establish a Topic whose title is withheld by the ordinary discussion reader.")
        self.assertEqual(self.activity(self.reader), empty, "A hidden vote must be indistinguishable from no vote.")
        self.assertIn("3 of 3 members", self.activity(self.founder), "The Coordinator may still open that Topic.")

    def test_inconsistent_month(self):
        """M10: inconsistent vote evidence withholds only its own month and leaves the other share intact."""
        clock.advance_to(next_month(database_now()) + timedelta(days=1))
        self.voters()
        first, ballot = self.vote()
        for person in self.people:
            self.case.cast(first, ballot, person)
        clock.advance_to(self.midnight + timedelta(days=1))
        second, later = self.vote()
        for person in self.people:
            self.case.cast(second, later, person)
        self.assertEqual(self.activity(self.reader).count("3 of 3 members"), 2, "Start with two recorded shares.")
        # Fault only the first tally at the read boundary. Never alter an immutable vote.
        original = discussion._rows

        def inconsistent(sql, params=()):
            if sql == _circle_activity._MONTHS:
                sql = sql.replace("r.facts->'count'->>'participated' AS expected",
                                  "CASE WHEN o.act_uuid=%(fault)s THEN '2' "
                                  "ELSE r.facts->'count'->>'participated' END AS expected")
                params = {**params, "fault": ballot}
            return original(sql, params)

        with patch.object(discussion, "_rows", side_effect=inconsistent):
            text = self.activity(self.reader)
            months = [m for y in self.projection(self.reader)["years"] for m in y["months"]]
        self.assertEqual([(m["unavailable"], m["answered"]) for m in months], [(False, 3), (True, None)],
                         "Withhold the inconsistent earlier share and keep the later one.")
        self.assertEqual(text.count("3 of 3 members"), 1, "Keep the unaffected result on the page.")
        self.assertEqual(text.count("The vote records do not agree."), 1, "Explain only the affected month.")
        self.assertEqual(text.count("Answered yes to a Circle event"), 2, "Preserve both monthly sections.")
