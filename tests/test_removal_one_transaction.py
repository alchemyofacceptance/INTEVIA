"""The press stands or falls whole (direction 247): the person's own withdrawal, the ticked posts, and what both people read.

The races use two real connections. Each stops the press at one place, lets the other person act, and then goes on."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.db import DatabaseError, connection, connections
from django.test import override_settings
from django.urls import reverse

from core import models, removal, removal_pages, removal_press, support, support_look
from tests import test_discussion_posts as discussion_posts
from tests import test_law_acts as law
from tests import test_removal_press as press
from tests import test_removal_repaired as repaired
from tests.test_uc1_office_page import signed_in


def on_its_own_connection(work):
    def run():
        try:
            return work()
        finally:
            connections.close_all()
    return run


def backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def lock_worker(pool, ids, work):
    def run():
        ids.append(backend_pid())
        return work()
    return pool.submit(on_its_own_connection(run))


def assert_blocked(waiter, holder, task):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        if task.done():
            task.result()
            raise AssertionError("The worker finished before the lock was released")
        if waiter and holder:
            with connection.cursor() as cursor:
                cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [holder[0], waiter[0]])
                if cursor.fetchone()[0]:
                    return
        sleep(.025)  # PostgreSQL has no notification for a new blocking edge.
    raise AssertionError("The expected PostgreSQL blocking edge was not observed")


def after_the_first_checks():
    """Stop the press once, where it first looks for waiting applications: its first checks are committed, and it does not
    yet hold the request."""
    reached, go, real = Event(), Event(), removal_press.waiting_applications

    def pause(person):
        if not reached.is_set():
            reached.set()
            go.wait(30)
        return real(person)
    return reached, go, pause


@override_settings(ALLOWED_HOSTS=["testserver"])
class WaitingApplicationTests(repaired.Office):
    _start = repaired.WaitingApplicationTests._start
    _new_person = repaired.WaitingApplicationTests._new_person
    _fields = repaired.WaitingApplicationTests._fields
    _submission = repaired.WaitingApplicationTests._submission

    def setUp(self):
        self._start()
        self.office(self.founder)
        self.key = self.service.submit_application(self._submission(self.person)).application_uuid
        self.held = self.granted_request(self.person, self.founder)

    def waiting(self):
        return removal_press.waiting_applications(self.person).filter(application_uuid=self.key).exists()

    def nothing_closed(self):
        self.assertTrue(self.waiting())
        self.assertFalse(models.RemovalClosed.objects.filter(request=self.held).exists())
        self.person.credential.refresh_from_db()
        self.assertTrue(self.person.credential.is_active)

    def test_the_person_takes_it_back_first_and_keeps_their_waiting_application(self):
        """1. The press has made its first checks. The person takes the request back on another connection, and wins."""
        reached, go, pause = after_the_first_checks()

        def pressed():
            with self.assertRaisesMessage(support.Refused, "This request has not been granted."):
                self.press(self.founder, self.held)
        with patch.object(removal_press, "waiting_applications", pause), ThreadPoolExecutor(1) as pool:
            job = pool.submit(on_its_own_connection(pressed))
            try:
                self.assertTrue(reached.wait(30))
                removal.withdraw(self.person, self.held)
            finally:
                go.set()
            job.result(timeout=45)
        self.assertEqual(removal.state(self.held), removal.WITHDRAWN)
        self.nothing_closed()

    def test_the_press_wins_and_the_person_who_waited_is_told(self):
        """1, the other way. The press holds the request. The person's withdrawal waits for it, and is then refused."""
        reached, go = Event(), Event()
        real = removal_press.second_half

        def under_the_lock(*args, **more):
            reached.set()
            self.assertTrue(go.wait(30))
            return real(*args, **more)

        def taken_back():
            with self.assertRaisesMessage(support.Refused, "already carried out"):
                removal.withdraw(self.person, self.held)
        with patch.object(removal_press, "second_half", under_the_lock), ThreadPoolExecutor(2) as pool:
            pressing = pool.submit(on_its_own_connection(lambda: self.press(self.founder, self.held)))
            try:
                self.assertTrue(reached.wait(30))
                taking = pool.submit(on_its_own_connection(taken_back))
                with self.assertRaises(TimeoutError, msg="It waits for the press."):
                    taking.result(timeout=1)
            finally:
                go.set()
            pressing.result(timeout=45)
            taking.result(timeout=45)
        self.assertEqual(removal.state(self.held), removal.CARRIED_OUT)
        self.assertFalse(self.waiting())

    def test_a_press_that_fails_anywhere_withdraws_nothing_and_a_second_press_is_whole(self):
        """1 and 3. The withdrawal and its line in the removal's history are one act with the rest of the press."""
        for place in ((removal_press, "_private_items"), (models.RemovalClosed.objects, "create"), (removal_press, "second_half")):
            with self.subTest(place[1]), patch.object(*place, side_effect=DatabaseError("stopped")):
                with self.assertRaises((DatabaseError, support.Refused)):
                    self.press(self.founder, self.held)
            self.nothing_closed()
            self.assertEqual(removal.state(self.held), removal.GRANTED)
        self.press(self.founder, self.held)
        self.assertEqual(removal.state(self.held), removal.CARRIED_OUT)
        self.assertFalse(self.waiting())
        self.assertEqual(models.RemovalClosed.objects.filter(request=self.held, kind="APPLICATION", closed_uuid=self.key).count(), 1)
        event = models.ApplicationLineageEvent.objects.get(application_lineage__application__application_uuid=self.key,
                                                           resulting_state="WITHDRAWN")
        self.assertEqual(event.request_reference, f"removal:{self.held.number}")

    def test_an_application_made_in_the_last_moment_is_not_lost_from_sight(self):
        """1. One made after the receipts and before the lock is in no receipt: the press refuses, and changes nothing."""
        with patch.object(removal_press, "receive_withdrawals", return_value={}):
            with self.assertRaisesMessage(support.Refused, "Nothing was removed."):
                self.press(self.founder, self.held)
        self.nothing_closed()

    def test_mains_second_half_stands_only_inside_a_transaction(self):
        """Main's command is still one command. Its second half alone is refused outside its caller's transaction."""
        from src.intevia.services.organism_command_support import S015CommandAtomicityRequired
        command, bound = removal_press.receive_withdrawals(self.held.number, self.person)[
            models.Application.objects.get(application_uuid=self.key).pk]
        self.assertTrue(self.waiting(), "A receipt changes no application.")
        with self.assertRaises(S015CommandAtomicityRequired):
            self.service.withdraw_received(command, bound)
        self.assertTrue(self.waiting())

    def test_the_person_is_told_what_will_close_and_both_read_what_has(self):
        """4. Before they ask, while they wait, and as soon as anything has closed. The seven days are said apart from the
        longer right to take the request back."""
        me = signed_in(self.person)
        name = removal.named(self.owner)
        own = reverse("support_request", args=[self.held.request_uuid])
        self.assertContains(me.get(own), f"Waiting now: your application to join {name}.")
        self.assertContains(me.get(own), "You can take it back on this page at any time until your data has been removed.")
        removal.withdraw(self.person, self.held)
        asking = me.get(reverse("support_removal"))
        for line in ("every application you have made that still waits is withdrawn.", f"Waiting now: your application to join {name}.",
                     "You have seven days to think again.", "You can take your request back while it is open, even after those seven days."):
            self.assertContains(asking, line)
        again = support.ask_removal(self.person, key=uuid4())
        thinking = removal.for_the_person(again)
        self.assertEqual([line for line in thinking if "take it back" in line], removal.TAKE_BACK)
        self.assertTrue(any(line.startswith("You have until ") and line.endswith("to think again.") for line in thinking))
        models.RemovalClosed.objects.create(request=again, kind="APPLICATION", closed_uuid=uuid4(), at=support._now())
        said = "1 waiting application to join an organisation was closed because of it."
        for for_person in (True, False):
            rows = removal.path(again, for_person=for_person)
            self.assertEqual([row["sentences"] for row in rows if row["strong"] == "What was waiting has closed"], [[said]])
        self.assertContains(me.get(reverse("support_request", args=[again.request_uuid])), said)


