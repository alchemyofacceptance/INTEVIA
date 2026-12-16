# Migration test archive · 9 December 2026

Main `373f33494ccf8c6de5b505db5894a179085b5f31` with P1j-1 v1.1 applied, tree `0edc9a9234ddcd6ec1159640661e10b09ef1082a` per VC. Ranges refer to this predecessor. The initial survey covers 40 methods. JS adds one retirement and one split.

- `HG_RULING_FORWARD_ONLY_MIGRATIONS_B_JQ_20261209_CAPTURE.txt` SHA-256 `aad1969c411d4718b2dc3444c68dc1fa929da2d0d5a11277d5aa11255313e20f`
- `HG_RULING_RETIRE_ROLLBACK_TESTS_ARCHIVE_ALPHA_THROWAWAY_JR_20261209_CAPTURE.txt` SHA-256 `f9cdb4e8bf9460c2391a0a7f514dfe0b579d14054df5c8c4acce119b0112348d`
- `JQ_ROLLBACK_TEST_SURVEY_373f334_P1J1_v1_0.md` SHA-256 `ce433f0f284877cc1175cf664540f6f27b505e223d7c9163f86195f6fb7697e3`
- `HG_RULINGS_Q_R1_R4_COVERAGE_JS_20261209_CAPTURE.txt` SHA-256 `574e164d46f25f9886be40a7ab36aa5891e3a8e057fd61a7ae146527de5f3ac9`

The three originals marked **moved whole** are identical to their source. This directory is outside tests/, has no package marker and must stay off all import, collection and execution paths. Reference only. Each excerpt records its source file, tree and inclusive line numbers in comments. The raw string delimiters surround the verbatim passages. The index covers the original tests, including superseded I20 fixture and assertions, and lists helper passages below. JS5 introduced separate current-schema tests.

