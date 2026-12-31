# INTEVIA v1.0 — Current Direction and Decision Gates

Status: current plans and decisions, with no promise of release  
Qualified repository ref: `81a01739356ead8fe4f6c310950a52d4ee90fb00`  
Last verified: 2026-12-30 (documentation and path review)  
Authority effect: none

## Purpose

This page explains what is in the repository, what is still undecided and when a Human must give approval. Proposals remain open until that decision.

## Established context

- INTEVIA v1.0 remains pre-release software. There are two sites. The team tries releases on the test site first. Only the Human Governor uses the live site, Production. The Alpha series (3 to 30 December 2026) added accounts and two-factor authentication, applying to join, founding an organisation on the web, discussion and service work in every Circle, Library documents, Courses, the Board's voting rules and elections, recovery when an organisation has no Coordinator, INTEVIA Support, and the removal of personal data. Committees have no pages of their own yet. INTEVIA was born on Production at 18:27:59 on 30 December, at `9022f6b2`. Both sites run that version. The commit at the top of this page adds the fourth Beta landing. Neither site runs it yet. [The Alpha Datacron](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md), [the ALPHA-PREP Datacron](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md), [the C-series Datacron](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md) and [the PKT-B Datacron](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md) give the evidence and limits.
- Being on the web is not permission for public use. Constitution import and Board meetings are switched off on both sites. TIMED EVENTS is not switched on by either site's settings in this repository. Custom offices remained held at the last documented check (16 November); this refresh did not recheck them.
- GitHub continuous integration (CI) is the evidence of record, in 17 parallel parts, with no run over an hour; it passed at the named base. A full run of every kept test is made on the exact version before a release to Production. Under test admission rule TAR-7, a test whose claim a use-case walk already covers is not admitted to CI; it goes on the use-case sheet instead, and CI admits hidden-risk claims only. The old suite is archived and not run. The route uses prepared database copies, or clone mode; see [the verification guide](docs/verification/README.md).
- The earlier PKT-A-2 and PKT-A-3 records preserve their September status and carried findings. They remain history, not a replacement for the current PKT-B account. S015 is not closed by this update.
- The S014 record retains its deferred `MAT-S014-01` finding and its issue-time acceptance status.
- The team uses **IDOPT (formerly IDOP)** to commission, check and record work. The name stands for INTEVIA Development Operating Protocol and Thinking. Older records and protocol filenames still use IDOP. Since 17 December 2026 the team has used a registry that a machine can check, first released as **IDOPT v1.0** and now at v1.1. See [the Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) for the story of how it came about.

## Agreed next work and longer-term direction

The Alpha series (3 to 30 December 2026) carried out most of the December plan and put INTEVIA on the web; [its record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md) lists what was built and, in §9, what remains owed. The ALPHA-PREP series before it delivered the first pages and the funder film *Six months later*; [its record](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md). The C series before that carried out the C, R, Circles and decision-by-vote work of the 1 November re-plan; [its record](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md).

1. **The next step is to open the Beta.** The team aims to open between 7 and 12 January 2027. The dates may change. Before then, the team plans to try its first restore from a backup, on 2 January, finish the privacy notice, and publish a Library page on what to do when a record does not match. It also plans to complete the fifth Beta landing and combine the database migrations into one. When the Beta opens, the team will empty the live site and found INTEVIA there for good. Applications are already open: charities and community groups can [apply to test the Beta](https://www.openintevia.org/apply), free of charge.
2. **After the Beta opens:** Board meetings, sealed deliberation, and a banner on INTEVIA's emails.
3. **Named for v1.1:** subscriptions and billing, Course evaluations, partners, the Townhall Tool, and a subscribing organisation's own email banner. Ordinary Board governance stays free.
4. Edge cases are recorded as owed work and brought in when their function is next worked on, so that ordinary use comes first. The Alpha record §9 lists the work still owed when Alpha closed.

Later S015 work, wider product hardening, HPCC curriculum and educator formation, and future public, funding, cohort and deployment decisions remain subject to their own commissions and Human decisions. HPCC means HAT Practitioner Certification Curriculum. This document adds no scope or delivery deadline.

The September roadmap listed pre-PKT-B questions about identity, authority and history verification. That was the starting backlog. This refresh does not declare all of it closed; the Vision Chamber should reconcile any remaining finding against the current ledger before it is commissioned again.

## Human decision gates

Exact Human authority is required before:

1. selecting or reordering programme priorities;
2. authorising a repository mutation, commit, or push;
3. changing a Slice, packet, or finding state;
4. accepting a packet or Slice, or closing one;
5. claiming deployment, release, external validation, productisation, or production readiness;
6. launching a Circle within an Organism, or populating an Organism;
7. activating HPCC certification or educator qualification; or
8. making a public funding or feasibility claim that exceeds cited evidence.

The mutation/commit/push gate is the programme's standard execution gate. It is not evidence that any direction candidate has been selected.

## Reading routes

- Current evidence-state navigation: [`docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md`](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md)
- Selected factual repository events: [`CHANGELOG.md`](CHANGELOG.md)
- Governance navigation: [`GOVERNANCE_INDEX.md`](GOVERNANCE_INDEX.md)
- Earlier foundation lineage records: [`D-S015-PKT-A-2-GOVERNED-RECORDED-CHAIN-AND-BITEMPORAL-FOLD.md`](docs/holocron/datacrons/D-S015-PKT-A-2-GOVERNED-RECORDED-CHAIN-AND-BITEMPORAL-FOLD.md) and [`D-S015-PKT-A-3-INTEVIA-LINEAGE-CHAIN-ILC.md`](docs/holocron/datacrons/D-S015-PKT-A-3-INTEVIA-LINEAGE-CHAIN-ILC.md)

- Current record: [The Alpha Series — From One Computer to INTEVIA's Own Birth](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md)
- ALPHA-PREP record: [The ALPHA-PREP Series — Screens, the Board's Decisions and the Film](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md)
- C-series record: [The C Series — Governed Circles, Laws, Decisions and Time](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md)
- PKT-B record: [Governed Organisations, Membership and Offices](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md)

## Non-claims

This document is not a delivery schedule, release promise, funding commitment, cohort, Circle or Organism announcement, certification announcement, or statement that work through S015 is Human-accepted or closed.
