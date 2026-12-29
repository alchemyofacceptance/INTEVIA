from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_meetings as meet, meeting_history
from src.intevia.services import cq, cq_reads, discussion_posts
from tests import test_casting_vote_by_its_words as cast, test_law_acts as law
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class Record(cast.Equal, TransactionTestCase):
    def release(self):
        self.equal()
        self.result = self.press()
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])

    def read(self, who=None):
        return meeting_history.read(**(self.j | dict(credential=(who or self.a).credential)))

    def test_pages(self):
        """The meeting, Topic, Clarity and result pages use the same casting record and original count."""
        self.release()
        history = self.read()
        self.assertEqual(cq_reads.result_post(**self.j, result_uuid=self.result, detail=True)["meeting_record"], history)
        client = signed_in(self.a)
        args = [self.lo.organism_id, self.m.board.circle_uuid, self.t]
        for page, route in (("board_meeting", [args[0], self.m.meeting_uuid]), ("discussion_topic", args),
                            ("discussion_clarity", args), ("discussion_result", [*args, self.result])):
            with self.subTest(page=page):
                response = client.get(reverse(page, args=route))
                self.assertContains(response, "2 For, 2 Against")
                self.assertContains(response, "Clause 15")
                self.assertContains(response, "present at the close")
                self.assertContains(response, "decided For")

    def test_former(self):
        """The released result grants a former trustee no private meeting history."""
        from tests.test_board_discussion_count import BoardDiscussionCountTests
        self.release()
        BoardDiscussionCountTests.leave_seat(self, self.lo, self.c)
        self.assertIsNone(self.read(self.c))
        post = cq_reads.result_post(**(self.j | dict(credential=self.c.credential)), result_uuid=self.result, detail=True)
        self.assertNotIn("meeting_record", post)
        self.assertEqual(post["tally"]["for"], 2)

    def test_hidden(self):
        """Hiding the Topic withholds the meeting path even where a result survives."""
        self.release()
        discussion_posts.set_post_hidden(**self.j, category_uuid=self.category, post_uuid=self.post,
                                         request_uuid=uuid4(), hidden=True)
        self.assertIsNone(self.read())
        self.assertNotIn("meeting_record", cq_reads.result_post(**self.j, result_uuid=self.result, detail=True))

    def test_private(self):
        """Totals-only reporting separates attendance from an anonymous casting decision."""
        birth, settings = law.ordinary_birth, cq.change_settings
        with patch.object(law, "ordinary_birth", side_effect=lambda **kw: birth(**(kw | dict(offering_choice="COMPLIMENTARY_BETA")))), \
                patch.object(cq, "change_settings", side_effect=lambda **kw: settings(**(kw | dict(
                    changes=kw["changes"] | dict(reporting="TOTALS_ONLY"))))):
            self.release()
        post = cq_reads.result_post(**self.j, result_uuid=self.result, detail=True)
        self.assertEqual(post["reporting_rule"]["value"], "TOTALS_ONLY")
        self.assertIsNone(post["tally"]["names"])
        self.assertNotIn("participants", post)
        record = post["meeting_record"]
        self.assertIn("The casting vote decided For.", [r["strong"] for r in record["path"]])
        self.assertNotIn("holder", str(record))
        self.assertNotIn("identity_id", str(record))

    def test_questions(self):
        """A question and the trustee's later clearance remain in the path after the vote opens."""
        self.room()
        self.prepare()
        self.say(self.c, "QUESTION", round_id=self.round)
        for p in self.here:
            self.clear(p)
        path = self.read()["path"]
        self.assertTrue(any("raised a question" in r["strong"] for r in path))
        self.assertTrue(any("wording was clear" in r["strong"] for r in path))
        self.assertTrue(any("vote opened" in r["strong"] for r in path))

    def test_wait(self):
        """A pending tie discloses neither the frozen figures nor a result."""
        self.equal()
        record = self.read()
        self.assertTrue(record["pending"])
        self.assertNotIn("2 For", str(record))
        self.assertNotIn("Result published", str(record))
        with override_settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertIsNone(self.read())

    def test_unopened(self):
        """A meeting ending with an outstanding question records no vote, never a zero tally."""
        self.room()
        self.prepare()
        self.say(self.c, "QUESTION", round_id=self.round)
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])
        path = self.read()["path"]
        self.assertTrue(any("No vote opened" in r["strong"] for r in path))
        self.assertFalse(any("Voting ended" in r["strong"] for r in path))

    def test_append(self):
        """A later resolution adds the deciding action without changing the closed attendance record."""
        self.equal()
        meet.close(self.m, self.b, meet.snapshot(self.m, self.b)["mark"])
        before = self.read()
        self.assertTrue(any(r["strong"] == "Count pending" for r in before["path"]))
        self.press()
        after = self.read()
        self.assertFalse(after["pending"])
        for record in (before, after):
            record["attendance"] = [r for r in record["path"] if r.get("event") in ("PRESENT", "END")]
        self.assertEqual(before["attendance"], after["attendance"])
        self.assertTrue(any("decided For" in r["strong"] for r in after["path"]))
