"""Who may open what, on every route the URL files hold (direction 715, box 1)."""
from uuid import uuid4

from django.db import connection
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from core import models as m, removal_press
from src.intevia.services import circle_commands as commands
from tests import route_walk as walk, test_circle_events as circles, test_law_acts as fixtures, test_removal_press as removal
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class Doors(TransactionTestCase):
    setUp = circles.Events.setUp
    create = circles.Events.create
    edit = circles.Events.edit
    leave = removal.RemovalPressTests.leave

    def gone(self):
        self.asker, self.organisation = self.member, self.lo
        self.leave()

    def test_every_route_answers_a_visitor(self):
        """A visitor who is not signed in meets the sign-in page, a refusal or a listed public page on every route."""
        self.assertEqual(sorted(walk.PUBLIC - {route.name for route in walk.routes()}), [],
                         "PUBLIC in tests/route_walk.py names a route that no longer exists. Take the name out.")
        said = walk.walked_as_a_visitor(Client())
        with self.settings(SETTINGS_MODULE="intevia.alpha_settings", INTEVIA_ACCOUNT_PAGES_ENABLED=True,
                           INTEVIA_ACCOUNT_JOIN_ENABLED=True, INTEVIA_EMAIL_BASE_URL="https://accounts.example.invalid"):
            said += walk.walked_as_a_visitor(Client())
        self.assertEqual(said, [], "\n".join(said))

    def test_every_organisation_route_is_the_same_for_a_stranger_and_a_made_up_key(self):
        """A signed-in person from outside gets one answer for an organisation's real key and for a made-up key."""
        stranger = fixtures.ordinary_birth()[1]
        differing = walk.same_for_both(signed_in(stranger), signed_in(stranger), dict(org=self.org))
        self.assertEqual(differing, [], "\n".join(differing))

    def test_inner_keys_of_another_organisation_open_nothing(self):
        """A Circle, Topic or event key of another organisation, under one's own, answers as a made-up key does."""
        other, stranger = fixtures.ordinary_birth()
        theirs = commands.form(credential=stranger.credential, organism_uuid=other.organism_id, circle_uuid=uuid4(),
                               kind="GENERIC", name="Bird walks", short_label="Birds", purpose="Walk the hedges.",
                               request_uuid=uuid4())
        away, plan = signed_in(stranger), reverse("circle_event_plan", args=[other.organism_id, theirs.circle_uuid])
        self.assertEqual(away.post(plan, dict(self.data, key=away.get(plan).context["form"]["key"].value())).status_code, 302)
        event = m.CircleEvent.objects.get(circle=theirs)
        foreign = dict(circle=theirs.circle_uuid, thread=event.thread_uuid, event=event.event_uuid)
        those = [route for route in walk.of_an_organisation() if set(route.parts) & set(foreign)]
        self.assertGreater(len(those), 60)
        differing = walk.same_for_both(self.lead, signed_in(self.planner), dict(foreign, org=self.org), dict(org=self.org), those)
        self.assertEqual(differing, [], "\n".join(differing))
        opened = [route.label for route in those
                  if signed_in(self.planner).get(route.address(dict(foreign, org=self.org))).status_code == 200]
        self.assertEqual(opened, [])

    def test_every_organisation_page_refuses_a_person_who_has_left(self):
        """A session made before leaving gets, for the organisation's key, the answer a made-up key gets."""
        first, second = self.reader, signed_in(self.member)
        self.assertEqual(first.get(reverse("organisation_home", args=[self.org])).status_code, 200)
        self.gone()
        differing = walk.same_for_both(first, second, dict(org=self.org))
        self.assertEqual(differing, [], "\n".join(differing))

    def test_a_leavers_notices_show_nothing_of_the_organisation(self):
        """A notice that waited before its reader left the organisation is not shown on Home and opens nothing."""
        self.assertEqual(self.edit("change", **dict(self.data, time="18:00", reason="The tide is earlier.")).status_code, 302)
        self.assertContains(self.reader.get(reverse("shell")), self.item.title + " has changed")
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM core_homenotice WHERE recipient_id=%s AND opened_at IS NULL", [self.member.pk])
            notice, = (row[0] for row in cursor.fetchall())
        self.gone()
        self.assertNotContains(self.reader.get(reverse("shell")), self.item.title)
        self.assertNotContains(self.reader.post(reverse("circle_event_news", args=[notice])), self.item.title, status_code=404)
        self.assertRedirects(self.reader.post(reverse("open_notice", args=[notice])), reverse("shell"),
                             fetch_redirect_response=False)


@override_settings(ALLOWED_HOSTS=["testserver"])
class RemovedPerson(TransactionTestCase):
    setUp = removal.RemovalPressTests.setUp
    ready = removal.RemovalPressTests.ready
    granted = removal.RemovalPressTests.granted
    leave = removal.RemovalPressTests.leave

    def test_a_removed_persons_old_cookie_opens_nothing(self):
        """A browser that kept its cookie through the removal is a visitor on every route."""
        browser = signed_in(self.asker)
        self.assertEqual(browser.get(reverse("shell")).status_code, 200)
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        said = walk.walked_as_a_visitor(browser)
        self.assertEqual(said, [], "\n".join(said))
        self.assertRedirects(browser.get(reverse("shell")), reverse("login") + "?next=" + reverse("shell"),
                             fetch_redirect_response=False)
