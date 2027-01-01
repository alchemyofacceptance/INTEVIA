"""Optional live browser proof on the disposable project test database only."""
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from core import models
from tests.test_founding_conceive import founder_with_terms,ready_client
from tests.test_founding_birth import plan_terms
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("DEMO_EVIDENCE","../proof"))
ROOT.mkdir(exist_ok=True)


def capture(page, name):
    print("Capture",name,flush=True)
    page.evaluate("window.scrollTo(0,0)")
    for width in (390,1280):
        page.set_viewport_size({"width":width,"height":850})
        # Size the capture to the page so fixed navigation stays below the words.
        height = page.evaluate("document.documentElement.scrollHeight")
        page.set_viewport_size({"width":width,"height":height})
        for mode in ("light","dark"):
            page.evaluate("mode=>document.documentElement.dataset.mode=mode",mode)
            page.wait_for_timeout(100)
            page.screenshot(path=str(ROOT/f"{name}_{width}_{mode}.png"),full_page=True,animations="disabled")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    (ROOT/f"{name}.txt").write_text(page.locator("body").inner_text())
    page.set_viewport_size({"width":390,"height":850})


def launch(pw,case):
    browser=pw.chromium.launch(executable_path=os.environ.get("DEMO_BROWSER","/tmp/chromium"),args=["--no-sandbox"])
    page=browser.new_page(viewport={"width":390,"height":850})
    page.set_default_timeout(25000)
    page.context.add_cookies([{"name":settings.SESSION_COOKIE_NAME,"value":case.cookie,"url":case.live_server_url}])
    page.on("response",lambda r: print("HTTP",r.status,r.request.resource_type,flush=True) if r.status>=400 else None)
    return browser,page


@override_settings(ALLOWED_HOSTS=["localhost","testserver"],INTEVIA_CONSTITUTION_IMPORT_OPEN=True,
                   INTEVIA_TIMED_EVENTS_WAKE=False)
