"""Release 3 repaired (direction 236): what the first Advisor's reading broke, each held by a test that failed before."""
import re
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from core import models, removal, removal_press, support
from src.intevia.services import cq, cq_reads, discussion, person_names
from src.intevia.services import organism_application_service as gateway
from tests import test_application_notice_delivery as applications
from tests import test_removal_press as press
from tests import test_removal_states as states
from tests import test_special_circle_join as joins
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_ballot_reads import open_board_vote

PASSWORD = press.PASSWORD


def standing(organisation, person):
    return discussion._rows("SELECT public.disc_member_state(%s,%s,public.intevia_clock_statement()) AS s",
                            [organisation.pk, person.pk])[0]["s"]


def named_as(person, name):
    models.Identity.objects.filter(pk=person.pk).update(display_name=name)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s", [name, person.pk])
    person.refresh_from_db()


class Office(TransactionTestCase):
    """One person holds the office of Privacy Coordinator, and nobody on a team is emailed."""

    def office(self, officer):
        for name, stand_in in (("is_privacy_coordinator", lambda identity: identity.pk == officer.pk),
                               ("privacy_coordinators", lambda *a: [officer.pk]), ("tell_team", lambda *a, **k: None)):
            patched = patch.object(support, name, stand_in)
            patched.start()
            self.addCleanup(patched.stop)
        for person in (officer,):
            person.credential.set_password(PASSWORD)
            person.credential.save(update_fields=["password"])
            person.refresh_from_db()

    def granted_request(self, person, officer):
        held = support.ask_removal(person, key=uuid4())
        at = support._now()
        models.RemovalStep.objects.create(request=held, step="GRANTED", at=at, by=officer)
        return held

    def press(self, officer, held):
        return removal_press.carry_out(officer, held, number=held.number, password=PASSWORD)


