"""Reference requirements and state capture for the isolation instrument (repository route; lineage: candidate v0.4, UFUND-2).

MAINTENANCE: a packet that adds a core migration declares its head in REQUIRED_TRIGGER_COUNT, with the ground for the
count. Until it does, the route reports isolation NOT ESTABLISHED at CP-0 for that head: the declaration is part of the
packet, not an assumption of the route.
Non-core apps declare net non-internal trigger changes per migration in
NON_CORE_TRIGGER_DELTAS, with the trigger names and DDL ground. CP-0 adds only
entries present in its captured django_migrations ledger to the core baseline.
A reversing migration therefore removes its contribution without changing any
core-head count. A later migration adding/dropping triggers declares its own
signed delta; do not overwrite an earlier declaration or count the same trigger
in both the core baseline and an app delta. Count-neutral migrations need no
entry. Undeclared count changes still fail REQ-T2; the expected count is never
learned from observed triggers. This count check retains its existing scope;
it does not prove trigger-body correctness.

v0.3 changes one thing: the schema version is declared, not assumed. The run declares its expected core
migration head in VERIFICATION_EXPECTED_CORE_HEAD; the head must be exactly that (not merely present), and the
required trigger count is looked up for that head. An undeclared or unknown head fails CP-0. Everything else
is unchanged from v0.2.

Checkpoints
  CP-0  after the test runner has created and migrated the test database, before the first test.
        The captured state must first satisfy the DECLARED REQUIREMENTS below; only then is it
        used as the per-test comparison reference.
  CP-A  unittest startTest for each test: after Django's _pre_setup, before the test's own setUp.
Read-only: every query here is a SELECT.

CP-A' uses the four light queries planned from CP-0: protection counts, row counts, sequence
discipline and seed/framework/migration/privilege content. A mismatch, a declared DDL test or
the per-test switch causes a full capture for diagnosis and comparison.
"""
import hashlib
import importlib
import json
import os

from django.db import connection
from verification.core_head import JOINED, core_head

