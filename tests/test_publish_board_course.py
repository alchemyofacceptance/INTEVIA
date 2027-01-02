"""Repository Course import, exact repeat, public opening and retained earlier release."""
from datetime import timedelta
from io import StringIO
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
import json

from django.core.management import call_command, CommandError
from django.test import Client, TransactionTestCase
from django.urls import reverse

from core import models
from core.management.commands.publish_board_course import CONFIRM
from src.intevia.services import board_course_source as source, public_courses, root_genesis, text_display
from src.intevia.services.education_circle_authority import CourseRefused
from tests import root_genesis_support, s015_0021_support as support
from tests.test_public_course_demo_progress import fixture_demo_witness
from tests.test_uc1_office_page import signed_in


def import_course(answer=CONFIRM):
    out = StringIO()
    with patch("builtins.input", return_value=answer):
        call_command("publish_board_course", stdout=out)
    return out.getvalue()


class BoardCourseImportTests(TransactionTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.files = Path(self.directory.name) / "course"
        copytree(source.DIRECTORY, self.files)
        mocked = patch.object(source, "DIRECTORY", self.files)
        mocked.start()
        self.addCleanup(mocked.stop)
        # This is only a presence fixture, never the accepted constitution.
        self.static = Path(self.directory.name) / "static"
        self.static.mkdir()
        self.constitution = self.static / "FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"
        self.constitution.write_bytes(b"%PDF-1.4\n% TEST ONLY, not the constitution\n")
        static = patch.object(text_display, "TEACHING_STATIC_ROOT", self.static)
        static.start()
        self.addCleanup(static.stop)

    def root(self):
        self.lo = root_genesis.execute(root_genesis_support.command())
        self.actor = self.lo.founder_identity

    def counts(self):
        return tuple(model.objects.count() for model in (
            models.Circle, models.Course, models.CourseVersion, models.SessionAct,
            models.CourseCollectionRevision, models.CourseRelease,
            models.PublicCourseLessonRule, models.PublicCourseOffer))

    def test_no_root(self):
        before = self.counts()
        with self.assertRaisesRegex(CommandError, "does not exist"):
            import_course()
        self.assertEqual(self.counts(), before)

    def test_source_validation_before_writing(self):
        self.root()
        before = self.counts()
        file = self.files / "09.md"
        original = file.read_text()
        file.unlink()
        with self.assertRaises(CommandError):
            import_course()
        file.write_text(original + "\n[Broken](/not-a-page/)\n")
        with self.assertRaisesRegex(CommandError, "available INTEVIA links"):
            import_course()
        file.write_text(original + "x" * source.MAX_LESSON_BYTES)
        with self.assertRaisesRegex(CommandError, "Shorten or correct"):
            import_course()
        file.write_text(original)
        config = self.files / "course.json"
        data = json.loads(config.read_text())
        data["lessons"][5]["step"] = "not_known"
        config.write_text(json.dumps(data))
        with self.assertRaisesRegex(CommandError, "eight named steps"):
            import_course()
        self.assertEqual(self.counts(), before)

    def test_static_link_must_exist_before_writing(self):
        self.root()
        before = self.counts()
        self.constitution.unlink()
        with self.assertRaisesRegex(CommandError, "available INTEVIA links"):
            import_course()
        self.assertEqual(self.counts(), before)
        self.assertIsNone(text_display._teaching_static("/static/core/../other.pdf"))
        self.assertIsNone(text_display._teaching_static("/static/core/other.exe"))
        outside = Path(self.directory.name) / "outside.pdf"
        outside.write_bytes(b"test only")
        self.constitution.symlink_to(outside)
        with self.assertRaisesRegex(CommandError, "available INTEVIA links"):
            import_course()
        self.assertEqual(self.counts(), before)

    def test_begin_again_and_reopen_with_retained_record(self):
        self.root()
        import_course()
        release = models.CourseRelease.objects.get()
        self.assertEqual(release.definition.detail.estimated_duration_days, 1)
        self.assertTrue(release.items.get(position=2).version.body.objective)
        offer = public_courses.open_offer(credential=self.actor.credential, reference=release.reference)
        learner = support.register_test_learner(username="board-again-"+uuid4().hex, display_name="Alex Learner")
        client = signed_in(learner)
        url = reverse("public_course_offer", args=[offer.pk])
        self.assertContains(Client().get(url), "9 lessons")
        self.assertNotContains(Client().get(url), "1 day")
        public_lesson = Client().get(reverse("public_course_lesson", args=[offer.pk, 2]))
        self.assertContains(public_lesson, 'href="/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"')
        self.assertNotContains(public_lesson, "Learning objective")
        earlier = public_courses.take(credential=learner.credential, offer=offer.pk)
        earlier_url = reverse("public_course_taking", args=[earlier.pk])
        self.assertContains(client.get(earlier_url), "You can begin this Course again")
        self.assertContains(client.get(earlier_url), "INTEVIA keeps the record of this time")
        day = support.database_now().date() - timedelta(days=2)
        with fixture_demo_witness(learner, day, ("started",)):
            public_courses.refresh_steps(credential=learner.credential, taking=earlier.pk)
            public_courses.mark_done(credential=learner.credential, taking=earlier.pk, position=9)
            client.post(earlier_url, {"action":"leave"})
            earlier.refresh_from_db()
            recorded = (earlier.begun_at, earlier.ended_at, list(earlier.progress.order_by("lesson__position").values_list(
                "lesson__position", "done_on", "method")))
            self.assertEqual(recorded[2], [(1,day,"DOING"), (9,support.database_now().date(),"OWN_MARK")])
            self.assertContains(client.get(earlier_url), "Take this Course")
            self.assertContains(client.get(url), "Take this Course")
            response = client.post(url, {"action":"take"})
            later = models.PublicCourseTaking.objects.exclude(pk=earlier.pk).get()
            later_url = reverse("public_course_taking", args=[later.pk])
            self.assertRedirects(response, later_url)
            self.assertEqual(list(later.progress.values_list("lesson__position","done_on","method")), [(1,day,"DOING")])
            self.assertNotContains(client.get(earlier_url), "Take this Course")
            self.assertEqual(public_courses.take(credential=learner.credential, offer=offer.pk).pk, later.pk)
            facts = public_courses.report(credential=self.actor.credential, reference=release.reference)
            self.assertEqual(facts["learners"],1)
            self.assertEqual(len(facts["records"]),1)
            self.assertEqual([mark["position"] for mark in facts["records"][0]["marks"]],[1])
            public_courses.close_offer(credential=self.actor.credential, offer=offer.pk)
            reopened = public_courses.open_offer(credential=self.actor.credential, reference=release.reference)
            reopened_url = reverse("public_course_offer", args=[reopened.pk])
            self.assertRedirects(client.get(reopened_url), later_url)
            self.assertEqual(public_courses.take(credential=learner.credential, offer=reopened.pk).pk,later.pk)
            self.assertEqual(models.PublicCourseTaking.objects.count(),2)
            self.assertRedirects(client.get(reverse("public_course_lesson",args=[reopened.pk,2])),
                                 reverse("public_course_taking_lesson",args=[later.pk,2]))
            own_lesson = client.get(reverse("public_course_taking_lesson",args=[later.pk,2]))
            self.assertContains(own_lesson, 'href="/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"')
            self.assertNotContains(own_lesson,"Learning objective")
            public_courses.leave(credential=learner.credential,taking=later.pk)
            third = public_courses.take(credential=learner.credential,offer=reopened.pk)
            self.assertNotEqual(third.pk,later.pk)
            earlier.refresh_from_db()
            self.assertEqual((earlier.begun_at, earlier.ended_at,list(earlier.progress.order_by("lesson__position").values_list(
                "lesson__position","done_on","method"))),recorded)
        self.assertEqual(public_courses.report(credential=self.actor.credential,reference=release.reference)["learners"],1)

    def test_the_course_stays_shut_where_no_constitution_can_be_read(self):
        self.root()
        import_course()
        release = models.CourseRelease.objects.get()
        url = reverse("public_course_manage", args=[release.reference])
        client = signed_in(self.actor)
        with self.settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=False):
            refused = client.post(url, {"action": "open"})
            self.assertContains(refused, "cannot read a constitution from its file on this site yet", status_code=409)
            self.assertFalse(models.PublicCourseOffer.objects.exists())
            self.assertContains(Client().get(reverse("education_home")), "There are no public Courses to show now.")
        self.assertRedirects(client.post(url, {"action": "open"}), url)
        self.assertEqual(models.PublicCourseOffer.objects.get().release, release)
        self.assertEqual(models.PublicCourseLessonRule.objects.count(), 8)

    def test_lesson_two_warns_if_import_closes_after_opening(self):
        self.root()
        import_course()
        release = models.CourseRelease.objects.get()
        offer = public_courses.open_offer(credential=self.actor.credential, reference=release.reference)
        person = support.register_test_learner(username="pause-" + uuid4().hex)
        taking = public_courses.take(credential=person.credential, offer=offer.pk)
        client = signed_in(person)
        lesson = reverse("public_course_taking_lesson", args=[taking.pk, 2])
        warning = "INTEVIA cannot read a constitution from a file just now."
        self.assertNotContains(client.get(lesson), warning)
        with self.settings(INTEVIA_CONSTITUTION_IMPORT_OPEN=False):
            self.assertContains(Client().get(reverse("public_course_lesson", args=[offer.pk, 2])), warning)
            self.assertContains(client.post(lesson, {"action": "check"}, follow=True), warning)
            self.assertNotContains(client.get(reverse("public_course_taking_lesson", args=[taking.pk, 1])), warning)
            self.assertFalse(taking.progress.exists())
        self.assertNotContains(client.get(lesson), warning)

    def test_confirmation(self):
        self.root()
        before = self.counts()
        with self.assertRaisesRegex(CommandError, "not confirmed"):
            import_course("NO")
        self.assertEqual(self.counts(), before)

    def test_release_repeat_change_and_old_taking(self):
        self.root()
        output = import_course()
        self.assertIn("Release 1 sealed", output)
        one = models.CourseRelease.objects.get()
        self.assertEqual(one.size, 9)
        self.assertEqual(one.actor, self.actor)
        self.assertFalse(models.PublicCourseOffer.objects.exists())
        self.assertEqual(public_courses.rules_for(one), dict(enumerate(public_courses.STEP_WORDS, 1)))
        for item, (_, lesson, _) in zip(one.items.order_by("position"), source.load(self.files)[1]):
            self.assertEqual(item.version.body.teaching_text, lesson.teaching_text)
            self.assertEqual(item.version.body.evidence_expected, "None")
        before = self.counts()
        self.assertIn("Nothing changed", import_course())
        self.assertEqual(self.counts(), before)
        offer = public_courses.open_offer(credential=self.actor.credential, reference=one.reference)
        learner = support.register_test_learner(username="board-"+uuid4().hex)
        taking = public_courses.take(credential=learner.credential, offer=offer.pk)
        old_text = public_courses.public_read(offer.pk)["sessions"][0]["text"]["teaching_text"]
        file = self.files / "01.md"
        original = file.read_text()
        self.assertIn("You can try both on your own.", original)
        file.write_text(original.replace("You can try both on your own.", "Try both on your own."))
        output = import_course()
        self.assertIn("Changed lessons: 1. Start your demo", output)
        self.assertIn("Release 2 sealed", output)
        two = models.CourseRelease.objects.get(number=2)
        self.assertEqual(two.predecessor, one)
        self.assertEqual(models.SessionAct.objects.filter(kind="SAVE").count(), 10)
        self.assertEqual(public_courses.rules_for(two), public_courses.rules_for(one))
        self.assertEqual(models.PublicCourseOffer.objects.count(), 1)
        public_courses.close_offer(credential=self.actor.credential, offer=offer.pk)
        public_courses.open_offer(credential=self.actor.credential, reference=two.reference)
        self.assertEqual(public_courses.owned(credential=learner.credential, taking=taking.pk).offer.release, one)
        public_courses.mark_done(credential=learner.credential, taking=taking.pk, position=9)
        self.assertEqual(taking.progress.get().lesson.release, one)
        # A test-only witness stands in for the not-yet-joined demonstration
        # source. The old taking must finish against *its* release, not the new one.
        with fixture_demo_witness(learner, support.database_now().date(), tuple(public_courses.STEP_WORDS)):
            public_courses.refresh_steps(credential=learner.credential, taking=taking.pk)
        taking.refresh_from_db()
        self.assertEqual(taking.end_kind, "FINISHED")
        self.assertEqual(taking.progress.count(), 9)
        self.assertEqual(set(taking.progress.values_list("lesson__release_id", flat=True)), {one.pk})
        self.assertEqual(public_courses.composition(one)["sessions"][0]["text"]["teaching_text"], old_text)
        self.assertIn("Try both on your own.", public_courses.composition(two)["sessions"][0]["text"]["teaching_text"])
        data = public_courses.composition(two, formatted=True)
        lesson = data["sessions"][0]["text"]
        self.assertNotIn("Name it", lesson["teaching_text"])
        self.assertIn("Name it", lesson["demo_act"])
        self.assertIn("Next:", lesson["lesson_ending"])
        self.assertIn("<strong>[DEMO]</strong>", lesson["demo_act"])

    def test_rule_failure_rolls_back_release_and_reuses_drafts(self):
        self.root()
        with patch.object(public_courses, "prepare_steps", side_effect=CourseRefused("Review steps.")):
            with self.assertRaisesRegex(CommandError, "Drafts may remain"):
                import_course()
        self.assertEqual(models.Course.objects.count(), 1)
        self.assertEqual(models.SessionAct.objects.filter(kind="SAVE").count(), 9)
        self.assertFalse(models.CourseRelease.objects.exists())
        self.assertFalse(models.PublicCourseOffer.objects.exists())
        self.assertIn("Release 1 sealed", import_course())
        self.assertEqual(models.SessionAct.objects.filter(kind="SAVE").count(), 9)
        self.assertEqual(models.PublicCourseLessonRule.objects.count(), 8)


