"""Witness complete released classes, civil windows and the old-opening edit barrier."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection
from django.http import QueryDict
from django.test import SimpleTestCase, TransactionTestCase

from intevia.test_postgresql_backend.clock import advance_to
from core import models
from core.education_forms import LedCalendarForm
from src.intevia.services import education_calendar as dates
from src.intevia.services import education_scheduling as scheduling
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import Reading, seal_release
from src.intevia.services.education_session_commands import Heads, save_reading_list
from src.intevia.services.education_sessions import record_session
from tests import s015_0021_support as support
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.test_education_scheduling import SchedulingFixture, dated, peer_offer


class CourseWindowTests(SchedulingFixture, TransactionTestCase):
    def test_d05(self):
        """U8-DATES3-D05. Two runs of shared Sessions keep independent complete intervals."""
        prior = seal_release(**self.seal())
        foreign = dated(self.placement).classes[0]
        extra = record_session(**self.command(session_uuid=uuid4()))
        current = seal_release(**self.seal(previous=prior.reference, versions=(self.save.reference, extra.reference)))
        calendar = dated(self.placement)
        first, last = calendar.classes
        tomorrow = last.ends_on + timedelta(days=1)
        for bad in (
            (first,), (first, first), (last, first), (first, last, last), (foreign, last),
            (first, replace(last, end_time=None)), (first, replace(last, end_time=time(9))),
            (first, replace(last, end_time=last.start_time)),
            (first, replace(last, ends_on=tomorrow, end_time=time.min)),
        ):
            with self.subTest(rows=bad), self.assertRaises(CourseRefused, msg="Invalid last class passed."):
                self.offer(replace(self.plan, calendar=replace(calendar, classes=bad)))
        self.assertFalse(models.ScheduledCourse.objects.exists(), "Incomplete review created a run.")
        self.assertFalse(models.ScheduledClass.objects.exists(), "A class escaped a refusal.")
        plan = replace(self.plan, calendar=calendar, seat_cap=7)
        offer = self.offer(plan)
        with self.assertRaises(CourseRefused, msg="A different cap bypassed confirmation."):
            self.confirm(replace(offer, plan=replace(plan, seat_cap=8)))
        one = self.confirm(offer)
        later = dated(self.placement, tomorrow)
        two = self.confirm(self.offer(replace(self.plan, calendar=later)))
        self.assertEqual((one.release, two.release), (current.reference, current.reference),
                         "The second run displaced the Release.")
        rows = models.ScheduledClass.objects.order_by("item__position")
        for run, expected in ((one, calendar), (two, later)):
            spans = list(rows.filter(delivery_id=run.delivery).values_list("item_id", "starts_at", "ends_at"))
            self.assertEqual(spans, [(r.item, datetime.combine(r.starts_on, time(10), UTC),
                                      datetime.combine(r.ends_on, time(11), UTC)) for r in expected.classes],
                             "An occurrence moved to the reusable Session or the other run.")
        self.assertEqual(rows.count(), 4, "Class rows were shared across runs.")
        row = rows.filter(delivery_id=one.delivery).first()
        with self.refused("scheduled_class_item"):
            models.ScheduledClass.objects.create(delivery_id=one.delivery, item_id=row.item_id,
                                                 starts_at=row.starts_at, ends_at=row.ends_at)
        with self.refused("scheduled_class_order"):
            rows.filter(pk=row.pk).update(ends_at=row.starts_at)
        with self.refused("sc_d_guard"):
            models.ScheduledCourse.objects.filter(pk=one.delivery).update(seat_cap=8)
        self.assertIsNone(models.ScheduledCourse.objects.get(pk=two.delivery).seat_cap,
                          "An unlimited run inherited the first cap.")

    def test_d07(self):
        """U8-DATES3-D07. A replacement across the old opening rolls all class and parent writes back."""
        extra = record_session(**self.command(session_uuid=uuid4()))
        book = reads._publish(publishing._args(self.lo, self.actor))
        saved = save_reading_list(
            scope=self.scope, heads=Heads(self.plan.course, None, self.empty.reference),
            readings=(Reading(book.document_key, "REQUIRED", interest="AUTHOR"),),
            request=uuid4(), reason="Keep the teaching copy through a change of dates",
        )
        seal_release(**self.seal(collection=saved.reference, versions=(self.save.reference, extra.reference)))
        offer, request = self.offer(replace(self.plan, seat_cap=3)), uuid4()
        run = self.confirm(offer, request=request)

        def fixed_rows():
            parent = models.ScheduledCourse.objects.defer(
                "opens_on", "starts_on", "ends_on", "starts_at", "ends_at"
            ).get(pk=run.delivery)
            # Compare field values, not Django's primary-key-only model equality.
            fixed = {f.attname: getattr(parent, f.attname) for f in parent._meta.concrete_fields
                     if f.attname not in parent.get_deferred_fields()}
            return (fixed, tuple(models.DeliveryEducator.objects.values().order_by("pk")),
                    tuple(models.CourseRelease.objects.values().order_by("pk")),
                    tuple(models.DeliveryReading.objects.values().order_by("pk")),
                    tuple(models.DeliveryReadingItem.objects.values().order_by("pk")))

        locked = fixed_rows()
        self.assertEqual(self.counts(), (1, 1, 1, 1), "The edit needs an appointment and a real reading item.")
        self.assertEqual(locked[0]["request"], request, "Missing confirmation request.")
        self.assertTrue(locked[0]["reviewed_input"], "The review was not recorded.")
        args = {"delivery": run.delivery, "scope": self.scope}
        original = scheduling.read_calendar(**args)
        calendar = original.calendar
        shifted = dated(self.placement, calendar.starts_on + timedelta(days=2), zone="UTC")
        old = original.window.opens_at
        before = support.database_now()

        def edit(proposal, **overrides):
            options = {"previous": original, "calendar": proposal, "confirmed": True, "csrf_checked": True}
            return scheduling.replace_calendar(**args, **(options | overrides))

        for change in ({"confirmed": False}, {"csrf_checked": False}):
            with self.assertRaises(CourseRefused, msg="Unconfirmed replacement succeeded."):
                edit(shifted, **change)
        with self.assertRaisesRegex(CourseRefused, "Enter all Course dates", msg="Omitted calendar raised a type error."):
            scheduling.replace_calendar(**args, previous=original, confirmed=True, csrf_checked=True)
        for missing in (None, {}, "calendar"):
            with self.assertRaisesRegex(CourseRefused, "Enter all Course dates", msg="Wrong calendar refusal."):
                edit(missing)
        with self.assertRaisesRegex(CourseRefused, "Keep the original class time zone", msg="Wrong zone refusal."):
            edit(replace(shifted, zone="Europe/London"))
        for invalid in (replace(shifted, classes=shifted.classes[:1]),
                        replace(shifted, opens_on=shifted.ends_on + timedelta(days=1))):
            with self.assertRaises(CourseRefused, msg="A partial or re-zoned replacement succeeded."):
                edit(invalid)
        for cut in (old, old + timedelta(microseconds=1)):
            with patch.object(scheduling, "database_now", return_value=cut), self.assertRaisesRegex(
                CourseRefused, "Enrolment has opened", msg="A later proposal thawed the stored opening."
            ):
                edit(shifted)
        with patch.object(scheduling, "database_now", side_effect=[before] * 4 + [old]) as clock:
            with self.assertRaisesRegex(CourseRefused, "Enrolment has opened", msg="The last cut was missed."):
                edit(shifted)
            self.assertEqual(clock.call_count, 5, "The refusal did not reach the final boundary check.")
        self.assertEqual(scheduling.read_calendar(**args), original, "A late refusal leaked a changed class.")
        self.assertEqual(fixed_rows(), locked, "A refused edit changed the original evidence.")
        # Move opening to today. The old, still-future opening governs this edit only.
        today = replace(shifted, opens_on=before.astimezone(UTC).date())
        changed = edit(today)
        self.assertEqual(scheduling.read_calendar(**args), changed, "The edit lost committed intervals.")
        self.assertEqual((changed.calendar.opens_on, changed.calendar.starts_on, changed.calendar.ends_on,
                          changed.seat_cap), (today.opens_on, today.starts_on, today.ends_on, 3),
                         "The edit lost a day or moved the cap.")
        self.assertEqual(changed.window.intervals, dates.window(today, tuple(c.item for c in today.classes)).intervals,
                         "Only some class times were replaced.")
        with self.assertRaisesRegex(CourseRefused, "Enrolment has opened", msg="Today's opening moved again."):
            edit(shifted, previous=changed)

        self.assertEqual(fixed_rows(), locked, "An edit changed the receipt, appointment, Release or readings.")
        self.assertEqual(self.confirm(offer, request=request), run, "Replay lost the original receipt.")
        self.assertEqual(scheduling.read_calendar(**args), changed, "Replay replaced the edited calendar.")
        self.assertEqual(fixed_rows(), locked, "Replay rewrote the original evidence.")
        self.assertEqual(self.counts(), (1, 1, 1, 1), "Replay duplicated a delivery or teaching copy.")

    def test_sql_calendar_guard(self):
        """U8-DATES3-D08. A real guard failure at opening undoes the class edit and translates safely."""
        seal_release(**self.seal())
        run = self.confirm(self.offer())
        args = {"delivery": run.delivery, "scope": self.scope}
        original = scheduling.read_calendar(**args)
        proposal = dated(self.placement, original.calendar.starts_on + timedelta(days=3))
        before = support.database_now()
        self.assertLess(before, original.window.opens_at, "The invalid writes need an open edit window.")
        with connection.cursor() as cursor:
            for assignment in ("opens_on=NULL", "starts_on=NULL", "ends_on=NULL",
                               "starts_at=NULL", "ends_at=NULL",
                               "starts_at=starts_at + interval '1 second'",
                               "ends_at=ends_at - interval '1 second'"):
                with self.subTest(assignment=assignment), self.refused("sc_d_guard"):
                    cursor.execute("UPDATE core_scheduledcourse SET " + assignment + " WHERE id=%s", [run.delivery])
        advance_to(original.window.opens_at)
        self.assertGreaterEqual(support.database_now(), original.window.opens_at, "The database cut was not crossed.")
        with self.refused("sc_d_guard"), connection.cursor() as cursor:
            cursor.execute("UPDATE core_scheduledcourse SET opens_on=%s WHERE id=%s",
                           [original.calendar.starts_on, run.delivery])
        # Make only the service see the earlier time. PostgreSQL must reject the parent write.
        with (patch.object(scheduling, "database_now", return_value=before),
              self.assertLogs(scheduling.__name__, level="WARNING") as log,
              self.assertRaisesRegex(CourseRefused, "The dates could not be changed. Check the original opening",
                                     msg="The real guard did not reach the plain refusal.")):
            scheduling.replace_calendar(**args, previous=original, calendar=proposal,
                                        confirmed=True, csrf_checked=True)
        self.assertIn("sc_d_guard", " ".join(log.output), "The console lost the database cause.")
        self.assertEqual(scheduling.read_calendar(**args), original, "A refused parent left a changed class.")

    def test_appointed_editor(self):
        """U8-DATES3-D07a. Scheduling somebody else grants no power over their dated run."""
        _, educator, offer = peer_offer(self)
        run = self.confirm(offer)
        previous = scheduling.read_calendar(scope=educator, delivery=run.delivery)
        cal = previous.calendar
        changed = replace(cal, classes=(replace(cal.classes[0], start_time=time(9)),))
        args = {"delivery": run.delivery, "previous": previous, "calendar": changed, "confirmed": True, "csrf_checked": True}
        with self.assertRaisesRegex(CourseRefused, "Only the appointed", msg="The scheduler overruled the teacher."):
            scheduling.replace_calendar(scope=self.scope, **args)
        with (
            patch.object(scheduling, "standing", return_value=models.OrganismMembership(pk=-1)),
            self.assertRaises(CourseRefused, msg="Another membership inherited the appointment."),
        ):
            scheduling.replace_calendar(scope=educator, **args)
        actual = scheduling.replace_calendar(scope=educator, **args)
        self.assertEqual(actual.calendar.classes[0].start_time, time(9), "The appointed teacher lost edit power.")
        with self.assertRaisesRegex(CourseRefused, "dates have changed", msg="A stale class time passed."):
            scheduling.replace_calendar(scope=educator, **args)
        self.assertEqual(models.DeliveryReading.objects.count(), 1, "An edit created a reading revision.")


class CivilWindowTests(SimpleTestCase):
    databases = frozenset({"default"})  # The form shares the service's PostgreSQL time-zone catalogue.

    def test_d06(self):
        """U8-DATES3-D06. Civil days can span 23 or 25 hours. Reject gaps and unresolved folds."""
        spring, autumn = date(2027, 3, 28), date(2027, 10, 31)
        region = "Europe/London"
        for day, hours in ((spring, 23), (autumn, 25)):
            row = dates.ClassTime(1, day, time(9), day, time(10))
            local = dates.window(dates.Calendar(day, day, day, (row,), region), (1,), region)
            self.assertEqual(local.ends_at - local.starts_at, timedelta(hours=hours), "Fixed 24-hour day.")
            with self.assertRaises(CourseRefused, msg="A gap or fold was guessed."):
                dates.civil(day, time(1, 30), region)
        early = dates.civil(autumn, time(1, 30), region, 3600)
        late = dates.civil(autumn, time(1, 30), region, 0)
        self.assertEqual(late - early, timedelta(hours=1), "Offset choice did not resolve both instants.")
        with self.assertRaises(CourseRefused, msg="A gap became a real class."):
            dates.civil(spring, time(1, 30), region, 0)
        with self.assertRaises(CourseRefused, msg="A missing zone silently became UTC."):
            dates.opening(autumn, "Invalid/Region")
        with self.assertRaises(CourseRefused, msg="A missing day became an instant."):
            dates.opening(None)
        with self.assertRaises(CourseRefused, msg="A day beyond the calendar was allowed."):
            dates.window(dates.Calendar(spring, spring, date.max, (row,)), (1,))

    def test_inclusive_days(self):
        """U8-DATES3-D07b. Allow advance and after-start openings through the entire final civil day."""
        start = date(2027, 5, 1)
        prior, last = start - timedelta(days=1), start + timedelta(days=1)
        row = dates.ClassTime(1, start, time(0), last, time(0))
        calendar = dates.Calendar(prior, start, last, (row,))
        for opening in (prior, start, last):
            span = dates.window(replace(calendar, opens_on=opening), (1,))
            cut = datetime.combine(opening, time.min, UTC)
            close = datetime.combine(last + timedelta(days=1), time.min, UTC)
            self.assertFalse(span.open_at(cut - timedelta(microseconds=1)), "Advertising opened admission.")
            self.assertTrue(span.open_at(cut), "Opening equality was excluded.")
            self.assertTrue(span.open_at(close - timedelta(microseconds=1)), "The last day closed early.")
            self.assertFalse(span.open_at(close), "Admission crossed exclusive midnight.")
        with self.assertRaises(CourseRefused, msg="Class-zone midnight escaped the UTC Course day."):
            dates.window(replace(calendar, zone="Europe/London"), (1,))
        for cap in (True, False, 0, -1, 1.5, "3", 2147483648):
            with self.subTest(cap=cap), self.assertRaises(CourseRefused, msg="An invalid cap passed."):
                scheduling._plan(scheduling.Schedule(uuid4(), "EDUCATOR_LED", "PINNED", uuid4(), calendar, cap))

    def test_native_fields(self):
        """U8-DATES3-D06a. Bound controls preserve explicit dates, item identity and a blank cap."""
        day = "2027-05-01"
        data = {"opens_on": day, "starts_on": day, "ends_on": day, "class_7_start_day": day, "class_7_end_day": day,
                    "class_7_start_time": "09:15", "class_7_end_time": "10:00", "seat_cap": ""}
        fields = {"sessions": ((7, "First Session"),), "zone": "Europe/London"}
        form = LedCalendarForm(data, **fields)
        self.assertTrue(form.is_valid(), str(form.errors))
        self.assertEqual(form.fields["starts_on"].widget.input_type, "date", "No native date field.")
        self.assertEqual(form.fields["class_7_end_time"].widget.input_type, "time", "No native time field.")
        self.assertIsNone(form.cleaned_data["seat_cap"], "Blank became a seat limit.")
        self.assertEqual(form.cleaned_data["calendar"].classes[0].start_time, time(9, 15),
                         "Local time changed before conversion.")
        for bad in ({"seat_cap": "1.5"}, {"ends_on": "2027-02-29"}, {"class_8_end_time": "11:00"}):
            self.assertFalse(LedCalendarForm(data | bad, **fields).is_valid(), "Bad input escaped the form.")
        edit = LedCalendarForm(data, editing=True, **fields)
        self.assertIn("cannot change the number of places", str(edit.non_field_errors()), "Wrong capacity refusal.")
        post = QueryDict("", mutable=True)
        for key, value in data.items():
            if key != "seat_cap":
                post[key] = value
        accepted = LedCalendarForm(post, editing=True, **fields)
        self.assertTrue(accepted.is_valid(), str(accepted.errors))
        self.assertNotIn("seat_cap", accepted.cleaned_data, "An edit returned a cap.")
        self.assertEqual(accepted.cleaned_data["calendar"], form.cleaned_data["calendar"], "Edit shifted times.")
        self.assertFalse(any(k.endswith("_offset") for k in accepted.fields), "An ordinary time asked twice.")
        for key in ("starts_on", "class_7_end_time"):
            duplicate = post.copy()
            duplicate.appendlist(key, post[key])
            bad = LedCalendarForm(duplicate, editing=True, **fields)
            self.assertIn("more than once", str(bad.non_field_errors()), "A duplicate looked like a new class.")
        for zone in ("Etc/UTC", "Etc/Zulu", "GMT", "Etc/GMT+0"):
            bad = LedCalendarForm(post, sessions=fields["sessions"], zone=zone)
            self.assertEqual(list(bad.non_field_errors()), ["That is UTC. Choose UTC."], "Alias disagreement.")
            self.assertNotIn("Beta", bad.fields["class_7_start_time"].help_text, "Alias offered a subscription.")

    def test_repeated_times(self):
        """U8-DATES3-D09. Resolve both ends of a repeated hour independently, with no silent default."""
        fields = {"sessions": ((7, "First Session"),), "zone": "Europe/London", "editing": True}
        day = "2027-10-31"
        data = {k: day for k in ("opens_on", "starts_on", "ends_on", "class_7_start_day", "class_7_end_day")}
        data.update(class_7_start_time="01:45", class_7_end_time="01:15")
        left, right = "class_7_start_offset", "class_7_end_offset"
        unresolved = LedCalendarForm(data, **fields)
        self.assertEqual(set(unresolved.errors), {left, right}, "Both ends must ask for a choice.")
        for key in (left, right):
            self.assertIn("first or second", str(unresolved.errors[key]), "No usable instruction.")
            self.assertEqual([v for v, _ in unresolved.fields[key].choices], ["3600", "0"], "Wrong time order.")
            self.assertNotIn("checked", str(unresolved[key]), "The form guessed an occurrence.")
        one = LedCalendarForm(data | {left: "3600"}, **fields)
        self.assertEqual(set(one.errors), {right}, "The first choice settled both ends.")
        both = data | {left: "3600", right: "0"}
        resolved = LedCalendarForm(both, **fields)
        self.assertTrue(resolved.is_valid(), str(resolved.errors))
        calendar = resolved.cleaned_data["calendar"]
        interval = dates.window(calendar, (7,)).intervals[0]
        self.assertEqual(interval, (7, datetime(2027, 10, 31, 0, 45, tzinfo=UTC),
                                    datetime(2027, 10, 31, 1, 15, tzinfo=UTC)), "The two choices were lost.")
        for change in ({left: "0"}, {right: "7200"}, {"class_7_start_time": "00:15"}):
            self.assertFalse(LedCalendarForm(both | change, **fields).is_valid(), "Bad or stale choice passed.")
        gap = {k: ("2027-03-28" if v == day else v) for k, v in data.items()}
        missing = LedCalendarForm(gap, **fields)
        self.assertFalse(missing.is_valid(), "The spring gap was filled in.")
        self.assertNotIn(left, missing.fields, "A missing time was presented as repeated.")
        # A half-hour change cannot be derived by subtracting an hour.
        half = {"opens_on": "2027-04-03", "starts_on": "2027-04-03", "ends_on": "2027-04-04",
                "class_7_start_day": "2027-04-04", "class_7_end_day": "2027-04-04",
                "class_7_start_time": "01:45", "class_7_end_time": "02:15"}
        island = LedCalendarForm(half, **(fields | {"zone": "Australia/Lord_Howe"}))
        self.assertEqual(set(island.errors), {left}, "Only the repeated start should ask.")
        self.assertEqual([v for v, _ in island.fields[left].choices], ["39600", "37800"],
                         "The controls assumed a one-hour change.")
        with (patch.object(dates, "check_zone", side_effect=DatabaseError("private detail")),
              self.assertLogs("core.education_forms", level="ERROR") as log):
            failed = LedCalendarForm(both, **fields)
        self.assertIn("could not check", str(failed.non_field_errors()), "Missing zone catalogue went unnoticed.")
        self.assertNotIn("private detail", " ".join(log.output), "The console exposed database details.")