class EveryStandingTests(TransactionTestCase):
    setUp = states.RemovalStateTests.setUp
    ready = press.RemovalPressTests.ready
    granted = press.RemovalPressTests.granted

    def test_every_standing_that_is_membership_stops_the_press_and_both_pages_say_so(self):
        """S1. On probation, suspended or restricted, a person is still a member. The press refuses. A suspended or
        restricted person is told that they cannot leave by themselves, and who can act."""
        checks = self.granted()
        me, own = signed_in(self.asker), reverse("support_request", args=[self.request.request_uuid])
        leave = reverse("organisation_leave", args=[self.organisation.organism_id])
        name = removal.named(self.organisation)
        for state in ("PROBATIONARY", "SUSPENDED", "RESTRICTED"):
            with self.subTest(state=state):
                fixture_membership_state(self.organisation, self.privacy, self.asker, state)
                self.assertEqual(standing(self.organisation, self.asker), state)
                with self.assertRaisesMessage(support.Refused, "is still a member of " + name):
                    removal_press.carry_out(self.privacy, self.request, **checks)
                self.assertEqual([(row["active"], row["can_leave"]) for row in removal.memberships(self.asker)],
                                 [(True, state == "PROBATIONARY")])
                page = me.get(own)
                self.assertNotContains(page, "You have left")
                if state == "PROBATIONARY":
                    self.assertContains(page, leave)
                    self.assertContains(page, "You are a member on probation.")
                else:
                    self.assertNotContains(page, leave)
                    self.assertContains(page, "you cannot leave by yourself while it")
                    self.assertContains(page, f"Ask an Organisation Coordinator of {name} to act on it")
                    self.assertNotContains(page, "You can leave from here.")
                team = self.team_page().content.decode()
                self.assertIn("disabled", re.search(r'<button class="button danger"[^>]*>Remove this person', team).group(0))
                self.assertNotIn("<dd>Left.</dd>", team)
                self.assertEqual("cannot leave by themselves" in team, state != "PROBATIONARY")
        self.assertEqual(removal.state(self.request), removal.GRANTED, "Nothing was removed.")

    def team_page(self, data=None, page=""):
        here = reverse("support_team_request", args=[self.organisation.organism_id, self.circle.circle_uuid,
                                                     self.request.request_uuid]) + page
        with patch.object(support, "one_for_team", lambda *a: self.request), \
                patch.object(support, "team_name", lambda found: support.PRIVACY_HOME), \
                patch("core.support_pages._team", lambda *a: self.circle):
            me = signed_in(self.privacy)
            return me.get(here) if data is None else me.post(here, data)

    def test_saving_a_page_of_ticks_leaves_the_other_pages_as_they_were(self):
        """S4. Only the posts a page showed can change. The count beside the button counts every page."""
        self.ready()
        rows = [{"post_uuid": uuid4(), "at": support._now(), "organisation": self.organisation.pk, "post_number": 1,
                 "permanent": False, "put_forward": False, "already_gone": False} for _ in range(25)]
        for row in rows:
            models.RemovalPostOpened.objects.create(request=self.request, post_uuid=row["post_uuid"], at=support._now(), by=self.privacy)
        with patch.object(removal, "posts", lambda person: rows):
            on = {number: re.findall(r'name="go" value="([^"]+)"', self.team_page(page=f"?page={number}").content.decode())
                  for number in (1, 2)}
            save = lambda number, *go: self.team_page({"act": "ticks", "go": list(go), "shown": on[number]})
            save(1, on[1][0])
            save(2, on[2][0])
            self.assertEqual({str(post) for post in removal.ticked_posts(self.request)}, {on[1][0], on[2][0]})
            shown = self.team_page()
            self.assertContains(shown, "2 posts are ticked now, counting every page of this list.")
            self.assertEqual(re.findall(r'name="shown" value="([^"]+)"', shown.content.decode()), on[1],
                             "The page itself sends the posts it showed.")
            save(1)
            self.assertEqual([str(post) for post in removal.ticked_posts(self.request)], [on[2][0]], "A tick can be taken back.")

    def test_a_post_that_cannot_go_gives_its_own_reason(self):
        """Ruling ADZ. Words that were put forward for a vote say so. Words recorded before texts were locked are in the
        permanent record, and still say that. A post that can go has a box and neither sentence."""
        self.ready()
        rows = [{"post_uuid": uuid4(), "at": support._now(), "organisation": self.organisation.pk, "post_number": 1,
                 "permanent": permanent, "put_forward": forward, "already_gone": False}
                for permanent, forward in ((True, True), (True, False), (False, False))]
        for row in rows:
            models.RemovalPostOpened.objects.create(request=self.request, post_uuid=row["post_uuid"], at=support._now(), by=self.privacy)
        with patch.object(removal, "posts", lambda person: rows):
            page = self.team_page().content.decode()
        self.assertEqual(re.findall(r'<p class="meta">(These words [^<]+)</p>|name="go" value="([^"]+)"', page), [
            ("These words were put forward for a vote, and cannot go.", ""),
            ("These words are in the permanent record, and cannot go.", ""), ("", str(rows[2]["post_uuid"]))])

    def test_the_form_offers_two_decisions_and_asks_what_is_kept_and_why(self):
        """Direction 345, points 1 and 2. A refusal from his own page takes both sentences. With one alone the page says what is missing."""
        self.ready()
        page = self.team_page()
        self.assertNotContains(page, "Granted in part")
        self.assertEqual(re.findall(r'<option value="([A-Z_]*)"', page.content.decode()),
                         ["", "GRANTED", "REFUSED", "", "LEGAL_CLAIM", "LAW_ASKS", "OTHER"])
        form = {"act": "decide", "outcome": "REFUSED", "ground": "LAW_ASKS"}
        self.assertContains(self.team_page(form), "A refusal says what INTEVIA must keep, in one sentence, and why.", status_code=400)
        self.assertEqual(self.team_page(form | {"kept": "One letter."}).status_code, 302)
        self.assertEqual(removal.refusal(self.request),
                         ["It must keep this: One letter.", "The reason is that the law asks INTEVIA to keep it."])

    def test_a_refusal_gives_its_reason_and_both_can_still_write(self):
        """Owed 1. The person reads why, and can answer it; the Privacy Coordinator can answer them."""
        self.ready()
        with patch.object(support, "_tell") as told:
            removal.decide(self.privacy, self.request, removal.REFUSED, [(removal.Ground.OTHER, None, "A court has asked for it.")],
                           kept="One letter.")
        self.assertEqual([call.args[0].pk for call in told.call_args_list], [self.asker.pk], "Owed 2: they are emailed.")
        self.assertNotIn("court", str(told.call_args_list), "The email says neither what nor why.")
        me, own = signed_in(self.asker), reverse("support_request", args=[self.request.request_uuid])
        self.assertContains(me.get(own), "INTEVIA gave this reason: A court has asked for it.")
        self.assertEqual(me.post(own, {"key": str(uuid4()), "words": "That case has ended."}).status_code, 302)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, "CLOSED")
        with patch.object(support, "may_work", lambda *a: True), patch.object(support, "_tell"):
            support.reply(self.privacy, self.request, key=uuid4(), words="Then ask again, and we will look.")
        page = me.get(own)
        self.assertContains(page, "That case has ended.")
        self.assertContains(page, "Then ask again, and we will look.")
        removal.support.ask_removal(self.asker, key=uuid4())  # A refusal does not stop a new request.

    def test_a_request_withdrawn_or_not_theirs_takes_no_more_words(self):
        """A person cannot add words to their withdrawn request."""
        removal.withdraw(self.asker, self.request)
        with self.assertRaisesMessage(support.Refused, "This request is closed"):
            support.add(self.asker, self.request, key=uuid4(), words="More.")

    def test_another_person_cannot_add_to_the_request(self):
        """The fixture Privacy Coordinator cannot add words as the requester to another person's open request."""
        self.assertNotEqual(self.asker.pk, self.privacy.pk)
        self.assertTrue(support.is_privacy_coordinator(self.privacy))
        self.request.refresh_from_db()
        self.assertTrue(support.can_write(self.request))
        key = uuid4()
        support.add(self.asker, self.request, key=key, words="My own words.")
        self.assertTrue(models.SupportMessage.objects.filter(request=self.request, message_uuid=key,
                                                              author=self.asker, words="My own words.").exists())
        before = list(models.SupportRequest.objects.filter(pk=self.request.pk).values())
        messages = list(models.SupportMessage.objects.filter(request=self.request).order_by("pk").values())
        with self.assertRaisesMessage(support.Refused, "This request is closed"):
            support.add(self.privacy, self.request, key=uuid4(), words="Someone else's words.")
        self.assertEqual(list(models.SupportRequest.objects.filter(pk=self.request.pk).values()), before)
        self.assertEqual(list(models.SupportMessage.objects.filter(request=self.request).order_by("pk").values()), messages)

    def test_the_pages_say_only_what_is_true(self):
        """Owed 3, 4 and 5."""
        self.ready()
        with patch.object(removal, "held", lambda person, keys: dict.fromkeys(keys, 1)):  # Somebody who has one of each.
            page = signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
        self.assertNotContains(page, "Nowhere else in INTEVIA shows your name.")
        for line in ("A Library document you published keeps your name as its author.",
                     "Your answers on applications to join an organisation stay with that organisation, without your name.",
                     "The words you wrote when you asked to join a Circle stay, without your name.",
                     "The name you gave a constitution file you added stays with that file."):
            self.assertContains(page, line)
        team = self.team_page()
        self.assertNotContains(team, "nothing is kept of it but that it was closed")
        self.assertContains(team, "What was written on this request stays with it.")


