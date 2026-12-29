"""Direction 554: the database's joined-day words travel with the exact person reference."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core import election_nominate, election_pages as pages, service_pages, service_projects
from intevia.test_postgresql_backend import clock
from src.intevia.services import cq_reads, discussion, education_delivery_mode, election_pages, member_navigation
from src.intevia.services.clock import database_now
from tests import election_support as election
from tests import test_cq_clarity as clarity
from tests import test_law_acts as law
from tests.test_circle_people import rename
from tests.test_circle_vacancy_episode import form_with_members
from tests import test_election_pages as election_ui
from tests.test_election_pages import nominated, PRIYA, AMARA
from tests.test_f0_ui import Markup
from tests.test_uc2_ballot_reads import open_board_vote
from tests.test_uc2_closed_vote_ring import closed_board_vote


def measured(read):
    with CaptureQueriesContext(connection) as queries:
        value = read()
    return value, len(queries)


def joined_labels(lo, *people):
    rows = discussion._rows("""
        SELECT m.identity_id AS person,public.disc_member_apart(m.id) AS apart
        FROM public.core_organismmembership m WHERE m.living_organism_id=%s AND m.identity_id=ANY(%s)
        """, [lo.pk, [person.pk for person in people]])
    return {row["person"]: f"Sam Reed ({row['apart']})" for row in rows}


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class MembersOfOneNameTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def add_named_place(self, fixture, circle, name):
        member = fixture.fx._bystander()
        fixture.seat(circle, member)
        rename(member.identity, name)
        return member.identity

    def assert_pair(self, labels, first, second):
        self.assertNotEqual(labels[first.pk], labels[second.pk])
        for label in (labels[first.pk], labels[second.pk]):
            self.assertRegex(label, r"^Sam Reed \(joined (?:first of two |second of two )?on \d{1,2} [A-Z][a-z]+ \d{4}\)$")

    def test_circle_people(self):
        """The Circle's live people read distinguishes two matching members without adding queries."""
        fixture, circle = form_with_members()
        rename(fixture.actor, "Mira Vale")
        first = self.add_named_place(fixture, circle, "Sam Reed")
        read = lambda: member_navigation._circle_people(fixture.lo.organism_id, circle.pk, database_now())
        before, small = measured(read)
        self.assertEqual(before, {"coordinators": ["Mira Vale"], "members": ["Sam Reed"]})
        second = self.add_named_place(fixture, circle, "Sam Reed")
        after, large = measured(read)
        labels = joined_labels(fixture.lo, first, second)
        self.assert_pair(labels, first, second)
        self.assertEqual(after, {"coordinators": ["Mira Vale"], "members": sorted(labels.values())})
        self.assertEqual(large, small)

    def test_joined_on_different_days(self):
        """Members joining on separate UTC days receive the plain joined-on date rather than an ordinal."""
        fixture, circle = form_with_members()
        first = self.add_named_place(fixture, circle, "Sam Reed")
        clock.advance_to(database_now() + timedelta(days=1))
        second = self.add_named_place(fixture, circle, "Sam Reed")
        labels = dict(service_projects.people(circle))
        dates = discussion._rows("""
            SELECT m.identity_id AS person,to_char((min(t.effective_at) AT TIME ZONE 'UTC')::date,'FMDD FMMonth YYYY') AS day
              FROM public.core_organismmembership m JOIN public.core_organismmembershiptransition t ON t.membership_id=m.id
             WHERE m.living_organism_id=%s AND m.identity_id=ANY(%s) AND t.resulting_state='ACTIVE'
             GROUP BY m.identity_id
            """, [fixture.lo.pk, [first.pk, second.pk]])
        self.assertEqual(len({row["day"] for row in dates}), 2)
        for row in dates:
            self.assertEqual(labels[row["person"]], f"Sam Reed (joined on {row['day']})")

    def test_board_nomination_choices(self):
        """The Board's nomination list distinguishes equal names in its single query."""
        case = open_board_vote()
        first, second, unique = case.people
        rename(first, "Sam Reed")
        rename(second, "Sam Reed")
        rename(unique, "Mira Vale")
        rows, count = measured(lambda: election_nominate.trustees(case.board.circle_uuid))
        names = {row["person"]: row["name"] for row in rows}
        labels = joined_labels(case.owner, first, second)
        self.assert_pair(labels, first, second)
        self.assertEqual(names, {first.identity_id: labels[first.pk], second.identity_id: labels[second.pk],
                                 unique.identity_id: "Mira Vale"})
        self.assertEqual(count, 1)

    def test_election_nominations_and_ballot(self):
        """The election's ballot carries the joined-day label beside the exact candidate reference."""
        lo, founder, scope, circle, citation = election.owner()
        rename(founder, "Mira Vale")
        first = law.add_member(lo)
        rename(first, "Sam Reed")
        journey = election.call(self, scope, citation)
        election.nominate(journey, first)
        read = lambda: election_pages.nominations(**journey)
        before, small = measured(read)
        self.assertEqual([row["name"] for row in before["rows"]], ["Sam Reed"])
        second = law.add_member(lo)
        rename(second, "Sam Reed")
        election.nominate(journey, second)
        after, large = measured(read)
        labels = joined_labels(lo, first, second)
        self.assert_pair(labels, first, second)
        self.assertEqual({row["person"]: row["name"] for row in after["rows"]},
                         {first.identity_id: labels[first.pk], second.identity_id: labels[second.pk]})
        self.assertEqual({row["person"]: row["name"] for row in after["people"]},
                         {first.identity_id: labels[first.pk], second.identity_id: labels[second.pk],
                          founder.identity_id: "Mira Vale"})
        self.assertEqual(large, small)
        election.open_election(journey)
        real_ballot = election_pages.ballot(**journey)
        nominated_rows = election_pages.nominations(**journey)
        request = SimpleNamespace(user=founder.credential, session=SimpleNamespace(session_key="fixture"))
        panel = {"office": "Trustee"}
        with patch.object(election_pages, "ballot", return_value=real_ballot):
            pages._ballot_panel(request, lo.organism_id, circle.circle_uuid, journey["thread_uuid"], nominated_rows, panel)
        choices = {key: name for key, name in panel["voting"]["options"] if key != "ABSTAIN"}
        self.assertEqual(choices, {str(first.identity_id): labels[first.pk], str(second.identity_id): labels[second.pk]})

    def test_service_project_choices(self):
        """Project leaders and activity recipients are distinguished in one list read."""
        fixture, circle = form_with_members()
        rename(fixture.actor, "Mira Vale")
        first = self.add_named_place(fixture, circle, "Sam Reed")
        before, small = measured(lambda: service_projects.people(circle))
        self.assertEqual(dict(before), {fixture.actor.pk: "Mira Vale", first.pk: "Sam Reed"})
        second = self.add_named_place(fixture, circle, "Sam Reed")
        after, large = measured(lambda: service_projects.people(circle))
        labels = joined_labels(fixture.lo, first, second)
        self.assert_pair(labels, first, second)
        expected = labels | {fixture.actor.pk: "Mira Vale"}
        self.assertEqual(dict(after), expected)
        self.assertEqual(dict(service_pages._new_form(after).fields["leader"].choices),
                         {str(key): label for key, label in expected.items()})
        self.assertEqual(large, small)
        _, one = measured(lambda: service_projects.names([first.pk], organisation=fixture.lo.pk))
        actual, many = measured(lambda: service_projects.names(expected, organisation=fixture.lo.pk))
        self.assertEqual(actual, expected)
        self.assertEqual(many, one)

    def test_assigned_work(self):
        """A live project leader and both activity holders are identifiable by their own joined-day label."""
        fixture, circle = form_with_members()
        first = self.add_named_place(fixture, circle, "Sam Reed")
        second = self.add_named_place(fixture, circle, "Sam Reed")
        project = service_projects.start_plain(circle, fixture.actor, key=uuid4(), name="Move the minutes",
                                               description="File the minutes.", leader=first, due_at=None,
                                               activities=("One", "Two"))
        one, two = project.activities.order_by("position")
        service_projects.hand(one, first, first)
        service_projects.hand(two, second, first)
        labels = joined_labels(fixture.lo, first, second)
        self.assertEqual(service_projects.facts(project)["leader"], labels[first.pk])
        rows = service_pages._activity_rows(fixture.lo.organism_id, circle.circle_uuid, project)
        self.assertEqual([row["line"] for row in rows], [f"Held by {labels[first.pk]}", f"Held by {labels[second.pk]}"])

    def test_educator_choices(self):
        """Choosing an Educator distinguishes members and returns their unchanged identity and place."""
        fixture, circle = form_with_members()
        rename(fixture.actor, "Mira Vale")
        first = self.add_named_place(fixture, circle, "Sam Reed")
        at = database_now()
        before, small = measured(lambda: education_delivery_mode.candidates(fixture.lo, circle, at))
        self.assertEqual({pk: name for pk, _, name, _ in before},
                         {fixture.actor.pk: "Mira Vale", first.pk: "Sam Reed"})
        second = self.add_named_place(fixture, circle, "Sam Reed")
        at = database_now()
        after, large = measured(lambda: education_delivery_mode.candidates(fixture.lo, circle, at))
        labels = joined_labels(fixture.lo, first, second)
        self.assert_pair(labels, first, second)
        self.assertEqual({pk: name for pk, _, name, _ in after}, labels | {fixture.actor.pk: "Mira Vale"})
        for person in (first, second, fixture.actor):
            pk, place = education_delivery_mode.choice(fixture.lo, circle, education_delivery_mode.LED,
                                                        person.identity_id, at)
            self.assertEqual((pk, place), next((i, p) for i, key, _, p in after if key == person.identity_id))
        self.assertEqual(large, small)

    def test_named_open_vote(self):
        """A named open vote retains each person's reference while showing distinct names."""
        case = open_board_vote()
        first, second, unique = case.people
        rename(first, "Sam Reed")
        rename(second, "Sam Reed")
        rename(unique, "Mira Vale")
        with CaptureQueriesContext(connection) as queries:
            result = cq_reads.vote_status(**case.scope)
        self.assertEqual(sum("disc_member_apart" in query["sql"] for query in queries), 1)
        labels = joined_labels(case.owner, first, second)
        self.assert_pair(labels, first, second)
        self.assertEqual({str(row["identity"]): row["name"] for row in result["participation"]},
                         {str(first.identity_id): labels[first.pk], str(second.identity_id): labels[second.pk],
                          str(unique.identity_id): "Mira Vale"})

    def test_named_closed_vote(self):
        """A named result groups the distinct labels under the answers actually recorded in one query."""
        case = closed_board_vote()
        first, second, third, fourth = case.people
        for person, name in zip(case.people, ("Sam Reed", "Sam Reed", "Mira Vale", "Ada Birch")):
            rename(person, name)
        labels = joined_labels(case.owner, first, second)
        self.assert_pair(labels, first, second)
        record = cq_reads.result_post(**case.scope, result_uuid=case.status["result_uuid"], tally=True)
        self.assertEqual(record["tally"]["names"], {"QUALIFIED": sorted([labels[first.pk], "Mira Vale"], key=str.casefold),
                                                   "NOT_QUALIFIED": [labels[second.pk]], "ABSTAIN": [],
                                                   "NO_ANSWER": ["Ada Birch"]})
        board = discussion._rows("SELECT board_uuid FROM public.core_cqact WHERE act_uuid=%s",
                                 [case.status["result_uuid"]])[0]["board_uuid"]
        tally, count = measured(lambda: cq_reads._tally(board, case.scope["thread_uuid"], record))
        self.assertEqual(tally, record["tally"])
        self.assertEqual(count, 1)

    def test_another_organisations_same_name_does_not_count(self):
        """Matching names in separate organisations stay plain in both scoped name reads."""
        first_lo, first = law.ordinary_birth(offering_choice="FREE")
        second_lo, second = law.ordinary_birth(offering_choice="FREE")
        rename(first, "Sam Reed")
        rename(second, "Sam Reed")
        self.assertEqual(service_projects.names([first.pk], organisation=first_lo.pk), {first.pk: "Sam Reed"})
        self.assertEqual(service_projects.names([second.pk], organisation=second_lo.pk), {second.pk: "Sam Reed"})

    def test_removed_name_has_no_joining_day(self):
        """A removed person's name does not acquire a joining day even when a living member is called Former member."""
        case = open_board_vote()
        first, second, _ = case.people
        rename(second, "Former member")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [first.pk])
        result = cq_reads.vote_status(**case.scope)
        labels = {str(row["identity"]): row["name"] for row in result["participation"]}
        self.assertEqual(labels[str(first.identity_id)], "Former member")


class OneNamePresentationTests(SimpleTestCase):
    def test_ballot_labels_are_bound_to_the_original_values(self):
        """Two matching candidate names render on separate radio labels with their own UUID values."""
        first, second = "Sam Reed (joined first of two on 26 December 2026)", "Sam Reed (joined second of two on 26 December 2026)"
        rows = [nominated(PRIYA, first, stood=True), nominated(AMARA, second, stood=True)]
        ballot = {"phase": "VOTING", "ballot": uuid4(), "own_receipt": None, "may_vote": True,
                  "abstention": False, "eligible": 3, "participated": 0,
                  "slate": [{"person": PRIYA}, {"person": AMARA}]}
        panel = election_ui.BallotAndResultTests().panel(ballot, rows)
        html = Markup(render_to_string("core/components/election_nominations.html", {"election": panel}))
        radios = html.select("input", type="radio", name="choice")
        self.assertEqual([(node["attrs"]["value"], node["parents"][-1]["text"].strip()) for node in radios],
                         [(str(PRIYA), first), (str(AMARA), second)])
