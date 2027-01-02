"""Who acts for a Board that has no Chair (direction 310; ruling AAD1). Every person is made up."""
import json
import time
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import cq
from src.intevia.services import discussion as disc
from tests import cq_authority_support as boards
from tests import election_support as fx
from tests import test_elections
from tests.test_uc1_office_page import signed_in

SEAT = "Article 7"


@override_settings(ALLOWED_HOSTS=["testserver"])
class BoardWithoutAChairTests(TransactionTestCase):
    def topic(self, *args, **kwargs):
        return test_elections.ElectionTests.topic(self, *args, **kwargs)

    def begin(self, *, seated, leaves=True):
        """An open Board of the founder and three trustees, with no Chair. Its constitution lets only the Board's Coordinator
        nominate for a seat. The founder is the only Organisation Coordinator and, where said, leaves the Board."""
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}, SEAT: fx.seat(place="trustee-5", body="GOVERNANCE", nomination="B")}
        self.lo, self.founder, self.scope, self.board, self.citation = fx.owner(seats=6, elected=(), rules=rules, voting=False)
        self.chair_office = fx.define_office(self.lo, self.founder, "CHAIR", "GOVERNANCE", "Chair", self.citation, board_members=True)
        fx.enable_voting(self.scope)
        self.trustees = [boards.seat_trustee(self.lo, self.founder, self.board, number) for number in (1, 2, 3)]
        circles.activate(**self.scope, circle_uuid=self.board.circle_uuid, request_uuid=uuid4())
        if seated:
            boards.appoint_board_coordinator(self.lo, self.board, self.founder, self.trustees[0])
        if leaves:
            self.leave(self.founder)

    def leave(self, person):
        place = models.CircleParticipation.objects.get(circle=self.board, membership__identity=person)
        circles.leave(credential=person.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.board.circle_uuid,
                      participation_uuid=place.participation_uuid, request_uuid=uuid4(), confirmed=True)

    def acts_as(self):
        """What the database answers for the founder and each trustee."""
        found = []
        for person in (self.founder, *self.trustees):
            with transaction.atomic():
                office = disc._rows("SELECT public.disc_office(%s,%s,%s,public.intevia_clock_statement()) AS office",
                                    [self.lo.pk, self.board.pk, person.pk])[0]["office"]
            found.append((json.loads(office) if isinstance(office, str) else office or {}).get("as"))
        return found

    def on_board(self, person):
        return self.scope | {"circle_uuid": self.board.circle_uuid, "credential": person.credential}

    def suggestion(self, author):
        journey, _, opening = self.topic(self.on_board(author), title="Mend the gate", markdown="Mend the gate.")
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        return journey

    def page(self, person, name, *args):
        return signed_in(person).get(reverse(name, args=[self.lo.organism_id, *args]))

    def words(self, response):
        from html import unescape
        return " ".join(unescape(response.content.decode()).split())

    def refused(self, person, journey):
        """What a trustee reads who presses Mark as prepared and may not."""
        from types import SimpleNamespace

        from core import discussion_forms, discussion_pages
        from django.test import RequestFactory
        request = RequestFactory().post("/")
        request.user, request.intevia_identity = person.credential, person
        request.resolver_match = SimpleNamespace(url_name="discussion_prepare", route="", kwargs={
            "org": self.lo.organism_id, "circle": self.board.circle_uuid, "thread": journey["thread_uuid"]})
        with self.assertRaises(cq.CQRefused) as said_no:
            cq.mark_prepared(**(journey | {"credential": person.credential}), request_uuid=uuid4())
        self.assertEqual(said_no.exception.code, "CQ_PREPARE_SUGGESTION")
        return self.words(discussion_forms.refusal(request, "CQ_PREPARE_SUGGESTION", {
            "board_org": self.lo.organism_id, "board_circle": self.board.circle_uuid, **discussion_pages.discussion_words("GOVERNANCE")}))

    def test_a_trustee_who_holds_the_office_acts_where_no_organisation_coordinator_is_a_trustee(self):
        """1. The database, the Board's page, the Topic, the refusal and the press give one answer. The founder is on none of them."""
        self.begin(seated=True, leaves=False)
        seated, author, third = self.trustees
        self.assertEqual(self.acts_as(), ["ORGANISATION_COORDINATOR_STANDING_IN", None, None, None], "A trustee, as before.")
        self.leave(self.founder)
        self.assertEqual(self.acts_as(), [None, "BOARDS_COORDINATOR_NO_CHAIR", None, None])
        name, founder = seated.display_name, self.founder.display_name
        board = self.words(self.page(third, "circle_page", self.board.circle_uuid))
        self.assertIn(f"{name} holds the office of the Board's Coordinator, and acts for the Board until it has a Chair.", board)
        self.assertNotIn(f"{founder}, an Organisation Coordinator, stands in", board)
        journey = self.suggestion(author)
        topic = self.words(self.page(third, "discussion_topic", self.board.circle_uuid, journey["thread_uuid"]))
        self.assertIn(f"Its author or {name} can mark it prepared", topic)
        self.assertIn(f"Until the Board has a Chair, {name} does the Chair's part.", topic)
        self.assertIn(f"Only the author or {name} can mark this Suggestion as prepared.", self.refused(third, journey))
        cq.mark_prepared(**(journey | {"credential": seated.credential}), request_uuid=uuid4())
        with transaction.atomic():
            done = disc._rows("SELECT authority_source AS source FROM public.core_cqact WHERE thread_uuid=%s AND operation='PREPARED'",
                              [str(journey["thread_uuid"])])[0]["source"]
        done = json.loads(done) if isinstance(done, str) else done
        office = models.ContextualRoleAssignment.objects.get(circle=self.board, state="ACTIVE")
        self.assertEqual((done["as"], done["reference"]), ("BOARDS_COORDINATOR_NO_CHAIR", str(office.assignment_uuid)))

    def test_where_nobody_can_act_the_page_says_so_and_leads_to_the_election_of_a_chair(self):
        """2. No page names the founder as somebody who can help. The Board then elects a Chair, who acts."""
        self.begin(seated=False)
        stands, author, third = self.trustees
        self.assertEqual(self.acts_as(), [None] * 4)
        way = reverse("election_nominate", args=[self.lo.organism_id, self.chair_office.role_uuid])
        said = "Electing a Chair is the way on."
        board = self.words(self.page(third, "circle_page", self.board.circle_uuid))
        self.assertIn("Nobody can act for the Board now", board)
        self.assertIn(said, board)
        self.assertIn(f'href="{way}"', board)
        self.assertNotIn("stands in", board)
        journey = self.suggestion(author)
        topic = self.words(self.page(third, "discussion_topic", self.board.circle_uuid, journey["thread_uuid"]))
        self.assertIn("Its author can mark it prepared", topic)
        self.assertIn(said, topic)
        self.assertIn(f'href="{way}"', topic)
        self.assertNotIn("the Board Chair can mark", topic)
        refused = self.refused(third, journey)
        self.assertIn("Only the author can mark this Suggestion as prepared. The Board has no Chair.", refused)
        self.assertIn(f'href="{way}"', refused, "C1-2319: the refusal carries the way on.")
        offices = self.words(self.page(third, "board_offices"))
        self.assertIn("Nobody can act for the Board now", offices)
        self.assertIn(f'href="{way}">Nominate for Chair', offices)
        here = reverse("board_offices", args=[self.lo.organism_id])
        with patch("core.election_pages._way_to_a_chair", return_value={"url": here, "label": "Your Board's offices"}):
            alone = self.words(self.page(third, "board_offices"))
        self.assertIn("Nobody can act for the Board now", alone)
        self.assertNotIn(f'href="{here}">Your Board\'s offices', alone, "C1-2319: the page does not link to itself.")
        nominate = self.words(signed_in(stands).get(way))
        self.assertIn("You can put your own name forward.", nominate)
        self.assertIn(said, nominate)
        self.assertNotIn(f"Ask {self.founder.display_name}", nominate)
        self.elect_a_chair(stands)
        self.assertEqual(self.acts_as(), [None, "CHAIR", None, None])
        self.assertIn("its Chair.", self.words(self.page(third, "circle_page", self.board.circle_uuid)))

    def elect_a_chair(self, stands):
        election = fx.call(self, self.on_board(stands), self.citation, provision="Chair", place="CHAIR")
        own = fx.office_proposal(self.lo, self.founder, stands, self.chair_office, self_proposed=True)
        fx.nominate(election, stands, assignment=own.assignment_uuid)
        ballot = fx.end_preparation_by_rule(election)
        for person in self.trustees:
            fx.cast(election, ballot, person)

    def may_run_the_seats_election(self):
        """Who main lets open the election for the Board's own seat, and name somebody for it: the one question of both rules
        (elect_actor_basis and elect_nomination ask cmt_admin)."""
        from src.intevia.services import elections
        attachment = elections.attachment(organism_uuid=self.lo.organism_id, **self.citation, provision=SEAT, place="trustee-5")
        with transaction.atomic():
            return [disc._rows("""SELECT public.cmt_admin(%s,b.board_uuid,%s::jsonb,%s,public.intevia_clock_statement(),NULL,%s)
                                         IS NOT NULL AS so FROM public.core_discboard b WHERE b.circle_id=%s""",
                               [self.lo.pk, json.dumps(attachment, default=str), person.pk, act, self.board.pk])[0]["so"]
                    for act in ("INITIATE", "ELECT_NOMINATE") for person in (self.founder, *self.trustees)]

    def test_a_seat_that_only_the_boards_coordinator_nominates_for(self):
        """3. The trustee in the office may open it and name somebody. The founder, who is no trustee now, may not."""
        self.begin(seated=True)
        self.assertEqual(self.may_run_the_seats_election(), [False, True, False, False] * 2)

    def test_that_seat_waits_for_a_chair_where_nobody_holds_the_office(self):
        """3. Nobody may, until the Board has elected a Chair, who may. And no Board can hold such an election today: main sends
        every seat that is not filled by co-option to another body, and no page of INTEVIA makes a seat for co-option."""
        self.begin(seated=False)
        self.assertEqual(self.may_run_the_seats_election(), [False] * 8)
        self.elect_a_chair(self.trustees[1])
        self.assertEqual(self.may_run_the_seats_election(), [False, False, True, False] * 2)
        with self.assertRaisesMessage(cq.CQRefused, "This board cannot decide this act."):
            fx.call(self, self.on_board(self.trustees[1]), self.citation, provision=SEAT, place="trustee-5")


