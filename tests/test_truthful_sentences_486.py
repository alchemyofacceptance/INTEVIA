"""Pages tell the truth about outcomes, Support, and what can be done now."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import election_pages, removal_pages, support, vote_result_problem
from email_foundation import mail


class TruthfulSentencesTests(SimpleTestCase):
    def test_no_answers_is_not_a_tie_and_a_real_tie_still_is(self):
        """No vote is not a tie; two candidates with votes may really tie."""
        empty = election_pages.result_words({'kind': 'NOT_QUALIFIED_TIE', 'participated': 0,
                                              'eligible': 3, 'totals': {'a': 0, 'b': 0}}, {}, 'Chair')
        self.assertIn('Nobody voted.', empty['outcome'])
        self.assertNotIn('tied', empty['outcome'])
        self.assertEqual(empty['lead'], 'Nobody is elected.')
        tied = election_pages.result_words({'kind': 'NOT_QUALIFIED_TIE', 'participated': 2,
                                            'eligible': 3, 'totals': {'a': 1, 'b': 1}}, {}, 'Chair')
        self.assertIn('The vote was tied.', tied['outcome'])

    def test_support_form_link_carries_the_right_case_and_reference(self):
        """The Support form can distinguish an unconfirmed outcome from a refused save and keep its reference."""
        request = SimpleNamespace(user=object())
        for state, expected in [('unknown', 'vote_confirm'), ('not_saved', 'vote')]:
            result = {'state': state, 'reference': 'test-ref:4', 'acknowledged': False}
            with self.subTest(state=state), patch.object(vote_result_problem.recovery, 'resolve', return_value=result), \
                 patch.object(vote_result_problem.recovery, 'contact', return_value=''), \
                 patch.object(vote_result_problem, 'render', side_effect=lambda request, template, context, status: context):
                context = vote_result_problem.response(request, uuid4(), uuid4(), uuid4(), ballot=uuid4(), key=uuid4(),
                                                       operation='answer', error=Exception())
            query = parse_qs(urlsplit(context['ask_url']).query)
            self.assertEqual(query, {'from': [expected], 'about': ['test-ref:4']})
            self.assertIn('confirmed' if state == 'unknown' else 'recorded', support.PLACES[expected])

    def test_disabled_email_is_not_promised_before_the_removal(self):
        """With a confirmed address but email off, the preview does not promise an email."""
        with patch.object(mail, 'off', return_value=True), patch.object(removal_pages.support, 'has_address', return_value=True), \
             patch.object(removal_pages.removal, 'kept_boards', return_value=[]):
            lines = removal_pages._press_does(object(), object(), 0)
        self.assertTrue(any('No email' in line for line in lines))
        self.assertFalse(any('handed over for sending' in line for line in lines))
        from core import removal_press
        with patch.object(mail, 'off', return_value=True), patch.object(mail, 'send') as send:
            self.assertFalse(removal_press._say_removed(object(), 'example@example.invalid', None, []))
            send.assert_not_called()

    def test_unshown_course_gives_a_way_to_ask_again(self):
        """An old automatic report can be closed, so the card offers a way to ask instead of promising a new alert."""
        card = {'shown': False, 'taking': 'taking-1', 'title': 'An enrolment', 'status': 'Enrolled'}
        context = {'request': SimpleNamespace(user=SimpleNamespace(is_authenticated=False), resolver_match=None),
                   'you_tab': 'education', 'my_courses': [{'anchor': 'courses', 'label': 'Courses', 'count': 1, 'cards': [card]}],
                   'support_told': {'taking-1'}}
        with patch('core.templatetags.account_links.pages_open', return_value=False), \
             patch('core.templatetags.support_ui.support.nobody_yet', return_value=False):
            page = render_to_string('core/you.html', context)
        self.assertIn('Ask INTEVIA Support', page)
        self.assertNotIn('INTEVIA Support has been told, and will put it right.', page)

    def test_board_offices_say_the_truth_when_voting_is_on_or_off(self):
        """An office waiting on voting is not promised a Coordinator's direct addition."""
        context = {'request': SimpleNamespace(user=SimpleNamespace(is_authenticated=False), resolver_match=None),
                   'organisation': {'organism_uuid': uuid4(), 'short_label': 'Example'},
                   'circle': {'circle_uuid': uuid4(), 'full_name': 'Board', 'short_label': 'Board', 'kind': 'GOVERNANCE'},
                   'board_offices': [], 'board_offices_named': 'Your constitution names a Chair.',
                   'board_offices_voting_on': True}
        with patch('core.templatetags.account_links.pages_open', return_value=False), \
             patch('core.templatetags.support_ui.models.Circle.objects.filter', return_value=MagicMock(first=lambda: None)):
            on = render_to_string('core/circle_page.html', context)
            context['board_offices_voting_on'] = False
            off = render_to_string('core/circle_page.html', context)
            context.pop('board_offices_voting_on')
            unread = render_to_string('core/circle_page.html', context)
        self.assertNotIn('An Organisation Coordinator checks each one and adds it.', unread)
        self.assertNotIn('Voting is on, so the Board decides by its vote whether it is added.', unread)
        self.assertNotIn('An Organisation Coordinator checks each one and adds it.', on)
        self.assertIn('Voting is on, so the Board decides by its vote whether it is added.', on)
        self.assertIn('An Organisation Coordinator checks each one and adds it.', off)

    def test_removal_notices_tell_when_email_is_off(self):
        """Both the completion page and an exception after removal avoid claiming an email was handed over."""
        request = SimpleNamespace(method='GET', GET={'done': '1'})
        with patch.object(mail, 'off', return_value=True):
            self.assertEqual(removal_pages._coordinator_notice(request, {'done': True}),
                             removal_pages.F6_NOTICES['unsent'])
        with patch.object(mail, 'off', return_value=False):
            self.assertEqual(removal_pages._coordinator_notice(request, {'done': True}),
                             removal_pages.F6_NOTICES['done'])
        one = SimpleNamespace(number='ABCD-2345')
        post = MagicMock()
        post.get.side_effect = lambda key, default='': {'number': one.number, 'selection': 'present'}.get(key, default)
        post.getlist.return_value = []
        from core import removal_press
        with patch.object(mail, 'off', return_value=True), patch.object(removal_pages, '_check_code'), \
             patch.object(removal_press, 'carry_out', side_effect=RuntimeError()), \
             patch.object(removal_pages.removal, 'state', return_value=removal_pages.removal.CARRIED_OUT):
            with self.assertRaises(support.Refused) as refused:
                removal_pages._press(object(), one, post)
        self.assertIn('No email was sent.', str(refused.exception))
        self.assertNotIn('handed over', str(refused.exception))

    def test_support_form_keeps_the_vote_reference_through_the_post(self):
        """Both outcomes and the reference survive opening and sending the form."""
        import inspect
        from django.test import RequestFactory
        from core import support_pages
        factory = RequestFactory()
        for source, expected in [('vote', 'recorded'), ('vote_confirm', 'confirmed')]:
            with self.subTest(source=source):
                person = SimpleNamespace(pk=4)
                request = factory.get('/support/ask/', {'from': source, 'about': '8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11'})
                request.user = SimpleNamespace(is_authenticated=False)
                request.intevia_identity = person
                with patch.object(support, 'organisations', return_value=[]), \
                     patch.object(support, 'nobody_yet', return_value=False), \
                     patch.object(support, 'fault_for', return_value=None), \
                     patch('core.templatetags.account_links.pages_open', return_value=False):
                    page = inspect.unwrap(support_pages.ask)(request)
                self.assertIn(expected, page.content.decode())
                self.assertIn('Support reference: 8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11', page.content.decode())
                self.assertIn('value="8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11"', page.content.decode())
                sent = factory.post('/support/ask/', {'came_from': source, 'about_record': '8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11', 'key': str(uuid4()),
                                                    'kind': 'QUESTION', 'about': 'Vote', 'words': 'Please help.'})
                sent.user = SimpleNamespace(is_authenticated=False)
                sent.intevia_identity = person
                with patch.object(support, 'organisations', return_value=[]), \
                     patch.object(support_pages, 'within_limit'), \
                     patch.object(support, 'ask', return_value=SimpleNamespace(request_uuid=uuid4())) as ask:
                    response = inspect.unwrap(support_pages.ask)(sent)
                self.assertEqual(response.status_code, 302)
                self.assertEqual((ask.call_args.kwargs['came_from'], ask.call_args.kwargs['about_record']),
                                 (source, '8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11'))


