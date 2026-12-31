"""Support, box S3 and the figures (direction 163): a fault INTEVIA can name is one request with its times, and Support's list shows a few figures of the process."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import path, reverse

from core import models, support
from intevia.urls import handler500, urlpatterns as real_pages
from tests import test_law_acts as law
from tests.test_support_team import TeamFixture
from tests.test_uc1_office_page import signed_in

RULE = dict(rule="Quorum for a Board vote", clause="9.3", reason="CQ_SETTINGS_INPUT")


def broken(request, org):
    raise ValueError("private words")


urlpatterns = [path("broken/<uuid:org>/", broken, name="broken_page"), *real_pages]


@override_settings(ALLOWED_HOSTS=["testserver"])
class SupportFaultTests(TeamFixture, TransactionTestCase):

    @override_settings(ROOT_URLCONF=__name__, DEBUG=False)
    def test_an_unexpected_page_failure_keeps_counts_without_private_words(self):
        """666. One tier 2 request counts a burst across organisations using only code facts."""
        other, _ = law.ordinary_birth(offering_choice="FREE")
        client = Client(raise_request_exception=False)
        with patch.object(support, "_now", return_value=support._now()):
            for owner in (self.lo, self.lo, other):
                response = client.post(f"/broken/{owner.organism_id}/?private=query", {"note": "private form"})
                self.assertContains(response, "INTEVIA Support has been told", status_code=500)
                self.assertContains(response, "check before sending it again", status_code=500)
                self.assertNotIn(b"private", response.content)
        request = models.SupportRequest.objects.get(kind="FAULT")
        self.assertEqual((request.tier, request.sender), ("2", None))
        self.assertEqual(request.fault.times.count(), 2)
        shown = support.fault_shown(request.fault, support._now())
        self.assertEqual((shown["count"], shown["organisations"], [n for _, n in shown["named"]]), (3, 2, [2, 1]))
        self.assertEqual(dict(shown["facts"]), {"Page": "broken_page", "Error": "ValueError",
                         "File": __name__.replace(".", "/") + ".py", "Line": str(broken.__code__.co_firstlineno + 1),
                         "INTEVIA": settings.INTEVIA_RELEASE})

    def test_the_error_page_needs_no_frame_or_database(self):
        """666. When reporting fails the standalone page gives the email and warns only about a submission."""
        from core.page_failure import server_error
        for method in ("GET", "POST"):
            request = RequestFactory().generic(method, "/")
            try:
                raise RuntimeError("private words")
            except RuntimeError:
                with self.assertNumQueries(0), patch.object(support, "fault", side_effect=OperationalError("private")):
                    response = server_error(request)
            self.assertContains(response, "mailto:support@openintevia.org", status_code=500)
            self.assertEqual(b"check before sending it again" in response.content, method == "POST")
            self.assertNotIn(b"private", response.content)
        try:
            raise BrokenPipeError()
        except BrokenPipeError:
            with patch.object(support, "fault") as report:
                server_error(request)
                report.assert_not_called()

    def test_one_fault_in_two_organisations_is_one_request_with_its_count(self):
        """TAR-1: S3 count (WN4). The same refused rule in two organisations is one request at tier 2, sent by INTEVIA itself, with two times; the team's list and the fault's page say so, with the rule and its clause number."""
        other, _ = law.ordinary_birth(offering_choice="FREE")
        self.assertTrue(support.refused_voting_rule(self.lo, **RULE))
        self.assertTrue(support.refused_voting_rule(other, **RULE))
        known = models.SupportFault.objects.get()
        request = models.SupportRequest.objects.get(kind="FAULT")
        self.assertEqual((known.times.count(), request.sender, request.tier, request.fault), (2, None, "2", known))
        opening = request.moves.get()
        self.assertEqual((opening.to_tier, opening.moved_by), ("2", None))
        devi = signed_in(self.devi)
        self.assertContains(devi.get(self.list), "Happened 2 times, in 2 organisations.")
        page = devi.get(reverse("support_team_request", args=[self.lo.organism_id, self.circle.circle_uuid, request.request_uuid]))
        self.assertContains(page, "Quorum for a Board vote")
        self.assertContains(page, "9.3")
        self.assertContains(page, "INTEVIA itself")

    def test_a_closed_fault_that_happens_again_is_open_again_and_a_record_looked_at_twice_is_one_time(self):
        """TAR-1: S3 again. A fault closed and then met again is back in the list, with the reopening kept; a record that cannot be shown is reported once however often it is looked at."""
        support.refused_voting_rule(self.lo, **RULE)
        request = models.SupportRequest.objects.get(kind="FAULT")
        support.take(self.devi, request)
        support.close(self.devi, request, why="Mended.")
        support.refused_voting_rule(self.lo, **RULE)
        request.refresh_from_db()
        self.assertEqual((request.status, request.moves.last().why), ("NOT_TAKEN", "Reopened: it happened again"))
        record = uuid4()
        for _ in range(3):
            self.assertTrue(support.unshowable_record("enrolment", record, "Its Course could not be confirmed"))
        self.assertEqual(models.SupportFault.objects.get(key__startswith=support.RECORD_UNSHOWN).times.count(), 1)

    def test_a_closed_fault_that_comes_back_tells_support_once(self):
        """Return 320, point 1 (direction 335, box 2, point 3). Opened again, it is emailed to the team. A later telling of
        the same fault, while it is open, emails nobody."""
        from django.core import mail
        from email_foundation.models import AddressRecord
        AddressRecord.objects.update_or_create(identity=self.devi, defaults={
            "verified_address": "devi@example.invalid", "verified_at": support._now()})
        support.refused_voting_rule(self.lo, **RULE)
        request = models.SupportRequest.objects.get(kind="FAULT")
        support.take(self.devi, request)
        support.close(self.devi, request, why="Mended.")
        mail.outbox.clear()
        support.refused_voting_rule(self.lo, **RULE)
        support.refused_voting_rule(self.lo, **RULE)
        self.assertEqual([(message.to, message.subject) for message in mail.outbox],
                         [(["devi@example.invalid"], f"A closed request is open again for {support.SUPPORT_CIRCLE}: {request.number}")])

    def test_where_nobody_can_be_emailed_one_line_of_the_log_says_so(self):
        """Return 338, O7. A new fault, and the same one closed and back again, with a member who has no confirmed address.
        The line holds the request's number and the Circle, and nobody's name."""
        for act in ("new", "again"):
            with self.subTest(act), self.assertLogs("intevia.support", level="ERROR") as log:
                support.refused_voting_rule(self.lo, **RULE)
            request = models.SupportRequest.objects.get(kind="FAULT")
            self.assertEqual([record.getMessage() for record in log.records],
                             [f"Nobody could be emailed about request {request.number} in {support.SUPPORT_CIRCLE}."])
            support.take(self.devi, request)
            support.close(self.devi, request, why="Mended.")

    def test_a_persons_request_from_the_same_refusal_is_joined_to_the_fault(self):
        """TAR-1: S3 join. After the refusal the form tells the person Support already knows; their request is joined to the fault and shown under it."""
        from urllib.parse import urlencode
        met = support.refused_voting_rule(self.lo, **RULE)
        asker = signed_in(self.asker)
        form = reverse("support_ask") + "?" + urlencode({"from": "voting", "org": self.lo.organism_id, "about": met})
        self.assertContains(asker.get(form), "INTEVIA has already told Support what it refused and why.")
        press = {"kind": "PROBLEM", "words": "What do we do now?", "came_from": "voting", "organisation": str(self.lo.organism_id)}
        sent = asker.post(reverse("support_ask"), press | {"key": str(uuid4()), "about": "Voting will not turn on",
                                                           "about_record": met})
        self.assertEqual(sent.status_code, 302)
        joined = models.SupportRequest.objects.get(about="Voting will not turn on")
        self.assertEqual(joined.fault, models.SupportFault.objects.get())
        # Direction 183: the very time, and no other. The same page with no reference, or an altered one, joins nothing,
        # though the organisation has an older time of the same fault.
        plain = reverse("support_ask") + f"?from=voting&org={self.lo.organism_id}"
        self.assertNotContains(asker.get(plain), "INTEVIA has already told Support what it refused and why.")
        for about, reference in (("Voting is off again", ""), ("Voting is still off", met[:-2] + "xx")):
            asker.post(reverse("support_ask"), press | {"key": str(uuid4()), "about": about, "about_record": reference})
            self.assertIsNone(models.SupportRequest.objects.get(about=about).fault)
        own = models.SupportRequest.objects.get(kind="FAULT")
        self.assertContains(signed_in(self.devi).get(reverse("support_team_request", args=[
            self.lo.organism_id, self.circle.circle_uuid, own.request_uuid])), "Voting will not turn on")

    def test_the_figures_say_not_enough_yet_until_five_requests_are_closed(self):
        """TAR-1: figures. With one closed request the times read "Not enough yet"; with five they give the middle time, and the open requests are counted by tier."""
        devi = signed_in(self.devi)
        support.take(self.devi, self.made)
        support.close(self.devi, self.made, why="Answered.")
        first = devi.get(self.list)
        self.assertContains(first, "How Support is doing")
        self.assertContains(first, "Not enough yet")
        self.assertContains(first, "Fewer than 5 requests were closed in the last 30 days")
        for _ in range(4):
            more = support.ask(self.asker, key=uuid4(), kind="QUESTION", about="Another", words="Another question.")
            support.take(self.devi, more)
            support.close(self.devi, more, why="Answered.")
        models.SupportRequest.objects.filter(status="CLOSED").update(
            created_at=support._now() - timedelta(hours=3))
        support.ask(self.asker, key=uuid4(), kind="QUESTION", about="Still open", words="An open question.")
        shown = support.figures(support._now())
        self.assertEqual(shown["cards"][1]["value"], "Half within 3 hours")
        self.assertEqual(dict(shown["open"])["Tier 1: discuss and settle"], 1)
        self.assertContains(devi.get(self.list), "Half within 3 hours")

    @override_settings(INTEVIA_RECEIPTS_ADDRESS="https://receipts.example/main")
    def test_the_hourly_look_at_the_stamp_tells_support_itself(self):
        """Releases 3 and 4 together. The look's own command files one request, at tier 2, and adds nothing while it is open or
        closed for less than a day. A day after Support closed it, a silence that still lasts opens it again. A mismatch
        that is known is never told twice."""
        from io import StringIO
        from unittest.mock import patch

        from django.core.management import call_command

        from core import stamp_watch
        silence = f"{stamp_watch.SERVICE}:freetsa:2027-01-12T13:00:00Z"
        mismatch = f"{stamp_watch.MISMATCH}:2027-01-12T15:00:00Z"
        found = [(silence, "One timestamp service has fallen silent", "It gave no reply that counted", {"The service": "freetsa"}),
                 (mismatch, "The hourly stamp reports a mismatch in the record", "A link did not agree", {"The hour": "2027-01-12T15:00:00Z"})]

        def look(later=timedelta(0)):
            said, now = StringIO(), support._now() + later
            with patch.object(stamp_watch, "judge", return_value=found), \
                    patch("core.management.commands.stamp_watch.database_now", return_value=now):
                call_command("stamp_watch", stdout=said)
            return said.getvalue().splitlines()

        def times(key):
            return models.SupportFault.objects.get(key=key).times.count()

        self.assertEqual([line.split(". ")[-1] for line in look()], ["INTEVIA Support has been told."] * 2)
        for request in models.SupportRequest.objects.filter(kind="FAULT"):
            self.assertEqual((request.tier, request.status), (support.Tier.TWO, "NOT_TAKEN"))
        self.assertEqual([line.split(". ")[-1] for line in look()], ["Nothing new was told."] * 2)
        for request in models.SupportRequest.objects.filter(kind="FAULT"):
            support.take(self.devi, request)
            support.close(self.devi, request, why="Asked the service.")
        look(timedelta(hours=23))
        self.assertEqual((times(silence), times(mismatch)), (1, 1))
        self.assertIn("its request was closed, and has come back.", look(timedelta(hours=25))[0])
        self.assertEqual((times(silence), times(mismatch)), (2, 1))
        self.assertEqual(models.SupportRequest.objects.get(fault__key=silence).status, "NOT_TAKEN")
        self.assertEqual(models.SupportRequest.objects.get(fault__key=mismatch).status, "CLOSED")

    @override_settings(INTEVIA_RECEIPTS_ADDRESS="https://receipts.example/main")
    def test_a_service_answering_again_reaches_the_existing_support_card_once(self):
        """Keep the first observed answer on the one occurrence, even after Support closed it."""
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        from core import stamp_watch
        from tests import test_stamp_watch as watch

        silent = (f"sk=missing tsa=ok previous=held whole=not-read last-whole={watch.HOUR % '03'} "
                  f"silent=sk:{watch.HOUR % '12'} result=incomplete")
        judge = watch.StampWatchTests().judge

        def look(hours):
            with patch.object(stamp_watch, "judge", return_value=judge(hours)):
                call_command("stamp_watch", stdout=StringIO())

        look({"14": silent})
        request = models.SupportRequest.objects.get(kind="FAULT")
        known = request.fault
        first = known.times.get()
        support.take(self.devi, request)
        support.close(self.devi, request, why="Asked the service.")
        look({"14": silent, "15": watch.CALM})
        look({"14": silent, "16": watch.CALM})
        request.refresh_from_db()
        self.assertEqual(request.status, "CLOSED")
        self.assertEqual(known.times.get().at, first.at)
        self.assertEqual(dict(support.fault_shown(known, support._now())["facts"]),
                         {**first.facts, stamp_watch.ENDED: watch.HOUR % "15"})

    @override_settings(INTEVIA_RECEIPTS_ADDRESS="https://receipts.example/main")
    def test_mismatch_codes_on_the_support_card_are_whole(self):
        """The information prepared for the support card preserves all ten mismatch codes from the tested report, in order."""
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        from core import stamp_watch
        from tests import test_stamp_watch as watch

        codes = [f"rewritten:{n:016x}" for n in range(10)]
        status = (watch.CALM.replace("previous=held", "previous=mismatch")
                  .replace("result=stamped", "result=mismatch ") + " ".join(codes))
        found = watch.StampWatchTests().judge({"16": status})
        with patch.object(stamp_watch, "judge", return_value=found):
            call_command("stamp_watch", stdout=StringIO())
        known = models.SupportFault.objects.get(key=f"{stamp_watch.MISMATCH}:{watch.HOUR % '16'}")
        facts = dict(support.fault_shown(known, support._now())["facts"])
        shown = " ".join(facts.get(key, "") for key in ("What the run published", "More chain codes"))
        self.assertEqual(shown.split(), codes)
