"""Public invitation makes no membership or authority, witnessed against PostgreSQL."""
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import (education_release_reads, public_courses, member_navigation,
                                  organisation_people, discussion, root_genesis)
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services.education_releases import seal_release, revise_collection
from src.intevia.services.education_sessions import SessionSource, record_session
from src.intevia.services.education_usage import organisation_usage
from tests import root_genesis_support, s015_0021_support as support
from tests import test_education_curriculum as curriculum
from tests import test_education_releases as releases
from tests import test_education_sessions as sessions


class PublicFixture:
    common = releases.ReleaseTests.common
    command = sessions.SessionTests.command
    seal = releases.ReleaseTests.seal
    refused = sessions.SessionTests.refused

    def make_course(self, lo, actor, owner, *, self_led=True):
        cmd = curriculum.definition(actor)
        with transaction.atomic():
            anchor = models.Curriculum.objects.create(organisation=lo, free_slot=not lo.platform_root)
            start = curriculum.revision(anchor, owner, actor, 1, request_reference=cmd.request_reference)
            version = models.CourseVersion.objects.get(pk=curriculum.writer().create(cmd).course_version_pk)
            place = models.CoursePlacement.objects.create(course=version.course, introduced_in=start)
            curriculum.entry(start, place)
            models.CourseVersionDetail.objects.create(
                version=version, placement=place, delivery_mode="SELF_DELIVERED" if self_led else "EDUCATOR_LED",
                estimated_duration_days=9 if self_led else None, educator=None if self_led else actor,
                audience="", payload_fingerprint="b"*64)
        self.placement, self.definition = place, version
        self.identity = uuid4()
        self.words = SessionSource("Make a decision", "Learn", "Words", "First", "Notes", "Sources", "none")
        self.save = sessions.stored(record_session(**self.command()))
        self.empty = revise_collection(**self.common(), readings=())
        receipt = seal_release(**self.seal(), **({"opens_on": support.database_now().date()} if self_led else {}))
        return models.CourseRelease.objects.get(reference=receipt.reference)

    def setUp(self):
        self.lo = root_genesis.execute(root_genesis_support.command())
        self.actor = self.lo.founder_identity
        self.owner = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, self.owner)
        self.release = self.make_course(self.lo, self.actor, self.owner)
        self.learner = support.register_test_learner(username="public-course-"+uuid4().hex, display_name="Alex Learner")
        self.offer = public_courses.open_offer(credential=self.actor.credential, reference=self.release.reference)

    def take(self):
        return public_courses.take(credential=self.learner.credential, offer=self.offer.pk)


