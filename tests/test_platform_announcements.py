from datetime import timedelta
from uuid import uuid4, uuid5

from django.db import connection, transaction, IntegrityError
from django.test import TransactionTestCase
from django.urls import reverse

from core import announcements as news, models
from src.intevia.services import root_circles, root_genesis
from tests import root_genesis_support, test_law_acts as laws
from tests.test_uc1_office_page import signed_in
from tests.test_uc1_record_names import form_generic


def team():
    root = root_genesis.execute(root_genesis_support.command())
    actor = root.founder_identity
    root_genesis_support.prepare_root_beta(root, actor)
    root_circles.birth_inventory(credential=actor.credential, organism_uuid=root.organism_id, request_uuid=uuid4())
    return actor, [root.organism_id, uuid5(root.organism_id, 'R:initial:' + news.TEAM)]


def fields():
    return dict(title='Welcome to INTEVIA Beta', body='Thank you for helping us test INTEVIA.\n\nWe will share news about the Beta here.\n\nIf something is unclear, submit a question to INTEVIA Support.',
                show_until=news.day(news.database_now()) + timedelta(days=29), generation=0, action='preview')


class Publication(TransactionTestCase):
    def test_namesake(self):
        """An unrelated Coordinator of a Circle with the same name cannot manage or publish platform news."""
        owner, person = laws.ordinary_birth()
        from src.intevia.services.circle_birth_messages import BirthRefused
        with self.assertRaises(BirthRefused) as refused:
            form_generic(owner, person, news.TEAM, short_label='Marketing')
        self.assertEqual(refused.exception.code, 'R46')
        local = form_generic(owner, person, "Marketing and Communications", short_label='Marketing')
        circle = models.Circle.objects.get(circle_uuid=local.circle_uuid)
        with connection.cursor() as cursor:
            cursor.execute("SELECT person FROM public.circle_holders(%s, %s, %s)",
                           [circle.pk, news.database_now(), news.database_now()])
            self.assertIn((person.pk,), cursor.fetchall())
        account = signed_in(person)
        for scope in ([owner.organism_id, local.circle_uuid], [owner.organism_id, uuid5(owner.organism_id, 'R:initial:' + news.TEAM)]):
            self.assertEqual(account.get(reverse('news_manage', args=scope)).status_code, 404)
            self.assertEqual(account.post(reverse('news_write', args=scope), fields()).status_code, 404)
            self.assertEqual(account.post(reverse('news_publish', args=scope + [uuid4()])).status_code, 404)
        self.assertFalse(news.Draft.objects.exists())

    def test_save_pressed_twice_makes_one_draft(self):
        """A new announcement's form pressed twice keeps one draft, and other words change that same draft."""
        actor, scope = team()
        account = signed_in(actor)
        form = reverse('news_write', args=scope)
        first = account.get(form).context['form'].initial['first']
        words = fields() | dict(first=first, action='save')
        for _ in range(2):
            self.assertRedirects(account.post(form, words), reverse('news_manage', args=scope))
        self.assertEqual(news.Draft.objects.get().generation, 1)
        account.post(form, words | dict(title='Changed title'))
        self.assertEqual(news.Draft.objects.get().title, 'Changed title')

    def test_publication(self):
        """Only a fresh personal preview publishes exactly once and the wording cannot be overwritten."""
        actor, scope = team()
        account = signed_in(actor)
        form = reverse('news_write', args=scope)
        self.assertContains(account.get(reverse('circle_page', args=scope)), 'Manage announcements')
        self.assertEqual(account.get(form).context['form'].initial['show_until'], fields()['show_until'])
        response = account.post(form, fields(), follow=True)
        self.assertEqual(response.status_code, 200)
        token = response.context['token']
        self.assertTrue(token)
        draft = news.Draft.objects.get()
        scope.append(draft.key)
        publish = reverse('news_publish', args=scope)
        fresh = account.post(reverse('news_edit', args=scope), fields() | dict(generation=1, title='Changed title'), follow=True)
        self.assertEqual(account.post(publish, {'preview': token}).status_code, 409)
        self.assertFalse(news.Original.objects.exists())
        for _ in range(2):
            self.assertEqual(account.post(publish, {'preview': fresh.context['token']}).status_code, 302)
        self.assertEqual(news.Version.objects.get().title, 'Changed title')
        self.assertFalse(models.AnnouncementOpen.objects.exists())
        for command in ('UPDATE core_announcementversion SET title=title', 'DELETE FROM core_platformannouncement',
                        'TRUNCATE core_announcementversion'):
            with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(command)