class TheSupportFormShowsNoWordsOfALinkTests(SimpleTestCase):
    """Direction 488: the reference is INTEVIA's own, a UUID. Anything else a link carries is not shown and not kept."""

    def test_only_a_reference_is_a_reference(self):
        import inspect
        from django.test import RequestFactory
        from core import support_pages
        self.assertEqual(support.vote_reference('8D1F0C5E-0D3B-5C1A-9A52-3F6F0B9A7C11'), '8d1f0c5e-0d3b-5c1a-9a52-3f6f0b9a7c11')
        for words in ('Ring 0800 000 000 now', '', 'ref:123', None):
            self.assertEqual(support.vote_reference(words), '')
        request = RequestFactory().get('/support/ask/', {'from': 'vote', 'about': 'Ring 0800 000 000 now'})
        request.user = SimpleNamespace(is_authenticated=False)
        request.intevia_identity = SimpleNamespace(pk=4)
        with patch.object(support, 'organisations', return_value=[]), patch.object(support, 'nobody_yet', return_value=False), \
             patch.object(support, 'fault_for', return_value=None), \
             patch('core.templatetags.account_links.pages_open', return_value=False):
            page = inspect.unwrap(support_pages.ask)(request).content.decode()
        self.assertNotIn('Support reference', page)


