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

    def test_the_route_and_every_joined_head_follow_the_graph(self):
        """The route and the ledger agree with Django at each forward step, even when numbers decrease."""
        from django.db.migrations.loader import MigrationLoader
        from verification.route import Route

        graph = MigrationLoader(None).graph
        leaf, = graph.leaf_nodes("core")
        self.assertEqual(Route.core_head(), leaf[1])
        names = [name for app, name in graph.forwards_plan(leaf) if app == "core"]
        for name in state.JOINED:
            applied = names[:names.index(name) + 1]
            self.assertEqual(state.core_head(sorted(applied)), name)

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
                                     models.CourseTeachingRequest._meta.db_table, models.ScheduledClass._meta.db_table,
                                     models.ScheduledClassChange._meta.db_table}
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
        live_head = state.core_head(name for app, name in reference["migrations"] if app == "core")
        demo_guardians = {table: "s015_demo_" + table.removeprefix("demo_") + "_fixed"
                          for table in ("demo_room", "demo_subject", "demo_press", "demo_wait", "demo_written")}
        self.assertEqual({table: operations.S015_TRUNCATE_GUARDIANS.get(table) for table in demo_guardians},
                         demo_guardians)
        required.update(demo_guardians)
        for table, guardian in demo_guardians.items():
            first = {"demo_wait": "0735_demonstration_wait",
                     "demo_written": "0737_demonstration_words"}.get(table, "0730_demonstration")
            if live_head >= first:
                self.assertIn((table, guardian), connection.ops._qualified_guardians([table]))
                removed = [row for row in actual if row[:2] != (table, guardian)]
                disabled = removed + [(t, n, "D", *tail) for t, n, _, *tail in actual
                                      if (t, n) == (table, guardian)]
                for rows in (removed, disabled):
                    self.assertIn(f"REQ-G1 required guardian missing or disabled: {table}.{guardian}",
                                  failures(live_head, rows))
        # A missing predecessor cannot be hidden by a later file with a smaller number and the same trigger count.
        def head_errors(snapshot, expected):
            with patch.dict(os.environ, {state.EXPECTED_HEAD_ENV: expected}):
                return [e for e in state.check_requirements(snapshot, required) if e.startswith("REQ-D4 ")]

        self.assertEqual(head_errors(reference, live_head), [])
        if live_head == state.JOINED[-1]:
            self.assertTrue(head_errors(reference, state.JOINED[1]))
            incomplete = [row for row in reference["migrations"] if tuple(row) != ("core", state.JOINED[1])]
            self.assertTrue(head_errors(dict(reference, migrations=incomplete), live_head))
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
        election_terms = "0184_election_term_notice_and_citation"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[election_terms], state.REQUIRED_TRIGGER_COUNT[no_successor])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[election_terms],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[no_successor])
        places_read = "0186_constitution_templates"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[places_read], state.REQUIRED_TRIGGER_COUNT[election_terms])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[places_read],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[election_terms] | {"core_constitutiontemplate": 1})
        imports = "0187_constitution_import"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[imports], state.REQUIRED_TRIGGER_COUNT[places_read])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[imports],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[places_read])
        origin = "0188_own_document_origin"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[origin], state.REQUIRED_TRIGGER_COUNT[imports])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[origin],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[imports])
        seat_offers = "0190_board_seat_offer"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[seat_offers], state.REQUIRED_TRIGGER_COUNT[origin])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[seat_offers],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[origin])
        first_law = "0191_first_law_by_one_vote"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[first_law], state.REQUIRED_TRIGGER_COUNT[seat_offers])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[first_law],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[seat_offers])
        seconded = "0193_election_second_and_nomination_days"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[seconded], state.REQUIRED_TRIGGER_COUNT[first_law])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[seconded],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[first_law])
        smallest = "0194_board_smallest_size"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[smallest], state.REQUIRED_TRIGGER_COUNT[seconded])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[smallest],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[seconded])
        holders = "0195_office_holder_record"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[holders], state.REQUIRED_TRIGGER_COUNT[smallest])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[holders],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[smallest])
        projects = "0196_service_projects"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[projects], state.REQUIRED_TRIGGER_COUNT[holders])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[projects],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[holders])
        once = "0199_one_vote_one_change"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[once], state.REQUIRED_TRIGGER_COUNT[projects])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[once],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[projects])
        every = "0200_board_smallest_at_every_decision"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[every], state.REQUIRED_TRIGGER_COUNT[once])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[every],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[once])
        resolution = "0203_agreed_resolution"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[resolution], state.REQUIRED_TRIGGER_COUNT[every])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[resolution],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[every])
        stopping = "0204_service_project_correct_and_stop"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[stopping], state.REQUIRED_TRIGGER_COUNT[resolution])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[stopping],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[resolution])
        opened = "0205_intevias_own_circles_can_open"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[opened], state.REQUIRED_TRIGGER_COUNT[stopping])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[opened],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[stopping])
        choice = "0206_voting_rule_choice"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[choice], state.REQUIRED_TRIGGER_COUNT[stopping])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[choice],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[stopping])
        copied = "0207_board_corrects_its_own_copied_number"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[copied], state.REQUIRED_TRIGGER_COUNT[choice])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[copied],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[choice])
        greater = "0219_quorum_number_or_share"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[greater], state.REQUIRED_TRIGGER_COUNT[copied])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[greater],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[copied])
        rounding = "0220_voting_rule_choice_rounding"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[rounding], state.REQUIRED_TRIGGER_COUNT[greater])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[rounding],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[greater])
        check = "0234_voting_rule_check"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[check], state.REQUIRED_TRIGGER_COUNT[rounding])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[check],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[rounding])
        asked_to_confirm = "0240_what_the_board_was_asked_to_confirm"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[asked_to_confirm], state.REQUIRED_TRIGGER_COUNT[check])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[asked_to_confirm],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[rounding])
        own_quorum = "0241_own_quorum_and_withdrawn_offer"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[own_quorum], state.REQUIRED_TRIGGER_COUNT[asked_to_confirm])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[own_quorum],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[asked_to_confirm])
        instruction = "0242_root_founding_joined_to_a_pinned_instruction"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[instruction], state.REQUIRED_TRIGGER_COUNT[own_quorum])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[instruction],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[own_quorum])
        pinned = "0243_the_pcs_founding_instruction_pinned"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[pinned], state.REQUIRED_TRIGGER_COUNT[instruction])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[pinned],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[instruction])
        one_reading = "0244_one_act_goes_by_one_reading_of_the_clock"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[one_reading], state.REQUIRED_TRIGGER_COUNT[pinned])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_reading],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[pinned])
        at_commit = "0245_an_act_stays_valid_at_commit"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[at_commit], state.REQUIRED_TRIGGER_COUNT[one_reading])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[at_commit],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_reading])
        only_when_needed = "0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[only_when_needed], state.REQUIRED_TRIGGER_COUNT[at_commit])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[only_when_needed],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[at_commit])
        boards_coordinator = "0253_the_boards_coordinator"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[boards_coordinator], state.REQUIRED_TRIGGER_COUNT[only_when_needed])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[boards_coordinator],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[only_when_needed])
        trustee_opens = "0254_any_trustee_opens_an_election"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[trustee_opens], state.REQUIRED_TRIGGER_COUNT[boards_coordinator])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[trustee_opens],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[boards_coordinator])
        acceptance_record = "0255_a_nominees_acceptance_makes_the_office_record"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[acceptance_record], state.REQUIRED_TRIGGER_COUNT[trustee_opens])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[acceptance_record],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[trustee_opens])
        one_election = "0257_one_boards_coordinator_and_one_election"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[one_election], state.REQUIRED_TRIGGER_COUNT[acceptance_record])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_election],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[acceptance_record])
        two_answers = "0258_two_answers_two_people"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[two_answers], state.REQUIRED_TRIGGER_COUNT[one_election])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[two_answers],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_election])
        one_leader = "0259_the_board_has_one_acting_coordinator"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[one_leader], state.REQUIRED_TRIGGER_COUNT[two_answers])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_leader],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[two_answers])
        support = "0260_support_requests"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[support], state.REQUIRED_TRIGGER_COUNT[one_leader])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[support],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_leader])
        spells = "0261_support_spells"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[spells], state.REQUIRED_TRIGGER_COUNT[support])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[spells],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[support])
        about = "0262_support_about_record"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[about], state.REQUIRED_TRIGGER_COUNT[spells])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[about],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[spells])
        removal = "0263_support_removal_requests"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[removal], state.REQUIRED_TRIGGER_COUNT[about])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[about])
        title_keys = "0264_topic_title_fingerprint_keys"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[title_keys], state.REQUIRED_TRIGGER_COUNT[removal])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[title_keys],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal])
        removal_steps = "0265_removal_steps"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[removal_steps], state.REQUIRED_TRIGGER_COUNT[title_keys])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal_steps],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[title_keys])
        kept_names = "0266_kept_names_and_removed_texts"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[kept_names], state.REQUIRED_TRIGGER_COUNT[removal_steps])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[kept_names],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal_steps])
        emptied = "0267_a_removed_text_can_be_emptied"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[emptied], state.REQUIRED_TRIGGER_COUNT[kept_names])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[emptied],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[kept_names])
        name_off_danger = "0268_name_off_danger"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[name_off_danger], state.REQUIRED_TRIGGER_COUNT[emptied])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[name_off_danger],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[emptied])
        let_support_look = "0269_let_support_look"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[let_support_look], state.REQUIRED_TRIGGER_COUNT[name_off_danger])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[let_support_look],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[name_off_danger])
        removal_post_opened = "0270_removal_post_opened"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[removal_post_opened], state.REQUIRED_TRIGGER_COUNT[let_support_look])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal_post_opened],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[let_support_look])
        a_flag_about_a_law = "0271_a_flag_about_a_law"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[a_flag_about_a_law], state.REQUIRED_TRIGGER_COUNT[removal_post_opened])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[a_flag_about_a_law],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[removal_post_opened])
        what_closed = "0276_what_a_removal_closed"
        count_of_removals = "0279_the_count_of_removals"
        private_page = "0301_a_private_page_with_the_decision"
        for later, before in ((what_closed, a_flag_about_a_law), (private_page, count_of_removals)):
            self.assertEqual(state.REQUIRED_TRIGGER_COUNT[later], state.REQUIRED_TRIGGER_COUNT[before])
            self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[later], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[before])
        one_nomination = "0320_nomination_and_answer_history"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[one_nomination], state.REQUIRED_TRIGGER_COUNT[private_page] + 2)
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_nomination],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[private_page])
        cannot_be_right = "0280_a_number_that_cannot_be_right"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[cannot_be_right], state.REQUIRED_TRIGGER_COUNT[one_nomination])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[cannot_be_right],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[one_nomination])
        every_page = "0281_every_page_of_a_clause"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[every_page], state.REQUIRED_TRIGGER_COUNT[cannot_be_right])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[every_page],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[cannot_be_right])
        by_founder = "0282_what_the_founder_did_to_a_clause"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[by_founder], state.REQUIRED_TRIGGER_COUNT[every_page])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[by_founder],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[every_page])
        why_asked = "0283_why_a_number_is_not_offered"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[why_asked], state.REQUIRED_TRIGGER_COUNT[by_founder])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[why_asked],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[by_founder])
        read_again = "0284_a_clause_can_be_read_again"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[read_again], state.REQUIRED_TRIGGER_COUNT[why_asked])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[read_again],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[why_asked])
        meaning = "0300_what_a_casting_vote_means"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[meaning], state.REQUIRED_TRIGGER_COUNT[read_again])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[meaning],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[read_again])
        given_to = "0285_an_answer_and_the_words_it_was_given_to"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[given_to], state.REQUIRED_TRIGGER_COUNT[meaning])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[given_to],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[meaning])
        on_board = "0302_are_you_yourself_on_that_board"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[on_board], state.REQUIRED_TRIGGER_COUNT[given_to])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[on_board],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[given_to])
        coordinator_opens = "0303_the_organisation_coordinator_opens_the_board"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[coordinator_opens], state.REQUIRED_TRIGGER_COUNT[on_board])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[coordinator_opens],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[on_board])
        coordinator_asks = "0304_the_organisation_coordinator_asks_the_board"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[coordinator_asks], state.REQUIRED_TRIGGER_COUNT[coordinator_opens])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[coordinator_asks],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[coordinator_opens])
        test_instruction = "0305_the_test_sites_founding_instruction_pinned"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[test_instruction], state.REQUIRED_TRIGGER_COUNT[coordinator_asks])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[test_instruction],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[coordinator_asks])
        charter_pins = "0306_the_charters_version_1_1_pinned"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[charter_pins], state.REQUIRED_TRIGGER_COUNT[test_instruction])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[charter_pins],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[test_instruction])
        board_count = "0330_board_discussion_count"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[board_count], state.REQUIRED_TRIGGER_COUNT[charter_pins])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_count],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[charter_pins])
        board_floors = "0331_board_discussion_floors"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[board_floors], state.REQUIRED_TRIGGER_COUNT[board_count])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_floors],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_count])
        board_questions = "0332_board_clarity_questions"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[board_questions], state.REQUIRED_TRIGGER_COUNT[board_floors])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_questions],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_floors])
        website_rights = "0334_the_website_may_run_its_functions"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[website_rights], state.REQUIRED_TRIGGER_COUNT[board_questions])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[website_rights],
                         state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[board_questions])
        apply_welcome = "0333_apply_welcome"
        body_grammar = "0336_discussion_body_grammar"
        chair_vote = "0341_chair_appointment_vote"
        privacy_office, privacy_consent = "0344_privacy_coordinator_office", "0345_privacy_appointment_consent"
        outside, meeting_only = "0346_board_outside", "0347_board_meeting_only"
        production_instruction = "0348_the_alpha_production_sites_founding_instruction_pinned"
        meeting_rules, meeting_called = "0349_meeting_rules", "0350_board_meeting_called"
        meeting_presence, meeting_choice = "0351_board_meeting_presence", "0352_meeting_choice"
        meeting_departures = "0353_meeting_departures"
        meeting_entry = "0354_meeting_entry"
        meeting_clarity = "0355_meeting_clarity"
        meeting_open = "0356_meeting_open"
        meeting_count = "0357_meeting_count"
        application_emails = "0359_application_emails"
        meeting_casting = "0360_meeting_casting"
        waiting_claims = "0361_coordinator_claims_and_declined_offers"
        set_aside = "0362_circle_office_set_aside"
        with_a_task = "0363_a_circle_with_a_task_finds_its_coordinator"
        nomination_ended = "0364_when_a_nomination_ended"
        class_edits = "0366_edit_a_scheduled_class"
        meeting_return = "0367_meeting_return"
        ended_appoints_nobody = "0365_an_ended_nomination_appoints_nobody"
        teaching_continues = "0370_teaching_continues_at_board_activation"
        saving = "0371_discussion_save"
        from_a_decision = "0372_from_a_decision_to_the_work"
        voice = "0373_collective_voice"
        voice2 = "0375_collective_voice_part_2"
        notices = "0376_home_notice"
        agenda = "0390_meeting_agenda"
        agenda_source = "0391_agenda_request_source"
        linked = "0392_collective_voice_ilc"
        home_proofs = "0393_home_office_proofs"
        objectives = "0394_objective_work"
        library_public = "0395_library_public_documents"
        event_head = "0396_circle_event"
        hours = "0397_person_hours"
        options_head = "0399_event_choices"
        series_head = "0398_event_series"
        for later, before in zip((waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving), (meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues)):
            self.assertEqual(state.REQUIRED_TRIGGER_COUNT[later], state.REQUIRED_TRIGGER_COUNT[before])
            self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[later], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[before])
        for later, before, triggers in ((options_head, series_head, 0), (series_head, hours, 0), (hours, event_head, 0), (event_head, library_public, 0), (library_public, objectives, 3), (objectives, home_proofs, 2), (home_proofs, linked, 0), (linked, agenda_source, 2), (agenda_source, agenda, 0), (agenda, notices, 1), (notices, voice2, 0), (voice2, voice, 3), (voice, from_a_decision, 3), (from_a_decision, saving, 1), (meeting_casting, application_emails, 0), (application_emails, meeting_count, 1), (meeting_count, meeting_open, 0), (meeting_open, meeting_clarity, 0), (meeting_clarity, meeting_entry, 0), (meeting_entry, meeting_departures, 2), (meeting_departures, meeting_choice, 6), (meeting_rules, production_instruction, 2), (meeting_called, meeting_rules, 2),
                                        (meeting_presence, meeting_called, 2), (meeting_choice, meeting_presence, 3),
                                        (production_instruction, meeting_only, 0), (apply_welcome, website_rights, 0), (body_grammar, apply_welcome, 0), (chair_vote, body_grammar, 9),
                                         (privacy_office, chair_vote, 8), (privacy_consent, privacy_office, 1),
                                         (outside, privacy_consent, 0), (meeting_only, outside, 0)):
            self.assertEqual(state.REQUIRED_TRIGGER_COUNT[later], state.REQUIRED_TRIGGER_COUNT[before] + triggers)
            self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[later], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[before])
        announcements = "0400_platform_announcements"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[announcements], state.REQUIRED_TRIGGER_COUNT[options_head] + 5)
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[announcements], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[options_head])
        guest_head = "0401_event_guests"
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[guest_head], state.REQUIRED_TRIGGER_COUNT[announcements])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[guest_head], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[announcements])
        # The seventh landing, one line after the guests (direction 771): each migration, and the triggers that it adds.
        seventh = (("0402_board_seal", 2),
                   ("0403_sealed_versions", 2),
                   ("0404_document_office", 0),
                   ("0405_sealed_motion", 3),
                   ("0406_sealed_record", 9),
                   ("0410_waiting_email", 0),
                   ("0411_waiting_email_sending", 0),
                   ("0420_confirm_the_imported_constitution", 0),
                   ("0421_essential_answers", 0),
                   ("0422_casting_scope", 0),
                   ("0423_rules_named_in_the_motion", 2),
                   ("0430_circle_requests", 0),
                   ("0431_circle_requests_policy", 0),
                   ("0440_release_day", 0),
                   ("0450_the_switch_trims_as_the_page_does", 0),
                   ("0451_the_coordinator_asks_about_the_rules_too", 0),
                   ("0452_the_switch_follows_where_the_casting_vote_holds", 0),
                   ("0453_require_every_casting_answer", 0),
                   ("0460_a_seat_that_has_ended", 0),
                   ("0480_who_decides_guiding_intentions", 0),
                   ("0490_what_changed_in_a_document", 0),
                   ("0500_who_looks_after_a_document", 2),
                   ("0501_a_request_to_hand_a_document_over", 2),
                   ("0520_what_a_topic_is_about", 0),
                   ("0530_a_restored_database_may_open", 3),
                   ("0531_only_the_login_of_one_run_writes_an_opening", 1),
                   ("0560_the_boards_voting_policy_text_and_draft", 4),
                   ("0561_the_voting_policy_as_the_counts_own_rules", 0),
                   ("0580_board_meetings_are_finished", 0),
                   ("0600_members_discussion", 0),
                   ("0620_an_office_by_the_boards_vote", 0),
                   ("0621_the_board_decides_care", 0),
                   ("0630_clarity_is_extended_once", 0),
                   ("0650_the_boards_voting_policy_counts", 0),
                   ("0651_the_boards_voting_policy_is_sent", 0),
                   ("0670_document_listing", 3),
                   ("0690_cancelled_event_email", 0),
                   ("0710_service_activity_plan", 0),
                   ("0730_demonstration", 22),
                   ("0731_demonstration_second", 0),
                   ("0732_demonstration_rule_effect", 0),
                   ("0733_demonstration_privacy", 6),
                   ("0734_demonstration_learning", 0),
                   ("0735_demonstration_wait", 3),
                   ("0736_demonstration_consent", 0),
                   ("0737_demonstration_words", 1),
                   ("0750_public_courses", 2),
                   ("0751_public_course_progress", 1),
                   ("0752_public_course_demo_steps", 3), ("0753_public_course_step_names", 0), ("0754_public_course_begin_again", 0),
                   ("0770_care_at_meetings", 0), ("0771_public_project_start", 0))
        for (later, added), earlier in zip(seventh, (guest_head, *(name for name, _ in seventh))):
            self.assertEqual(state.REQUIRED_TRIGGER_COUNT[later], state.REQUIRED_TRIGGER_COUNT[earlier] + added)
            self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[later], state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[earlier])
        seventh = tuple(name for name, _ in seventh)
        reached = seventh.index(live_head) if live_head in seventh else -1
        inherited = hours if live_head in (series_head, options_head, announcements, guest_head, *seventh) else live_head
        if inherited in (archive, delivery, offers, places, reading, floor, recovery, second, answers, votes, names,
                         post_keys, document_keys, link_replacements, root_road, no_successor,
                         election_terms, places_read, imports, origin, seat_offers, first_law, seconded, smallest,
                         holders, projects, once, every, resolution, stopping, opened, choice,
                         copied, greater, rounding, check, asked_to_confirm, own_quorum, instruction,
                         pinned, one_reading, at_commit, only_when_needed,
                         boards_coordinator, trustee_opens, acceptance_record, one_election, two_answers, one_leader,
                         support, spells, about, removal,
                         title_keys, removal_steps, kept_names, emptied, name_off_danger,
                         let_support_look,
                         removal_post_opened, a_flag_about_a_law, what_closed, count_of_removals, private_page,
                         one_nomination, cannot_be_right,
                         every_page, by_founder, why_asked, read_again, meaning, given_to, on_board,
                         coordinator_opens, coordinator_asks, test_instruction, charter_pins,
                         board_count, board_floors, board_questions, website_rights, apply_welcome, body_grammar, chair_vote,
                         privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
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
            if inherited in (places, reading, floor, recovery, second, answers, votes, names, post_keys,
                             document_keys, link_replacements, root_road, no_successor,
                         election_terms, places_read, imports, origin, seat_offers, first_law, seconded, smallest,
                         holders, projects, once, every, resolution, stopping, opened, choice,
                         copied, greater, rounding, check, asked_to_confirm, own_quorum, instruction,
                         pinned, one_reading, at_commit, only_when_needed,
                         boards_coordinator, trustee_opens, acceptance_record, one_election, two_answers, one_leader,
                         support, spells, about, removal,
                         title_keys, removal_steps, kept_names, emptied, name_off_danger,
                         let_support_look,
                         removal_post_opened, a_flag_about_a_law, what_closed, count_of_removals, private_page,
                         one_nomination, cannot_be_right,
                         every_page, by_founder, why_asked, read_again, meaning, given_to, on_board,
                         coordinator_opens, coordinator_asks, test_instruction, charter_pins,
                         board_count, board_floors, board_questions, website_rights, apply_welcome, body_grammar, chair_vote,
                         privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_scheduledcourse", "sc_booked_calendar"),
                                  ("core_scheduledclass", "sc_booked_calendar"),
                                  ("core_scheduledclass", "sc_keep_history")})
            if inherited in (one_nomination, cannot_be_right, every_page, by_founder, why_asked, read_again,
                             meaning, given_to, on_board, coordinator_opens, coordinator_asks, test_instruction, charter_pins,
                         board_count, board_floors, board_questions, website_rights, apply_welcome, body_grammar, chair_vote,
                         privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_cqact", "elect_proposal_once"),
                                  ("core_votingrulechoice", "keep_clause_answer")})
            if inherited in (count_of_removals, private_page, one_nomination, cannot_be_right, every_page, by_founder, why_asked, read_again,
                             meaning, given_to, on_board, coordinator_opens, coordinator_asks, test_instruction, charter_pins,
                         board_count, board_floors, board_questions, website_rights, apply_welcome, body_grammar, chair_vote,
                         privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_removalcount", "removal_count_holds"),
                                  ("core_removalcount", "removal_count_no_truncate"),
                                  ("core_removalcount", "removal_count_stays")})
            if inherited in (chair_vote, privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_chairappointmentvote", "chair_end_subject_input"),
                                  ("core_chairappointmentvote", "chair_end_subject_complete"),
                                  ("core_chairappointmentvote", "chair_end_subject_immutable"),
                                  ("core_chairappointmentvote", "chair_end_subject_no_truncate"),
                                  ("core_chairappointmentdecision", "chair_end_decision_input"),
                                  ("core_chairappointmentdecision", "chair_end_decision_immutable"),
                                  ("core_chairappointmentdecision", "chair_end_decision_no_truncate"),
                                  ("core_discpostact", "chair_end_no_edit"),
                                  ("core_cqact", "zz_chair_end_result")})
            if inherited in (privacy_office, privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_privacyofficeact", "privacy_act_input"),
                                  ("core_privacyofficeact", "privacy_act_immutable"),
                                  ("core_privacyofficeact", "privacy_act_no_truncate"),
                                  ("core_privacyofficeevent", "privacy_event_input"),
                                  ("core_privacyofficeevent", "privacy_event_immutable"),
                                  ("core_privacyofficeevent", "privacy_event_no_truncate"),
                                  ("core_identity", "privacy_501_account_fallback"),
                                  ("core_organismmembershiptransition", "privacy_501_membership_fallback")})
            if inherited in (privacy_consent, outside, meeting_only, production_instruction,
                         meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours):
                additions.update({("core_privacyofficeact", "privacy_501_existing_consent")})
            for since, names in (
                    ((library_public, event_head, hours), {("core_librarypublicswitch", "library_public_switch_insert"),
                                         ("core_librarypublicswitch", "library_public_switch_keep"),
                                         ("core_librarypublicswitch", "library_public_switch_no_truncate")}),
                    ((objectives, library_public, event_head, hours), {("core_objectiverequirement", "keep_requirement"), ("core_projectobjective", "keep_project_objective")}),
                    ((from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_servicework", "service_work_from_a_carried_vote")}),
                    ((application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_applicationlineageevent", "record_application_submission_notice")}),
                    ((meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_meetingmotion", "meeting_motion"),
                        ("core_meetingmotion", "meeting_motion_start")}),
                    ((meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_meetingdeparture", "departure_before"),
                        ("core_meetingdeparture", "departure_after"),
                        ("core_boardmeetingclose", "departure_end"),
                        ("core_boardmeetinghere", "departure_presence"),
                        ("core_meetingnomination", "departure_propose"),
                        ("core_meetinganswer", "departure_answer")}),
                    ((meeting_rules, meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours),
                     {("core_meetingrule", "meeting_term"), ("core_meetingagreement", "meeting_agreement")}),
                    ((meeting_called, meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours),
                     {("core_boardmeeting", "meeting_call"), ("core_event", "meeting_keep_event")}),
                    ((meeting_presence, meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours),
                     {("core_boardmeetinghere", "meeting_arrival"), ("core_boardmeetingclose", "meeting_closure")}),
                    ((meeting_choice, meeting_departures, meeting_entry, meeting_clarity, meeting_open, meeting_count, application_emails, meeting_casting, waiting_claims, set_aside, with_a_task, nomination_ended, ended_appoints_nobody, class_edits, meeting_return, teaching_continues, saving, from_a_decision, voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_meetingorder", "meeting_order"), ("core_meetingnomination", "meeting_nomination"),
                                         ("core_meetinganswer", "meeting_answer")}),
                    ((voice, voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_decisionreasons", "cv_reasons_guard"), ("core_decisionreasonsline", "cv_line_guard"),
                                ("core_ballotthought", "cv_thought_guard")}),
                    ((voice2, notices, agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_ballottick", "cv_tick_guard"), ("core_decisiontally", "cv_tally_stays"),
                                 ("core_decisionraise", "cv_raise_stays")}),
                    ((linked, home_proofs, objectives, library_public, event_head, hours), {("core_decisionreasons", "cv_complete"), ("core_decisionlookagain", "cv_date_guard")}),
                    ((agenda, agenda_source, linked, home_proofs, objectives, library_public, event_head, hours), {("core_meetingagendaitem", "meeting_agenda_item_stays")})):
                if inherited in since:
                    additions.update(names)
            if live_head in (announcements, guest_head, *seventh):
                additions.update({("core_platformannouncement", "news_original"),
                                  ("core_platformannouncement", "news_complete"),
                                  ("core_platformannouncement", "news_keep_original"),
                                  ("core_announcementversion", "news_wording"),
                                  ("core_announcementversion", "news_keep_wording")})
            if reached >= seventh.index("0402_board_seal"):
                additions.update({("core_boardseal", "keep_seal"), ("core_boardseal", "keep_seals")})
            if reached >= seventh.index("0403_sealed_versions"):
                additions.update({("core_sealedversion", "keep_sealed_version"), ("core_sealedversion", "keep_sealed_versions")})
            if reached >= seventh.index("0405_sealed_motion"):
                additions.update({("core_sealedmotion", "keep_sealed_motion"), ("core_sealedmotion", "keep_sealed_motions"),
                                  ("core_cqact", "sealed_answer")})
            if reached >= seventh.index("0406_sealed_record"):
                additions.update({("core_sealednote", "sealed_note"), ("core_sealednote", "sealed_notes_stay")})
                additions.update(("core_" + table, "sealed_fixed") for table in (
                    "discpostact", "discbody", "cqact", "ballotthought", "decisionreasonsline", "decisionlookagain", "meetingmotion"))
            if reached >= seventh.index("0423_rules_named_in_the_motion"):
                additions.update({("core_rulecheckitem", "rules_as_named_keep"),
                                  ("core_rulecheckitem", "s015_rules_as_named_no_truncate")})
            if reached >= seventh.index("0500_who_looks_after_a_document"):
                additions.update({("core_librarydocumentkeeper", "lib_document_keeper_input"),
                                  ("core_librarydocumentkeeper", "lib_document_keeper_immutable")})
            if reached >= seventh.index("0501_a_request_to_hand_a_document_over"):
                additions.update({("core_informationrequest", "information_request_input"),
                                  ("core_organismmembershiptransition", "information_request_departed")})
            if reached >= seventh.index("0530_a_restored_database_may_open"):
                additions.update(("core_siteopening", name) for name in (
                    "site_opening_input", "site_opening_stays", "s015_site_opening_no_truncate"))
            if reached >= seventh.index("0531_only_the_login_of_one_run_writes_an_opening"):
                additions.add(("core_siteopening", "site_opening_login"))
            if reached >= seventh.index("0560_the_boards_voting_policy_text_and_draft"):
                additions.update({("core_votingpolicytext", "voting_policy_text_input"), ("core_votingpolicytext", "voting_policy_text_kept"),
                                  ("core_votingpolicytext", "s015_voting_policy_text_no_truncate"),
                                  ("core_votingpolicydraft", "voting_policy_draft_input")})
            if reached >= seventh.index("0670_document_listing"):
                additions.update(("core_librarydocumentlisting", name) for name in (
                    "lib_document_listing_input", "lib_document_listing_immutable", "s015_lib_document_listing_no_truncate"))
            demo_guards = set()
            if reached >= seventh.index("0730_demonstration"):
                additions.update({
                    ("demo_room", "demo_birth"), ("core_livingorganism", "demo_founder"),
                    ("core_lofoundingcontentversion", "aa_demo_names"), ("core_circlebirthdescription", "aa_demo_names"),
                    ("core_identity", "demo_new_person"), ("demo_subject", "demo_person"),
                    ("auth_user", "aa_demo_account"), ("core_identity", "aa_demo_identity"),
                    ("demo_press", "demo_admit"), ("core_cqact", "aa_demo_guard"), ("demo_press", "demo_receipt"),
                })
                additions.update((t, "aa_demo_boundary") for t in (
                    "core_secondstep", "core_organismmembership", "core_eventguest", "core_contextualroleassignment",
                    "core_application", "core_applywelcome", "core_boardseatoffer", "core_organismentitlement"))
                demo_guards.update(("demo_room", "demo_subject", "demo_press"))
            if reached >= seventh.index("0733_demonstration_privacy"):
                additions.update((t, "aa_demo_outside") for t in (
                    "core_librarypublicrequest", "core_librarypublicrelease", "core_supportrequest", "core_supportlook"))
                additions.update({("core_identity", "demo_account_closed"), ("core_homenotice", "demo_notice")})
            if reached >= seventh.index("0735_demonstration_wait"):
                demo_guards.add("demo_wait")
                additions.update({("demo_wait", "demo_wait_check"), ("demo_wait", "demo_wait_pair")})
            if reached >= seventh.index("0737_demonstration_words"):
                demo_guards.add("demo_written")
            for table in demo_guards:
                name = "s015_" + table + "_fixed"
                additions.add((table, name))
                self.assertIn(f"REQ-G1 required guardian missing or disabled: {table}.{name}",
                              failures(live_head, [r for r in actual if r[:2] != (table, name)]))
                self.assertIn(f"REQ-G1 required guardian missing or disabled: {table}.{name}",
                              failures(live_head, [(r[0], r[1], "D", *r[3:]) if r[:2] == (table, name) else r for r in actual]))
            if reached >= seventh.index("0750_public_courses"):
                additions.update({("core_publiccourseoffer", "pubcourse_guard"), ("core_publiccoursetaking", "pubtaking_guard")})
            if reached >= seventh.index("0751_public_course_progress"):
                additions.add(("core_publiccourseprogress", "pubprogress_guard"))
            if reached >= seventh.index("0752_public_course_demo_steps"):
                additions.update({("core_publiccourseoffer", "pubcourse_00_lock_rule"),
                                  ("core_publiccourselessonrule", "publesson_00_lock_rule"),
                                  ("core_publiccourselessonrule", "publesson_guard")})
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
            self.fail(
                f"This test does not know the newest migration, core.{live_head}, so its main part cannot run. "
                "Add that migration to the two lists beside `live_head in (` in "
                "tests/test_education_delivery_reset.py, and name any trigger that it adds."
            )
        self.assertEqual(
            failures(live_head, actual), [], msg="The current head failed its guardian or trigger count check."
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
