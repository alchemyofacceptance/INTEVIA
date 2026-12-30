# INTEVIA — Governance Navigation Index

Status: live root-level inspection aid  
Qualified repository ref: `81a01739356ead8fe4f6c310950a52d4ee90fb00`  
Last verified: 2026-12-30 (documentation and path review)  
Authority effect: none

## How to read this index

Use this index to find the source for a rule or decision. Check the source itself to see whether it still applies. Listing a document here gives it no authority, ratifies nothing and leaves Human decisions unchanged. It cannot establish which text is canonical.

For each object, distinguish:

- path presence;
- document status stated by that object's own bytes;
- verification method and date;
- exact authority source, if any; and
- limitations on what the index can establish.

For the current position and its limits, see [the README](README.md#current-position).

The team uses **IDOPT (formerly IDOP)** to commission, check and record work. The name stands for INTEVIA Development Operating Protocol and Thinking. Older records and protocol filenames still use IDOP. Since 17 December 2026 the team has used a registry that a machine can check, first released as **IDOPT v1.0** and now at v1.1. See [the Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) for the story of how it came about.

## Primary routes

| Route | Path | Purpose | Verification boundary |
|---|---|---|---|
| Public front door | [`README.md`](README.md) | Public orientation and evidence boundaries | Path and candidate text only |
| Current direction | [`ROADMAP.md`](ROADMAP.md) | Direction candidates and Human decision gates | Not a commitment or release roadmap |
| Selected change record | [`CHANGELOG.md`](CHANGELOG.md) | Factual repository-event navigation | Not a release or lifecycle ledger |
| Current implementation crosswalk | [`docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md`](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md) | Atomic evidence-state navigation | Derivative; creates no authority |
| The Human-AI Team | [`docs/governance/HAT_THE_HUMAN_AI_TEAM_v0_3.md`](docs/governance/HAT_THE_HUMAN_AI_TEAM_v0_3.md) | The operating practice: one Human, ten AI functions, the cycle, the open-set rule | Working practice; not a product, not a standard |
| Governance corpus index | [`docs/governance/governance-index.md`](docs/governance/governance-index.md) | Live governance-document navigation | Indexing is not authority |
| Constitutional core | [`docs/constitution/`](docs/constitution/) | Ratified GRP-13 charters, doctrines and the amendment cycle | Each object's own status line governs |
| Policy instruments | [`governance/policies/`](governance/policies/) | Pre-alpha policy instruments cited by Slice records | Draft or not-deployed by their own statement |
| Architecture entry point | [`architecture/README.md`](architecture/README.md) | Conceptual architecture and current-boundary routing | Architecture intent is not implementation state |
| Command orientation | [`docs/internal/COMMAND_INDEX.md`](docs/internal/COMMAND_INDEX.md) | Static map of command and documentation surfaces | Listing does not activate a command |
| Slice and packet Datacrons | [`docs/holocron/datacrons/`](docs/holocron/datacrons/) | Bounded lineage records | Each record controls only its declared boundary |
| Superseded documentation | [`docs/superseded/`](docs/superseded/) | Documents replaced by later ones, retained as lineage | Nothing in it is live; each file's own status line is historical |

## Governance standards and constitutional routes

- [`docs/governance/markdown-standard.md`](docs/governance/markdown-standard.md)
- [`docs/governance/contribution-standard.md`](docs/governance/contribution-standard.md)
- [`docs/governance/script-execution-standard.md`](docs/governance/script-execution-standard.md)
- [`docs/governance/intevia-runtime-constitution.md`](docs/governance/intevia-runtime-constitution.md)
- [`docs/governance/runtime-continuity-governing-law.md`](docs/governance/runtime-continuity-governing-law.md)
- [`docs/governance/Architectural-Re-Inhabitation.md`](docs/governance/Architectural-Re-Inhabitation.md)
- [`docs/governance/proposals/GP-07-co-evolution.md`](docs/governance/proposals/GP-07-co-evolution.md) — a proposal; its own text states it is not canonical until ratified
- [`docs/constitution/`](docs/constitution/) — including the Interoperability Principle and the CARE ontology, relocated here in September from `core/migrations/governance/` by their own stated status

The presence of a file in these routes does not itself prove ratification or current applicability. Read the object's own status and exact Human-authority source.

## Lineage held outside the repository

The Whurthy excavation — the evidence trail, sealed evidence packages, timestamp captures and lineage synthesis for the predecessor system that inspired INTEVIA's Events domain — is held on the programme's Drive (`05_WHURTHY_ARCHIVE` and the `Whurthy` working folder) and is not in this repository. Whurthy inspired the Events domain; it did not form it. INTEVIA's Events are their own, more evolved set of requirements and diverge from Whurthy in significant ways. Named placeholders for that lineage were removed from the repository in the September reconciliation; whether a repository lineage document is written from the Drive material is a future Human decision.

Start with [The Alpha Series — From One Computer to INTEVIA's Own Birth](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md), covering 3 to 30 December 2026. The preceding stages were [The ALPHA-PREP Series — Screens, the Board's Decisions and the Film](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md), covering 16 November to 3 December 2026, and [The C Series — Governed Circles, Laws, Decisions and Time](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md), covering 2 to 16 November 2026. For the earlier PKT-B work, read [Governed Organisations, Membership and Offices](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md). §8 explains the six test admission rules (TAR) in force at the time, the archived suite and the GitHub evidence. Current checks use database copies. See [verification](docs/verification/README.md). The PKT-B [closing record](docs/holocron/datacrons/D-S015-PKT-B-CLOSING-RECORD.md) covers SR-H, the accepted re-plan and where each unfinished item goes. The Human Governor closed PKT-B on 1 November 2026.

## Index maintenance rules

- Use Carmian Owen's current legal name in live navigation.
- Preserve superseded names inside sealed historical evidence unless corrected through an authorised wrapper or erratum.
- Human authority must be evidenced by the applicable ruling. Under the 19 October ruling, the Human Governor committing or authorising commitment of a Datacron accepts that record; it does not accept unfinished product work. See [the PKT-B acceptance boundary](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md). Earlier acceptance markers remain historical evidence. AI agreement never constitutes a decision.
- A superseded document moves to `docs/superseded/` and is not deleted; lineage is retained.
- Do not present self-verification as independent verification.
- Do not infer current execution from test definitions or historical results.
- Do not infer acceptance, closure, release, certification, or publication from repository presence.
- Record staleness whenever the qualified ref, target path, evidence object, or Human decision changes.
