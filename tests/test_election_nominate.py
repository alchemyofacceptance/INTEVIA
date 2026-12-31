"""Nominate from the Board's page: who can be chosen, and how each nomination is described."""
import re
import threading
import time
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import election_nominate, election_pages, models
from src.intevia.services import cq, election_pages as reads
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from tests import election_support as fx, test_board_without_a_chair as boards, test_first_law as fixtures


class StandingTests(SimpleTestCase):
    def test_each_nomination_says_where_it_stands(self):
        """TAR-1: direction 120 box 2. The card tells a trustee who has accepted and who has yet to answer."""
        row = {"withdrawn": False, "stood": False, "accepted": False}
        self.assertEqual([election_nominate.standing(row | change, "Chair") for change in (
            {}, {"accepted": True}, {"stood": True}, {"withdrawn": True})],
            ["Asked, and has not answered yet", "Accepted", "Put their own name forward", "Withdrawn"])


class TrusteeListTests(TransactionTestCase):
    open_board = fixtures.FirstLawTests.open_board

    def test_every_sitting_trustee_can_be_chosen(self):
        """TAR-1: capture VT1. The list a trustee chooses from is the Board's five sitting trustees."""
        lo, scope, people, officer, board, category = self.open_board()
        listed = {row["person"] for row in election_nominate.trustees(board["circle_uuid"])}
        self.assertEqual(listed, {person.identity_id for person in people})