class ElectionWithoutACandidateVoteTests(SimpleTestCase):
    """Direction 488: abstentions count as taking part, so "nobody took part" is not the only vote without a tie."""

    def test_all_abstained_is_not_a_tie(self):
        for totals in ({'a': 0, 'b': 0, 'ABSTAIN': 3}, {'QUALIFIED': 0, 'NOT_QUALIFIED': 0, 'ABSTAIN': 2}, {'ABSTAIN': 1}):
            words = election_pages.result_words({'kind': 'NOT_QUALIFIED_TIE', 'participated': sum(totals.values()),
                                                 'eligible': 3, 'totals': totals}, {}, 'Chair')
            self.assertIn('No candidate received a vote.', words['outcome'])
            self.assertNotIn('tied', words['outcome'])
            self.assertNotIn('Nobody voted', words['outcome'])
            self.assertEqual(words['lead'], 'Nobody is elected.')
            self.assertIn('Abstained: %d vote' % totals['ABSTAIN'], ' '.join(words['totals']))
        # One for and one against is a tie, and says so.
        level = election_pages.result_words({'kind': 'NOT_QUALIFIED_TIE', 'participated': 2, 'eligible': 3,
                                             'totals': {'QUALIFIED': 1, 'NOT_QUALIFIED': 1}}, {}, 'Chair')
        self.assertIn('The vote was tied.', level['outcome'])

    def test_the_status_line_of_an_election_does_not_claim_a_tie_it_cannot_see(self):
        from core import discussion_vote
        line = discussion_vote._vote_card({'phase': 'RESULT', 'outcome': 'NOT_QUALIFIED_TIE', 'election': True,
                                           'body_kind': 'BOARD'})[0]
        self.assertNotIn('tied', line)
        self.assertIn('Nobody is elected', line)
        # A Circle's ordinary vote is unchanged by this.
        other = discussion_vote._vote_card({'phase': 'RESULT', 'outcome': 'NOT_QUALIFIED_TIE'})[0]
        self.assertIn('The vote was tied', other)


class NoEmailIsPromisedWhileEmailIsOffTests(SimpleTestCase):
    """Direction 488: with email switched off, a confirmed address does not make a promise of an email true."""

    def test_the_sentences_for_the_person(self):
        from unittest.mock import patch
        person = object()
        for off, address, promised in ((False, True, True), (False, False, False), (True, True, False), (True, False, False)):
            with patch.object(mail, 'off', return_value=off), patch.object(support, 'has_address', return_value=address):
                why = support.no_email(person)
                said = ' '.join(support._emailed(person) + support._answer(person))
            self.assertEqual(why == '', promised)
            self.assertEqual('sends you an email' in said, promised)
            self.assertEqual(why == support.EMAIL_OFF, off)
            self.assertEqual(why == support.NO_ADDRESS, not off and not address)

    def test_the_removal_pages_promise_nothing_they_cannot_send(self):
        import re
        from pathlib import Path
        pages = Path(__file__).resolve().parents[1] / 'core' / 'templates' / 'core'
        for name, key in (('removal_person.html', 'no_email'), ('support_removal.html', 'no_email'),
                          ('removal_coordinator.html', 'no_email_them')):
            words = (pages / name).read_text(encoding='utf-8')
            promises = [line for line in words.splitlines() if re.search(r'INTEVIA emails (you|them)', line)]
            self.assertTrue(promises, name)
            for line in promises:
                self.assertIn('{% if not ' + key + ' %}', line, name)
            self.assertNotIn('{% if has_address %}', words, name)


class LateElectionWordsTests(SimpleTestCase):
    def test_a_second_nomination_does_not_discard_a_new_statement(self):
        """An existing nomination cannot take a later statement as if it were just saved."""
        from django.http import QueryDict
        chosen = {'person': uuid4(), 'name': 'Rowan'}
        post = QueryDict('', mutable=True)
        post.update({'statement': 'These are new words.'})
        request = SimpleNamespace(POST=post)
        election = {'reader': uuid4(), 'rows': [chosen | {'withdrawn': False, 'statement': 'Earlier words.'}]}
        with patch.object(election_pages, '_chosen', return_value=chosen), \
             patch.object(election_pages, '_alone') as write:
            with self.assertRaisesMessage(election_pages.MovedOn, 'Your new words were not saved'):
                election_pages._nominate(request, {}, uuid4(), election, lambda: None)
            write.assert_not_called()

    def test_a_late_call_returns_the_title_and_words(self):
        """The losing call returns its own text and the link to the open election."""
        import inspect
        from django.test import RequestFactory
        request = RequestFactory().post('/call/', {'title': 'My title', 'markdown': 'My own words.'})
        context = {'board_circle': uuid4(), 'existing_url': '/existing/#vote', 'problem': election_pages.CALL_ALREADY}
        with patch.object(election_pages, '_context', return_value=(context, None, None)), \
             patch.object(election_pages, 'render', side_effect=lambda request, template, ctx, status: (ctx, status)):
            result, status = inspect.unwrap(election_pages.call)(request, uuid4(), uuid4())
        self.assertEqual((result['title'], result['markdown'], result['existing_url'], status),
                         ('My title', 'My own words.', '/existing/#vote', 409))