| Group | Original location | Original method | Disposition | Relative archive path |
|---|---|---|---|---|
| 1 | `tests/test_migration_reversibility.py:314–827` | `test_migration_reversibility.MigrationReversibilityTests.test_every_migration_after_the_base_can_be_undone_and_reapplied` | moved whole | `test_migration_reversibility.py` |
| 1 | `tests/test_migration_reversibility.py:829–899` | `test_migration_reversibility.MigrationReversibilityTests.test_the_descent_names_the_migration_the_executor_was_reversing` | moved whole | `test_migration_reversibility.py` |
| 1 | `tests/test_c183_care_account.py:231–263` | `test_c183_care_account.CareMigrationTests.test_empty_reverse_removes_only_the_triplet_and_reinstalls` | retired | `excerpts/test_c183_care_account.py` |
| 1 | `tests/test_c183_care_account.py:300–308` | `test_c183_care_account.CareMigrationTests.test_reverse_refuses_a_reference_before_pausing_the_recorder` | retired | `excerpts/test_c183_care_account.py` |
| 1 | `tests/test_c183_care_account.py:391–402` | `test_c183_care_account.CareMigrationTests.test_reverse_refuses_an_incomplete_triplet` | retired | `excerpts/test_c183_care_account.py` |
| 1 | `tests/test_c183_care_account.py:310–389` | `test_c183_care_account.CareMigrationTests.test_reverse_refuses_each_non_fk_reference` | retired | `excerpts/test_c183_care_account.py` |
| 1 | `tests/test_c500_lost_response.py:204–227` | `test_c500_lost_response.IncidentMigrationTests.test_0141_refuses_to_discard_an_incident_and_reverses_cleanly_once_empty` | retired | `excerpts/test_c500_lost_response.py` |
| 1 | `tests/test_c500_release.py:38–55` | `test_c500_release.ReleaseTests.test_reverse_then_forward_restores_the_installed_definition` | retired | `excerpts/test_c500_release.py` |
| 1 | `tests/test_c500_release_migrations.py:73–74` | `test_c500_release_migrations.ReleaseMigrationTests.test_each_empty_step_preserves_all_dependent_views` | moved whole | `test_c500_release_migrations.py` |
| 1 | `tests/test_c500_release_migrations.py:76–98` | `test_c500_release_migrations.ReleaseMigrationTests.test_each_step_retains_a_signed_alternative_and_protects_an_incident` | moved whole | `test_c500_release_migrations.py` |
| 1 | `tests/test_c500_settlement_proof.py:111–124` | `test_c500_settlement_proof.JointProofTests.test_populated_downgrade_preserves_the_commit_proof_and_both_release_gates` | retired | `excerpts/test_c500_settlement_proof.py` |
| 1 | `tests/test_discussion_office_links.py:510–601` | `test_discussion_office_links.DiscussionOfficeMigrationTests.test_migration_preserves_link_history` | retired | `excerpts/test_discussion_office_links.py` |
| 1 | `tests/test_board_discussion_audience.py:295–337` | `test_board_discussion_audience.BoardDiscussionAudienceTests.test_0119_round_trip_restores_the_exact_posting_guard` | retired | `excerpts/test_board_discussion_audience.py` |
| 1 | `tests/test_office_record_guards.py:739–753` | `test_office_record_guards.CareRequesterMigrationTests.test_care_entered_observation_refuses_reverse_at_reference_preflight` | retired | `excerpts/test_office_record_guards.py` |
| 1 | `tests/test_office_record_guards.py:726–737` | `test_office_record_guards.CareRequesterMigrationTests.test_new_format_detail_refuses_reverse_at_preflight` | retired | `excerpts/test_office_record_guards.py` |
| 1 | `tests/test_sr_office_guards.py:893–931` | `test_sr_office_guards.SROfficeGuardTests.test_sr_c2_09_migration_0052_forward_reverse_clean_and_populated_reverse_refused` | retired | `excerpts/test_sr_office_guards.py` |
| 1 | `tests/test_uc2_pages.py:261–309` | `test_uc2_pages.BoardVotePageTests.test_0115_preparation_body_and_authority_round_trip` | retired | `excerpts/test_uc2_pages.py` |
| 1 | `tests/test_uc2_pages.py:950–1005` | `test_uc2_pages.ClarityRuleOpeningTests.test_0116_reverses_and_refuses_installed_drift` | retired | `excerpts/test_uc2_pages.py` |
| 1 | `tests/test_uc2_pages.py:1922–1967` | `test_uc2_pages.AuthorClarityAndConflictTests.test_0118_reverses_to_the_five_exact_0117_bodies` | retired | `excerpts/test_uc2_pages.py` |
| 2 | `tests/test_application_claim_period.py:38–183` | `test_application_claim_period.ClaimPeriodTests.test_governed_versions` | trimmed | `excerpts/test_application_claim_period.py` |
| 2 | `tests/test_application_claim_period.py:356–453` | `test_application_claim_period.ClaimReceiptTests.test_missing_evidence_and_retry` | trimmed | `excerpts/test_application_claim_period.py` |
| 2 | `tests/test_application_notice_delivery.py:122–163` | `test_application_notice_delivery.ApplicationNoticeTests.test_decline_and_record_guards` | trimmed | `excerpts/test_application_notice_delivery.py` |
| 2 | `tests/test_office_record_guards.py:669–719` | `test_office_record_guards.CareRequesterMigrationTests.test_legacy_observation_survives_upgrade_and_reverse` | retired | `excerpts/test_office_record_guards.py` |
| 2 | `tests/test_office_record_services.py:1827–1871` | `test_office_record_services.TreasurerClauseMigrationTests.test_0114_switches_the_qualified_clause_and_reverses` | trimmed | `excerpts/test_office_record_services.py` |
| 3 | `tests/test_application_claim_period.py:577–611` | `test_application_claim_period.ClaimReceiptTests.test_historical_deadline` | retired | `excerpts/test_application_claim_period.py` |
| 3 | `tests/test_c183_care_account.py:146–152` | `test_c183_care_account.CareMigrationTests.test_occupied_display_name_refuses_before_any_write` | retired | `excerpts/test_c183_care_account.py` |
| 3 | `tests/test_c183_care_account.py:136–144` | `test_c183_care_account.CareMigrationTests.test_occupied_username_refuses_before_any_write` | retired | `excerpts/test_c183_care_account.py` |
| 3 | `tests/test_c500_release_boundaries.py:67–85` | `test_c500_release_boundaries.ReleaseBoundaryTests.test_historic_publication_receipt_reopens_on_its_original_result` | retired | `excerpts/test_c500_release_boundaries.py` |
| 3 | `tests/test_c500_release_boundaries.py:130–143` | `test_c500_release_boundaries.ReleaseBoundaryTests.test_pre_release_personal_payment_keeps_its_own_voted_wording` | retired | `excerpts/test_c500_release_boundaries.py` |
| 3 | `tests/test_c500_release_boundaries.py:114–128` | `test_c500_release_boundaries.ReleaseBoundaryTests.test_saved_pre_release_draft_receipt_resolves_only_its_exact_request` | retired | `excerpts/test_c500_release_boundaries.py` |
| 3 | `tests/test_c500_release_boundaries.py:101–112` | `test_c500_release_boundaries.ReleaseBoundaryTests.test_unspent_pre_release_form_cannot_mint_a_draft` | retired | `excerpts/test_c500_release_boundaries.py` |
| 3 | `tests/test_c500_joint_settlement.py:118–124` | `test_c500_joint_settlement.JointSettlementTests.test_real_bundle_release_gate_preserves_the_two_answers` | retired | `excerpts/test_c500_joint_settlement.py` |
| 3 | `tests/test_c500_policy_settlement.py:97–103` | `test_c500_policy_settlement.PolicySettlementTests.test_unreleased_writer_refuses_without_recording_the_last_answer` | retired | `excerpts/test_c500_policy_settlement.py` |
| 3 | `tests/test_circle_join_screen.py:612–640` | `test_circle_join_screen.JoinScreenTests.test_earlier_request` | retired | `excerpts/test_circle_join_screen.py` |
| 3 | `tests/test_circle_short_label_guards.py:130–154` | `test_circle_short_label_guards.LabelGuards.test_old_name` | retired | `excerpts/test_circle_short_label_guards.py` |
| 3 | `tests/test_circle_vacancy_rollout.py:120–225` | `test_circle_vacancy_rollout.CircleVacancyRolloutTests.test_populated_rollout_preserves_dates_or_refuses_the_whole_step` | moved whole | `test_circle_vacancy_rollout.py` |
| 3 | `tests/test_root_organism.py:438–485` | `test_root_organism.RootOrganismTests.test_historical_root_inventory_replays_without_new_birth` | retired | `excerpts/test_root_organism.py` |
| 3 | `tests/test_special_circle_opening.py:221–258` | `test_special_circle_opening.SpecialOpeningTests.test_legacy` | retired | `excerpts/test_special_circle_opening.py` |
| 3 | `tests/test_timed_events.py:908–999` | `test_timed_events.TimedEventsTests.test_measures_are_read_by_the_technology_circle_and_nobody_else` | retired | `excerpts/test_timed_events.py` |
| 3 | `tests/test_uc1_appearance.py:17–70` | `test_uc1_appearance.AppearanceMigrationTests.test_existing_identity_follows_device` | retired | `excerpts/test_uc1_appearance.py` |
| JS1 | `tests/test_c500_released_restart.py:125–147` | `test_c500_released_restart.ReleasedRestartTests.test_downgrade_preserves_both_the_late_restart_and_the_incident` | retired | `excerpts/test_c500_released_restart.py` |
| JS2 | `tests/test_ilc_care.py:138–175` | `test_ilc_care.CareEntryTests.test_legacy_roles` | trimmed | `excerpts/test_ilc_care.py` |
| BN1 | `tests/test_cq_decisions.py:988–1316` (66fc0ed2) | `test_cq_decisions.CQDecisionTests.test_atomic_result_integrity_and_populated_reversal` (migration walk only, including the direct reverse checks for 0072 to 0075) | retired (BN1) | `excerpts/test_cq_decisions.py` |
| VCF6 | `tests/test_office_record_guards.py:576–613` (6feeef3d) | `test_office_record_guards.OfficeRecordGuardTests.test_0111_refuses_drift_in_each_shared_definition` | retired (VCF6) | `excerpts/test_office_record_guards.py` |
| VCF6 | `tests/test_circle_vacancy_episode.py:421–584` (6feeef3d) | `test_circle_vacancy_episode.CircleVacancyEpisodeTests.test_0105_requires_exact_predecessor_and_successor` | retired (VCF6) | `excerpts/test_circle_vacancy_episode.py` |
| VCF6 | `tests/test_elections.py:624–706` (6feeef3d) | `test_elections.ElectionTests.test_recognised_incumbents_require_constitution_consent_and_remaining_term` (migration walk only) | trimmed (VCF6) | `excerpts/test_elections.py` |