# ---------------------------------------------------------------- declared requirements
# REQ-T1  every non-internal trigger in the schema is enabled ('O')
#         ground: no migration 0001-0022 disables a trigger or enables one in another mode [D]
# REQ-T2  non-internal trigger count equals the core-head baseline plus applied non-core migration deltas
#         0022: 322 - D-S015-PKT-A-3 section 7 (0021's 246 + 0022's 76) [S]; U0 runs 2 and 3 observed 322 [O]
#         0023: 322 - 0023 creates and drops no trigger (it replaces two functions and five CHECKs) [D]
#         0024: 322 - 0024 creates and drops no trigger (it replaces two function bodies) [D]
#         0025: 354 - seven record-time, seven row and seven truncate, six route guards,
#               one decision guard, one scoped actor guard, three deferred link guards [D]
#         0026: 354 - replaces four guard-function bodies; adds or removes no triggers [D]
#         0027: 354 - adds columns and two CHECKs; adds or removes no triggers [D]
#         0028: 377 - 7 event + 2 anchor + 4 immutable + 5 contract + 3 application
#               guards + 2 membership guards = 23 additional non-internal triggers [D]
#         0029: 390 - three version record-time + six version update/delete + two gateway
#               update/delete + two LO event insert = 13 additional non-internal triggers [D]
#         0030: 392 - replaces two existing route triggers with scoped equivalents and adds
#               one automatic engagement and one automatic decision insert trigger [D]
#         0031: 393 - one new admission-route BEFORE INSERT trigger; no existing trigger replaced [D]
#         0032: 393 - replaces one function body; adds or removes no triggers [D]
#         0033: 395 - two engagement-basis triggers added; decision trigger is rebound in place [D]
#         0034: 398 - one decision insert, one update/delete, and one truncate guard added [D]
#         0035: 398 - widens the role-chain actor-state CHECK and changes its capacity-state CHECK; adds or removes no triggers [D]
#         0036: 401 - adds role capacity and attribution guards plus the membership proposed-end actor guard [D]
#         0037: 405 - adds consent insert, append-only update/delete, truncate, and ASSIGN-consent guards [D]
#         0038: 405 - adds the nullable Coordinator nomination-policy field; no triggers added [D]
#         0039: 405 - adds two nullable role-suspension settings; no triggers added [D]
#         0040: 405 - state-only; columns relaxed by 0022
#         0041: 406 - one current-membership assign trigger [D]
#         0042: 418 - eleven event/snapshot guards and one snapshot commitment trigger [D]
#         0043: 429 - eleven registration triggers [D]
#         0044: 433 - four Birthing snapshot/terms triggers [D]
#         0045: 433 + 25 = 458 - Circle kind (1), governed rule (6), request (4),
#               decision (4), participation (5), ending (4), membership-end completeness (1) [D]
#         0046: 458 + 12 = 470 - record-time, validate, immutable, and truncate
#               triggers for each of the three SE tables [D]
#         0048: 470 + 1 = 471 - deferred first-GRANTED-event constraint trigger [D]
#         0049: 471 + 4 = 475 - intake insert-time, update, delete, and truncate triggers [D]
#         0050: 475 + 0 = 475 - two cache functions replaced in place (CREATE OR REPLACE); no trigger created or dropped [D]
#         0051: 475 + 8 = 483 - SR definition guards sr_00/sr_10/sr_20/sr_30 (insert, update, deferred superseded
#               and citations) on core_organismroledefinition; s015_sr_provision_* record-time insert, update,
#               delete and truncate on core_organismroledefinitionprovision [D]
#         0052: 483 + 0 = 483 - two office-guard functions replaced in place (CREATE OR REPLACE:
#               s2b_guard_office_attribution, s2b_guard_assign_consent); no trigger created or dropped [D]
# REQ-G1  the fifteen required truncate guardians of the standard backend are present and enabled [D]
# REQ-C1  every constraint named s015_* is validated
#         ground: no migration 0001-0025 creates a constraint NOT VALID [D]
# REQ-D1  core_role holds exactly the rows migration 0003's create_triad_roles defines
#         ground: the migration function itself, executed against a recording stub (values not copied)
# REQ-D2  every other table holds zero rows, except the framework tables below
# REQ-D3  django_content_type and auth_permission are non-empty; their natural keys are
#         framework-generated by post_migrate, so they are compared with CP-0 (declared snapshot use)
# 0053: 483 + 0 = 483; three existing guard bodies replaced, no trigger or seed row added.
# REQ-D4  the latest core migration recorded is exactly the declared head (VERIFICATION_EXPECTED_CORE_HEAD)
# REQ-P1  PUBLIC holds no INSERT privilege on s015_transaction_register
#         ground: 0021 'REVOKE ALL ON public.s015_transaction_register FROM PUBLIC' [D]; the selected
#         test test_neg_non_owner_cannot_write_register relies on it [D]
# OWNERSHIP AND GRANTS: no selected test statically alters grants, ownership or roles (no GRANT,
#         REVOKE, OWNER, SET ROLE or CREATE ROLE in the three suites or their support module) [D];
#         one relies on a privilege (REQ-P1). Table and function owners and ACLs are therefore
#         captured and compared at every CP-A rather than excluded.
# DECLARED EXCLUSIONS (accepted by the Human Governor for this bounded check, 16 Sep 2026):
#         sequence and identity positions; primary keys of framework rows.
# EVIDENCE CLAIM: equality at the compared properties only. NOT complete database-state equivalence.
FRAMEWORK_TABLES = ("django_content_type", "auth_permission")
SEED_TABLES = ("core_role",)
MIGRATION_SEED_ROW_COUNTS_BY_HEAD = {
    "0045_sbg_governance_formation": {"core_governedrule": 1},
    "0046_se_entitlement_foundation": {"core_governedrule": 3},
    "0047_sek1_platform_rule_statement_start": {"core_governedrule": 3},
    "0048_se_entitlement_granted_event_guard": {"core_governedrule": 3},
    "0049_h100_command_intake": {"core_governedrule": 3},
    "0050_clk_mono_1_cache_coordinate_detail": {"core_governedrule": 3},
    "0051_sr_role_definitions": {"core_governedrule": 3},
    "0052_sr_office_guard_widening": {"core_governedrule": 3},
    "0053_sr_office_safeguards": {"core_governedrule": 3},
    "0054_c1b_relationships": {"core_governedrule": 3},
    "0055_c2_coverage": {"core_governedrule": 3},
    "0056_c3_authority_lifecycle": {"core_governedrule": 3},
    "0057_shared_event_append": {"core_governedrule": 3},
    "0058_circle_creation_writer": {"core_governedrule": 3},
    "0059_operating_circles": {"core_governedrule": 3},
    "0060_circle_coordinators": {"core_governedrule": 3},
    "0061_circle_qualified_activation": {"core_governedrule": 3},
    "0062_root_genesis": {"core_governedrule": 3},
    "0063_root_circles": {"core_governedrule": 3},
    "0064_root_publication_declaration": {"core_governedrule": 3},
    "0065_root_continuity": {"core_governedrule": 3},
    "0067_law_acts": {"core_governedrule": 3},
    "0068_library_laws_read": {"core_governedrule": 3},
    "0069_library_policy_publication": {"core_governedrule": 3},
    "0070_law_route_parameter_qualification": {"core_governedrule": 3},
    "0071_guiding_intentions": {"core_governedrule": 3},
    "0072_discussion_boards": {"core_governedrule": 3},
    "0073_discussion_posts": {"core_governedrule": 3},
    "0076_cq_authority": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0077_cq_settings_authority": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0083_elect_board_continuity": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0086_board_continuity": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0},
    "0087_members_stand_down": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0},
    "0088_constitutional_board_makeup": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0},
    "0089_members_restore_board": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0},
    "0090_stand_down_supersession": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0},
    # TIMED EVENTS T1a-1: the ruled limits version is the fourth platform rule; receipts and origin records start empty.
    "0091_te_engine_storage": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0092_te_elect_joins": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0093_te_cq_joins": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0094_te_committee": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0096_intevia_clock": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},  # The INTEVIA Clock adds three functions: no table, no seed row.
    # The INTEVIA Clock's storage conversions 0097 to 0102 replace function text only: no table, no seed row.
    "0097_clock_storage_0021_0049": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0098_clock_storage_0050_0058": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0099_clock_storage_0059_0072": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0100_clock_storage_0073_0080": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0101_clock_storage_0081_0087": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0102_clock_storage_0088_0095": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    # 0103 replaces column defaults only, and no function text: no table, no seed row.
    "0103_clock_storage_column_defaults": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    # The automatic time fields: recorded model state only; no table, no seed row.
    "0104_clock_automatic_time_fields": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0105_circle_vacancy_episode": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0106_circle_vacancy_records": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0107_committee_circle_dormancy": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0108_circle_reseat": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0109_committee_chair_reservation": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0111_care_office_record": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
    },
    "0112_identity_colour_mode": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
    },
    # 0113 installs one linked CARE triplet, without recording an act or adding another platform rule.
    "0113_care_system_account": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    # 0114 replaces one qualifier fingerprint. Its seed rows are identical to 0113.
    "0114_alpha_treasurer_board_clause": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    # 0115 changes cq_source only. It creates no data and adds no triggers.
    "0115_suggestion_preparer": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    # 0116 changes four routines and one trigger, with no seed writes.
    "0116_clarity_full_participation": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    "0117_board_chair_commands": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    "0118_author_clarity_and_conflict": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    "0119_board_discussion_read_audience": {
        "core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0,
        "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0,
        "core_careassistancesettingact": 0, "core_careofficeobservation": 0,
        "auth_user": 1, "core_identity": 1, "core_identityresolution": 1,
    },
    "0110_discussion_office_link": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0095_te_c2_join": {"core_governedrule": 4, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0, "core_c108restoration": 0, "core_tereceipt": 0, "core_teorigin": 0},
    "0085_board_voting": {"core_governedrule": 3, "core_cqreportingdefault": 1, "cmt_refresh_batch": 0},
    "0084_committee_mandates": {
        "core_governedrule": 3, "core_cqreportingdefault": 1,
        "cmt_refresh_batch": 0,  # The deferred drain deletes the transaction's work row.
    },
    "0082_elect_term_continuity": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0081_hard_voting_authority": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0080_elect_authority_and_vacancy": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0079_elect_and_seat": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0078_cq_circle_reporting": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0075_cq_decisions": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0074_cq_clarity": {"core_governedrule": 3, "core_cqreportingdefault": 1},
    "0066_law_records": {"core_governedrule": 3},
}
# Migrations 0120–0139 add no seed data. Each C1-500 history starts empty.
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0139_care_offer_uptake"] = {
    **MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0119_board_discussion_read_audience"],
    "core_heldpolicyproposal": 0,
    "core_policyproposalstart": 0,
    "core_policyproposalend": 0,
    "core_c500bundle": 0,
    "core_c500edition": 0,
    "core_c500division": 0,
    "core_c500alternative": 0,
    "core_c500paymentapproval": 0,
    "core_c500guidance": 0,
}
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0140_late_payment_restart"] = dict(MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0139_care_offer_uptake"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0141_vote_result_incident"] = {
    **MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0140_late_payment_restart"], "core_voteresultincident": 0,
}
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0142_release_c500_settlement"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0141_vote_result_incident"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0143_bound_committee_refresh"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0142_release_c500_settlement"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0144_circle_short_labels"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0143_bound_committee_refresh"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0145_circle_join_message"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0144_circle_short_labels"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0146_special_circle_opening"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0145_circle_join_message"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0147_application_reason_quota"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0146_special_circle_opening"])
# Settings and assignment fields and function changes add no table or seed rows.
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0148_application_claim_period"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0147_application_reason_quota"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0149_application_notice_recipients"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0148_application_claim_period"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0150_application_notice_delivery"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0149_application_notice_recipients"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0151_application_notice_presentation"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0150_application_notice_delivery"])
# 0152 adds three tables and no seed rows.
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0152_library_documents"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0151_application_notice_presentation"])
# 0153 adds two unmodelled fact tables and no seed rows.
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0153_library_document_publication"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0152_library_documents"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0154_library_document_declarations"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0153_library_document_publication"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0155_library_document_public_sharing"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0154_library_document_declarations"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0156_library_publication_numbers"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0155_library_document_public_sharing"])
LEDGER_TABLES = ("django_migrations",)
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0157_library_reading_list_and_study_notes"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0156_library_publication_numbers"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0158_se_entitlement_election_shape"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0157_library_reading_list_and_study_notes"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0159_education_curriculum"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0158_se_entitlement_election_shape"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0160_education_sessions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0159_education_curriculum"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0161_circle_course_visibility"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0160_education_sessions"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0162_education_questions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0161_circle_course_visibility"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0163_scheduled_course_enrolment"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0162_education_questions"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0164_document_archive_use"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0163_scheduled_course_enrolment"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0165_course_delivery_mode"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0164_document_archive_use"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0166_course_offers"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0165_course_delivery_mode"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0167_course_places"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0166_course_offers"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0168_reading_archive"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0167_course_places"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0169_board_minimum_floor"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0168_reading_archive"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0170_board_vacancy_recovery"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0169_board_minimum_floor"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0171_second_step"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0170_board_vacancy_recovery"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0172_founding_answers"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0171_second_step"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0173_vote_results_by_reference"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0172_founding_answers"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0174_publisher_and_education_evidence_by_reference"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0173_vote_results_by_reference"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0175_discussion_text_fingerprint_keys"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0174_publisher_and_education_evidence_by_reference"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0176_library_version_digest_keys"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0175_discussion_text_fingerprint_keys"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0177_apply_link_replacement"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0176_library_version_digest_keys"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0179_root_founding_by_an_existing_account"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0177_apply_link_replacement"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0180_root_founding_with_no_successor_named"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0179_root_founding_by_an_existing_account"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0184_election_term_notice_and_citation"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0180_root_founding_with_no_successor_named"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0186_constitution_templates"] = {
    **MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0184_election_term_notice_and_citation"], "core_constitutiontemplate": 1,
}
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0187_constitution_import"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0186_constitution_templates"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0188_own_document_origin"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0187_constitution_import"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0190_board_seat_offer"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0188_own_document_origin"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0191_first_law_by_one_vote"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0190_board_seat_offer"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0193_election_second_and_nomination_days"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0191_first_law_by_one_vote"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0194_board_smallest_size"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0193_election_second_and_nomination_days"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0195_office_holder_record"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0194_board_smallest_size"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0196_service_projects"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0195_office_holder_record"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0199_one_vote_one_change"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0196_service_projects"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0200_board_smallest_at_every_decision"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0199_one_vote_one_change"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0203_agreed_resolution"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0200_board_smallest_at_every_decision"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0204_service_project_correct_and_stop"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0203_agreed_resolution"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0205_intevias_own_circles_can_open"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0204_service_project_correct_and_stop"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0206_voting_rule_choice"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0204_service_project_correct_and_stop"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0207_board_corrects_its_own_copied_number"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0206_voting_rule_choice"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0219_quorum_number_or_share"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0207_board_corrects_its_own_copied_number"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0220_voting_rule_choice_rounding"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0219_quorum_number_or_share"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0234_voting_rule_check"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0220_voting_rule_choice_rounding"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0240_what_the_board_was_asked_to_confirm"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0234_voting_rule_check"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0241_own_quorum_and_withdrawn_offer"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0240_what_the_board_was_asked_to_confirm"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0242_root_founding_joined_to_a_pinned_instruction"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0241_own_quorum_and_withdrawn_offer"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0243_the_pcs_founding_instruction_pinned"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0242_root_founding_joined_to_a_pinned_instruction"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0244_one_act_goes_by_one_reading_of_the_clock"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0243_the_pcs_founding_instruction_pinned"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0245_an_act_stays_valid_at_commit"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0244_one_act_goes_by_one_reading_of_the_clock"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0245_an_act_stays_valid_at_commit"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0253_the_boards_coordinator"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0254_any_trustee_opens_an_election"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0253_the_boards_coordinator"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0255_a_nominees_acceptance_makes_the_office_record"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0254_any_trustee_opens_an_election"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0257_one_boards_coordinator_and_one_election"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0255_a_nominees_acceptance_makes_the_office_record"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0258_two_answers_two_people"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0257_one_boards_coordinator_and_one_election"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0259_the_board_has_one_acting_coordinator"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0258_two_answers_two_people"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0260_support_requests"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0259_the_board_has_one_acting_coordinator"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0261_support_spells"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0260_support_requests"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0262_support_about_record"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0261_support_spells"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0263_support_removal_requests"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0262_support_about_record"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0264_topic_title_fingerprint_keys"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0263_support_removal_requests"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0265_removal_steps"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0264_topic_title_fingerprint_keys"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0266_kept_names_and_removed_texts"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0265_removal_steps"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0267_a_removed_text_can_be_emptied"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0266_kept_names_and_removed_texts"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0268_name_off_danger"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0267_a_removed_text_can_be_emptied"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0269_let_support_look"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0268_name_off_danger"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0270_removal_post_opened"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0269_let_support_look"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0271_a_flag_about_a_law"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0270_removal_post_opened"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0276_what_a_removal_closed"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0271_a_flag_about_a_law"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0279_the_count_of_removals"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0276_what_a_removal_closed"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0301_a_private_page_with_the_decision"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0279_the_count_of_removals"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0320_nomination_and_answer_history"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0301_a_private_page_with_the_decision"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0280_a_number_that_cannot_be_right"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0320_nomination_and_answer_history"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0281_every_page_of_a_clause"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0280_a_number_that_cannot_be_right"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0282_what_the_founder_did_to_a_clause"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0281_every_page_of_a_clause"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0283_why_a_number_is_not_offered"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0282_what_the_founder_did_to_a_clause"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0284_a_clause_can_be_read_again"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0283_why_a_number_is_not_offered"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0300_what_a_casting_vote_means"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0284_a_clause_can_be_read_again"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0285_an_answer_and_the_words_it_was_given_to"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0300_what_a_casting_vote_means"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0302_are_you_yourself_on_that_board"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0285_an_answer_and_the_words_it_was_given_to"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0303_the_organisation_coordinator_opens_the_board"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0302_are_you_yourself_on_that_board"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0304_the_organisation_coordinator_asks_the_board"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0303_the_organisation_coordinator_opens_the_board"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0305_the_test_sites_founding_instruction_pinned"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0304_the_organisation_coordinator_asks_the_board"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0306_the_charters_version_1_1_pinned"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0305_the_test_sites_founding_instruction_pinned"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0330_board_discussion_count"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0306_the_charters_version_1_1_pinned"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0331_board_discussion_floors"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0330_board_discussion_count"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0332_board_clarity_questions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0331_board_discussion_floors"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0334_the_website_may_run_its_functions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0332_board_clarity_questions"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0333_apply_welcome"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0334_the_website_may_run_its_functions"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0336_discussion_body_grammar"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0333_apply_welcome"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0341_chair_appointment_vote"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0336_discussion_body_grammar"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0344_privacy_coordinator_office"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0341_chair_appointment_vote"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0345_privacy_appointment_consent"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0344_privacy_coordinator_office"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0346_board_outside"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0345_privacy_appointment_consent"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0347_board_meeting_only"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0346_board_outside"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0348_the_alpha_production_sites_founding_instruction_pinned"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0347_board_meeting_only"])
for _meeting_head in ("0349_meeting_rules", "0350_board_meeting_called", "0351_board_meeting_presence", "0352_meeting_choice", "0353_meeting_departures", "0354_meeting_entry", "0355_meeting_clarity", "0356_meeting_open", "0357_meeting_count", "0359_application_emails", "0360_meeting_casting"):
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD[_meeting_head] = dict(
        MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0348_the_alpha_production_sites_founding_instruction_pinned"])

for _circle_head in ('0361_coordinator_claims_and_declined_offers', '0362_circle_office_set_aside', '0363_a_circle_with_a_task_finds_its_coordinator', '0364_when_a_nomination_ended', '0365_an_ended_nomination_appoints_nobody', '0366_edit_a_scheduled_class', '0367_meeting_return', '0370_teaching_continues_at_board_activation', '0371_discussion_save', '0372_from_a_decision_to_the_work', '0373_collective_voice', '0375_collective_voice_part_2', '0376_home_notice', '0390_meeting_agenda', '0391_agenda_request_source', '0392_collective_voice_ilc', '0393_home_office_proofs', '0394_objective_work'):
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD[_circle_head] = dict(MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0359_application_emails"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0395_library_public_documents"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0394_objective_work"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0396_circle_event"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0395_library_public_documents"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0397_person_hours"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0396_circle_event"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0398_event_series"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0397_person_hours"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0399_event_choices"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0398_event_series"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0400_platform_announcements"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0399_event_choices"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0401_event_guests"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0400_platform_announcements"])

# The seventh landing, joined into one line (direction 771).
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0402_board_seal"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0401_event_guests"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0403_sealed_versions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0402_board_seal"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0404_document_office"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0403_sealed_versions"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0405_sealed_motion"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0404_document_office"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0406_sealed_record"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0405_sealed_motion"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0410_waiting_email"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0406_sealed_record"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0411_waiting_email_sending"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0410_waiting_email"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0420_confirm_the_imported_constitution"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0411_waiting_email_sending"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0421_essential_answers"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0420_confirm_the_imported_constitution"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0422_casting_scope"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0421_essential_answers"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0423_rules_named_in_the_motion"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0422_casting_scope"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0430_circle_requests"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0423_rules_named_in_the_motion"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0431_circle_requests_policy"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0430_circle_requests"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0440_release_day"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0431_circle_requests_policy"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0450_the_switch_trims_as_the_page_does"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0440_release_day"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0451_the_coordinator_asks_about_the_rules_too"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0450_the_switch_trims_as_the_page_does"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0452_the_switch_follows_where_the_casting_vote_holds"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0451_the_coordinator_asks_about_the_rules_too"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0453_require_every_casting_answer"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0452_the_switch_follows_where_the_casting_vote_holds"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0460_a_seat_that_has_ended"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0453_require_every_casting_answer"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0480_who_decides_guiding_intentions"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0460_a_seat_that_has_ended"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0490_what_changed_in_a_document"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0480_who_decides_guiding_intentions"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0500_who_looks_after_a_document"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0490_what_changed_in_a_document"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0501_a_request_to_hand_a_document_over"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0500_who_looks_after_a_document"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0520_what_a_topic_is_about"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0501_a_request_to_hand_a_document_over"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0530_a_restored_database_may_open"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0520_what_a_topic_is_about"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0531_only_the_login_of_one_run_writes_an_opening"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0530_a_restored_database_may_open"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0560_the_boards_voting_policy_text_and_draft"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0531_only_the_login_of_one_run_writes_an_opening"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0561_the_voting_policy_as_the_counts_own_rules"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0560_the_boards_voting_policy_text_and_draft"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0580_board_meetings_are_finished"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0561_the_voting_policy_as_the_counts_own_rules"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0600_members_discussion"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0580_board_meetings_are_finished"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0620_an_office_by_the_boards_vote"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0600_members_discussion"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0621_the_board_decides_care"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0620_an_office_by_the_boards_vote"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0630_clarity_is_extended_once"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0621_the_board_decides_care"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0650_the_boards_voting_policy_counts"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0630_clarity_is_extended_once"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0651_the_boards_voting_policy_is_sent"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0650_the_boards_voting_policy_counts"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0670_document_listing"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0651_the_boards_voting_policy_is_sent"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0690_cancelled_event_email"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0670_document_listing"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0710_service_activity_plan"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0690_cancelled_event_email"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0730_demonstration"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0710_service_activity_plan"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0731_demonstration_second"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0730_demonstration"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0732_demonstration_rule_effect"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0731_demonstration_second"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0733_demonstration_privacy"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0732_demonstration_rule_effect"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0734_demonstration_learning"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0733_demonstration_privacy"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0735_demonstration_wait"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0734_demonstration_learning"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0736_demonstration_consent"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0735_demonstration_wait"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0737_demonstration_words"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0736_demonstration_consent"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0750_public_courses"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0737_demonstration_words"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0751_public_course_progress"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0750_public_courses"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0752_public_course_demo_steps"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0751_public_course_progress"])

MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0753_public_course_step_names"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0752_public_course_demo_steps"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0754_public_course_begin_again"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0753_public_course_step_names"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0770_care_at_meetings"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0754_public_course_begin_again"])
MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0771_public_project_start"] = dict(
    MIGRATION_SEED_ROW_COUNTS_BY_HEAD["0770_care_at_meetings"])



