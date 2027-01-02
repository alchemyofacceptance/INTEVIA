import shutil
import subprocess
from pathlib import Path
from secrets import token_bytes
from unittest.mock import patch

from core import board_seats, models, sealed_editors
from src.intevia.services.clock import database_now

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from tests import test_law_acts as laws
from tests.test_board_meeting_called import board
from tests.test_sealed_board import scope
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_SEALED_BOARD=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class SealedPages(TransactionTestCase):
    def setUp(self):
        self.lo, (self.owner, self.chair, self.third) = board(chairs=(1,))
        self.org, self.circle = scope(self.lo)
        self.writer = signed_in(self.chair)
        self.start = reverse('seal_new', args=[self.org, 'discussion'])
        self.index = reverse('sealed_records', args=[self.org])

    def test_confirmation(self):
        """Only the authorised, confirmed warning creates a member-visible seal, once."""
        library = reverse('organisation_library', args=[self.org])
        circle = reverse('circle_page', args=[self.org, self.circle])
        with self.settings(INTEVIA_SEALED_BOARD=False):
            for path in (library, circle):
                self.assertNotContains(self.writer.get(path), self.index)
            self.assertEqual(self.writer.get(self.start).status_code, 404)
        for path in (library, circle):
            self.assertContains(self.writer.get(path), self.index)
        self.assertContains(self.writer.get(self.index), self.start)
        self.assertEqual(signed_in(self.third).get(self.start).status_code, 404)
        page = self.writer.get(self.start)
        for phrase in ('even if it is about them', 'manage its backups', 'when their seat ends'):
            self.assertContains(page, phrase)
        data = dict(confirmation=page.context['confirmation'], action='cancel')
        self.assertRedirects(self.writer.post(self.start, data), circle, fetch_redirect_response=False)
        self.assertContains(self.writer.get(self.index), 'nothing yet')
        data['action'] = 'seal'
        self.assertEqual(self.writer.post(self.start.replace('discussion', 'document'), data).status_code, 404)
        path = self.writer.post(self.start, data).url
        self.assertEqual(path, self.writer.post(self.start, data).url)
        member = signed_in(laws.add_member(self.lo))
        record = member.get(path)
        for phrase in ('Sealed discussion 1', ', Chair,', ' UTC', 'not voted yet'):
            self.assertContains(record, phrase)
        self.assertIn('no-store', record['Cache-Control'])
        self.assertEqual(self.client.get(path).status_code, 404)

    def open_record(self, kind):
        self.enterContext(self.settings(INTEVIA_SEALED_BOARD_KEYS={1: token_bytes(32)}))
        start = reverse('seal_new', args=[self.org, kind])
        post = dict(action='seal', confirmation=self.writer.get(start).context['confirmation'])
        public = self.writer.post(start, post).url
        key = self.writer.get(public).context['record']['key']
        return public, key, reverse('sealed_words', args=[self.org, key])

    def test_discussion(self):
        """Only seated authors revise their own posts and only trustees receive the complete discussion."""
        public, key, path = self.open_record('discussion')
        third = signed_in(self.third)
        outsider = signed_in(laws.add_member(self.lo))
        self.assertNotContains(outsider.get(public), path)
        self.assertEqual(outsider.get(path).status_code, 404)
        self.assertNotContains(third.get(path), '<textarea')
        form = self.writer.get(path)
        data = dict(edit=form.context['edit'], heading='Marsh path', words='First <em>word</em>')
        self.assertEqual(third.post(path, data).status_code, 404)
        for _ in range(2):
            self.assertEqual(self.writer.post(path, data).url, path)
        view = third.get(path)
        self.assertContains(view, 'First &lt;em&gt;word&lt;/em&gt;', count=1)
        self.assertNotContains(view, 'Revise my words')
        self.assertNotContains(view, 'data-draft-baseline')
        self.assertNotIn(b'Marsh path', view.content.split(b'</title>')[0])
        self.assertIn('no-store', view['Cache-Control'])
        # A browser gives a form from a page with a stricter policy no origin, and Django then refuses to save it.
        self.assertEqual(view['Referrer-Policy'], 'same-origin')
        self.assertEqual(third.post(path, dict(edit=view.context['edit'], words='Winter reply')).url, path)
        head, reply = third.get(path).context['posts']
        def revision(row):
            return reverse('sealed_revise', args=[self.org, key, row['entry'].version])
        self.assertEqual(third.get(revision(head)).status_code, 404)
        self.assertEqual(self.writer.get(revision(reply)).status_code, 404)
        edit = revision(reply)
        change = dict(edit=third.get(edit).context['edit'], words='Spring reply')
        self.assertEqual(third.post(edit, change).url, path)
        self.assertEqual(third.post(edit, {**change, 'words': 'Stale'}).status_code, 404)
        for marker in ('Winter reply', 'Spring reply', 'Marsh path'):
            self.assertContains(self.writer.get(path), marker)
            self.assertNotContains(outsider.get(public), marker)
        check = reverse('sealed_check', args=[self.org, key])
        headers = {'X-Board-Reader': view.context['reader']}
        self.assertEqual(third.get(check, headers=headers).status_code, 204)
        board_info = board_seats._board(self.lo)
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.third)
        seat = models.CircleParticipation.objects.get(membership=member, circle=board_info['circle'])
        draw = sealed_editors.render

        board_seats.record_term(self.owner, self.lo, board_info, member.pk, seat.seat_id, database_now().date(), False)
        self.assertContains(third.get(path), "Winter reply")
        self.assertEqual(third.get(check, headers=headers).status_code, 204)

        def expire(*args):
            response = draw(*args)
            self.assertTrue(board_seats.end_seat(self.third.credential, self.lo, board_info, member.pk, 'notice', database_now().date()))
            return response

        with patch.object(sealed_editors, 'render', side_effect=expire) as drawn:
            self.assertNotContains(third.get(path), 'Winter reply', status_code=404)
            drawn.assert_called_once()
        self.assertContains(third.get(path), 'Winter reply')
        board_seats.end_seat(self.third.credential, self.lo, board_info, member.pk, 'notice', database_now().date())
        self.assertEqual(third.get(check, headers=headers).status_code, 404)
        self.assertEqual(third.get(path).status_code, 404)
        self.assertEqual(third.post(path, dict(edit=view.context['edit'], words='Late')).status_code, 404)
        self.assertNotContains(third.get(public), path)


