"""Direction 504: who else the Privacy Coordinator's office touches, and what happens when two acts meet."""
from threading import Barrier, Thread
from uuid import UUID, uuid4

from django.db import DatabaseError, connection, connections, transaction
from django.test import TransactionTestCase

from core import models, privacy_office as office, removal, support
from src.intevia.services import root_genesis
from src.intevia.services.clock import database_now
from src.intevia.services.identity_service import IdentityLifecycleService
from tests import root_genesis_support
from tests import test_law_acts as laws
from tests import test_privacy_office_501 as records


def close_account(person, by, action="DEACTIVATE"):
    """INTEVIA's own road for closing or restricting an account."""
    return IdentityLifecycleService.change_access(
        identity_id=person.identity_id, action=models.IdentityTransition.Action[action], requesting_actor=by, authority_reference="test:account-review",
        technical_executor="identity-service", evidence_reference="test:review",
        reason_category=models.IdentityTransition.ReasonCategory.ACCESS_REVIEW, correlation_id=uuid4(),
        occurred_at=database_now())


def acts():
    with connection.cursor() as cursor:
        cursor.execute("SELECT operation FROM public.core_privacyofficeact ORDER BY ordinal")
        return [row[0] for row in cursor.fetchall()]


class PrivacyOfficeAttackTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.root = root_genesis.execute(root_genesis_support.command())
        self.founder = models.RootGenesis.objects.get(organism_uuid=self.root.organism_id).founder
        self.nominee = laws.add_member(self.root)
        self.member = models.OrganismMembership.objects.get(living_organism=self.root, identity=self.nominee)

    press = records.PrivacyOfficeRecordsTests.press
    holder = records.PrivacyOfficeRecordsTests.holder

    def hand_over(self):
        self.press(self.founder, "PROPOSE", self.member.pk)
        self.press(self.nominee, "ACCEPT")
        self.holder(self.nominee)

    def together(self, *presses):
        """Start each act at one moment, each on its own connection. Give back what each one said."""
        start, said = Barrier(len(presses)), [None] * len(presses)

        def run(at, press):
            try:
                start.wait(10)
                press()
                said[at] = "done"
            except (support.Refused, DatabaseError) as refused:
                said[at] = f"{type(refused).__name__}: {refused}"
            finally:
                connections.close_all()

        threads = [Thread(target=run, args=pair) for pair in enumerate(presses)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertNotIn(None, said, "Both acts must end.")
        return said

    def one_active(self):
        """The record holds one appointment in force, however the two acts met."""
        self.assertEqual(models.ContextualRoleAssignment.objects.filter(
            role_definition__code=support.PRIVACY_OFFICE, state="ACTIVE").count(), 1)

    def test_an_ordinary_account_closes_whatever_else_its_act_holds(self):
        """The worst fault would be a person who cannot close their account. Neither a member of INTEVIA's own organisation
        nor anybody else waits for its lock, which the database refuses after a greater organisation's."""
        self.hand_over()
        bystander, elsewhere = laws.add_member(self.root), self.fresh_person()
        other = UUID(int=2 ** 128 - 1)
        for person in (bystander, elsewhere):
            with self.subTest(member=person is bystander), transaction.atomic():
                with connection.cursor() as cursor:  # As if the act already held an organisation after INTEVIA's own.
                    cursor.execute("INSERT INTO public.s015_transaction_register (xid,kind,organism_uuid,ordinal) "
                                   "VALUES (pg_current_xact_id(),'ORGANISM_LOCK',%s,1)", [other])
                close_account(person, self.founder)
            person.refresh_from_db()
            self.assertEqual(person.access_state, "deactivated")
        self.holder(self.nominee)
        self.assertEqual(acts(), ["PROPOSE", "ACCEPT"])

    def fresh_person(self):
        return root_genesis_support.continuity_person()

    def test_leaving_a_charity_never_touches_the_office(self):
        """The holder leaves an ordinary organisation as anybody does, and still holds INTEVIA's office."""
        self.hand_over()
        lo, _ = laws.ordinary_birth(offering_choice="FREE")
        plain = laws.add_member(lo)
        self.leave(plain, lo)
        self.assertEqual(models.OrganismMembership.objects.get(identity=plain, living_organism=lo).state, "ENDED")
        self.holder(self.nominee)
        self.assertEqual(acts(), ["PROPOSE", "ACCEPT"])

    def leave(self, person, lo):
        from django.urls import reverse
        from django.test import override_settings
        from tests.test_uc1_office_page import signed_in
        with override_settings(ALLOWED_HOSTS=["testserver"]):
            browser, url = signed_in(person), reverse("organisation_leave", args=[lo.organism_id])
            command = browser.get(url).context["command"]
            self.assertEqual(browser.post(url, {"word": "LEAVE", "command": command}).status_code, 302)

    def test_a_closed_or_restricted_successor_gives_the_office_back(self):
        """By INTEVIA's own road, and not a plain update: the account and the office change in one act."""
        for action in ("RESTRICT", "DEACTIVATE"):
            with self.subTest(action=action):
                person = laws.add_member(self.root)
                self.press(self.founder, "PROPOSE", models.OrganismMembership.objects.get(living_organism=self.root, identity=person).pk)
                self.press(person, "ACCEPT")
                self.holder(person)
                close_account(person, self.founder, action)
                self.holder(self.founder)
                self.one_active()
        self.assertEqual(acts(), ["PROPOSE", "ACCEPT", "ACCOUNT_CLOSE"] * 2)

    def test_a_nominee_who_closes_their_account_leaves_the_office_where_it_is(self):
        """The Founder & Steward keeps the office, withdraws the old nomination and names somebody else."""
        self.press(self.founder, "PROPOSE", self.member.pk)
        close_account(self.nominee, self.founder)
        self.holder(self.founder)
        self.press(self.founder, "TAKE_BACK")
        other = laws.add_member(self.root)
        self.press(self.founder, "PROPOSE", models.OrganismMembership.objects.get(living_organism=self.root, identity=other).pk)
        self.press(other, "ACCEPT")
        self.holder(other)

    def test_two_acts_at_once_leave_one_holder(self):
        """Resign against take back, a closing account against take back, and a closing account against its own yes."""
        self.hand_over()
        seen = office.snapshot()
        said = self.together(lambda: self.press(self.nominee, "RESIGN", snapshot=seen),
                             lambda: self.press(self.founder, "TAKE_BACK", snapshot=seen))
        self.assertEqual(said.count("done"), 1, said)
        self.holder(self.founder)
        self.one_active()

        self.hand_over()
        seen = office.snapshot()
        said = self.together(lambda: close_account(self.nominee, self.founder),
                             lambda: self.press(self.founder, "TAKE_BACK", snapshot=seen))
        self.assertIn("done", said)
        self.holder(self.founder)
        self.one_active()

        other = laws.add_member(self.root)
        self.press(self.founder, "PROPOSE", models.OrganismMembership.objects.get(living_organism=self.root, identity=other).pk)
        seen = office.snapshot()
        self.together(lambda: self.press(other, "ACCEPT", snapshot=seen), lambda: close_account(other, self.founder))
        other.refresh_from_db()
        # Whoever was first, somebody whose account is open holds the office.
        self.holder(other if other.access_state == "active" else self.founder)
        self.one_active()

    def test_a_request_of_the_founders_own_waits_for_somebody_else(self):
        """The office comes back to a Founder & Steward who asked for his own data to go. He cannot decide that, and no list
        offers it to him. It waits until he names a successor, who decides it, or until he takes it back himself."""
        self.hand_over()
        own = support.ask_removal(self.founder, key=uuid4())
        self.press(self.nominee, "RESIGN")
        self.holder(self.founder)
        for act in (lambda: removal.not_them(self.founder, own), lambda: removal.decide(self.founder, own, "GRANTED")):
            with self.assertRaisesMessage(support.Refused, office.OWN_REQUEST):
                act()
        own.refresh_from_db()
        self.assertNotEqual(own.status, "CLOSED")
        self.hand_over()
        removal.not_them(self.nominee, own)
        own.refresh_from_db()
        self.assertEqual(own.status, "CLOSED")

    def test_no_other_office_opens(self):
        """The writer takes this road's mark for the one office alone, and only behind an act of this road."""
        self.hand_over()
        steward = models.ContextualRoleAssignment.objects.get(role_definition__code="INTEVIA_FOUNDER_STEWARD")
        held = models.ContextualRoleAssignment.objects.get(role_definition__code=support.PRIVACY_OFFICE, state="ACTIVE")
        for office_held in (steward, held):
            head, event = office_held.head_state_event, uuid4()
            mark = f"privacy-501:{event}"
            with self.subTest(code=office_held.role_definition.code), self.assertRaisesMessage(DatabaseError, "PRIVACY_501_SOURCE"):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("""SELECT public.s015_append_event('core_contextualroleassignment',%s,'END','ENDED',t,t,t,%s,%s,%s,%s,%s,%s,
                                      '{}'::jsonb,NULL,%s,%s,%s,NULL,%s,%s) FROM (SELECT public.intevia_clock_statement() AS t) now""",
                                   [office_held.pk, self.founder.pk, self.root.founding_authority_basis_id, "s015d1:" + "0" * 64,
                                    mark, mark, "0" * 64, event, head.pk, head.sequence, mark, mark])
        self.assertEqual(models.ContextualRoleAssignment.objects.get(pk=steward.pk).state, "ACTIVE")