REQUIRED_TRIGGER_COUNT = {"0022_s015_governed_chain_contract": 322, "0023_s015_canonical_form_s015f4": 322,
                          "0024_s015_compact_commitment_preimages": 322, "0025_s015_application_routes": 354,
                          "0026_s015_application_admission_time": 354,
                          "0027_s015_application_authority_lineage": 354,
                          "0028_s015_application_lineage_chain": 377,
                          "0029_s015_application_gateway": 390,
                          "0030_s015_automatic_application": 392,
                          "0031_s1fu_admission_actor_requirement": 393,
                          "0032_s015_register_cleanup_nonblocking": 393,
                          "0033_s015_application_authority": 395,
                          "0034_s015_authority_decisions": 398,
                          "0035_s015_role_chain_actor_capacity": 398,
                          "0036_s2b_role_attribution_guards": 401,
                          "0037_s2b_office_appointment_consent": 405,
                          "0038_s2b_coordinator_nomination_policy": 405,
                          "0039_s2b_role_suspension_settings": 405,
                          "0040_s2b_role_actor_nullable_state": 405,
                          "0041_r4s2_assign_current_membership": 406,
                          "0042_sb1_founding_terms_phases": 418,
                          "0043_p1_governed_registration": 429,
                          "0044_sb2_birthing_snapshot": 433,
                          "0045_sbg_governance_formation": 458,
                          "0046_se_entitlement_foundation": 470,
                          "0047_sek1_platform_rule_statement_start": 470,
                          "0048_se_entitlement_granted_event_guard": 471,
                          "0049_h100_command_intake": 475,
                          "0050_clk_mono_1_cache_coordinate_detail": 475,
                          "0051_sr_role_definitions": 483,
                          "0052_sr_office_guard_widening": 483,
                          "0053_sr_office_safeguards": 483,
                          "0054_c1b_relationships": 483,
                          "0055_c2_coverage": 498,
                          "0056_c3_authority_lifecycle": 503,
                          "0057_shared_event_append": 503,
                          "0058_circle_creation_writer": 503,
                          "0059_operating_circles": 507,
                          "0060_circle_coordinators": 510,
                          "0061_circle_qualified_activation": 514,  # three G4 guards plus composition on final place ending
                          "0062_root_genesis": 524,
                          "0063_root_circles": 530,
                          "0064_root_publication_declaration": 533,
                          "0065_root_continuity": 548,
                          "0066_law_records": 568,
                          "0067_law_acts": 579,
                          "0068_library_laws_read": 579,
                          "0069_library_policy_publication": 596,
                          "0070_law_route_parameter_qualification": 596,
                          "0071_guiding_intentions": 613,
                          "0072_discussion_boards": 630,
                          "0073_discussion_posts": 651,
                          "0074_cq_clarity": 660, "0075_cq_decisions": 663, "0076_cq_authority": 664,
                          "0077_cq_settings_authority": 664,
                          "0078_cq_circle_reporting": 664, "0079_elect_and_seat": 669,
                          "0080_elect_authority_and_vacancy": 680, "0081_hard_voting_authority": 680,
                          "0082_elect_term_continuity": 680, "0083_elect_board_continuity": 681,
                          "0086_board_continuity": 703,  # Three cause guards and one activation trigger.
                          "0087_members_stand_down": 703,  # Three cause guards and one activation trigger.
                          "0088_constitutional_board_makeup": 703,  # No change to triggers.
                          "0089_members_restore_board": 708,  # Five restoration/seat/receipt triggers.
                          "0090_stand_down_supersession": 708,  # P4c retains the trigger inventory.
                          "0091_te_engine_storage": 716,  # Receipt input, immutability and truncate guard; pace input; origin input, completion at commit, immutability and truncate guard.
                          "0092_te_elect_joins": 719,  # Three origin triggers: the office state events, the coverage assessments, the vacancies.
                          "0093_te_cq_joins": 720,  # One origin trigger, on the CQ acts.
                          "0094_te_committee": 725,  # The dated-end marker: input guard, immutability, truncate guard, refresh source, origin.
                          "0095_te_c2_join": 726,  # One origin trigger, on the LO's own events.
                          "0096_intevia_clock": 726,  # The INTEVIA Clock's three faces: no trigger added or removed.
                          "0097_clock_storage_0021_0049": 726,  # Function text only: no trigger added or removed.
                          "0098_clock_storage_0050_0058": 726,  # Function text only: no trigger added or removed.
                          "0099_clock_storage_0059_0072": 726,  # Function text only: no trigger added or removed.
                          "0100_clock_storage_0073_0080": 726,  # Function text only: no trigger added or removed.
                          "0101_clock_storage_0081_0087": 726,  # Function text only: no trigger added or removed.
                          "0102_clock_storage_0088_0095": 726,  # Function text only: no trigger added or removed.
                          "0104_clock_automatic_time_fields": 726,  # Recorded model state only: no trigger added or removed.
                          "0105_circle_vacancy_episode": 726,
                          "0106_circle_vacancy_records": 727,  # Circle event origin trigger.
                          "0107_committee_circle_dormancy": 727,
                          "0108_circle_reseat": 727,
                          "0109_committee_chair_reservation": 727,
                          "0111_care_office_record": 737,  # Five guards on each CARE detail/event pair.
                          "0112_identity_colour_mode": 737,  # One Identity column and CHECK; no trigger or seed change.
                          "0113_care_system_account": 738,  # 737 plus the membership subject BEFORE INSERT guard.
                          "0114_alpha_treasurer_board_clause": 738,  # Function body only.
                          "0115_suggestion_preparer": 738,  # Same trigger inventory after the cq_source swap.
                          "0116_clarity_full_participation": 739,  # cq_br2_confirm.
                          "0117_board_chair_commands": 739,  # Function body only.
                          "0118_author_clarity_and_conflict": 739,  # Five function bodies only.
                          "0119_board_discussion_read_audience": 739,  # Two helpers and one function body only.
                          # C1-500 net application triggers over 0119, by migration:
                          # 0121 +3, 0122 +8, 0123 +4, 0124 +4, 0125 -2, 0127 +6,
                          # 0128 +5, 0131 +2, 0133 +8, 0135 +3, 0138 +5.
                          # 0139 +3: validate the offer, append its edit, verify the pair at commit.
                          "0139_care_offer_uptake": 788,
                          "0142_release_c500_settlement": 788,  # Function body only.
                          "0151_application_notice_presentation": 802,  # One presentation receipt guard.
                          # library_document_home_guard
                          # library_document_no_truncate
                          # library_document_detail_guard
                          # library_document_version_no_truncate
                          # library_document_text_guard
                          # library_document_home_complete
                          # library_document_version_complete
                          "0152_library_documents": 809,  # 802 + seven Library document triggers.
                          # z_lib_document_policy_kind
                          # z_lib_document_law_kind
                          # lib_document_claim_input
                          # lib_document_claim_immutable
                          # s015_lib_document_claim_no_truncate
                          # lib_document_claim_commit
                          # lib_document_fact_input
                          # lib_document_fact_immutable
                          # s015_lib_document_fact_no_truncate
                          # lib_document_fact_commit
                          # lib_document_transition_input
                          # lib_document_transition_commit
                          "0156_library_publication_numbers": 822,  # Reuses the claim trigger.
                          "0157_library_reading_list_and_study_notes": 834,  # Twelve personal Library guards.
                          "0158_se_entitlement_election_shape": 834,  # Check constraint only.
                          "0159_education_curriculum": 861,  # 14 history guards, six original checks, six deletion checks, one detail check.
                          "0160_education_sessions": 890,  # 16 history guards and 13 input, completeness and erasure checks.
                          "0161_circle_course_visibility": 890,  # Functions, two CHECK constraints and a partial unique index. No new triggers.
                          "0162_education_questions": 891,
                          "0320_nomination_and_answer_history": 935,  # One election check and one keeper of earlier answers; one empty table.
                          "0302_are_you_yourself_on_that_board": 935,  # One column of plain data, no trigger DDL.
                          "0303_the_organisation_coordinator_opens_the_board": 935,  # One function, two rules edited, no trigger DDL.
                          "0304_the_organisation_coordinator_asks_the_board": 935,  # Eleven functions, five rules edited, one empty column, no trigger DDL.
                          "0305_the_test_sites_founding_instruction_pinned": 935,  # One rule edit, no trigger DDL.
                          "0306_the_charters_version_1_1_pinned": 935,  # One rule edit, no trigger DDL.
                          "0330_board_discussion_count": 935,  # Functions and rule edits, no trigger DDL.
                          "0331_board_discussion_floors": 935,  # Functions and rule edits, no trigger DDL.
                          "0332_board_clarity_questions": 935,  # Functions and rule edits, no trigger DDL.
                          "0334_the_website_may_run_its_functions": 935,  # Rights on six functions, no trigger DDL.
                          "0333_apply_welcome": 935,  # One ordinary table; no trigger or seed row. It follows 0334.
                          "0336_discussion_body_grammar": 935,  # One check on a table, no trigger DDL.
                          "0341_chair_appointment_vote": 944,  # Nine triggers: seven on two empty tables, one on the Board's posts, one on its votes.
                          "0344_privacy_coordinator_office": 952,  # Eight triggers: six on two empty tables, one on accounts, one on ends of membership.
                          "0345_privacy_appointment_consent": 953,  # One trigger on the office's acts.
                          "0346_board_outside": 953,  # One check on a table and one rule, no trigger DDL.
                          "0348_the_alpha_production_sites_founding_instruction_pinned": 953,  # One rule edit; no trigger or seed row.
                          "0349_meeting_rules": 955,  # Two triggers: one on each of two empty tables.
                          "0350_board_meeting_called": 957,  # Two triggers: one on an empty table, one on Events.
                          "0351_board_meeting_presence": 959,  # Two triggers: one on each of two empty tables.
                          "0352_meeting_choice": 962,  # Three triggers: one on each of three empty tables.
                          "0353_meeting_departures": 968,  # core_meetingdeparture
                          "0354_meeting_entry": 970,  # core_meetingmotion
                          "0355_meeting_clarity": 970,
                          "0356_meeting_open": 970,
                          "0357_meeting_count": 970,
                          "0359_application_emails": 971,  # One trigger on the application's path.
                          "0360_meeting_casting": 971,
                          "0361_coordinator_claims_and_declined_offers": 971,  # No new triggers or seed rows.
                          "0362_circle_office_set_aside": 971,  # No new triggers or seed rows.
                          "0363_a_circle_with_a_task_finds_its_coordinator": 971,  # No new triggers or seed rows.
                          "0364_when_a_nomination_ended": 971,  # No new triggers or seed rows.
                          "0366_edit_a_scheduled_class": 971,  # One ordinary table and two guard edits.
                          "0367_meeting_return": 971,
                          "0365_an_ended_nomination_appoints_nobody": 971,  # No new triggers or seed rows.
                          "0370_teaching_continues_at_board_activation": 971,  # Read rule only.
                          "0371_discussion_save": 971,  # Read rules and one index.
                          "0372_from_a_decision_to_the_work": 972,  # One check on work made from a decision.
                          "0373_collective_voice": 975,  # core_decisionreasons, core_decisionreasonsline, core_ballotthought.
                          "0375_collective_voice_part_2": 978,  # core_ballottick, core_decisiontally, core_decisionraise.
                          "0376_home_notice": 978,  # Ordinary notices, no trigger.
                          "0390_meeting_agenda": 979,  # Three tables, one item closure/binding guard.
                          "0391_agenda_request_source": 979,  # One column of plain data, no trigger DDL.
                          "0392_collective_voice_ilc": 981,  # Version completion and review date.
                          "0395_library_public_documents": 986,  # Three switch record guards.
                          "0396_circle_event": 986,
                          "0397_person_hours": 986,
                          "0398_event_series": 986,
                          "0399_event_choices": 986,
                          "0400_platform_announcements": 991,
                          "0401_event_guests": 991,
                          "0402_board_seal": 993,  # core_boardseal: its rows stay, and no truncate.
                          "0403_sealed_versions": 995,  # core_sealedversion: its rows stay, and no truncate.
                          "0404_document_office": 995,  # Two function bodies and one column, no trigger.
                          "0405_sealed_motion": 998,  # core_sealedmotion, and the guard of an answer on core_cqact.
                          "0406_sealed_record": 1007,  # core_sealednote, and the fixed words on seven tables.
                          "0410_waiting_email": 1007,  # One table of plain data, no trigger.
                          "0411_waiting_email_sending": 1007,  # Two tables and four columns of plain data, no trigger.
                          "0420_confirm_the_imported_constitution": 1007,  # One rule edit, no trigger.
                          "0421_essential_answers": 1007,  # One constraint and one function body, no trigger.
                          "0422_casting_scope": 1007,  # One function body.
                          "0423_rules_named_in_the_motion": 1009,  # core_rulecheckitem: its rows stay, and no truncate.
                          "0430_circle_requests": 1009,  # Two readers, and the rules that learn one act. No trigger.
                          "0431_circle_requests_policy": 1009,  # Functions, and one operation more on the vote chain. No trigger.
                          "0440_release_day": 1009,  # One table of plain data, no trigger.
                          "0450_the_switch_trims_as_the_page_does": 1009,  # One function body.
                          "0451_the_coordinator_asks_about_the_rules_too": 1009,  # One function body.
                          "0452_the_switch_follows_where_the_casting_vote_holds": 1009,  # One function body.
                          "0453_require_every_casting_answer": 1009,  # One function body.
                          "0460_a_seat_that_has_ended": 1009,  # One function body.
                          "0480_who_decides_guiding_intentions": 1009,  # One new function and two function bodies. No trigger.
                          "0490_what_changed_in_a_document": 1009,  # One table of plain data, no trigger.
                          "0500_who_looks_after_a_document": 1011,  # The choice is checked as it is written, and never changed.
                          "0501_a_request_to_hand_a_document_over": 1013,  # A request is checked, and ends with a membership.
                          "0520_what_a_topic_is_about": 1013,  # One table of plain data beside the Topic, no trigger.
                          # The opening of a restored database: checked as it is written, never changed, never emptied.
                          "0530_a_restored_database_may_open": 1016,
                          "0531_only_the_login_of_one_run_writes_an_opening": 1017,  # Who may write an opening.
                          "0560_the_boards_voting_policy_text_and_draft": 1021,  # A kept text: written, kept, no truncate. A draft: checked.
                          "0561_the_voting_policy_as_the_counts_own_rules": 1021,  # One function. No trigger.
                          "0580_board_meetings_are_finished": 1021,  # Two new functions and two function bodies. No trigger.
                          "0600_members_discussion": 1021,  # Function only.
                          "0620_an_office_by_the_boards_vote": 1021,  # Two functions, and one kind more that a vote can decide. No trigger.
                          "0621_the_board_decides_care": 1021,  # Functions, and an entry that may rest on a vote. No trigger.
                          "0630_clarity_is_extended_once": 1021,  # One function body. No trigger.
                          "0650_the_boards_voting_policy_counts": 1021,  # Function only.
                          "0651_the_boards_voting_policy_is_sent": 1021,  # One column of plain data and one function body. No trigger.
                          "0670_document_listing": 1024,  # Listing input, immutability and no truncate.
                          "0690_cancelled_event_email": 1024,  # Two tables of plain data, no trigger.
                          "0710_service_activity_plan": 1024,  # Nullable dates and check, no trigger.
                          "0730_demonstration": 1046,  # 14 explicit triggers and 8 boundary triggers (loop).
                          "0731_demonstration_second": 1046,  # Function replacements only.
                          "0732_demonstration_rule_effect": 1046,  # Function replacement only.
                          "0733_demonstration_privacy": 1052,  # 4 outside guards (loop), account close and notice.
                          "0734_demonstration_learning": 1052,  # Plain preference table; no trigger.
                          "0735_demonstration_wait": 1055,  # Fixed wait, authorisation and paired receipt.
                          "0736_demonstration_consent": 1055,
                          "0737_demonstration_words": 1056,
                          "0750_public_courses": 1058,  # Offer and taking guards.
                          "0751_public_course_progress": 1059,  # Progress guard, taking function replaced.
                          "0752_public_course_demo_steps": 1062,  # 2 release locks and 1 lesson guard; progress function replaced.
                          "0753_public_course_step_names": 1062,  # Canonical names already installed in 0752.
                          "0754_public_course_begin_again": 1062,
                          "0770_care_at_meetings": 1062,  # One new function and two function bodies. No trigger.
                          "0771_public_project_start": 1062,  # Replace the project witness only.
                          "0393_home_office_proofs": 981,  # Office function bodies only.
                          "0394_objective_work": 983,  # Two records that stay.
                          "0347_board_meeting_only": 953,  # One function and two rule edits, no trigger DDL.
                          "0285_an_answer_and_the_words_it_was_given_to": 935,  # Three columns of plain data, no trigger DDL.
                          "0300_what_a_casting_vote_means": 935,  # One column of plain data, no trigger DDL.
                          "0284_a_clause_can_be_read_again": 935,  # One column of plain data and one default, no trigger DDL.
                          "0283_why_a_number_is_not_offered": 935,  # One column of plain data, no trigger DDL.
                          "0282_what_the_founder_did_to_a_clause": 935,  # Two columns of plain data, no trigger DDL.
                          "0281_every_page_of_a_clause": 935,  # Two columns of plain data, no trigger DDL.
                          "0280_a_number_that_cannot_be_right": 935,  # One column of plain data, no trigger DDL.
                          "0301_a_private_page_with_the_decision": 933,  # One ordinary table; no trigger or seed row.
                          "0279_the_count_of_removals": 933,  # Three triggers: a row is checked when it is written, never changed or deleted, and the table never emptied.
                          "0276_what_a_removal_closed": 930,  # Two ordinary tables; no trigger or seed row.
                          "0271_a_flag_about_a_law": 930,  # One ordinary table and one choice; no trigger or seed row.
                          "0270_removal_post_opened": 930,  # One ordinary table; no trigger or seed row.
                          "0269_let_support_look": 930,  # Two ordinary tables; no trigger or seed row.
                          "0268_name_off_danger": 930,  # One choice added to a column; no table, trigger or seed row.
                          "0267_a_removed_text_can_be_emptied": 930,  # One column, one function, two triggers replaced under their own names.
                          "0266_kept_names_and_removed_texts": 930,  # Three tables of plain data, no function and no trigger DDL.
                          "0265_removal_steps": 930,  # Two tables of plain data, no function and no trigger DDL.
                          "0264_topic_title_fingerprint_keys": 930,  # One empty column and three function edits.
                          "0263_support_removal_requests": 930,  # Choices and one blank allowed; no trigger DDL.
                          "0262_support_about_record": 930,  # One plain column, no function and no trigger DDL.
                          "0261_support_spells": 930,  # One empty table of plain data, no function and no trigger DDL.
                          "0260_support_requests": 930,  # Five empty tables of plain data, no function and no trigger DDL.
                          "0259_the_board_has_one_acting_coordinator": 930,  # Three new functions and two function edits; no table, trigger or seed row.
                          "0258_two_answers_two_people": 930,  # Columns and checks of one plain table; no trigger or seed row.
                          "0257_one_boards_coordinator_and_one_election": 930,  # Two functions' text; no table, trigger or seed row.
                          "0255_a_nominees_acceptance_makes_the_office_record": 930,  # Three functions' text; no table, trigger or seed row.
                          "0254_any_trustee_opens_an_election": 930,  # Two functions' text; no table, trigger or seed row.
                          "0253_the_boards_coordinator": 930,  # One function's text; no table, trigger or seed row.
                          "0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one": 930,  # Two function edits, no trigger DDL.
                          "0245_an_act_stays_valid_at_commit": 930,  # Two function edits, no trigger DDL.
                          "0244_one_act_goes_by_one_reading_of_the_clock": 930,  # One new function and six function edits, no trigger DDL.
                          "0243_the_pcs_founding_instruction_pinned": 930,  # One function edit, no trigger DDL.
                          "0242_root_founding_joined_to_a_pinned_instruction": 930,  # One new function and one function edit, no trigger DDL.
                          "0241_own_quorum_and_withdrawn_offer": 930,  # One column of plain data and two function edits, no trigger DDL.
                          "0240_what_the_board_was_asked_to_confirm": 930,  # 0240 adds one ordinary table; no trigger or seed row
                          "0234_voting_rule_check": 930,  # One empty table of plain data and two CHECK constraints, no trigger DDL.
                          "0220_voting_rule_choice_rounding": 930,  # One column of plain data and one CHECK constraint, no trigger DDL.
                          "0219_quorum_number_or_share": 930,  # Two function edits, no trigger DDL.
                          "0207_board_corrects_its_own_copied_number": 930,  # One table of plain data, one new function and three function edits, no trigger DDL.
                          "0206_voting_rule_choice": 930,  # One empty table of plain data, no function and no trigger DDL.
                          "0205_intevias_own_circles_can_open": 930,  # One function edit, no trigger DDL.
                          "0204_service_project_correct_and_stop": 930,  # Three columns and two CHECK constraints, no trigger DDL.
                          "0203_agreed_resolution": 930,  # Two columns and one CHECK constraint, no trigger DDL.
                          "0200_board_smallest_at_every_decision": 930,  # One function edit, no trigger DDL.
                          "0199_one_vote_one_change": 930,  # Two partial unique indexes, no trigger DDL.
                          "0196_service_projects": 930,  # Two empty tables of Service Projects, no trigger DDL.
                          "0195_office_holder_record": 930,  # One empty table of plain data, no function and no trigger DDL.
                          "0194_board_smallest_size": 930,  # One empty table, three functions and one function edit, no trigger DDL.
                          "0193_election_second_and_nomination_days": 930,  # Function edits and one check constraint, no trigger DDL.
                          "0191_first_law_by_one_vote": 930,  # One empty table and one function edit, no trigger DDL.
                          "0190_board_seat_offer": 930,  # One empty table of seat offers, no trigger DDL.
                          "0188_own_document_origin": 930,  # One column and one function edit, no trigger DDL.
                          "0187_constitution_import": 930,  # Four empty tables, no trigger DDL.
                          "0186_constitution_templates": 930,  # One table with one seeded row, no trigger DDL.
                          "0184_election_term_notice_and_citation": 930,  # Function edits only.
                          "0180_root_founding_with_no_successor_named": 930,  # One column made optional and two function edits.
                          "0179_root_founding_by_an_existing_account": 930,  # One function edit only.
                          "0177_apply_link_replacement": 930,  # One empty table of link replacements, no trigger DDL.
                          "0176_library_version_digest_keys": 930,  # One empty column and one function edit.
                          "0175_discussion_text_fingerprint_keys": 930,  # One empty column, one function, three function edits.
                          "0174_publisher_and_education_evidence_by_reference": 930,  # Two function edits only.
                          "0173_vote_results_by_reference": 930,  # One function edit only.
                          "0172_founding_answers": 930,  # One empty table of kept answers, no trigger DDL.
                          "0171_second_step": 930,  # Two empty credential tables, no trigger DDL.
                          "0170_board_vacancy_recovery": 930,  # Two function replacements only.
                          "0169_board_minimum_floor": 930,  # Replace only the Board makeup function.
                          "0168_reading_archive": 930,  # Replace one reason function only.
                          "0167_course_places": 930,  # Run, class and class truncate protection.
                          "0166_course_offers": 927,  # Five history barriers, four act guards and pinned acceptance.
                          "0165_course_delivery_mode": 917,  # Two nullable columns only.
                          "0164_document_archive_use": 917,  # Four archive/use triggers and eight decision guards.
                          "0163_scheduled_course_enrolment": 905,  # 891 + 6 row + 6 truncate + 2 deferred
                          "0155_library_document_public_sharing": 822,  # Also check saved claims at publication.
                          "0154_library_document_declarations": 821,  # Reuses the document guards.
                          "0153_library_document_publication": 821,  # 809 + 12 document triggers.
                          "0150_application_notice_delivery": 801,  # Dispatch guard and delivery marker.
                          "0149_application_notice_recipients": 799,  # Event producer and recipient write guard.
                          "0148_application_claim_period": 797,  # 794 + settings version, effect and assignment deadline.
                          "0147_application_reason_quota": 794,  # Written question on effect and reason on insert.
                          "0146_special_circle_opening": 792,  # Fourteen body swaps and seventeen helpers, no trigger DDL.
                          "0145_circle_join_message": 792,  # Private request text at insert only.
                          "0144_circle_short_labels": 791,  # Anchor, description and root batch guards.
                          "0143_bound_committee_refresh": 788,  # Replace cmt_drain's body only.
                          "0141_vote_result_incident": 788,  # Operational Django table; no application trigger.
                          "0140_late_payment_restart": 788,  # The new foreign key adds only internal triggers.
                          "0110_discussion_office_link": 727,  # FK triggers are internal; the two posting functions keep their OIDs.
                          "0103_clock_storage_column_defaults": 726,  # Column defaults only: no trigger added or removed.
                          "0085_board_voting": 699,  # No trigger added or removed.
                          "0084_committee_mandates": 699}  # 681 at 0083 + 8 sources, 3 batch, 1 custody effect, 6 record guards
