"""Circle settings (direction 743): who turns requests to join on and off, and what each person then reads."""
import re
from uuid import UUID, uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import circle_commands, cq, cq_reads
from src.intevia.services.clock import database_now
from tests.circle_reason_support import REASON
from tests.test_organisation_people import PeopleFixture
from tests.test_service_work import Voted
from tests.test_uc1_office_page import signed_in
from tests.test_uc1_record_names import form_generic


class CircleSettingsTests(PeopleFixture, TransactionTestCase):
    def setUp(self):
        self.begin()
        self.member = self.newcomer("Ruth Osei")
        self.join(self.member)
        made = form_generic(self.lo, self.founder, "Wetland Volunteers", short_label="Wetland")
        self.wetland = models.Circle.objects.get(circle_uuid=getattr(made, "circle_uuid", made))
        self.reader = signed_in(self.member)
        self.home = self.at("circle_page", self.wetland.circle_uuid)
        self.settings = self.at("circle_settings", self.wetland.circle_uuid)

    def turn(self, client, way):
        shown = client.get(self.settings)
        return client.post(self.settings, {"requests": way, "anchor": shown.context["anchor"] if shown.context and "anchor" in shown.context else uuid4()},
                           follow=True)

    def ask(self, client, message=REASON):
        command = client.get(self.home).context["applications"]["ask"]
        return lambda: client.post(self.at("circle_join", self.wetland.circle_uuid), {"command": command, "message": message}, follow=True)

    def entries(self):
        return list(models.CircleStateEvent.objects.filter(circle=self.wetland, action="SET_REQUESTS").order_by("sequence")
                    .values_list("evidence_reference", flat=True))

    def second_coordinator(self, name):
        person = self.newcomer(name)
        self.join(person)
        client = signed_in(person)
        self.ask(client)()
        waiting, = self.office.get(self.home).context["applications"]["waiting"]
        self.office.post(self.at("circle_join", self.wetland.circle_uuid), {"command": waiting["accept"]})
        address = self.at("circle_coordinator", self.wetland.circle_uuid)
        form = self.office.get(address).context
        self.office.post(address, {"command": form["ask"], "member": form["candidates"][0][0]})
        client.post(address, {"command": client.get(address).context["asked"][0]["consent"]})
        self.office.post(address, {"command": self.office.get(address).context["accepted"][0]["complete"]})
        return client

    def test_a_repeated_press_reports_the_current_setting(self):
        """Returning to an old form after the Circle reopens does not announce that it is closed."""
        data = {"requests": "off", "anchor": self.office.get(self.settings).context["anchor"]}
        self.assertContains(self.office.post(self.settings, data, follow=True), "Requests to join are off.")
        self.assertContains(self.turn(self.office, "on"), "Requests to join are on.")
        again = self.office.post(self.settings, data, follow=True)
        self.assertNotContains(again, "Requests to join are off.")
        self.assertContains(again, "Nothing was changed.")
        self.assertEqual(self.entries(), ["requests:off", "requests:on"])

    def test_coordinator_names_keep_their_own_words(self):
        """Joining two names changes neither name."""
        self.second_coordinator("Robin or Rob")
        self.assertIn("Robin or Rob", self.office.get(self.settings).context["holders"])

    def test_off_and_on_again(self):
        """A request that waits is still answered, an open form is refused with its words, the member reads whom to ask, and the path keeps each turn."""
        other = self.newcomer("Peter Lund")
        self.join(other)
        self.ask(signed_in(other))()
        send = self.ask(self.reader)
        self.assertContains(self.office.get(self.home), self.settings)
        self.assertContains(self.office.get(self.settings), "One request waits for an answer.")
        off = self.turn(self.office, "off")
        self.assertContains(off, "Requests to join are off.")
        self.assertContains(off, "Requests to join turned off by Tamsin Ford")
        self.assertContains(off, "One request was waiting.")
        refused = send()
        self.assertContains(refused, "This Circle takes no requests to join now.")
        self.assertContains(refused, REASON)
        self.assertEqual(models.CircleJoinRequest.objects.filter(circle=self.wetland, initiated_by="CIRCLE_MEMBER").count(), 1)
        seen = self.reader.get(self.home)
        self.assertContains(seen, "ask Tamsin Ford, its Circle Coordinator, who can turn requests on again.")
        self.assertNotContains(seen, "Ask to join")
        self.assertNotContains(seen, "turned off by")
        self.assertContains(signed_in(other).get(self.home), "The Circle takes no new requests now, but yours still waits.")
        waiting, = self.office.get(self.home).context["applications"]["waiting"]
        self.assertContains(self.office.post(self.at("circle_join", self.wetland.circle_uuid), {"command": waiting["accept"]}, follow=True),
                            "You accepted the request.")
        self.assertContains(self.turn(self.office, "on"), "Requests to join are on.")
        self.assertContains(self.reader.get(self.home), "Ask to join")
        self.assertEqual(self.entries(), ["requests:off", "requests:on"])

    def test_only_a_circle_coordinator(self):
        """A member and a Board reach no settings, and the database itself refuses an entry without the office or one that changes nothing."""
        self.assertNotContains(self.reader.get(self.home), self.settings)
        self.assertEqual(self.reader.get(self.settings).status_code, 404)
        self.turn(self.reader, "off")
        self.assertEqual(self.entries(), [])
        for person, way in ((self.member, "off"), (self.founder, "on")):
            with self.assertRaisesRegex(IntegrityError, "CIRCLE_REQUESTS_"), transaction.atomic():
                at = database_now()
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT public.circle_office_decision(public.circle_requests_office(%s,%s,%s,%s),%s,%s,%s,%s)""",
                                   [self.wetland.pk, self.founder.pk, at, at, self.wetland.circle_uuid, "SET_REQUESTS:requests:" + way, person.pk, person.pk])
                    source, = cursor.fetchone()
                circle_commands.write_event("default", models.Circle.objects.get(pk=self.wetland.pk), person, "SET_REQUESTS", "ACTIVE",
                                            source, "requests:" + way, uuid4(), at)
        self.assertEqual(self.entries(), [])

    def test_the_other_coordinator_reads_it_on_home(self):
        """The Circle's other Coordinator reads who turned requests off until they open it, and the one who pressed does not."""
        second = self.second_coordinator("Amina Malik")
        self.turn(second, "off")
        line = "Amina Malik turned off requests to join Wetland Volunteers"
        self.assertNotContains(second.get(reverse("shell")), line)
        shown = self.office.get(reverse("shell"))
        self.assertContains(shown, line)
        opened = self.office.post(re.search(r'action="(/notices/\d+/open/)"', shown.content.decode())[1])
        self.assertRedirects(opened, self.settings)
        self.assertNotContains(self.office.get(reverse("shell")), line)

    def test_the_organisation_decides_without_a_board(self):
        """The Organisation Coordinator sets the Policy alone, no answer names a Board that is not there, and the power leaves the Circle and returns."""
        policy, second = self.at("circle_requests_policy"), self.second_coordinator("Amina Malik")
        self.assertContains(self.reader.get(policy), "Each Circle decides for itself")
        self.assertNotContains(self.reader.get(policy), 'name="choice"')
        self.assertNotContains(self.office.get(policy), 'value="BOARD"')

        def choose(client, choice):
            shown = client.get(policy).context
            return client.post(policy, {"choice": choice, "seen": shown["now"]["version"] or "", "anchor": shown["anchor"]}, follow=True)

        self.assertContains(choose(self.reader, "COORDINATOR"), "You cannot change this now.")
        self.assertContains(choose(self.office, "BOARD"), "This was not changed.")
        self.assertContains(choose(self.office, "COORDINATOR"), "Saved. The Organisation Coordinator.")
        self.assertContains(second.get(self.settings), "The Organisation Coordinator decides whether people can ask to join")
        self.assertNotContains(second.get(self.settings), "Turn requests off")
        self.assertContains(self.turn(second, "off"), "You cannot change this now.")
        self.assertEqual(self.entries(), [])
        self.turn(self.office, "off")
        self.assertContains(self.reader.get(self.home), "ask Tamsin Ford, the Organisation Coordinator, who can turn requests on again.")
        choose(self.office, "CIRCLE")
        self.assertContains(self.turn(second, "on"), "Requests to join are on.")
        self.assertEqual(self.entries(), ["requests:off", "requests:on"])
        self.assertContains(self.office.get(policy), "By Tamsin Ford.")


