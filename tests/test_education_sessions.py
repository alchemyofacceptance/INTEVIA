"""Witness Session history, contribution evidence and the draft erasure boundary."""

from contextlib import contextmanager
from dataclasses import asdict, replace
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services.education_sessions import SessionConflict, SessionSource, record_session
from tests import s015_0021_support as support
from tests import test_education_curriculum as curriculum
from tests import test_law_acts as fixtures


def learner():
    return support.register_test_learner(username="session-" + uuid4().hex)


def stored(receipt):
    return models.SessionAct.objects.get(reference=receipt.reference)


class SessionTests(TransactionTestCase):
    def setUp(self):
        lo, actor = fixtures.ordinary_birth(offering_choice="FREE")
        self.actor = actor
        self.owner = curriculum.circle(lo, actor)
        self.teaching = curriculum.grant(lo, actor, self.owner)
        self.placement, _ = curriculum.placed_course(lo, actor, self.owner)
        self.identity = uuid4()
        self.words = SessionSource("Café", "Trace a decision", "**Why?**\n📚", "First", "Paper", "Guide", "none")

    def command(self, *, kind="SAVE", previous=None, target=None, **values):
        common = dict(placement_id=self.placement.pk, session_uuid=self.identity, kind=kind,
                      previous=previous, target=target, actor_id=self.actor.pk, enterer_id=self.actor.pk,
                      authority="fixture decision", reason="Record source", request=uuid4(), clock=support.database_now)
        if kind == "SAVE":
            common.update(source=self.words, authors=(self.actor.pk,))
        return common | values

    @contextmanager
    def refused(self, constraint):
        with self.assertRaises(IntegrityError, msg=f"The database admitted a breach of {constraint}.") as failure:
            with transaction.atomic():
                yield
        self.assertEqual(failure.exception.__cause__.diag.constraint_name, constraint,
                         f"An unrelated error masked {constraint}.")

    def remove(self):
        start = self.placement.introduced_in
        with transaction.atomic():
            revision = curriculum.revision(start.curriculum, self.owner, self.actor, 0, start)
            models.CourseRemoval.objects.create(placement=self.placement, revision=revision)

    def test_atomic_version(self):
        """U7-SES-01. Commit a complete version once and refuse partial, stale or altered saves."""
        with self.refused("ses_empty"):
            models.CourseSession.objects.create(placement=self.placement, session_uuid=self.identity)
        with self.refused("ses_source"):
            record_session(**self.command(source=replace(self.words, evidence_expected=" ")))
        first = self.command()
        receipt = record_session(**first)
        row = stored(receipt)
        self.assertEqual(row.source_bytes, sum(len(v.encode("utf-8")) for v in asdict(self.words).values()),
                         "Source accounting lost UTF-8 bytes.")
        self.assertEqual((row.grammar, row.body.evidence_expected), ("simple Markdown 1", "none"),
                         "Grammar or the explicit no-submission answer changed.")
        for key, value in asdict(self.words).items():
            self.assertEqual(getattr(row.body, key), value, "Stored Session source changed.")
        with self.assertRaises(SessionConflict, msg="A changed request replayed."):
            record_session(**(first | {"source": replace(self.words, title="Other")}))
        with self.assertRaises(SessionConflict, msg="A stale head advanced the Session."):
            record_session(**self.command())
        fields = dict(session=row.session, previous=row, kind="SAVE", sequence=2, target=row,
                      version_number=2, actor=self.actor, enterer=self.actor, request=uuid4(),
                      occurred_at=support.database_now(), fingerprint="f" * 64, authority="fixture",
                      reason="Revision", source_bytes=row.source_bytes, credit_count=1, grammar=row.grammar)
        with self.refused("ses_version"):
            models.SessionAct.objects.create(**(fields | {"version_number": 3}))
        with self.refused("ses_head"):
            models.SessionAct.objects.create(**(fields | {"previous": None}))
        with self.refused("ses_incomplete"):
            models.SessionAct.objects.create(**fields)
        with self.refused("ses_authors"):
            partial = models.SessionAct.objects.create(**fields)
            models.SessionBody.objects.create(version=partial, **asdict(self.words))
        with self.refused("ses_source"):
            wrong = models.SessionAct.objects.create(**(fields | {"source_bytes": row.source_bytes - 1}))
            models.SessionBody.objects.create(version=wrong, **asdict(self.words))
        with self.refused("ses_credit"):
            models.SessionCredit.objects.create(version=row, person=self.actor, survives=True)
        with self.assertRaises(IntegrityError, msg="Committed teaching text was rewritten.") as blocked:
            with transaction.atomic():
                models.SessionBody.objects.filter(version=row).update(title="Changed")
        self.assertIn("s015_refuse_row_mutation", blocked.exception.__cause__.diag.context or "",
                      "A different error masked the Session history guard.")
        second = record_session(**self.command(previous=row.reference, target=row.reference))
        self.assertEqual(stored(second).target_id, row.pk, "The second version lost its predecessor.")
        self.assertEqual(record_session(**first), receipt, "A retry after a later save lost its receipt.")
        self.assertEqual(row.session.acts.count(), 2, "A failed save or retry added a row.")

    def test_credit_continuity(self):
        """U7-SES-02. Carry each prior author forward unless the saver records why their work no longer survives."""
        author, editor = learner(), learner()
        version = record_session(**self.command(authors=(author.pk, editor.pk), composer_id=editor.pk,
                                                enterer_id=author.pk))
        original = stored(version)
        self.assertEqual((original.actor_id, original.composer_id, original.enterer_id),
                         (self.actor.pk, editor.pk, author.pk), "The authority and input roles were conflated.")
        with self.refused("ses_continuity"):
            record_session(**self.command(previous=version.reference, target=version.reference,
                                          authors=(author.pk, editor.pk),
                                          none_survives=((self.actor.pk, "Not a contributor"),)))
        step = dict(previous=version.reference, target=version.reference)
        with self.refused("ses_continuity"):
            record_session(**self.command(**step, authors=(editor.pk,)))
        with self.refused("ses_credit"):
            record_session(**self.command(**step, authors=(editor.pk,), none_survives=((author.pk, " "),)))
        reason = "The new example replaces the entire contribution."
        revision = record_session(**self.command(**step, authors=(editor.pk,),
                                                 none_survives=((author.pk, reason),)))
        revised = stored(revision)
        self.assertEqual(set(original.credits.values_list("person_id", "survives")),
                         {(author.pk, True), (editor.pk, True)}, "The original credits changed.")
        self.assertEqual(set(revised.credits.values_list("person_id", "survives", "evidence")),
                         {(author.pk, False, reason), (editor.pk, True, "")},
                         "The saver’s reason or the continuing credit was lost.")
        later = record_session(**self.command(previous=revision.reference, target=revision.reference,
                                              authors=(editor.pk,)))
        self.assertEqual(stored(later).credits.get().person_id, editor.pk,
                         "A past contributor was carried beyond a reasoned omission.")

    def test_draft_erasure(self):
        """U7-SES-03. Erase only unprotected words, preserve numbering and refuse both conflicting decisions."""
        first = self.command()
        draft = record_session(**first)
        decision = self.command(kind="ERASE", previous=draft.reference, target=draft.reference)
        with self.refused("ses_body_fixed"):
            models.SessionBody.objects.filter(version=stored(draft)).delete()
        erased = record_session(**decision)
        self.assertEqual(record_session(**decision), erased, "Retry duplicated the erasure.")
        self.assertEqual(record_session(**first), draft, "Retry lost the original save receipt.")
        version = stored(draft)
        self.assertFalse(models.SessionBody.objects.filter(version=version).exists(), "Erased text survived replay.")
        self.assertEqual(version.credits.get().person_id, self.actor.pk, "Erasure destroyed credit.")
        with self.refused("ses_live"):
            models.SessionBody.objects.create(version=version, **asdict(self.words))
        with self.refused("ses_final"):
            record_session(**self.command(kind="RETAIN", previous=erased.reference, target=draft.reference))
        next_save = record_session(**self.command(previous=erased.reference, target=draft.reference))
        self.assertEqual(next_save.version_number, 2, "The erased number was reused.")
        protected = record_session(**self.command(kind="RETAIN", previous=next_save.reference,
                                                  target=next_save.reference))
        with self.refused("ses_final"):
            record_session(**self.command(kind="ERASE", previous=protected.reference, target=next_save.reference))
        with self.refused("ses_retained_course"):
            self.remove()
        self.assertEqual(stored(next_save).body.title, self.words.title, "Course removal erased a retained Session.")
        self.assertEqual(models.SessionBody.objects.filter(version__session=version.session).count(), 1,
                         "Usage must count just the surviving source.")

    def test_course_removal(self):
        """U7-SES-04. Whole draft removal erases every Session body and bars resurrection."""
        first = record_session(**self.command())
        record_session(**self.command(previous=first.reference, target=first.reference))
        record_session(**self.command(session_uuid=uuid4()))
        draft = stored(first)
        latest = models.SessionAct.objects.filter(session=draft.session).order_by("-sequence").first()
        with self.refused("ses_removed"):
            late = models.SessionAct.objects.create(
                session=draft.session, sequence=latest.sequence + 1, previous=latest, kind="SAVE",
                target=latest, version_number=3, request=uuid4(), fingerprint="e" * 64,
                actor=self.actor, enterer=self.actor, authority="fixture", reason="Save beside removal",
                occurred_at=support.database_now(), grammar=draft.grammar, credit_count=1,
                source_bytes=draft.source_bytes,
            )
            self.remove()
            models.SessionBody.objects.create(version=late, **asdict(self.words))
        self.remove()
        history = models.SessionAct.objects.filter(session__placement=self.placement)
        self.assertEqual(history.filter(kind="ERASE").count(), 3, "Missing erasure receipt.")
        self.assertFalse(models.SessionBody.objects.filter(version__in=history).exists(),
                         "A removed Course still holds teaching text.")
        with self.assertRaises(SessionConflict, msg="A new Session revived a removed Course."):
            record_session(**self.command(session_uuid=uuid4()))

        version = stored(first)
        tip = history.filter(session=version.session).order_by("-sequence").first()
        with self.refused("ses_removed"):
            models.SessionAct.objects.create(
                session=version.session, sequence=tip.sequence + 1, previous=tip, kind="SAVE",
                target=tip.target, version_number=3, request=uuid4(), fingerprint="d" * 64,
                actor=self.actor, enterer=self.actor, authority="fixture", reason="Later save",
                occurred_at=support.database_now(), grammar=version.grammar, credit_count=1,
                source_bytes=version.source_bytes,
            )
