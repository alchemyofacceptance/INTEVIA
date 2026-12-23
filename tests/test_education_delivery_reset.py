"""Exercise database boundaries for scheduled Courses, delivery readings and retained takings."""

import os
from unittest.mock import patch

from core import models
from django.db import connection
from django.test import TransactionTestCase
from intevia.test_postgresql_backend import operations
from tests import test_education_releases as releases
from verification.isolation import state

TABLES = (
    models.ScheduledCourse,
    models.DeliveryEducator,
    models.DeliveryZone,
    models.DeliveryReading,
    models.DeliveryReadingItem,
    models.CourseEnrolment,
)
HEAD = "0163_scheduled_course_enrolment"
TAKING_TABLES = (
    models.PersonalExtension, models.PersonalFinalDate, models.PersonalFinish,
    models.CourseWithdrawal, models.CourseDateObservation,
)


class DeliveryResetTests(TransactionTestCase):
    refused = releases.ReleaseTests.refused

    def test_guardian_inventory(self):
        """U8-DB-07. Reset and isolation require each new enabled guardian from 0163 onward."""
        events = {model._meta.db_table for model in TAKING_TABLES}
        tables = {model._meta.db_table for model in TABLES} | events
        required = {name: "sc_keep_history" for name in tables}
        self.assertEqual(
            {name: operations.S015_TRUNCATE_GUARDIANS.get(name) for name in tables},
            required,
            msg="Every new table needs the named guardian in the reset inventory.",
        )
        self.assertEqual(
            set(connection.ops._qualified_guardians(sorted(tables))),
            set(required.items()),
            msg="The live reset backend failed to qualify all eleven enabled guardians.",
        )
        # Include every referencing table so PostgreSQL reaches the eleven guardians.
        truncate_tables = tables | {models.CourseFeedback._meta.db_table, models.CourseTeachingInterest._meta.db_table,
                                     models.CourseTeachingRequest._meta.db_table, models.ScheduledClass._meta.db_table}
        with self.refused("sc_keep_history"), connection.cursor() as cur:
            cur.execute("TRUNCATE " + ", ".join(connection.ops.quote_name(t) for t in sorted(truncate_tables)))
        reference = state.capture()
        prior = "0162_education_questions"
        archive = "0164_document_archive_use"
        self.assertEqual(
            state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[archive],
            state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[HEAD],
            "Document archive protection must preserve the existing seeds.",
        )
        self.assertEqual(
            state.REQUIRED_TRIGGER_COUNT[archive], 917, "Archive use and decision storage must add twelve triggers."
        )
        self.assertEqual(
            state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[HEAD],
            state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[prior],
            msg="Scheduling must preserve the existing seed obligations.",
        )
        self.assertEqual(
            state.REQUIRED_TRIGGER_COUNT[HEAD],
            905,
            msg="The core count must increase from 891 by exactly fourteen.",
        )
        self.assertTrue(
            all(reference["row_counts"][t] == 0 for t in tables),
            msg="The scheduled Course tables must start empty after reset.",
        )

        def failures(head, triggers):
            with patch.dict(os.environ, {state.EXPECTED_HEAD_ENV: head}):
                errors = state.check_requirements(dict(reference, triggers=triggers), required)
            return [e for e in errors if e.startswith(("REQ-G1 ", "REQ-T2 "))]

        actual = reference["triggers"]
        live_head = max(name for app, name in reference["migrations"] if app == "core")
        self.assertEqual(
            failures(live_head, actual), [], msg="The current head failed its guardian or trigger count check."
        )
        older = [row for row in actual if row[0] not in tables]
        delivery = "0165_course_delivery_mode"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[delivery], state.REQUIRED_TRIGGER_COUNT[archive],
                         "Delivery mode must preserve the complete trigger inventory.")
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[delivery],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[archive],
                         "Delivery mode must preserve the seed inventory.")
        offers = "0166_course_offers"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[offers], state.REQUIRED_TRIGGER_COUNT[delivery] + 10,
                         "The five barriers, four act guards and acceptance guard must be counted.")
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[offers],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[delivery],
                         "Empty interest, request and class tables must preserve the seed inventory.")
        self.assertEqual(reference["row_counts"][models.CourseTeachingInterest._meta.db_table], 0,
                         "Teaching interest survived a reset.")
        self.assertEqual(reference["row_counts"][models.CourseTeachingRequest._meta.db_table], 0,
                         "Teaching request keys survived a reset.")
        self.assertEqual(reference["row_counts"][models.ScheduledClass._meta.db_table], 0,
                         "A scheduled class survived reset.")
        places = "0167_course_places"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[places], state.REQUIRED_TRIGGER_COUNT[offers] + 3)
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[places],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[offers])
        reading = "0168_reading_archive"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[reading], state.REQUIRED_TRIGGER_COUNT[places])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[reading],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[places])
        floor = "0169_board_minimum_floor"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[floor], state.REQUIRED_TRIGGER_COUNT[reading])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[floor],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[reading])
        recovery = "0170_board_vacancy_recovery"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[recovery], state.REQUIRED_TRIGGER_COUNT[floor])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[recovery],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[floor])
        second = "0171_second_step"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[second], state.REQUIRED_TRIGGER_COUNT[recovery])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[second],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[recovery])
        answers = "0172_founding_answers"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[answers], state.REQUIRED_TRIGGER_COUNT[second])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[answers],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[second])
        votes = "0173_vote_results_by_reference"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[votes], state.REQUIRED_TRIGGER_COUNT[answers])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[votes],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[answers])
        names = "0174_publisher_and_education_evidence_by_reference"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[names], state.REQUIRED_TRIGGER_COUNT[votes])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[names],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[votes])
        post_keys = "0175_discussion_text_fingerprint_keys"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[post_keys], state.REQUIRED_TRIGGER_COUNT[names])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[post_keys],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[names])
        document_keys = "0176_library_version_digest_keys"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[document_keys], state.REQUIRED_TRIGGER_COUNT[post_keys])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[document_keys],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[post_keys])
        link_replacements = "0177_apply_link_replacement"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[link_replacements], state.REQUIRED_TRIGGER_COUNT[document_keys])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[link_replacements],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[document_keys])
        root_road = "0179_root_founding_by_an_existing_account"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[root_road], state.REQUIRED_TRIGGER_COUNT[link_replacements])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[root_road],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[link_replacements])
        no_successor = "0180_root_founding_with_no_successor_named"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[no_successor], state.REQUIRED_TRIGGER_COUNT[root_road])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[no_successor],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[root_road])
        if live_head in (archive, delivery, offers, places, reading, floor, recovery, second, answers, votes, names,
                         post_keys, document_keys, link_replacements, root_road, no_successor):
            additions = {
                ("core_educationauthority", "education_begin"),
                ("core_educationauthority", "education_install_complete"),
                ("core_educationauthority", "education_keep_authority"),
                ("core_educationauthority", "education_keep_history"),
                ("core_educationdecision", "education_admit"),
                ("core_educationdecision", "education_seated"),
                ("core_educationdecision", "education_keep_effect"),
                ("core_educationdecision", "education_keep_history"),
                ("core_libraryresource", "education_resource_archive"),
                ("core_libraryresourcetransition", "education_transition_archive"),
                ("core_courserelease", "education_release_reading_use"),
                ("core_deliveryreadingitem", "education_reading_item_use"),
            }
            if live_head in (places, reading, floor, recovery, second, answers, votes, names, post_keys,
                             document_keys, link_replacements, root_road, no_successor):
                additions.update({("core_scheduledcourse", "sc_booked_calendar"),
                                  ("core_scheduledclass", "sc_booked_calendar"),
                                  ("core_scheduledclass", "sc_keep_history")})
            self.assertTrue(
                additions <= {(t, n) for t, n, enabled, *_ in actual if enabled == "O"},
                "The archive, use and decision triggers must all be enabled.",
            )
            older = [row for row in older if row[:2] not in additions]
            self.assertEqual(failures(prior, older), [], "The 0162 inventory must still qualify.")
        elif live_head == HEAD:
            self.assertEqual(
                len(actual) - len(older),
                14,
                msg="The six tables must contribute exactly fourteen user triggers at 0163.",
            )
            self.assertEqual(
                failures(prior, older), [], msg="The earlier head must still qualify without the six tables."
            )
        else:
            self.assertFalse(
                any(text.startswith("REQ-G1 ") for text in failures(prior, older)),
                msg="An earlier head cannot require the new guardians.",
            )
        for name in sorted(tables):
            keep = [r for r in actual if r[:2] != (name, "sc_keep_history")]
            disabled = keep + [
                (t, n, "D", *tail) for t, n, _, *tail in actual if (t, n) == (name, "sc_keep_history")
            ]
            for sample in (keep, disabled):
                self.assertIn(
                    f"REQ-G1 required guardian missing or disabled: {name}.sc_keep_history",
                    failures(offers if name in events else HEAD, sample),
                    msg="Isolation accepted a missing or disabled guardian on the new table.",
                )