class ThePressTests(TransactionTestCase):
    setUp = states.RemovalStateTests.setUp
    ready = press.RemovalPressTests.ready
    granted = press.RemovalPressTests.granted
    leave = press.RemovalPressTests.leave

    def test_the_last_email_goes_to_the_address_before_it_is_blanked(self):
        """Owed 2. They can no longer sign in to read that it is done, so they are told where they can read it."""
        from types import SimpleNamespace
        checks = self.granted()
        self.leave()
        with patch("core.accounts.address.confirmed_record", lambda person: SimpleNamespace(verified_address="sam@example.org")), \
                patch("email_foundation.mail.send") as sent:
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual([call.args[0] for call in sent.call_args_list], ["sam@example.org"])
        self.assertIn("Your personal data was removed from INTEVIA on", sent.call_args.args[2])

    def test_their_other_requests_close_and_a_look_for_one_ends(self):
        """Owed 9. Nobody is left to answer, so no request of theirs waits on the team's list."""
        checks = self.granted()
        self.leave()
        other = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="A question", words="Words.")
        removal_press.carry_out(self.privacy, self.request, **checks)
        other.refresh_from_db()
        self.assertEqual(other.status, "CLOSED")
        self.assertIn("Closed: the person who sent it has had their data removed", [row.why for row in other.moves.all()])
        self.assertIn("1 waiting other request to INTEVIA was closed because of it.", removal.closed_with(self.request))

    def test_an_account_that_is_not_active_gets_words_and_no_error_page(self):
        """Owed 7. With nothing private to remove the press goes on. With a Reading List it says why it cannot."""
        checks = self.granted()
        self.leave()
        type(self.asker.credential).objects.filter(pk=self.asker.credential_id).update(is_active=False)
        with patch.object(models.ReadingListEntry.objects, "filter", return_value=models.Identity.objects.all()):
            with self.assertRaisesMessage(support.Refused, "This person's account is not active"):
                removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(removal.state(self.request), removal.GRANTED)
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(removal.state(self.request), removal.CARRIED_OUT)

    def test_a_database_refusal_in_the_press_is_a_sentence(self):
        """Owed 7. Whatever the database refuses, the Privacy Coordinator reads a sentence and nothing is changed."""
        from django.db import DatabaseError
        from django.http import QueryDict
        from core import removal_pages
        checks = QueryDict(mutable=True)
        checks.update(self.granted() | {"selection": "shown"})
        with patch.object(removal_pages, "_check_code"), patch.object(removal_press, "carry_out", side_effect=DatabaseError("x")):
            with self.assertRaisesMessage(support.Refused, "This could not be carried out just now. Nothing was removed."):
                removal_pages._press(self.privacy, self.request, checks)


