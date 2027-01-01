from secrets import token_bytes
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import cq, discussion, sealed_board as seals, sealed_motion as motions, sealed_versions as words
from tests.cq_settings_support import open_motion
from tests.test_board_meeting_called import board
from tests.test_sealed_board import scope
from tests.test_uc1_office_page import signed_in


@override_settings(INTEVIA_SEALED_BOARD=True, INTEVIA_TIMED_EVENTS_WAKE=False)
class SealedMotion(TransactionTestCase):
    def setUp(self):
        self.enterContext(self.settings(INTEVIA_SEALED_BOARD_KEYS={1: token_bytes(32)}))
        self.lo, self.people = board(chairs=(1,))
        self.org, self.circle = scope(self.lo)
        self.chair = self.people[1]
        self.who = self.chair.credential
        self.client = signed_in(self.chair)

    def start(self, kind='DISCUSSION'):
        p = seals.preview(self.who, self.org, self.circle, kind)
        self.key = seals.seal(self.who, p, uuid4(), accepted=True).seal
        self.path = reverse('sealed_referral', args=[self.org, self.key])
        self.args = (self.who, self.org, self.circle, self.key)
        return words.save(*self.args, uuid4(), title='Private marker', body='First wording')

    def refer(self):
        form = self.client.get(self.path)
        data = {'freeze': form.context['freeze']}
        for _ in range(2):
            self.assertRedirects(self.client.post(self.path, data), self.path, fetch_redirect_response=False)
        motion = motions.find(seal=self.key)
        self.journey = dict(credential=self.who, organism_uuid=self.org, circle_uuid=self.circle, thread_uuid=motion.thread)
        return motion

    def test_cut(self):
        """A stale preview cannot refer a revision and the one frozen motion keeps its original order."""
        first = self.start()
        stale = self.client.get(self.path).context['freeze']
        reply = words.save(*self.args, uuid4(), reply=True, body='Second post')
        current = words.save(*self.args, uuid4(), previous=first, title='New heading', body='New wording')
        self.client.post(self.path, {'freeze': stale})
        self.assertIsNone(motions.find(seal=self.key))
        motion = self.refer()
        self.assertEqual(motion.versions, [first, reply, current])
        words.save(*self.args, uuid4(), previous=reply, reply=True, body='Later words')
        view = self.client.get(self.path)
        self.assertLess(view.content.index(b'New wording'), view.content.index(b'Second post'))
        for marker in ('First wording', 'Later words'):
            self.assertNotContains(view, marker)
        with self.settings(INTEVIA_SEALED_BOARD_KEYS={}):
            self.assertEqual(self.client.get(self.path).status_code, 404)

    def test_opening(self):
        """The exact edition, reader and ballot must match the opening again at the answer."""
        self.start('DOCUMENT')
        motion = self.refer()
        self.assertIn('edition 1 of sealed document 1', motion.question)
        ballot = open_motion(self.journey, motion.version, self.people)
        answer = dict(self.journey, choice='QUALIFIED', request_uuid=uuid4(), ballot_uuid=ballot)
        with self.assertRaises((discussion.DiscussionUnavailable, discussion.DiscussionRefused)):
            cq.answer(**answer)
        receipt = self.client.get(self.path).context['opening']
        with seals._access(self.people[0].credential, self.org, self.circle) as ids:
            with self.assertRaises(seals.Unavailable):
                motions.permit(ids, motion, ballot, receipt)
        with seals._access(self.who, self.org, self.circle) as ids:
            with self.assertRaises(seals.Unavailable):
                motions.permit(ids, motion, uuid4(), receipt)
            with self.settings(INTEVIA_SEALED_BOARD_KEYS={1: token_bytes(32)}):
                with self.assertRaises(seals.Unavailable):
                    motions.permit(ids, motion, ballot, receipt)
            motions.permit(ids, motion, ballot, receipt)
            self.assertTrue(cq.answer(**answer))

    def test_notes(self):
        """Named notes stay separate and neither their text nor a free reply can enter the public motion."""
        from django.db import connection
        from src.intevia.services import discussion_posts as posts
        first = self.start()
        motion = self.refer()
        path = reverse('sealed_notes', args=[self.org, self.key])
        marker = 'Only the trustees read this sentence'
        data = dict(note=self.client.get(path).context['note'], words=marker, purpose='REASON')
        for _ in range(2):
            self.assertEqual(self.client.post(path, data).url, path)
        self.assertContains(signed_in(self.people[0]).get(path), marker, count=1)
        self.assertNotContains(self.client.get(self.path), marker)
        self.assertEqual(motion.versions, [first])
        with connection.cursor() as cursor:
            cursor.execute('SELECT envelope FROM public.core_sealednote WHERE seal_uuid=%s', [self.key])
            self.assertNotIn(marker.encode(), bytes(cursor.fetchone()[0]))
            cursor.execute('SELECT category_uuid FROM public.core_discthread WHERE thread_uuid=%s', [motion.thread])
            category = cursor.fetchone()[0]
        attempt = dict(self.journey, category_uuid=category, post_uuid=uuid4(), request_uuid=uuid4(), markdown=marker)
        denied = (discussion.DiscussionUnavailable, discussion.DiscussionRefused)
        with self.assertRaises(denied):
            posts.reply(**attempt)
        other = dict(attempt, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4())
        posts.start_topic(**other, title='Another subject')
        with self.assertRaises(denied):
            posts.reply(**dict(other, post_uuid=uuid4(), request_uuid=uuid4()), quote_version=motion.version)
        with self.assertRaises(denied):
            cq.declare_conflict(**self.journey, request_uuid=uuid4(), basis=marker)
        public = self.client.get(reverse('discussion_topic', args=[self.org, self.circle, motion.thread]))
        self.assertNotContains(public, marker)
        self.assertNotContains(public, 'Reply to this Topic')

    def test_public_vote(self):
        """Two trustees of three carry a sealed motion through Discussion and a member sees only the public vote."""
        from core.discussion_forms import issue_form
        from src.intevia.services import collective_voice, cq_reads
        from tests.test_law_acts import add_member
        member = signed_in(add_member(self.lo))
        self.start()
        motion = self.refer()
        ballot = open_motion(self.journey, motion.version, self.people)
        page = reverse('sealed_record', args=[self.org, self.key])
        scope_args = [self.org, self.circle, motion.thread]
        topic = reverse('discussion_topic', args=scope_args) + '?ballot=answer'
        endpoint = reverse('discussion_answer', args=scope_args)
        live = member.get(page)
        self.assertContains(live, 'Voting open')
        self.assertNotContains(live, 'First wording')
        self.assertEqual(member.get(self.path).status_code, 404)
        self.assertEqual(member.get(reverse('sealed_notes', args=[self.org, self.key])).status_code, 404)
        unopened = self.client.get(topic)
        self.assertNotContains(unopened, 'name="choice"')
        token = issue_form(unopened.wsgi_request, 'ANSWER', self.org, self.circle, thread=motion.thread, ballot=ballot)
        self.assertEqual(self.client.post(endpoint, dict(vote_command=token, choice='QUALIFIED', critical='yes')).status_code, 404)
        self.assertEqual(cq_reads.vote_status(**self.journey)['participated'], 0)
        for i, person in enumerate(self.people):
            voter = signed_in(person)
            receipt = voter.get(self.path).context['opening']
            voting = voter.post(self.path, {'opening': receipt}, follow=True)
            self.assertContains(voting, 'Write your reasons in the sealed record.')
            command = voting.context['vote']['ballot_form']['token']
            data = dict(vote_command=command, choice='QUALIFIED' if i < 2 else 'NOT_QUALIFIED')
            if i < 2:
                data['critical'] = 'yes'
            if not i:
                with self.settings(INTEVIA_SEALED_BOARD_KEYS={}):
                    self.assertEqual(voter.post(endpoint, data).status_code, 404)
            self.assertEqual(voter.post(endpoint, data).status_code, 303)
            if not i:
                self.assertNotContains(voter.get(topic), 'name="thought"')
                denied = voter.post(reverse('discussion_thought', args=scope_args), dict(thought='Private marker', ballot=ballot))
                self.assertEqual(denied.status_code, 404)
        result = cq_reads.vote_status(**self.journey)
        self.assertEqual(result['result']['count']['qualified'], 2)
        self.assertEqual(collective_voice.tally(result['result_uuid'])['ticks'], 2)
        shown = member.get(page)
        self.assertContains(shown, 'Carried.')
        self.assertContains(shown, motion.question)
        self.assertNotContains(shown, 'Private marker')
        self.assertNotContains(shown, 'First wording')
        self.assertNotContains(shown, self.path)
        # The minutes and the released result say the sealed decision in its neutral words alone (directions 780 and 784).
        released = reverse('discussion_result', args=[*scope_args, result['result_uuid']])
        for reader, address in ((self.client, reverse('board_minutes', args=[self.org])), (self.client, released), (member, released)):
            read = reader.get(address)
            self.assertContains(read, motion.question)
            for marker in ('Private marker', 'First wording'):
                self.assertNotContains(read, marker)
        with self.settings(INTEVIA_SEALED_BOARD=False):
            self.assertEqual(member.get(page).status_code, 404)

    def test_other_endings(self):
        """Members can distinguish a defeated motion, an unanswered ballot and a motion that never reached voting."""
        from datetime import timedelta
        from intevia.test_postgresql_backend.clock import advance_to
        from tests.test_law_acts import add_member
        viewer = add_member(self.lo)
        for ending in ('Not carried.', 'Nobody eligible at the close answered.', 'No vote opened.'):
            self.client = signed_in(self.chair)
            self.start()
            motion = self.refer()
            if ending == 'No vote opened.':
                cq.mark_prepared(**self.journey, request_uuid=uuid4())
            else:
                ballot = open_motion(self.journey, motion.version, self.people)
            if ending == 'Not carried.':
                for person in self.people:
                    receipt = signed_in(person).get(self.path).context['opening']
                    with seals._access(person.credential, self.org, self.circle) as ids:
                        motions.permit(ids, motion, ballot, receipt)
                        cq.answer(**dict(self.journey, credential=person.credential), request_uuid=uuid4(),
                                  ballot_uuid=ballot, choice='NOT_QUALIFIED')
            else:
                stage = cq.phase(**self.journey)
                advance_to((stage.get('response_deadline') or stage['deadline']) + timedelta(days=1))
                cq.catch_up(credential=self.who)
            page = signed_in(viewer).get(reverse('sealed_record', args=[self.org, self.key]))
            self.assertContains(page, ending)
            self.assertNotContains(page, 'First wording')
