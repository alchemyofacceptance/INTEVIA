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
        page.set_viewport_size({"width":width,"height":1200 if name == "15_close" else 850})
        for mode in ("light","dark"):
            page.evaluate("mode=>document.documentElement.dataset.mode=mode",mode)
            page.wait_for_timeout(100)
            page.screenshot(path=str(ROOT/f"{name}_{width}_{mode}.png"),full_page=name not in ("00_home","01_entry"),animations="disabled")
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
class Browser(StaticLiveServerTestCase):
    def test_walk(self):
        person,_ = founder_with_terms()
        plan_terms()
        from datetime import date
        from importlib import import_module
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES",version=1,
            defaults=dict(label="England and Wales", in_effect_from=date(2026,1,1),offered=True,
                content=import_module("core.migrations.0186_constitution_templates").ENGLAND_AND_WALES))
        self.cookie=ready_client(self,person).cookies[settings.SESSION_COOKIE_NAME].value
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self.walk).result()
        owner=models.LivingOrganism.objects.get(founder_identity=person)
        self.assertEqual(models.CircleParticipation.objects.filter(circle__parent_organism=owner,
                         circle__kind="GOVERNANCE").count(),4)

        from core.demo_steps import steps_for, STEPS
        recorded = steps_for(person)
        self.assertEqual({k for k, v in recorded.items() if v}, {"started", "board_seated"})
        print("Closed browser room retains start and seating. No credit for reading alone.")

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
            capture(p,"00_home")
            p.get_by_text("Start a demonstration organisation",exact=True).click()
            assert p.locator("[name=name]").count()==1
            go("founding-four-paths")
            capture(p,"01_entry")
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
            p.locator("input[name=file]").set_input_files({"name":"empty.pdf","mimeType":"application/pdf","buffer":b"%PDF-1.4"})
            submit()
            assert "could not read" in p.locator("body").inner_text().lower()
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
            p.get_by_text("Close this demonstration organisation",exact=True).click()
            p.check("[name=understood]")
            capture(p,"15_close")
            submit()
            assert "Its record stays" in p.locator("body").inner_text()
            capture(p,"16_closed")
            assert p.goto(self.live_server_url+reverse("organisation_home",args=[org])).status==404
            assert p.goto(self.live_server_url+reverse("demo-start")).status==200
            print("Closed, old page refused, new start available.",flush=True)
            b.close()