# Non-core contributions, keyed by exact (app_label, migration_name).
# email_foundation/0001_initial creates ema_template_immutable (UPDATE/DELETE)
# and ema_template_truncate_immutable (TRUNCATE), both on
# email_foundation_templateversion. Reverse drops both with the table. [D]
NON_CORE_TRIGGER_DELTAS = {
    ("email_foundation", "0001_initial"): 2,
}
EXPECTED_HEAD_ENV = "VERIFICATION_EXPECTED_CORE_HEAD"
OBSERVATION_KEYS = ("sequence_discipline", "intevia_clock_counter")
# The INTEVIA Clock's counter (intevia_test_clock, migration 0001) is a sequence that no table
# column owns, so sequence discipline does not see it. It is observed on its own: at every
# checkpoint it must be at zero and configured as the migration wrote it.
CLOCK_COUNTER = "intevia_test_clock_offset_us"
# The test-only app whose migration installs the counter. A database whose ledger records it must hold the counter.
CLOCK_APP = "intevia_test_clock"
CLOCK_COUNTER_CONFIGURATION = {"increment": 1, "minimum": 0, "maximum": 9007199254740991, "start": 0,
                               "cycle": False, "cache": 1, "owned_by_a_column": False}


def _rows(sql, params=None, conn=None):
    active_connection = conn if conn is not None else connection
    with active_connection.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(r) for r in cursor.fetchall()]


