"""The result, preparation and voting-rule pages tell readers what happened."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import discussion_pages, support_look_pages, voting_rules, voting_rules_page


class TruthfulVotePagesTests(SimpleTestCase):
    def test_an_overtaken_carried_result_already_says_decided(self):
        """The Topic and result page both have the decision time, not an effect time, for NO_EFFECT."""
        at = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
        record = {'count': {'kind': 'QUALIFIED'}, 'disposition': 'NO_EFFECT', 'ballot': str(uuid4()),
                  'effective_at': at, 'recorded_at': at, 'closed_at': None}
        context = discussion_pages._result_context(record)
        word, stamp = discussion_pages.result_time('QUALIFIED', at, at, 'NO_EFFECT')
        self.assertEqual((word, stamp, context['time_word']), ('Decided', at, 'Decided'))
        post = render_to_string('core/components/vote_result.html', {'result': {'time_word': word, 'time_at': stamp}})
        self.assertIn('Decided', post)
        self.assertNotIn('Took effect', post)
        late = record | {'disposition': 'APPLIED'}
        self.assertEqual(discussion_pages._result_context(late)['time_word'], 'Took effect')
        late_context = discussion_pages._result_context(late, 'The seat was taken.')
        self.assertEqual(late_context['time_word'], 'Decided')
        from core import board_seats
        owner = SimpleNamespace(organism_id=uuid4())
        circle = SimpleNamespace(circle_uuid=uuid4())
        row = {'act': 'fill', 'title': 'Choose a trustee', 'thread': uuid4(), 'result': uuid4()}
        with patch.object(board_seats, 'decisions', return_value=[row]), \
             patch.object(board_seats, '_seat_vote_states', return_value={row['thread']: (False, board_seats.SEAT_TAKEN)}):
            listed = board_seats.overtaken_votes(owner, {'circle': circle}, object())
        self.assertEqual(listed[0]['why'], board_seats.SEAT_TAKEN)

    def test_settings_vote_does_not_claim_author_or_chair_can_prepare(self):
        """A settings vote with no prepared route must not tell the reader that one exists."""
        vote = {'phase': 'PREPARATION', 'read_at': 1, 'deadline': 2, 'editable_wording': True,
                'settings_preparation': True, 'fixed_wording': True}
        page = render_to_string('core/components/vote_feedback.html', {'vote': vote, 'governance_board': True})
        self.assertNotIn('can mark it prepared', page)
        self.assertNotIn('wording can still change', page)

    def test_fixed_policy_or_seat_vote_never_promises_editing(self):
        """The page does not offer an edit to a law or seat whose words the service holds fixed."""
        vote = {'phase': 'PREPARATION', 'read_at': 1, 'deadline': 2, 'editable_wording': True,
                'fixed_wording': True, 'policy_kind': 'LAW'}
        page = render_to_string('core/components/vote_feedback.html', {'vote': vote, 'governance_board': True})
        self.assertNotIn('wording can still change', page)
        plain = render_to_string('core/components/vote_feedback.html', {'vote': vote | {'fixed_wording': False},
                                                                       'governance_board': True})
        self.assertIn('wording can still change', plain)

    def test_the_display_reads_the_same_fixed_wording_records_as_the_edit_gate(self):
        """The claim is suppressed for a seat or first law, while an ordinary motion keeps it."""
        post = {'post_number': 1, 'post_uuid': uuid4(), 'markdown': 'A motion'}
        thread = uuid4()
        context = {'vote': {}, 'posts': [post]}
        # A vote panel always carries a phase.
        context['vote']['phase'] = 'PREPARATION'
        # The records are read only where a sentence promises an edit (direction 488).
        context['vote']['editable_wording'] = True
        with patch.object(discussion_pages.discussion_posts, 'seat_vote_words', return_value=True), \
             patch.object(discussion_pages.discussion_posts, 'law_vote_words', return_value=False), \
             patch.object(discussion_pages.discussion_posts, 'review_vote_words', return_value=False):
            discussion_pages._vote_display_constraints(context, {'kind': 'SETTINGS'}, thread)
        self.assertTrue(context['vote']['settings_preparation'])
        self.assertTrue(context['vote']['fixed_wording'])
        with patch.object(discussion_pages.discussion_posts, 'seat_vote_words', return_value=False), \
             patch.object(discussion_pages.discussion_posts, 'law_vote_words', return_value=True), \
             patch.object(discussion_pages.discussion_posts, 'review_vote_words', return_value=False):
            discussion_pages._vote_display_constraints(context, {'kind': 'LAW'}, thread)
        self.assertTrue(context['vote']['fixed_wording'])
        with patch.object(discussion_pages.discussion_posts, 'seat_vote_words', return_value=False), \
             patch.object(discussion_pages.discussion_posts, 'law_vote_words', return_value=False), \
             patch.object(discussion_pages.discussion_posts, 'review_vote_words', return_value=False):
            discussion_pages._vote_display_constraints(context, None, thread)
        self.assertFalse(context['vote']['fixed_wording'])

    def test_a_settings_preparation_refusal_does_not_name_a_false_authority(self):
        """A refusal about settings does not promise the author or Chair can prepare it."""
        from core import discussion_forms, vote_words
        request = SimpleNamespace(resolver_match=SimpleNamespace(url_name='discussion_prepare', kwargs={}), method='POST')
        context = {'governance_board': True, 'topic': {'thread_uuid': uuid4()}}
        with patch.object(vote_words, 'attached', return_value={'kind': 'SETTINGS'}), \
             patch.object(discussion_forms, 'render', side_effect=lambda request, template, ctx, status: ctx):
            result = discussion_forms.refusal(request, 'CQ_PREPARE_SUGGESTION', context)
        self.assertEqual(result['why'], 'The vote service refused this action.')

    def test_support_sees_the_same_checked_preview_when_voting_is_off(self):
        """Support does not mistake the untouched defaults for checked rules shown to the organisation."""
        owner = SimpleNamespace(pk=1)
        settings = dict(voting_rules.USUAL_VALUES, enabled=False, vote_days=7)
        preview = dict(settings, abstention=True)
        circles = MagicMock(); circles.values_list.return_value.first.return_value = None
        with patch.object(support_look_pages, '_rows', return_value=[{'settings': settings, 'version': None}]), \
             patch.object(support_look_pages.models.Circle.objects, 'filter', return_value=circles), \
             patch.object(voting_rules, 'as_switched_on', return_value=preview), \
             patch.object(voting_rules_page, '_named_rules', return_value={}):
            shown = support_look_pages.voting(owner, None)
        self.assertTrue(shown.get('preview'))
        self.assertIn(('The members: may a person abstain', 'Yes'), shown['facts'])

    def test_support_preview_applies_a_checked_constitution_clause(self):
        """A checked member clause, not the stored default, is the rule shown while voting is off."""
        owner = SimpleNamespace(pk=1)
        settings = dict(voting_rules.USUAL_VALUES, enabled=False, vote_days=7)
        clause = {'stage': 'VOTE', 'decision': 'ALL_DECISIONS', 'setting': 'ABSTENTION',
                  'body': 'LO', 'value': {'abstention': True}, 'provision': '8'}
        preview = dict(settings, provisions=[clause])
        circles = MagicMock(); circles.values_list.return_value.first.return_value = None
        with patch.object(support_look_pages, '_rows', return_value=[{'settings': settings, 'version': None}]), \
             patch.object(support_look_pages.models.Circle.objects, 'filter', return_value=circles), \
             patch.object(voting_rules, 'as_switched_on', return_value=preview), \
             patch.object(voting_rules_page, '_named_rules', return_value={}):
            shown = support_look_pages.voting(owner, None)
        self.assertIn(('The members: may a person abstain', 'Yes'), shown['facts'])

    def test_fixed_wording_is_also_not_promised_on_the_confirmation(self):
        """The preparation confirmation does not promise an edit that the edit gate refuses."""
        vote = {'phase': 'PREPARATION', 'read_at': 1, 'deadline': 2, 'editable_wording': True,
                'fixed_wording': True, 'confirmation': {'destination': 'CLARITY', 'days': 1}}
        context = {'vote': vote, 'board_org': uuid4(), 'board_circle': uuid4(),
                   'topic': {'thread_uuid': uuid4()}}
        page = render_to_string('core/components/board_vote.html', context)
        self.assertNotIn('can still edit the wording during Clarity', page)
        page = render_to_string('core/components/board_vote.html', context | {'vote': vote | {'fixed_wording': False}})
        self.assertIn('can still edit the wording during Clarity', page)

    def test_changes_to_voting_settings_are_not_called_a_board_vote(self):
        """The settings page says the members decide when a vote is needed."""
        context = {'request': SimpleNamespace(user=SimpleNamespace(is_authenticated=False), resolver_match=None),
                   'organisation': {'organism_uuid': uuid4(), 'short_label': 'Riverside'},
                   'settings_url': '#settings', 'on': True, 'board_url': '#board',
                   'differs': [{'line': 'Quorum', 'said': 'Three', 'used': 'Four'}]}
        with patch('core.templatetags.account_links.pages_open', return_value=False):
            page = render_to_string('core/voting_rules.html', context)
        self.assertNotIn('put a Suggestion to the Board', page)
        self.assertNotIn('decided by its vote', page)
        self.assertIn('The members decide these settings by vote.', page)


class FixedWordingReadsOnlyWhenASentenceNeedsItTests(SimpleTestCase):
    """Direction 488: a Topic page that promises no edit reads nothing more, and what is unread is fixed."""

    def test_no_promise_no_read_and_unread_is_fixed(self):
        from unittest.mock import patch
        from uuid import uuid4

        from core import discussion_pages
        post = {'post_number': 1, 'post_uuid': uuid4(), 'markdown': 'A motion'}
        for vote in ({'phase': 'VOTING'}, {'phase': 'RESULT', 'editable_wording': False}, {'operation': 'INITIATE'}):
            context = {'vote': dict(vote), 'posts': [post]}
            with patch.object(discussion_pages.discussion_posts, 'seat_vote_words') as seat, \
                 patch.object(discussion_pages.discussion_posts, 'law_vote_words') as law, \
                 patch.object(discussion_pages.discussion_posts, 'review_vote_words') as review:
                discussion_pages._vote_display_constraints(context, None, uuid4())
            self.assertFalse(seat.called or law.called or review.called)
            self.assertTrue(context['vote']['fixed_wording'])
        # A post with no identifier cannot be checked, so nothing is promised about it.
        context = {'vote': {'phase': 'PREPARATION', 'editable_wording': True}, 'posts': [{'post_number': 1, 'markdown': 'x'}]}
        discussion_pages._vote_display_constraints(context, None, uuid4())
        self.assertTrue(context['vote']['fixed_wording'])
        # The page asks to confirm a preparation: the promise about Clarity is checked too.
        context = {'vote': {'phase': 'PREPARATION', 'confirmation': {'destination': 'CLARITY'}}, 'posts': [post]}
        with patch.object(discussion_pages.discussion_posts, 'seat_vote_words', return_value=False) as seat, \
             patch.object(discussion_pages.discussion_posts, 'law_vote_words', return_value=False), \
             patch.object(discussion_pages.discussion_posts, 'review_vote_words', return_value=False):
            discussion_pages._vote_display_constraints(context, None, uuid4())
        self.assertTrue(seat.called)
        self.assertFalse(context['vote']['fixed_wording'])
