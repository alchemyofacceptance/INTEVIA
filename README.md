# INTEVIA

**Decide together. Remember why.**

INTEVIA is open-source software that helps organisations make decisions together and keep the reasons behind them.

**Applications to test the Beta are open.** They are for charities and community groups that would like to try INTEVIA with a real Board decision. Testing is free, and you do not need an INTEVIA account to apply.

**[Apply to test the Beta](https://www.openintevia.org/apply)**

**The Beta, our first trial with other organisations, has not opened yet.** We plan to open it between 7 and 12 January 2027. The live site is up, and today only its founder uses it. INTEVIA itself was founded there on 30 December 2026 at 18:27:59, as a dress rehearsal. The site will be emptied when the Beta opens.

### Six months later, could a new trustee explain the Board's decision?

The Treasurer has left. A charity needs an £84 door repair, and its Policy says the Treasurer approves ordinary payments. What happens now?

In the film *Six months later*, the Board revises its Policy and approves the repair in one vote. Six months later, a trustee who missed the vote follows the decision back to the rule and the reasons behind it.

CARE spotted the gap and suggested what to do. CARE is INTEVIA's built-in assistant (the Circular Automated Response Engine). It follows rules and does not use a language model. It never decides, and any organisation can switch it off.

**[Watch *Six months later* — 5 min 58 s, with captions](https://youtu.be/uaj3X-7c8MU)**

*Recorded on an early version, running on one computer. The charity and its people are fictional. INTEVIA records that a payment was approved; it never holds or moves money.*

## Where to go next

| If you are… | Go to |
|---|---|
| **a Chair, a trustee or someone who works for a charity** | [How INTEVIA works](docs/library/HOW_INTEVIA_WORKS_v1_1.md), in plain English. Then read [what you should know first](#what-you-should-know-first), below |
| **a funder or an assessor** | [The guide for funders and assessors](docs/ASSESSOR_GUIDE.md): what exists today, what is still a plan, and how to check |
| **curious how it was built** | [The story of December](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md): one computer, some failed releases, and a birth |
| **a developer or a technical reviewer** | [For technical reviewers](#for-technical-reviewers), further down |

## What you should know first

- **Keep your usual minutes.** INTEVIA is unfinished, and the Beta is a trial.
- **Some things are switched off.** A Board can discuss a proposal and vote on it. Running a Board meeting in INTEVIA, and reading in a constitution clause by clause, are built and switched off.
- **Backups are not proven yet.** A backup kept away from the site is built, and its daily runs have not started. We have not yet proved that we can restore one. The first test is planned for 2 January 2027.
- **The privacy notice is not finished.** It is one of the things to do before the Beta opens.
- **Nobody outside the team has used INTEVIA yet.**

## What INTEVIA is for

Who belongs? Who can decide? How do they reach a decision? What gives someone permission to act, and what happens if circumstances change?

In most organisations, the answers are scattered across constitutions, minutes, spreadsheets and everyday habits. Someone has to piece the story together afterwards, if they can.

**INTEVIA keeps the rules, membership, decisions and activities in one history.** You can check why an action went ahead or why it was refused. You can see who made the decision, when they made it and which rule gave them authority.

**AI agreement is never a decision and supplies no authority.** INTEVIA limits what AI can do. Helping organisations govern the AI they use in their own work is still a design goal.

INTEVIA is being built for charities, community groups, other non-profits and businesses. It has no customers yet and has not been proven in everyday use.

- The **adopting organisation** runs INTEVIA and answers for its own conduct.
- **Participating members** belong to the organisation. They take part, exercise authority and may disagree.
- The **wider community** may benefit from the work without taking part in governance.

## What a person can do

- **Join.** Make an account, confirm an email address, set up two-factor authentication, find an organisation or follow its Apply link, and apply. A Coordinator answers, and the applicant is told.
- **Found an organisation** on the web, with a Board of at least three people when it is ready for one.
- **Take part.** Discuss matters in working groups, called Circles. Take on practical tasks, write for the shared Library, keep a private Reading List and Study Notes, and follow a Course.
- **Govern.** Take the Board's voting rules from the constitution, fill seats, hold elections and record Policies. In the next update, the reasons for a decision are kept with it.
- **Get help, or leave.** Ask INTEVIA Support, leave an organisation, and ask for personal data to be removed.

## Who has looked at this so far

Interest is small so far. A few people outside the team have responded publicly to the film or article. A governance professional's comments shaped how INTEVIA records a Board's reasons. Raul Rodriguez Mesia, a software engineer, has read this page and agreed to test the Beta. He says "the main things still left to prove are the classic final-mile gates". An organisation we approached, which advises charities on AI, asked for a demonstration. None of this is an endorsement.

---

## For technical reviewers

**If you are not a technical reviewer, you can stop here.** The rest of this page has version codes and engineering records.

### Current position

**30 December 2026, main `81a01739356ead8fe4f6c310950a52d4ee90fb00`.** INTEVIA is pre-release software being built toward v1.0. It runs on two sites: a test site, where each release is tried first, and the live site, called Production. Both are set to run in London. Only the Human Governor, Carmian Owen, uses Production today, and nothing here authorises public use.

**What is on the sites.** Both run `9022f6b2`, the version on which INTEVIA was born and the Alpha closed.

**What is in the repository.** This page covers `81a01739`. It adds the fourth Beta landing, which records the reasons behind a decision and the work it starts. Neither site has this update yet.

The [Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md) tells how INTEVIA went from one computer to its own birth, from 3 to 30 December: what was built, how it was checked, what went wrong and what remains. The [ALPHA-PREP record](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md) covers the first pages and the film, from 16 November to 3 December. The [C-series record](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md) covers the services beneath them, from 2 to 16 November. The [PKT-B record](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md) and its [closing record](docs/holocron/datacrons/D-S015-PKT-B-CLOSING-RECORD.md) remain the records of the packet before it. Opening the Beta is the agreed next work; see [the roadmap](ROADMAP.md#agreed-next-work-and-longer-term-direction). None of this authorises public deployment or claims a completed product.

### Where to look

| If you are… | Read |
|---|---|
| **checking what Alpha delivered** | [the Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md) — joining, founding on the web, the Board's rules, the two sites and the birth, with their evidence and limits |
| **asking how AI was used to build it** | [the journey to IDOPT v1.0](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) and [the mistakes the team recorded](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#10-corrections-recorded-against-the-seats--mistakes-and-what-changed) |
| **checking the first pages and the film** | [the ALPHA-PREP record](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md) — the Board's decisions on screen |
| **checking the services beneath them** | [the C-series record](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md) — Circles, laws, decisions by vote, elections, committees and time |
| **checking the engineering** | [docs/verification](docs/verification/README.md) — a re-runnable verification route whose result is decided by a program separate from the one producing the evidence, with the evidence retained |
| **tracing foundations to commits** | [the public S015 crosswalk](docs/S015_PUBLIC_CROSSWALK.md) — PKT-A foundations, PKT-B, the C series, the ALPHA-PREP series and the Alpha series, with their evidence and limits |
| **unfamiliar with the terminology** | [the plain-language glossary](docs/public/GLOSSARY.md) — a navigation aid, not an authority source |
| **assessing evidence states** | [the Current Implementation Crosswalk](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md) — navigation, not authority |
| **a developer wanting to run it** | [Provisioning a local instance](#provisioning-a-local-instance) — set up INTEVIA on your own computer |

A passing check tells you what passed on that version of the code in that environment. Review, independent reproduction and acceptance of the wider product each need their own evidence.

## The layer this works at

An organisation that connects its rules to its actions has to answer the same questions about the
AI-assisted work inside it as about anything else. Model-level safety matters; this is the
complementary layer — the system of work around the model.

The question is whether AI-assisted work can show:

- who authorised it;
- what boundary constrained it;
- what changed and why;
- what evidence supported the change;
- where Human judgement re-entered;
- what remains unresolved;
- what can be corrected or recovered; and
- what claim can safely be made.

Governance that cannot be inspected becomes trust theatre. **INTEVIA does not remove the Human from
responsibility; it makes Human responsibility visible.**

## Repository posture

This public repository holds the **internal pre-release build** of INTEVIA v1.0. The Human Governor oversees development. Earlier records describe the pre-alpha stages.

The code builds on the Alpha series. At main `81a01739356ead8fe4f6c310950a52d4ee90fb00` it includes accounts, applications, founding on the web, the Board's rules and elections, service work, the Library, Courses, Support, and two sites on the web. It rests on the ALPHA-PREP series' first pages, the C series' governed Circles, laws and decisions, and PKT-B's organisations, membership and offices. The [Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md) explains the capabilities and the remaining restrictions; the [ALPHA-PREP record](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md), the [C-series record](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md) and the [PKT-B record](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md) keep their own.

It also contains implementation and test-definition paths from earlier work: Identity, Events, Services, Library, CARE, contribution lineage, profile effect, and a bounded Education Course-definition slice.

## What this repository currently lets you inspect

You can inspect the source, database changes and tests for the foundations below. Joining, founding an organisation, scheduled Courses and the Board's work now have pages on the web. This pre-release build has not been qualified for live organisational use.

Each unit is designed, reviewed and verified under the Human Governor's authority. **Designated** names the controlling design; **implemented** means built; **landed** means included on `main`; **accepted** records the applicable Human decision. A file being present proves neither verification nor acceptance. Under the standing 19 October ruling, the Human Governor committing or authorising commitment of a Datacron accepts that record. It does not accept unfinished product work. See the [PKT-B record](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md).

That is materially beyond the repository's earlier runtime-seed stage. It is not evidence that every defined test currently passes, that every historical result has been independently reproduced, or that INTEVIA is open for public use, release-ready, externally validated, or complete.

The repository currently records:

- source and migration paths associated with governed implementation;
- test-definition paths whose presence is distinct from test execution;
- **a verification route, its qualification decision and its retained evidence**, for the S015 foundations;
- Slice and packet Datacrons that preserve bounded evidence and lineage;
- constitutional, governance, architecture, HPCC (HAT Practitioner Certification Curriculum), and public-language surfaces; and
- exact Human decisions where a Human-issued source is present.

For the evidence states behind any capability statement, use the [Current Implementation Crosswalk](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md). The crosswalk is navigation, not authority.

## Read by purpose

- **Developers:** begin with this README, then the [architecture entry point](architecture/README.md) and [implementation crosswalk](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md).
- **Funders and assessors:** begin with [the assessor guide](docs/ASSESSOR_GUIDE.md), then the repository posture above, then inspect the crosswalk's separate fields for repository presence, test definitions, recorded execution, Human acceptance, unresolved findings, and non-claims.
- **Governance readers:** use the [root governance index](GOVERNANCE_INDEX.md), the [governance navigation index](docs/governance/governance-index.md), and the exact constitutional or Human-issued sources they identify.
- **AI assessors:** do not compress path presence, test definitions, recorded execution, independent reproduction, Human acceptance, unresolved deferral, and release readiness into one maturity label. The [Alpha Datacron](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md), the [ALPHA-PREP Datacron](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md), the [C-series Datacron](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md), the [PKT-B Datacron](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md) and the earlier packet records carry their own status and limits; read those before the code.

## The Human-AI Team (HAT)

INTEVIA is developed through the Human-AI Team, or HAT: **one Human and ten AI functions, separated so they can check each other.** The Human is not one of the ten. Consequential decisions are attributable to a named Human, and **AI agreement never constitutes a decision.**

- **Authority** — the *Human Governor*: purpose, scope, rulings, reserved questions, acceptance. Final authority.
- **Coordination and construction** — *Vision Chamber* (understanding, coordination, briefs and carriers, the whole open set put to the Human), *Lead Designer* (constructs the design object; separated from coordination because combining them hides errors), *Making Engine* (bounded implementation and empirical work, with only the authority actually granted).
- **Examination** — *Reviewer* (correspondence, coherence, completeness; leaves repair to the builder), *Adversator I* (sustained adversarial examination), *Adversator II and III* (independent attack with other returns withheld; their value depends on what they were shown and when, which is declared).
- **Custody, retrieval and production** — *Drive Custodian* (places durable objects, halts on any difference from the instruction), *Curator* (finds and reports what exists, without ruling on it), *Scriptorium* (renders governed objects for publication; corrects within declared limits and reports every change; never decides what may be claimed).

The practice is written at [HAT — The Human-AI Team v0.3](docs/governance/HAT_THE_HUMAN_AI_TEAM_v0_3.md), including the cycle (construction → review → correction → review closure → adversarial examination → Human ruling), the rule that a seat may not decide which reserved questions reach the Human, and the evidence for why separated functions catch what a single seat cannot see in itself. HAT is a working practice, not a product, not a standard, and not a claim that AI output is trustworthy — the opposite: it assumes individual seats will err and structures the work so errors surface.

**How the team hands work over.** An AI's memory is limited, so work passes from one long conversation to the next. In December, work kept being lost on the way. The team introduced **IDOPT v1.0**, now at v1.1. This registry lists the records and recurring jobs so a machine can check them. The next conversation can pick up where the last one left off. It has not ended every lapse, and its effect has yet to be measured. [The journey to IDOPT v1.0](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) tells the story.

> **Delegation without governance is authority drift.**

## Evidence boundary

Repository evidence must be read by class:

- a path at an exact ref establishes repository presence only;
- test code establishes test-definition presence only;
- a cited run establishes only the recorded result, scope, actor, date, and repository state it names;
- a Slice or packet record establishes only its declared technical boundary;
- Human acceptance or closure requires an exact Human-issued source; and
- documentation creates no implementation, validation, acceptance, promotion, release, or publication authority.

At the PKT-B base, the [PKT-B census](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#2-identity) counts repository text and distinguishes the archive from the live tests. It is a measure of volume, not protection.

**GitHub continuous integration (CI) provides the official test results.** The checks for `81a01739` passed on both the pull request and main. The kept suite runs as 17 parallel parts under a combining check, and no CI run may exceed an hour (Human Governor, 1 December 2026). Each landing runs a smaller set. Before a release to Production, the team runs every kept test on the exact version it plans to release. Under test admission rule TAR-7, CI checks only risks that a person walking through the software cannot see. If a walk already covers the question, the test goes on the use-case sheet instead. Listing it there does not prove anyone has walked it. The current counts and runs are kept in one place, [the verification guide](docs/verification/README.md#current-suite-and-evidence). Each part builds one database template and uses disposable copies of it, called clone mode. The old suite of about 1,800 tests was archived on 29 October and is not run, and the smaller suite is not proven to give equivalent coverage. See [verification](docs/verification/README.md) for the route and evidence.

## Current governed implementation families

At main `f829d1b2b714cb282d96a273fbd0887eac9c3522`, repository paths are present for:

- governed contribution and knowledge-lineage foundations;
- Events, registration, attendance, and personal-event surfaces;
- Identity and direct self-registration foundations;
- Library resources and exact-version binding;
- Service foundations and governed service-activity orchestration;
- Event-resource linking and readback;
- governed service-submission profile effect;
- the bounded S014 Education Course-definition foundation;
- **the S015 Living Organism substrate** — migrations `0019` to `0021`: organism, circle and membership anchors; twelve append-only governed event chains with a canonical byte form, fingerprints and a bitemporal fold; 163 database guardians at that original landing. The PKT-A-2 record retains its issue-time status; and
- **the S015 INTEVIA Lineage-Chain (ILC) contract** — migration `0022`: actor states, parts and commitments, an identity-resolution table with an append-only severance ledger — with its September status and carried limitations retained in its Datacron.

Later foundation work also present on `main`:

- **migrations `0023` and `0024`** — the canonical form moved by forward migration, and the L1 and parts preimages built as compact canonical text;
- **the S015 verification route, its qualification decision and evidence rules** — subsequently updated for the new suite and database copies. Its reports, decision rules and retained evidence are at [docs/verification](docs/verification/README.md).

PKT-B then added organisation membership and application decisions; founding and registration; explicit Birthing and governance formation; recorded request handling; subscription feature access; and office definitions, consent and actions. [The current crosswalk](docs/architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md#9-pkt-b-organisations-membership-and-offices) maps those claims to code. [The Datacron](docs/holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md) records their limits and the Human decisions.

The C series then added, behind the scenes: Circles and their continuity when a Coordinator leaves; INTEVIA's own root organisation, with a governed founding route; laws in force and Guiding Intentions; the DISCUSSION forum and decisions by vote; elections; Board committees; and TIMED EVENTS with the INTEVIA Clock. [The C-series record](docs/holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md) maps each to its units, evidence and limits.

The ALPHA-PREP series then gave those services their first pages, on one computer: organisation, Circle, Board and office pages in light and dark; the office record and its ILC history reader; the Board's discussion from a Topic to a recorded result; the law pages and a Policy's publication and adoption; CARE's own system account, its on/off setting and its bundled-ballot suggestion; and the local Alpha deployment. [The ALPHA-PREP record](docs/holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md) maps each to its units, evidence and limits.

The Alpha series then put INTEVIA on the web: accounts with two-factor authentication; finding and applying to an organisation; founding one; discussion and service work in every Circle; Library documents, Reading Lists and Study Notes; Courses in a curriculum, with dates, seats and enrolment; voting rules read from a constitution, Board seats and elections; INTEVIA Support and the removal of personal data; and releases to a test site and to Production. An off-site backup is built and not yet in service. [The Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md) maps each to its commits, evidence and limits.

These are bounded implementation families, not claims of complete modules or operational product capability. S014, taken alone, does not establish curriculum delivery, class delivery, enrolment, assessment, certification, educator qualification, payment, or launched cohorts or Circles; its Datacron keeps `MAT-S014-01` visibly deferred. The earlier S015 packet records retain their September limitations. They are not a current status list for PKT-B. The current Datacron names remaining office safeguards, custom-office restrictions and other follow-up work; no release or operational use is established.

## HPCC, Organisms, and Circles

HPCC is the Human capability pathway being developed around governed Human–AI work. Repository materials support formation and curriculum design; they do not establish an active certification programme or a launched Circle.

Within INTEVIA, an Organism is an organisation and a Circle is a sub-unit, team, or grouping within it. The schema for Organisms, Circles and their memberships is present on `main` since S015, with every governed act on them recorded on an append-only chain. INTEVIA's own root organisation has a governed founding route (`docs/governance/root_genesis/`). It was run on Production on 30 December 2026, and INTEVIA was born there with ten Circles, as a dress rehearsal: that database is emptied when the Beta opens. Its founder is its only user. No other Organism or Circle is claimed here as launched, populated, or operational.

## Repository map

```
INTEVIA/
├── README.md                         public front door
├── ROADMAP.md                        current direction and Human decision gates
├── CHANGELOG.md                      selected factual repository events
├── GOVERNANCE_INDEX.md               root governance navigation
├── manage.py                         Django management entry point
├── intevia/                          Django project settings and URL configuration
├── intevia_test_clock/               the INTEVIA Clock's test-only control, for owned test databases
├── email_foundation/                 the confirmed address, account links, request limits and the one function that sends an email
├── ops/                              releases to the two sites, the off-site backup, restore and the hourly stamp
├── tools/                            repository tooling (including the F0 stylesheet check)
├── archive/                          the archived test suite, retained and not run
├── run.py                            bounded local run entry point
├── .github/                          CI workflow, qualification gate and its controls
├── core/                             Django models, migrations, views and commands
├── verification/                     the S015 verification route and its self-tests
├── src/intevia/                      implementation services and command surfaces
├── tests/                            current live test files
├── vectors/                          the S015 canonical-form rule and its fixed test vectors
├── architecture/                     conceptual architecture and boundaries
├── docs/ASSESSOR_GUIDE.md            guide for funders and assessors
├── docs/S015_PUBLIC_CROSSWALK.md     foundation history and the series built on it
├── docs/verification/                decision rules, qualification reports and navigation
├── docs/architecture/                current implementation crosswalk
├── docs/constitution/                ratified constitutional core and doctrines
├── docs/governance/                  live governance navigation, standards, and HAT practice
├── docs/superseded/                  superseded documentation, retained as lineage
├── docs/holocron/datacrons/          Slice and packet lineage records
├── docs/holocron/shards/             smaller lineage fragments
├── docs/evidence/                    governed evidence surfaces
├── docs/public/                      public-safe articulation surfaces
├── governance/policies/              pre-alpha policy instruments
├── scripts/                          documentation-authoring tooling
├── INTEVIA_BACKUP/                   backup invocation protocols
├── v1.0_hardening/                   hardening notes and external-system references
└── whitepapers/                      longer-form public reasoning
```

Longer-form public reasoning: [Whitepaper WHY — Human Judgement in the Age of AI Acceleration](whitepapers/WHITEPAPER_WHY_V2_0_HUMAN_JUDGEMENT_AI_ACCELERATION.md).

## Local Django configuration

INTEVIA requires **PostgreSQL**. SQLite is not a development substrate.

The governed database constraints — deferrable constraint triggers, partial
unique indexes, and check constraints calling functions — are PostgreSQL-specific
and have no SQLite equivalent. A passing test run against SQLite would show that
the Python path is clean while showing nothing about whether the database itself
refuses anything.

### Provisioning a local instance

Requires Python 3.12 and PostgreSQL 17. CI runs Python 3.12 and PostgreSQL 17 at their latest patch releases.

```
docker volume create intevia_pgdata

# Set POSTGRES_PASSWORD in your shell first; passing the name without a value
# keeps it out of the process listing.
docker run -d --name intevia-postgres \
	-e POSTGRES_PASSWORD \
	-e POSTGRES_USER=intevia \
	-e POSTGRES_DB=intevia \
	-v intevia_pgdata:/var/lib/postgresql/data \
	-p 127.0.0.1:5432:5432 \
	--restart unless-stopped \
	postgres:17
```

The port binds to `127.0.0.1` only and is not reachable from other machines.

Install the PostgreSQL driver:

```
pip install -r requirements-postgresql.txt
```

To run the S015 verification route, install its own requirements instead:

```
pip install -r requirements-verification.txt
```

### Required environment

| Variable                    | Required | Notes                                                   |
| --------------------------- | -------- | ------------------------------------------------------- |
| `INTEVIA_DATABASE_ENGINE`   | yes      | Exactly `postgresql`, lowercase. Any other value raises |
| `INTEVIA_POSTGRES_DB`       | yes      |                                                         |
| `INTEVIA_POSTGRES_USER`     | yes      |                                                         |
| `INTEVIA_POSTGRES_PASSWORD` | yes      |                                                         |
| `DJANGO_SECRET_KEY`         | yes      | Generate with `secrets.token_urlsafe()`                 |
| `INTEVIA_POSTGRES_HOST`     | no       | Defaults to `127.0.0.1`                                 |
| `INTEVIA_POSTGRES_PORT`     | no       | Defaults to `5432`                                      |

Django needs every variable marked **yes** to start. Missing configuration raises `ImproperlyConfigured` rather than falling back to another database. Management
commands that only read files, such as `makemigrations --check`, still need them,
because settings must load before any command runs.

Do not commit any of these values or a local `.env` file. The Django test command
uses isolated test settings and does not reuse an operational key.

## Development approach

The team agrees the scope of each change, reviews it and keeps a record that people can check. The Human Governor retains authority. The team uses **IDOPT (formerly IDOP)** to commission, check and record work. The name stands for INTEVIA Development Operating Protocol and Thinking. Older records and protocol filenames still use IDOP. Since 17 December 2026 the team has used a registry that a machine can check, first released as **IDOPT v1.0** and now at v1.1. See [the Alpha record](docs/holocron/datacrons/D-S015-ALPHA-SERIES-FROM-ONE-COMPUTER-TO-INTEVIAS-OWN-BIRTH.md#the-journey-to-idopt-v10) for the story of how it came about.

See [Current Direction and Decision Gates](ROADMAP.md), the [selected change record](CHANGELOG.md), and the [governance index](GOVERNANCE_INDEX.md).

## Licensing

INTEVIA is open source under the GNU Affero General Public License, version 3 only (AGPL-3.0-only). [LICENSE](LICENSE) holds the licence text, and [NOTICE](NOTICE) says how it applies.

A charity can run INTEVIA for its trustees. Using it does not put its minutes, votes or member records under the software licence. If you distribute covered software, keep its notices and meet the AGPL’s source requirements for the form you distribute. If you modify it and people use that version over a network, prominently offer all those users its Corresponding Source from a network server, free of charge. This includes users inside your organisation. Supplying software to a browser may engage distribution or network-use obligations depending on the facts. See the licence for the full terms.

- **Earlier versions.** The last Apache-2.0 version on main before this switch is `00a3890e`. Its Apache grants continue. See [NOTICE](NOTICE) for the full reference and scope.
- **Ownership.** This release carries no public assignment record. [NOTICE](NOTICE) identifies the basis on which the rights holders offer this release.
- **Name and logo.** The INTEVIA name and logo are not covered by the code licence ([TRADEMARKS.md](TRADEMARKS.md)).
- **Contributions.** Outside code contributions are not being accepted yet ([CONTRIBUTING.md](CONTRIBUTING.md)).
- **Source for network users.** Pages carry a Source code link to the version that the site declares. If section 13 applies to your deployment, provide the offer now and link to the Corresponding Source for the version you actually run, including the required build and installation scripts.

## Current non-claims

The live deployment is a rehearsal. It does not establish readiness for wider use. The rehearsal included the ten founding Circles. It establishes no wider Circle launch. There is no claim of an Organism with members beyond its founder, an active certification programme or launched cohorts.

The product remains unfinished. This repository makes no claim of scientific validation, universal productivity gains or a solution to AI governance.

Read these limits alongside the code at main `81a01739356ead8fe4f6c310950a52d4ee90fb00`.

- Beta has yet to open. Applications to test it are open. Only the founder uses Production.
- The off-site backup is not in service. No restore has been proven. The first exercise is scheduled for 2 January 2027 on the test site.
- Board meetings and constitution import are switched off. The hourly outside stamp on the record is not in service.
- Committees have no pages of their own. Neither site's settings in this repository switch on TIMED EVENTS.
- CARE composes its words by rule. It does not call a language model.
- The repository makes no claim that INTEVIA charges anyone or that its texts comply with the law. Voting to approve a payment moves no money.

## Keeper

> INTEVIA helps professionals use AI responsibly without losing structure, evidence, oversight, or Human judgement. The missing layer is governed Human–AI work.
>
> **This is how professionals learn to govern AI, not just use it.**