def clock_counter_observation(conn=None):
    """Observe the INTEVIA Clock's counter without advancing it. None where the database has no counter."""
    rows = _rows(
        """SELECT sequence.seqincrement, sequence.seqmin, sequence.seqmax, sequence.seqstart,
                  sequence.seqcycle, sequence.seqcache,
                  EXISTS (SELECT 1 FROM pg_depend dependency
                           WHERE dependency.objid = relation.oid AND dependency.classid = 'pg_class'::regclass
                             AND dependency.deptype IN ('a', 'i'))
           FROM pg_class relation
           JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
           JOIN pg_sequence sequence ON sequence.seqrelid = relation.oid
           WHERE namespace.nspname = current_schema() AND relation.relname = %s""",
        [CLOCK_COUNTER], conn=conn)
    if not rows:
        return None
    increment, minimum, maximum, start, cycle, cache, owned = rows[0]
    last_value, is_called = _rows('SELECT last_value, is_called FROM "%s"' % CLOCK_COUNTER, conn=conn)[0]
    return {"offset_microseconds": last_value, "is_called": is_called,
            "configuration": {"increment": increment, "minimum": minimum, "maximum": maximum, "start": start,
                              "cycle": cycle, "cache": cache, "owned_by_a_column": owned}}


def clock_app_applied(migrations):
    """Whether a captured migration ledger records the INTEVIA Clock's test-only app."""
    return any(row[0] == CLOCK_APP for row in migrations)


