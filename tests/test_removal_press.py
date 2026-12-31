"""Removing a person's data, the press (direction 178, boxes 2 and 3)."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase

from core import models, removal, removal_pages, removal_press, support
from tests import test_removal_states as states

PASSWORD = "a test value, not a secret"


def list_in_sql(home):
    """The list as the off-site copy writes it: ops/backup/removals_list.sql, as psql would run it for this place."""
    from pathlib import Path

    from django.conf import settings
    from django.db import connection

    from intevia.fly_database import FIRST_HOME
    text = (Path(settings.BASE_DIR) / "ops/backup/removals_list.sql").read_text(encoding="utf-8")
    for name, value in (("home", home), ("first", FIRST_HOME)):
        text = text.replace(f":'{name}'", f"'{value}'")
    with connection.cursor() as cursor:
        cursor.execute(text)
        said = "".join(row[0] + "\n" for row in cursor.fetchall())
    return said


def read_it(request):
    """The person has opened the decision. No email can reach them, and the press waits for that (direction 304)."""
    from core import removal_decision
    removal_decision.seen(request)


class RemovalPressTests(TransactionTestCase):
    setUp = states.RemovalStateTests.setUp

    def ready(self):
        officer = self.privacy.credential
        officer.set_password(PASSWORD)
        officer.save(update_fields=["password"])
        self.privacy.refresh_from_db()
        removal.waive(self.asker, self.request, password=PASSWORD)
        return dict(number=self.request.number, password=PASSWORD)

    def granted(self):
        checks = self.ready()
        removal.decide(self.privacy, self.request, removal.GRANTED)
        read_it(self.request)
        return checks

    def test_the_double_check_and_a_request_not_yet_granted(self):
        """He types the request's number and his own password. A request that is not granted cannot be carried out."""
        checks = self.ready()
        with self.assertRaisesMessage(support.Refused, "has not been granted"):
            removal_press.carry_out(self.privacy, self.request, **checks)
        removal.decide(self.privacy, self.request, removal.GRANTED)
        with self.assertRaisesMessage(support.Refused, "not this request's number"):
            removal_press.carry_out(self.privacy, self.request, **(checks | {"number": "0000-0000"}))
        with self.assertRaisesMessage(support.Refused, "not your password"):
            removal_press.carry_out(self.privacy, self.request, **(checks | {"password": "another value"}))
        with self.assertRaisesMessage(support.Refused, "Only the INTEVIA Privacy Coordinator"):
            removal_press.carry_out(self.asker, self.request, **checks)

    def test_a_person_who_is_still_a_member_is_named_and_nothing_is_changed(self):
        """Main lets only the member leave. The press refuses, names the organisation, and removes nothing."""
        checks = self.granted()
        with self.assertRaises(support.Refused) as refused:
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertIn("is still a member of " + removal.named(self.organisation), str(refused.exception))
        self.assertIn("Nothing was changed.", str(refused.exception))
        self.assertEqual(removal.state(self.request), removal.GRANTED)
        self.asker.refresh_from_db()
        self.assertTrue(self.asker.credential.has_usable_password())

    def leave(self):
        """The person leaves their organisation themselves, by main's own command, as its page does."""
        from src.intevia.services import organism_membership_service as memberships
        from src.intevia.services.clock import database_now
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        from src.intevia.services.organism_authority import S015Authority

        membership = models.OrganismMembership.objects.get(identity=self.asker, living_organism=self.organisation)
        key, at = uuid4().hex, database_now()
        memberships.OrganismMembershipService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now,
        ).leave_organism(memberships.LeaveOrganismCommand(
            credential=self.asker.credential, membership_uuid=membership.membership_uuid, reason_class="VOLUNTARY",
            confirmed=True, occurred_at=at, effective_at=at, request_reference="leave:" + key, idempotency_key=key))

    def test_the_press_removes_the_person_and_a_second_press_is_told_so(self):
        """TO8. After the person has left, one press: no name, no username, no way to sign in, and the request says
        carried out. Pressed again it changes nothing and says when it was done."""
        from src.intevia.services import discussion
        from src.intevia.services.person_names import shown_name_sql

        checks = self.granted()
        was = self.asker.canonical_username
        discussion._rows("""
            INSERT INTO public.core_homenotice(recipient_id,kind,record_id,happened_at,opened_at)
            VALUES (%s,'privacy',1,public.intevia_clock_statement(),NULL),
                   (%s,'privacy',2,public.intevia_clock_statement(),public.intevia_clock_statement())
        """, [self.asker.pk, self.asker.pk])
        self.leave()
        asked = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="My address has changed",
                            words="I have moved to 4 Mill Lane.")
        done = removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(removal.state(self.request), removal.CARRIED_OUT)
        self.assertFalse(discussion._rows("SELECT id FROM public.core_homenotice WHERE recipient_id=%s", [self.asker.pk]))
        # WX3: what the person wrote to Support goes too. The request stays, with its number.
        asked.refresh_from_db()
        self.assertEqual((asked.about, [line.words for line in asked.messages.filter(author=self.asker)]),
                         ("Subject removed", ["This text was removed."]))
        self.assertGreaterEqual(done["support_messages_emptied"], 1)
        person = models.Identity.objects.select_related("credential").get(pk=self.asker.pk)
        self.assertEqual((person.display_name, person.access_state, person.credential.email,
                          person.credential.is_active, person.credential.has_usable_password()),
                         ("", "deactivated", "", False, False))
        self.assertTrue(person.canonical_username.startswith("removed-"))
        self.assertNotEqual(person.canonical_username, was)
        shown = discussion._rows(f"SELECT {shown_name_sql('i.id')} AS name FROM public.core_identity i WHERE i.id=%s",
                                 [person.pk])[0]["name"]
        self.assertEqual(shown, "Former member")
        from src.intevia.services.person_names import former_or_sql
        own_way = discussion._rows(
            f"SELECT i.id, {former_or_sql('i.id', 'i.canonical_username')} AS name FROM public.core_identity i "
            "WHERE i.id = ANY(%s) ORDER BY i.id", [[person.pk, self.privacy.pk]])
        names = {row["id"]: row["name"] for row in own_way}
        self.assertEqual(names[person.pk], "Former member", "A reader with its own way to a name never shows the replaced username.")
        self.assertEqual(names[self.privacy.pk], self.privacy.canonical_username)
        self.assertEqual(models.RetiredUsername.objects.count(), 1)
        self.assertNotIn(was, models.RetiredUsername.objects.get().fingerprint)
        self.assertEqual(done["kept_names"], 0)
        with self.assertRaisesMessage(support.Refused, "Already carried out on"):
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(models.RemovalStep.objects.filter(step="CARRIED_OUT").count(), 1)
        self.assertIn("Your personal data was removed on", removal.for_the_person(self.request)[0])

    def test_a_reply_stays_with_the_person_who_asked_when_its_writer_is_removed(self):
        """Ruling ADD1. What somebody wrote as Support on another person's request stays, without their name. What they
        wrote on their own request goes, and the report, the press and their own page say the same of both."""
        from tests.s015_0021_support import create_test_identity
        other = create_test_identity(username="somebody.else")
        asked = support.ask(other, key=uuid4(), kind="QUESTION", about="A made-up question", words="How do I vote?")
        support.ask(self.asker, key=uuid4(), kind="QUESTION", about="My own question", words="My own words.")
        with patch.object(support, "may_work", return_value=True):
            support.reply(self.asker, asked, key=uuid4(), words="Press Vote on the Topic.")
        checks = self.granted()
        self.leave()
        line = "What you wrote for INTEVIA on other people's requests stays, without your name."
        before, theirs = (removal_pages.stays(person, boards=False) for person in (self.asker, other))
        counted = {row["key"]: row["count"] for row in removal.report(self.asker)["places"]}
        done = removal_press.carry_out(self.privacy, self.request, **checks)
        reply = support.said(asked, other)[-1]
        self.assertEqual((reply["paragraphs"], reply["who"]), (["Press Vote on the Topic."], "Former member, INTEVIA Support"))
        self.assertEqual((counted["support"], counted["replies"]), (done["support_messages_emptied"], 1))
        self.assertEqual((line in before, line in theirs), (True, False))
        self.assertIn(line.replace("stays", "was kept"), removal_pages.stays(self.asker, boards=False, done=True, request=self.request))

    def test_a_removed_person_reads_former_member_and_a_kept_name_shows_on_its_own_board_alone(self):
        """F4 and WX1. Every reader asks one helper. A removed person is "Former member"; a Board they sat on keeps
        their name by rule, with no ground and no decision, and no other place names them."""
        from src.intevia.services import person_names

        name = self.asker.display_name or "A member"
        models.Identity.objects.filter(pk=self.asker.pk).update(display_name=name)
        self.assertNotEqual(person_names.shown(self.asker), "Former member")
        checks = self.ready()
        self.leave()
        with patch.object(removal, "boards", lambda person: [{"organisation": self.organisation}]):
            with self.assertRaisesMessage(support.Refused, "stays by rule and needs no ground"):
                removal.decide(self.privacy, self.request, removal.GRANTED,
                               [(removal.Ground.PAST_TRUSTEE, self.organisation, "")])
            removal.decide(self.privacy, self.request, removal.GRANTED)
            read_it(self.request)
            self.assertIn("Some records stay, such as what you did as a trustee.", removal.for_the_person(self.request))
            done = removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(done["kept_names"], 1)
        self.assertIn("The Privacy Coordinator will tell you which.", removal.for_the_person(self.request))
        self.assertEqual(person_names.shown(self.asker), "Former member")
        self.assertEqual(person_names.shown(self.asker, board=self.organisation.pk), name)
        self.assertEqual(person_names.shown(self.asker, board=self.organisation.pk + 1000), "Former member")
        self.assertIsNotNone(person_names.removed_on(self.asker))
        from src.intevia.services import discussion
        on_record = discussion._rows(
            "SELECT " + person_names.board_name_or_sql("i.id", "%(here)s", "'someone else'") + " AS here, "
            + person_names.board_name_or_sql("i.id", "%(elsewhere)s", "'someone else'") + " AS elsewhere "
            "FROM public.core_identity i WHERE i.id=%(person)s",
            {"here": self.organisation.pk, "elsewhere": self.organisation.pk + 1000, "person": self.asker.pk})[0]
        self.assertEqual((on_record["here"], on_record["elsewhere"]), (name, "Former member"),
                         "An office's own record names a past trustee whose name was kept, on that Board alone.")

    def test_a_name_comes_off_a_boards_record_where_showing_it_puts_the_person_in_danger(self):
        """WX1, the one exception. The Privacy Coordinator decides it, for one Board, and the press keeps no name there."""
        from src.intevia.services import person_names

        models.Identity.objects.filter(pk=self.asker.pk).update(display_name=self.asker.display_name or "A member")
        checks = self.ready()
        self.leave()
        with patch.object(removal, "boards", lambda person: [{"organisation": self.organisation}]):
            removal.decide(self.privacy, self.request, removal.GRANTED,
                           [(removal.Ground.NAME_OFF_DANGER, self.organisation, "")])
            read_it(self.request)
            self.assertNotIn("Some records stay, such as what you did as a trustee.", removal.for_the_person(self.request))
            done = removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual((done["kept_names"], models.KeptName.objects.count()), (0, 0))
        self.assertEqual(person_names.shown(self.asker, board=self.organisation.pk), "Former member")

    def test_the_privacy_coordinator_decides_and_presses_from_his_own_page(self):
        """F6 (direction 197, box 3). On his page he reads the request with no word of any post, replies, decides,
        and presses. A wrong authenticator code changes nothing, and is checked before anything is removed."""
        from django.urls import reverse
        from core.accounts.second_step import service
        from tests.test_uc1_office_page import signed_in
        checks = self.ready()
        patched = patch.object(support, "one_for_team", lambda me, found, uuid: self.request if me.pk == self.privacy.pk else None)
        patched.start(); self.addCleanup(patched.stop)
        patched = patch.object(support, "team_name", lambda found: support.PRIVACY_HOME)
        patched.start(); self.addCleanup(patched.stop)
        org, where = self.organisation.organism_id, self.circle.circle_uuid
        here = reverse("support_team_request", args=[org, where, self.request.request_uuid])
        with patch("core.support_pages._team", lambda request, org, circle: self.circle):
            officer = signed_in(self.privacy)
            page = officer.get(here)
            self.assertContains(page, "Remove a person")
            self.assertContains(page, "They have written no post.")
            self.assertContains(page, "They must leave before their data can be removed.")
            self.assertEqual(signed_in(self.asker).get(here).status_code, 404)
            self.assertEqual(officer.post(here, {"act": "decide", "outcome": "GRANTED"})["Location"], here + "?decided=1")
            self.assertEqual(removal.state(self.request), removal.GRANTED)
            self.assertContains(officer.get(here), "The press stays shut until they have.")
            self.leave()
            # No email can reach them, so the press also waits until they have opened the decision (direction 304).
            self.assertContains(officer.get(here), "No email can reach this person, and they have not opened the decision yet.")
            signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
            self.assertNotContains(officer.get(here), "they have not opened the decision yet.")
            press = {"act": "press", "number": checks["number"], "password": PASSWORD, "code": "000000", "selection": "shown"}
            refused = officer.post(here, press)
            self.assertContains(refused, "You have no authenticator set up.", status_code=400)
            with patch.object(service, "start_sign_in", lambda me, password: service.Result(handle=uuid4())), \
                    patch.object(service, "check", lambda me, handle, code: service.Result(reason="wrong_code")):
                self.assertContains(officer.post(here, press), "That code from your authenticator is not right.", status_code=400)
                self.assertEqual(removal.state(self.request), removal.GRANTED)
                self.asker.refresh_from_db()
                self.assertTrue(self.asker.credential.has_usable_password(), "A wrong code removes nothing.")
            with patch.object(service, "start_sign_in", lambda me, password: service.Result(handle=uuid4())), \
                    patch.object(service, "check", lambda me, handle, code: service.Result()):
                self.assertEqual(officer.post(here, press)["Location"], here + "?unsent=1&record=unsent",
                                 "Neither of the two had a confirmed address.")
            self.assertEqual(removal.state(self.request), removal.CARRIED_OUT)
            page = officer.get(here + "?unsent=1")
            self.assertContains(page, "This person&#x27;s data has been removed. No email was sent to them.")
            self.assertContains(page, "The record of this removal went to nobody by email.")
            self.assertContains(page, "Copy this line and keep it outside INTEVIA.", count=1)
