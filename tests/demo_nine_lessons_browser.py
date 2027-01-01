"""Live browser proof of the imported Board Course, without fabricated step witnesses."""
from datetime import timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from core import models
from core.demo_steps import steps_for
from src.intevia.services import root_genesis, public_courses
from tests import demo_walk849 as browser, root_genesis_support, s015_0021_support as support
from tests.test_founding_conceive import founder_with_terms, ready_client
from tests.test_founding_birth import plan_terms
from tests.test_publish_board_course import import_course

@override_settings(ALLOWED_HOSTS=['localhost', 'testserver'], INTEVIA_CONSTITUTION_IMPORT_OPEN=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class NineLessons(StaticLiveServerTestCase):
    def test_two_learners_nine_lessons_live(self):
        root = root_genesis.execute(root_genesis_support.command())
        self.assertIn("Release 1 sealed", import_course())
        release = models.CourseRelease.objects.get()
        self.assertEqual(release.size, 9)
        self.offer = public_courses.open_offer(credential=root.founder_identity.credential, reference=release.reference)
        self.first, _ = founder_with_terms()
        self.second, _ = founder_with_terms()
        plan_terms()
        from datetime import date
        from importlib import import_module
        models.ConstitutionTemplate.objects.get_or_create(jurisdiction="ENGLAND_AND_WALES", version=1,
            defaults=dict(label="England and Wales", in_effect_from=date(2026,1,1), offered=True,
                content=import_module("core.migrations.0186_constitution_templates").ENGLAND_AND_WALES))
        self.cookie = ready_client(self, self.first).cookies[settings.SESSION_COOKIE_NAME].value
        self.second_cookie = ready_client(self, self.second).cookies[settings.SESSION_COOKIE_NAME].value
        self.day = support.database_now().date()
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self.sample).result()
        first = models.PublicCourseTaking.objects.get(learner=self.first)
        second = models.PublicCourseTaking.objects.get(learner=self.second)
        marks = list(first.progress.order_by("lesson__position").values_list("lesson__position", "method", "done_on"))
        self.assertEqual(marks, [(i,"DOING" if i < 9 else "OWN_MARK",self.day) for i in range(1,10)])
        self.assertEqual(first.end_kind, "FINISHED")
        self.assertEqual(second.progress.count(), 0)
        self.assertIsNone(second.ended_at)
        self.assertTrue(all(steps_for(self.first).values()))
        self.assertFalse(any(steps_for(self.second).values()))
        activities = models.ServiceProjectActivity.objects.filter(project__living_organism__founder_identity=self.first).order_by('position')
        self.assertEqual(list(activities.values_list('title','planned_start','planned_finish','status')), [
            (title,self.day+timedelta(days=i*7),self.day+timedelta(days=(i+1)*7-1),status)
            for i,(title,status) in enumerate([('Ask for two prices','COMPLETE'),('Choose a carpenter','NOT_STARTED'),('Hang the gate','NOT_STARTED')])])
        print("First learner:", marks, "; FINISHED. Second learner: 0 marks; no demo dates.", flush=True)

    def sample(self):
        with browser.sync_playwright() as pw:
            import os
            b = pw.chromium.launch(executable_path=os.environ.get('DEMO_BROWSER','/tmp/chromium'), args=['--no-sandbox'])
            context = b.new_context(viewport={'width':390,'height':850})
            context.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':self.cookie,'url':self.live_server_url}])
            p = context.new_page()
            p.set_default_timeout(25000)
            context.on('response',lambda r: print('HTTP',r.status,r.request.resource_type,flush=True) if r.status>=400 else None)
            p.goto(self.live_server_url + reverse('shell'))
            root = browser.ROOT
            fern = False
            L = p.locator

            def body():
                return L('body').inner_text()

            def cap(n, key=False):
                print('Step', n, flush=True)
                (root / (n + '.txt')).write_text(body())
                if key and n in ('08j_progress', '08f_started'):
                    browser.capture(p, n)

            # The Course stays open in a separate tab of the same browser/context.
            course = p.context.new_page()
            course.set_default_timeout(25000)
            offer_url = self.live_server_url + reverse('public_course_offer', args=[self.offer.pk])
            course.goto(offer_url)
            browser.capture(course, 'course_first_page')
            course.get_by_role('button', name='Take this Course', exact=True).click()
            course.wait_for_load_state('networkidle')
            course_url = course.url
            self.assertIn('0 of 9 lessons done', course.locator('body').inner_text())
            browser.capture(course,'course_taken_at_start')
            titles = ('Start your demo','Bring your constitution','Seat your Board','Confirm your rules',
                      'Elect your Chair','Make a decision','When a vote is lost','Turn a decision into work','Look back')

            def lesson(i):
                if i == 1:
                    course.get_by_role('link', name=titles[0], exact=True).click()
                else:
                    course.get_by_role('link', name=f'Go on to lesson {i}', exact=True).click()
                course.wait_for_load_state('networkidle')
                self.assertIn(f'Lesson {i} of 9', course.locator('body').inner_text())
                (root / f'lesson_{i:02d}_before.txt').write_text(course.locator('body').inner_text())
                if i in (2,4,9):
                    browser.capture(course, f'lesson_{i:02d}_whole')
                print('Open lesson', i, titles[i-1], flush=True)

            def done(i):
                if i < 9:
                    course.get_by_role('button', name='Check my demonstration', exact=True).click()
                else:
                    course.get_by_role('button', name='Mark lesson done', exact=True).click()
                course.wait_for_load_state('networkidle')
                words = course.locator('body').inner_text()
                (root / f'lesson_{i:02d}_after.txt').write_text(words)
                self.assertIn('Done', words)
                self.assertTrue(course.get_by_role('heading', name='Done', exact=True).count())
                print('Lesson done', i, flush=True)
                if i < 9:
                    lesson(i+1)

            lesson(1)
            cap('00_home')
            p.get_by_text('Start a demonstration organisation', exact=True).click()
            p.fill('[name=name]', 'Fennimere Meadow Trust')
            p.wait_for_load_state('networkidle')
            for name, words in (('purpose', 'To care for Fennimere Meadow and keep it open to everyone.'), ('vision', 'A meadow that everyone can enjoy.')):
                field = p.locator(f'[name={name}]')
                if field.is_visible():
                    field.fill(words)
                else:
                    field.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' field ')][1]").locator('[contenteditable=true]').first.click()
                    p.keyboard.insert_text(words)
            p.check('[name=terms]')

            def submit(selector='button[type=submit]'):
                with p.expect_navigation():
                    p.locator(selector).first.click()
            cap('00_start')
            submit()
            cap('01_conceived')
            import re
            org = re.search('/birth/([0-9a-f-]{36})/', p.url)[1]

            def go(name, *args):
                p.goto(self.live_server_url + reverse('founding-constitution' + name, args=[org, *args]))
            self.assertIn('[DEMO]', body())
            done(1)
            p.get_by_text('Continue', exact=True).first.click()
            cap('01_offer')
            self.assertEqual(p.locator('a[download]').count(), 1)
            with p.expect_download() as saved:
                p.locator('a[download]').click()
            p.check('[name=constitution][value=yes]')
            submit('[value=answer]')
            p.get_by_text('Read it from its file', exact=True).click()
            cap('02_file')
            data = saved.value.path().read_bytes()
            example = Path('core/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf')
            self.assertEqual(data, example.read_bytes())
            self.assertEqual(p.locator('input[name=file]').input_value(), '')
            p.select_option('select[name=place]', 'ENGLAND_AND_WALES')
            p.locator('input[name=file]').set_input_files({'name': example.name, 'mimeType': 'application/pdf', 'buffer': data})
            submit()
            cap('02b_clauses')
            self.assertIn('Checked 0 of 18', p.locator('body').inner_text())
            # Read the two visible groups in their order; no query modifies their state.
            groups = L('details.forum-group')
            self.assertEqual(groups.count(), 2)
            links = []
            for group in groups.all():
                links += [a.get_attribute('href') for a in group.locator('a').all()]
            self.assertEqual(len(links), 18)
            # Extract the downloaded original for side-by-side reading of all eighteen.
            import subprocess
            original = subprocess.run(['pdftotext','-layout',str(saved.value.path()),'-'],check=True,capture_output=True,text=True).stdout
            (root/'original_constitution_text.txt').write_text(original)
            originals = dict((int(number), ' '.join(words.split()))
                             for number, words in re.findall(r'(?ms)^\s*(\d+)\. (.*?)(?=^\s*\d+\. |\Z)', original))
            self.assertEqual(set(originals),set(range(1,19)))
            for href in links:
                i = int(href.rstrip('/').split('/')[-1])
                link = L(f'a[href="{href}"]')
                group = link.locator('xpath=ancestor::details[1]')
                if group.get_attribute('open') is None:
                    group.locator('summary').click()
                link.click()
                cap(f'02_clause_{i:02d}')
                copied = ' '.join(L('[name=words]').input_value().split())
                self.assertTrue(originals[i].endswith(copied) and copied, f'Clause {i} differs from the original')
                (root/f'02_clause_{i:02d}_comparison.txt').write_text(
                    f'Original: {originals[i]}\nINTEVIA copy: {copied}\n')
                for group in p.locator('fieldset').all():
                    radios = group.locator('input[type=radio][name^=fact-]')
                    if not radios.count():
                        continue
                    if radios.first.get_attribute('value') == 'none' and 'majority' in group.inner_text().lower():
                        group.locator('input[type=text]').fill('A majority of all the charity trustees.')
                    else:
                        radios.first.check()
                if i == 10:
                    cap('02c_majority', True)
                submit()
                if p.url.endswith(f'/{i}/'):
                    cap('review')
                    raise AssertionError(i)
            p.get_by_text('Go to approval', exact=True).click()
            for radio in p.locator('input[value=yes][type=radio]').all():
                radio.check()
            p.check('[name=checked]')
            submit()
            self.assertEqual(p.url, self.live_server_url + reverse('founding-germinate', args=[org]))
            cap('02d_approved', True)
            self.assertIn('copy of your constitution is approved', p.locator('body').inner_text())

            def click(x):
                x.first.click(timeout=30000)
                p.wait_for_load_state('networkidle')

            def t(txt):
                click(p.get_by_text(txt, exact=True))

            def c(sel):
                click(L(sel))

            def check(sel):
                L(sel).first.check()

            def fill(sel, v):
                L(sel).first.fill(v)

            def btn(txt):
                click(p.get_by_role('button', name=txt, exact=True))

            def home():
                p.goto(self.live_server_url + reverse('organisation_home', args=[org]))

            def board():
                home()
                t('Go to the Board')
            self.assertEqual(L('[name=date]').input_value(), '2026-05-01')
            check('[name=agreed][value=FIRST_TRUSTEES]')
            self.assertEqual(L('[name=resolution]').input_value(), '')
            check('[name=board][value=yes]')
            fill('[name=smallest]', '3')
            fill('[name=seats]', '9')
            check('[name=on_board]')
            cap('02e_details')
            c('[value=germinate]')
            cap('02g_germinated')
            if L('[value=germinate]').count():
                c('[value=germinate]')
                cap('02g_confirmed')
            t('Continue')
            check('[name=accept]')
            cap('02h_birth')
            submit()
            done(2)
            home()
            cap('03a_seat')
            btn('Seat the made-up trustees')
            cap('03b_seated', True)
            t('Go to the Board')
            cap('03c_board')
            t("Check your Board's offices")
            cap('03d_offices')
            check('[name=yes_CHAIR]')
            t('Add the offices I ticked')
            cap('03e_added')
            t('Back to the Board')
            done(3)
            t('Decisions outside a meeting')
            cap('04a_outside')
            check('[value=YES]')
            p.select_option('[name=clause]', label='13 · Use of electronic communications')
            t('Record answer')
            board()
            t('Check how your organisation votes')
            cap('04b_rules', True)
            for name, v in [('members', 'NO'), ('abstain', 'YES'), ('participates', 'YES')]:
                check(f'[name={name}][value={v}]')
            t('Save these answers')
            t('What INTEVIA read is our rule')
            t('I choose this rule for Discussion')
            tap = t
            cap('04c_checked')
            tap('Go to your Board')
            cap('04d_switch')
            tap('Switch voting on')
            cap('04e_open')
            check('[name=chairs][value=no]')
            tap('Open the Board')
            cap('04f_opened')
            t('Back to organisation')
            tap('Organisation laws')
            cap('04g_laws')

            def prepare(k):
                tap('Go on now')
                cap(k + '1_prepare')
                tap('Proceed to Clarity')
                cap(k + '2_clarity')

            def others(k, choice='For', people=('Fern', 'Reed', 'Lark')):
                for who in people:
                    p.get_by_role('button', name=choice + ' — answer for ' + who, exact=True).click(timeout=12000)
                cap(k + '4_result', True)

            def vote(k):
                for i in range(3):
                    tap('I am clear')
                tap('Answer this vote')
                check('[name=choice]')
                cap(k + '3_vote')
                tap('Submit answer')
                others(k)
            tap('Constitution of Fennimere Meadow Trust')
            cap('04h_confirm')
            tap('Ask the Board to confirm')
            cap('04i_wait')
            prepare('04j')
            vote('04j')
            self.assertIn('Confirmed by the Board',body())
            done(4)
            board()
            tap('State the election rule')
            cap('05a_rule')
            fill('[name=clause]', '8')
            fill('[name=term_length]', '1')
            check('[name=second][value=yes]')
            fill('[name=nomination_days]', '7')
            tap('Check the rule')
            cap('05b_check')
            tap("Put it to the Board's vote")
            cap('05c_rule_topic')
            prepare('05d')
            vote('05d')
            board()
            cap('05e_call')
            tap('Nominate for Chair')
            cap('05f_nominate')
            p.select_option('[name=person]', label='Fern' if fern else L('[name=person] option').last.inner_text().strip())
            btn('Nominate for Chair')
            cap('05g_candidate')
            tap("Go to the election in the Board's discussion")
            cap('05h_election', True)
            if fern:
                btn('Accept the nomination for Fern')
                cap('05i_consent')
            c('#demonstration-answers article:nth-of-type(2) button')
            check('#demo-wait [name=choice][value=now]')
            cap('05j_second')
            c('#demo-wait button')
            cap('05k_ballot')
            for i in range(3):
                tap('I am clear')
            cap('05l_voting')
            check('[value=QUALIFIED]')
            tap('Submit my vote')
            cap('05m_my_vote')
            for i in range(3):
                L('#demonstration-answers article').nth(i).locator('button').first.click(timeout=30000)
            cap('05n_result', True)
            self.assertIn('Election result',body())
            done(5)
            tap('Back to Board discussion')
            cap('06a_discussion')
            tap('Start a Topic')
            cap('06b_start')

            def suggest(title, words, k):
                p.select_option('[name=type]', label='Suggestion')
                fill('textarea:visible', words)
                fill('[name=title]', title)
                cap(k + 'c_suggestion')
                tap('Start Topic')
                cap(k + 'd_topic')
                tap('Put to a Board vote')
                cap(k + 'e_wait')
            suggest('Repair the meadow gate', 'Repair the broken gate beside the river to keep the meadow open.', '06')
            prepare('06f')
            fill('#demonstration-answers [name=markdown]', 'Can people still get into the meadow during repairs?')
            tap('Ask a question')
            cap('06g_question', True)

            def write(words):
                L('[contenteditable=true]:visible').last.click()
                p.keyboard.insert_text(words)
            p.select_option('[name=quote]', label='Post 2')
            write('Yes. The upper gate will stay open.')
            tap('Post reply')
            cap('06h_reply')
            vote('06i')
            tap('View vote result')
            cap('06j_decision')
            if not fern:
                tap('Record the reasons')
                cap('06k_reasons')
            else:
                assert 'Record the reasons' not in body()
                cap('06k_fern', True)
            if not fern:
                tap('Raise to critical')
                cap('06l_critical')
                for name, value in [('decided', 'We will repair the meadow gate.'), ('why', 'We want to keep the riverside path open.'), ('set_aside', 'We set aside closing the path because it would cut off access.'), ('again_if', 'The repair costs more than a replacement.')]:
                    fill('[name=' + name + ']', value)
                tap('Record the reasons')
                cap('06m_recorded', True)
            done(6)
            tap('Back to Topic')
            tap('Back to Board discussion')
            tap('Start a Topic')
            suggest('Build a car park on the meadow', 'Lay tarmac on the meadow for a car park.', '07')
            prepare('07f')
            L('#demonstration-answers [name=basis]').last.fill('My brother lays tarmac.')
            cap('07g_declare')
            L('#demonstration-answers article').last.get_by_text('Declare a conflict', exact=True).click(timeout=30000)
            cap('07h_conflict', True)
            for i in range(2):
                tap('I am clear')
            cap('07i_count')
            tap('Answer this vote')
            cap('07j_choices')
            check('[name=choice][value=NOT_QUALIFIED]')
            tap('Submit answer')
            others('07k', 'Against', ('Fern', 'Reed'))
            tap('View vote result')
            cap('07l_lost')
            self.assertIn('Not carried', body())
            self.assertIn('4 trustees were in office',body())
            self.assertIn('3 could vote and 1 could not',body())
            done(7)
            tap('Back to Topic')
            tap('Back to Board discussion')
            tap('Repair the meadow gate')
            tap('View vote result')
            tap('Start the work')
            cap('08a_work')
            # The radio's ordinary JavaScript change submits its displayed form.
            # Wait for the actual navigation, not the hidden no-JS fallback button.
            with p.expect_navigation():
                check('[value=several]')
            L('[name=a1_name]').wait_for(state='visible')
            p.wait_for_load_state('networkidle')
            fill('[name=due]', (self.day + timedelta(days=40)).isoformat())
            cap('08b_project')
            cap('08c_plan')

            def editor(i, words):
                field = L('[contenteditable=true]:visible').nth(i)
                field.click()
                p.keyboard.press('Control+a')
                p.keyboard.insert_text(words)
            editor(0, 'Keep the path open and repair the meadow gate.')

            def activities():
                for num, (title, desc) in enumerate([('Ask for two prices', 'Ask two local carpenters for written prices.'), ('Choose a carpenter', 'Compare both prices and agree a start date.'), ('Hang the gate', 'Fit the gate and check it opens and closes.')], 1):
                    fill(f'[name=a{num}_name]', title)
                    editor(num, desc)
                    fill(f'[name=a{num}_planned_start]', (self.day + timedelta(days=(num-1)*7)).isoformat())
                    fill(f'[name=a{num}_planned_finish]', (self.day + timedelta(days=num*7-1)).isoformat())
                    if num < 3:
                        tap('Add another activity')
                fill('[name=law_words]', 'constitution')
                tap('Find')
                cap('08d_law')
            activities()
            check('[name=law_new]')
            tap('Add the laws I ticked')
            cap('08e_ready')
            btn('Start the work')
            cap('08f_started', True)
            project_url = p.url
            tap('Ask for two prices')
            cap('08g_activity')
            tap('Take this activity')
            cap('08h_taken')
            activity_url = p.url
            p.goto(project_url)
            browser.capture(p, '08_plan_in_progress')
            self.assertTrue(L('.plan-bar.purple').count())
            p.goto(activity_url)
            write('We asked two carpenters for written prices.')
            tap('Mark this activity complete')
            cap('08i_done')
            p.goto(project_url)
            cap('08j_progress', True)
            self.assertIn('1 of 3', body())
            self.assertTrue(L('.plan-bar.green').count())
            legend=L('.plan-legend')
            for colour in ('purple','green','amber','red'):
                self.assertTrue(legend.locator('.plan-sample.'+colour).count())
                self.assertNotEqual(legend.locator('.plan-sample.'+colour).first.evaluate('el=>getComputedStyle(el).backgroundColor'), 'rgba(0, 0, 0, 0)')
            for mode in ('light','dark'):
                p.evaluate("mode=>document.documentElement.dataset.mode=mode",mode)
                colours={colour:legend.locator('.plan-sample.'+colour).first.evaluate('el=>getComputedStyle(el).backgroundColor')
                         for colour in ('purple','green','amber','red')}
                self.assertEqual(len(set(colours.values())),4)
                print('Chart samples',mode,colours,flush=True)
            done(8)
            board()
            cap('09a_board')
            tap('Minutes and decisions')
            cap('09b_dates')
            fill('[name=start]', self.day.isoformat())
            fill('[name=end]', self.day.isoformat())
            tap('Show these dates')
            cap('09c_minutes', True)
            self.assertIn('Repair the meadow gate', body())
            self.assertIn('Build a car park on the meadow', body())
            self.assertIn('4 trustees were in office', body())
            self.assertIn('3 could vote and 1 could not', body())
            self.assertIn("In the Chair's words", body())
            self.assertIn('We set aside closing the path',body())
            self.assertIn('The repair costs more than a replacement',body())
            board()
            tap('Open the discussion')
            cap('09d_discussion')
            tap('Repair the meadow gate')
            tap('View vote result')
            cap('09e_gate', True)
            assert ('We set aside closing the path' in body()) == (not fern)
            click(L('a').filter(has_text='Repair the meadow gate').last)
            cap('09f_work', True)
            assert '1 of 3' in body()
            done(9)
            course.get_by_role('link', name='Back to your Course', exact=True).click()
            course.wait_for_load_state('networkidle')
            self.assertIn('9 of 9 lessons done', course.locator('body').inner_text())
            self.assertIn('Finished', course.locator('body').inner_text())
            browser.capture(course,'course_finished')
            course.get_by_text('‹ My Courses', exact=True).click()
            course.wait_for_load_state('networkidle')
            browser.capture(course,'my_courses_end')
            self.assertIn('Finished', course.locator('body').inner_text())
            # Another authenticated person, same browser but separate context.
            second = b.new_context(viewport={'width':390,'height':850})
            second.add_cookies([{'name':settings.SESSION_COOKIE_NAME,'value':self.second_cookie,'url':self.live_server_url}])
            q = second.new_page()
            q.goto(offer_url)
            q.get_by_role('button', name='Take this Course', exact=True).click()
            q.wait_for_load_state('networkidle')
            self.assertIn('0 of 9 lessons done', q.locator('body').inner_text())
            self.assertNotIn('By doing', q.locator('body').inner_text())
            browser.capture(q,'second_learner_begin')
            q.goto(self.live_server_url + reverse('shell'))
            self.assertNotIn('Fennimere Meadow Trust', q.locator('body').inner_text())
            self.assertIn('Start a demonstration organisation', q.locator('body').inner_text())
            (root / 'second_learner_home.txt').write_text(q.locator('body').inner_text())
            q.goto(self.live_server_url + reverse('f0-you')+'?tab=education')
            self.assertNotIn('9 of 9',q.locator('body').inner_text())
            browser.capture(q,'second_learner_my_courses')
            denied = q.goto(course_url)
            self.assertEqual(denied.status,404)
            self.assertNotIn('Fennimere Meadow Trust',q.locator('body').inner_text())
            (root/'second_learner_first_course_refused.txt').write_text(q.locator('body').inner_text())
            b.close()
