"""Support, box S7 (direction 168, C1-1324): a request to remove personal data goes to the Privacy Coordinator alone, and shows its last day."""

from datetime import date, datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, support
from tests import test_circle_vacancy_episode as vacancy
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import signed_in


class TheLastDayTests(SimpleTestCase):
    def test_the_last_day_is_one_calendar_month_from_the_asking(self):
        """TAR-1: S7 day. Asked on 15 December the last day is 15 January; asked on 31 January it is the last day of February; another kind of request has none."""
        def asked(*when, kind="REMOVAL"):
            return support.last_day(models.SupportRequest(kind=kind, created_at=datetime(*when, 9, 0, tzinfo=timezone.utc)))
        self.assertEqual(asked(2026, 12, 15), date(2027, 1, 15))
        self.assertEqual(asked(2027, 1, 31), date(2027, 2, 28))
        self.assertIsNone(asked(2027, 1, 31, kind="QUESTION"))


@override_settings(ALLOWED_HOSTS=["testserver"])
class RemovalRequestTests(TransactionTestCase):
    def setUp(self):
        """Two ordinary Circles stand in for INTEVIA Support and the Circle where the Privacy Coordinator works; one person holds that office; a member asks."""
        first, self.support_circle = vacancy.form_with_members()
        second, self.legal_circle = vacancy.form_with_members()
        self.devi, self.privacy = first.fx.founder_member.identity, second.fx.founder_member.identity
        self.asker = add_member(first.lo)
        for name, stand_in in (("team_circles", lambda: {support.SUPPORT_CIRCLE: self.support_circle,
                                                         support.TECHNOLOGY_CIRCLE: None,
                                                         support.PRIVACY_HOME: self.legal_circle}),
                               ("is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk)):
            patched = patch.object(support, name, stand_in)
            patched.start()
            self.addCleanup(patched.stop)
        self.support_list = reverse("support_team", args=[first.lo.organism_id, self.support_circle.circle_uuid])
        self.privacy_at = [second.lo.organism_id, self.legal_circle.circle_uuid]

    def test_a_person_asks_and_the_request_shows_its_last_day(self):
        """TAR-1: S7 ask. The page says nothing is removed by asking; the request is with the Privacy Coordinator, has no tier, and its own page gives the day INTEVIA must answer by; asking again opens the same request."""
        me, page = signed_in(self.asker), reverse("support_removal")
        self.assertContains(me.get(page), "Sending it removes nothing by itself.")
        self.assertContains(me.get(page), "Before your data can be removed, you must leave every organisation you belong to.")
        sent = me.post(page, {"key": str(uuid4())})
        self.assertEqual(sent.status_code, 302)
        made = models.SupportRequest.objects.get()
        self.assertEqual((made.kind, made.place, made.tier, made.moves.count()), ("REMOVAL", "PRIVACY", "", 0))
        own = me.get(reverse("support_request", args=[made.request_uuid]))
        day = support.last_day(made)
        self.assertContains(own, f"INTEVIA must answer by {day.day} {day:%B %Y}.")
        self.assertContains(own, "Nothing has been removed yet.")
        self.assertEqual(me.get(page)["Location"], reverse("support_request", args=[made.request_uuid]))
        self.assertEqual(models.SupportRequest.objects.count(), 1)

    def test_only_the_privacy_coordinator_sees_it(self):
        """TAR-1: S7 alone. INTEVIA Support's list does not show the request and its member cannot open it; the Privacy Coordinator's list shows it with its last day, and the Coordinator's reply reaches the person."""
        made = support.ask_removal(self.asker, key=uuid4())
        devi, privacy = signed_in(self.devi), signed_in(self.privacy)
        self.assertNotContains(devi.get(self.support_list), support.REMOVAL_ABOUT)
        there = reverse("support_team_request", args=[*self.privacy_at, made.request_uuid])
        self.assertEqual(devi.get(there).status_code, 404)
        self.assertEqual(devi.get(reverse("support_team", args=self.privacy_at)).status_code, 404)
        listed = privacy.get(reverse("support_team", args=self.privacy_at))
        self.assertContains(listed, support.REMOVAL_ABOUT)
        self.assertContains(listed, "Answer by")
        self.assertContains(listed, "Requests to remove personal data")
        self.assertNotContains(privacy.get(there), "Move it to another tier")
        privacy.post(there, {"act": "take"})
        self.assertEqual(privacy.post(there, {"key": str(uuid4()), "words": "I have your request."}).status_code, 302)
        own = signed_in(self.asker).get(reverse("support_request", args=[made.request_uuid]))
        self.assertContains(own, "I have your request.")
        self.assertContains(own, "INTEVIA Privacy Coordinator")

    def test_the_form_tells_each_of_three_readers_what_stays_and_nobody_two_things(self):
        """Direction 351, part 2 (ruling ABV2). Somebody who was never a trustee, a trustee, and somebody of whom INTEVIA could not read it.
        The first reader's two lines were held back until the page had a line for every kind of record that stays (directions 357 and 360)."""
        from core import removal
        never = ["Some records stay.", "Once you have sent your request, its page says which."]
        readers = {"never": (lambda person: [], never), "trustee": (lambda person: [{"organisation": None}], removal.STAYS_BY_RULE),
                   "unread": (lambda person: 1 / 0, removal.STAYS_UNREAD)}
        for reader, (boards, own) in readers.items():
            with self.subTest(reader), patch.object(removal, "boards", boards):
                page = signed_in(self.asker).get(reverse("support_removal"))
                for line in [*never, *removal.STAYS_BY_RULE, *removal.STAYS_UNREAD]:
                    self.assertContains(page, f"<p>{line}</p>", count=1 if line in own else 0, html=True)

    def _meeting_removal(self, meeting, people, *, danger):
        from core import board_meetings, removal, removal_pages, removal_press
        from src.intevia.services.person_names import shown_name
        from tests import test_removal_press as press
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        from tests.test_board_meeting import together
        from tests.test_removal_decision import named

        observer, caller, person, untouched = people
        self.organisation, self.asker = meeting.board.parent_organism, person
        name = "Merrin Fennimere"
        named(person, name)
        together(meeting, (observer, caller, person))
        board_meetings.close(meeting, caller, board_meetings.snapshot(meeting, caller)["mark"])
        page = reverse("board_meeting", args=[self.organisation.organism_id, meeting.meeting_uuid])
        reader = signed_in(observer)
        self.assertContains(reader.get(page), f"{name} was confirmed present.")
        self.asker.credential.set_password(press.PASSWORD)
        self.asker.credential.save(update_fields=["password"])
        self.request = support.ask_removal(person, key=uuid4())
        checks = press.RemovalPressTests.ready(self)
        BoardDiscussionCountTests.leave_seat(self, self.organisation, person)
        press.RemovalPressTests.leave(self)
        grounds = [(removal.Ground.NAME_OFF_DANGER, self.organisation, "")] if danger else []
        removal.decide(self.privacy, self.request, removal.GRANTED, grounds)
        line = "Records of your part in Board meetings stay without your name"
        line += "." if danger else ", unless they were records of a Board named above."
        own = signed_in(person).get(reverse("support_request", args=[self.request.request_uuid]))
        self.assertContains(own, line)
        press.read_it(self.request)
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(shown_name(person.pk), "Former member")
        self.assertEqual(models.KeptName.objects.filter(identity=person, living_organism=self.organisation).exists(), not danger)
        expected = "Former member" if danger else name
        after = reader.get(page)
        self.assertContains(after, f"{expected} was confirmed present.")
        if danger:
            self.assertNotContains(after, name)
        self.assertIn(line.replace(" stay", " were kept", 1), removal_pages.stays(
            person, boards=not danger, done=True, request=self.request))

    @override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_meeting_record_line_only_for_someone_with_a_meeting_record(self):
        """649: actual retained meeting records keep a former trustee's name only on the Board's record."""
        from core import removal, removal_pages
        from tests.test_board_meeting_called import called
        meeting, people = called(size=4, prepared=True)
        observer, caller, attendee, untouched = people
        made = support.ask_removal(caller, key=uuid4())
        self.assertContains(signed_in(caller).get(reverse("support_request", args=[made.request_uuid])),
                            "Records of your part in Board meetings stay without your name, unless they were records of a Board named above.")
        self.assertFalse(any("Records of your part in Board meetings" in line
                             for line in removal_pages.stays(untouched, boards=True)))
        with patch.object(removal, "was_trustee", return_value=None):
            lines = removal_pages.stays(caller, boards=None, request=made)
            self.assertFalse(any("Records of your part in Board meetings" in line for line in lines))
            self.assertIn(removal.STAYS_UNREAD[0], lines)
        self._meeting_removal(meeting, people, danger=False)

    @override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_meeting_business_request_has_a_retained_record_line(self):
        """649: business alone entails the line; a safety decision removes the name from its Board's meeting record."""
        from core import meeting_agenda, removal_pages
        from tests.test_board_meeting_called import called
        meeting, people = called(size=4, prepared=True)
        observer, caller, requester, untouched = people
        meeting_agenda.ask(meeting, requester, uuid4(), "Garden", "Discuss the garden.")
        self.assertIn("Records of your part in Board meetings stay without your name, unless they were records of a Board named above.",
                      removal_pages.stays(requester, boards=True))
        self.assertFalse(any("Records of your part in Board meetings" in line
                             for line in removal_pages.stays(untouched, boards=True)))
        self._meeting_removal(meeting, people, danger=True)

    def test_every_table_that_points_to_a_person_has_a_line_or_a_reason(self):
        """Direction 357, point 4. The database says which tables point to a person. Each one stands once in core/removal_tables.py:
        beside a line of the person's page, beside a reason why they need not be told, or among those that have no line yet."""
        from core import removal, removal_pages, removal_tables as tables
        from src.intevia.services import discussion
        points = {row["name"] for row in discussion._rows("""
            SELECT DISTINCT c.relname AS name FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
              JOIN pg_namespace n ON n.oid=c.relnamespace AND n.nspname='public'
             WHERE k.contype='f' AND k.confrelid IN ('public.core_identity'::regclass,
                   'public.core_organismmembership'::regclass, 'public.auth_user'::regclass)""", [])}
        listed = [table for group in (tables.SAID, tables.NEED_NOT, tables.NO_LINE_YET) for names in group.values() for table in names.split()]
        self.assertEqual(sorted(points - set(listed)), [], "These tables point to a person. Say in core/removal_tables.py what a removal tells them of each.")
        self.assertEqual(sorted(set(listed) - points), [], "These are listed, and point to nobody.")
        self.assertEqual(len(listed), len(set(listed)), "A table is listed twice.")
        lines = {key for key, _ in [*removal_pages.STAYS, *removal_pages.ON_RECORD, *removal_pages.COURSES, *removal_pages.POLICIES]}
        self.assertEqual(set(tables.SAID) - lines, {tables.GOES, tables.REQUEST, tables.BOARDS}, "A table is beside a line that the page does not have.")
        self.assertEqual(lines - set(tables.SAID) - {"titles"}, set())
        self.assertEqual(tables.NO_LINE_YET, {}, "The form says that the page says which records stay (rulings ABV2 and ACD1).")