def clock_counter_violations(observation, required):
    """The counter must be at zero and as migrated, and it must be present wherever it is required.

    required is a stated fact, given by every caller. At the first checkpoint it is whether the captured migration
    ledger records the clock's test-only app: such a database must hold the counter, and a production-shaped
    database without the app may hold none. Against a baseline it is whether the baseline held a counter.
    """
    if observation is None:
        if required is not False:
            return ["the INTEVIA Clock's counter is missing from a database that must hold it "
                    "(its migration ledger records %s, or its baseline held the counter)" % CLOCK_APP]
        return []
    violations = []
    if observation["offset_microseconds"] != 0:
        violations.append("the INTEVIA Clock's counter is at %s microseconds, not zero" % observation["offset_microseconds"])
    if observation["configuration"] != CLOCK_COUNTER_CONFIGURATION:
        violations.append("the INTEVIA Clock's counter is not configured as migrated: %s" % sorted(observation["configuration"].items()))
    return violations


def _sequence_discipline_observations(row_counts, conn=None):
    """Capture sequence configuration and next-id state without consuming values."""
    active_connection = conn if conn is not None else connection
    sequence_rows = _rows(
        """
        SELECT table_relation.relname, column_info.attname, sequence_relation.relname,
               sequence.seqincrement, sequence.seqmin, sequence.seqmax,
               sequence.seqstart, sequence.seqcycle, sequence.seqcache
        FROM pg_class sequence_relation
        JOIN pg_sequence sequence ON sequence.seqrelid = sequence_relation.oid
        JOIN pg_depend dependency
          ON dependency.objid = sequence_relation.oid
         AND dependency.classid = 'pg_class'::regclass
         AND dependency.refclassid = 'pg_class'::regclass
         AND dependency.deptype IN ('a', 'i')
        JOIN pg_class table_relation ON table_relation.oid = dependency.refobjid
        JOIN pg_attribute column_info
          ON column_info.attrelid = table_relation.oid
         AND column_info.attnum = dependency.refobjsubid
        JOIN pg_namespace namespace ON namespace.oid = table_relation.relnamespace
        WHERE namespace.nspname = current_schema()
          AND sequence_relation.relkind = 'S'
          AND table_relation.relkind IN ('r', 'p')
        ORDER BY 1, 2
        """,
        conn=active_connection,
    )
    observations = []
    quote_name = active_connection.ops.quote_name
    for (
        table,
        column,
        sequence,
        increment,
        minimum,
        maximum,
        start,
        cycle,
        cache,
    ) in sequence_rows:
        observation = {
            "table": table,
            "column": column,
            "sequence": sequence,
            "increment": increment,
            "minimum": minimum,
            "maximum": maximum,
            "start": start,
            "cycle": cycle,
            "cache": cache,
        }
        supported = (
            increment == 1
            and minimum == 1
            and start == 1
            and cycle is False
            and cache == 1
        )
        if not supported:
            observation["status"] = "UNSUPPORTED"
            observations.append(observation)
            continue

        row_count = row_counts.get(table)
        if row_count is None:
            observation["status"] = "UNOBSERVED"
            observations.append(observation)
            continue
        if row_count == 0:
            observation["status"] = "EMPTY"
            observations.append(observation)
            continue

        highest = _rows(
            "SELECT max(%s) FROM %s" % (quote_name(column), quote_name(table))
        )[0][0]
        if highest is None:
            observation["status"] = "INDETERMINATE"
            observations.append(observation)
            continue

        last_value, is_called = _rows(
            "SELECT last_value, is_called FROM %s" % quote_name(sequence)
        )[0]
        next_value = last_value + 1 if is_called else last_value
        observation.update(
            highest=highest,
            last_value=last_value,
            is_called=is_called,
            next=next_value,
        )
        if next_value > maximum:
            observation["status"] = "EXHAUSTED"
        elif next_value <= highest:
            observation["status"] = "BEHIND"
        else:
            observation["status"] = "HEALTHY"
        observations.append(observation)
    return observations