## Source ranges including support

- `excerpts/c500_migration_support.py` from `tests/c500_migration_support.py` lines 1–16.
- `excerpts/root_genesis_support.py` from `tests/root_genesis_support.py` lines 127–174.
- `excerpts/s015_0021_support.py` from `tests/s015_0021_support.py` lines 103–117.
- `excerpts/test_application_claim_period.py` from `tests/test_application_claim_period.py` lines 40–44, 77–96, 108–119, 121–122, 358–359, 442–452, 577–612.
- `excerpts/test_application_notice_delivery.py` from `tests/test_application_notice_delivery.py` lines 124–125, 157–162.
- `excerpts/test_board_discussion_audience.py` from `tests/test_board_discussion_audience.py` lines 294–337.
- `excerpts/test_c183_care_account.py` from `tests/test_c183_care_account.py` lines 3–3, 4–4, 10–10, 14–14, 17–18, 19–19, 85–89, 136–145, 146–153, 154–162, 163–230, 231–264, 265–299, 300–309, 310–390, 391–404.
- `excerpts/test_c500_joint_settlement.py` from `tests/test_c500_joint_settlement.py` lines 12–14, 118–125.
- `excerpts/test_c500_lost_response.py` from `tests/test_c500_lost_response.py` lines 203–229.
- `excerpts/test_c500_policy_settlement.py` from `tests/test_c500_policy_settlement.py` lines 11–11, 97–104.
- `excerpts/test_c500_release.py` from `tests/test_c500_release.py` lines 3–3, 8–8, 38–56.
- `excerpts/test_c500_release_boundaries.py` from `tests/test_c500_release_boundaries.py` lines 3–3, 5–5, 6–6, 7–7, 9–9, 10–10, 12–12, 13–13, 18–18, 19–19, 66–86, 87–100, 101–113, 114–129, 130–143.
- `excerpts/test_c500_released_restart.py` from `tests/test_c500_released_restart.py` lines 5–5, 9–9, 19–20, 123–147.
- `excerpts/test_c500_settlement_proof.py` from `tests/test_c500_settlement_proof.py` lines 8–8, 111–125, 407–411.
- `excerpts/test_c500_signature.py` from `tests/test_c500_signature.py` lines 12–12, 18–25.
- `excerpts/test_circle_join_screen.py` from `tests/test_circle_join_screen.py` lines 9–9, 21–25, 612–641.
- `excerpts/test_circle_short_label_guards.py` from `tests/test_circle_short_label_guards.py` lines 9–9, 15–15, 17–19, 130–155, 183–183.
- `excerpts/test_discussion_office_links.py` from `tests/test_discussion_office_links.py` lines 4–4, 8–8, 17–17, 507–601.
- `excerpts/test_ilc_care.py` from `tests/test_ilc_care.py` lines 2–3, 15–15, 31–35, 138–177.
- `excerpts/test_office_record_guards.py` from `tests/test_office_record_guards.py` lines 12–12, 147–147, 152–152, 617–628, 629–668, 669–720, 721–724, 725–738, 739–753.
- `excerpts/test_office_record_services.py` from `tests/test_office_record_services.py` lines 1827–1829, 1856–1856, 1858–1871.
- `excerpts/test_root_organism.py` from `tests/test_root_organism.py` lines 438–486.
- `excerpts/test_special_circle_opening.py` from `tests/test_special_circle_opening.py` lines 3–3, 9–9, 221–259.
- `excerpts/test_sr_office_guards.py` from `tests/test_sr_office_guards.py` lines 44–44, 62–62, 66–66, 891–892, 893–932.
- `excerpts/test_timed_events.py` from `tests/test_timed_events.py` lines 908–1000.
- `excerpts/test_uc1_appearance.py` from `tests/test_uc1_appearance.py` lines 5–5, 14–72.
- `excerpts/test_uc2_pages.py` from `tests/test_uc2_pages.py` lines 4–4, 10–10, 15–15, 19–19, 30–32, 261–310, 950–1006, 1921–1967.