def announce(actor, scope, title="Beta opens"):
    at = news.database_now()
    with transaction.atomic():
        item = news.Original.objects.create(circle=models.Circle.objects.get(circle_uuid=scope[1]),
                                            published_at=at, show_until=news.day(at))
        news.Version.objects.create(original=item, revision=1, title=title, body='Original text',
                                    publisher=actor, published_at=at, draft_key=uuid4(), generation=1)
    return item


class Reading(TransactionTestCase):
    def test_open(self):
        """Only an explicit current open records the reader, once across contexts, up to midnight UTC."""
        from datetime import datetime, time, timezone
        from unittest.mock import patch
        actor, scope = team()
        item = announce(actor, scope)
        account = signed_in(actor)
        url = reverse('news_detail', args=[item.reference])
        index = reverse('discussion_index', args=[scope[0]])
        self.assertContains(account.get(index, {'news': 1}), 'Beta opens', count=1)
        self.assertEqual(account.head(url).status_code, 200)
        self.assertNotContains(account.get(url), 'Original text')
        self.assertEqual(account.post(url + '?org=' + str(uuid4())).status_code, 404)
        self.assertFalse(models.AnnouncementOpen.objects.exists())
        end = datetime.combine(item.show_until + timedelta(days=1), time.min, timezone.utc)
        with patch.object(news, 'database_now', return_value=end - timedelta(microseconds=1)):
            self.assertContains(account.post(url + '?org=' + str(scope[0]), follow=True), 'Original text')
        self.assertEqual(account.post(url).status_code, 302)
        self.assertContains(account.get(url), 'Original text')
        other = signed_in(laws.support.register_test_learner(username='another-' + uuid4().hex))
        self.assertNotContains(other.get(url), 'Original text')
        with patch.object(news, 'database_now', return_value=end):
            self.assertNotContains(account.get(index, {'news': 1}), 'Beta opens')
            self.assertContains(account.get(index, {'earlier': 1}), 'Beta opens')
            self.assertContains(other.post(url, follow=True), 'It stopped appearing on Home')
        self.assertEqual(models.AnnouncementOpen.objects.get().recipient, actor)


class Waiting(TransactionTestCase):
    def test_home(self):
        """Waiting for you reads each unopened original once with constant queries across both dimensions."""
        from types import SimpleNamespace
        from django.test.utils import CaptureQueriesContext
        from core import home_answers, home_notices
        from tests import s015_0021_support as fixtures
        actor, scope = team()
        account = signed_in(actor)
        item = announce(actor, scope)
        request = SimpleNamespace(user=actor.credential, intevia_identity=actor, GET={})

        def measure(total, memberships):
            self.assertEqual(models.OrganismMembership.objects.filter(identity=actor).count(), memberships)
            with CaptureQueriesContext(connection) as calls:
                answers = home_answers.home_rows(request)['answers']
            self.assertFalse(answers['failed'])
            with self.assertNumQueries(1):
                rows = home_notices.read(actor, limit=40)
            self.assertEqual(len({r['announcement'] for r in rows if r['kind'] == 'announcement'}), total)
            self.assertEqual(len([r for r in rows if r['kind'] == 'announcement']), total)
            print('QUERIES Waiting for you', len(calls), 'announcements', total, 'organisations', memberships)
            return len(calls)

        with transaction.atomic(), connection.cursor() as cur:
            initial = measure(1, 1)
            for number in range(29):
                announce(actor, scope, f'Update {number}')
            self.assertEqual(measure(30, 1), initial)
            tags = sorted([fixtures.fresh() for _ in range(29)], key=lambda tag: fixtures.u('organism:' + tag))
            for tag in tags:
                fixtures.found_nonroot(cur, tag=tag, identity_id=actor.pk, fixture_at=news.database_now())
            self.assertEqual(measure(30, 30), initial)
            pages = [home_notices.read(actor, offset=i) for i in (0, 10, 20, 30)]
            self.assertEqual(len({r['announcement'] for page in pages for r in page if r['announcement']}), 30)
            transaction.set_rollback(True)
        self.assertContains(account.get(reverse('shell')), 'Beta opens', count=1)
        self.assertEqual(account.post(reverse('news_detail', args=[item.reference])).status_code, 302)
        self.assertNotContains(account.get(reverse('shell')), 'Beta opens')


