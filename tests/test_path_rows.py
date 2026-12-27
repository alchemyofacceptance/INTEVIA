"""A list of dates is the path here (ruling XD3): the rows a page hands to the shared path."""
from datetime import datetime, timedelta, timezone

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils.html import strip_tags

from core.templatetags.f0_ui import path_rows


class ThePathsRows(SimpleTestCase):
    def test_the_newest_is_at_the_top_and_a_date_to_come_is_marked(self):
        """Whatever order a page names its dates in, the reader sees the newest at the top and the oldest at
        the bottom. A date that is missing gives no line, and one still to come is marked as ahead."""
        now = datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc)
        early, late, coming = now - timedelta(days=9), now - timedelta(days=2), now + timedelta(days=5)
        rows = path_rows("Effective", early, "In force until", coming, "Ended", None, "Recorded", late, as_of=now)
        self.assertEqual([(row["strong"], row["at"], row["ahead"]) for row in rows],
                         [("In force until", coming, True), ("Recorded", late, False), ("Effective", early, False)])
        same = path_rows("Recorded", late, "Effective", late, as_of=now)
        self.assertEqual([row["strong"] for row in same], ["Recorded", "Effective"],
                         "Two dates at the same moment keep the order the page gave.")
        drawn = render_to_string("core/components/path.html", {"rows": rows})
        self.assertLess(drawn.index("In force until"), drawn.index("Recorded"))
        self.assertLess(drawn.index("Recorded"), drawn.index("Effective"))
        self.assertEqual((drawn.count("<li"), drawn.count('<li class="ahead"')), (3, 1))

    def test_a_moment_still_to_come_says_so_in_words(self):
        """A person who cannot see the open dot reads "Still to come" before the moment. A moment that has passed has no such words, and a day still to come keeps its "By"."""
        now = datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc)
        drawn = render_to_string("core/components/path.html", {"rows": path_rows(
            "Effective", now + timedelta(days=31), "Recorded", now - timedelta(days=2), as_of=now)})
        said = " ".join(strip_tags(drawn).split())
        self.assertEqual(said, "Still to come: 24 January 2027, 14:30 UTC Effective 22 December 2026, 14:30 UTC Recorded")
        day = render_to_string("core/components/path_entry.html", {"row": {"day": now.date(), "ahead": True, "strong": "Due"}})
        self.assertEqual(" ".join(strip_tags(day).split()), "By 24 December 2026 Due")