## Cuts

“Migrations are forward-only (practice item 340): write no undo code and no test that walks migrations backwards.” No migration changed. Carmian Owen, Human Governor, authorised these dispositions. JQ/JR and JS evidence is indexed in the archive record.

| Rule | Ruled words | Implementation, loss and destination |
|---|---|---|
| JR CUT-1 | “Group 1 (19 tests) and Group 3 (16 tests) are retired” | The 19 reversal and refusal tests include REV-01/02 and CLK-08 stops. Their loss ends the November standing descent proof. Archive for the pre-Beta review, C1-891. |
| JR CUT-2 | “All Alpha is throwaway DBs. Only Beta has a persistent DB” | The 16 old-data fixtures leave. Older rows surviving upgrade are unproved. JS5 restores the two named current checks. |
| JR CUT-3 | “Group 2 (5 tests) is trimmed, keeping its product checks and removing its undo part.” | G101, G107, J103 and 0114 lose historical walks. The legacy observation upgrade and reverse go whole under JR2. |
| JS CUT-1 | “the released-restart downgrade test” | Retire that test and its dedicated support. The 0140/0141 populated refusal and preservation across a downgrade cease to be proved. See the head evidence in REACH.md. |
| JS CUT-2 | “No old record is manufactured.” | Archive I20’s pre-0113 observation and its historical role combination. Keep real CARE roles, name suppression and a real human fallback at head. |
| JS CUT-3 | “Until then it runs as now.” | No SR retirement here. Preserve the route and three named helpers until C1-893 after 4c. |
| JS4 | “stays byte-identical in 4c's landing” | Keep main’s historical timing file. The VC refreshes after landing under item 335. |
| JS5 | “the TE-04 cross-organisation privacy proof and the 0112 device colour default” | Both added on the current schema in existing modules. No historical setup. |

