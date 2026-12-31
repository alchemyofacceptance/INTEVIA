# Verifying INTEVIA's database foundations

This folder explains how the software decides whether a run passes. It also holds reports of the runs it accepted. You can read them without the team’s conversations.

For the current position and its limits, see [the README](../../README.md#current-position).

The team uses **IDOPT (formerly IDOP)** to commission, check and record work. The name stands for INTEVIA Development Operating Protocol and Thinking. Older records and protocol filenames still use IDOP. Since 17 December 2026 the team has used a registry that a machine can check, first released as **IDOPT v1.0** and now at v1.1. See [the Alpha record](../holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) for the story of how it came about.

---

## Start here

| If you want to know… | Read |
|---|---|
| the September design and its historical pass boundary | [Report 1 — Design](reports/REPORT_1_DESIGN_v1_0.md) |
| what the September implementation and review recorded | [Report 2 — Implementation](reports/REPORT_2_IMPLEMENTATION_v1_0.md) |
| the historical September developer-machine result | [Report 3 — Local qualification](reports/REPORT_3_LOCAL_QUALIFICATION_v1_0.md) |
| the historical September GitHub result | [Report 4 — CI qualification](reports/REPORT_4_CI_QUALIFICATION_v1_0.md) |
| the exact decision rules a consumer must apply | **[CONSUMER_REQUIREMENT_v1_2.md](CONSUMER_REQUIREMENT_v1_2.md)** |

## Current suite and evidence

GitHub continuous integration (CI) is the evidence of record for the exact candidate. Since 1 December 2026 no run may exceed an hour (target under 45 minutes), and since 9 December the kept suite runs as 17 parallel parts selected by [`verification/ci_scope.json`](../../verification/ci_scope.json). At `81a01739`, pull-request run [52825278958](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52825278958) and main's run [52829341768](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52829341768) both passed. Each ran 2,694 tests in 17 parallel parts. A final check combined the results. Before a release to Production, a separate **full run** checks every kept test on one exact commit. The most recent full run was on `9022f6b2`, the version INTEVIA was born on. Run [52780731511](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/52780731511) passed 4,073 tests.

**Which tests run when?**

- The **landing set** runs on every change.
- The **archived set** runs only as part of a full run. These tests are still in use. The old suite described below is separate.

At `9022f6b2` the two sets held 3,025 and 1,048 tests respectively. At `81a01739` they hold 2,694 and 1,515. The Human Governor authorised moving 467 tests to the full run only, and the fourth Beta landing added 136 tests.

**Release limit.** The team has yet to run the full set on `81a01739`. A release of that version to Production cannot begin until it does.

Neither set includes the 284 tests of pages and journeys set aside on 1 December. People walk those journeys themselves. The registry also holds 31 deliberate-defect checks.

Earlier points, for comparison. At `b47064ff` (after C1-629, which followed the ALPHA-PREP series' close at `7a68a778` with 923 kept tests), pull-request run [47097478615](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47097478615) ran 918 kept tests (177, 159, 166, 178, 121 and 117 by part), with 31 deliberate-defect checks and 38 of 38 qualification controls in every part; main's run [47103197093](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47103197093) passed. At `e9b842e0` (16 November), main's run [43922648845](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/43922648845) recorded 322 product tests in one job. At SR-H, run [41352656205](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/41352656205) recorded 134 product tests and 19 deliberate-defect checks. These are the registry entries: each deliberately introduces a fault to show that a selected test detects it. New tests follow the test admission rules TAR-1 to TAR-7. Under TAR-7, a test whose claim a use-case walk already covers is not admitted to CI; it goes on the use-case sheet instead. CI admits hidden-risk claims only: authority, privacy and disclosure, record integrity, migrations and database guards, security and output escaping, and the ILC reader.

The old suite of about 1,800 tests was archived on 29 October and is not run. Reuse is selective and must follow the [archive restrictions](../../archive/tests_2026_10/00_ARCHIVE_RECORD.md), including the named test that must never run again. A smaller suite is not proven to give equivalent coverage.

The [current workflow](../../.github/workflows/s015-verification.yml) and [run requirements](../operations/RUN_REQUIREMENTS.md) describe the current route. The reports below retain September evidence; their old test totals and eight-step description are not the current selection.

## The governing contract

**`CONSUMER_REQUIREMENT_v1_2.md` governs.** SHA-256
`19985675fca35f97ca51ba6dec64d5f1311c999a71d26063f502e992a70c1466`.

It is **authoritative over its implementation**: where [the gate](../../.github/s015_gate.py) and this statement differ,
the statement governs and the difference is a defect in the gate. The rules are not to be inferred from
the code.

| File | Status |
|---|---|
| `CONSUMER_REQUIREMENT_v1_2.md` | **governing** |
| `CONSUMER_REQUIREMENT_v1_0.md` | **historical** — the version the first qualifications were taken against. Retained for provenance. It does not govern |

Versions v0.5 to v1.1 were prepared and superseded before or without adoption and are not in the
repository; their history is described in Report 2.

## How a run is qualified

1. The GitHub workflow verifies the exact candidate, prepares Python 3.12 and PostgreSQL 17, and checks that PowerShell 7 and Node.js are available. It extracts the startup code from the committed version and verifies it before running.
2. The route checks its tools, the selected live tests, database ownership and locking, and each deliberate-defect entry. It records outcomes and cleanup. The old eight-step count is historical.
3. A separate decision program reads each part's records. A combining `s015` check ([`.github/s015_parts_gate.py`](../../.github/s015_parts_gate.py)) then passes only if every part qualified and the parts together ran exactly the whole kept suite. GitHub requires that combined check. A route exit of zero alone cannot make the check green.

Ordinary test failures do not enable fail-fast: the selected tests run so related failures can be seen together. Isolation or safety failures can stop execution. Unreached checks cannot count as a complete pass. The [run requirements](../operations/RUN_REQUIREMENTS.md) govern the details.

## The controls

[The gate controls](../../.github/gate_conformance.py) are separate from product tests. The September design recorded **49 permanent controls**: a valid positive that must
be preserved, plus omitted, duplicated, malformed, mistyped, contradictory and incomplete evidence. Each
was exercised through both ways of invoking the gate — 98 decisions in that recorded design.

## September qualified state — historical record

| | |
|---|---|
| Merge commit on `main` | [`57015b13739aaedabf51f792ed0684bae18428e1`](https://github.com/alchemyofacceptance/INTEVIA/commit/57015b13739aaedabf51f792ed0684bae18428e1) |
| Qualified candidate | [`faea7d29ae9bd4d7581e6596a3cb7e86318f822f`](https://github.com/alchemyofacceptance/INTEVIA/commit/faea7d29ae9bd4d7581e6596a3cb7e86318f822f) |
| Qualified tree | `84aea3aa1d6114ae38c5918e3e066c8d0950a6c4` — verified equal to `main`'s tree after merge |
| CI run | [actions/runs/35436023009](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/35436023009) — 118s, check `s015` SUCCESS |
| Pull request | [#3](https://github.com/alchemyofacceptance/INTEVIA/pull/3), merged 2026-09-19 |
| Tests executed | 264 across eight control steps, on both surfaces |

## Running it yourself

```
pip install -r requirements-verification.txt
```

For an authorised diagnostic run, follow [the current route guide](../../verification/README.md) and [run requirements](../operations/RUN_REQUIREMENTS.md). The environment needs PostgreSQL and a role able to create and drop disposable databases; the GitHub workflow also requires Python 3.12, PowerShell 7 and Node.js.

The route's self-check step, called SELF, builds one application database from scratch by applying the database changes in order, records it as a run-owned template, then uses copies for its tests and final inspection. This is clone mode. A missing or inconsistent template causes refusal, never a silent fresh-build fallback. Named empty control probes are the approved exception. Ownership checks and cleanup still apply.

Local diagnosis does not replace the qualifying GitHub run. Do not use an old report's invocation to claim current qualification.

## What a passing check does not mean

It is not review, landing, external reproduction, or acceptance of the wider product. It is evidence, at
the checked properties, for the tested file tree and environment. The limitations are stated in Report 1
§5 and Report 2 §8 — including that **nothing in an evidence package is signed**, so a package rewritten
wholly and consistently would satisfy every check.
