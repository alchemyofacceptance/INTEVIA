"""Let Support look (direction 192, box 3): who lets Support in, the three ways it ends, and no page without its line."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support, support_look
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportLookTests(TransactionTestCase):
    def setUp(self):
        """Two organisations. The first holds the Circle that stands in for INTEVIA Support, and Devi is on it. The
        second is an ordinary organisation: Tess founded it and is its Organisation Coordinator, and a member of it asks."""
        first, self.support_circle = vacancy.form_with_members()
        second, _ = vacancy.form_with_members()
        self.devi, self.tess = first.fx.founder_member.identity, second.fx.founder_member.identity
        self.organisation, self.intevia = second.lo, first.lo
        stand_in = patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: self.support_circle,
                                                                  support.TECHNOLOGY_CIRCLE: None})
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.asker = add_member(self.organisation)
        self.made = support.ask(self.asker, key=uuid4(), kind="PROBLEM", about="Voting will not turn on",
                                words="What do we do now?", organisation=self.organisation)

    def test_only_an_organisation_coordinator_lets_support_in_and_it_ends_three_ways(self):
        """WX6, WY4. A member, and Support itself, cannot open a look. The organisation's Coordinator can, once.
        It ends when she stops it, after seven days, and when the request closes; a reopened request opens no look."""
        for person in (self.asker, self.devi):
            with self.assertRaisesMessage(support.Refused, "Only an Organisation Coordinator of this organisation"):
                support_look.let_in(person, self.made, key=uuid4())
        self.assertTrue(support_look.may_let_in(self.tess, self.made))
        self.assertFalse(support_look.may_let_in(self.asker, self.made))
        key = uuid4()
        look = support_look.let_in(self.tess, self.made, key=key)
        self.assertEqual(support_look.let_in(self.tess, self.made, key=key), look, "Pressed twice, one look.")
        with self.assertRaisesMessage(support.Refused, "Support can already look"):
            support_look.let_in(self.tess, self.made, key=uuid4())
        self.assertEqual(support_look.check(self.devi, look.look_uuid), look)
        for person in (self.asker, self.tess):
            with self.assertRaises(support_look.Unavailable, msg="Only the team that holds the request looks."):
                support_look.check(person, look.look_uuid)

        with self.assertRaisesMessage(support.Refused, "Only an Organisation Coordinator"):
            support_look.stop(self.devi, look)
        support_look.stop(self.tess, look)
        look.refresh_from_db()
        self.assertEqual((look.ended_why, look.ended_by), ("STOPPED", self.tess))
        with self.assertRaises(support_look.Unavailable):
            support_look.check(self.devi, look.look_uuid)

        second = support_look.let_in(self.tess, self.made, key=uuid4())
        later = second.opened_at + timedelta(days=7, minutes=1)
        self.assertFalse(support_look.is_open(second, later))
        with self.assertRaises(support_look.Unavailable, msg="After seven days nothing has to run for it to end."):
            support_look.check(self.devi, second.look_uuid, later)
        with patch.object(support, "_now", return_value=later):
            third = support_look.let_in(self.tess, self.made, key=uuid4())
        second.refresh_from_db()
        self.assertEqual((second.ended_why, second.ended_at), ("SEVEN_DAYS", second.opened_at + timedelta(days=7)))

        models.SupportLook.objects.filter(pk=third.pk).update(opened_at=support._now())
        support.close(self.asker, self.made)
        third.refresh_from_db()
        self.assertEqual(third.ended_why, "REQUEST_CLOSED")
        support.reopen(self.devi, self.made, why="One more thing to check.")
        self.made.refresh_from_db()
        self.assertIsNone(support_look.current(self.made), "A request opened again does not open the look again.")
        self.assertEqual(support_look.open_for(self.organisation), [])

    def test_no_page_is_shown_without_its_line(self):
        """Each page Support opens is on the organisation's own record, written in the act that draws it. Where the
        line cannot be written nothing is shown, and a reader with no look draws nothing."""
        look = support_look.let_in(self.tess, self.made, key=uuid4())
        seen, drawn = support_look.read(self.devi, look.look_uuid, "board", lambda held: "the Board's facts", record="x")
        line = models.SupportLookPage.objects.get()
        self.assertEqual((seen, drawn, line.look, line.opened_by, line.page), (look, "the Board's facts", look, self.devi, "board"))

        calls = []
        with patch.object(models.SupportLookPage.objects, "create", side_effect=RuntimeError("the line was not written")):
            with self.assertRaises(RuntimeError):
                support_look.read(self.devi, look.look_uuid, "board", lambda held: calls.append(1) or "facts")
        self.assertEqual(models.SupportLookPage.objects.count(), 1)
        with self.assertRaises(support_look.Unavailable):
            support_look.read(self.asker, look.look_uuid, "board", lambda held: calls.append(2) or "facts")
        self.assertEqual(calls, [1], "A reader with no look draws nothing.")

    def test_the_button_the_notices_and_the_stop_are_shown_to_the_right_people(self):
        """Box 4. A member who asked is told who can let Support in, and has no button. The Coordinator's own page
        shows the request's number and not its subject, and has the button. While it is open the member, every member
        on the organisation's home, and Support each read a notice. The red stop is the Coordinator's alone."""
        asker, tess, devi = signed_in(self.asker), signed_in(self.tess), signed_in(self.devi)
        own = reverse("support_request", args=[self.made.request_uuid])
        give = reverse("support_look_let", args=[self.made.request_uuid])
        home = reverse("organisation_home", args=[self.organisation.organism_id])
        team = reverse("support_team_request", args=[self.intevia.organism_id, self.support_circle.circle_uuid,
                                                     self.made.request_uuid])
        first = asker.get(own)
        self.assertContains(first, 'aria-label="Copy this address"', msg_prefix="Beside the address, a copy icon a screen reader can name.")
        self.assertContains(first, "copy it by hand")
        self.assertContains(first, "Only an Organisation Coordinator of")
        self.assertContains(first, give)
        self.assertNotContains(first, "Let Support look at")
        self.assertEqual(asker.get(give).status_code, 404, "A member who is no Coordinator has no such page.")
        self.assertEqual(devi.get(give).status_code, 404, "Nobody at INTEVIA can let Support in.")
        self.assertContains(devi.get(team), "Only an Organisation Coordinator of")

        page = tess.get(give)
        self.assertContains(page, self.made.number)
        self.assertNotContains(page, "Voting will not turn on")
        self.assertContains(page, "Let Support look at")
        self.assertEqual(tess.post(give, {"act": "let-look", "look": str(uuid4())}).status_code, 302)
        self.assertIsNotNone(support_look.current(self.made))

        opened = "INTEVIA Support can look at"
        self.assertContains(asker.get(own), opened)
        self.assertNotContains(asker.get(own), "Stop letting Support look")
        self.assertContains(asker.get(home), "INTEVIA Support can look at this organisation's pages")
        self.assertContains(devi.get(team), "You can read, and you cannot change anything.")
        self.assertContains(tess.get(give), "Stop letting Support look")
        self.assertEqual(asker.post(own, {"act": "stop-look"}).status_code, 400, "A member cannot stop it.")
        self.assertEqual(tess.post(give, {"act": "stop-look"}).status_code, 302)
        self.assertIsNone(support_look.current(self.made))
        self.assertNotContains(asker.get(home), "INTEVIA Support can look at this organisation")

    def test_support_reads_its_fixed_pages_and_each_one_is_on_the_organisations_record(self):
        """Box 5. With a look open, Support reads the organisation, its Board, how it votes, its laws and the person
        who asked. Each page opened is one line on the organisation's record. Nobody else can open them; a page
        whose line cannot be written is not shown; and when the look stops, the pages are not there."""
        look = support_look.let_in(self.tess, self.made, key=uuid4())
        devi = signed_in(self.devi)
        at = [self.intevia.organism_id, self.support_circle.circle_uuid, self.made.request_uuid]
        page = lambda name: reverse("support_look_page", args=[*at, name])
        self.assertContains(devi.get(reverse("support_team_request", args=at)), page("organisation"))

        first = devi.get(page("organisation"))
        self.assertContains(first, "You can read, and you cannot change anything.")
        self.assertContains(first, "What you cannot see")
        self.assertNotContains(first, "Voting will not turn on</h1>")
        for name in ("board", "voting", "laws", "person"):
            self.assertEqual(devi.get(page(name)).status_code, 200, name)
        self.assertContains(devi.get(page("board")), "Organisation Coordinator")
        self.assertContains(devi.get(page("person")), "A member")
        lines = list(models.SupportLookPage.objects.filter(look=look).order_by("at", "pk").values_list("page", "opened_by"))
        self.assertEqual(lines, [(name, self.devi.pk) for name in ("organisation", "board", "voting", "laws", "person", "board", "person")])

        for other in (signed_in(self.asker), signed_in(self.tess)):
            for name in ("organisation", "board", "person"):
                self.assertEqual(other.get(page(name)).status_code, 404)
        self.assertEqual(devi.get(page("notes")).status_code, 404, "There is no page for anything Support may not see.")
        self.assertEqual(devi.get(page("law") + "?record=" + str(uuid4())).status_code, 404)
        with patch.object(models.SupportLookPage.objects, "create", side_effect=RuntimeError("the line was not written")):
            with self.assertRaises(RuntimeError, msg="A page whose line cannot be written is not shown."):
                devi.get(page("board"))
        self.assertEqual(models.SupportLookPage.objects.count(), len(lines))

        support_look.stop(self.tess, look)
        self.assertEqual(devi.get(page("organisation")).status_code, 404)
        self.assertEqual(models.SupportLookPage.objects.count(), len(lines), "What was opened stays on the record.")

    def test_every_member_reads_what_support_opened_as_the_path_here(self):
        """Box 6 (XD2, XD3). The organisation's own page of what Support opened: the Coordinator letting Support in,
        each page, and the end are its dots, the newest at the top; a look still open says the day it ends by; a page
        a member may open themselves has a link; more than ten are paged; and nobody outside the organisation reads it."""
        look = support_look.let_in(self.tess, self.made, key=uuid4())
        for name in ("organisation", "board", "voting", "laws", "person") * 2:
            support_look.read(self.devi, look.look_uuid, name, lambda held: None)
        asker, path = signed_in(self.asker), reverse("organisation_support_looks", args=[self.organisation.organism_id])
        self.assertContains(asker.get(reverse("organisation_home", args=[self.organisation.organism_id])), path)
        page = asker.get(path)
        self.assertContains(page, "What INTEVIA has read here")
        self.assertContains(page, "Every member of")
        self.assertContains(page, "Showing entries 1 to 10 of 12, newest first")
        self.assertContains(page, "INTEVIA Support opened the Board")
        self.assertContains(page, "Let in by")
        self.assertContains(page, "Go to the laws in force")
        self.assertContains(page, ">By ", msg_prefix="A look still open says the day it ends by.")
        older = asker.get(path + "?size=10&page=2").content.decode()
        self.assertIn("let INTEVIA Support look", older, "The oldest entry, at the bottom of the last page, is the Coordinator letting Support in.")

        support_look.stop(self.tess, look)
        whole = asker.get(path + "?size=all").content.decode()
        self.assertIn("stopped it.", whole)
        self.assertNotIn(">By ", whole)
        self.assertLess(whole.index("INTEVIA Support can no longer look"), whole.index("let INTEVIA Support look"),
                        "The newest is at the top, and the oldest at the bottom.")
        self.assertEqual(signed_in(self.devi).get(path).status_code, 404, "Support is no member, and has no such page.")
        home = asker.get(reverse("organisation_home", args=[self.organisation.organism_id]))
        self.assertNotContains(home, "INTEVIA Support can look")
        self.assertContains(home, path, msg_prefix="The link stays on the organisation's page after the look ends: it is lineage.")