@override_settings(ALLOWED_HOSTS=["testserver"])
class ChairWhoCannotActTests(TransactionTestCase):
    """Somebody holds the Chair's office and nobody can act (direction 325, findings 47 and 48). The office passes to nobody."""
    topic, leave, on_board, suggestion, page, words, refused, acts_as = (vars(BoardWithoutAChairTests)[name] for name in (
        "topic", "leave", "on_board", "suggestion", "page", "words", "refused", "acts_as"))

    def begin(self, *chairs):
        """An open Board: the founder, who is an Organisation Coordinator, and three trustees. The named ones hold the Chair's
        office, the third holds the office of the Board's Coordinator, and the second has written a Suggestion."""
        from tests import cq_settings_support as settings
        rules = {"Treasurer": {"type": "OFFICE", "place": "TREASURER", "body": "GOVERNANCE"}}
        self.lo, self.founder, self.scope, self.board, citation = fx.owner(seats=5, elected=(), rules=rules, voting=False)
        self.treasurer = fx.define_office(self.lo, self.founder, "TREASURER", "GOVERNANCE", "Treasurer", citation, board_members=True)
        self.trustees = [boards.seat_trustee(self.lo, self.founder, self.board, number) for number in (1, 2, 3)]
        boards.appoint_board_chairs(self.lo, self.founder, *(self.trustees[index] for index in chairs))
        settings.configure(self, self.scope, {"enabled": True})
        circles.activate(**self.scope, circle_uuid=self.board.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(self.lo, self.board, self.founder, self.trustees[2])
        self.journey = self.suggestion(self.trustees[1])

    def everywhere(self, sentence, way):
        """The Board's page, the Topic, the nomination page, the Board's offices and a refusal say one sentence and one way."""
        reader = self.trustees[2]
        said = {name: self.words(self.page(reader, name, *args)) for name, args in (
            ("circle_page", [self.board.circle_uuid]), ("discussion_topic", [self.board.circle_uuid, self.journey["thread_uuid"]]),
            ("election_nominate", [self.treasurer.role_uuid]), ("board_offices", []))}
        for name, words in said.items():
            self.assertIn(f'href="{way}"', words, name)
        said["refusal"] = self.refused(reader, self.journey)
        for name, words in said.items():
            self.assertIn(sentence, words, name)
            # A trustee may ask the Board to end any seat (ruling AAZ2) or to add an office (direction 797), with a Chair or without.
            # Neither is a way on from here.
            for asked in ("Ask the Board to end this seat", "Ask the Board to add an office", "Ask the Board to add this office"):
                words = words.replace(asked, "")
            for wrong in ("does the Chair's part", "or the Board Chair", "stands in as", "The Board has no Chair", "Ask "):
                self.assertNotIn(wrong, words, name)

    def end_appointment(self, chair):
        from tests import test_sr_office_actions
        sample = test_sr_office_actions.SROfficeActionTests()
        sample.actor, sample.organism = self.founder, self.lo
        boards.OrganismRoleService(authority=boards.authority(), clock=boards.support.database_now).transition_assignment(
            sample._transition_command(models.ContextualRoleAssignment.objects.get(
                membership__living_organism=self.lo, membership__identity=chair, role_definition__code="CHAIR"), "END", chair))

    def nobody_but_the_author(self):
        """The author prepares. When Clarity has ended, neither the holders nor a would-be stand-in can extend or close it."""
        from tests import test_cq_clarity as clarity
        window = cq.mark_prepared(**self.journey, request_uuid=uuid4())
        with clarity.elapsed_clarity(window, response_due=False):
            for person in (self.founder, self.trustees[0], self.trustees[2]):
                for press in (cq.extend_clarity, cq.close_without_vote):
                    with self.assertRaises((cq.CQRefused, disc.DiscussionUnavailable), msg=press.__name__):
                        press(**(self.journey | {"credential": person.credential}), request_uuid=uuid4())
        return window

    def test_a_chair_who_left_the_board_is_not_sent_for_and_every_page_shows_the_way_on(self):
        """47. The office stays theirs on the record, nobody takes it, and the way is the Board's seats."""
        self.begin(0)
        chair = self.trustees[0]
        self.assertEqual(self.acts_as(), [None, "CHAIR", None, None])
        self.leave(chair)
        self.assertEqual(self.acts_as(), [None] * 4)
        self.everywhere(f"{chair.display_name} is the Board's Chair and cannot act for it now, because they are not on the Board. The "
                        "office is still theirs, so nobody stands in. They can act again once they take a seat on the Board.",
                        reverse("circle_page", args=[self.lo.organism_id, self.board.circle_uuid]) + "#trustees")
        self.assertTrue(models.ContextualRoleAssignment.objects.filter(
            membership__identity=chair, role_definition__code="CHAIR", state="ACTIVE").exists())

    def test_that_chair_acts_again_from_a_seat(self):
        """47. The first way on that the pages name, by the steps of the Board's own page: offered, accepted, confirmed."""
        from core import board_seats
        from src.intevia.services.clock import database_now
        self.begin(0)
        chair = self.trustees[0]
        self.leave(chair)
        self.assertEqual(self.acts_as(), [None] * 4)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=chair)
        offer = board_seats.offer_seat(self.founder, self.lo, member.pk, members_chose_on=database_now().date(), no_term=True)
        board_seats.accept(chair.credential, self.lo, board_seats._board(self.lo), offer)
        (_, request), = board_seats._open_offers(self.lo, board_seats._board(self.lo))
        board_seats.seat(self.founder.credential, self.lo, offer, request)
        self.assertEqual(self.acts_as(), [None, "CHAIR", None, None])

    def test_when_that_appointment_ends_a_stand_in_can_extend_clarity(self):
        """47. The second way on. Until then no press is taken from anybody."""
        from tests import test_cq_clarity as clarity
        self.begin(0)
        self.leave(self.trustees[0])
        window = self.nobody_but_the_author()
        self.assertEqual(self.acts_as(), [None] * 4)
        self.end_appointment(self.trustees[0])
        self.assertEqual(self.acts_as()[0], "ORGANISATION_COORDINATOR_STANDING_IN")
        with clarity.elapsed_clarity(window, response_due=False):
            self.assertTrue(cq.extend_clarity(**(self.journey | {"credential": self.founder.credential}), request_uuid=uuid4()))

    def test_two_people_who_hold_the_office_are_not_no_chair(self):
        """48. Every page names both and says what puts it right. When one appointment ends, the other Chair acts."""
        from core import election_rule
        self.begin(0, 2)
        self.assertEqual(self.acts_as(), [None] * 4)
        names = " and ".join(sorted(self.trustees[index].display_name for index in (0, 2)))
        office = next(row["role_uuid"] for row in election_rule.offices(self.lo.organism_id) if row["code"] == "CHAIR")
        self.everywhere(f"{names} both hold the office of Chair now. A Board has one Chair, so neither of them can act for the Board, and "
                        "nobody stands in. It is put right when one Chair who can act remains, or when nobody holds the office.",
                        reverse("office_page", args=[self.lo.organism_id, office]))
        self.assertEqual(self.page(self.trustees[2], "office_page", office).status_code, 200)
        from core import chair_appointment
        departing = self.trustees[2]
        url, = chair_appointment.offers(departing.credential, self.lo.organism_id, office)
        preview = signed_in(departing).get(url)
        self.assertContains(preview, "If nobody holds the office of Chair")
        self.assertContains(preview, "If another Chair remains, nobody stands in.")
        self.end_appointment(departing)
        self.assertEqual(self.acts_as(), [None, "CHAIR", None, None])

    def test_the_board_page_does_not_say_that_no_page_ends_an_appointment(self):
        """Direction 489 makes the old refusal untrue; the office record now offers the holder's page."""
        self.begin(0, 2)
        words = self.words(self.page(self.trustees[1], "circle_page", self.board.circle_uuid))
        self.assertNotIn("There is no page yet to end just this appointment.", words)
        from core import election_rule
        office = next(row["role_uuid"] for row in election_rule.offices(self.lo.organism_id) if row["code"] == "CHAIR")
        self.assertContains(self.page(self.trustees[2], "office_page", office), "Step down as Chair")

    def test_a_stand_in_cannot_close_a_suggestion_while_two_hold_the_office(self):
        """48. As finding 48 did it: the trustee who is an Organisation Coordinator presses."""
        self.begin(0, 2)
        with self.assertRaises(cq.CQRefused) as said_no:
            cq.mark_prepared(**(self.journey | {"credential": self.founder.credential}), request_uuid=uuid4())
        self.assertEqual(said_no.exception.code, "CQ_PREPARE_SUGGESTION")
        self.nobody_but_the_author()
        self.assertEqual(cq.phase(**self.journey)["phase"], "CLARITY")


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhoIsAskedAboutTests(TransactionTestCase):
    """Direction 337. Release 1 answers "no office" at once to whoever has no Coordinator's seat in the place (0246). A Chair and
    a stand-in lead the Board without one, so on a Board the short question lets them through (0253), and nobody else."""
    topic, page, words, acts_as = (vars(BoardWithoutAChairTests)[name] for name in ("topic", "page", "words", "acts_as"))
    begin, leave = (vars(BoardWithoutAChairTests)[name] for name in ("begin", "leave"))

    def board_with_a_chair(self):
        from tests import cq_settings_support as settings
        self.lo, self.scope, (self.founder, *self.trustees), self.board = boards.ordinary(3, board=True)
        boards.appoint_board_chairs(self.lo, self.founder, self.trustees[0])
        settings.configure(self, self.scope, {"enabled": True})
        circles.activate(**self.scope, circle_uuid=self.board.circle_uuid, request_uuid=uuid4())

    def leads_without_a_seat(self, person, standing, line):
        """One answer from the rule, the audience of a Coordinators' category, the discussion and the Board's page."""
        self.assertFalse(models.ContextualRoleAssignment.objects.filter(circle=self.board).exists(),
                         "Nobody was ever given a Coordinator's seat in this Board.")
        people = [self.founder, *self.trustees]
        self.assertEqual(self.acts_as(), [standing if one == person else None for one in people])
        with transaction.atomic():
            reads = [disc._rows("SELECT public.disc_audience(%s,%s,%s,'COORDINATORS',public.intevia_clock_statement()) AS so",
                                [self.lo.pk, self.board.pk, one.pk])[0]["so"] for one in people]
        self.assertEqual(reads, [one == person for one in people])
        from tests.discussion_support import private_category
        private_category(dict(credential=person.credential, organism_uuid=self.lo.organism_id, circle_uuid=self.board.circle_uuid))
        for one in people:
            listed = disc.board_categories(credential=one.credential, organism_uuid=self.lo.organism_id,
                                           circle_uuid=self.board.circle_uuid)["categories"]
            self.assertNotIn("COORDINATION", {row["functional_code"] for row in listed})
            self.assertEqual("COORDINATORS" in {row["access_level"] for row in listed}, one == person)
        board = self.words(self.page(self.trustees[-1], "circle_page", self.board.circle_uuid))
        self.assertIn(line, board)
        self.assertNotIn("Nobody can act for the Board now", board)

    def test_an_organisation_coordinator_stands_in_without_a_seat_in_the_board(self):
        """337, TAR-1. A Board without a Chair: the stand-in leads it, in the rule and on the page."""
        self.begin(seated=False, leaves=False)
        self.leads_without_a_seat(self.founder, "ORGANISATION_COORDINATOR_STANDING_IN",
                                  f"{self.founder.display_name}, an Organisation Coordinator, stands in as the Board's Coordinator until the Board has a Chair.")

    def test_a_chair_leads_without_a_coordinators_seat_in_the_board(self):
        """337, TAR-1. A Board with a Chair who holds that office alone: the Chair leads it, in the rule and on the page."""
        self.board_with_a_chair()
        self.leads_without_a_seat(self.trustees[0], "CHAIR", "its Chair.")

    def test_a_term_that_ends_while_the_discussion_is_read_offers_the_chair_nothing(self):
        """61. The Chair's term ends after the Board has admitted them and before its categories are read. They are offered no
        Coordinators' category, as the database would now refuse it."""
        from intevia.test_postgresql_backend import clock
        from src.intevia.services.clock import database_now
        from tests import test_sr_office_actions as offices
        ends, command = database_now() + timedelta(days=3), offices.SROfficeActionTests._transition_command

        def for_a_term(*args, **kwargs):
            return replace(command(*args, **kwargs), effective_until_state="FIXED", effective_until=ends)

        with patch.object(offices.SROfficeActionTests, "_transition_command", for_a_term):
            self.board_with_a_chair()
        clock.advance_to(ends - timedelta(seconds=5))
        reader = signed_in(self.trustees[0])
        address = reverse("board_discussion", args=[self.lo.organism_id, self.board.circle_uuid])
        from tests.discussion_support import private_category
        private_category(dict(credential=self.trustees[0].credential, organism_uuid=self.lo.organism_id,
                              circle_uuid=self.board.circle_uuid))
        self.assertContains(reader.get(address), "Private work")
        self.assertLess(database_now(), ends)
        admitted = disc._audience

        def then_the_term_ends(*args, **kwargs):
            found = admitted(*args, **kwargs)
            time.sleep(max(0, (ends - database_now()).total_seconds()) + .05)
            return found

        with patch.object(disc, "_audience", then_the_term_ends):
            shown = reader.get(address)
        self.assertEqual(self.acts_as(), ["ORGANISATION_COORDINATOR_STANDING_IN", None, None])
        self.assertNotContains(shown, "Private work")

    def test_nobody_else_is_asked_the_long_question(self):
        """337, TAR-1. A trustee without an office and a plain member are answered at once, on the Board too: Home stays quick."""
        self.board_with_a_chair()
        plain = boards.law.add_member(self.lo)
        chair, trustee = self.trustees
        ask = "SELECT public.disc_office(%s,%s,%s,public.intevia_clock_statement())"
        with transaction.atomic(), connection.cursor() as cursor:
            # On an open Board everybody whom the short question lets through reaches this rule. Now it stops them.
            cursor.execute("CREATE OR REPLACE FUNCTION public.board_leader(p_lo bigint,p_board bigint,p_person bigint,"
                           "p_cut timestamptz,p_seated uuid) RETURNS jsonb LANGUAGE plpgsql STABLE AS "
                           "$$ BEGIN RAISE EXCEPTION 'the long question'; END $$")
            for person in (trustee, plain):
                cursor.execute(ask, [self.lo.pk, self.board.pk, person.pk])
                self.assertEqual(cursor.fetchone(), (None,))
            for person in (chair, self.founder):
                with self.assertRaisesMessage(DatabaseError, "the long question"), transaction.atomic():
                    cursor.execute(ask, [self.lo.pk, self.board.pk, person.pk])
            transaction.set_rollback(True)


