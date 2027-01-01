import os
import secrets
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.db import transaction
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core import waiting_email, event_guests as guests, models as m
from src.intevia.services.clock import database_now
from tests import test_circle_events as circles


@override_settings(ALLOWED_HOSTS=["testserver"])
class Guests(TransactionTestCase):
    setUp = circles.Events.setUp
    create = circles.Events.create
    edit = circles.Events.edit

    def invite(self, email=""):
        self.address = reverse("guest_manage", args=[*self.args, self.item.event_uuid])
        data = dict(name="Rosa Lind", email=email, words="Rosa, I would love to show you how we plan our spring survey.")
        preview = self.lead.post(self.address, dict(data, action="preview"))
        self.assertEqual(preview.status_code, 200)
        self.submit = dict(data, action="invite", proof=preview.context["proof"])
        self.assertEqual(self.lead.post(self.address, self.submit).status_code, 302)
        self.row = self.item.guests.latest("pk")
        self.url = guests.link(self.row)
        self.key = self.url.split("#")[1]
        self.client = Client()
        self.version = self.item.changes.latest("pk").pk

    def visit(self):
        return self.client.post(reverse("guest_page"), dict(key=self.key))

    def calendar(self):
        return self.client.post(reverse("guest_file"), dict(key=self.key))

    def reply(self, answer):
        return self.client.post(reverse("guest_page"), dict(key=self.key, answer=answer, version=self.version))

    def test_one_event(self):
        """The guest sees one event and gains no access to the other event or the organisation."""
        self.invite()
        self.data.update(title="Another private event")
        other = self.create()
        page = self.visit()
        self.assertContains(page, self.item.title)
        self.assertNotContains(page, self.data["title"])
        self.assertNotContains(page, "Who is coming")
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertIn("noindex", page["X-Robots-Tag"])
        for path in (other, self.link, reverse("organisation_home", args=[self.org])):
            self.assertIn(self.client.get(path+"#"+self.key).status_code, (302, 403, 404))
        self.assertEqual(self.reader.get(self.address).status_code, 404)
        self.assertFalse(self.item.guests.exclude(coming=None).exists())

    def test_withdraw(self):
        """A withdrawn link and an unknown one show the same refusal even after replaying the preview."""
        self.invite()
        self.lead.post(self.address, dict(action="withdraw", guest=self.row.pk))
        self.lead.post(self.address, self.submit)
        bad = self.client.post(reverse("guest_page"),dict(key="x"*64))
        for response in (self.visit(), self.reply("yes"),
                         self.calendar()):
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.content, bad.content)
        self.assertFalse(self.item.guests.exists())

    def test_call(self):
        """Only a current yes reveals the call and the guest calendar never contains either private link."""
        self.invite()
        browser = Client(enforce_csrf_checks=True)
        browser.get(reverse("guest_page"))
        opened = browser.post(reverse("guest_page"), dict(key=self.key),
                              HTTP_ORIGIN="http://testserver", HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value)
        self.assertNotContains(opened, self.item.call_link)
        for answer in (None, "yes", "no"):
            if answer:
                self.assertEqual(self.reply(answer).status_code, 200)
            page = self.visit()
            self.assertEqual(self.item.call_link.encode() in page.content, answer == "yes")
            file = self.calendar()
            self.assertContains(file, "BEGIN:VEVENT")
            self.assertNotContains(file, self.item.call_link)
            self.assertNotContains(file, "key=")

    def test_limit(self):
        """The Coordinator must preview each invitation and may have ten guests at most."""
        self.invite()
        self.assertEqual(self.lead.post(self.address, dict(self.submit, name="Other")).status_code, 400)
        for _ in range(9):
            self.invite()
        self.assertEqual(self.lead.post(self.address, self.submit).status_code, 400)
        self.assertEqual(self.item.guests.count(), 10)

    def test_home(self):
        """Only the inviter opens the latest answer on Home and a later answer waits again."""
        self.invite()
        self.reply("yes")
        self.row.refresh_from_db()
        data = dict(action="seen", guest=self.row.pk, answered=self.row.answered.isoformat())
        self.assertContains(self.lead.get(reverse("shell")), "Rosa Lind is coming")
        self.assertNotContains(self.reader.get(reverse("shell")), "Rosa Lind is coming")
        self.lead.post(self.address, data)
        self.assertFalse(self.item.guests.get().unread)
        self.reply("no")
        self.lead.post(self.address, data)
        self.assertTrue(self.item.guests.get().unread)

    @override_settings(SETTINGS_MODULE="intevia.alpha_settings", INTEVIA_ACCOUNT_PAGES_ENABLED=True,
                       INTEVIA_ACCOUNT_JOIN_ENABLED=True, INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid")
    def test_join(self):
        """Joining from an invitation puts the event on the new Home without giving membership."""
        self.invite()
        with self.settings(INTEVIA_ACCOUNT_JOIN_ENABLED=False):
            self.assertNotContains(self.visit(), "Make an account")
            self.assertEqual(self.client.post(reverse("guest_page"), dict(key=self.key, join="yes")).status_code, 404)
        self.assertContains(self.visit(), "Make an account")
        next_page = self.client.post(reverse("guest_page"), dict(key=self.key, join="yes"))
        self.assertEqual(next_page.status_code, 302)
        join = self.client.get(next_page.url)
        self.assertEqual(join.status_code, 200)
        reply = self.client.post(next_page.url, dict(
            name="Rosa Lind", username="rosameadow", password=secrets.token_urlsafe(24),
            accept="on", email="rosa@example.invalid", request_id=join.context["request_id"]))
        self.assertEqual(reply.status_code, 302)
        self.row.refresh_from_db()
        self.assertIsNotNone(self.row.holder_id)
        self.assertFalse(m.OrganismMembership.objects.filter(identity=self.row.holder).exists())
        self.assertContains(self.client.get(reverse("shell")), "As a guest")
        mine = reverse("guest_mine", args=[self.row.pk])
        self.assertContains(self.client.get(mine), self.item.title)
        self.assertEqual(self.reader.get(mine).status_code, 404)
        self.assertEqual(self.client.get(self.link).status_code, 404)
        self.edit("cancel", reason="The river is rising.")
        self.assertContains(self.client.get(reverse("shell")), self.item.title+" was cancelled")

    @override_settings(INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid")
    def test_mail(self):
        """Invitation, change and cancellation each send one private link and no call link."""
        self.invite("rosa@example.invalid")
        self.edit("change", **dict(self.data, time="18:00", reason="The tide is earlier."))
        self.assertContains(self.visit(), "The tide is earlier.")
        self.edit("cancel", reason="The river is rising.")
        self.assertContains(self.visit(), "The river is rising.")
        self.assertEqual(len(mail.outbox), 3)
        for message in mail.outbox:
            self.assertTrue(message.body.count("https://") == 1 and self.url in message.body)
            self.assertTrue(self.item.call_link not in message.body)
            self.assertTrue("30 days after the event" in message.body)

    def test_stop(self):
        """Refusal removes the address and keeps future invitations to it out of the mail."""
        self.invite("rosa@example.invalid")
        self.assertEqual(len(mail.outbox), 1)
        response = self.client.post(reverse("guest_page"), dict(key=self.key, stop="yes"))
        self.assertContains(response, "no more invitations")
        self.assertEqual(m.GuestRefusal.objects.count(), 1)
        self.invite("ROSA@example.invalid")
        self.assertContains(self.lead.get(self.address), "INTEVIA cannot send this invitation.")
        self.assertFalse(m.EventGuest.objects.exclude(email="").exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertContains(self.visit(), "Will you come?")

    def test_stale(self):
        """An answer to an event that has changed since is not recorded, and the guest sees the change."""
        self.invite()
        self.edit("change", **dict(self.data, time="18:00", reason="The tide is earlier."))
        self.assertContains(self.reply("yes"), "The tide is earlier.")
        self.assertIsNone(self.item.guests.get().coming)

    def test_expiry(self):
        """Thirty days after the end the due sweep leaves only an anonymous invitation count."""
        self.invite("rosa@example.invalid")
        self.reply("yes")
        start = database_now()-timedelta(days=30, minutes=self.item.minutes)
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=start+timedelta(minutes=5))
        call_command("meeting_due", stdout=StringIO())
        self.assertContains(self.visit(), self.item.title)
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=start)
        call_command("meeting_due", stdout=StringIO())
        self.assertFalse(m.EventGuest.objects.exists())
        self.assertEqual(m.GuestCount.objects.get(event=self.item).invited, 1)
        self.assertContains(self.visit(), "Invitation unavailable", status_code=404)

    @patch("intevia.fly_health.cleared", return_value=True)
    def test_two_machines_clear_once_an_hour(self, cleared):
        """Of two looks at one moment one clears: the ended invitation, counter and sign-in go, those in use stay, and the next look waits an hour."""
        from concurrent.futures import ThreadPoolExecutor
        from django.contrib.sessions.models import Session
        from django.db import connection
        from django.contrib.sessions.backends.db import SessionStore
        from core import clearing
        from email_foundation.models import AccountLimit

        self.invite("rosa@example.invalid")
        now, ended = database_now(), timedelta(days=30, minutes=self.item.minutes)
        m.CircleEvent.objects.filter(pk=self.item.pk).update(starts_at=now-ended)
        for key, expires, seconds in (("used", now, -1), ("counting", now+timedelta(minutes=15), 900)):
            AccountLimit.objects.create(key=key, expires_at=expires, used=1)
            # Django says when a sign-in ends, by the machine's time: one ended a second ago, one ends in 15 minutes.
            Session.objects.create(session_key=key, session_data="", expire_date=SessionStore().get_expiry_date(expiry=seconds))

        def machine(_):
            try:
                return clearing.clear()
            finally:
                connection.close()

        # The page was served while open, but the clearing's connection now sees a restored copy.
        cleared.return_value = False
        self.assertFalse(clearing.clear())
        self.assertFalse(AccountLimit.objects.filter(pk=clearing.SLOT).exists())
        self.assertTrue(m.EventGuest.objects.filter(pk=self.row.pk).exists())
        cleared.return_value = True
        with ThreadPoolExecutor(2) as machines:
            self.assertEqual(sorted(machines.map(machine, range(2))), [False, True])
        self.assertFalse(m.EventGuest.objects.exists())
        for table, field in ((AccountLimit, "key"), (Session, "session_key")):
            self.assertEqual(set(table.objects.filter(**{field+"__in": ("used", "counting")}).values_list(field, flat=True)), {"counting"})
        self.assertFalse(clearing.clear())
        AccountLimit.objects.filter(pk=clearing.SLOT).update(expires_at=now)
        self.assertTrue(clearing.clear())

    def test_a_fault_in_the_clearing_never_harms_the_page_that_started_it(self):
        """The clearing starts after the page is closed, wakes no Board meeting, does nothing while the site is checked, and its fault stays in the log."""
        from core import clearing

        done, look = [], clearing.look
        middleware = ["core.clearing.AfterThePage", *settings.MIDDLEWARE]
        with override_settings(MIDDLEWARE=middleware), patch("intevia.fly_health.cleared", return_value=True), \
                patch("src.intevia.services.timed_events_cq.wake_meetings") as woken, \
                patch.object(clearing, "_next_look", 0.0), patch.object(clearing, "look", side_effect=lambda: (done.append("look"), look())), \
                patch.object(clearing, "_guests", side_effect=RuntimeError("private words")), self.assertLogs(clearing.log, "ERROR") as logs:
            with patch.dict(os.environ, INTEVIA_MODE="check"):
                self.assertEqual(Client().get(reverse("guest_page")).status_code, 200)
            self.assertEqual(done, [])
            self.assertContains(Client().get(reverse("guest_page")), "Open your invitation")
        self.assertEqual(done, ["look"])
        woken.assert_not_called()
        self.assertEqual(logs.output, ["ERROR:intevia.clearing:The clearing of guests failed (RuntimeError). It is tried again in an hour."])

    def test_mail_limit(self):
        """The fourth invitation to one address in a day is link-only."""
        for _ in range(4):
            self.invite("rosa@example.invalid")
        self.assertEqual(len(mail.outbox), 3)
        self.assertFalse(self.row.email)
        self.assertContains(self.visit(), "Will you come?")

    def test_no_time(self):
        """No guest can be invited while the time of an event is still to be chosen."""
        from datetime import date
        day = date.fromisoformat(self.data["day"])
        key = self.lead.get(self.plan).context["form"]["key"].value()
        fields = dict(self.data, title="Spring reed cut", key=key, time="", offer="1", first=f"{day}T10:00",
                      second=f"{day}T14:00", third=f"{day}T18:00", until=str(day - timedelta(days=1)))
        link = self.lead.post(self.plan, fields).url
        item = m.CircleEvent.objects.get(starts_at=None)
        self.assertContains(self.lead.get(link), "invite a guest once the time is chosen")
        self.assertEqual(self.lead.get(reverse("guest_manage", args=[*self.args, item.event_uuid])).status_code, 404)

    @override_settings(INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid")
    def test_repeat(self):
        """A change to this and every later event of a repeat tells each guest of each changed event once."""
        self.data.update(title="Monday reed watch", every="week", times=3)
        self.create()
        first, second, third = m.CircleEvent.objects.filter(series__isnull=False).order_by("number")
        for self.item in (first, second):
            self.invite("rosa@example.invalid")
        del mail.outbox[:]
        self.item = first
        result = self.edit("change", **dict(self.data, time="18:00", reason="The tide is earlier.", span="remaining"))
        self.assertEqual(result.status_code, 302)
        self.assertEqual(m.CircleEventChange.objects.filter(kind="changed").count(), 3)
        self.assertEqual(sorted(guests.link(g) in message.body for message in mail.outbox
                                for g in m.EventGuest.objects.all()), [False, False, True, True])

    def test_whole_organisation(self):
        """The page of an event of the whole organisation opens for its Coordinator and offers no guest."""
        plan = reverse("organisation_event_plan", args=[self.org])
        key = self.lead.get(plan).context["form"]["key"].value()
        result = self.lead.post(plan, dict(self.data, key=key, title="Spring open day"))
        page = self.lead.get(result.url)
        self.assertContains(page, "Change the event")
        self.assertNotContains(page, "guest")

    def test_member(self):
        """A guest who is now a member of the Circle finds the event once on Home, as a member."""
        self.invite()
        self.item.guests.update(holder=self.member)
        home = self.reader.get(reverse("shell"))
        self.assertContains(home, self.item.title+": will you come?", count=1)
        self.assertNotContains(home, "As a guest")

    def test_cancelled_for_a_new_member(self):
        """Somebody who said yes as a guest and then joined the Circle is told that the event was cancelled."""
        self.invite()
        self.reply("yes")
        self.item.guests.update(holder=self.member)
        self.edit("cancel", reason="The river is rising.")
        self.assertContains(self.reader.get(reverse("shell")), self.item.title+" was cancelled", count=1)


class RemovedInviter(TransactionTestCase):
    setUp = circles.Removal.setUp
    ready = circles.Removal.ready
    granted = circles.Removal.granted
    leave = circles.Removal.leave

    def test_invitations_stay(self):
        """A removed inviter becomes Former member while the invitation lasts until the event’s own deadline."""
        from core import removal_press
        at = database_now()
        root = m.Event.objects.create(owner=self.asker, event_id="circle-event:"+str(circles.uuid4()),
                                      title="Circle event", created_at=at)
        item = m.CircleEvent.objects.create(event=root, event_uuid=circles.uuid4(), circle=self.circle,
                                            living_organism=self.organisation, made_by=self.asker, title="Survey",
                                            starts_at=at+timedelta(days=1), zone="UTC", minutes=60,
                                            online=False, place="The meadow")
        item.changes.create(by=self.asker, kind="made", at=at)
        guest = m.EventGuest(event=item, inviter=self.asker, seed=secrets.token_hex(32), name="Rosa", invited=at)
        guest.digest = guests.digest(guests.token(guest))
        guest.save()
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        page = self.client.post(reverse("guest_page"), {"key": guests.token(guest)})
        self.assertContains(page, "Former member")

    def test_address(self):
        """Removal erases an unclaimed invitation at the confirmed address and preserves other guests' answers."""
        from core import removal_press
        from email_foundation.models import AddressRecord
        at = database_now()
        root = m.Event.objects.create(owner=self.privacy, event_id="circle-event:"+str(circles.uuid4()),
                                      title="Circle event", created_at=at)
        item = m.CircleEvent.objects.create(event=root, event_uuid=circles.uuid4(), circle=self.circle,
                                            living_organism=self.organisation, made_by=self.privacy, title="Survey",
                                            starts_at=at+timedelta(days=300), zone="UTC", minutes=60,
                                            online=False, place="The meadow")
        item.changes.create(by=self.privacy, kind="made", at=at)
        for name, email in (("Rosa Lind", "rosa@EXAMPLE.invalid"), ("Tom Reed", "tom@example.invalid"),
                            ("Rosa Bell", "Rosa@example.invalid")):
            item.guests.create(inviter=self.privacy, seed=secrets.token_hex(32), digest=secrets.token_hex(32),
                               name=name, email=email, invited=at)
        item.guests.create(inviter=self.privacy, seed=secrets.token_hex(32), digest=secrets.token_hex(32),
                           name="Lee", email="rosa@example.invalid", invited=at, holder=self.privacy,
                           coming=True, answered=at)
        AddressRecord.objects.update_or_create(identity=self.asker, defaults=dict(
            verified_address="rosa@example.invalid", verified_at=at))
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertCountEqual(item.guests.values_list("name", flat=True), ["Tom Reed", "Rosa Bell", "Lee"])
        self.assertTrue(item.guests.filter(holder=self.privacy, coming=True, answered=at, email="").exists())

    def test_one_press(self):
        """One press takes the removed person's own invitation with their answer, their marks and their hours."""
        from core import removal_press
        at = database_now()
        root = m.Event.objects.create(owner=self.privacy, event_id="circle-event:"+str(circles.uuid4()),
                                      title="Circle event", created_at=at)
        item = m.CircleEvent.objects.create(event=root, event_uuid=circles.uuid4(), circle=self.circle,
                                            living_organism=self.organisation, made_by=self.privacy, title="Survey",
                                            starts_at=at+timedelta(days=1), zone="UTC", minutes=60,
                                            online=False, place="The meadow")
        item.changes.create(by=self.privacy, kind="made", at=at)
        guest = m.EventGuest(event=item, inviter=self.privacy, holder=self.asker, seed=secrets.token_hex(32),
                             name="Rosa Lind", invited=at, coming=True, answered=at)
        guest.digest = guests.digest(guests.token(guest))
        guest.save()
        item.replies.create(person=self.asker, coming=True, at=at)
        item.choices.create(person=self.asker, suits="1", at=at)
        m.PersonHours.objects.create(identity=self.asker, zone="Europe/London")
        with transaction.atomic():
            waiting_email.choose(self.asker, "day", at)
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual([item.guests.count(), item.replies.count(), item.choices.count(),
                          m.PersonHours.objects.filter(identity=self.asker).count(),
                          m.WaitingEmail.objects.count()], [0, 0, 0, 0, 0])
