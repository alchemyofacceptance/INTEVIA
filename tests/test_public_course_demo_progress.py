"""Exact lesson steps, no client witness, privacy and narrow progress return."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from psycopg import sql

from core import models
from src.intevia.services import public_courses
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import seal_release
from src.intevia.services.education_sessions import record_session
from tests.test_public_courses import PublicFixture
from tests.test_uc1_office_page import signed_in
from tests import s015_0021_support as support


@contextmanager
def fixture_demo_witness(person, day, steps=("decision_carried",)):
    """A disposable test-only stand-in for the future authoritative function, with no demo contents."""
    with connection.cursor() as c:
        c.execute("SELECT pg_get_functiondef('public.pubcourse_demo_steps_pending_join(bigint)'::regprocedure)")
        original = c.fetchone()[0]
        c.execute(sql.SQL("""
            CREATE OR REPLACE FUNCTION public.pubcourse_demo_steps_pending_join(person_id bigint)
            RETURNS TABLE(step text, done_on date) LANGUAGE sql STABLE SET search_path=pg_catalog,public AS $$
               SELECT witnessed.step, {}::date FROM (VALUES {}) AS witnessed(step)
               WHERE person_id={}::bigint
            $$""").format(sql.Literal(day), sql.SQL(",").join(
                sql.SQL("({}::text)").format(sql.Literal(step)) for step in steps), sql.Literal(person.pk)))
    try:
        yield
    finally:
        with connection.cursor() as c:
            c.execute(original)


class DemoCourseFixture(PublicFixture):
    def new_release(self):
        earlier = self.release
        second = record_session(**self.command(session_uuid=uuid4(), source=replace(self.words,title="Carry a decision",
            teaching_text="First read this.\n\n## A decision in practice\n\nThen try it.", objective="None",
            sequence_context="", materials="A notebook", source_references="none", evidence_expected="None.")))
        receipt = seal_release(**self.seal(previous=earlier.reference, versions=(self.save.reference,second.reference)),
                               opens_on=support.database_now().date())
        public_courses.close_offer(credential=self.actor.credential, offer=self.offer.pk)
        return models.CourseRelease.objects.get(reference=receipt.reference)

    def setUp(self):
        super().setUp()
        self.release = self.new_release()
        self.offer = public_courses.open_offer(credential=self.actor.credential, reference=self.release.reference,
                                               steps={2:"decision_carried"})
        self.taking = self.take()


class DemoCourseTests(DemoCourseFixture, TransactionTestCase):
    def test_demo_invitation_and_real_started_witness(self):
        from core import demo_learning, demo_steps
        from tests import test_law_acts as law
        from django.urls import reverse
        # A new root-sealed version names the first lesson before opening.
        release = self.new_release()
        offer = public_courses.open_offer(credential=self.actor.credential, reference=release.reference,
                                          steps={1: "started", 2: "decision_carried"})
        service = law.formation.OrganismFormationService
        original = service.found_living_organism
        with patch.object(service, "found_living_organism",
                          lambda svc, cmd: original(svc, replace(cmd, demonstration=True))):
            org, founder = law.ordinary_birth(offering_choice="FREE", board_seats=4)
        before = demo_learning.course_for(founder)
        self.assertEqual((before.url, before.begun, before.total, before.done),
                         (reverse("public_course_offer", args=[offer.pk]), False, 2, 0))
        taking = public_courses.take(credential=founder.credential, offer=offer.pk)
        begun = demo_learning.course_for(founder)
        self.assertEqual((begun.begun, begun.done, begun.next_lesson), (True, 0, 1))
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.learner), {})
        public_courses.refresh_steps(credential=founder.credential, taking=taking.pk)
        mark = taking.progress.get(lesson__position=1)
        self.assertEqual((mark.method, mark.done_on), ("DOING", demo_steps.steps_for(founder)["started"]))
        after = demo_learning.course_for(founder)
        self.assertEqual((after.done, after.next_lesson, after.url),
                         (1, 2, reverse("public_course_taking_lesson", args=[taking.pk, 2])))
        with connection.cursor() as cursor:
            cursor.execute("UPDATE demo_room SET closed=intevia_clock_statement() WHERE org=%s", [org.pk])
        self.assertEqual(demo_steps.steps_for(founder)["started"], mark.done_on)
        self.assertEqual(demo_learning.course_for(founder), after)

    def test_invitation_reads_the_linked_taking_not_a_newer_unlinked_version(self):
        from core import demo_learning
        public_courses.mark_done(credential=self.learner.credential, taking=self.taking.pk, position=1)
        release = self.new_release()
        offer = public_courses.open_offer(credential=self.actor.credential, reference=release.reference)
        newer = public_courses.take(credential=self.learner.credential, offer=offer.pk)
        self.assertNotEqual(newer.pk, self.taking.pk)
        self.assertEqual(public_courses.progress_of(newer)["done"], 0)
        found = demo_learning.course_for(self.learner)
        self.assertEqual((found.done, found.next_lesson, found.url),
                         (1, 2, reverse("public_course_taking_lesson", args=[self.taking.pk, 2])))

    def test_no_manual_or_fabricated_doing(self):
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.learner),{})
        public_courses.refresh_steps(credential=self.learner.credential, taking=self.taking.pk)
        self.assertFalse(self.taking.progress.exists())
        with self.assertRaises(CourseRefused):
            public_courses.mark_done(credential=self.learner.credential, taking=self.taking.pk, position=2)
        item = self.release.items.get(position=2)
        at = support.database_now()
        for method in ("DOING","OWN_MARK"):
            with self.refused("pubprogress_guard"):
                models.PublicCourseProgress.objects.create(taking=self.taking, lesson=item,
                    recorded_at=at, done_on=at.date(),method=method)
        with self.refused("publesson_guard"):
            models.PublicCourseLessonRule.objects.filter(lesson=item).update(step="started")
        with self.refused("publesson_guard"):
            models.PublicCourseLessonRule.objects.create(lesson=self.release.items.get(position=1),
                step="started",named_by=self.actor,named_at=at)

    def test_narrow_progress_and_real_witness_date_stays_after_close(self):
        address = reverse("public_course_progress",args=[self.release.placement.course.course_id])
        mine = signed_in(self.learner)
        other_person = support.register_test_learner(username="other-"+uuid4().hex)
        other = signed_in(other_person)
        self.assertEqual(other.get(address).json(),{"begun":False,"total":2,"done":0,"next":None})
        self.assertEqual(mine.get(address).json(),{"begun":True,"total":2,"done":0,"next":1})
        public_courses.mark_done(credential=self.learner.credential,taking=self.taking.pk,position=1)
        proof_day = support.database_now().date()-timedelta(days=1)
        public_courses.close_offer(credential=self.actor.credential,offer=self.offer.pk)
        with fixture_demo_witness(other_person,proof_day):
            self.assertEqual(mine.post(address).json(),{"begun":True,"total":2,"done":1,"next":2})
        with fixture_demo_witness(self.learner,proof_day):
            self.assertEqual(mine.get(address).json(),{"begun":True,"total":2,"done":2,"next":None})
        # Adapter is now empty (stand-in for a closed demonstration); the exact dates persist.
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.learner),{})
        self.assertEqual(mine.get(address).json(),{"begun":True,"total":2,"done":2,"next":None})
        self.taking.refresh_from_db()
        self.assertEqual(self.taking.end_kind,"FINISHED")
        mark = self.taking.progress.get(lesson__position=2)
        self.assertEqual((mark.method,mark.done_on),("DOING",proof_day))
        facts = public_courses.report(credential=self.actor.credential,reference=self.release.reference)
        self.assertEqual(facts["learners"],1)
        record = facts["records"][0]
        self.assertEqual(record["worked"],record["finished"])
        self.assertEqual(record["marks"][1]["day"],proof_day)
        self.assertNotIn("organisation",record)
        self.assertNotIn(str(self.learner.identity_id),repr(facts))
        with self.assertRaises(CourseRefused):
            public_courses.report(credential=other_person.credential,reference=self.release.reference)

    def test_manager_report_and_real_removal(self):
        from core import removal, removal_press, support as helpdesk
        from tests.test_removal_press import read_it, PASSWORD
        mine = signed_in(self.learner)
        report_url = reverse("public_course_learners",args=[self.release.reference])
        manager = signed_in(self.actor)
        self.assertContains(manager.get(report_url),"Alex Learner")
        self.assertEqual(mine.get(report_url).status_code,404)
        self.assertEqual(removal.held_for_page(self.learner)["courses"],1)
        # Use the standard removal press and the test's explicit Privacy Coordinator stand-in.
        self.learner.credential.set_password(PASSWORD)
        self.learner.credential.save(update_fields=["password"])
        self.actor.credential.set_password(PASSWORD)
        self.actor.credential.save(update_fields=["password"])
        with patch.object(helpdesk,"is_privacy_coordinator",lambda i:i.pk==self.actor.pk), \
             patch.object(helpdesk,"tell_team",lambda *a,**k:None):
            request = helpdesk.ask_removal(self.learner,key=uuid4())
            removal.waive(self.learner,request,password=PASSWORD)
            removal.decide(self.actor,request,removal.GRANTED)
            read_it(request)
            removal_press.carry_out(self.actor,request,number=request.number,password=PASSWORD)
        facts = public_courses.report(credential=self.actor.credential,reference=self.release.reference)
        self.assertEqual(facts["records"][0]["name"],"Former learner (name removed)")
        self.assertNotIn("Alex Learner",repr(facts))
        self.taking.refresh_from_db()
        self.assertEqual(self.taking.end_kind,"LEFT")
        self.assertIsNotNone(self.taking.ended_at)

    def test_rule_form_and_step_page(self):
        learner = signed_in(self.learner)
        step = reverse("public_course_taking_lesson",args=[self.taking.pk,2])
        self.assertContains(learner.get(step),"Check my demonstration")
        self.assertNotContains(learner.get(step),"Mark lesson done")
        self.assertEqual(learner.post(step,{"action":"done"}).status_code,404)
        self.assertEqual(learner.post(step,{"action":"check"}).status_code,302)
        self.assertFalse(self.taking.progress.exists())
        root = signed_in(self.actor)
        manage = reverse("public_course_manage",args=[self.release.reference])
        self.assertContains(root.get(manage),"Carry a decision in your demonstration organisation")
        self.assertNotContains(root.get(manage),'name="step_2"')

    def test_actual_course_coordinator_may_report_not_open(self):
        from src.intevia.services.education_circle_authority import Scope
        from tests import test_education_reading_list as lists, test_education_curriculum as curriculum
        self.scope = Scope(self.actor.credential,self.actor.identity_id,self.actor.access_epoch,
                           self.lo.organism_id,self.owner.circle_uuid)
        peer = lists.ReadingListTests.colleague(self)
        self.assertFalse(public_courses.report_allowed(peer.credential,self.release.reference))
        curriculum.co_coordinator(self.scope,peer)
        self.assertTrue(public_courses.report_allowed(peer.credential,self.release.reference))
        self.assertEqual(public_courses.report(credential=peer.credential,reference=self.release.reference)["learners"],1)
        with self.assertRaises(CourseRefused):
            public_courses.close_offer(credential=peer.credential,offer=self.offer.pk)

    def test_other_organisation_not_notified_and_public_catalogue_when_membership_read_fails(self):
        from tests.test_law_acts import ordinary_birth
        from core import education_access
        home, person = ordinary_birth(offering_choice="FREE")
        member_count = models.OrganismMembership.objects.count()
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.core_homenotice")
            home_notice_count = cursor.fetchone()[0]
        public_courses.take(credential=person.credential,offer=self.offer.pk)
        self.assertEqual(models.OrganismMembership.objects.count(),member_count)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.core_homenotice")
            self.assertEqual(cursor.fetchone()[0], home_notice_count)
        self.assertFalse(models.OrganismMembership.objects.filter(living_organism=self.lo,identity=person).exists())
        self.assertTrue(models.OrganismMembership.objects.filter(living_organism=home,identity=person).exists())
        self.assertFalse(models.CourseEnrolment.objects.filter(learner=person).exists())
        client = signed_in(person)
        with patch.object(education_access,"memberships",return_value=([],True)):
            response = client.get(reverse("education_home"))
            self.assertContains(response,self.release.definition.course_name)
            self.assertContains(response,"Some organisations could not be read.")


    def test_lessons_read_like_a_page_and_keep_marking_distinct(self):
        from django.test import Client
        from unittest.mock import patch
        public = reverse("public_course_lesson", args=[self.offer.pk,2])
        own = reverse("public_course_taking_lesson", args=[self.taking.pk,2])
        client = signed_in(self.learner)
        # Only the named navigation seam is substituted; no real demo is created.
        with patch("core.public_course_pages._demo_url", return_value="/birth/demonstration/"):
            for response in (Client().get(public), client.get(own)):
                self.assertContains(response,"Lesson 2 of 2")
                self.assertContains(response,"A decision in practice")
                self.assertContains(response,"Materials")
                self.assertContains(response,"A notebook")
                self.assertContains(response,"Do this in your demo")
                self.assertContains(response,'href="/birth/demonstration/"')
                for text in ("Session text","Learning objective","Where this fits","Sources","What to submit"):
                    self.assertNotContains(response,">"+text+"<")
                body = response.content.decode()
                self.assertLess(body.index("First read this."),body.index(">Materials<"))
            self.assertContains(client.get(own),"Check my demonstration")
            self.assertNotContains(Client().get(public),"Check my demonstration")
        manual = reverse("public_course_taking_lesson", args=[self.taking.pk,1])
        self.assertRedirects(client.post(manual,{"action":"done"}),manual)
        self.assertContains(client.get(manual),"You marked it done on")
        self.assertContains(client.get(manual),"Go on to lesson 2")
        day = support.database_now().date()-timedelta(days=1)
        with fixture_demo_witness(self.learner,day):
            page = client.get(own)
            self.assertContains(page,"You carried a decision on")
            self.assertNotContains(page,"Check my demonstration")
            self.assertNotContains(page,"Mark lesson done")
        self.assertContains(client.get(own),"Back to your Course")

    def test_every_opening_refreshes_only_the_signed_in_learner(self):
        from django.test import Client
        day = support.database_now().date()-timedelta(days=1)
        for entrance in ("course", "lesson", "my_courses", "progress", "public_course", "public_lesson"):
            with self.subTest(entrance=entrance):
                person = support.register_test_learner(username="auto-"+uuid4().hex)
                row = public_courses.take(credential=person.credential,offer=self.offer.pk)
                public_courses.mark_done(credential=person.credential,taking=row.pk,position=1)
                urls = {
                    "course": reverse("public_course_taking",args=[row.pk]),
                    "lesson": reverse("public_course_taking_lesson",args=[row.pk,2]),
                    "my_courses": reverse("f0-you")+"?tab=education",
                    "progress": reverse("public_course_progress",args=[self.release.placement.course.course_id]),
                    "public_course": reverse("public_course_offer",args=[self.offer.pk]),
                    "public_lesson": reverse("public_course_lesson",args=[self.offer.pk,2]),
                }
                client = signed_in(person)
                with fixture_demo_witness(person,day):
                    if entrance == "public_lesson":
                        self.assertEqual(Client().get(urls[entrance]).status_code,200)
                        self.assertFalse(row.progress.filter(method="DOING").exists())
                    response = client.get(urls[entrance], follow=True)
                    self.assertEqual(response.status_code,200)
                    if entrance == "progress":
                        self.assertEqual(response.json(),{"begun":True,"total":2,"done":2,"next":None})
                    if entrance == "my_courses":
                        self.assertContains(response,"Finished")
                    row.refresh_from_db()
                    self.assertEqual(row.end_kind,"FINISHED")
                    self.assertEqual(row.progress.get(method="DOING").done_on,day)
                    # Refresh again is idempotent, not a new learner mark.
                    client.get(urls[entrance], follow=True)
                    self.assertEqual(row.progress.count(),2)
                    self.assertFalse(self.taking.progress.exists())

    def test_eight_named_steps_and_report_words(self):
        keys = ("started","constitution_imported","board_seated","rules_confirmed",
                "chair_elected","decision_carried","decision_lost","project_started")
        self.assertEqual(tuple(public_courses.STEP_WORDS),keys)
        versions = [self.save.reference]
        for key in keys[1:]:
            versions.append(record_session(**self.command(session_uuid=uuid4(),
                source=replace(self.words,title="Practice "+key.replace("_"," ")))).reference)
        receipt = seal_release(**self.seal(previous=self.release.reference, versions=tuple(versions)),
                               opens_on=support.database_now().date())
        release = models.CourseRelease.objects.get(reference=receipt.reference)
        manage = reverse("public_course_manage",args=[release.reference])
        root = signed_in(self.actor)
        public_courses.close_offer(credential=self.actor.credential,offer=self.offer.pk)
        page = root.get(manage)
        for key in keys:
            self.assertContains(page, 'value="'+key+'"')
        self.assertNotContains(page,'value="DEMONSTRATION_CREATED"')
        self.assertEqual(root.post(manage,{"action":"open",**{f"step_{n}":k for n,k in enumerate(keys,1)}}).status_code,302)
        offer = models.PublicCourseOffer.objects.get(release=release)
        row = public_courses.take(credential=self.learner.credential,offer=offer.pk)
        with fixture_demo_witness(self.learner,support.database_now().date(),keys):
            public_courses.refresh_steps(credential=self.learner.credential,taking=row.pk)
        row.refresh_from_db()
        self.assertEqual(row.end_kind,"FINISHED")
        self.assertEqual(row.progress.filter(method="DOING").count(),8)
        report = root.get(reverse("public_course_learners",args=[release.reference]))
        self.assertContains(report,"1 person has taken it")
        from django.utils.html import escape
        for key in keys:
            self.assertContains(report,escape(public_courses.STEP_WORDS[key][2]))

    def test_report_is_newest_first_and_paged(self):
        names = []
        for index in range(11):
            name = "Practice Learner "+str(index).zfill(2)
            names.append(name)
            person = support.register_test_learner(username="paging-"+uuid4().hex,display_name=name)
            public_courses.take(credential=person.credential,offer=self.offer.pk)
        manager = signed_in(self.actor)
        report = reverse("public_course_learners",args=[self.release.reference])
        first = manager.get(report)
        self.assertContains(first,"12 people have taken it")
        self.assertContains(first,"Page 1 of 2")
        cards = first.context["report"]["records"]
        self.assertEqual([card["name"] for card in cards],list(reversed(names[1:])))
        second = manager.get(report,{"people_page":"2","people_size":"10"})
        self.assertContains(second,"Page 2 of 2")
        self.assertEqual([card["name"] for card in second.context["report"]["records"]],[names[0],"Alex Learner"])
