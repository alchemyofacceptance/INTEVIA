# INTEVIA — a guide for funders and assessors

**v0.6 · 3 December 2026 · current at main `b47064ffc15c2a10581185de3554b3bd5d60eadc`**
*The document's revision history is at the end.*

---

## 1. What INTEVIA is for

Organisations run on rules — who belongs, who may decide what, how a decision is reached, what
authorises an activity, what happens when circumstances change. In most organisations those rules live
in constitutions, minutes, spreadsheets and habit, and the connection between a rule and an action taken
under it is reconstructed after the fact, if at all.

**INTEVIA connects an organisation's declared rules, its membership, its decisions and its activities
through a single inspectable history**, so that the basis on which something proceeded — or was refused
— can be examined rather than recalled.

Two things are held apart deliberately:

- **Human authority.** Consequential decisions are attributable to a named person. The system records
  who exercised authority, under which rule, and when.
- **AI assistance.** AI functions assist the work within declared bounds. **AI agreement is not a
  decision and never supplies authority.** INTEVIA is also designed to help organisations govern the AI
  assistance used within their own work — a design intention, not a capability that operates today.

## 2. Who it is for

**INTEVIA is being developed for organisations, including businesses, not-for-profit and charitable
bodies.** That states intended breadth. It does not claim existing customers, validated demand, or
suitability for every use.

Three relationships are distinct and should not be collapsed:

| | |
|---|---|
| **The adopting organisation** | adopts and operates INTEVIA, declares its rules within it, and is accountable for its own conduct |
| **Participating members** | belong, participate, exercise authority and may disagree — and are represented in the record accordingly |
| **The wider community** | may benefit from the organisation's activities without participating in its governance |

Charities and community groups make useful illustrations because their governance obligations are
explicit. **They illustrate the application; they do not define its scope.**

## 3. Making it concrete — Community Decision and Delivery

**This is an illustration, not a pilot.** The community, the people and the numbers are fictional. No
host organisation has been recruited, no activity has been run, and no impact is claimed.

A community of around 36 adult members, organised in six Circles, considers how to use two trial evening
sessions for adult learning and mutual support within a specimen £1,000 budget. Ordinary questions
follow: who belongs, how the decision is reached, who may authorise the spend, what evidence connects
the work to that authority, and what happens when circumstances change.

The design work examines events of a kind any organisation meets:

