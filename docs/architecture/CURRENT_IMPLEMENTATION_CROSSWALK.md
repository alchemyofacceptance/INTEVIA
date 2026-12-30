# INTEVIA v1.0 — Current Implementation Crosswalk

Qualified repository ref: `81a01739356ead8fe4f6c310950a52d4ee90fb00` (document header; each row keeps the ref at which its paths were checked)  
Last verified: 2026-12-30 (documentation and path review)  
Document role: guide to the evidence for each capability  
Authority effect: none

For the current position and its limits, see [the README](../../README.md#current-position).

The team uses **IDOPT (formerly IDOP)** to commission, check and record work. The name stands for INTEVIA Development Operating Protocol and Thinking. Older records and protocol filenames still use IDOP. Since 17 December 2026 the team has used a registry that a machine can check, first released as **IDOPT v1.0** and now at v1.1. See [the Alpha record](../holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) for the story of how it came about.

## What this crosswalk cannot establish

This document creates no authority. It does not replace or amend a Datacron, prove current test execution, independently reproduce historical evidence, establish Human acceptance, close a finding, validate a release, or establish deployment, certification, external validation, or product completeness.

Read each block separately. A file shows what is in the repository. A test shows what can be checked. A run shows what was checked. Look separately for independent reproduction, Human acceptance, outstanding findings and release status.

## Source precedence

1. exact repository bytes at the qualified ref for file presence;
2. exact execution evidence for the recorded run only;
3. exact Slice evidence for its declared technical boundary;
4. exact Human-issued marker for acceptance or closure;
5. this crosswalk only as derivative navigation.

## Shared deployment and external-validation boundary

At the version named above, all capabilities are internal and pre-release. This includes the two sites in block 12. Field 10 in each block describes the release status for the version that block covers. None authorises public use. A citation, implementation path, test definition, recorded execution, Human acceptance, or silence does not by itself override this boundary. Any different status requires both an express field-10 statement and an exact Human-issued source that authorises that status within its declared boundary. Deployment, release, certification, and broad external validation are otherwise not established.

## Current testing boundary

GitHub continuous integration (CI) is the evidence of record. At `81a01739`, pull-request run [52825278958](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52825278958) and main's run [52829341768](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52829341768) both passed. Each ran 2,694 tests in 17 parallel parts. A final check combined the results. Before a release to Production, a separate **full run** checks every kept test on one exact commit. The most recent full run was on `9022f6b2`, the version INTEVIA was born on. Run [52780731511](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52780731511) passed 4,073 tests. At `e9b842e0`, main's run [43922648845](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/43922648845) recorded 322 product tests and 31 deliberate-defect checks under the test admission rules (TAR), with 38 of 38 qualification controls. At SR-H the route recorded 134 product tests and 19 deliberate-defect checks. The old suite is archived and not run; selective reuse must satisfy the rules. The route uses one prepared database template and disposable copies. See [verification](../verification/README.md) and [the archive record](../../archive/tests_2026_10/00_ARCHIVE_RECORD.md).

Fields 3 and 4 below are current path checks. Older execution figures remain historical at their named versions. Presence in the archive supplies no current test coverage. A glob such as `archive/tests_2026_10/test_contribution_*.py` means the matching files in that directory, not a new test selection.

## Capability blocks

### 1. Contribution and governed knowledge lineage

**1 — Capability family and bounded claim:** Paths are present for contribution lifecycle, authority, correction, privacy, archive, and service behaviour.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `core/models.py`; `src/intevia/core/contribution.py`; `src/intevia/services/contribution_authority.py`; `src/intevia/services/contribution_service.py`.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_contribution_*.py` and related service tests. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** Recorded execution is not restated here; inspect the linked S003 Datacron and its exact sources.

**6 — Slice-specific evidence source:** [`D-S003-GOVERNED-KNOWLEDGE-LINEAGE.md`](../holocron/datacrons/D-S003-GOVERNED-KNOWLEDGE-LINEAGE.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** Finding a file in the repository does not establish Human acceptance.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No completeness, deployment, or universal workflow claim.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 2. Identity, authentication, attendance, and direct self-registration

**1 — Capability family and bounded claim:** Paths are present for a bounded Identity foundation, authentication shell, attendance, personal event home, and direct self-registration.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `core/identity.py`; `core/models.py`; `core/forms.py`; `core/views.py`; `src/intevia/services/identity_service.py`; `src/intevia/services/event_attendance_service.py`; `src/intevia/services/event_self_registration_service.py`.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_s007_*.py`; `archive/tests_2026_10/test_event_attendance_*.py`; `archive/tests_2026_10/test_s009_personal_event_home.py`; `archive/tests_2026_10/test_s010_direct_self_registration*.py`. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** Historical recorded results are carried only by the relevant exact evidence sources; no current rerun is claimed.

**6 — Slice-specific evidence source:** [`D-S009-FIRST-HUMAN-LANDING-PAD.md`](../holocron/datacrons/D-S009-FIRST-HUMAN-LANDING-PAD.md) and [`D-S010-GOVERNED-DIRECT-SELF-REGISTRATION.md`](../holocron/datacrons/D-S010-GOVERNED-DIRECT-SELF-REGISTRATION.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** Broader account lifecycle, SSO, organisation administration, and production authentication are not established.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No general identity-platform or operational-security claim.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 3. Events and governed registration

**1 — Capability family and bounded claim:** Paths are present for Event lifecycle, governed registration, attendance, and read services.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `core/models.py`; `src/intevia/services/event_service.py`; `src/intevia/services/event_registration_service.py`; `src/intevia/services/event_attendance_service.py`; `src/intevia/services/event_read_service.py`.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_events_*.py`; `archive/tests_2026_10/test_event_registration_*.py`; `archive/tests_2026_10/test_event_attendance_*.py`. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** Recorded execution is not converted into a current-pass claim.

**6 — Slice-specific evidence source:** [`D-S006-GOVERNED-EVENT-REGISTRATION-FOUNDATION.md`](../holocron/datacrons/D-S006-GOVERNED-EVENT-REGISTRATION-FOUNDATION.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** No full event-management, ticketing, scheduling, or deployment claim.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No complete Events-module claim.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 4. Library resources and exact-version binding

**1 — Capability family and bounded claim:** Paths are present for governed Library resources and exact-version contracts, policy, service, and PostgreSQL-oriented tests.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `src/intevia/services/library_service.py`; `src/intevia/services/library_exact_version_contract.py`; `src/intevia/services/library_exact_version_policy.py`; related models and migrations.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_library_*.py`. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** Inspect the linked S003 and S011-A records for bounded historical execution claims.

**6 — Slice-specific evidence source:** [`D-S003-GOVERNED-KNOWLEDGE-LINEAGE.md`](../holocron/datacrons/D-S003-GOVERNED-KNOWLEDGE-LINEAGE.md) and [`D-S011A-GOVERNED-LIBRARY-EXACT-VERSION-CONTRACT.md`](../holocron/datacrons/D-S011A-GOVERNED-LIBRARY-EXACT-VERSION-CONTRACT.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** No complete library product, discovery system, or external content platform.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No operational completeness or current-pass inference.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 5. Services, activity orchestration, and event-resource readback

**1 — Capability family and bounded claim:** Paths are present for governed Service foundations, activity assignment/delivery/readback, and Event-resource relationship contracts and readback.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `src/intevia/services/service_service.py`; `src/intevia/services/service_authority.py`; `src/intevia/services/service_activity_service.py`; `src/intevia/services/service_activity_read_service.py`; `src/intevia/services/event_resource_relationship_contract.py`; `src/intevia/services/event_resource_relationship_policy.py`; `src/intevia/services/event_resource_relationship_service.py`; `src/intevia/services/event_resource_relationship_read_service.py`; `core/models.py`.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_service_*.py`; `archive/tests_2026_10/test_event_resource_relationship_*.py`. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** Historical results remain scoped to the linked records and their named repository states.

**6 — Slice-specific evidence source:** [`D-S004-GOVERNED-SERVICE-FOUNDATION.md`](../holocron/datacrons/D-S004-GOVERNED-SERVICE-FOUNDATION.md), [`D-S011B-GOVERNED-EVENT-RESOURCE-LINKING-AND-READBACK.md`](../holocron/datacrons/D-S011B-GOVERNED-EVENT-RESOURCE-LINKING-AND-READBACK.md), and [`D-S012-GOVERNED-SERVICE-ACTIVITY-ASSIGNMENT-DELIVERY-AND-READBACK.md`](../holocron/datacrons/D-S012-GOVERNED-SERVICE-ACTIVITY-ASSIGNMENT-DELIVERY-AND-READBACK.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** No general workflow engine, marketplace, payment, or cross-organism capability.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No complete Service-module or deployment claim.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 6. Service-submission profile effect

**1 — Capability family and bounded claim:** Paths are present for bounded profile-effect authority, contract, service, and readback following governed service submission.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `src/intevia/services/profile_effect_authority.py`; `src/intevia/services/profile_effect_contract.py`; `src/intevia/services/profile_effect_service.py`; `src/intevia/services/profile_effect_read_service.py`; migration `core/migrations/0017_s013_profile_effect.py`.

**4 — Test-definition paths present:** `archive/tests_2026_10/test_profile_effect_*.py`. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** The S013 record is the route to bounded execution and reconciliation evidence; no current rerun is claimed.

**6 — Slice-specific evidence source:** [`D-S013-GOVERNED-SERVICE-SUBMISSION-PROFILE-EFFECT.md`](../holocron/datacrons/D-S013-GOVERNED-SERVICE-SUBMISSION-PROFILE-EFFECT.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** No general reputation, scoring, radiance, or recognition-system claim.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No universal profile-effect semantics or operational readiness.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 7. Education Course-definition foundation

**1 — Capability family and bounded claim:** Paths are present for a bounded governed Course aggregate, immutable versions, authority, create/append service, and creator-only readback.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `core/models.py`; migration `core/migrations/0018_s014_education_course_foundation.py`; `src/intevia/services/education_course_authority.py`; `src/intevia/services/education_course_contract.py`; `src/intevia/services/education_course_service.py`; `src/intevia/services/education_course_read_service.py`.

**4 — Test-definition paths present:** Seven archived `archive/tests_2026_10/test_education_course_*.py` paths; the S014 record retains its historical compatibility references. Archived test files are not run by the current route. Presence is not execution.

**5 — Last recorded execution evidence:** The S014 Datacron records focused 50/50, PostgreSQL compatibility 49/49, and full PostgreSQL regression 663/663 at its named implementation state. The September static baseline also contained 663 textual test-definition matches; these numerically equal values are different evidence classes and do not establish that every static match was the executed regression selection.

**6 — Slice-specific evidence source:** [`D-S014-GOVERNED-EDUCATION-COURSE-DEFINITION.md`](../holocron/datacrons/D-S014-GOVERNED-EDUCATION-COURSE-DEFINITION.md).

**7 — Independent reproduction:** Not established by this crosswalk.

**8 — Exact Human acceptance or closure source:** No acceptance or closure inference is made unless the linked source contains an exact Human-issued event.

**9 — Unresolved findings and deferrals:** The S014 historical record defers `MAT-S014-01` to IDOP v0.9.6 and records implementation acceptance, Datacron acceptance and closure as pending at issue. This update does not change that historical record or infer a later closure.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state.

**11 — Explicit non-claims:** No curriculum delivery, class delivery, enrolment, learning, completion, assessment, certification, educator qualification, payment, publication, or operational Course claim.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state.

### 8. Living Organism substrate and the INTEVIA Lineage-Chain (Slice S015, packets PKT-A-2 and PKT-A-3)

**1 — Capability family and bounded claim:** Paths are present for organism, circle and membership anchors; twelve append-only governed event chains with a canonical byte form, per-row fingerprints and a bitemporal fold (PKT-A-2); and the INTEVIA Lineage-Chain (ILC) contract laid onto those chains — actor states, parts and commitments, an identity-resolution table with an append-only severance ledger (PKT-A-3). Their own records state designated, implemented and landed, not accepted, at issue. This update does not alter those records. PKT-B progress is in block 9; S015 is not closed here.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3 — Implementation paths present:** `core/models.py`; `core/migrations/0019_s015_living_organism_foundation.py`; `core/migrations/0020_s015_genesis_identity_completeness.py`; `core/migrations/0021_s015_recorded_chain_and_bitemporal_fold.py`; `core/migrations/0022_s015_governed_chain_contract.py`; `core/organism_contract.py`; `src/intevia/services/organism_authority.py`; `src/intevia/services/organism_membership_service.py`; `vectors/S015_CANONICAL_FORM_s015f3_RULE_v0_1.md` and `vectors/s015f3_fixed_vectors.json`. The September review identified missing application-model representations of the 0022 tables. That is retained as a historical finding; this path review does not adjudicate its current closure.

**4 — Test-definition paths present:** Current selected foundation files: `tests/s015_0021_support.py`; `tests/test_s015_0021_negative_direct_sql.py`; `tests/test_s015_0022_contract.py`. The old positive controls and guardian tests are now `archive/tests_2026_10/test_s015_0021_positive_controls.py` and `archive/tests_2026_10/test_s015_postgresql_guardians.py`, not run by CI. The PKT-A-3 Datacron's warning about the old contract test describes its issue-time state; September corrections and current paths are distinguished in the [public crosswalk](../S015_PUBLIC_CROSSWALK.md).

**5 — Last recorded execution evidence:** The PKT-A-2 Datacron records 120/120 (78 negative, 34 positive, 8 guardian) on a fresh PostgreSQL 17.10 throwaway at implementation commit `859960d8`, and 163 triggers against a baseline of 83. The PKT-A-3 Datacron records gates 2–7 passed at Python 3.12.10 / PostgreSQL 17.10 against the verified candidate, every behavioural scenario as the non-superuser production role, with verification instruments held outside the repository. Both are recorded results at their named states; neither is a current-pass claim, and neither has been independently reproduced.

**6 — Slice-specific evidence source:** [`D-S015-PKT-A-2-GOVERNED-RECORDED-CHAIN-AND-BITEMPORAL-FOLD.md`](../holocron/datacrons/D-S015-PKT-A-2-GOVERNED-RECORDED-CHAIN-AND-BITEMPORAL-FOLD.md) and [`D-S015-PKT-A-3-INTEVIA-LINEAGE-CHAIN-ILC.md`](../holocron/datacrons/D-S015-PKT-A-3-INTEVIA-LINEAGE-CHAIN-ILC.md) (v0.8, a corrected record whose corrections are marked and dated). Current continuation: [Governed Organisations, Membership and Offices](../holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md).

**7 — Independent reproduction:** Not established by this crosswalk. An external byte-level read of the public repository on 2026-09-15 is recorded in the PKT-A-3 Datacron as the source of its corrections; it executed no tests.

**8 — Exact Human acceptance or closure source:** None. Implementation acceptance, Datacron acceptance and packet closure for both packets were recorded in their issue-time status blocks as not issued. PKT-A acceptance is not on the path forward, by Human ruling recorded in the PKT-A-2 Datacron.

**9 — Unresolved findings and deferrals:** The PKT-A-3 record is the source for September findings `U-14`, `BD-1`, `U-6`, `F-U21l-04`, the identity split, test contradictions, schema evolution and its design questions. They are not all restated here as present-day absence claims. PKT-B has delivered organisation actions and corrected tests since then. The current selected contract test still checks refusal of second-layer commitments while U-14 stands. This documentation pass makes no blanket closure claim; remaining foundation-finding reconciliation belongs with the Vision Chamber's ledger. Current office restrictions are in block 9 and the PKT-B Datacron.

**10 — Deployment, release, certification, and external-validation state:** Internal pre-alpha. The [shared boundary](#shared-deployment-and-external-validation-boundary) applies; this block establishes no deployment, release, certification, or broad external-validation state. The September record stated that no Organism or Circle was populated; that describes the historical state, not the organisation actions now recorded in PKT-B.

**11 — Explicit non-claims:** No operational organisation, completed second-layer commitment verification, complete ILC or general lineage-platform claim. Historical actor limitations must not be used to deny the organisation actions now recorded in PKT-B.

**12 — Last verification date:** 2026-11-01 for file locations only; recorded run dates remain those of their cited evidence.

**13 — Staleness trigger:** Any change to the qualified ref, cited evidence, Human decision, or unresolved-finding state — including the disposition of the items at field 9 in PKT-B.

### 9. PKT-B organisations, membership and offices

**1 — Capability family and bounded claim:** Recorded organisation actions through offices C5: membership, applications, founding, Birthing, governance, subscription feature access and office actions. No complete website journey or public-use approval is established.

**2 — Qualified repository ref:** `f829d1b2b714cb282d96a273fbd0887eac9c3522`.

**3–4 — Current implementation and related test paths:** All paths are relative to the repository root. Each row names its own coverage limit.

| Capability | Current implementation paths | Current related test files | Limit |
|---|---|---|---|
| Membership and final application outcomes | `src/intevia/services/organism_membership_service.py`; `src/intevia/services/organism_application_service.py`; `src/intevia/services/organism_application_authority.py`; `src/intevia/services/organism_application_reads.py` | `tests/test_seed_o24_application_terminal_finality.py` | The focused tests demonstrate final-outcome protection; they do not prove every membership or application obligation. |
| Founding, registration and explicit Birthing | `src/intevia/services/organism_formation_service.py`; `src/intevia/services/organism_formation_authority.py` | `tests/test_sr_definitions.py` | Behind-the-scenes actions, not a complete website. The cited file includes the founding regression, not full coverage of every formation action. |
| Governance formation and participation | `src/intevia/services/organism_governance_service.py`; `src/intevia/services/organism_application_authority.py` | `tests/test_sr_provider.py`; `tests/test_sr_office_actions.py` | Circle-specific office extensions and some participation-test evidence remain follow-up work. |
| Office definitions, nomination, consent and appointment | `src/intevia/services/organism_role_definition_service.py`; `src/intevia/services/organism_office_consent_service.py`; `src/intevia/services/organism_role_service.py`; `core/migrations/0051_sr_role_definitions.py`; `core/migrations/0052_sr_office_guard_widening.py` | `tests/test_sr_definitions.py`; `tests/test_sr_office_guards.py`; `tests/test_sr_provider.py`; `tests/test_sr_office_actions.py` | Custom offices remain held. SR-H adds the outstanding database protections before office user access. |
| Recorded requests and safe repeat handling | `src/intevia/services/command_intake.py`; `src/intevia/services/organism_command_support.py`; `core/migrations/0049_h100_command_intake.py` | `tests/test_sr_definitions.py`; `tests/test_sr_office_actions.py` | The selected office checks do not establish every command route. Stored consent-result hardening remains due. |
| Subscription-based feature access and complimentary beta access | `src/intevia/services/organism_entitlement_service.py`; `core/migrations/0046_se_entitlement_foundation.py`; `core/migrations/0047_sek1_platform_rule_statement_start.py`; `core/migrations/0048_se_entitlement_granted_event_guard.py` | No dedicated current witness claimed here | Feature access is not authority to act. The custom-office subscription-expiry journey still needs assurance. |

**5 — Last recorded execution evidence:** SR-H GitHub run [41352656205](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/41352656205), 134 product tests plus 19 deliberate-defect checks. No rerun is claimed by this document.

**6 — Packet evidence source:** [Governed Organisations, Membership and Offices](../holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md), with its [closing record](../holocron/datacrons/D-S015-PKT-B-CLOSING-RECORD.md).

**7 — Independent reproduction:** Not performed for this documentation update.

**8 — Human authority:** The Datacron records the Human Governor's decisions. Under the 19 October ruling, his committing or authorising commitment accepts that record, not unfinished work.

**9 — Unresolved work:** The SR-H database safeguards and the stored consent-result hardening landed at `02790ab8`; the reserved-office update safeguard awaits its physical test (FW-11). Custom offices are held pending subscription assurance; later Circle, law-in-force, naming, support and test-value work remain. See Datacron §9 and the [closing record](../holocron/datacrons/D-S015-PKT-B-CLOSING-RECORD.md) §4 for assigned homes.

**10 — Deployment and release:** Pre-alpha; the shared boundary applies.

**11 — Non-claims:** No complete website, universal test coverage or release readiness.

**12 — Last verification date:** 2026-11-01, documentation and path checks only.

**13 — Staleness trigger:** A changed base, run, Human decision or forward-work disposition.

### 10. The C series: governed Circles, laws, decisions and time

**1 — Capability family and bounded claim:** Behind-the-scenes services from 2 to 16 November 2026: Circles and their continuity; INTEVIA's own root organisation; laws in force, Policy and Guiding Intentions; the discussion forum and decisions by vote; elections; Board committees; and TIMED EVENTS with the INTEVIA Clock. No feature has a screen yet.

**2 — Qualified repository ref:** `e9b842e067c1ebe3dfda165d5e5170dc0de27907`.

**3–4 — Current implementation and related test paths:** All paths are relative to the repository root and were checked present at the ref above. Each row names its own coverage limit.

| Capability | Current implementation paths | Current related test files | Limit |
|---|---|---|---|
| Circles: operation, continuity when a Coordinator leaves, dormancy and reseat | `src/intevia/services/circle_commands.py`; `src/intevia/services/circle_participation.py`; `src/intevia/services/circle_work.py`; `src/intevia/services/organism_coverage.py`; `src/intevia/services/organism_recovery.py`; `src/intevia/services/organism_departure.py` | `tests/test_circle_operations.py`; `tests/test_c2_recovery.py`; `tests/test_circle_vacancy_episode.py`; `tests/test_circle_capacity_deadline.py` | This series delivered the services. The pages came later. The Datacron §9 lists the edge cases still to be tested at the time. |
| INTEVIA's root organisation (GENESIS) | `src/intevia/services/root_genesis.py`; `src/intevia/services/root_circles.py`; `src/intevia/services/root_continuity.py`; `src/intevia/services/root_publication.py` | `tests/test_root_organism.py` | A governed founding route with its three pinned source records (`docs/governance/root_genesis/`). At the close of the C series, nobody had run it on a host. The Alpha section below records the later founding on Production. |
| Laws in force, Policy publication and adoption, Guiding Intentions | `src/intevia/services/law_records.py`; `src/intevia/services/law_acts.py`; `src/intevia/services/library_laws.py`; `src/intevia/services/library_policy.py`; `src/intevia/services/guiding_intentions.py` | `tests/test_law_records.py`; `tests/test_law_acts.py`; `tests/test_library_laws.py`; `tests/test_guiding_intentions.py` | Resolves a cited provision to the exact version in force; INTEVIA does not interpret a constitution. The pages came later. |
| The discussion forum, Suggestions, the Clarity stage and decisions by vote | `src/intevia/services/discussion.py`; `src/intevia/services/discussion_posts.py`; `src/intevia/services/cq.py`; `src/intevia/services/cq_reads.py`; `src/intevia/services/cq_voting_state.py` | `tests/test_discussion_boards.py`; `tests/test_discussion_posts.py`; `tests/test_cq_clarity.py`; `tests/test_cq_decisions.py`; `tests/test_cq_authority.py`; `tests/test_cq_settings_authority.py` | A vote that approves a payment records the approval and moves no money. Some service messages still use an internal term for the vote; replacing it with "vote" is owed. |
| Elections | `src/intevia/services/elections.py` | `tests/test_elections.py`; `tests/test_election_mandates.py` | For the places a constitution names. A seat or office newly adopted by a vote does not yet create the arrangement an election needs (owed for Beta). |
| Board committees and their levels | `src/intevia/services/committees.py` | `tests/test_committees.py`; `tests/test_committee_chair_authority.py`; `tests/test_circle_committee_dormancy.py` | Authority is checked when a committee acts and when the act takes effect. No screen. |
| TIMED EVENTS and the INTEVIA Clock | `src/intevia/services/timed_events.py`; `src/intevia/services/timed_events_c2.py`; `src/intevia/services/timed_events_circle.py`; `src/intevia/services/timed_events_cmt.py`; `src/intevia/services/timed_events_cq.py`; `src/intevia/services/timed_events_elect.py`; `src/intevia/services/timed_events_handoff.py`; `src/intevia/services/timed_events_measures.py`; `src/intevia/services/clock.py` | `tests/test_timed_events.py`; `tests/test_intevia_clock.py`; `tests/test_intevia_clock_deadlines.py`; `tests/test_intevia_clock_readers.py`; `tests/test_intevia_clock_only_one.py`; `tests/test_intevia_clock_only_one_code.py` | Switched off on every host until a host rehearsal passes; no notices or email yet (T2). The moving test clock (`intevia_test_clock/`) exists only in owned test databases, which INTEVIA refuses to serve. |

**5 — Last recorded execution evidence:** main's GitHub run [43922648845](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/43922648845) at `e9b842e0`: 322 product tests plus 31 deliberate-defect checks, 38 of 38 qualification controls. No rerun is claimed by this document.

**6 — Packet evidence source:** [The C Series — Governed Circles, Laws, Decisions and Time](../holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md).

**7 — Independent reproduction:** Not performed for this documentation update.

**8 — Human authority:** The Datacron records the Human Governor's decisions. Under the 19 October ruling, his committing or authorising commitment accepts that record, not unfinished work.

**9 — Unresolved work:** See the Datacron §9 and §13. At the last documented check, the team still owed a physical test of the reserved-office update safeguard (FW-11). Edge cases are recorded as owed work and brought in when their function is next worked on.

**10 — Deployment and release:** Pre-alpha; the shared boundary applies. At that stage, TIMED EVENTS was off on every host.

**11 — Non-claims:** No screen, no host deployment, no notices or email, no universal test coverage, no release readiness.

**12 — Last verification date:** 2026-11-16, documentation and path checks only.

**13 — Staleness trigger:** A changed base, run, Human decision or forward-work disposition.

### 11. The ALPHA-PREP series: the first pages, the Board's decisions and the film

**1 — Capability family and bounded claim:** From 16 November to 3 December 2026, the first pages over the services of PKT-B and the C series, on a local Alpha (one computer, localhost): organisation, Circle, Board and office pages in light and dark; the office record and its ILC history reader; the Board's discussion from a Topic to a recorded result; the law pages and a Policy's publication and adoption; CARE's own account and setting; the local deployment the funder film *Six months later* was recorded on; and CI in six parts under an hour.

**2 — Qualified repository ref:** `b47064ffc15c2a10581185de3554b3bd5d60eadc`.

**3–4 — Current implementation and related test paths:** All paths are relative to the repository root and were checked present at the ref above. Some related tests are walked as use cases rather than run in CI (TAR-7); [`verification/ci_scope.json`](../../verification/ci_scope.json) decides which. Each row names its own coverage limit.

| Capability | Current implementation paths | Current related test files | Limit |
|---|---|---|---|
| Organisation, Circle, Board and office pages; light and dark modes | `core/organisation_pages.py`; `core/organisation_assistance.py`; `core/office_journey.py`; `core/ui_views.py`; `core/static/core/f0.css` | `tests/test_uc1_organisation_pages.py`; `tests/test_uc1_office_page.py`; `tests/test_uc1_appearance.py`; `tests/test_uc1_member_navigation.py` | One computer, localhost only. Page layout and wording are walked as use cases (TAR-7), not run in CI. |
| The office record, its history and the ILC history reader | `src/intevia/services/office_record.py`; `src/intevia/services/office_policy_history.py`; `core/ilc_pages.py`; `src/intevia/services/ilc_entry_read.py`; `src/intevia/services/ilc_roles.py`; `src/intevia/services/ilc_sources.py` | `tests/test_office_record_services.py`; `tests/test_office_record_guards.py`; `tests/test_ilc_entry.py`; `tests/test_ilc_roles.py`; `tests/test_ilc_sources.py`; `tests/test_ilc_care.py` | Each history row opens its ILC entry only for a reader allowed to see it. No page view is recorded. |
| The Board's discussion: Topics, Suggestions, Clarity, votes, results and the bundled ballot | `core/discussion_pages.py`; `core/discussion_forms.py`; `core/discussion_vote.py`; `core/discussion_edit.py`; `core/bundle_pages.py`; `core/home_discussions.py`; `src/intevia/services/bundled_ballots.py`; `src/intevia/services/vote_result_recovery.py` | `tests/test_board_discussion_readers.py`; `tests/test_board_discussion_audience.py`; `tests/test_cq_clarity.py`; `tests/test_c500_bundle.py`; `tests/test_c500_lost_response.py`; `tests/test_c644_home_cards.py` | Every member reads the Board's discussion; only Board members post. A due result is recorded by a member's press; TIMED EVENTS does not settle votes yet. A payment approval moves no money. |
| Law pages; a Policy's revision, publication and adoption | `core/law_pages.py`; `core/policy_pages.py`; `core/policy_suggestions.py`; `src/intevia/services/policy_work.py`; `src/intevia/services/policy_publication.py`; `src/intevia/services/policy_adoption.py`; `src/intevia/services/settled_policy.py` | `tests/test_law_acts.py`; `tests/test_policy_revision_pages.py`; `tests/test_policy_vote_pages.py`; `tests/test_policy_adoption_pages.py`; `tests/test_c500_policy_settlement.py` | Revises a Policy already in force; a first version of a new Policy is owed (December plan). |
| CARE: its own account, its office note, its setting and its suggestion | `core/migrations/0113_care_system_account.py`; `src/intevia/services/care_service.py`; `src/intevia/services/care_assistance.py`; `src/intevia/services/care_discussion.py` | `tests/test_c183_care_account.py`; `tests/test_c183_care_authority.py`; `tests/test_uc4_organisation_assistance.py`; `tests/test_c500_care_guidance.py` | CARE's words are composed by rule from the record; no language model is called. The Organisation Coordinator switches it on or off (a Board vote takes over in December). |
| The local Alpha deployment | `intevia/alpha_settings.py`; `email_foundation/mail.py`; `core/management/commands/setup_alpha_trustee.py` | `tests/test_ud_alpha_settings.py`; `tests/test_ud_alpha_database_family.py`; `tests/test_account_delivery.py`; `tests/test_alpha_trustee_setup.py` | Localhost and Alpha-named databases only; email to a local mail catcher. At that stage, operators used commands for founding, Birthing and registration. No one could found an organisation or open an account on the web. |
| CI under an hour, in six parts | `verification/ci_scope.py`; `verification/ci_scope.json`; `.github/s015_parts_gate.py`; `.github/workflows/s015-verification.yml` | `tests/test_ci_scope.py` | The parts and the combining check decide membership; TAR-7 moves use-case-covered claims out of CI. |

**5 — Last recorded execution evidence:** the series closed at `7a68a778` with 923 kept tests; the version named in this block adds C1-629, the CI work that opened the December programme. At `b47064ff`, pull-request run [47097478615](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47097478615) at `b47064ff`: 918 kept tests in six parts, 31 deliberate-defect checks and 38 of 38 qualification controls in every part; main's run [47103197093](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47103197093) passed. No rerun is claimed by this document.

**6 — Packet evidence source:** [The ALPHA-PREP Series — Screens, the Board's Decisions and the Film](../holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md).

**7 — Independent reproduction:** Not performed for this documentation update.

**8 — Human authority:** The Datacron records the Human Governor's decisions. He accepted its text (v0.3) on 3 December 2026, as recorded by the Vision Chamber (capture Z); the pending items its §14 lists were recorded at writing and are not changed by this. Under the 19 October ruling, his committing or authorising commitment accepts that record, not unfinished work.

**9 — Unresolved work:** See the Datacron §9 and §13, and the December plan.

**10 — Deployment and release:** At the version covered here, the pre-alpha software ran on one computer, on localhost. Block 12 records what changed.

**11 — Non-claims:** No online deployment, no founding or registration on the web, no language model in CARE, no notices or email for due work, no universal test coverage, no release readiness.

**12 — Last verification date:** 2026-12-03, documentation and path checks only.

**13 — Staleness trigger:** A changed base, run, Human decision or forward-work disposition.

### 12. The Alpha series: INTEVIA on the web

**1 — Capability family and bounded claim:** From 3 to 30 December 2026: accounts and two-factor authentication; finding, applying to and founding an organisation on the web; Circles, discussion and service work; Library documents, Reading Lists and Study Notes; scheduled Courses; the Board's offices, voting rules and elections; leaving and recovery; INTEVIA Support and the removal of personal data; a test site and Production. The header ref adds the fourth Beta landing, made after the series closed at `9022f6b2`.

**2 — Qualified repository ref:** `81a01739356ead8fe4f6c310950a52d4ee90fb00`.

**3–4 — Current implementation and related test paths:** All paths are relative to the repository root and were checked present at the ref above. Some related tests run at every landing and others only in the full run; [`verification/ci_scope.json`](../../verification/ci_scope.json) decides which. The paths are places to begin, not a complete list.

| Capability | Current implementation paths | Current related test files | Limit |
|---|---|---|---|
| Accounts, email confirmation, password recovery and two-factor authentication | `core/accounts`; `email_foundation/recovery.py`; `email_foundation/limits.py` | `tests/test_account_pages.py`; `tests/test_account_browser_forms.py`; `tests/test_second_step_service.py`; `tests/test_second_step_sign_in.py` | Two-factor authentication is compulsory for Coordinators. Sign-in with another provider is not built. |
| Finding an organisation, the Apply link, applying and the answer | `core/application_entry.py`; `core/application_reason.py`; `core/application_office.py`; `core/application_decision.py`; `src/intevia/services/application_notices.py` | `tests/test_application_entry.py`; `tests/test_application_screens.py`; `tests/test_application_emails.py`; `tests/test_apply_welcome.py` | One written reason; custom application forms are not built. |
| Founding an organisation on the web, and INTEVIA's own | `core/founding`; `src/intevia/services/root_genesis.py`; `src/intevia/services/root_circles.py` | `tests/test_founding_birth.py`; `tests/test_founding_conceive.py`; `tests/test_root_founded_by_its_instruction.py`; `tests/test_birth_without_board.py` | No Board opens below three people. INTEVIA's own founding ran on Production as a dress rehearsal. |
| Circles: birth, joining, discussion and Coordinator recovery | `core/circle_birth.py`; `core/circle_join.py`; `core/circle_recovery.py`; `src/intevia/services/circle_commands.py` | `tests/test_circle_birth_screen.py`; `tests/test_circle_join_screen.py`; `tests/test_circle_discussion_pages.py`; `tests/test_circle_coordinator_office.py` | Special Circles open only by a decision. |
| Service work and Service Projects | `core/service_pages.py`; `core/service_projects.py`; `core/service_work.py`; `src/intevia/services/service_work_authority.py` | `tests/test_service_pages.py`; `tests/test_service_projects.py`; `tests/test_service_work.py`; `tests/test_service_work_authority.py` | Whoever did the work cannot approve it. |
| Library documents, Reading Lists and Study Notes | `core/library_pages.py`; `core/reading_list_pages.py`; `core/study_note_pages.py`; `src/intevia/services/library_documents.py`; `src/intevia/services/personal_library.py` | `tests/test_library_document_publication.py`; `tests/test_library_document_reads.py`; `tests/test_personal_library_pages.py`; `tests/test_personal_study_notes_access.py` | Reading Lists and Study Notes are private to the reader. |
| Courses: curricula, schedules, seats and enrolment | `core/education_pages.py`; `core/education_enrolment.py`; `core/my_courses.py`; `src/intevia/services/education_scheduling.py`; `src/intevia/services/education_curriculum_commands.py` | `tests/test_education_curriculum.py`; `tests/test_education_scheduling.py`; `tests/test_education_enrolment_pages.py`; `tests/test_my_course_reading.py` | Evaluations are v1.1. No payment, certification or educator qualification. |
| The Board: offices, seats, voting rules, elections and the reasons for a decision | `core/board_offices.py`; `core/board_seats.py`; `core/voting_rules.py`; `core/election_pages.py`; `src/intevia/services/collective_voice.py` | `tests/test_board_offices.py`; `tests/test_board_seats.py`; `tests/test_board_floor.py`; `tests/test_election_second_pages.py`; `tests/test_collective_voice.py` | Constitution import and Board meetings are switched off on both sites. The reasons are not yet part of the ILC. |
| Leaving, and an organisation without a Coordinator | `src/intevia/services/organism_departure.py`; `src/intevia/services/organism_recovery.py` | `tests/test_organisation_recovery.py`; `tests/test_coordinator_volunteer.py` | A volunteer must be an active member. |
| INTEVIA Support and the removal of personal data | `core/support.py`; `core/support_look.py`; `core/removal.py`; `core/removal_tables.py`; `core/privacy_office.py` | `tests/test_support_requests.py`; `tests/test_support_look.py`; `tests/test_removal_decision.py`; `tests/test_removal_one_transaction.py`; `tests/test_privacy_office_501.py` | Support sees a named set of pages, and only when a Coordinator allows it. |
| Checking a record | `core/record_check.py`; `src/intevia/services/record_check.py` | `tests/test_record_check.py` | The comparison with a public list applies only where one is published. |
| The two sites, releases and the backup | `fly.toml`; `fly.production.toml`; `ops/fly/release.py`; `ops/fly/way_back.py`; `ops/fly/IF_A_RELEASE_FAILS.md`; `ops/backup/export.py`; `.github/workflows/offsite-backup.yml` | `tests/test_fly_warning.py`; `tests/test_fly_way_back.py`; `tests/test_fly_room_to_finish.py`; `tests/test_fly_database_binding.py` | The off-site backup's daily runs are not in service (`BACKUP_COMMISSIONED` is `no`), and no restore has been proven. The hourly stamp (`ops/stamp/`) is built and not in service. |
| CI in 17 parts, and the full run | `verification/ci_scope.json`; `.github/s015_parts_gate.py`; `.github/workflows/s015-verification.yml`; `.github/workflows/s015-full-run.yml` | `tests/test_ci_scope.py`; `tests/test_ci_full_run.py` | The full run is started by hand on one exact commit. |

**5 — Last recorded execution evidence:** At `81a01739`, pull-request run [52825278958](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52825278958) and main's run [52829341768](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52829341768) both passed. Each ran 2,694 tests in 17 parallel parts. A final check combined the results. Before a release to Production, a separate **full run** checks every kept test on one exact commit. The most recent full run was on `9022f6b2`, the version INTEVIA was born on. Run [52780731511](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52780731511) passed 4,073 tests. No full run has been made at the header ref, and no rerun is claimed by this document.

**6 — Packet evidence source:** [The Alpha Series — From One Computer to INTEVIA's Own Birth](../holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md).

**7 — Independent reproduction:** Not performed for this documentation update.

**8 — Human authority:** The Datacron records the Human Governor's decisions. Under the 19 October ruling, his committing or authorising commitment accepts that record, not unfinished work.

**9 — Unresolved work:** See the Datacron §9 and §13.

**10 — Deployment and release:** Pre-release. `9022f6b2` runs on the test site and on Production; the header ref runs on neither. The Human Governor is Production's only user. The team plans to open Beta between 7 and 12 January 2027. It will empty Production before opening access.

**11 — Non-claims:** Public use has yet to open. No restore has been proven. Board meetings, constitution import and the hourly stamp are off. CARE uses no language model. This block makes no claim of charges, legal compliance, universal test coverage or release readiness.

**12 — Last verification date:** 2026-12-30, documentation and path checks only.

**13 — Staleness trigger:** A changed base, run, release, Human decision or forward-work disposition.

## Static inventory note — September history

At the earlier September ref `4282ebcbc6c3b942c0b6c5efa8b3ff1a01ad73e0`, `git ls-files 'test_*.py' '**/test_*.py' | sort -u | wc -l` reports 97 tracked paths. Because a git pathspec `*` matches across directory separators, that figure includes three files matched through the directory name `intevia/test_postgresql_backend/`; 94 of the 97 are files whose own name begins `test_` (92 under `tests/`, plus the former core contract-test location and `intevia/test_settings.py`). Applying `^\s*(async\s+)?def\s+test_` to tracked Python files reports 805 textual test-definition matches. These are reproducible static inventory methods, not collection or execution, and neither figure is an executed-selection count.

For the census at the close of that packet, see [PKT-B §2](../holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md). It distinguishes the archive from active tests and measures volume, not coverage.

A full line census of the repository at implementation commit `5eb7783`, by category, with per-file identities and the script that produced it, is carried in the PKT-A-3 Datacron at §2 and will be carried by each subsequent Datacron at its own landing commit.

## Staleness and maintenance

This crosswalk becomes stale when the qualified ref changes, a cited evidence object is superseded, an exact Human decision changes a boundary, or an unresolved finding changes state. Datacron narratives should be linked rather than copied or silently reinterpreted.