class Corrections(TransactionTestCase):
    def test_correct(self):
        """Only the Coordinator can append wording and the original's date, expiry and openings stand."""
        from unittest.mock import patch
        from core import home_notices
        from tests import test_special_circle_join as join
        actor, scope = team()
        item = announce(actor, scope)
        author = signed_in(actor)
        person = laws.add_member(item.circle.parent_organism)
        args = join.application(item.circle.parent_organism, item.circle, person)
        join.circles.request_place(**args)
        join.answer(args, actor, 'ACCEPT')
        reader = signed_in(person)
        start = reverse('news_correct', args=scope + [item.reference])
        page = reverse('news_detail', args=[item.reference])
        self.assertEqual(reader.post(page).status_code, 302)
        self.assertEqual(reader.get(start).status_code, 404)
        changes = dict(base=1, generation=0, action='preview', title='Beta opened', body='New wording',
                       show_until=item.show_until + timedelta(days=60))
        self.assertIn('reason', author.post(start, changes).context['form'].errors)
        changes['reason'] = 'Fixed the date'
        incomplete = author.post(start, changes | dict(body=''))
        self.assertContains(incomplete, 'Give a title and text for the correction.')
        self.assertNotContains(incomplete, 'a date no earlier than today')
        self.assertFalse(news.Draft.objects.filter(original=item).exists())
        preview = author.post(start, changes, follow=True)
        self.assertContains(preview, 'Preview correction')
        key = news.Draft.objects.get(original=item).key
        publish = reverse('news_publish', args=scope + [key])
        proof = {'preview': preview.context['token']}
        self.assertEqual(reader.get(reverse('news_preview', args=scope + [key])).status_code, 404)
        self.assertEqual(reader.post(publish, proof).status_code, 404)
        self.assertContains(author.post(publish, proof, follow=True), 'Correction published')
        self.assertEqual(author.post(publish, proof).status_code, 302)
        self.assertEqual(author.post(start, changes).status_code, 409)
        self.assertEqual([row['title'] for row in home_notices.read(actor) if row['announcement']], ['Beta opened'])
        self.assertFalse(any(row['announcement'] for row in home_notices.read(person)))
        with patch.object(news, 'database_now', return_value=item.published_at + timedelta(days=2)):
            preview = author.post(start, changes | dict(base=2, title='Final title', reason='Made the title clear'), follow=True)
            key = news.Draft.objects.get(original=item).key
            self.assertEqual(author.post(reverse('news_publish', args=scope + [key]),
                                         {'preview': preview.context['token']}).status_code, 302)
            result = reader.get(page)
            for line in ['Earlier announcement', 'Final title', 'Made the title clear', 'Earlier wording',
                         'Fixed the date', 'Original text', 'Beta opened']:
                self.assertContains(result, line)
        current = news.Original.objects.get()
        self.assertEqual((current.reference, current.show_until, current.published_at),
                         (item.reference, item.show_until, item.published_at))
        self.assertEqual(current.versions.count(), 3)
        self.assertEqual(models.AnnouncementOpen.objects.get().recipient, person)