JR3 “Archive the tests so we have them for reference if something goes wrong.” Destination `archive/tests_2026_12_rollback/` and its `excerpts/`. JR permission `HG_RULING_RETIRE_ROLLBACK_TESTS_ARCHIVE_ALPHA_THROWAWAY_JR_20261209_CAPTURE.txt` SHA-256 `f9cdb4e8bf9460c2391a0a7f514dfe0b579d14054df5c8c4acce119b0112348d`. JS “Let's proceed with all recommendations.” Permission `HG_RULINGS_Q_R1_R4_COVERAGE_JS_20261209_CAPTURE.txt` SHA-256 `574e164d46f25f9886be40a7ab36aa5891e3a8e057fd61a7ae146527de5f3ac9`. No other retirement.

## KD · retirement after screens B1

KD supersedes the earlier JS CUT-3 row for the fixed control only.
The live module verification/sr_roundtrip.py is archived whole as
sr_roundtrip.py here. It depended on a descent to 0053 through
forward-only 0150. SHA-256 5f46c475b22a8a73ae13f56a72afa7f339609943c7114a0830bebc2d165ef78b.
The dedicated exact-plan isolation witness from verification/selftest_route.py
lines 1265–1283 is in excerpts/selftest_route.txt. Mixed cleanup and
timing assertions remain active for the controls still present. TE1–TE3
exercise the same missing, duplicate and failed conditions with SELF.
The 19 direct-undo tests and three helpers remain for C1-893.