@override_settings(INTEVIA_SEALED_BOARD=True, INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class DocumentPages(TransactionTestCase):
    def test_editions(self):
        """The meeting sealer writes first and the standing officer writes next even during that meeting."""
        from core import meeting_leader
        from tests.test_board_meeting import together
        from tests.test_board_meeting_called import called
        from tests.test_sealed_versions import ordinary_counts
        from tests.test_who_leads_the_meeting import nominate

        self.enterContext(self.settings(INTEVIA_SEALED_BOARD_KEYS={1: token_bytes(32)}))
        meeting, (owner, chair, third, leader) = called(4)
        org = meeting.board.parent_organism.organism_id
        together(meeting, (owner, third, leader))
        nomination = nominate(meeting, owner, leader)
        for person in (third, leader):
            meeting_leader.answer(meeting, person, nomination.pk, True)
        first, next_writer, reader = map(signed_in, (leader, chair, third))
        start = reverse('seal_in_meeting', args=[org, meeting.meeting_uuid, 'document'])
        public = first.post(start, dict(action='seal', confirmation=first.get(start).context['confirmation'])).url
        key = first.get(public).context['record']['key']
        path = reverse('sealed_words', args=[org, key])
        before = ordinary_counts()
        self.assertNotContains(next_writer.get(path), '<textarea')
        form = first.get(path)
        self.assertContains(form, 'chosen meeting chair')
        self.assertEqual(first.post(path, dict(edit=form.context['edit'], heading='Willow', words='First edition')).url, path)
        shown = next_writer.get(path)
        self.assertContains(shown, 'Write a new edition')
        edit = reverse('sealed_revise', args=[org, key, shown.context['latest']['entry'].version])
        self.assertEqual(first.get(edit).status_code, 404)
        form = next_writer.get(edit)
        self.assertContains(form, 'writing as Chair')
        data = dict(edit=form.context['edit'], heading='Revised willow', words='Second <b>edition</b>')
        self.assertEqual(next_writer.post(edit, data).url, path)
        self.assertEqual(next_writer.get(edit).status_code, 404)
        history = reader.get(path)
        for text in ('First edition', 'Second &lt;b&gt;edition&lt;/b&gt;', 'Earlier editions', 'chosen meeting chair', ', Chair'):
            self.assertContains(history, text)
        self.assertNotContains(history, '<textarea')
        self.assertNotContains(reader.get(public), 'Willow')
        self.assertEqual(ordinary_counts(), before)


class UnsavedWords(SimpleTestCase):
    def test_only_a_refusal_clears_what_somebody_is_writing(self):
        """A check without an answer hides the words and brings them back, a save that is not confirmed keeps them, and a refusal clears them."""
        node = shutil.which('node')
        if not node:
            self.skipTest('Node is not installed')
        script = Path(__file__).resolve().parents[1] / 'core/static/core/sealed.js'
        play = r"""
const source = require('fs').readFileSync(process.argv[1], 'utf8');
const need = (ok, what) => { if (!ok) throw Error(what); };
const field = {value: 'My words'}, on = {}, shown = {};
const button = {}, form = {querySelector: () => button, addEventListener: (_, run) => { on.submit = run; }};
const part = id => shown[id] ??= {id, hidden: id !== 'sealed-words', focus() {}};
const panel = Object.assign(part('sealed-words'), {dataset: {check: '/check', reader: 'r', words: '/words/'},
  querySelector: () => form, querySelectorAll: () => [field], replaceChildren() {}});
let tick, answer, went = '';
globalThis.document = {hidden: false, getElementById: part, addEventListener() {}};
globalThis.window = {addEventListener() {}};
globalThis.location = {href: 'https://x.test/words/', assign: to => { went = to; }};
globalThis.setInterval = run => { tick = run; };
globalThis.FormData = class { *[Symbol.iterator]() {} };
globalThis.fetch = async () => { if (!answer) throw Error('offline'); return answer; };
(0, eval)(source);
(async () => {
  for (answer of [null, {status: 503}]) {
    await tick();
    need(panel.hidden && !shown['sealed-waiting'].hidden && field.value === 'My words', 'lost without an answer');
  }
  answer = {status: 204};
  await tick();
  need(!panel.hidden && shown['sealed-waiting'].hidden, 'not shown again');
  for (answer of [null, {ok: false, redirected: false}, {ok: true, redirected: true, url: 'https://x.test/login/'}]) {
    await on.submit({preventDefault() {}});
    need(!went && !shown['sealed-refused'].hidden && !button.disabled && field.value === 'My words', 'lost by a refused save');
  }
  answer = {ok: true, redirected: true, url: 'https://x.test/words/'};
  await on.submit({preventDefault() {}});
  need(went === '/words/' && shown['sealed-refused'].hidden, 'a save was not followed');
  answer = {status: 404};
  await tick();
  need(field.value === '' && !shown['sealed-closed'].hidden, 'kept after a refusal');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
"""
        done = subprocess.run([node, '-e', play, str(script)], capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
