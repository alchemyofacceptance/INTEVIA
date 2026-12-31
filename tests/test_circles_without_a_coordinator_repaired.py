"""Direction 265: what the Advisor's reading 255 owed for the Circles without a Coordinator. Findings 1, 2, 3, 5 and 7.
Direction 282: its reading 273, findings 1 to 4."""
import json
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import circle_recovery as page
from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services import organism_office_consent_service as consent
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from tests import ilc_entry_support, test_circle_coordinator_office as general, test_circle_with_a_task_office as task
from tests import test_special_circle_join as special
from tests.test_law_acts import add_member
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import signed_in

general_command = ilc_entry_support.TransitionAssignmentCommand
KINDS = ("FINANCE", "OPERATIONS", "APPLICATION")
REASON = "I have grown vegetables for many years, and I would like to help in the garden every week. " * 3
COMPLETE = ">Complete the appointment</button>"


class Direct:
    """The commands themselves, past every page."""

    def scope(self, person):
        return dict(credential=person.credential, organism_uuid=self.org, circle_uuid=self.circle.circle_uuid)

    def take(self, person):
        return circles.recover_circle(**self.scope(person), request_uuid=uuid4())

    def appoint(self, person, assignment):
        return page._roles().appoint_circle_coordinator(**self.scope(person), assignment_uuid=assignment, request_uuid=uuid4())

    def leave_circle(self, person):
        place = models.CircleParticipation.objects.filter(
            circle=self.circle, membership__identity=person).order_by("-pk").first()
        circles.leave(**self.scope(person), participation_uuid=place.participation_uuid, request_uuid=uuid4(), confirmed=True)

    def name(self, person):
        with connection.cursor() as cursor:
            cursor.execute("SELECT display_name FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
            return cursor.fetchone()[0]

    def accepted(self, client):
        return client.get(self.url).context["accepted"]

    def refused(self, person, assignment):
        with self.assertRaises(circles.CircleAccessRefused):
            self.appoint(person, assignment)
        self.assertEqual(self.holders(), [])


@override_settings(ALLOWED_HOSTS=["testserver"])
@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CirclesWithATaskRepairedTests(Direct, TransactionTestCase):
    open, leave, holders = (getattr(task.CircleWithATaskTests, name) for name in ("open", "leave", "holders"))
    press, ask, answer = (getattr(task.CircleWithATaskTests, name) for name in ("press", "ask", "answer"))

    def fill(self, client, person):
        """The whole way: ask this member, who accepts, and complete."""
        form = client.get(self.url).context
        wanted = self.name(person)
        key = next(key for key, name in form["candidates"] if name == wanted)
        self.assertRedirects(self.press(client, form["ask"], member=key), self.shown,
                             fetch_redirect_response=False)
        self.answer(self.members.index(person))
        self.assertRedirects(self.press(client, self.accepted(client)[0]["complete"]), self.shown,
                             fetch_redirect_response=False)
        self.assertEqual(self.holders(), [person.pk])

    def test_complete_is_not_offered_from_an_office_that_ended(self):
        """TAR-1: direction 265, finding 1. Asked as Circle Coordinator, who then leaves the Circle and stays Organisation Coordinator: no button that is always refused, the reason, and the way on."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.open(kind, members=1, leave=False)
                asker, member = signed_in(self.founder), self.members[0]
                self.ask(asker)
                self.answer()
                offered = asker.get(self.url)
                self.assertContains(offered, COMPLETE)
                old = offered.context["accepted"][0]
                self.leave_circle(self.founder)
                read = asker.get(self.url)
                self.assertNotContains(read, COMPLETE)
                self.assertContains(read, f"You asked {self.name(member)} to be a Circle Coordinator, and you no longer hold "
                                    "the office you asked from.")
                self.assertContains(read, f"You can ask {self.name(member)} again below.")
                self.assertNotContains(asker.get(reverse("shell")), "Complete the appointment")
                self.assertEqual(self.press(asker, old["complete"]).status_code, 409)
                self.refused(self.founder, old["assignment"])
                self.fill(asker, member)

    def test_the_page_offers_what_the_engine_would_do(self):
        """TAR-1: direction 265, finding 1. For each person who reads an acceptance, the button is there exactly where the command would succeed."""
        self.open(members=1)
        other = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, other)
        self.ask()
        self.answer()
        second = signed_in(other)
        other_page = second.get(self.url)
        self.assertNotContains(other_page, COMPLETE)
        self.assertContains(other_page, f"only {self.name(self.officer)}, who asked, can complete it.")
        self.assertContains(self.seated[0].get(self.url), f"{self.name(self.officer)} can now complete the appointment.")
        self.refused(other, self.accepted(second)[0]["assignment"])
        owner_page = self.parent.get(self.url)
        self.assertContains(owner_page, COMPLETE)
        self.appoint(self.officer, owner_page.context["accepted"][0]["assignment"])
        self.assertEqual(self.holders(), [self.members[0].pk])

    def gone(self, answered):
        self.open(members=1, leave=False)
        self.ask(signed_in(self.founder))
        waiting = self.seated[0].get(self.url)
        if answered:
            self.press(self.seated[0], waiting.context["asked"][0]["consent"])
            self.seated[0].get(self.shown)  # Where the press leads: it says once that the acceptance was recorded.
        self.leave(self.founder)
        read = self.seated[0].get(self.url)
        self.assertFalse(read.context["can"])
        self.assertContains(read, "has ended.")
        self.assertContains(read, "no longer holds the office they asked from.")
        self.assertNotContains(read, "completes the appointment")
        self.assertNotContains(read, "complete the appointment")
        home = self.seated[0].get(reverse("shell"))
        self.assertContains(home, "The request that you become a Circle Coordinator of")
        self.assertNotContains(home, "asked you to be a Circle Coordinator")
        office = self.parent.get(self.url)
        self.assertEqual((len(office.context["waiting"]), len(office.context["accepted"])), (0, 0))
        self.assertContains(office, "and no longer holds the office they asked from. That request has ended")
        self.assertEqual("had accepted" in office.content.decode(), answered)
        self.assertContains(waiting, f"If you accept, {self.name(self.founder)} completes the appointment")
        return waiting

    def test_the_asker_leaves_before_the_answer(self):
        """TAR-1: direction 265, finding 2. The member reads that the request ended, an old page and a direct Yes are refused, and the Organisation Coordinator asks again at once."""
        waiting = self.gone(answered=False)
        row = waiting.context["asked"][0]
        self.assertEqual(self.press(self.seated[0], row["consent"]).status_code, 409)
        at = page.database_now()
        service = consent.OfficeAppointmentConsentService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=page.database_now)
        with self.assertRaises(consent.S015OfficeConsentClosed):
            service.record_office_consent(consent.RecordOfficeConsentCommand(
                credential=self.members[0].credential, request_reference="direct", idempotency_key=uuid4().hex,
                occurred_at=at, effective_at=at, assignment_uuid=row["assignment"], proposal_event_uuid=row["proposal"],
                action="CONSENT"))
        self.assertFalse(models.OfficeAppointmentConsent.objects.filter(assignment__circle=self.circle).exists())
        self.fill(self.parent, self.members[0])
        self.assertFalse(self.seated[0].get(self.url).context["told"], "Nothing is told of the old request any more.")

    def test_the_asker_leaves_after_the_answer(self):
        """TAR-1: direction 265, finding 2. An acceptance that nobody can complete promises nothing, and the member can be asked again at once."""
        self.gone(answered=True)
        self.fill(self.parent, self.members[0])

    def test_an_organisation_coordinator_who_asked_leaves(self):
        """TAR-1: direction 265, finding 2. The same where the person asked as Organisation Coordinator, for an empty office."""
        self.open(members=1)
        other = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, other)
        self.ask()
        self.answer()
        self.leave(self.officer)
        client, self.seated = signed_in(other), [signed_in(self.members[0])]
        self.assertFalse(self.accepted(client))
        self.assertContains(self.seated[0].get(self.url), "no longer holds the office they asked from.")
        self.fill(client, self.members[0])

    def test_put_away_is_the_end_for_the_engine_too(self):
        """TAR-1: direction 265, finding 3. The Coordinator who asked cannot complete it by a direct call after it was put away."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.open(kind, members=1)
                self.ask()
                self.answer()
                row = self.accepted(self.parent)[0]
                self.press(self.parent, row["put_away"])
                self.refused(self.officer, row["assignment"])
                self.assertContains(self.seated[0].get(self.url), "Your offer was not taken up this time.")
                self.fill(self.parent, self.members[0])

    def test_overtaken_is_the_end_for_the_engine_too(self):
        """TAR-1: direction 265, finding 3. Somebody else held the office since. When it is empty again, the old acceptance fills nothing."""
        self.open(members=1)
        self.ask()
        self.answer()
        row = self.accepted(self.parent)[0]
        self.take(self.officer)
        self.leave_circle(self.officer)
        self.refused(self.officer, row["assignment"])
        self.fill(self.parent, self.members[0])

    def test_the_new_holder_is_not_asked_to_answer_themself(self):
        """TAR-1: direction 265, finding 5. Taking the office takes back the taker's own waiting request, in their name, and the record says why."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.open(kind, members=1)
                asked = special.application(self.lo, self.circle, self.officer)
                circles.request_place(**asked)
                office = self.take(self.officer)
                self.assertEqual(self.holders(), [self.officer.pk])
                decision = models.CircleAdmissionDecision.objects.get(request__request_uuid=asked["request_uuid"])
                self.assertEqual((decision.outcome, decision.deciding_identity_id, decision.decision_uuid),
                                 ("WITHDRAWN", self.officer.pk, circles.taking_answer(office, asked["request_uuid"])))

    def test_the_second_reads_who_took_it(self):
        """TAR-1: direction 265, finding 7. At the page and at the command, the one who comes second reads that the office was just taken, and by whom."""
        self.open(members=2)
        other = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, other)
        self.ask()
        self.answer(next(n for n, client in enumerate(self.seated) if client.get(self.url).context["asked"]))
        read = self.parent.get(self.url)
        words = f"{self.name(other)} has just taken this office. Nothing you asked for was recorded."
        self.take(other)
        presses = ((read.context["take"], {}), (read.context["ask"], {"member": read.context["candidates"][0][0]}),
                   (read.context["accepted"][0]["complete"], {}))
        for command, data in presses:
            self.assertContains(self.press(self.parent, command, **data), words, status_code=409)
        with self.assertRaisesMessage(circles.CircleAccessRefused, words):
            self.take(self.officer)
        outside = add_member(self.lo)
        with self.assertRaises(circles.CircleAccessRefused) as error:
            self.take(outside)
        self.assertNotIn(self.name(other), str(error.exception), "Who may not fill the office is told no name.")
        self.assertEqual(self.holders(), [other.pk])

    def rest(self, answered):
        """The person who asked is suspended. A second Organisation Coordinator is there."""
        self.open(members=1)
        self.third = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, self.third)
        self.ask()
        self.asked = self.seated[0].get(self.url).context["asked"][0]
        if answered:
            self.answer()
            self.seated[0].get(self.shown)
        fixture_membership_state(self.lo, self.third, self.officer, "SUSPENDED")
        self.key = self.asked["assignment"]
        return signed_in(self.third)

    def back(self):
        fixture_membership_state(self.lo, self.third, self.officer, "ACTIVE")
        self.parent = signed_in(self.officer)

    def ended(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""SELECT x.ended_at, x.reason FROM public.core_contextualroleassignment a,
                public.intevia_clock_instant() t(now), public.circle_nomination_ended(a.id,t.now,t.now) x
                WHERE a.assignment_uuid=%s""", [key])
            return cursor.fetchone()

    def consents(self, row):
        at = page.database_now()
        consent.OfficeAppointmentConsentService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=page.database_now,
        ).record_office_consent(consent.RecordOfficeConsentCommand(
            credential=self.members[0].credential, request_reference="direct", idempotency_key=uuid4().hex,
            occurred_at=at, effective_at=at, assignment_uuid=row["assignment"], proposal_event_uuid=row["proposal"],
            action="CONSENT"))

    def test_a_resting_office_ends_nothing(self):
        """TAR-1: direction 282, finding 1. While the person who asked is suspended every page says that the request waits, nobody can complete it, and the member can answer and take it back. When they come back it goes on."""
        for answered in (False, True):
            with self.subTest(answered=answered):
                second = self.rest(answered)
                member = self.seated[0]
                read = member.get(self.url)
                self.assertNotContains(read, "has ended")
                self.assertContains(read, "it waits until they can" if not answered else "It waits until they can.")
                self.assertNotContains(member.get(reverse("shell")), "has ended")
                self.assertIsNone(self.ended(self.key))
                other = second.get(self.url)
                self.assertNotContains(other, "That request has ended")
                self.assertNotContains(other, COMPLETE)
                self.assertContains(other, "cannot at the moment.")
                self.assertContains(other, ">Put it away</button>")
                if not answered:
                    self.assertRedirects(self.answer(), self.shown, fetch_redirect_response=False)
                    self.assertContains(member.get(self.shown), "You accepted. It waits until")
                self.assertContains(member.get(self.url), ">Take it back</button>")
                self.refused(self.officer, self.key)
                self.refused(self.third, self.key)
                self.back()
                self.press(self.parent, self.accepted(self.parent)[0]["complete"])
                self.assertEqual(self.holders(), [self.members[0].pk])

    def test_an_asker_without_sign_in_is_not_described_as_able_to_act(self):
        """A signed-out-for-good or restricted asker leaves the request waiting, answered or not."""
        for state in (models.Identity.AccessState.DEACTIVATED, models.Identity.AccessState.RESTRICTED):
            with self.subTest(state=state):
                self.open(members=1)
                other = add_member(self.lo)
                ilc_entry_support.appoint_coordinator(self.lo, self.officer, other)
                self.ask()
                member, second = self.seated[0], signed_in(other)
                key = member.get(self.url).context["asked"][0]["assignment"]
                models.Identity.objects.filter(pk=self.officer.pk).update(access_state=state)
                self.assertContains(member.get(self.url), "it waits until they can")
                read = second.get(self.url)
                self.assertContains(read, "cannot at the moment.")
                self.assertContains(read, ">Put it away</button>")
                self.assertIsNone(self.ended(key))
                self.assertRedirects(self.answer(), self.shown, fetch_redirect_response=False)
                self.assertContains(member.get(self.shown), "You accepted. It waits until")
                accepted = member.get(self.url)
                self.assertContains(accepted, "It waits until they can.")
                self.assertNotContains(accepted, "can now complete the appointment.")
                read = second.get(self.url)
                self.assertNotContains(read, COMPLETE)
                self.assertContains(read, "cannot at the moment.")
                self.assertContains(read, ">Put it away</button>")
                self.assertIsNone(self.ended(key))
                self.assertEqual(self.holders(), [])

    def test_taken_back_while_it_rests_stays_taken_back(self):
        """TAR-1: direction 282, finding 1. The member declines, or takes the acceptance back, while the person who asked is suspended. Nobody is made Circle Coordinator by it when they come back."""
        for answered in (False, True):
            with self.subTest(answered=answered):
                self.rest(answered)
                shown = self.seated[0].get(self.url).context
                self.assertRedirects(self.press(self.seated[0], shown["mine"][0]["take_back"] if answered
                                                else shown["asked"][0]["decline"]), self.shown, fetch_redirect_response=False)
                self.back()
                self.assertFalse(self.accepted(self.parent))
                self.refused(self.officer, self.key)

    def test_put_away_while_it_rests_is_the_end(self):
        """TAR-1: direction 282, finding 1. Another Organisation Coordinator puts it away, answered or not, and asks again at once. The member reads that it ended, and the first request appoints nobody when the person who asked comes back."""
        for answered in (False, True):
            with self.subTest(answered=answered):
                second = self.rest(answered)
                shown = second.get(self.url).context
                row = (shown["accepted"] if answered else shown["resting"])[0]
                self.assertRedirects(self.press(second, row["put_away"]), self.shown, fetch_redirect_response=False)
                words = "Your offer was not taken up this time." if answered else "has ended."
                self.assertContains(self.seated[0].get(self.url), words)
                self.assertContains(self.seated[0].get(reverse("shell")), words)
                old = self.ended(self.key)
                self.back()
                self.assertEqual(self.ended(self.key), old)
                self.assertEqual(self.press(self.seated[0], self.asked["consent"]).status_code, 409)
                self.refused(self.officer, self.key)
                self.fill(signed_in(self.third), self.members[0])

    def test_what_ended_stays_ended(self):
        """TAR-1: direction 282, finding 1. The office of the person who asked is ended, and the same person is Organisation Coordinator again: the old request ended once, at one moment, and appoints nobody."""
        self.open(members=1)
        third = add_member(self.lo)
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, third)
        asker = signed_in(third)
        self.ask(asker)
        self.answer()
        self.seated[0].get(self.shown)
        key = self.accepted(asker)[0]["assignment"]
        office = models.ContextualRoleAssignment.objects.get(membership__identity=third, membership__living_organism=self.lo)
        at = page.database_now()
        page._roles().transition_assignment(general_command(
            credential=self.officer.credential, request_reference="end", idempotency_key=uuid4().hex, occurred_at=at,
            effective_at=at, assignment_uuid=office.assignment_uuid, action="END", resulting_state="ENDED"))
        self.assertContains(self.seated[0].get(self.url), "has ended.")
        old = self.ended(key)
        self.assertEqual(old[1], "ASKER_GONE")
        ilc_entry_support.appoint_coordinator(self.lo, self.officer, third)
        self.assertEqual(self.ended(key), old)
        self.assertContains(self.seated[0].get(self.url), "has ended.")
        self.assertFalse(self.accepted(asker))
        self.refused(third, key)
        self.fill(asker, self.members[0])

    def test_a_term_that_passed_is_an_end(self):
        """TAR-1: direction 282, finding 1. The person who asked was appointed until a day. After that day the request has ended, counted from it."""
        from intevia.test_postgresql_backend import clock

        self.open(members=1)
        third = add_member(self.lo)
        until = page.database_now() + timedelta(days=2)
        with patch.object(ilc_entry_support, "TransitionAssignmentCommand", side_effect=lambda **given: general_command(
                **dict(given, effective_until_state="FIXED", effective_until=until))):
            ilc_entry_support.appoint_coordinator(self.lo, self.officer, third)
        self.ask(signed_in(third))
        key = self.seated[0].get(self.url).context["asked"][0]["assignment"]
        self.answer()
        self.assertIsNone(self.ended(key))
        clock.advance_to(until + timedelta(hours=1))
        self.assertEqual(self.ended(key), (until, "ASKER_GONE"))
        self.refused(third, key)

    def test_home_asks_nothing_about_a_declined_request(self):
        """TAR-1: direction 282, finding 2. The engine's question is put to no request that was declined."""
        self.open(members=1)
        for _ in range(2):
            self.ask()
            self.answer(name="decline")
        self.ask()

        def asked(node):
            here = node.get("Function Name") == "circle_nomination_ended" and node["Actual Loops"] or 0
            return here + sum(asked(child) for child in node.get("Plans", ()))

        at = page.database_now()
        with connection.cursor() as cursor:
            for query, values, person, times in ((page._HOME, {"own": [self.org], "told": at}, self.members[0], 1),
                                                 (page._HOME, {"own": [self.org], "told": at}, self.officer, 0),
                                                 (page._NOMINATIONS, {"circle": self.circle.pk}, self.officer, 1)):
                cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, {"at": at, "person": person.pk, **values})
                plan = cursor.fetchone()[0]
                self.assertEqual(asked((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]), times)

    def test_who_took_it_and_when(self):
        """TAR-1: direction 282, findings 3 and 4. A suspended reader, whom the Circle's page tells no name, is told none here. "Just" is said within the hour, and not of something old."""
        from intevia.test_postgresql_backend import clock

        self.open(members=1)
        third, fourth = add_member(self.lo), add_member(self.lo)
        for person in (third, fourth):
            ilc_entry_support.appoint_coordinator(self.lo, self.officer, person)
        old, other = self.parent.get(self.url).context["take"], signed_in(fourth)
        kept = other.get(self.url).context["take"]
        fixture_membership_state(self.lo, third, self.officer, "SUSPENDED")
        self.take(third)
        name = self.name(third)
        self.assertNotContains(self.parent.get(self.shown), name)
        answer = self.press(self.parent, old)
        self.assertContains(answer, "This office is no longer empty. Nothing you asked for was recorded.", status_code=409)
        self.assertNotContains(answer, name, status_code=409)
        self.assertContains(self.press(other, kept), f"{name} has just taken this office.", status_code=409)
        clock.advance_to(page.database_now() + timedelta(hours=2))
        answer = self.press(other, kept)
        self.assertContains(answer, f"{name} is a Circle Coordinator here now. Nothing you asked for was recorded.", status_code=409)
        self.assertNotContains(answer, "just taken", status_code=409)
        with self.assertRaisesMessage(circles.CircleAccessRefused, f"{name} is a Circle Coordinator here now."):
            self.take(fourth)


