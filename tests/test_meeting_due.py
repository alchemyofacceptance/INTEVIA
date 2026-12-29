from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TransactionTestCase, override_settings

from core import board_meetings as meet, meeting_count, models
from intevia.test_postgresql_backend.clock import advance_to
from src.intevia.services import cq, timed_events_cq as clock
from tests import test_casting_vote_by_its_words as cast
from tests.test_board_meeting_called import called


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class Due(cast.Equal, TransactionTestCase):
    def later(self, hours):
        advance_to(self.m.starts_at + timedelta(hours=hours))

    def closed(self):
        return models.BoardMeetingClose.objects.get(meeting=self.m)

    def test_empty(self):
        """An unattended meeting without a Topic acquires one closing list at the original cut."""
        self.m, _ = called()
        self.later(11)
        self.assertEqual(clock.wake_meetings(), 0)
        self.later(27)
        call_command("meeting_due", stdout=StringIO())
        self.assertEqual(self.closed().closed_at, self.m.starts_at + timedelta(hours=12))
        self.assertEqual(clock.wake_meetings(), 0)

    def test_delay(self):
        """A single delayed command closes the ballot and expires the newly discovered tie at separate cuts."""
        self.enterContext(cast.counts.words(cast.counts.CAST))
        self.opened(size=5)
        for p, direction in zip(self.here, [cast.YES, cast.YES, cast.NO, cast.NO]):
            self.cast(p, direction)
        self.later(40)
        old = clock._meeting_due()
        call_command("meeting_due", stdout=StringIO())
        result = meeting_count.outcome(self.x, self.a, self.ballot)
        saved = self.facts(result["result_uuid"])["facts"]
        self.assertEqual(saved["closed_at"], self.facts(self.ballot)["facts"]["deadline"])
        record = saved["casting_record"]
        self.assertEqual((record["at"], record["reason"]), (record["due"], "EXPIRED"))
        self.assertEqual(self.closed().closed_at, self.m.starts_at + timedelta(hours=12))
        self.assertFalse(any(clock._meeting_act(i) for i in old))
        self.assertEqual(clock.wake_meetings(), 0)

    def test_pending(self):
        """A meeting can end with a pending tie and its closing list survives later catch-up."""
        self.equal()
        self.later(13)
        self.assertEqual(clock.wake_meetings(), 1)
        frozen = self.closed().snapshot
        self.assertEqual(meeting_count.outcome(self.x, self.a, self.ballot)["phase"], "AWAITING_CAST")
        self.later(26)
        cq.catch_up(credential=self.a.credential)
        self.assertEqual(self.closed().snapshot, frozen)
        self.assertEqual(meeting_count.outcome(self.x, self.a, self.ballot)["phase"], "RESULT")

    def test_race(self):
        """A waiting meeting read observes the same closing list as the clock on another connection."""
        self.m, people = called()
        self.later(14)
        changed, other = self.race(clock.wake_meetings, lambda: meet.snapshot(self.m, people[0]))
        self.assertEqual(changed, 1)
        self.assertEqual(other.result()["at"], self.closed().closed_at)

    def test_unready(self):
        """An unattended Clarity round ends without a vote."""
        self.room()
        self.prepare()
        self.later(14)
        clock.wake_meetings()
        self.assertEqual(cq.phase(**self.j)["phase"], "WITHDRAWN")

    def test_one_failing_meeting_holds_up_no_other(self):
        """A meeting of an organisation with nobody active left does not stop the next organisation's meeting."""
        from django.contrib.auth import get_user_model
        self.room()
        self.prepare()
        get_user_model().objects.filter(intevia_identity__organism_memberships__living_organism=self.lo).update(is_active=False)
        self.m, _ = called()
        self.later(40)
        with self.assertLogs(clock.__name__, "ERROR"):
            call_command("meeting_due", stdout=StringIO())
        self.assertEqual(self.closed().closed_at, self.m.starts_at + timedelta(hours=12))

    def test_watch(self):
        """A running worker wakes a second time without a page or a second invocation."""
        from unittest.mock import patch

        self.m, _ = called()
        self.later(11)

        def wait(seconds):
            if models.BoardMeetingClose.objects.filter(meeting=self.m).exists():
                raise KeyboardInterrupt
            self.later(13)

        with patch("core.management.commands.meeting_due.sleep", side_effect=wait) as pause:
            with self.assertRaises(KeyboardInterrupt):
                call_command("meeting_due", watch=True, stdout=StringIO())
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(self.closed().closed_at, self.m.starts_at + timedelta(hours=12))