def _sequence_configuration_violation(observation):
    return (
        "REQ-S0 unsupported sequence configuration: %s "
        "(increment %s, min %s, max %s, start %s, cycle %s, cache %s)"
        % (
            observation["sequence"],
            observation["increment"],
            observation["minimum"],
            observation["maximum"],
            observation["start"],
            observation["cycle"],
            observation["cache"],
        )
    )


def _sequence_invariant_violation(observation):
    common = (
        "(sequence %s; last_value %s, is_called %s)"
        % (
            observation["sequence"],
            observation.get("last_value"),
            str(observation.get("is_called")).lower(),
        )
    )
    if observation["status"] == "EXHAUSTED":
        return (
            "REQ-S1 %s.%s counter next %s exceeds sequence maximum %s %s"
            % (
                observation["table"],
                observation["column"],
                observation["next"],
                observation["maximum"],
                common,
            )
        )
    if observation["status"] == "BEHIND":
        return (
            "REQ-S1 %s.%s counter next %s is at or behind highest row %s %s"
            % (
                observation["table"],
                observation["column"],
                observation["next"],
                observation["highest"],
                common,
            )
        )
    return (
        "REQ-S1 %s.%s invariant could not be established (%s)"
        % (
            observation["table"],
            observation["column"],
            observation["status"],
        )
    )


def expected_seed_rows():
    """Run 0003's own seed function against a stub that records what it would create."""
    recorded = []
    write_aliases = []

    class _Manager:
        def using(self, alias):
            write_aliases.append(alias)
            return self

        def get_or_create(self, **kwargs):
            defaults = kwargs.pop("defaults", {})
            recorded.append(tuple(sorted({**kwargs, **defaults}.items())))
            return None, True

    class _Model:
        objects = _Manager()

    class _Connection:
        alias = "default"

    class _SchemaEditor:
        connection = _Connection()

    class _Apps:
        def get_model(self, _app_label, _model_name):
            return _Model

    module = importlib.import_module("core.migrations.0003_seed_triad_roles")
    module.create_triad_roles(_Apps(), _SchemaEditor())
    if write_aliases != ["default"] * 3:
        raise RuntimeError("0003 seed stub did not route every write through its schema editor")
    return sorted(recorded)