class EachUnderTheirOwnNameTests(TransactionTestCase):
    """Ruling ABK2. Either of two Organisation Coordinators may act for a Board without a Chair, each under their own name."""
    topic, on_board = (vars(BoardWithoutAChairTests)[name] for name in ("topic", "on_board"))

    def begin(self):
        """An open Board without a Chair: the founder and three trustees, the first of them a second Organisation Coordinator."""
        from tests import ilc_entry_support
        rules = {"Chair": {"type": "OFFICE", "place": "CHAIR", "body": "GOVERNANCE"}}
        self.lo, self.founder, self.scope, self.board, self.citation = fx.owner(seats=6, elected=(), rules=rules, voting=False)
        fx.define_office(self.lo, self.founder, "CHAIR", "GOVERNANCE", "Chair", self.citation, board_members=True)
        self.trustees = [boards.seat_trustee(self.lo, self.founder, self.board, number) for number in (1, 2, 3)]
        ilc_entry_support.appoint_coordinator(self.lo, self.founder, self.trustees[0])
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(self.scope["organism_uuid"])
        cq.change_settings(**self.scope, predecessor=None, changes={"enabled": True, "clarity_stage": True}, request_uuid=uuid4())
        circles.activate(**self.scope, circle_uuid=self.board.circle_uuid, request_uuid=uuid4())

    def test_every_act_for_the_board_is_recorded_under_the_name_of_the_person_who_pressed(self):
        """ABK2. Every act that a stand-in can do, by the two in turn: the record names the one who pressed, by the office they hold."""
        from src.intevia.services import discussion_posts as posts
        from tests import test_cq_clarity
        self.begin()
        other, author, third = self.trustees
        disc.set_probation_access(**self.scope, enabled=True, request_uuid=uuid4())
        offices = {person.pk: str(models.ContextualRoleAssignment.objects.get(
            membership__identity=person, role_definition__code="COORDINATOR", circle=None).assignment_uuid) for person in (self.founder, other)}
        pressed, turn = [], [self.founder, other]

        def act(name, do, /, **fields):
            turn.reverse()
            pressed.append((name, turn[0].pk, offices[turn[0].pk]))
            return do(**self.on_board(turn[0]), request_uuid=uuid4(), **fields)

        def recorded(table, names, since):
            return [(row["operation"], row["actor_id"], row["office"]) for row in disc._rows(
                f"SELECT operation,actor_id,authority_source->>'reference' AS office FROM public.{table} "
                "WHERE operation=ANY(%s) AND authority_source->>'kind'='OFFICE' AND recorded_at>%s ORDER BY recorded_at", [names, since])]

        since = disc._rows("SELECT public.intevia_clock_instant() AS now")[0]["now"]
        # The Board's categories.
        act("WELCOME", disc.open_circle_welcome)
        room, made = uuid4(), {"name": "Repairs", "description": "", "order": 9, "access": "MEMBERS"}
        kept = act("CREATE_CATEGORY", disc.create_category, category_uuid=room, name="Repairs")
        for name, do, fields in (("REVISE_CATEGORY", disc.revise_category, made | {"name": "Repair"}),
                                 ("RETIRE_CATEGORY", disc.retire_category, {})):
            version = disc._rows("SELECT version_uuid FROM public.disc_categories WHERE category_uuid=%s", [room])[0]["version_uuid"]
            act(name, do, category_uuid=room, predecessor=version, **fields)
        self.assertIsNotNone(kept)
        self.assertEqual(recorded("core_discact", ["WELCOME", "CREATE_CATEGORY", "REVISE_CATEGORY", "RETIRE_CATEGORY"], since), pressed)
        # A Topic that somebody else wrote.
        pressed.clear()
        journey, category, opening = self.topic(self.on_board(author), title="Mend the gate", markdown="Mend the gate.")
        said = {"category_uuid": category, "thread_uuid": journey["thread_uuid"]}
        for name in ("PIN", "UNPIN", "CLOSE", "REOPEN"):
            act(name, posts.moderate_thread, operation=name, **said)
        for name, hidden in (("HIDE", True), ("RESTORE", False)):
            act(name, posts.set_post_hidden, post_uuid=opening["post"], hidden=hidden, as_coordinator=True, **said)
        news = next(row["category_uuid"] for row in disc.board_categories(**self.on_board(other))["categories"]
                    if row["functional_code"] == "ANNOUNCEMENTS")
        act("START", posts.start_topic, category_uuid=news, thread_uuid=uuid4(), post_uuid=uuid4(), title="The hall", markdown="It is open.")
        self.assertEqual(recorded("core_discpostact", ["PIN", "UNPIN", "CLOSE", "REOPEN", "HIDE", "RESTORE", "START"], since), pressed)
        # Suggestions that somebody else wrote, and an election.
        pressed.clear()
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version"])
        window = act("PREPARED", cq.mark_prepared, thread_uuid=journey["thread_uuid"])
        with test_cq_clarity.elapsed_clarity(window, response_due=False):
            window = act("EXTEND", cq.extend_clarity, thread_uuid=journey["thread_uuid"])
        with test_cq_clarity.elapsed_clarity(window, response_due=False):
            act("CLOSE", cq.close_without_vote, thread_uuid=journey["thread_uuid"])
        second, _, words = self.topic(self.on_board(author), title="Paint the door", markdown="Paint the door.")
        cq.put_forward(**second, request_uuid=uuid4(), version_uuid=words["version"])
        window = act("PREPARED", cq.mark_prepared, thread_uuid=second["thread_uuid"])
        for person in (self.founder, other):
            cq.confirm_clarity(**self.on_board(person), thread_uuid=second["thread_uuid"], request_uuid=uuid4(), version_uuid=words["version"])
        cq.raise_clarity_question(**self.on_board(third), thread_uuid=second["thread_uuid"], request_uuid=uuid4(), version_uuid=words["version"])
        with test_cq_clarity.elapsed_clarity(window, response_due=False):
            with self.assertRaises(cq.CQRefused) as denied:
                cq.finish_clarity(**self.on_board(turn[1]), request_uuid=uuid4(), thread_uuid=second["thread_uuid"])
            self.assertEqual(denied.exception.code, "CQ_OPEN_QUESTION")
            window = act("EXTEND", cq.extend_clarity, thread_uuid=second["thread_uuid"])
        with test_cq_clarity.elapsed_clarity(window, response_due=False):
            act("PROCEED", cq.finish_clarity, thread_uuid=second["thread_uuid"])
        election = fx.call(self, self.on_board(author), self.citation, provision="Chair", place="CHAIR")
        for named in (author, third):
            turn.reverse()
            pressed.append(("ELECT_NOMINATE", turn[0].pk, offices[turn[0].pk]))
            fx.nominate(election, named, by=turn[0])
        self.assertEqual(recorded("core_cqact", ["PREPARED", "EXTEND", "CLOSE", "PROCEED", "ELECT_NOMINATE"], since), pressed)


