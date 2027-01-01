"""Download the file the website offers, choose it and approve the learner's copy."""
from pathlib import Path
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from core import models
from core.demo_steps import steps_for
from tests import demo_walk849 as browser


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"], INTEVIA_CONSTITUTION_IMPORT_OPEN=True,
                   INTEVIA_TIMED_EVENTS_WAKE=False)
class Example(StaticLiveServerTestCase):
    def test_sample(self):
        browser.Walk.exercise(self, self.sample)
        copy = models.ConstitutionImport.objects.get()
        self.assertIsNotNone(copy.approved_at)
        self.assertEqual(steps_for(copy.approved_by)["constitution_imported"], copy.approved_at.date())
        print("Founder approval date matches the import credit.")

    def sample(self):
        with browser.sync_playwright() as pw:
            b, p = browser.launch(pw, self)
            p.goto(self.live_server_url + reverse("shell"))
            p.get_by_text("Start a demonstration organisation", exact=True).click()
            p.fill("[name=name]", "Fennimere Meadow Trust")
            p.wait_for_load_state("networkidle")
            for name, words in (("purpose", "Care for Fennimere Meadow."), ("vision", "A meadow open to everyone.")):
                field = p.locator(f"[name={name}]")
                if field.is_visible():
                    field.fill(words)
                else:
                    field.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' field ')][1]").locator('[contenteditable=true]').first.click()
                    p.keyboard.insert_text(words)
            p.check("[name=terms]")
            def submit(selector="button[type=submit]"):
                with p.expect_navigation():
                    p.locator(selector).first.click()
            submit()
            import re
            org = re.search(r"/birth/([0-9a-f-]{36})/", p.url)[1]
            def go(name, *args):
                p.goto(self.live_server_url + reverse("founding-constitution" + name, args=[org, *args]))
            p.goto(self.live_server_url + reverse("founding-germinate", args=[org]))
            def check_offer():
                panel = p.locator("main > h1 ~ aside.notice.info:has(a[download]):has(~ form)")
                self.assertEqual(panel.count(), 1)
                self.assertEqual(panel.locator("strong").inner_text(), "No constitution to hand?")
                self.assertEqual(panel.locator("p").nth(1).inner_text(),
                                 "Use the one of Fennimere Meadow Trust, a made-up charity.")
                self.assertEqual(panel.locator("a[download]").inner_text(), "Download it (PDF)")

            check_offer()
            browser.capture(p, "01_offer")
            self.assertEqual(p.locator("a[download]").count(), 1)
            p.check("[name=constitution][value=yes]")
            submit("[value=answer]")
            go("")
            check_offer()
            browser.capture(p, "02_file")
            with p.expect_download() as saved:
                p.locator("a[download]").click()
            data = saved.value.path().read_bytes()
            example = Path("core/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf")
            self.assertEqual(data, example.read_bytes())
            self.assertEqual(p.locator("input[name=file]").input_value(), "")
            p.select_option("select[name=place]", "ENGLAND_AND_WALES")
            p.locator("input[name=file]").set_input_files({"name": example.name, "mimeType": "application/pdf", "buffer": data})
            submit()
            browser.capture(p, "02b_clauses")
            self.assertIn("Checked 0 of 18", p.locator("body").inner_text())
            for i in range(1,19):
                go("-clause", i)
                for group in p.locator("fieldset").all():
                    radios = group.locator("input[type=radio][name^=fact-]")
                    if not radios.count():
                        continue
                    if radios.first.get_attribute("value") == "none" and "majority" in group.inner_text().lower():
                        group.locator("input[type=text]").fill("A majority of all the charity trustees.")
                    else:
                        radios.first.check()
                if i == 10:
                    browser.capture(p, "02c_majority")
                submit()
                if p.url.endswith(f"/{i}/"):
                    browser.capture(p, "review")
                    raise AssertionError(i)
            go("-approve")
            for radio in p.locator("input[value=yes][type=radio]").all():
                radio.check()
            p.check("[name=checked]")
            submit()
            go_url = self.live_server_url + reverse("founding-germinate", args=[org])
            p.goto(go_url)
            browser.capture(p, "02d_approved")
            self.assertIn("copy of your constitution is approved", p.locator("body").inner_text())
            b.close()