@override_settings(ALLOWED_HOSTS=["testserver"], EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   INTEVIA_EMAIL_BASE_URL="https://local.example.invalid")
@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SelectionAndEmailTests(repaired.Office):
    leave = press.RemovalPressTests.leave

    def setUp(self):
        self.organisation, self.officer = law.ordinary_birth(board_seats=3)
        self.asker = law.add_member(self.organisation)
        self.office(self.officer)

    def two_posts(self):
        writer = discussion_posts.DiscussionPostTests()
        board = writer.board(self.organisation, self.asker)
        first, second = uuid4(), uuid4()
        for number, post in enumerate((first, second)):
            writer.start(board, post_uuid=post, title=f"Report {number}", markdown=f"The words of post {number}.")
        self.held = self.granted_request(self.asker, self.officer)
        for post in (first, second):
            removal.open_post(self.officer, self.held, post)
        removal.tick_posts(self.officer, self.held, [first], shown=[first, second])
        self.leave()
        return first, second

    def gone(self):
        return {row["post_uuid"]: row["already_gone"] for row in removal.posts(self.asker)}

    def carry_out(self, texts):
        return removal_press.carry_out(self.officer, self.held, number=self.held.number, password=press.PASSWORD, texts=texts)

    def test_a_tick_changed_while_the_press_is_under_way_erases_nothing(self):
        """2. The page showed the first post. On another connection the tick moves to the second. Neither is erased."""
        first, second = self.two_posts()
        reached, go, pause = after_the_first_checks()

        def pressed():
            with self.assertRaisesMessage(support.Refused, "The ticked posts have changed since this page was drawn."):
                self.carry_out([first])
        with patch.object(removal_press, "waiting_applications", pause), ThreadPoolExecutor(1) as pool:
            job = pool.submit(on_its_own_connection(pressed))
            try:
                self.assertTrue(reached.wait(30))
                removal.tick_posts(self.officer, self.held, [second], shown=[first, second])
            finally:
                go.set()
            job.result(timeout=45)
        self.assertEqual(removal.state(self.held), removal.GRANTED)
        self.assertEqual(self.gone(), {first: False, second: False})
        self.carry_out([str(second)])
        self.assertEqual(self.gone(), {first: False, second: True}, "After a fresh look, the saved one and no other.")

    def test_a_tick_saved_while_the_press_holds_the_request_waits_and_is_refused(self):
        """2, the other way. What is erased is the locked set."""
        first, second = self.two_posts()
        reached, go = Event(), Event()
        real = removal_press.second_half

        def under_the_lock(*args, **more):
            reached.set()
            self.assertTrue(go.wait(30))
            return real(*args, **more)

        def ticked():
            with self.assertRaisesMessage(support.Refused, "This request has ended."):
                removal.tick_posts(self.officer, self.held, [second], shown=[first, second])
        with patch.object(removal_press, "second_half", under_the_lock), ThreadPoolExecutor(2) as pool:
            pressing = pool.submit(on_its_own_connection(lambda: self.carry_out([first])))
            try:
                self.assertTrue(reached.wait(30))
                ticking = pool.submit(on_its_own_connection(ticked))
                with self.assertRaises(TimeoutError, msg="It waits for the press."):
                    ticking.result(timeout=1)
            finally:
                go.set()
            pressing.result(timeout=45)
            ticking.result(timeout=45)
        self.assertEqual(removal.ticked_posts(self.held), [first])
        self.assertEqual(self.gone(), {first: True, second: False})

    def test_a_question_put_forward_during_the_press_waits_until_the_press_has_ended(self):
        """Finding 276. The press had read its ticks. Somebody then put that very Topic's question to the organisation, and
        its words went all the same. Now the one who comes second waits, and meets what the first has done."""
        from src.intevia.services import cq
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(self.organisation.organism_id)
        cq.change_settings(credential=self.officer.credential, organism_uuid=self.organisation.organism_id, predecessor=None,
                           changes={"enabled": True, "coordinator_initiation": True}, request_uuid=uuid4())
        writer, first = discussion_posts.DiscussionPostTests(), uuid4()
        topic = writer.start(writer.board(self.organisation, self.asker), post_uuid=first, topic_type="SUGGESTION",
                             title="A longer lease", markdown="We should take the longer lease.")
        self.held = self.granted_request(self.asker, self.officer)
        removal.open_post(self.officer, self.held, first)
        removal.tick_posts(self.officer, self.held, [first], shown=[first])
        self.leave()
        reached, go, pids, qids = Event(), Event(), [], []
        real = removal_press.second_half

        def under_the_lock(*args, **more):
            reached.set()
            self.assertTrue(go.wait(15))
            return real(*args, **more)

        def put():
            return cq.put_forward(credential=self.officer.credential, organism_uuid=self.organisation.organism_id,
                                  thread_uuid=topic["thread"], version_uuid=topic["version"], request_uuid=uuid4())
        with patch.object(removal_press, "second_half", under_the_lock), ThreadPoolExecutor(2) as pool:
            pressing = lock_worker(pool, pids, lambda: self.carry_out([first]))
            try:
                self.assertTrue(reached.wait(15))
                putting = lock_worker(pool, qids, put)
                assert_blocked(qids, pids, putting)
            finally:
                go.set()
            pressing.result(timeout=10)
            putting.result(timeout=10)
        self.assertEqual(self.gone(), {first: True})

    def test_stop_a_look_while_the_press_holds_the_post_organisation(self):
        """Ending temporary support access waits while removal holds the organisation; afterwards the access has ended, the support request is closed, removal is carried out and only the selected one of two posts is gone."""
        other = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="A question",
                            words="Please explain.", organisation=self.organisation)
        look = support_look.let_in(self.officer, other, key=uuid4())
        first, second = self.two_posts()
        reached, go, p, q = Event(), Event(), [], []
        real = removal_press.second_half
        def pause(*args, **kwargs):
            reached.set()
            self.assertTrue(go.wait(15))
            return real(*args, **kwargs)
        def stop():
            try:
                support_look.stop(self.officer,look)
            except support.Refused:
                return "already closed"
            return "stopped"
        with patch.object(removal_press,'second_half',pause), ThreadPoolExecutor(2) as pool:
            pressing = lock_worker(pool,p,lambda:self.carry_out([first]))
            try:
                self.assertTrue(reached.wait(15))
                stopping = lock_worker(pool,q,stop)
                assert_blocked(q, p, stopping)
            finally:
                go.set()
            stopping.result(10)
            pressing.result(10)
        other.refresh_from_db()
        look.refresh_from_db()
        self.assertIsNotNone(look.ended_at)
        self.assertEqual(other.status,support.Status.CLOSED)
        self.assertEqual(removal.state(self.held),removal.CARRIED_OUT)
        self.assertEqual(self.gone(),{first:True, second:False})

    def other_request(self):
        return support.ask(self.asker, key=uuid4(), kind="QUESTION", about="A question",
                           words="Please explain.", organisation=self.organisation)

    def test_let_in_when_removal_holds_the_organisation(self):
        """Opening temporary support access waits while removal holds the organisation; it is then refused without creating access, removal is carried out, and only the selected one of two posts is gone."""
        other = self.other_request()
        first, second = self.two_posts()
        hit, go, p, q = Event(), Event(), [], []
        real = removal_press.second_half

        def pause(*args, **kwargs):
            hit.set()
            self.assertTrue(go.wait(15))
            return real(*args, **kwargs)

        with patch.object(removal_press, "second_half", pause), ThreadPoolExecutor(2) as pool:
            pressing = lock_worker(pool, p, lambda: self.carry_out([first]))
            try:
                self.assertTrue(hit.wait(15))
                opening = lock_worker(pool, q, lambda: support_look.let_in(self.officer, other, key=uuid4()))
                assert_blocked(q, p, opening)
            finally:
                go.set()
            pressing.result(10)
            with self.assertRaisesMessage(support.Refused, support_look.NOT_OPEN):
                opening.result(10)
        self.assertFalse(models.SupportLook.objects.filter(request=other).exists())
        self.assertEqual(removal.state(self.held), removal.CARRIED_OUT)
        self.assertEqual(self.gone(), {first: True, second: False})

    def test_let_in_first_then_removal_closes_the_look(self):
        """Removal waits while temporary support access is opening, then ends that access because its request is closed, carries out removal, and removes only the selected one of two posts."""
        other = self.other_request()
        first, second = self.two_posts()
        hit, go, p, q = Event(), Event(), [], []
        real = support_look._settle

        def pause(request, at):
            if request.pk == other.pk and not hit.is_set():
                hit.set()
                self.assertTrue(go.wait(15))
            return real(request, at)

        with patch.object(support_look, "_settle", pause), ThreadPoolExecutor(2) as pool:
            opening = lock_worker(pool, q, lambda: support_look.let_in(self.officer, other, key=uuid4()))
            try:
                self.assertTrue(hit.wait(15))
                pressing = lock_worker(pool, p, lambda: self.carry_out([first]))
                assert_blocked(p, q, pressing)
            finally:
                go.set()
            look = opening.result(10)
            pressing.result(10)
        look.refresh_from_db()
        self.assertEqual(look.ended_why, support_look.Ended.REQUEST_CLOSED)
        self.assertEqual(removal.state(self.held), removal.CARRIED_OUT)
        self.assertEqual(self.gone(), {first: True, second: False})

    def page(self, data=None):
        circle = models.Circle.objects.filter(parent_organism=self.organisation).first()
        here = reverse("support_team_request", args=[self.organisation.organism_id, circle.circle_uuid, self.held.request_uuid])
        with patch.object(support, "one_for_team", lambda *a: self.held), patch.object(removal_pages, "_check_code"), \
                patch.object(support, "team_name", lambda found: support.PRIVACY_HOME), \
                patch("core.support_pages._team", lambda *a: circle):
            me = signed_in(self.officer)
            return me.get(here) if data is None else me.post(here, data)

    def test_the_page_shows_the_ticked_posts_and_sends_what_it_showed(self):
        """2. The Privacy Coordinator reads which posts go, beside the press. A page drawn before a change is refused, and
        comes back with the posts that are ticked now."""
        import re
        first, second = self.two_posts()
        sent = lambda page: re.findall(r'name="selected" value="([^"]+)"', page.content.decode())
        shown = self.page()
        self.assertEqual(sent(shown), [str(first)])
        self.assertContains(shown, "The ticked posts, whose words go")
        removal.tick_posts(self.officer, self.held, [second], shown=[first, second])
        form = {"act": "press", "number": self.held.number, "password": press.PASSWORD, "code": "000000"}
        for posted in ({"selection": "shown", "selected": sent(shown)}, {}):
            refused = self.page(form | posted)
            self.assertContains(refused, "The ticked posts have changed since this page was drawn.", status_code=400)
            self.assertEqual(sent(refused), [str(second)])
            self.assertEqual(self.gone(), {first: False, second: False})
        self.assertEqual(self.page(form | {"selection": "shown", "selected": sent(refused)}).status_code, 302)
        self.assertEqual(self.gone(), {first: False, second: True})

    def test_without_a_confirmed_address_no_page_promises_an_email(self):
        """5. Neither person is promised what cannot be sent, and the Privacy Coordinator reads that none was."""
        self.held = self.granted_request(self.asker, self.officer)
        self.assertFalse(support.has_address(self.asker))
        me = signed_in(self.asker)
        for page in (me.get(reverse("support_request", args=[self.held.request_uuid])),):
            self.assertContains(page, "You have no confirmed email address, so INTEVIA can send you no email about this.")
            self.assertNotContains(page, "INTEVIA emails you when it has decided")
        self.leave()
        page = self.page()
        self.assertContains(page, "No email is sent: they have no confirmed email address")
        self.assertContains(page, "They have no confirmed email address, so no email tells them.")
        self.assertNotContains(page, "One last email, to the address they had")
        mail.outbox.clear()
        done = self.page({"act": "press", "number": self.held.number, "password": press.PASSWORD, "code": "0", "selection": "shown"})
        self.assertTrue(done["Location"].endswith("?unsent=1&record=unsent"))
        self.assertEqual(mail.outbox, [])

    def test_with_a_confirmed_address_one_is_sent_and_never_called_delivered(self):
        """5. The page says that INTEVIA cannot tell whether it arrives."""
        from email_foundation.models import AddressRecord
        AddressRecord.objects.update_or_create(identity=self.asker, defaults={
            "verified_address": "sam@example.invalid", "verified_at": support._now()})
        self.held = self.granted_request(self.asker, self.officer)
        self.assertContains(signed_in(self.asker).get(reverse("support_request", args=[self.held.request_uuid])),
                            "INTEVIA emails you once more when your data has been removed.")
        self.leave()
        self.assertContains(self.page(), "One last email, to the address they had, is handed over for sending. "
                            "INTEVIA cannot tell whether it is sent, or whether it arrives.")
        mail.outbox.clear()
        done = self.page({"act": "press", "number": self.held.number, "password": press.PASSWORD, "code": "0", "selection": "shown"})
        self.assertTrue(done["Location"].endswith("?done=1&record=unsent"))
        self.assertEqual([message.to for message in mail.outbox], [["sam@example.invalid"]])
        self.assertIn("INTEVIA cannot tell whether it was sent, or whether it arrived.", removal_pages.F6_NOTICES["done"])

    def test_a_press_stopped_by_any_fault_is_a_sentence(self):
        """Owed 6. Before the end nothing was removed. After it, the page does not say so."""
        first, _ = self.two_posts()
        form = {"act": "press", "number": self.held.number, "password": press.PASSWORD, "code": "0", "selection": "shown", "selected": [str(first)]}
        with patch.object(removal_press, "_support_words", side_effect=RuntimeError("x")):
            self.assertContains(self.page(form), removal_pages.NOT_CARRIED_OUT, status_code=400)
        self.assertEqual(removal.state(self.held), removal.GRANTED)
        real = removal_press.carry_out

        def and_then(*args, **more):
            real(*args, **more)
            raise RuntimeError("after the end")
        with patch.object(removal_press, "carry_out", and_then):
            page = self.page(form)
        self.assertContains(page, "data has been removed, and something went wrong just after.", status_code=400)
        self.assertNotContains(page, "Nothing was removed", status_code=400)