class PublicCourseTests(PublicFixture, TransactionTestCase):
    def test_no_membership(self):
        """The account without an organisation begins the exact release without membership."""
        self.assertFalse(models.OrganismMembership.objects.filter(identity=self.learner).exists())
        before = organisation_usage(self.lo)
        row = self.take()
        self.assertEqual(row.offer.release_id, self.release.pk)
        self.assertEqual(self.take().pk, row.pk)
        self.assertFalse(models.OrganismMembership.objects.filter(identity=self.learner).exists())
        self.assertFalse(models.CourseEnrolment.objects.filter(learner=self.learner).exists())
        self.assertEqual(organisation_usage(self.lo), before)

    def test_no_guest(self):
        self.take()
        self.assertFalse(models.EventGuest.objects.filter(holder=self.learner).exists())

    def test_no_contact(self):
        # No membership/application or direct information-contact record is made.
        self.take()
        self.assertFalse(models.Application.objects.filter(applicant=self.learner, living_organism=self.lo).exists())
        self.assertFalse(models.InformationRequest.objects.filter(asked=self.learner, living_organism=self.lo).exists())
        with self.assertRaises((member_navigation.NavigationUnavailable, organisation_people.PeopleUnavailable)):
            organisation_people.people(credential=self.learner.credential, organism_uuid=self.lo.organism_id)

    def test_no_circle(self):
        self.take()
        self.assertFalse(models.CircleParticipation.objects.filter(membership__identity=self.learner).exists())
        with self.assertRaises(member_navigation.NavigationUnavailable):
            member_navigation.member_navigation(credential=self.learner.credential,
                organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid)

    def test_no_discussion(self):
        self.take()
        with self.assertRaises(discussion.DiscussionUnavailable):
            discussion.board_categories(credential=self.learner.credential,
                                        organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid)

    def test_no_member_name(self):
        self.take()
        with self.assertRaises((member_navigation.NavigationUnavailable, organisation_people.PeopleUnavailable)):
            organisation_people.people(credential=self.learner.credential, organism_uuid=self.lo.organism_id)
        public = public_courses.public_read(self.offer.pk)
        self.assertIsNotNone(public)
        self.assertNotIn(str(self.actor.identity_id), repr(public))
        self.assertNotIn(self.actor.canonical_username, repr(public))

    def test_no_other_course(self):
        other_owner = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other_owner)
        other = self.make_course(self.lo, self.actor, other_owner, self_led=False)
        self.take()
        self.assertIsNone(education_release_reads.read_release(credential=self.learner.credential,
            course=other.placement.course.course_id, release=other.reference))

    def test_database_founder_only(self):
        with self.refused("pubcourse_guard"):
            models.PublicCourseOffer.objects.create(release=self.release, placement=self.release.placement,
                opened_by=self.learner, opened_at=support.database_now())
        with self.refused("pubcourse_guard"):
            models.PublicCourseOffer.objects.filter(pk=self.offer.pk).update(
                closed_by=self.learner, closed_at=support.database_now())

    def test_closed_retains_taking(self):
        taking = self.take()
        public_courses.close_offer(credential=self.actor.credential, offer=self.offer.pk)
        self.assertIsNone(public_courses.public_read(self.offer.pk))
        self.assertEqual(public_courses.owned(credential=self.learner.credential, taking=taking.pk).pk, taking.pk)
        other = support.register_test_learner(username="another-"+uuid4().hex)
        with self.assertRaises(CourseRefused):
            public_courses.take(credential=other.credential, offer=self.offer.pk)

    def test_database_other_organisation(self):
        from tests import test_law_acts
        home, actor = test_law_acts.ordinary_birth(offering_choice="FREE")
        self.actor = actor
        owner = curriculum.circle(home, actor)
        curriculum.grant(home, actor, owner)
        row = self.make_course(home, actor, owner)
        with self.refused("pubcourse_guard"):
            models.PublicCourseOffer.objects.create(release=row, placement=row.placement,
                opened_by=actor, opened_at=support.database_now())

    def test_database_educator_led(self):
        other_owner = curriculum.circle(self.lo, self.actor)
        curriculum.grant(self.lo, self.actor, other_owner)
        row = self.make_course(self.lo, self.actor, other_owner, self_led=False)
        with self.refused("pubcourse_guard"):
            models.PublicCourseOffer.objects.create(release=row, placement=row.placement,
                opened_by=self.actor, opened_at=support.database_now())

    def test_private_reading_refused(self):
        from src.intevia.services.education_releases import Reading
        from tests import test_library_document_publication as publishing
        from src.intevia.services import root_publication
        root_publication.declare(credential=self.actor.credential, organism_uuid=self.lo.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        args = publishing._args(self.lo, self.actor)
        document = publishing._add(args)
        publishing._confirm(args, document, uuid4())
        collection = revise_collection(**self.common(self.empty.reference), readings=(Reading(document.document_key, "REQUIRED"),))
        # A different release of the same course; its required reading is not signed off.
        new = seal_release(**self.seal(collection=collection.reference, previous=self.release.reference),
                           opens_on=support.database_now().date())
        public_courses.close_offer(credential=self.actor.credential, offer=self.offer.pk)
        with self.assertRaisesRegex(CourseRefused, str(document.document_key)):
            public_courses.open_offer(credential=self.actor.credential, reference=new.reference)
        row = models.CourseRelease.objects.get(reference=new.reference)
        with self.refused("pubcourse_guard"):
            models.PublicCourseOffer.objects.create(release=row, placement=row.placement,
                opened_by=self.actor, opened_at=support.database_now())
        from types import SimpleNamespace
        from src.intevia.services import library_public
        library_public.root_signoff(SimpleNamespace(user=self.actor.credential), self.lo.organism_id,
                                    document.document_key, document.version_number, document.digest, ["yes"] * 3)
        admitted = public_courses.open_offer(credential=self.actor.credential, reference=new.reference)
        self.assertIsNotNone(public_courses.public_read(admitted.pk))