class WaitingApplicationTests(Office):
    _start = applications.ApplicationNoticeTests._start
    _new_person = applications.ApplicationNoticeTests._new_person
    _fields = applications.ApplicationNoticeTests._fields
    _submission = applications.ApplicationNoticeTests._submission
    _claim = applications.ApplicationNoticeTests._claim

    def accept(self, key):
        return self.service.decide_application(gateway.DecideApplicationCommand(
            **self._fields(self.founder), application_uuid=key, outcome="ACCEPT"))

    def test_the_press_withdraws_a_waiting_application_and_says_why(self):
        """S2. The application closes by main's own withdrawal, whose record names the removal request."""
        self._start()
        self.office(self.founder)
        key = self.service.submit_application(self._submission(self.person)).application_uuid
        held = self.granted_request(self.person, self.founder)
        self.press(self.founder, held)
        self.assertEqual(removal.state(held), removal.CARRIED_OUT)
        event = models.ApplicationLineageEvent.objects.get(application_lineage__application__application_uuid=key,
                                                           resulting_state="WITHDRAWN")
        self.assertEqual(event.request_reference, f"removal:{held.number}")
        self.assertEqual([(row.kind, row.closed_uuid) for row in models.RemovalClosed.objects.filter(request=held)],
                         [("APPLICATION", key)])
        self.assertIn("1 waiting application to join an organisation was closed because of it.",
                      str(removal.path(held, for_person=False)))
        with self.assertRaises((gateway.S015ApplicationError, gateway.S015AuthorityDenied)):
            self._claim(key)
        self.assertNotIn(standing(self.owner, self.person), removal.MEMBER)

    def test_main_accepts_nobody_whose_data_has_been_removed(self):
        """S2. Held where the membership is made: an application that somehow still waits makes nobody a member."""
        self._start()
        self.office(self.founder)
        key = self.service.submit_application(self._submission(self.person)).application_uuid
        held = self.granted_request(self.person, self.founder)
        done = {"held": held, "person": self.person, "at": support._now(), "reading": 0, "notes": 0, "authenticator": 0,
                "sessions": 0, "waiting_email": removal_press._email(self.person)}
        with transaction.atomic():
            removal_press.second_half(self.founder, done)
        self._claim(key)
        with self.assertRaisesMessage(gateway.S015ApplicationRefused, "This person's data has been removed from INTEVIA"):
            self.accept(key)
        self.assertNotIn(standing(self.owner, self.person), removal.MEMBER)

    def test_two_waiting_applications_close_whichever_organisation_was_asked_first(self):
        """Finding 275. Main takes the organisations' locks in one order. Two applications made in the other order
        stopped every press for that person."""
        from tests.test_law_acts import ordinary_birth
        for descending in (True, False):
            with self.subTest(descending=descending):
                self._start()
                self.office(self.founder)
                owners = sorted([self.owner, ordinary_birth(offering_choice="FREE")[0]],
                                key=lambda lo: lo.organism_id, reverse=descending)
                keys = []
                for owner in owners:
                    self.owner = owner
                    keys.append(self.service.submit_application(self._submission(self.person)).application_uuid)
                held = self.granted_request(self.person, self.founder)
                self.press(self.founder, held)
                self.assertEqual(removal.state(held), removal.CARRIED_OUT)
                self.assertEqual(set(models.RemovalClosed.objects.filter(request=held, kind="APPLICATION")
                                     .values_list("closed_uuid", flat=True)), set(keys))


