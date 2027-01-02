"""Bring the repository's Board Course into INTEVIA, without opening it."""
from dataclasses import asdict, replace
from datetime import date
from uuid import uuid4, uuid5

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, IntegrityError

from core import models
from src.intevia.services import (
    board_course_source as source, education_authority as authority,
    education_curriculum_commands as curriculum, education_session_commands as sessions,
    library_public, public_courses,
)
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import CourseRefused, Scope, head, require


REASON = "Bring the repository's Board Course into INTEVIA."
CONFIRM = "RELEASE BOARD COURSE"


def _definition_matches(version, definition):
    detail = version.detail
    return (version.course_name, version.course_description, version.course_learning_objectives,
            detail.audience, detail.educator_id, detail.delivery_mode, detail.estimated_duration_days) == (
        definition.title, definition.description, definition.objectives, definition.audience,
        None, definition.delivery_mode, definition.estimated_duration_days)


def _lesson_matches(version, lesson):
    return version and hasattr(version, "body") and all(
        getattr(version.body, key) == value for key, value in asdict(lesson).items())


class Command(BaseCommand):
    help = ("Seal the repository's nine Board lessons in INTEVIA's own organisation. "
            "The Founder Steward confirms the exact source; the release is not opened.")

    def handle(self, *args, **options):
        root = models.RootGenesis.objects.select_related("founder__credential").first()
        if root is None or not models.LivingOrganism.objects.filter(
                organism_id=root.organism_uuid, platform_root=True).exists():
            raise CommandError("INTEVIA's own organisation does not exist on this site. Nothing was written.")
        credential = getattr(root.founder, "credential", None)
        if credential is None or not credential.is_active:
            raise CommandError("INTEVIA's Founder Steward cannot sign in. Nothing was written.")
        self.drafts_committed = False
        try:
            definition, lessons, pins = source.load(source.DIRECTORY)
            result = self.seal_release(root, credential, definition, lessons, pins)
        except (OSError, UnicodeError, ValueError, TypeError, CourseRefused, IntegrityError) as exc:
            # Do not print database exception detail or parameters.
            message = str(exc) if isinstance(exc, CourseRefused) else "Check the Course source or its recorded authority."
            state = ("Drafts may remain; run again to finish the release."
                     if self.drafts_committed else "Nothing was written.")
            raise CommandError(f"The Board Course command stopped. {message} {state}") from None
        if result:
            self.stdout.write(self.style.SUCCESS(
                f"Release {result.number} sealed: {result.reference}. Not opened to everyone. "
                "The Founder Steward can open it from the release page."))

    def seal_release(self, root, credential, definition, lessons, pins):
        # The quota service deliberately accepts only committed curriculum facts.
        # Complete each phase through the same command services used by the pages.
        plan = self.drafts(root, credential, definition, lessons, pins)
        if plan is None:
            return None
        args, steps, existing = plan
        self.drafts_committed = args is not None
        with transaction.atomic():
            if args is not None:
                prepared = sessions.prepare_release(**args)
                require(not prepared.places or not prepared.places.refusal, "Check the Course places before release.")
                receipt = sessions.confirm_release(**args, confirmation=prepared.confirmation, confirmed=True, csrf_checked=True)
                existing = receipt.reference
            public_courses.prepare_steps(credential=credential, reference=existing, steps=steps)
            return models.CourseRelease.objects.get(reference=existing)

    @transaction.atomic
    def drafts(self, root, credential, definition, lessons, pins):
        actor = public_courses._actor(credential)
        lo = public_courses._root_lock()
        at = database_now()
        require(lo.organism_id == root.organism_uuid and actor.pk == root.founder_id
                and library_public.founder(actor, lo, at), "Only the current Founder Steward may confirm this release.")
        require(definition.estimated_duration_days < (date.max - at.date()).days, "Choose a duration that fits the calendar.")
        source.check_links(lo, definition, lessons)
        course = source.course_key(lo.organism_id)
        circle_key = uuid5(lo.organism_id, "using-intevia-as-a-board/circle")
        keys = [uuid5(course, file) for file, _, _ in lessons]
        steps = {i: step for i, (_, _, step) in enumerate(lessons, 1) if step is not None}
        place = models.CoursePlacement.objects.filter(course__course_id=course).first()
        if place:
            anchor = place.introduced_in.curriculum
            require(anchor.organisation_id == lo.pk and not models.CourseRemoval.objects.filter(placement=place).exists(),
                    "The recorded Course is not available in INTEVIA.")
            circle_key = head(anchor).owner.circle_uuid
        scope = Scope(credential, actor.identity_id, actor.access_epoch, lo.organism_id, circle_key)
        current = models.CourseRelease.objects.filter(placement=place).order_by("-number").first() if place else None
        old_items = list(current.items.select_related("session", "version__body").order_by("position")) if current else []
        old_rules = public_courses.rules_for(current) if current else {}
        previous = {item.session.session_uuid: (item, i) for i, item in enumerate(old_items, 1)}
        changed = []
        text_changed = []
        for i, (key, (_, lesson, step)) in enumerate(zip(keys, lessons), 1):
            earlier = previous.get(key)
            different = not earlier or earlier[1] != i or not _lesson_matches(earlier[0].version, lesson)
            if different:
                text_changed.append(f"{i}. {lesson.title}")
            if different or old_rules.get(earlier[1]) != step:
                changed.append(f"{i}. {lesson.title}")
        definition_changed = not current or not _definition_matches(current.definition, definition)
        if current and not changed and not definition_changed and len(old_items) == len(lessons):
            self.stdout.write(f"Release {current.number} already matches all nine lessons and Course details. Nothing changed.")
            return None

        unfinished = (current and not text_changed and not definition_changed and len(old_items) == len(lessons)
                      and not old_rules and not models.PublicCourseOffer.objects.filter(release=current).exists())
        # Preflight the owning Circle. A fresh root is able to form and authorise
        # the dedicated Circle through the ordinary Education decision service.
        # On a governed site without that authority the command refuses, rather
        # than creating an unauthorised Circle or granting itself permission.
        proposal = preview = None
        if not place:
            circle = models.Circle.objects.filter(parent_organism=lo, circle_uuid=circle_key).first()
            if circle is None:
                proposal = authority.Proposal(actor.identity_id, "Teach people how to use INTEVIA as a Board", forming=True)
                preview = authority.prepare_decision(scope, proposal)
                require(not preview.refusal, preview.refusal)
            else:
                from src.intevia.services.education_circle_authority import qualify
                qualify("default", lo, actor, circle)
        else:
            from src.intevia.services.education_circle_authority import qualify
            qualify("default", lo, actor, head(place.introduced_in.curriculum).owner)

        self.stdout.write(f"{definition.title} — {definition.estimated_duration_days} days")
        self.stdout.write(definition.description)
        for i, (file, lesson, step) in enumerate(lessons, 1):
            self.stdout.write(f"{i}. {lesson.title} | {step or 'Learner marks it done'} | SHA-256 {pins[file]}")
        self.stdout.write(f"Course list SHA-256 {pins['course.json']}")
        self.stdout.write("Changed lessons: " + ("; ".join(changed) or "none"))
        self.stdout.write("Course details: " + ("changed" if definition_changed else "unchanged"))
        if proposal:
            self.stdout.write("The Founder Steward will also authorise the new Circle for these Courses.")
        try:
            answer = input(f"Founder Steward: type {CONFIRM} to confirm this exact source and release: ")
        except EOFError:
            answer = ""
        require(answer == CONFIRM, "The exact release was not confirmed.")

        if unfinished:
            return None, steps, current.reference
        if proposal:
            authority.decide(scope, proposal, preview=preview, request=uuid4())
        if not place:
            receipt = curriculum.save_course(scope=scope, request=uuid4(), course=course,
                                             source=definition, reason=REASON)
            place = models.CoursePlacement.objects.get(course__course_id=course)
            definition_ref = receipt.version
        else:
            tip, _ = curriculum.editing_state(scope=scope, course=course)
            latest = models.CourseVersion.objects.filter(course=place.course, lineage_reference=tip).first()
            # If editing_state's token represents a disposal, let the service
            # append from that exact token instead of guessing a visible draft.
            if latest and _definition_matches(latest, definition):
                definition_ref = latest.lineage_reference
            else:
                receipt = curriculum.append_definition(scope=scope, course=course, request=uuid4(),
                                                       source=definition, expected=tip, reason=REASON)
                definition_ref = receipt.version
        collection = models.CourseCollectionRevision.objects.filter(placement=place).order_by("-number").first()
        heads = sessions.Heads(course, current.reference if current else None, collection.reference if collection else None)
        if collection is None or collection.size:
            receipt = sessions.save_reading_list(scope=scope, heads=heads, readings=(), request=uuid4(), reason=REASON)
            heads = replace(heads, collection=receipt.reference)
        selected = []
        for key, (_, lesson, _) in zip(keys, lessons):
            acts = models.SessionAct.objects.filter(session__placement=place, session__session_uuid=key)
            save = acts.filter(kind="SAVE").order_by("-version_number").first()
            tip = acts.order_by("-sequence").first()
            if not _lesson_matches(save, lesson):
                # A prior author stays credited; source authorship may not be
                # silently reassigned to the Founder on an edited lesson.
                authors = {actor.identity_id}
                if save:
                    authors.update(save.credits.filter(survives=True).values_list("person__identity_id", flat=True))
                receipt = sessions.save_session(scope=scope, heads=heads, session=key,
                    previous=tip.reference if tip else None, target=save.reference if save else None,
                    request=uuid4(), reason=REASON, source=lesson, authors=sorted(authors))
                selected.append(sessions.Selection(receipt.reference, receipt.reference))
            else:
                selected.append(sessions.Selection(save.reference, tip.reference))
        args = dict(scope=scope, heads=heads, definition=definition_ref, versions=selected, request=uuid4(),
                    reason=REASON, opens_on=at.date())
        return args, steps, None