@override_settings(ALLOWED_HOSTS=["testserver"])
class EqualVotesTests(TransactionTestCase):
    def topic(self, *args, **kwargs):
        return test_elections.ElectionTests.topic(self, *args, **kwargs)

    def tied(self):
        """Four trustees with no Chair, two for and two against. The organisation, its people, and the Topic and result pages."""
        from tests import cq_settings_support as settings
        lo, scope, people, circle = boards.ordinary(4, board=True)
        settings.configure(self, scope, {"enabled": True, "clarity_stage": False})
        circles.activate(**scope, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
        journey, ballot = settings.prepared_ballot(self, scope | {"circle_uuid": circle.circle_uuid})
        result = settings.settle(journey, ballot, people, ["QUALIFIED", "QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"])
        topic = [lo.organism_id, circle.circle_uuid, journey["thread_uuid"]]
        return lo, people, [reverse("discussion_topic", args=topic), reverse("discussion_result", args=[*topic, result["post_uuid"]])]

    def with_a_casting_vote(self, lo, person):
        from src.intevia.services.clock import database_now
        now = database_now()
        kept = models.ConstitutionFile.objects.create(living_organism=lo, sha256="0" * 64, name="ours.pdf", kind="pdf", size=1,
                                                      content=b"%", added_at=now, added_by=person)
        copy = models.ConstitutionImport.objects.create(living_organism=lo, file=kept, jurisdiction="ENGLAND_AND_WALES",
                                                        title="Ours", read_at=now, approved_at=now, approved_by=person)
        models.ConstitutionClause.objects.create(reading=copy, position=1, number="16", heading="Voting", checked=True,
                                                 words="If the votes are equal, the Chair has a second or casting vote.")

    def test_equal_votes_say_that_a_casting_vote_in_the_constitution_was_not_used(self):
        """4. The Topic and the result name the clause. Without such a clause nothing is said."""
        lo, people, pages = self.tied()
        reader = signed_in(people[1])
        for page in pages:
            self.assertContains(reader.get(page), "tied")
            self.assertNotContains(reader.get(page), "casting")
        self.with_a_casting_vote(lo, people[0])
        for page in pages:
            self.assertContains(reader.get(page), "Clause 16 of your constitution speaks of a casting vote. INTEVIA cannot use one yet, "
                                "and used none here.")