@override_settings(ALLOWED_HOSTS=["testserver"])
class NominationFormTests(TransactionTestCase):
    """The form acts on the election it was drawn for, and a first name that is refused opens nothing (direction 325)."""
    begin, leave, on_board, topic = (vars(boards.BoardWithoutAChairTests)[name] for name in ("begin", "leave", "on_board", "topic"))

    def start(self):
        self.begin(seated=True)
        self.url = reverse("election_nominate", args=[self.lo.organism_id, self.chair_office.role_uuid])
        self.clients = [boards.signed_in(person) for person in self.trustees]

    def form(self, response, person):
        """What the browser sends from the page it was shown."""
        return {name: str(response.context.get(name, "")) for name in ("key", "seen", "last")} | {"person": str(person.identity_id)}

    def slate(self):
        """The election open for the Chair, and who is named in it. None, and nobody, where none is open."""
        scope = {"credential": self.trustees[2].credential, "organism_uuid": self.lo.organism_id}
        called = reads.open_call(**scope, code="CHAIR")
        rows = reads.nominations(**scope, circle_uuid=self.board.circle_uuid, thread_uuid=called["thread_uuid"])["rows"] if called else []
        return called and called["thread_uuid"], [row["person"] for row in rows]

    def close_account(self, person):
        type(person.credential).objects.filter(pk=person.credential.pk).update(is_active=False)

    def topic_form(self, number):
        """53. The election is opened from the Board's page; then one trustee opens its Topic. The Topic's page and form."""
        self.start()
        first = self.trustees[0]
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        self.thread, _ = self.slate()
        args = [self.lo.organism_id, self.board.circle_uuid, self.thread]
        shown = self.clients[number].get(reverse("discussion_topic", args=args))
        action = reverse("election_nominate", args=args)
        form = next(part for part in re.findall(r"<form.*?</form>", shown.content.decode(), re.S) if action in part)
        return action, re.search('name="command" value="([^"]+)"', form).group(1)

    def topic_press(self, number, named):
        action, command = self.topic_form(number)
        return self.clients[number].post(action, {"command": command, "person": str(self.trustees[named].identity_id)})

    def test_the_topics_form_names_another_trustee(self):
        """53. The Board's Coordinator names somebody else, and that name is saved."""
        self.assertEqual(self.topic_press(0, 1).status_code, 303)
        self.assertEqual(self.slate()[1], [self.trustees[0].identity_id, self.trustees[1].identity_id])

    def test_the_topics_form_puts_your_own_name_forward(self):
        """53. A trustee stands from the Topic, and that name is saved."""
        self.assertEqual(self.topic_press(2, 2).status_code, 303)
        self.assertEqual(self.slate()[1], [self.trustees[0].identity_id, self.trustees[2].identity_id])

    def test_the_topics_press_writes_nothing_where_its_election_is_no_longer_the_open_one(self):
        """53. Asked in the transaction that writes, under the organisation's lock."""
        action, command = self.topic_form(2)
        with patch.object(reads, "one_at_a_time", return_value=(None, None)):
            told = self.clients[2].post(action, {"command": command, "person": str(self.trustees[2].identity_id)}, follow=True)
        self.assertContains(told, escape(cq.MESSAGES["ELECT_SLATE_LOCKED"]))
        self.assertEqual(self.slate()[1], [self.trustees[0].identity_id])

    def test_a_fault_of_our_own_is_logged_with_its_traceback(self):
        """53. The person reads plain words; the log keeps what failed and where."""
        action, command = self.topic_form(2)
        with patch.object(election_pages, "_nominate", side_effect=TypeError("a fault")), \
                self.assertLogs("core.election_pages", "WARNING") as logged:
            self.clients[2].post(action, {"command": command, "person": str(self.trustees[2].identity_id)})
        self.assertIsNotNone(logged.records[0].exc_info)

    def test_a_form_drawn_before_an_election_that_has_since_ended_opens_no_other(self):
        """54. Both forms said that none was open. One opened an election, the Board elected nobody, then the other was sent."""
        self.start()
        first, second, _ = self.trustees
        old = self.form(self.clients[1].get(self.url), second)
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        thread, _ = self.slate()
        journey = self.on_board(first) | {"thread_uuid": thread}
        ballot = fx.end_preparation_by_rule(journey)
        for person in self.trustees:
            fx.cast(journey, ballot, person, "NOT_QUALIFIED")
        told = self.clients[1].post(self.url, old)
        self.assertEqual((told.status_code, self.slate()), (409, (None, [])))
        self.assertContains(told, "An election for this office was held while your page was open, and it has ended.",
                            status_code=409)

    def opened_inside_a_drawing(self, request, at):
        """59. Inside one drawing of the second trustee's page, after it has read which election is open, the first trustee
        really presses and opens one. The Board then elects nobody. What the drawing gave the second trustee."""
        first = self.form(self.clients[0].get(self.url), self.trustees[0])
        real, drawn = election_nominate._read, []

        def read(*args):
            found = real(*args)
            drawn.append(found)
            if len(drawn) == at:
                self.assertIsNone(found[3], "No election was open when this drawing read it.")
                with patch.object(election_nominate, "_read", real):
                    self.assertEqual(self.clients[0].post(self.url, first).status_code, 303)
            return found

        with patch.object(election_nominate, "_read", read):
            shown = request()
        self.assertEqual(len(drawn), at)
        thread, named = self.slate()
        self.assertEqual(named, [self.trustees[0].identity_id])
        journey = self.on_board(self.trustees[0]) | {"thread_uuid": thread}
        ballot = fx.end_preparation_by_rule(journey)
        for person in self.trustees:
            fx.cast(journey, ballot, person, "NOT_QUALIFIED")
        self.assertEqual(self.slate(), (None, []))
        return shown

    def nothing_is_opened_by(self, shown):
        told = self.clients[1].post(self.url, self.form(shown, self.trustees[1]) | {"statement": "Keep the hall open."})
        self.assertEqual((told.status_code, self.slate()), (409, (None, [])))
        self.assertContains(told, "An election for this office was held while your page was open, and it has ended.", status_code=409)

    def test_a_form_drawn_while_an_election_is_being_opened_opens_no_other(self):
        """59. The two marks in the form are one reading, so the old form is refused."""
        self.start()
        self.nothing_is_opened_by(self.opened_inside_a_drawing(lambda: self.clients[1].get(self.url), 1))

    def test_a_page_shown_again_while_an_election_is_being_opened_opens_no_other(self):
        """59. The same where the drawing is the one after a refused press."""
        self.start()
        gone, sent = self.founder, self.form(self.clients[1].get(self.url), self.trustees[1])
        sent["person"] = str(gone.identity_id)  # The founder has left the Board: this press is refused, and the page drawn again.
        self.nothing_is_opened_by(self.opened_inside_a_drawing(lambda: self.clients[1].post(self.url, sent), 2))

    def test_a_call_drawn_before_an_election_that_has_since_ended_calls_no_other(self):
        """346, point 3. The page "Call an election": the person is told, their words stay, and a second press on the fresh form calls it."""
        self.start()
        address = reverse("election_call", args=[self.lo.organism_id, self.chair_office.role_uuid])
        words = {"title": "Election of the Chair", "markdown": "Our Chair has moved away."}
        old = words | {"command": self.clients[1].get(address).context["command"]}
        first = self.trustees[0]
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        thread, _ = self.slate()
        losing = self.clients[1].post(address, old)
        self.assertContains(losing, "This press opened no other election.", status_code=409)
        self.assertContains(losing, "Our Chair has moved away.", status_code=409)
        self.assertEqual(self.slate()[0], thread)
        journey = self.on_board(first) | {"thread_uuid": thread}
        ballot = fx.end_preparation_by_rule(journey)
        for person in self.trustees:
            fx.cast(journey, ballot, person, "NOT_QUALIFIED")
        told = self.clients[1].post(address, old)
        self.assertEqual((told.status_code, self.slate()), (409, (None, [])))
        self.assertContains(told, "An election for this office was held while your page was open, and it has ended.", status_code=409)
        self.assertContains(told, "Our Chair has moved away.</textarea>", status_code=409)
        self.assertEqual(self.clients[1].post(address, words | {"command": told.context["command"]}).status_code, 303)
        self.assertNotIn(self.slate()[0], (None, thread))

    def test_words_not_saved_are_shown_when_nominations_have_closed(self):
        """62. The words can be copied, and no form is offered."""
        self.start()
        first, second, _ = self.trustees
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        sent = self.form(self.clients[1].get(self.url), second) | {"statement": "Keep our hall open on Fridays."}
        fx.end_preparation_by_rule(self.on_board(first) | {"thread_uuid": self.slate()[0]})
        told = self.clients[1].post(self.url, sent)
        self.assertContains(told, "Nominations have closed.", status_code=409)
        self.assertContains(told, "Your words were not saved: “Keep our hall open on Fridays.”", status_code=409)
        self.assertNotContains(told, 'name="statement"', status_code=409)

    def words_after_the_person_has_gone(self, opened):
        """55. The person chosen can no longer be chosen when the press arrives."""
        self.start()
        first, named, _ = self.trustees
        if opened:
            self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        sent = self.form(self.clients[0].get(self.url), named) | {"statement": "Words written for one person."}
        self.close_account(named)
        told = self.clients[0].post(self.url, sent)
        self.assertContains(told, '<option value="" selected>Choose a trustee</option>', status_code=409)
        self.assertContains(told, "Words written for one person.</textarea>", status_code=409)
        self.assertContains(told, "The person you chose cannot be chosen now. No name was added. Read your words again before you press",
                            status_code=409)

    def test_words_stay_and_nobody_is_chosen_when_a_first_press_is_refused(self):
        """55. No election was open."""
        self.words_after_the_person_has_gone(False)

    def test_words_stay_and_nobody_is_chosen_when_a_later_press_is_refused(self):
        """55. An election was open."""
        self.words_after_the_person_has_gone(True)

    def test_a_form_from_an_election_that_ended_opens_no_other(self):
        """43. Nothing is written, the page says what changed, and the name stays chosen for a press on the fresh page."""
        self.start()
        first, second, _ = self.trustees
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), first)).status_code, 303)
        thread, _ = self.slate()
        old = self.form(self.clients[1].get(self.url), second)
        journey = self.on_board(first) | {"thread_uuid": thread}
        ballot = fx.end_preparation_by_rule(journey)
        for person in self.trustees:
            fx.cast(journey, ballot, person, "NOT_QUALIFIED")
        self.assertEqual(self.slate(), (None, []))
        told = self.clients[1].post(self.url, old)
        self.assertEqual((told.status_code, self.slate()), (409, (None, [])))
        self.assertContains(told, "The election your page was opened for has ended. No name was added. If you press again, a new "
                            "election opens.", status_code=409)
        self.assertContains(told, f'<option value="{second.identity_id}" selected>', status_code=409)
        self.assertEqual(self.clients[1].post(self.url, self.form(told, second)).status_code, 303)
        self.assertEqual(self.slate()[1], [second.identity_id])

    def test_a_name_that_is_on_the_list_already_is_said_and_nobody_else_is_chosen(self):
        """43. Two trustees chose the same person at once. The second is told, and no other name is put in the form for them."""
        self.start()
        named = self.trustees[0]
        old = self.form(self.clients[2].get(self.url), named)
        self.assertEqual(self.clients[0].post(self.url, self.form(self.clients[0].get(self.url), named)).status_code, 303)
        told = self.clients[2].post(self.url, old)
        self.assertContains(told, "The name you chose is on the list already, or cannot be chosen now.", status_code=409)
        self.assertContains(told, '<option value="" selected>Choose a trustee</option>', status_code=409)

    def test_the_browser_does_not_say_which_election_is_open(self):
        """43. An election the server does not find open for this Board's office, or none named, is refused and nothing is written."""
        self.start()
        person = self.trustees[0]
        for sent in (str(uuid4()), "", "anything"):
            self.assertEqual(self.clients[0].post(self.url, {"key": str(uuid4()), "seen": sent, "person": str(person.identity_id)}).status_code, 409)
        self.assertEqual(self.slate(), (None, []))

    def test_a_person_whose_account_is_closed_is_not_offered(self):
        """46. On the first form and on the form of an open election."""
        self.start()
        first, closed, third = self.trustees
        self.close_account(closed)
        for _ in range(2):
            page = self.clients[0].get(self.url)
            self.assertNotContains(page, f'<option value="{closed.identity_id}"')
            self.clients[0].post(self.url, self.form(page, first))
        self.assertEqual(self.slate()[1], [first.identity_id])
        self.assertContains(self.clients[0].get(self.url), f'<option value="{third.identity_id}"')

    def test_a_refused_first_name_opens_no_election(self):
        """46. The account of the person named closes while the press is on its way. No clock starts for an empty election."""
        self.start()
        named, choose = self.trustees[1], election_pages._chosen

        def closes(*args):
            found = choose(*args)
            self.close_account(named)
            return found

        shown = self.clients[0].get(self.url)
        with patch.object(election_pages, "_chosen", closes):
            told = self.clients[0].post(self.url, self.form(shown, named))
        self.assertContains(told, cq.MESSAGES["ELECT_CANDIDATE"], status_code=409)
        self.assertEqual(self.slate(), (None, []))

    def test_a_persons_own_first_name_opens_the_election_or_nothing(self):
        """46 and 358. A refused first press leaves neither election nor proposal. A retry creates one of each."""
        self.start()
        person = self.trustees[0]
        sent = self.form(self.clients[0].get(self.url), person)
        made = models.ContextualRoleAssignmentStateEvent.objects.filter(action="PROPOSE", actor=person)
        before = made.count()
        with patch.object(election_pages.elections, "nominate", side_effect=cq.CQRefused("ELECT_CANDIDATE")):
            self.assertEqual(self.clients[0].post(self.url, sent).status_code, 409)
        self.assertEqual((self.slate(), made.count()), ((None, []), before))
        self.assertEqual(self.clients[0].post(self.url, sent).status_code, 303)
        self.assertEqual((self.slate()[1], made.count()), ([person.identity_id], before + 1))