class Walk(StaticLiveServerTestCase):
    def test_example(self):
        self.exercise(self.sample)
    def test_walk(self):
        self.exercise(self.walk)
    def exercise(self, journey):
        person,_ = founder_with_terms()
        plan_terms()
        from datetime import date
        from importlib import import_module
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES",version=1,
            defaults=dict(label="England and Wales", in_effect_from=date(2026,1,1),offered=True,
                content=import_module("core.migrations.0186_constitution_templates").ENGLAND_AND_WALES))
        self.cookie=ready_client(self,person).cookies[settings.SESSION_COOKIE_NAME].value
        with ThreadPoolExecutor(1) as pool:
            pool.submit(journey).result()
        if journey == self.sample:
            from core.demo_steps import steps_for
            approved = models.ConstitutionImport.objects.get(living_organism__founder_identity=person)
            self.assertEqual(steps_for(person)["constitution_imported"], approved.approved_at.date())
            return
        owner=models.LivingOrganism.objects.get(founder_identity=person)
        self.assertEqual(models.CircleParticipation.objects.filter(circle__parent_organism=owner,
                         circle__kind="GOVERNANCE").count(),4)

        from core.demo_steps import steps_for, STEPS
        recorded = steps_for(person)
        self.assertEqual({k for k, v in recorded.items() if v}, set(STEPS) - {"chair_elected","rules_confirmed","constitution_imported"})
        print("Five dated steps retained. An unapproved file gives no import credit. Confirmation of the document alone gives no rules credit. No Chair credited.")

    def sample(self):
        with sync_playwright() as pw:
            b,p=launch(pw,self)
            p.set_default_timeout(7500)
            def go(route,*args):
                p.goto(self.live_server_url+reverse(route,args=args))
            def submit(sel="button[type=submit]"):
                with p.expect_navigation(timeout=25000):
                    p.locator(sel).first.click()
            go("shell")
            assert p.get_by_text("Just trying INTEVIA?", exact=True).count()==1

            p.get_by_text("Start a demonstration organisation",exact=True).click()
            assert p.locator("[name=name]").count()==1
            go("founding-four-paths")

            p.locator('a[href="/birth/demonstration/"]').click()
            p.fill('[name=name]',"Elm Road Youth Club")
            p.wait_for_load_state("networkidle")
            def words(name, text):
                field=p.locator(f'[name={name}]')
                if field.is_visible():
                    field.fill(text)
                else:
                    editor=field.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' field ')][1]").locator('[contenteditable=true]').first
                    editor.click()
                    p.keyboard.insert_text(text)
            words("purpose","Help young people in Elm Road.")
            words('vision',"A club everyone can enjoy.")
            p.check('[name=terms]')

            submit()
            import re
            org=re.search(r"/birth/([0-9a-f-]{36})/",p.url)[1]
            from tests.test_constitution_reader import ELM_ROAD
            go("founding-germinate",org)
            p.check('[name=constitution][value=yes]')
            submit('[value=answer]')
            go("founding-constitution",org)

            p.locator("select[name=place]").select_option(index=1)
            p.locator("select[name=place]").select_option("ENGLAND_AND_WALES")
            p.locator("input[name=file]").set_input_files({"name":"example.pdf","mimeType":"application/pdf","buffer":ELM_ROAD})
            submit()
            assert "/clauses/" in p.url

            for position in range(1,8):
                go("founding-constitution-clause",org,position)
                for radio in p.locator('input[value=yes][type=radio], input[value=none][type=radio]').all():
                    radio.check()
                submit()
            go("founding-constitution-approve",org)
            for radio in p.locator('input[value=yes][type=radio]').all():
                radio.check()
            p.check('[name=checked]')
            submit()
            capture(p,"03c_approved")
            go("founding-germinate",org)
            assert "allows a Board of fewer than three" in p.locator("body").inner_text()
            assert not p.locator("[name=on_board]").count()
            capture(p,"01_minimum")
            print("Approved Elm Road sample allows two trustees. No Board path at this minimum.")
            b.close()


    def walk(self):
        with sync_playwright() as pw:
            b,p=launch(pw,self)
            def go(route,*args):
                p.goto(self.live_server_url+reverse(route,args=args))
            def submit(sel="button[type=submit]"):
                with p.expect_navigation(timeout=25000):
                    p.locator(sel).first.click()
            go("shell")
            assert p.get_by_text("Just trying INTEVIA?", exact=True).count()==1

            p.get_by_text("Start a demonstration organisation",exact=True).click()
            assert p.locator("[name=name]").count()==1
            go("founding-four-paths")

            p.locator('a[href="/birth/demonstration/"]').click()
            p.fill('[name=name]',"Fennimere Meadow Trust")
            p.wait_for_load_state("networkidle")
            def words(name, text):
                field=p.locator(f'[name={name}]')
                if field.is_visible():
                    field.fill(text)
                else:
                    editor=field.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' field ')][1]").locator('[contenteditable=true]').first
                    editor.click()
                    p.keyboard.insert_text(text)
            words("purpose","To care for Fennimere Meadow and keep it open to the community.")
            words('vision',"A meadow everyone can enjoy.")
            p.check('[name=terms]')
            capture(p,"02_start")
            submit()
            import re
            org=re.search(r"/birth/([0-9a-f-]{36})/",p.url)[1]
            from tests.test_constitution_reader import ELM_ROAD
            go("founding-germinate",org)
            p.check('[name=constitution][value=yes]')
            submit('[value=answer]')
            go("founding-constitution",org)
            capture(p,"03_upload")
            p.locator("select[name=place]").select_option(index=1)
            p.locator("select[name=place]").select_option("ENGLAND_AND_WALES")
            p.locator("input[name=file]").set_input_files({"name":"example.pdf","mimeType":"application/pdf","buffer":ELM_ROAD})
            submit()
            assert "/clauses/" in p.url
            capture(p,"03b_read")
            go("founding-germinate",org)
            p.check('[name=constitution][value=yes]')
            submit('[value=answer]')
            p.fill('[name=title]',"Fennimere Meadow Trust constitution")
            p.fill('[name=date]',"2020-04-01")
            p.check('[name=agreed][value=BOARD]')
            p.check('[name=board][value=yes]')
            submit('[value=answer]')
            p.fill('[name=smallest]',"3")
            p.fill('[name=seats]',"4")
            submit('[value=answer]')
            p.check('[name=on_board][value=yes]')
            capture(p,"04_rules")
            submit('[value=germinate]')
            go("founding-birth",org)
            p.check('[name=accept]')
            capture(p,"05_birth")
            submit()
            go("organisation_home",org)
            capture(p,"06_seat")
            submit('form[action$="/seat/"] button')
            assert p.locator("body").inner_text().count("Nothing recorded here is a real decision.")==1
            capture(p,"07_seated")

            def tap(label):
                p.get_by_text(label,exact=True).first.click()
                p.wait_for_load_state('networkidle')
            tap("Go to the Board")
            capture(p,'08_board')
            tap("Check your Board's offices")

            capture(p,"09_offices")
            tap("Back to the Board")
            tap("Decisions outside a meeting")

            p.locator('[name=answer]').nth(1).check()
            tap("Record answer")

            go("organisation_home",org)
            tap("Go to the Board")
            tap("Switch voting on without a Chair")

            p.locator('[name=chairs]').last.check()
            tap("Open the Board")

            capture(p,"10_open")
            tap("Your Board's offices")

            p.locator("[name=office]").first.check()
            tap("Ask the Board to add this office")

            capture(p,"11_no_clause")
            go("organisation_home",org)
            tap("Organisation laws")

            tap("Fennimere Meadow Trust constitution")

            tap("Ask the Board to confirm")

            tap("Go on now")

            tap("Proceed to Clarity")
            for i in range(3): tap("I am clear")

            tap("Answer this vote")

            p.locator('[name=choice]').first.check()
            tap('Submit answer')

            for who in ("Fern","Reed","Lark"): p.get_by_role("button",name="For — answer for "+who,exact=True).click()
            capture(p,"12_confirmed")
            tap("Back to Board discussion")

            tap("Start a Topic")

            p.select_option('[name=type]',label='Suggestion')
            p.fill('[name=title]',"Repair the meadow gate")
            p.locator("textarea:visible").first.fill("Replace the broken gate beside the river.")
            tap("Start Topic")

            tap("Put to a Board vote")
            tap("Go on now")
            tap("Proceed to Clarity")
            for i in range(3): tap("I am clear")
            tap("Answer this vote")
            p.locator("[name=choice]").first.check()
            tap("Submit answer")
            for who in ("Fern","Reed","Lark"): p.get_by_role("button",name="For — answer for "+who,exact=True).click()
            capture(p,"13_carried")

            tap("Back to Board discussion")
            tap("Start a Topic")
            p.select_option('[name=type]',label='Suggestion')
            p.fill('[name=title]',"Build a second entrance")
            p.locator("textarea:visible").first.fill("Add a second entrance beside the hedge.")
            tap("Start Topic")
            tap("Put to a Board vote")
            tap("Go on now")
            tap("Proceed to Clarity")
            for i in range(3): tap("I am clear")
            tap("Answer this vote")
            p.locator("[name=choice]").last.check()
            tap("Submit answer")
            for who in ("Fern","Reed","Lark"): p.get_by_role("button",name="Against — answer for "+who,exact=True).click()
            capture(p,"14_lost")
            tap("Back to Board discussion")
            tap("Repair the meadow gate")
            tap("View vote result")

            tap("Start the work")

            p.locator('[name=kind]').last.check()
            p.locator('[contenteditable=true]').first.click()
            p.keyboard.insert_text("Measure the gateway, choose a replacement and fit it.")
            p.get_by_role("button",name="Start the work",exact=True).click()
            p.wait_for_load_state("networkidle")
            capture(p,"15_project")

            p.fill('[name=a1_name]',"Measure the gate")
            p.locator('[contenteditable=true]').last.click()
            p.keyboard.insert_text("Record the width and height.")
            tap("Find")

            p.fill("[name=law_words]","constitution")
            tap("Find")

            p.locator("input[type=checkbox]:visible").first.check()
            tap("Add the laws I ticked")
            p.get_by_role("button",name="Start the work",exact=True).click()
            p.wait_for_load_state("networkidle")
            capture(p,"16_started")

            tap("See the vote")
            capture(p,"17_back")
            go("organisation_home",org)
            tap("Close this demonstration organisation")
            p.check("[name=understood]")
            capture(p,"18_close")
            submit()
            assert "Its record stays" in p.locator("body").inner_text()
            capture(p,"19_closed")
            go("shell")
            capture(p,"20_after")


            for label in ("Repair the meadow gate", "Build a second entrance", "[DEMO]", "Fern"):
                assert label not in p.locator("body").inner_text()
            assert p.goto(self.live_server_url+reverse("organisation_home",args=[org])).status==404
            b.close()