class WaitingCircleRequestTests(Office):
    leave = press.RemovalPressTests.leave

    def test_waiting_requests_to_a_circle_close_and_leave_its_list(self):
        """S2. An ordinary Circle's request is withdrawn by main's own answer. Main takes no answer for a Circle with a
        set task once the person has left; there the removal's own row closes it. Neither list shows it again."""
        from src.intevia.services import circle_applications, circle_commands
        from tests import test_circle_vacancy_episode as vacancy
        from tests.test_law_acts import add_member
        formed, circle = vacancy.form_with_members()
        ordinary = add_member(formed.lo)
        cases = [(formed.lo, formed.fx.founder_member.identity, circle, ordinary, joins.application(formed.lo, circle, ordinary))]
        lo, officer, special, person, args = joins.journey("FINANCE")
        cases.append((lo, officer, special, person, args))
        for owner, founder, where, person, args in cases:
            with self.subTest(kind=where.kind):
                self.office(founder)
                asked = circle_commands.request_place(**args)
                self.asker, self.organisation = person, owner
                # Someone who left before 29 December 2026: today's departure closes such a request itself.
                with patch("src.intevia.services.circle_commands.close_departing_requests"):
                    self.leave()
                held = self.granted_request(person, founder)
                scope = type("Scope", (), {"circle": where.pk})()
                self.assertEqual(circle_applications._requests(scope).filter(answer=None).count(), 1, "It waits before the press.")
                self.press(founder, held)
                self.assertEqual(circle_applications._requests(scope).filter(answer=None).count(), 0, "Nobody is asked to answer it.")
                self.assertEqual([(row.kind, row.closed_uuid) for row in models.RemovalClosed.objects.filter(request=held)],
                                 [("CIRCLE_REQUEST", asked.request_uuid)])
                self.assertEqual(models.CircleAdmissionDecision.objects.filter(request=asked, outcome="WITHDRAWN").exists(),
                                 where.kind == "GENERIC")


class BoardVoteTests(Office):
    def test_a_boards_own_vote_keeps_a_past_trustees_name(self):
        """S3, ruling WX1. The Board's record of its votes keeps the name, open and closed."""
        case = open_board_vote()
        officer, who = case.people[0], case.people[-1]
        self.office(officer)
        named_as(who, "Sam Trustee")
        opened = cq_reads.vote_status(**case.scope)
        held = self.granted_request(who, officer)
        cut = {"held": held, "person": who, "at": support._now()}
        for person in case.people:
            cq.answer(**(case.scope | {"credential": person.credential}), ballot_uuid=opened["ballot"], choice="QUALIFIED",
                      request_uuid=uuid4())
        status = cq_reads.vote_status(**case.scope)
        tally = lambda: str(cq_reads.result_post(**case.scope, result_uuid=status["result_uuid"], detail=True)["tally"]["names"])
        self.assertIn("Sam Trustee", tally())
        with transaction.atomic():
            removal_press.second_half(officer, cut)
        self.assertEqual(person_names.shown(who), "Former member")
        self.assertIn("Sam Trustee", tally())
        self.assertNotIn("Former member", tally())
        self.assertContains(signed_in(officer).get(case.url), "Sam Trustee")
        # Where the name was not kept, because showing it is a danger, the vote reads Former member.
        models.KeptName.objects.all().delete()
        self.assertIn("Former member", tally())

    def test_a_vote_still_open_keeps_it_too(self):
        """After keeping the trustee's name for the removal request and deleting the identity lookup, the open Board vote's participation list still includes that name."""
        case = open_board_vote()
        officer, who = case.people[0], case.people[-1]
        self.office(officer)
        named_as(who, "Sam Trustee")
        held = self.granted_request(who, officer)
        removal_press._kept_names(held, who, support._now())
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [who.pk])
        names = [row["name"] for row in cq_reads.vote_status(**case.scope)["participation"]]
        self.assertIn("Sam Trustee", names)