@override_settings(ALLOWED_HOSTS=["testserver"])
class LockOrderTests(TransactionTestCase):
    """57. One order everywhere: the person first, then the organisation."""
    begin, leave, on_board, topic = (vars(boards.BoardWithoutAChairTests)[name] for name in ("begin", "leave", "on_board", "topic"))

    def test_a_nomination_and_another_press_by_the_same_person_do_not_wait_for_each_other(self):
        """Two real connections. One holds the person and then asks for the organisation, as the rounding press does."""
        self.begin(seated=True)
        person, org, failed = self.trustees[0].credential, self.lo.organism_id, []

        def nomination():
            try:
                with transaction.atomic():
                    reads.one_at_a_time(credential=person, organism_uuid=org, code="CHAIR")
            except DatabaseError as error:
                failed.append(error)
            finally:
                connection.close()

        other = threading.Thread(target=nomination)
        try:
            with transaction.atomic():
                _lock_actor(database_alias="default", credential=person, unavailable=LookupError)
                other.start()
                for _ in range(200):
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
                        if cursor.fetchone()[0]:
                            break
                    time.sleep(0.05)
                else:
                    self.fail("The nomination never waited.")
                _lock_registered_organism("default", org)
        except DatabaseError as error:
            failed.append(error)
        other.join(30)
        self.assertEqual(failed, [])


for _name, _value in vars(fixtures.authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(TrusteeListTests, _name, _value)
