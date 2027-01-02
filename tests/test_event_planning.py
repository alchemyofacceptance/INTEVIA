from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from zoneinfo import available_timezones

from django.test import SimpleTestCase, TransactionTestCase

from core import event_planner as planner
from tests import test_circle_events as fixtures


class Hours(SimpleTestCase):
    def test_regions(self):
        """Every real zone belongs to precisely one of the three regions."""
        areas = {planner.region(zone, 2027) for zone in available_timezones()}
        self.assertEqual(areas, set(planner.REGIONS))
        for zone, i in [('America/Toronto', 0), ('Africa/Cairo', 1), ('Asia/Kabul', 2), ('Pacific/Auckland', 2)]:
            self.assertEqual(planner.region(zone, 2027), planner.REGIONS[i])

    def test_evening(self):
        """At 19:00 London ten of twelve are in hours and two are in the night."""
        def profile(name):
            return SimpleNamespace(zone=name, every_day=True, from_time=time(8), to_time=time(21))
        people = {i: profile(name) for i, name in enumerate(
            ['Europe/London'] * 7 + ['America/Toronto'] * 3 + ['Asia/Tokyo', 'Australia/Brisbane'])}
        start = datetime(2027, 1, 14, 19, tzinfo=timezone.utc)
        row, _ = planner.counts(people, people, {}, start, 60)
        self.assertEqual((row['inside'], row['night']), (10, 2))


class Planning(TransactionTestCase):
    setUp = fixtures.Events.setUp
    create = fixtures.Events.create

    def test_private(self):
        """The time strip counts a clash without disclosing the other member’s details."""
        from core import models
        from src.intevia.services.person_names import shown_name
        models.PersonHours.objects.create(identity=self.member, zone='Pacific/Chatham',
                                          from_time=time(8, 17), to_time=time(21, 29))
        self.answer('yes')
        key = self.lead.get(self.plan).context['form']['key'].value()
        result = self.lead.post(self.plan, self.data | dict(key=key, pick='19:00', time=''))
        self.assertContains(result, 'Choose the time')
        self.assertEqual(result.context['focus']['clashes'], 1)
        self.assertEqual(len(result.context['strip']), 24)
        self.assertEqual(len(result.context['best']), 3)
        for text in ('Pacific/Chatham', '08:17', '21:29', shown_name(self.member.pk)):
            self.assertNotContains(result, text)
        self.assertEqual(models.CircleEvent.objects.count(), 1)

    answer = fixtures.Events.answer


class FileNames(SimpleTestCase):
    def test_safe(self):
        """The calendar file is named after the event and its day, whatever signs the event's name holds."""
        from core.event_calendar import file_name
        for title, name in (('UC-563', 'UC-563'), ('a/b:"c"\r\nX', 'a b c X'), ('???', 'Event'), ('con.x', 'Event con.x'), ('Été ☕', 'Été ☕')):
            self.assertEqual(file_name(title, date(2027, 1, 1)), name + ' 1 Jan 2027.ics')


class TimeChanges(SimpleTestCase):
    def test_toronto(self):
        """The London repeat moves one hour in Toronto only in the three weeks between clock changes."""
        from core import event_series as series
        from zoneinfo import ZoneInfo
        for month, first, expected in [(3, 8, [13, 14, 14, 13]), (10, 25, [13, 14, 13])]:
            day = date(2027, month, first)
            dates = series.schedule(day, time(18), 'Europe/London', 'week', len(expected), None)
            self.assertEqual([v.astimezone(ZoneInfo('America/Toronto')).hour for v in dates], expected)
            for start, hour in zip(dates, expected):
                item = SimpleNamespace(series_id=1, zone='Europe/London', starts_at=start,
                    series=SimpleNamespace(first_on=day, local_time=time(18), zone='Europe/London'))
                self.assertEqual(series.shift(item, 'America/Toronto'),
                                 'This week it starts one hour later for you.' if hour == 14 else '')


class Repeat(TransactionTestCase):
    setUp = fixtures.Events.setUp
    create = fixtures.Events.create

    def test_choice_decides(self):
        """What stands in a field that "Where", "Repeats" or "Ends" hides is neither read nor a reason to refuse the form."""
        from core import models
        page = self.lead.get(self.plan)
        for words in ('Does not repeat</option>', '>Repeats</label>', '>Ends</label>', '>Link to the call</label>'):
            self.assertContains(page, words)
        stray = dict(place='The hall', times='1', last_on='soon', ends='last_on')
        for more, made in ((dict(every=''), 1), (dict(every='week', ends='times', times=3), 3),
                           (dict(where='place', call_link='no link'), 1)):
            before = models.CircleEvent.objects.count()
            whole, self.data = self.data, dict(self.data, **stray) | more
            self.create()
            self.data = whole
            self.assertEqual(models.CircleEvent.objects.count() - before, made)
        self.assertEqual(sorted(models.CircleEvent.objects.values_list('place', flat=True)), [''] * 5 + ['The hall'])

    def test_remaining(self):
        """A single press answers every remaining Monday without answering other events."""
        from core import models
        self.data.update(every='week', times=3)
        self.link = self.create()
        key = self.reader.get(self.link).context['key']
        self.assertEqual(self.reader.post(self.link, {'key': key, 'answer': 'yes', 'span': 'remaining'}).status_code, 302)
        replies = models.CircleEventReply.objects.filter(person=self.member, coming=True)
        self.assertEqual(sorted(replies.values_list('event__number', flat=True)), [1, 2, 3])

    edit = fixtures.Events.edit

    def test_moved(self):
        """An event moved out of its repeat claims neither the others' weekday nor a change of the clocks."""
        from core import models
        self.data.update(every='week', times=3)
        self.create()
        self.item = models.CircleEvent.objects.get(number=2)
        self.edit('change', **dict(self.data, zone='America/New_York', time='14:00', reason='Same moment'))
        page = self.reader.get(self.link.replace(str(models.CircleEvent.objects.get(series=None).event_uuid), str(self.item.event_uuid)))
        self.assertContains(page, 'Every week · 3 events')
        for words in ('This week it starts', 'at once'):
            self.assertNotContains(page, words)