def capture(conn=None):
    s = {}
    s["triggers"] = _rows(
        """SELECT c.relname, t.tgname, t.tgenabled, t.tgtype, p.proname, md5(p.prosrc)
           FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid
           WHERE n.nspname = current_schema() AND NOT t.tgisinternal ORDER BY 1, 2""", conn=conn)
    s["constraints"] = _rows(
        """SELECT c.relname, co.conname, co.contype, co.convalidated, pg_get_constraintdef(co.oid)
           FROM pg_constraint co JOIN pg_class c ON c.oid = co.conrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema() ORDER BY 1, 2""", conn=conn)
    s["ownership_grants"] = _rows(
        """SELECT 'table', c.relname, pg_get_userbyid(c.relowner), coalesce(c.relacl::text, '')
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'S')
           UNION ALL
           SELECT 'function', p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
                  pg_get_userbyid(p.proowner), coalesce(p.proacl::text, '')
           FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = current_schema() ORDER BY 1, 2""", conn=conn)
    s["public_register_insert"] = _rows(
        "SELECT has_table_privilege('public', 'public.s015_transaction_register', 'INSERT')", conn=conn)[0][0]
    s["functions"] = _rows(
        """SELECT p.proname, pg_get_function_identity_arguments(p.oid), md5(p.prosrc), p.prosecdef, p.provolatile
           FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = current_schema() ORDER BY 1, 2""", conn=conn)
    tables = [r[0] for r in _rows(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p') ORDER BY 1""", conn=conn)]
    counts = {}
    active_connection = conn if conn is not None else connection
    with active_connection.cursor() as cursor:
        for t in tables:
            cursor.execute('SELECT count(*) FROM "%s"' % t.replace('"', '""'))
            counts[t] = cursor.fetchone()[0]
    s["row_counts"] = counts
    s["sequence_discipline"] = _sequence_discipline_observations(counts, conn=active_connection)
    s["intevia_clock_counter"] = clock_counter_observation(conn=active_connection)
    s["core_role"] = sorted(
        tuple(sorted({"name": n, "description": d}.items()))
        for n, d in _rows("SELECT name, description FROM core_role", conn=conn))
    s["content_types"] = _rows("SELECT app_label, model FROM django_content_type ORDER BY 1, 2", conn=conn)
    s["permissions"] = _rows(
        """SELECT ct.app_label, ct.model, p.codename FROM auth_permission p
           JOIN django_content_type ct ON ct.id = p.content_type_id ORDER BY 1, 2, 3""", conn=conn)
    s["migrations"] = _rows("SELECT app, name FROM django_migrations ORDER BY 1, 2", conn=conn)
    return s


def build_light_plan(reference):
    table_names = sorted(reference["row_counts"])
    if not table_names:
        raise RuntimeError("CP-A' cannot be planned without captured tables")
    row_count_sql = "SELECT " + ", ".join(
        "(SELECT count(*) FROM %s)" % connection.ops.quote_name(table)
        for table in table_names
    )
    return {
        "table_names": table_names,
        "row_count_sql": row_count_sql,
        "protection_sql": """
SELECT
    (SELECT count(*) FROM pg_trigger t
     JOIN pg_class c ON c.oid = t.tgrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = current_schema() AND NOT t.tgisinternal),
    (SELECT count(*) FROM pg_trigger t
     JOIN pg_class c ON c.oid = t.tgrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = current_schema() AND NOT t.tgisinternal
       AND t.tgenabled <> 'O'),
    (SELECT count(*) FROM pg_constraint co
     JOIN pg_class c ON c.oid = co.conrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = current_schema()),
    (SELECT count(*) FROM pg_constraint co
     JOIN pg_class c ON c.oid = co.conrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = current_schema()
       AND left(co.conname, 5) = 's015_' AND NOT co.convalidated),
    (SELECT count(*) FROM pg_proc p
     JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname = current_schema())
""",
        "content_sql": """
SELECT
    (SELECT md5(COALESCE(
        jsonb_agg(jsonb_build_array(name, description) ORDER BY name, description)::text,
        '[]'
    )) FROM core_role),
    (SELECT md5(COALESCE(
        jsonb_agg(jsonb_build_array(app_label, model) ORDER BY app_label, model)::text,
        '[]'
    )) FROM django_content_type),
    (SELECT md5(COALESCE(
        jsonb_agg(jsonb_build_array(ct.app_label, ct.model, p.codename)
                  ORDER BY ct.app_label, ct.model, p.codename)::text,
        '[]'
    ))
     FROM auth_permission p
     JOIN django_content_type ct ON ct.id = p.content_type_id),
    (SELECT md5(COALESCE(
        jsonb_agg(jsonb_build_array(app, name) ORDER BY app, name)::text,
        '[]'
    )) FROM django_migrations),
    has_table_privilege(
        'public', 'public.s015_transaction_register', 'INSERT'
    )
""",
    }


def capture_light(light_plan, conn=None):
    active_connection = conn if conn is not None else connection
    with active_connection.cursor() as cursor:
        cursor.execute(light_plan["protection_sql"])
        protection = cursor.fetchone()
        cursor.execute(light_plan["row_count_sql"])
        row_counts = dict(zip(light_plan["table_names"], cursor.fetchone()))
    nonempty_tables = [
        table for table, count in row_counts.items() if count > 0
    ]
    sequence_report = active_connection.ops._sequence_discipline_report(nonempty_tables)
    with active_connection.cursor() as cursor:
        cursor.execute(light_plan["content_sql"])
        content = cursor.fetchone()
    return {
        "protection": protection,
        "row_counts": row_counts,
        "sequence": sequence_report,
        "content": content,
        "clock_counter": clock_counter_observation(conn=active_connection),
    }


def light_baseline_violations(reference, observed):
    expected_protection = (
        len(reference["triggers"]),
        sum(1 for trigger in reference["triggers"] if trigger[2] != "O"),
        len(reference["constraints"]),
        sum(
            1
            for constraint in reference["constraints"]
            if constraint[1].startswith("s015_") and not constraint[3]
        ),
        len(reference["functions"]),
    )
    violations = []
    if observed["protection"] != expected_protection:
        violations.append("CP-0 Q1 protection counts differ from the full capture")
    if observed["row_counts"] != reference["row_counts"]:
        violations.append("CP-0 Q2 row counts differ from the full capture")
    if observed["sequence"]["findings"]:
        violations.append("CP-0 Q3 sequence check found unsupported or invalid sequences")
    if observed["content"][4] != reference["public_register_insert"]:
        violations.append("CP-0 Q4 register privilege differs from the full capture")
    if observed.get("clock_counter") != reference.get("intevia_clock_counter"):
        violations.append("CP-0 Q5 the INTEVIA Clock's counter differs from the full capture")
    violations.extend("CP-0 Q5 " + text for text in clock_counter_violations(
        observed.get("clock_counter"), clock_app_applied(reference["migrations"])))
    return violations


def compare_light(reference_light, observed):
    violations = []
    if observed["protection"] != reference_light["protection"]:
        violations.append("Q1 protection counts differ")
    if observed["row_counts"] != reference_light["row_counts"]:
        violations.append("Q2 row counts differ")
    if (
        observed["sequence"]["sequences_observed"]
        != reference_light["sequence"]["sequences_observed"]
    ):
        violations.append("Q3 observed sequence set differs")
    if observed["sequence"]["findings"]:
        violations.append("Q3 sequence check found unsupported or invalid sequences")
    if observed["content"] != reference_light["content"]:
        violations.append("Q4 seed, framework, migration, or privilege content differs")
    if observed.get("clock_counter") != reference_light.get("clock_counter"):
        violations.append("Q5 the INTEVIA Clock's counter differs")
    violations.extend("Q5 " + text for text in clock_counter_violations(
        observed.get("clock_counter"), reference_light.get("clock_counter") is not None))
    return violations


def unexpected_data_rows(captured):
    """Return row-count excesses beyond framework, ledger, and declared migration seed rows."""
    head = core_head(name for app, name in captured["migrations"] if app == "core")
    allowed_seed_rows = MIGRATION_SEED_ROW_COUNTS_BY_HEAD.get(head, {})
    excluded_tables = set(FRAMEWORK_TABLES + SEED_TABLES + LEDGER_TABLES)
    unexpected = {}
    for table, count in captured["row_counts"].items():
        if table in excluded_tables:
            continue
        extra = count - allowed_seed_rows.get(table, 0)
        if extra > 0:
            unexpected[table] = extra
    return unexpected


def digest(value):
    if isinstance(value, dict):
        value = {
            key: item for key, item in value.items() if key not in OBSERVATION_KEYS
        }
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def check_requirements(s, required_guardians):
    """CP-0 requirements. Returns a list of violations (empty = requirements met)."""
    v = []
    disabled = [(t, n, e) for t, n, e, _, _, _ in s["triggers"] if e != "O"]
    if disabled:
        v.append("REQ-T1 triggers not enabled: %s" % disabled[:10])
    head = os.environ.get(EXPECTED_HEAD_ENV)
    if head not in REQUIRED_TRIGGER_COUNT:
        v.append("REQ-D4 expected core head %r is not declared or not known to this instrument" % head)
    else:
        applied_migrations = {tuple(row) for row in s["migrations"]}
        app_delta = sum(
            delta for migration, delta in NON_CORE_TRIGGER_DELTAS.items()
            if migration in applied_migrations
        )
        required_count = REQUIRED_TRIGGER_COUNT[head] + app_delta
        if len(s["triggers"]) != required_count:
            v.append(
                "REQ-T2 trigger count %d, required %d at %s (non-core delta %+d)"
                % (len(s["triggers"]), required_count, head, app_delta)
            )
    present = {(t, n): e for t, n, e, _, _, _ in s["triggers"]}
    for table, name in required_guardians.items():
        if table in {"demo_room", "demo_subject", "demo_press"} and head in REQUIRED_TRIGGER_COUNT and head < "0730_demonstration":
            continue
        if table == "demo_wait" and head in REQUIRED_TRIGGER_COUNT and head < "0735_demonstration_wait":
            continue
        if table == "demo_written" and head in REQUIRED_TRIGGER_COUNT and head < "0737_demonstration_words":
            continue
        if (table in {"core_educationauthority", "core_educationdecision"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0164_document_archive_use"):
            continue
        if table == "core_scheduledclass" and head in REQUIRED_TRIGGER_COUNT and head < "0167_course_places":
            continue
        if (table in {"core_personalextension", "core_personalfinaldate", "core_personalfinish",
                      "core_coursewithdrawal", "core_coursedateobservation"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0166_course_offers"):
            continue
        if (table in {"core_scheduledcourse", "core_deliveryeducator", "core_deliveryzone",
                      "core_deliveryreading", "core_deliveryreadingitem", "core_courseenrolment"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0163_scheduled_course_enrolment"):
            continue
        if (table in {"core_coursesession", "core_sessionact", "core_sessioncredit", "core_sessionbody",
                      "core_coursecollectionrevision", "core_coursecollectionitem",
                      "core_courserelease", "core_coursereleaseitem"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0160_education_sessions"):
            continue
        if (table in {"core_curriculum", "core_curriculumversion", "core_courseplacement",
                      "core_curriculumcourse", "core_courseversiondetail",
                      "core_courseversiondisposition", "core_courseremoval"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0159_education_curriculum"):
            continue
        if (table in {"core_readinglistentry", "core_studynote", "core_studynotebody", "core_studynoteact"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0157_library_reading_list_and_study_notes"):
            continue
        if table == "core_removalcount" and head in REQUIRED_TRIGGER_COUNT and head < "0279_the_count_of_removals":
            continue
        if (table in {"core_chairappointmentvote", "core_chairappointmentdecision"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0341_chair_appointment_vote"):
            continue
        if (table in {"core_privacyofficeact", "core_privacyofficeevent"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0344_privacy_coordinator_office"):
            continue
        # 0153's new fact tables do not exist in earlier declared heads.
        if (table in {"core_libdocumentauthorclaim", "core_libdocumentpublicationfact"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0153_library_document_publication"):
            continue
        # These two raw tables first exist at 0111. The archived 0110 instrument still has 727 core triggers.
        if (table in {"core_careassistancesettingact", "core_careofficeobservation"}
                and head in REQUIRED_TRIGGER_COUNT and head < "0111_care_office_record"):
            continue
        if present.get((table, name)) != "O":
            v.append("REQ-G1 required guardian missing or disabled: %s.%s" % (table, name))
    invalid = [(t, n) for t, n, _, ok, _ in s["constraints"] if n.startswith("s015_") and not ok]
    if invalid:
        v.append("REQ-C1 s015 constraints not validated: %s" % invalid[:10])
    expected = expected_seed_rows()
    if s["core_role"] != expected:
        v.append("REQ-D1 core_role rows %s, required %s" % (s["core_role"], expected))
    expected_migration_seeds = MIGRATION_SEED_ROW_COUNTS_BY_HEAD.get(head, {})
    seed_mismatches = {
        table: (s["row_counts"].get(table, 0), count)
        for table, count in expected_migration_seeds.items()
        if s["row_counts"].get(table, 0) != count
    }
    if seed_mismatches:
        v.append("REQ-D2 migration seed rows %s" % seed_mismatches)
    unexpected = unexpected_data_rows(s)
    if unexpected:
        v.append("REQ-D2 tables holding rows: %s" % dict(list(unexpected.items())[:15]))
    if not s["content_types"] or not s["permissions"]:
        v.append("REQ-D3 framework tables empty")
    if s["public_register_insert"] is not False:
        v.append("REQ-P1 PUBLIC holds INSERT on s015_transaction_register")
    for observation in s.get("sequence_discipline", ()):
        if observation["status"] == "UNSUPPORTED":
            v.append(_sequence_configuration_violation(observation))
        elif observation["status"] in ("BEHIND", "EXHAUSTED"):
            v.append(_sequence_invariant_violation(observation))
        elif observation["status"] in ("UNOBSERVED", "INDETERMINATE"):
            v.append(_sequence_invariant_violation(observation))
    core = {name for app, name in s["migrations"] if app == "core"}
    latest = core_head(core)
    if head in REQUIRED_TRIGGER_COUNT and latest != head:
        v.append("REQ-D4 latest core migration %s, declared head %s" % (latest, head))
    if latest in JOINED:
        missing = set(JOINED[:JOINED.index(latest)]) - core
        if missing:
            v.append("REQ-D4 missing core predecessors %s" % sorted(missing))
    v.extend("REQ-CLK " + text for text in clock_counter_violations(
        s.get("intevia_clock_counter"), clock_app_applied(s["migrations"])))
    return v


def compare(reference, s, ignore_tables=()):
    """CP-A comparison. Returns (data_violations, protection_violations)."""
    data, prot = [], []
    counts = {t: c for t, c in s["row_counts"].items() if t not in ignore_tables}
    ref_counts = {t: c for t, c in reference["row_counts"].items() if t not in ignore_tables}
    if set(counts) != set(ref_counts):
        data.append("table set changed: added %s removed %s" % (sorted(set(counts) - set(ref_counts)), sorted(set(ref_counts) - set(counts))))
    for t in sorted(set(counts) & set(ref_counts)):
        if t in FRAMEWORK_TABLES or t in LEDGER_TABLES:
            continue
        if counts[t] != ref_counts[t]:
            data.append("%s rows %d, reference %d" % (t, counts[t], ref_counts[t]))
    for key in ("core_role", "content_types", "permissions", "migrations"):
        if s[key] != reference[key]:
            data.append("%s differs from reference" % key)
    if s["public_register_insert"] != reference["public_register_insert"]:
        prot.append("public_register_insert %s, reference %s" % (s["public_register_insert"], reference["public_register_insert"]))
    for key in ("triggers", "constraints", "functions", "ownership_grants"):
        a, b = set(reference[key]), set(s[key])
        if a != b:
            prot.append("%s: missing %s; unexpected %s" % (key, sorted(a - b)[:5], sorted(b - a)[:5]))
    for observation in s.get("sequence_discipline", ()):
        if observation["table"] in ignore_tables:
            continue
        if observation["status"] in (
            "BEHIND",
            "EXHAUSTED",
            "UNOBSERVED",
            "INDETERMINATE",
        ):
            data.append(_sequence_invariant_violation(observation))
    if s.get("intevia_clock_counter") != reference.get("intevia_clock_counter"):
        data.append("the INTEVIA Clock's counter differs from reference: %s, reference %s"
                    % (s.get("intevia_clock_counter"), reference.get("intevia_clock_counter")))
    data.extend(clock_counter_violations(s.get("intevia_clock_counter"), clock_app_applied(s["migrations"])))
    return data, prot