@override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
class BoardDecidesTests(Voted, TransactionTestCase):
    def carry(self, response):
        """Every trustee says yes to the Suggestion that this press put forward."""
        thread = UUID(re.findall(r"[0-9a-f-]{36}", response.url)[-1])
        scope = {"organism_uuid": self.org, "circle_uuid": self.board.circle_uuid, "thread_uuid": thread}
        cq.mark_prepared(credential=self.trustee.credential, **scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(credential=self.trustee.credential, **scope)["ballot"]
        for person in self.people:
            cq.answer(credential=person.credential, **scope, ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())

    def test_the_board_decides_by_its_usual_vote(self):
        """A Board's vote sets the Policy, another turns requests off with one entry in the Circle's chain, and nobody acts alone."""
        self.seat()
        self.wetland = self.circle(self.founder, "Wetland")
        policy, settings = (reverse("circle_requests_policy", args=[self.org]),
                            reverse("circle_settings", args=[self.org, self.wetland.circle_uuid]))
        founder, trustee = signed_in(self.founder), signed_in(self.trustee)
        shown = trustee.get(policy).context
        self.assertFalse(founder.get(policy).context["direct"])
        self.carry(trustee.post(policy, {"choice": "BOARD", "seen": "", "anchor": shown["anchor"]}))
        self.assertContains(founder.get(policy), "By the Board’s vote.")
        refused = founder.post(settings, {"requests": "off", "anchor": uuid4()}, follow=True)
        self.assertContains(refused, "You cannot change this now.")
        shown = trustee.get(settings)
        self.assertContains(shown, "The Board decides by vote whether people can ask to join")
        asked = trustee.post(settings, {"requests": "off", "vote": shown.context["newest"], "anchor": shown.context["anchor"]})
        self.assertContains(trustee.get(settings), "The Board is deciding this now.")
        self.assertContains(trustee.get(asked.url), "Turn requests to join Wetland")
        self.carry(asked)
        entry = models.CircleStateEvent.objects.get(circle=self.wetland, action="SET_REQUESTS")
        self.assertEqual((entry.evidence_reference, entry.actor_id), ("requests:off", None))
        self.assertContains(founder.get(settings), "Requests to join turned off by the Board’s vote")
        self.assertContains(founder.get(reverse("shell")), "The Board turned off requests to join Wetland")

    def test_a_board_circle_that_is_not_yet_active_is_a_board_that_cannot_vote_yet(self):
        """With a Board Circle that is formed and not yet active, the settings page says that the Coordinator decides until the Board can vote."""
        from tests import cq_authority_support as boards
        owner, _, trustees, _ = boards.ordinary(3, board=True)
        lines = signed_in(trustees[0]).get(reverse("organisation_settings", args=[owner.organism_id])).context["deciding"]
        self.assertEqual(lines, ["The Organisation Coordinator decides, until the Board can vote."])

    def test_the_settings_page_says_truly_who_decides(self):
        """With a voting Board the page names the Board's vote, a trustee is not told that they can only read, and without a Board the Coordinator decides."""
        from tests.test_law_acts import add_member, ordinary_birth
        self.seat()
        reads, alone = "You can read the settings here.", "The Organisation Coordinator decides, while there is no Board."
        for person, told in ((self.founder, False), (self.trustee, False), (add_member(self.lo), True)):
            lines = signed_in(person).get(reverse("organisation_settings", args=[self.org])).context["deciding"]
            self.assertIn("The Board decides some of these settings by vote.", lines)
            self.assertNotIn(alone, lines)
            self.assertEqual(reads in lines, told)
        other, founder = ordinary_birth()
        for person, lines in ((founder, [alone]), (add_member(other), [alone, reads])):
            self.assertEqual(signed_in(person).get(reverse("organisation_settings", args=[other.organism_id])).context["deciding"], lines)