@override_settings(ALLOWED_HOSTS=["testserver"])
class GeneralCircleRepairedTests(Direct, TransactionTestCase):
    setUp, leave, holders = (getattr(general.CircleCoordinatorOfficeTests, name) for name in ("setUp", "leave", "holders"))
    press, ask, row = (getattr(general.CircleCoordinatorOfficeTests, name) for name in ("press", "ask", "row"))

    def accept(self):
        self.ask()
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        return self.row(self.parent, "accepted")

    def test_an_ended_acceptance_fills_nothing(self):
        """TAR-1: direction 265, finding 3. In a General Circle too: put away, and overtaken, a direct call is refused. A fresh request works."""
        self.leave()
        row = self.accept()
        self.press(self.parent, row["put_away"])
        self.refused(self.fx.actor, row["assignment"])
        row = self.accept()
        self.take(self.fx.actor)
        self.leave_circle(self.fx.actor)
        self.refused(self.fx.actor, row["assignment"])
        self.press(self.parent, self.accept()["complete"])
        self.assertEqual(self.holders(), [self.member.pk])

    def test_another_organisation_coordinator_still_completes(self):
        """TAR-1: direction 265, finding 2. In a General Circle whoever may appoint completes it, so the request does not end when the person who asked leaves."""
        self.leave()
        ilc_entry_support.appoint_coordinator(self.lo, self.fx.actor, self.other)
        client = signed_in(self.other)
        form = client.get(self.url)
        self.press(client, form.context["ask"], member=form.context["candidates"][0][0])
        client.post(reverse("organisation_leave", args=[self.org]), {
            "word": "LEAVE", "command": client.get(reverse("organisation_leave", args=[self.org])).context["command"]})
        self.assertContains(self.seated.get(self.url), "an Organisation Coordinator completes the appointment")
        self.press(self.seated, self.row(self.seated, "asked")["consent"])
        self.press(self.parent, self.row(self.parent, "accepted")["complete"])
        self.assertEqual(self.holders(), [self.member.pk])

    def test_the_new_holder_is_not_asked_to_answer_themself(self):
        """TAR-1: direction 265, finding 5. On the Circle's page and on Home nothing of the taker's own request is left to answer."""
        request = uuid4()
        circles.request_place(
            **self.scope(self.fx.actor), membership_uuid=models.OrganismMembership.objects.get(
                living_organism=self.lo, identity=self.fx.actor).membership_uuid,
            request_uuid=request, consent="circle-application:" + str(request), join_message=REASON.strip())
        self.leave()
        self.press(self.parent, self.parent.get(self.url).context["take"])
        self.assertEqual(self.holders(), [self.fx.actor.pk])
        read = self.parent.get(self.shown)
        self.assertContains(read, "No requests are waiting.")
        self.assertNotContains(read, "asked to join")
        self.assertNotContains(self.parent.get(reverse("shell")), "Requests to join a Circle")
        decision = models.CircleAdmissionDecision.objects.get(request__request_uuid=request)
        self.assertEqual((decision.outcome, decision.deciding_identity_id), ("WITHDRAWN", self.fx.actor.pk))

    def test_a_request_the_engine_would_not_close(self):
        """TAR-1: direction 265, finding 5. If the closing itself is refused, the office is still taken, the log names it, and nobody is asked to answer their own request."""
        request = uuid4()
        circles.request_place(
            **self.scope(self.fx.actor), membership_uuid=models.OrganismMembership.objects.get(
                living_organism=self.lo, identity=self.fx.actor).membership_uuid,
            request_uuid=request, consent="circle-application:" + str(request), join_message=REASON.strip())
        self.leave()
        with patch.object(circles, "_application_answer", side_effect=circles.CircleAccessRefused("no")), \
                self.assertLogs(circles._log, "WARNING") as logs:
            self.take(self.fx.actor)
        self.assertIn("when its applicant took the Circle's office", logs.output[0])
        read = self.parent.get(self.shown)
        self.assertContains(read, "No requests are waiting.")
        self.assertContains(read, "you have a place in this Circle now")
        self.assertNotContains(read, ">Accept</button>")

    def test_the_second_reads_who_took_it(self):
        """TAR-1: direction 265, finding 7. The same words in a General Circle, at the page and at the command."""
        self.leave()
        ilc_entry_support.appoint_coordinator(self.lo, self.fx.actor, self.other)
        read = self.parent.get(self.url)
        self.take(self.other)
        words = f"{self.name(self.other)} has just taken this office."
        self.assertContains(self.press(self.parent, read.context["take"]), words, status_code=409)
        with self.assertRaisesMessage(circles.CircleAccessRefused, words):
            self.take(self.fx.actor)