class Selection(TransactionTestCase):
    setUp = fixtures.Events.setUp
    create = fixtures.Events.create

    def test_settle(self):
        """A settled mark becomes a yes with one personal notice and an unmarked time does not."""
        from datetime import timedelta
        from django.db.models import F
        from core import models, circle_events
        from django.urls import reverse
        day = date.fromisoformat(self.data['day'])
        key = self.lead.get(self.plan).context['form']['key'].value()
        fields = dict(self.data, title='Spring reed cut', key=key, time='', offer='1',
            first=f'{day}T10:00', second=f'{day}T14:00', third=f'{day}T18:00', until=str(day - timedelta(days=1)))
        result = self.lead.post(self.plan, fields)
        self.assertEqual(result.status_code, 302)
        link = result.url
        item = models.CircleEvent.objects.get(starts_at=None)
        k = self.reader.get(link).context['key']
        self.assertEqual(self.reader.post(link, dict(key=k, suits=['1','3'], words='First is easier')).status_code, 302)
        k = self.lead.get(link).context['key']
        self.assertEqual(self.lead.post(link, dict(key=k, settle='1')).status_code, 404)
        self.assertEqual(self.lead.post(link, dict(key=k, suits='2')).status_code, 302)
        self.assertContains(self.lead.get(reverse('shell')), 'Choose the time for Spring reed cut')
        item.options.update(starts_at=F('starts_at') - timedelta(days=400))
        self.assertNotContains(self.lead.get(reverse('shell')), 'Choose the time for Spring reed cut')
        item.options.update(starts_at=F('starts_at') + timedelta(days=400))
        self.assertEqual(self.lead.post(link, dict(key=k, settle='1')).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.starts_at, item.options.get(position=1).starts_at)
        self.assertEqual(item.replies.get(coming=True, from_choice=True).person_id, self.member.pk)
        self.assertEqual(item.replies.count(), 1)
        self.assertContains(self.reader.get(reverse('shell')), 'You are down as coming', count=1)
        self.assertNotContains(self.reader.get(link), 'First is easier')


class Pair(TransactionTestCase):
    setUp = fixtures.Events.setUp
    create = fixtures.Events.create

    def test_switch(self):
        """Two linked times share one Circle topic and keep a person's yes on only the chosen time."""
        from core import models, circle_events
        key = self.lead.get(self.plan).context['form']['key'].value()
        fields = dict(self.data, key=key, time='', confirm_pair='19:00,12:00',
                      host1=self.planner.pk, host2=self.member.pk)
        self.assertEqual(self.lead.post(self.plan, fields).status_code, 302)
        first, second = models.CircleEvent.objects.filter(held_with__isnull=False).order_by('pk')
        self.assertEqual((first.held_with, second.held_with), (second, first))
        self.assertTrue(first.thread_uuid)
        self.assertEqual(first.thread_uuid, second.thread_uuid)
        from django.db import transaction
        from src.intevia.services.clock import database_now
        for event in (first, second):
            link = circle_events.url(event)
            k = self.reader.get(link).context['key']
            self.assertEqual(self.reader.post(link, dict(key=k, answer='yes')).status_code, 302)
            self.assertEqual(models.CircleEventReply.objects.get(person=self.member, coming=True).event, event)
            with transaction.atomic():
                requests = circle_events.waiting(self.member, database_now())
            self.assertFalse({r["url"] for r in requests} & {circle_events.url(first), circle_events.url(second)})

    def test_organisation(self):
        """An organisation member outside the Circle can answer the organisation's event but cannot plan it."""
        from django.urls import reverse
        from core import models
        client = fixtures.signed_in(fixtures.fixtures.add_member(self.lo))
        plan = reverse('organisation_event_plan', args=[self.org])
        self.assertEqual(client.get(plan).status_code, 404)
        key = self.lead.get(plan).context['form']['key'].value()
        result = self.lead.post(plan, dict(self.data, key=key, title='Spring open day'))
        self.assertEqual(result.status_code, 302)
        self.assertContains(client.get(reverse('organisation_home', args=[self.org])), result.url)
        self.assertContains(client.get(reverse('shell')), 'Spring open day')
        self.assertEqual(client.get(self.link).status_code, 404)
        key = client.get(result.url).context['key']
        self.assertEqual(client.post(result.url, dict(key=key, answer='yes')).status_code, 302)
        marked = [d['slug'] for d in client.get(result.url).context['ui']['domains'] if d['current']]
        self.assertEqual(marked, ['events'])
        event = models.CircleEvent.objects.get(circle=None)
        file = reverse('organisation_event_file', args=[self.org, event.event_uuid])
        self.assertContains(client.get(file), 'Spring open day')