class JoinedBoardCourseTests(TransactionTestCase):
    def test_actual_nine_lesson_source_and_joined_constitution_link(self):
        """Direction 866: the real joined source and accepted PDF, not the presence fixture."""
        from django.contrib.staticfiles import finders
        path = Path(finders.find("core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"))
        self.assertTrue(path.is_file())
        self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
        root = root_genesis.execute(root_genesis_support.command())
        import_course()
        release = models.CourseRelease.objects.get()
        self.assertEqual(release.size, 9)
        self.assertEqual(models.PublicCourseLessonRule.objects.count(), 8)
        offer = public_courses.open_offer(credential=root.founder_identity.credential, reference=release.reference)
        self.assertContains(Client().get(reverse("public_course_lesson", args=[offer.pk, 2])),
                            'href="/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"')
        learner = support.register_test_learner(username="joined-course-"+uuid4().hex, display_name="Joined Learner")
        client = signed_in(learner)
        earlier = public_courses.take(credential=learner.credential, offer=offer.pk)
        self.assertContains(client.get(reverse("public_course_taking_lesson", args=[earlier.pk, 2])),
                            'href="/static/core/FENNIMERE_MEADOW_TRUST_CONSTITUTION.pdf"')
        public_courses.mark_done(credential=learner.credential, taking=earlier.pk, position=9)
        client.post(reverse("public_course_taking", args=[earlier.pk]), {"action":"leave"})
        earlier.refresh_from_db()
        self.assertEqual(earlier.end_kind, "LEFT")
        later = public_courses.take(credential=learner.credential, offer=offer.pk)
        self.assertNotEqual(earlier.pk, later.pk)
        self.assertEqual(earlier.progress.count(), 1)
        self.assertEqual(later.progress.count(), 0)
