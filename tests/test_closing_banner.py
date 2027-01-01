"""The banner that tells people INTEVIA is about to close for an update speaks in the reader's own time (direction 778)."""
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from core import event_hours

CASES = (((2026, 7, 1, 14, 20), "Europe/Paris", "16:20 in Europe/Paris"),
         ((2026, 12, 16, 14, 20), "UTC", "14:20 UTC"),
         ((2026, 12, 31, 14, 20), "Pacific/Auckland", "03:20 on Friday 1 January in Pacific/Auckland"),
         ((2027, 1, 1, 0, 5), "America/New_York", "19:05 on Thursday 31 December in America/New York"),
         ((2027, 1, 1, 0, 5), "UTC", "00:05 on Friday 1 January UTC"))


class ClosingBannerTests(SimpleTestCase):
    def banner(self, moment, zone):
        request = SimpleNamespace(intevia_identity=SimpleNamespace(pk=1))
        with patch.object(event_hours, "own_zone", return_value=zone):
            return render_to_string("core/components/release_warning.html", {
                "request": request, "fly_member": "m", "warning_time": f"{moment:%H:%M}", "warning_target": int(moment.timestamp()),
                "warning_now": str((moment - timedelta(minutes=10)).timestamp()), "warning_until": int(moment.timestamp()) + 360})

    def test_the_reader_reads_their_own_time_from_the_server_and_from_the_browser(self):
        """The page and its script say the same time, zone and day for a reader, and UTC where no zone is known."""
        script = Path(finders.find("core/release.js")).read_text(encoding="utf-8")
        words = re.search(r"  function words\(target, now\) \{.*?\n  \}\n", script, re.DOTALL)[0]
        node = shutil.which("node")
        for parts, zone, said in CASES:
            moment = datetime(*parts, tzinfo=timezone.utc)
            with self.subTest(zone=zone, said=said):
                self.assertInHTML(f'<span class="release-at" data-time>{said}</span>', self.banner(moment, zone))
                if node:
                    target = int(moment.timestamp())
                    program = f"const root={{dataset:{{zone:{json.dumps(zone)}}}}};{words}process.stdout.write(words({target},{target - 600}))"
                    self.assertEqual(subprocess.run([node, "-e", program], capture_output=True, text=True, timeout=20, check=True).stdout, said)
        self.assertIn('data-zone="UTC"', render_to_string("core/components/release_warning.html", {"fly_member": "m"}))

    def test_the_label_is_the_stage_and_goes_with_the_beta(self):
        """The label is the one setting's word, and an empty setting shows no label."""
        for label, shown in (("Alpha", 1), ("Beta", 1), ("", 0)):
            with self.subTest(label=label), override_settings(INTEVIA_STAGE_LABEL=label):
                page = self.banner(datetime(2026, 12, 16, 14, 20, tzinfo=timezone.utc), "UTC")
                self.assertEqual(page.count(f'<span class="release-stage">{label}</span>'), shown)