| Event | Why it matters to a member | Status |
|---|---|---|
| The last essential Coordinator leaves before the activity | coverage and responsibility must be reassessed explicitly, not assumed to continue | **built behind the scenes, no screen:** a Circle that loses its last Coordinator gets a recovery window, then pauses instead of acting without anyone in charge, and can be reseated ([C-series record §4](holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md#4-capability-and-constitutional-meaning)) |
| The decision rules change mid-discussion | participants need to know which rules governed what they took part in | **built, with pages on the local Alpha:** every vote's result traces to the rule it was counted under, and that rule to the vote that set it; the Board's vote and result pages show the rule ([C-series record §4](holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md#4-capability-and-constitutional-meaning); [ALPHA-PREP record §4](holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md#4-capability-and-constitutional-meaning--what-people-can-do-and-who-decides)) |
| Someone participates but disagrees | dissent should be represented, not flattened into consensus or silence | **design**: the vote records each answer, but how dissent is represented has not been checked against this need |
| An evaluator's authority lapses | authority that has expired should not quietly keep being exercised | **built behind the scenes, no screen:** terms end on time, and a committee's authority is checked when it acts and when the act takes effect ([C-series record §4](holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md#4-capability-and-constitutional-meaning)) |

**What is implemented today** includes the organisation and history foundations, plus recorded processes for membership, applications, founding, explicit Birthing, governance formation and offices ([the PKT-B record](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md)). Birthing is the formal act that completes formation under the recorded conditions. The C series added Circles and their continuity, the organisation's laws in force, a discussion forum, decisions by vote, elections, committees, and TIMED EVENTS, which keeps due work on time through one clock ([the C-series record](holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md)). The ALPHA-PREP series gave the Board's part of this its first pages, on one computer: the office record and its history, the Board's discussion from a Topic to a recorded result, the law pages, and a Policy's publication and adoption ([the ALPHA-PREP record](holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md)).

This does not make the fictional scenario a delivered programme. The pages run only on one computer, on localhost; there is no permission for public use, and no one can yet found an organisation or open an account on the web. TIMED EVENTS is switched off on every host until a host rehearsal passes there. Custom offices remain held. A physical test of the reserved-office update safeguard remains due under follow-up item FW-11, still open on 16 November.

The [public crosswalk](S015_PUBLIC_CROSSWALK.md) maps current claims to source files and keeps the earlier foundation history.

## 3a. Making it concrete — one organisation's journey

**This illustrates the processes already built, using a fictional organisation and people.** Our example is **Hillside Allotment Society**, a small community group. It is not a report of a real organisation using INTEVIA.

**1. Priya registers with INTEVIA.**
Registering gives Priya her own account. It does not automatically make her a member of Hillside or another organisation. [Evidence: registration and founding](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#4-capability-and-constitutional-meaning).

**2. Priya founds Hillside.**
One founding act creates the organisation, records Priya as its first member and appoints her as its founding Coordinator. This is an office through which she can act for Hillside when its rules permit. [Evidence: the founding act](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#4-capability-and-constitutional-meaning).

**3. Hillside sets up its governance.**
Governance means the arrangements for who may act and decide. Hillside records the creation of its governing group, called a GOVERNANCE Circle, and the authority for creating it. The Circle is initially inactive: creating it does not itself transfer authority from the Coordinators. INTEVIA supports governance formation both before and after the next step. [Evidence: governance formation](architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md#9-pkt-b-organisations-membership-and-offices).

**4. Priya records Hillside's “Birthing”.**
Birthing is the explicit act that completes formation once the required conditions are met. INTEVIA records Hillside's constitution—the organisation's rules—as it stands at that moment. Saving a form does not accidentally complete this act. [Evidence: Birthing and governance](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#4-capability-and-constitutional-meaning).

**5. Tom applies to join.**
Tom has his own account. His application goes through a recorded process, with a decision by someone entitled to make it. He can withdraw before a final outcome. Once final, the outcome cannot be replaced by a conflicting later one. In this example, Tom is admitted and his membership is recorded. [Evidence: membership and applications](architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md#9-pkt-b-organisations-membership-and-offices).

**6. Hillside defines a Treasurer office.**
It records Treasurer as a board office, citing the part of its constitution that provides for it. When an office change is requested through INTEVIA, it refuses to retire a board office or convert it into another kind of office. Changes to the Coordinator office are also refused through this route. The database itself now also refuses these prohibited changes. [Evidence: database safeguards](../core/migrations/0053_sr_office_safeguards.py). Amendments keep earlier editions of the definition on record. [Evidence: office definitions and their limits](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#7-exact-implementation-boundary).

**7. Tom becomes Treasurer.**
Tom is now a member eligible for appointment. Priya nominates him, Tom gives his consent, and an authorised appointment is recorded. Nomination, consent and appointment are separate steps: saying yes does not itself appoint him. When an appointment is requested through INTEVIA, it refuses the appointment if the office definition is outdated. The database itself now also refuses that appointment. [Evidence: database safeguards](../core/migrations/0053_sr_office_safeguards.py). [Evidence: holding an office](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#4-capability-and-constitutional-meaning); [appointment safeguards](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#7-exact-implementation-boundary).

**8. Hillside records the end of Tom's appointment.**
The Treasurer office remains in place, vacant. Ending Tom's appointment does not appoint a successor. The next person needs their own appointment. [Evidence: appointments and vacancies](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#7-exact-implementation-boundary).

**Throughout, the record distinguishes who entered an action from whose act it was and the authority behind it.** A refused action can still leave a record of the request. [Evidence: responsibility](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#4-capability-and-constitutional-meaning); [recorded requests](architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md#9-pkt-b-organisations-membership-and-offices).

**What remains.** The Board's journey has pages on the local Alpha, but founding, Birthing and registration are still operator commands, and there is no permission for public use yet. Custom offices, beyond the standard governance offices, remain held pending subscription checks (unchanged on 16 November). The reserved-office update safeguard still awaits a physical database test under follow-up item FW-11. A cited provision can now be resolved to the exact version in force, behind the scenes (`law_records.resolve_citation`, `library_laws.our_laws`); there is no screen for it, and INTEVIA does not interpret a constitution. The older events, learning, services and library domains (beyond laws and Policies) are not yet joined to organisations; that is the December plan's work on the path to v1.0 ([the ALPHA-PREP record §13](holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md#13-what-this-series-did-not-do--out-of-scope)). [Evidence: implementation limits](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#7-exact-implementation-boundary); [current capability map](architecture/CURRENT_IMPLEMENTATION_CROSSWALK.md#capability-blocks).

## 4. Maturity — stated plainly

**INTEVIA is in pre-alpha development toward v1.0 and is not production software.** Nothing here should
be used to run a real organisation's governance today.

| Area | State at the named base |
|---|---|
| Organisation and recorded-history foundations | Built; the earlier PKT-A records retain their original boundaries |
| Membership, applications, founding, Birthing and governance formation | Working behind-the-scenes processes; see the PKT-B record |
| Office definitions, nomination, consent and appointment | Built through SR-H with database safeguards; custom-office access remains held, and the reserved-office update safeguard awaits its physical test (FW-11) |
| Circles, laws in force, Guiding Intentions, the discussion forum, decisions by vote, elections, committees, Board continuity | Working services with database guards and tests; see the C-series record |
| Pages: organisation, Circle, Board and office pages; the office history and its ILC reader; the Board's discussion, votes and results; law pages; a Policy's publication and adoption; CARE's setting | Built, and checked on screen by the Human Governor on a local Alpha (one computer, localhost); elections, recovery and committees have no pages yet; see the ALPHA-PREP record |
| CARE | Its own system account; notes composed by rule from the record, never by a language model; the Organisation Coordinator switches it on or off |
| TIMED EVENTS and the INTEVIA Clock | Built and tested; switched off on every host until a host rehearsal passes; no notices or email yet; the moving test clock exists only in owned test databases |
| Automatic checks on GitHub | Six parallel parts, no run over an hour, passing at the named base (counts in §6); claims a use-case walk already covers are on the use-case sheet, not in CI (TAR-7); the old suite is archived, not run |
| The fictional scenario in §3 | An illustration for design, not an operational pilot or completed programme |
| Founding and registration on the web, public deployment and release readiness | Not established; the Alpha going online is planned for mid-December |

The [September review](verification/reports/REPORT_2_IMPLEMENTATION_v1_0.md) remains a historical record, not the current status list. The [ALPHA-PREP Datacron §9](holocron/datacrons/D-S015-ALPHA-PREP-SERIES-SCREENS-BOARD-DECISIONS-AND-THE-FILM.md#9-findings-carried-forward--what-remains-unfinished), the [C-series Datacron §9](holocron/datacrons/D-S015-C-SERIES-GOVERNED-CIRCLES-LAWS-DECISIONS-AND-TIME.md#9-findings-carried-forward) and the [PKT-B Datacron §9](holocron/datacrons/D-S015-PKT-B-GOVERNED-ORGANISATIONS-MEMBERSHIP-AND-OFFICES.md#9-findings-carried-forward) identify remaining work and restrictions. It does not claim that every earlier foundation finding is closed.

## 5. How the work is governed — HAT and HPCC

**HAT is the Human-AI Team**: the working practice behind INTEVIA, in which **one human holds authority
and ten AI functions are kept separate so they can check each other**. The human is not one of the ten.
Functions include coordination, design, implementation, and several independent examination seats whose
exposure to each other's findings is declared rather than assumed.

The point is not that AI output is trustworthy. **The practice assumes individual seats will err, and
structures the work so errors surface** — and the record enumerates each defect with who found it and
how long it survived. HAT is a working practice, not a product, a standard or a certification.

**HPCC** is the **HAT Practitioner Certification Curriculum**, planned training material for
practitioners. It is not delivered.

The governing account of HAT is
[`HAT_THE_HUMAN_AI_TEAM_v0_3.md`](governance/HAT_THE_HUMAN_AI_TEAM_v0_3.md) in the governance corpus.

The current development practice is **IDOPT (formerly IDOP)** — INTEVIA Development Operating Protocol and Thinking. Historical records and protocol filenames retain IDOP.

## 6. What an assessor can check today

**The current evidence.** At `b47064ff`, pull-request run [47097478615](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47097478615) ran 918 kept tests in six parallel parts, with 31 deliberate-defect checks and 38 of 38 qualification controls in every part; a combining check confirmed the parts ran the whole kept suite. Main's own run [47103197093](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/47103197093) passed. The longest part took about 22 minutes; no run may exceed an hour (1 December 2026). Under test admission rule TAR-7, a test whose claim a use-case walk already covers is not admitted to CI; it goes on the use-case sheet instead, and CI admits hidden-risk claims only. The ALPHA-PREP series closed at `7a68a778` with 923 kept tests; C1-629, the CI work that opened the December programme, rebalanced the parts and removed duplicates, giving 918 at `b47064ff`. At `e9b842e0` (16 November), main's run [43922648845](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/43922648845) recorded 322 product tests in one job. The earlier [SR-H run](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/41352656205) (134 product tests, 19 deliberate-defect checks) remains the record at PKT-B's close.

The Human Governor set aside the old suite of about 1,800 tests on 29 October. The new route builds one database template and uses disposable copies, called clone mode. GitHub continuous integration (CI) is the evidence of record; local diagnosis does not replace it. [The verification guide](verification/README.md) explains what a pass means. A smaller suite is not proven to give equivalent coverage.

### September qualification — historical evidence

**The September claim, retained as history.** The S015 foundations pass a defined set of tests against a live PostgreSQL server, on two
independent environments, and the result is decided by a program separate from the one that produces the
evidence.

**How to inspect that historical evidence:**

1. Open the [CI run](https://github.com/alchemyofacceptance/INTEVIA/actions/runs/35436023009). The
   check passes only when the verification route exits successfully **and** the qualification gate
   accepts its records. Either alone is insufficient.
2. Download the run's retained evidence artifact — the records the decision consumed, and the decision.
3. Read [`CONSUMER_REQUIREMENT_v1_2.md`](verification/CONSUMER_REQUIREMENT_v1_2.md), the governing
   decision rules, and run `.github/s015_gate.py` over that evidence yourself.
4. The current route has changed. Use [the current verification guide](verification/README.md) for present requirements; a new run is not reproduction of the September tree.

**The strongest evidence in that September qualification.** Two of the eight control steps deliberately replaced a database
protection with an unrelated one and required the corresponding test to **fail by assertion**, naming the
refusal it did not receive. That distinguished a test that checked a specific protection from one that
would pass on any error. Both were evidenced in the retained artifact and described in
[Report 1 §3](verification/reports/REPORT_1_DESIGN_v1_0.md).

264 tests across eight control steps. Per-step counts, database and interpreter versions, and every
identity are in [Reports 3 and 4](verification/reports/REPORT_3_LOCAL_QUALIFICATION_v1_0.md).

## 7. The intended benefit, and how it would be examined

**The intended benefit is more practicable, accountable participation in shared organisational
activity** — people able to contribute while understanding the applicable rules, whose authority is being
exercised, and how their participation is represented; and the organisation's own treatment of its
members open to examination.

**This is a proposed benefit pathway. It is not evidence of achieved impact, validated demand, or a
partner commitment.**

There are two different evaluations, and passing the first does not establish the second: technical
evidence that an implemented mechanism behaves as specified, and later evidence that people find it
usable and beneficial. A later evaluation would need a willing host organisation, appropriate
accessibility and privacy arrangements, and a separately agreed scope. **None is asserted here, and no
beneficiary counts, savings or social-impact results are claimed.**

## 8. Provenance, and what this document does not claim

Every substantive claim in this repository is tied to a commit identity. The record distinguishes what
was designed, what was implemented, what was qualified, and what a human being accepted — four different
things, never merged. Superseded documents are retained rather than deleted, including the historical
`CONSUMER_REQUIREMENT_v1_0.md` beside the v1.2 gate contract, and failed attempts are preserved with them.

**Development history in brief.** A substantial design period preceded software development; the
documentation that period produced is the design record, not an overhead. The work is now design-then-
build: designs are reviewed adversarially before implementation, and defects found in a document cost
nothing compared with the same defect reaching a live organisation's records.

**This document does not claim** that INTEVIA is complete, deployable, secure against a determined
attacker, independently reproduced, or free of defects in its database foundations — the PKT-B record carries open work. It claims that a defined, bounded set of properties is checked, that the check is re-runnable by a
third party, and that the evidence is retained.

---

*The governance record behind any claim here is available via the repository's issues.*
**Final authority remains with Carmian Owen, Human Governor.**

## Revision history

*v0.6 adds the ALPHA-PREP series (the first pages, the Board's decisions on screen, CARE's account and setting, the local Alpha and the funder film), the six-part CI route and TAR-7. v0.5 added the C series (Circles, laws in force, decisions by vote, elections, committees and TIMED EVENTS), restates §3's statuses, and cites the current GitHub evidence. v0.4 recorded SR-H's GitHub evidence and PKT-B's closure. v0.3 refreshed v0.2 of 19 September 2026 for the completed PKT-B work.*
*Supersedes v0.1, which described the audience too narrowly and described HAT incorrectly.*
