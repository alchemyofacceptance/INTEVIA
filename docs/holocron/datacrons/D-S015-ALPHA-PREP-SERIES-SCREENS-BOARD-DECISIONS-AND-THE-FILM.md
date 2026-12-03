# The ALPHA-PREP Series — Screens, the Board's Decisions and the Film

Datacron draft v0.3 · 3 December 2026 · written in channel ALPHA-PREP-24, after the series' last landing · the title is proposed for the Human Governor's approval

v0.3 = v0.2 (`3b96a0f9c7c5005be2518ef00f6b1f4461694f7b167107ac81d94b595bd4e01d`) with the Human Governor's two corrections of 3 Dec, 14:15: the deed was executed on 30 November, and the C1-188 run was stopped at about 2.5 hours, with his reason. v0.2 = v0.1 (`0b2df6f7ccc4b5cba145be1a9f5bb83ff1b4d05191c5395b7428db1efa09c991`) revised under the Advisor's review (`ASTRA_REVIEW_ALPHA_PREP_DATACRON_v0_1.md`, `106074c4eeebe82f65f8b561d64954b9bcddbd83315ee060ee86f78799f6d532`), accepted by the Human Governor at 14:03: a human opening, two reading routes, roles named, the first-run count and the time total reconciled, and the timeline corrected. The fourteen-section spine is unchanged; plain-English subtitles are added to its headings.

## Six months later, could a new trustee explain the Board's decision?

The Treasurer has left. The charity's Policy says the Treasurer approves ordinary payments. Who can approve an £84 door repair now?

In the film *Six months later* ([watch on YouTube, with captions](https://youtu.be/uaj3X-7c8MU)), Mira, a trustee, opens the vacant Treasurer office and asks the Board to approve the repair. CARE, INTEVIA's assistant, notices that the Policy no longer covers the case and offers to suggest a revision. It does not decide; a trustee chooses. The Board then decides the rule change and the payment in one vote. Six months later Remy, who was not there, follows the record from the decision back to the rule and the reasons for changing it. An organisation can switch CARE off at any time, and the decisions people made stay exactly as they were.

The charity and its people are fictional. The film shows a working version of INTEVIA running on one computer. The Board records its approval in INTEVIA; no money changes hands through the software.

This Datacron records what the team built between 16 November and 3 December 2026 to make that film true, which decisions shaped the work, how the team checked it, and what remained unfinished. The channel history and exact scope are in sections 1 and 2.

**Two ways to read it.**
- *To understand what was achieved:* [What people can do, and who decides](#4-capability-and-constitutional-meaning--what-people-can-do-and-who-decides) · [How we got here](#5-the-road-to-it--how-we-got-here) · [Mistakes and what changed](#10-corrections-recorded-against-the-seats--mistakes-and-what-changed) · [What remains unfinished](#9-findings-carried-forward--what-remains-unfinished)
- *To examine the evidence:* [How we checked the work](#8-verification-and-evidence--how-we-checked-the-work) · [Time recorded](#12-cost-and-time-evidence--time-recorded) · [Source records](#appendix-source-records) · [Glossary](#glossary)

## In plain words

The C series left INTEVIA able to govern itself on the record, with no screens. In eighteen days the Alpha-preparation series gave that governance **pages people can use**, put the **Board's whole decision** on them, and **filmed it**. Who may do what:
- **Organisation members** can read the Board's discussion, and open the records they have permission to see, down to each history row's entry in the INTEVIA Lineage-Chain (ILC), the governed record of who did what, when and under which rule.
- **Board members** can start Topics, post, put forward proposals and vote. A result page shows whether the decision took effect, and explains any reason it could not.
- **The Organisation Coordinator** can switch CARE on or off in this version (a Board vote takes this over in December). CARE can flag a gap in a rule; the Board decides what to do.

The team planned a four-minute film called *The trustee's question*. It recorded *Six months later* on 2 December and published the 5-minute 58-second film on 3 December, with a new openintevia.org page presenting it. The film and its page are online; the Alpha itself still runs only on the Human Governor's computer. [Sources: AP-1 to AP-23 "What INTEVIA can do now" or "What landed"; AP-23 "What exists now".]

The way the team worked changed again. Database tests ran in parallel lanes on the Human Governor's own computer; a rule now limits every GitHub check run to an hour; rules are applied by gates before every commit; and code is documented by an independent seat after it is built. [Sources: AP-9; AP-15; AP-20; AP-21.]

The record shows:
- **25 units joined the shared code** (in INTEVIA's terms, "landed on main") in 18 days, 16 November to 3 December.
- **First qualifying run.** For 17 of the 25, the unit records show the first qualifying GitHub run passed. 3 did not: box 8 (one failing test), C1-500 (an incomplete run: three unlisted skipped tests) and C1-188 (stopped by the Human Governor at about 2.5 hours). For 5 the records do not state the first run's outcome. The unit-by-unit map is in [section 8](#8-verification-and-evidence--how-we-checked-the-work).
- **33 database migrations** were added (0110 to 0142).
- **Product tests rose from 322 to 1,048** at C1-500. The Human Governor then ruled that no check run may exceed an hour, and that journeys a person walks leave the automatic checks for the use-case sheet; 923 tests were kept at the series' last landing.

Limits: a test count measures volume, not coverage. The kept suite is smaller by rule, not by loss. Moving a check to the use-case sheet is not a record that someone walked it; walks that were recorded are named in section 8.

## 1. Status — where things stand

The ALPHA-PREP series delivered INTEVIA's first usable Alpha:
- the organisation, Circle and Board pages;
- the office record page and its history, opening into the ILC;
- the Board's discussion, from a Topic to a recorded vote result;
- the law pages, and a Policy's revision through publication and adoption;
- CARE's own account, its office note, its on/off setting and its bundled-ballot suggestion;
- the PC deployment the film was recorded on;
- the funder film and its web page.

Each unit landed on main through a qualifying GitHub run and the Human Governor's acceptance. At the series' close main stood at `7a68a778743b2cff376971e6a8c35a3c500a8606` (C1-644, landed 3 Dec 08:11 UTC), with core migration head `0142_release_c500_settlement`. [Sources: AP-23; C1-629's direction, section 2; repository log.]

Limits:
- The Alpha runs on the Human Governor's PC, on localhost only. It is not online; Alpha online is planned for mid-December.
- It is not approval for user access, and it does not close every owed item (§9).

Under the Human Governor's ruling of 19 October, committing this Datacron, or authorising its commitment, is his acceptance of it.

## 2. Identity — which records this covers

This record covers the twenty-three channels ALPHA-PREP-1 to ALPHA-PREP-23. Each has a unit record kept in Drive under `IDOP v0.9.7/Unit Records`, with a staging copy in `C1_VC\SPLIT\`. Each record's SHA-256 fingerprint is listed in the [Appendix: Source records](#appendix-source-records). The fingerprints are of the staging copies; the Drive copies are to be confirmed byte-identical before acceptance (§14).

Limit: a unit record is a seat's account. A captured Human decision, or the landed code, takes precedence. ALPHA-PREP-1's record was written two days late, from its artefacts (§10).

**Where the series sits.** The C-series Datacron, *Governed Circles, Laws, Decisions and Time*, ended at main `ba7a42fd`, accepted on 16 November. The ALPHA-PREP series starts from that commit and ends at `7a68a778`. Its second landing put the C-series Datacron itself on main (`553440ef`).

### The repository at this commit

The same census script was used again (`VC_LINE_CENSUS_v1_0.py`, `1dbb870d5794a62748ecc476ea83211826346d6abb4dda830556f2a052c69ad9`). At `ba7a42fd` it reproduces the C-series Datacron's figures exactly, so the columns compare. "Runtime" means the application's own code; nonblank lines exclude empty lines.

**Files**

| Category | At `ba7a42fd` (C series' end) | At `7a68a778` (now) |
| - | -: | -: |
| Documentation | 300 | 302 |
| Runtime | 296 | 440 |
| Testing | 253 | 362 |
| Supporting | 49 | 51 |
| All counted text | 898 | 1,155 |
| All tracked files | 948 | 1,206 |

**Total lines**

| Category | At `ba7a42fd` | At `7a68a778` |
| - | -: | -: |
| Documentation | 76,804 | 79,911 |
| Runtime | 118,144 | 137,751 |
| Testing | 142,034 | 174,006 |
| Supporting | 17,002 | 17,971 |
| All counted text | 353,984 | 409,639 |

**Nonblank lines**

| Category | At `ba7a42fd` | At `7a68a778` |
| - | -: | -: |
| Documentation | 59,020 | 61,991 |
| Runtime | 109,027 | 126,654 |
| Testing | 131,389 | 160,496 |
| Supporting | 16,088 | 16,911 |
| All counted text | 315,524 | 366,052 |

Over the series the application's own code grew by about 17,600 nonblank lines, from 109,027 to 126,654, across 144 more runtime files. Test Python source is 1.21 lines per runtime line (1.15 at the C series' end).

Limit: these figures measure volume, not quality, coverage or completed requirements. The testing category includes the archived October suite, which no longer runs. [Source: the census, run by the Vision Chamber on 3 Dec 2026 at both commits.]

## 3. What The Series Was — the story it served

The C series gave organisations a way to act together under their own rules. The ALPHA-PREP series made that visible and usable, and pointed it at one story: **"The trustee's question"**, a four-minute funder film in which a Treasurer leaves, the Board decides a payment the Policy did not cover, revises the Policy, and a trustee six months later reads why.

The work followed the film's scenes:
- the organisation and its Board (the opening scenes);
- the vacant office and CARE's note on it;
- the Board's discussion, from a Topic to a recorded vote (the Board's scenes);
- the Policy's revision, published and adopted (the vote);
- reading the record later, down to its ILC entry ("View in ILC", six months later).

The Human Governor set the film as the centre of the 30 November Alpha on 17 November, and set the order of the work as it arrived. The film was recorded on 2 December, two days after the planned date, and published on 3 December. In his words: "Dec 2 delivery was 2 days out, which was an entirely calculated scope extension." [Sources: AP-1 "What changed"; AP-3; AP-23.]

## 4. Capability And Constitutional Meaning — what people can do and who decides

In each item below, "is" describes behaviour in the shared code at `7a68a778`, and names who may do it.

- **A deployable Alpha on one PC.** INTEVIA has Alpha settings that start only against a database named for the Alpha and serve only on 127.0.0.1. Its email goes to a local mail catcher, and a notice is never sent twice. One script, checked by its digest, deploys, serves, resets and updates the Alpha. [AP-5: U-D; AP-6: D-3.]

- **Pages, in one design language.** Organisation, Circle, Board and office pages; light, dark or device mode for each person; work by keyboard and on phone widths. INTEVIA's own voice speaks in teal, a person's actions are purple, a conflict is red. A refusal says what happened, why, and the reader's next step, in one card; "a blue screen of death no more", in the Human Governor's words. [AP-4: U-C1; AP-8; AP-12: part 0; AP-16: U-C4.]

- **The office record.** One page per Board office: its holders and vacancy over time, the provision behind it at its exact version, the Topics about it, and its numbered, paged history. Every history row opens its record in the ILC, for a reader allowed to see it, including CARE's note with the clause as it read then, and laws the organisation inherited. [AP-3: U-A2; AP-4; AP-7: U-TB; AP-21 and AP-22: C1-188.]

- **The Board's discussion, to the decision.**
  - **Organisation members** read the Board's discussion; only **Board members** post. [AP-17: C1-467.]
  - A Board member starts a Topic, from the Board or from an office's page, and replies. [AP-9.]
  - A Suggestion is prepared by its author (on the Board, also by the Board Coordinator or Chair), confirmed in Clarity, and opens to a vote by rule. [AP-10; AP-11.]
  - Board members answer in two steps. After a missed deadline, an active member can record the due result in one press, "Record the result". [AP-12: box 8.]
  - A vote result has its own page, saying when it took effect and whether it did. [AP-13: box 9; AP-20.]

- **A Policy's revision, governed.** A drafter writes version 2 from the Policy's page. The Board can vote separately on publishing the revised Policy (making the new version readable to the organisation's members) and on adopting it (bringing it into force); the adoption record links each vote's result. In the film, one bundled vote covers the rule change and the payment; the record still shows publication and adoption as separate acts, so a later reader can check which version took effect. The law pages list laws by rank and family, one card per law with its adoption record. [AP-14 and AP-15: box 10; AP-18: boxes 11 to 14.]

- **CARE, accountable.** CARE has its own system account, made by migration, which cannot sign in. It composes and enters its own observations, never acts for a person, and its name is reserved. The Organisation Coordinator switches CARE on or off, recorded with who chose. With CARE off, CARE offers nothing new; U-C1's record states that the office page then shows no CARE words and the same human history. (Whether an authorised reader still sees an earlier CARE entry in the ILC history is for the Reviewer to confirm at source.) From a Board payment Topic, CARE spots the Policy gap and offers "Suggest a Policy revision"; the revision and the payment can be decided in one bundled ballot, Policy first, and any trustee can split them. [AP-3; AP-6: C1-183; AP-16: U-C4; AP-19 and AP-20: C1-500.]

- **Results that say whether they took effect.** A carried vote applies its act only if the frozen wording, basis and grants still hold; otherwise the result says it did not take effect, and why. If a vote's response is lost, INTEVIA checks on a fresh connection and says: saved, uncertain, or failed with a support reference. [AP-20: C1-500.]

- **Open source, under a new licence.** INTEVIA moved from Apache-2.0 to AGPL-3.0-only (LIC-1), and the deed assigning the intellectual property from Carmian Owen to Open INTEVIA Ltd was signed, witnessed and executed on 30 November 2026. [AP-19; AP-20; the Human Governor's statement of 3 Dec, 14:15. Photographs of the executed deed are in his Drive; under capture FZ no AI seat opens them.]

Limits:
- The Alpha runs on one computer. The film and its web page are online; the Alpha is not.
- Elections, the Board's request link, notices and TIMED EVENTS' wake line are not on these pages; they are December's work.
- CARE's notes are composed by rule from the record, not by a language model.
- Legal compliance is not claimed.

## 5. The Road To It — how we got here

| Dates | Channel | What reached main | Evidence |
| - | - | - | - |
| 16 Nov | AP-1 | U-D1: Django 5.2.19 security release | `e9b842e0`; PR #65; 322 tests |
| 16–17 Nov | AP-2 | Documentation unit (the C-series Datacron, front-door refresh); U-A: Alpha trustee set-up, Topics linked to an office | `553440ef`, `0c8f3abe`; 338 tests |
| 17–18 Nov | AP-3 | U-A2: CARE's office note, the CARE setting, the office record service | `ce132285`; 366 tests |
| 18–19 Nov | AP-4 | U-C1: office record page, organisation and Circle pages, light and dark | `656ace4d`; 453 tests |
| 19 Nov | AP-5 | U-D: Alpha settings, local mail, film screens | `644638ee`; 463 tests |
| 19–20 Nov | AP-6 | C1-183: CARE's own system account; D-3 deploy script (staging); first use on his PC | `4c683ee5`; 491 tests |
| 20 Nov | AP-7 | U-TB: office history out of its box; the law behind the Treasurer seat | `5603e2a5`; 503 tests |
| 20–21 Nov | AP-8 | Record pages and the Board office holder (U-C2/U-C3 boxes 1 to 4) | `a933f92b`; 513 tests |
| 21–22 Nov | AP-9 | The Board's discussion: start a Topic and reply | `2ed222aa`; 528 tests |
| 22 Nov | AP-10 | Put a Board Suggestion to a vote; 202 docstrings applied | `ada87ac7`, `5f67b0bf`; 570 tests |
| 22–23 Nov | AP-11 | Prepare a Suggestion; Clarity | `e90a9e88`; 628 tests |
| 23–24 Nov | AP-12 | One design language and the Board's discussion at activation; answering a vote, recording a due result | `184b1b6c`, `e7ffdec6`; 660 tests |
| 24–25 Nov | AP-13 | The vote result page | `f53bcbc7`; 670 tests |
| 25 Nov | AP-14 | Nothing landed: the posts box and box 10 verified as a candidate | — |
| 25–26 Nov | AP-15 | Board posts, editing, vote results; the law pages (landed at the start of AP-16) | `5b450ecf` |
| 26 Nov | AP-16 | U-C4: CARE moves to Organisation settings; the refusal card | `6dd568ca`; 792 tests |
| 26 Nov | AP-17 | C1-467: every member reads the Board's discussion | `5aeca896`; 811 tests |
| 26–27 Nov | AP-18 | Boxes 11 to 14: draft, publish and adopt a Policy's version 2 | `00a3890e`; 836 tests |
| 27–28 Nov | AP-19 | LIC-1: AGPL-3.0-only (landed in AP-20) | `92ddf54e` |
| 28–29 Nov | AP-20 | C1-500: the bundled ballot; results that say whether they took effect | `f7fb1e40`; 1,048 tests |
| 29 Nov–1 Dec | AP-21 | CI1H: no run over an hour; journeys leave CI | `7aa68881`; 806 kept tests |
| 1 Dec | AP-22 | C1-188: the ILC history reader; the tagline on every page | `2e624da8`; 900 kept tests |
| 2–3 Dec | AP-23 | C1-644, the pre-film fixes (committed; landed 3 Dec at the start of ALPHA-PREP-24); the film published | `7a68a778`; 923 kept tests |

Four points changed the plan:
- **17 November.** The film became the centre of the 30 November Alpha, and the PC deployment moved early (plan v0.7). [AP-3.]
- **25 November, 23:41 and 23:50.** After about four hours lost to an 84-minute serial run on his PC replacing a working GitHub run, the Human Governor withdrew it: GitHub's pull-request run is the qualifying run again, and the parallel-route redesign left the December plan. [AP-15.]
- **1 December, 15:35.** He stopped C1-188's GitHub run at about 2.5 hours. His reason: GitHub stops a job at its 180-minute limit, so every failing run that reached the cap would be wasted. He ruled that no CI run may exceed an hour, target under 45 minutes, that journeys a person walks leave CI (TAR-7), and that the kept suite runs as parallel parts on GitHub. The next run took about 43 minutes; after the six-part split, C1-188's own run took 26 minutes and its run on the shared code about 22. In his words, the change "executed very well". [AP-21; AP-22; his account of 3 Dec, 14:15.]
- **2 December.** With GitHub's Actions stopped by an incident, he chose to film on the committed candidate rather than wait. [AP-23.]

## 6. Human Decisions — what the Human Governor decided

| Decision | Consequence | Source |
| - | - | - |
| Make the film "The trustee's question" the centre of the 30 November Alpha. | Every unit's scope was read against a scene. | AP-3 |
| Show rendered mock-ups, in light and dark, unasked, whenever a decision turns on what a reader sees. | Wording, colour and layout were ruled on sight, before building (items 255, 275, 293). | AP-5; AP-11; AP-15 |
| CARE is composer and enterer of its own entries, never actor; it has its own account; page views are not governed events. | CARE's notes are accountable and attributable; opening a page does not create a governance entry. | AP-3; AP-6 |
| The organisation decides whether CARE assists; with CARE off, nothing human is lost. | CARE's setting moved to Organisation settings; CARE-off is tested. | AP-3; AP-16 |
| INTEVIA speaks in teal; a person's actions are purple; one refusal card. | One design language across every page. | AP-11; AP-12; AP-16 |
| Every member reads the Board's discussion; only Board members post. | The Board's reasons are visible to the organisation it serves. | AP-17 |
| Database test runs move to the Human Governor's PC, in parallel lanes. | Box tests went from about 20 minutes serial to about 8 minutes in 9 lanes. | AP-9; AP-15 |
| GitHub's pull-request run is the qualifying run; no local whole-job run before the push. | Item 284 withdrawn after the night of 25 November. | AP-15 |
| Every suggestion is assessed for time and quality impact before it is offered (item 294). | A route card before any evidence run. | AP-15 |
| No CI run over an hour; journeys leave CI and are walked as use cases (items 322, 323). | CI from about 2.5 hours, stopped, to about 22 to 26 minutes in parallel parts, every kept test still run. | AP-21; AP-22 |
| Rules are applied by gates before every commit; code is documented by an independent seat after the build (items 314, 315). | Skipped tests and missing documentation are refused before commit. | AP-20 |
| Move INTEVIA to AGPL-3.0-only and assign the intellectual property to Open INTEVIA Ltd. | The licence landed on main; the deed was executed on 30 November. | AP-19; AP-20 |
| Film on the committed candidate during GitHub's incident. | The film was published on 3 December; the candidate landed afterwards. | AP-23 |

## 7. Exact Implementation Boundary — where it stops

- **Where it runs.** Only on the Human Governor's PC, on 127.0.0.1, against Alpha-named databases, with email to a local mail catcher. [AP-5.]
- **What the vote decides.** A vote can adopt or publish a Policy version, record a payment's approval, or both in one bundled ballot. INTEVIA records a payment's approval; it does not move money. [AP-13; AP-20.]
- **CARE.** Rule-composed notes and notices from the record; no language model is called. CARE's notices are delivered only when safe: never in Clarity or voting, never into a wider audience, never after moderation, never when CARE is off. [AP-19; AP-20.]
- **Interim mechanisms.** The Organisation Coordinator's CARE switch (a Board vote takes over where a Board is active, owed C1-473); the interim Treasurer appointment for the film; TIMED EVENTS' wake line off until rehearsed. [AP-5; AP-8; AP-16.]
- **CI.** The kept suite is the hidden-risk tests: authority, privacy and disclosure, record integrity, migrations and database guards, security and output escaping, and the ILC reader. Journeys a person walks are on the use-case sheet. [AP-21.]

Limit: refusal on the normal route does not prove that every other database path refuses. Each guard is named in its unit's records.

## 8. Verification And Evidence — how we checked the work

The qualifying evidence for every unit is a GitHub CI run through a pull request, then a hash-checked fast-forward of that exact commit by the landing kit.

| Measure | At the series' start | At its last landing |
| - | -: | -: |
| Product tests | 322 | 1,048 at C1-500; 923 kept after TAR-7 |
| Deliberate-defect checks | 31 | 31 |
| Units landed in the series | — | 25 |
| First qualifying run passed, per the unit records | — | 17 of 25; 3 did not; 5 not stated (table below) |
| Migrations | head 0109 | head 0142 |

[Sources: AP-1 to AP-23 "What landed"; C1-629's direction, section 2.]

**First qualifying run, unit by unit.** "Passed (stated)" means the unit record says the first run passed or was the first run and qualified; "passed (single run)" means the record names one qualifying pull-request run and no earlier attempt.

| Unit | Channel | First qualifying run |
| - | - | - |
| U-D1, Django 5.2.19 | AP-1 | Passed (single run, PR #65) |
| Documentation unit | AP-2 | Passed (single run, PR #66) |
| U-A | AP-2 | Passed (single run, PR #67) |
| U-A2 | AP-3 | Passed (single run, PR #68) |
| U-C1 | AP-4 | Passed (stated, PR #69) |
| U-D | AP-5 | Passed (stated, PR #70) |
| C1-183 | AP-6 | Passed (stated, PR #71) |
| U-TB | AP-7 | Passed (stated, PR #72) |
| Boxes 1 to 4 | AP-8 | Passed (stated) |
| Boxes 4 and 5 | AP-9 | Passed (stated, PR #74) |
| Box 6 | AP-10 | Passed (single run, PR #75) |
| Docstring bank | AP-10 | Passed (stated: run 1, PR #76) |
| Box 7 | AP-11 | Passed (single run, PR #77) |
| Part 0 | AP-12 | Not stated |
| Box 8 | AP-12 | **Failed**: one test of 660 (PR #79); passed on PR #80 |
| Box 9 | AP-13 | Passed (stated, PR #81) |
| Posts box and box 10 | AP-15 | Not stated (CI 1 was running at AP-15's split) |
| U-C4 | AP-16 | Passed (stated: CI 1) |
| C1-467 | AP-17 | Passed (stated: CI 1) |
| Boxes 11 to 14 | AP-18 | Passed (stated: CI 1) |
| LIC-1, licence | AP-19 | Not stated (PR #86 was running at AP-19's split) |
| C1-500 | AP-20 | **Incomplete**: every test passed but three skipped tests were unlisted (PR #87); passed on PR #88 |
| CI1H | AP-21 | Not stated: the record names round 1 at about 35 minutes and the landed round 2 |
| C1-188 | AP-21, AP-22 | **Stopped** by the Human Governor at about 2.5 hours (PR #89); round 2 passed (26 min 6 s; its PR number is not in the record) |
| C1-644 | AP-23 | Not stated in AP-23's record (its run had not started at the split) |

Totals: 17 passed (11 stated, 6 single run), 3 did not (one failed test, one incomplete run, one cancellation), 5 not stated.

**Box tests on his PC.** From AP-9, database test runs for each box ran on his PC through the box test kit, launched with one hash-checked line. The 9-lane kit cut box-test time by more than half (AP-15).

**The use-case walk.** From AP-12 he walked each unit's journeys on a server built from its tree. U-C4: 65 of the 67 cases he could try met the expected result on the first attempt. C1-188: every reachable case met first time, "the first unit with no Alpha rework". [AP-17; AP-22.]

**Runs on the shared code.** Every run on the shared code that was read passed. The Human Governor stopped the first C1-188 run at about 2.5 hours, before GitHub's 180-minute job limit; the later pull-request run took 26 min 6 s, and the run on the shared code after landing took 22 min 40 s. [AP-21; AP-22.]

Limits:
- A pass shows the checked properties on the tested commit, not every requirement.
- No test run was made to write this Datacron. Its figures come from the records named, and the census.

## 9. Findings Carried Forward — what remains unfinished

At the series' close, the open work has named homes in the owed ledger (v1.275 at AP-23's split) and in the December plan.

| Work still owed | Home | Owed row |
| - | - | - |
| The "Check for due decisions" button, and the vote screen's confirm to the engine | December unit 1 | C1-279, C1-356 |
| Elections and Coordinator recovery on screen | December unit 19 | C1-289, C1-534 |
| Every member's Board discussion requests and the subscriber live vote view | December unit 18 | C1-482 to C1-487 |
| CARE's setting by Board vote where a Board is active | December unit 24 | C1-473 |
| The reserves-policy journey (the Board Policy Manual's acceptance case) | December unit 23 | C1-494 to C1-503 |
| The CI test economy (TAR-7 over the kept tests) | The separate CI work that opened the December programme | C1-629 (a dated update outside this series: landed 3 Dec in ALPHA-PREP-24) |
| The landing page's follow-ups; the film's script documents | VC work | C1-657, C1-658 |
| The LIC-1 second commit now the deed is executed (`IP_ASSIGNMENT.md`, the ownership lines) | VC work | C1-551, C1-552 |
| The front door brought up to date with this Datacron (READMEs, crosswalks and related pages), landed with it | A documentation unit, as AP-2's was for the C series | owed (his direction, 3 Dec 14:15) |
| Online deployment of the Alpha | December, around 15 Dec | D1 |

Limit: an owed row is a record of what is due, not a plan with dates. The December plan places what v1.0 needs.

## 10. Corrections Recorded Against The Seats — mistakes and what changed

The HAT intervention log records each error at the event. These are the ones that changed how the team works.

- **A channel closed without its unit record.** ALPHA-PREP-1's record was written two days late, on the Human Governor's question. [AP-1.]
- **Runs started with the database down; whole local jobs lost to workspace restarts.** Items 238 and 242 followed; database runs moved to his PC (item 272). [AP-2; AP-3; AP-7; AP-9.]
- **A landing without its local job.** Box 8 went to GitHub without the whole local job after a ruling moved it; one test failed, about an hour of his time. A gated push followed (items 284, 285). [AP-12.]
- **Replacing what worked.** The Vision Chamber widened a request to take its own flaky workspace out of the CI path into an 84-minute serial run on his PC, about four hours lost (HI-C1-469, serious). Item 294 followed: every suggestion is weighed for time and quality first. The Vision Chamber also described the practice from memory, wrongly (HI-C1-470). [AP-15.]
- **Unlisted skips and missing documentation.** C1-500's first run was incomplete on three unlisted skips; the documentation rule had been broken across the project by every seat. Gates before commit and independent documentation followed (items 314, 315). [AP-20.]
- **A CI run heading for GitHub's limit.** C1-188's first run reached about 2.5 hours before the Human Governor stopped it, judging that any failing run reaching the 180-minute cap would be wasted. The one-hour ceiling and parallel parts followed (item 322). [AP-21; his account of 3 Dec.]
- **A feature built from a reading, not a ruling.** The tagline was built on one page only from a Vision Chamber reading; he ruled it universal. [AP-22.]
- **A wrong route in the shooting script.** Two filming restarts (film1, film2) before the final takes. [AP-23.]
- **Typed values.** Typed times, counts and digests recurred across channels; items 266, 289 and 290 now require them to come from a clock, a listing or a tool. [AP-8; AP-14.]

Limit: successful landings do not erase these failures. The log holds rows to HI-C1-587 and HP-C1-539 at AP-23's split.

## 11. IDOPT And HAT Significance — what it shows about the team

IDOPT is INTEVIA's development operating protocol: the rules for commissioning, checking and recording work. HAT is the Human–AI Team, with the AI seats working under final Human authority.

- **The practice ledger grew from item 233 to item 323 in the series.** Each item names its source event. [AP-2; AP-21.]
- **The team widened to five AI lineages**, by function: Lead Designer and Advisor (alternating between two lineages, unit by unit), Reviewer in two steps, a documentation seat, the Making Engine that commits and pushes, and outside readers for the film. [AP-4.]
- **The seats swapped roles to balance load and perspective,** box by box where useful (AP-14), and a fresh-channel Lead Designer reconciled the December plan in parts (AP-7 to AP-11).
- **A best HAT practice, found by a miss.** On code documentation: "A best *human* practice was not followed. But what we may have landed on is a best HAT practice." Machines do not need comments to read code, but do need them to know what the code was for; an independent seat reads code against its commission. [AP-20.]
- **He timed the units.** C1-467 took 3 h 26 min and boxes 11 to 14 took 3 h 17 min, by his clock: "Close to, if not, a record." [AP-17; AP-18.]

Limit: these are observations of one team over eighteen days, not proof of a general claim about the team model.

## 12. Cost And Time Evidence — time recorded

| Point | Tests in CI | GitHub pull-request run |
| - | -: | -: |
| U-C1 (19 Nov) | 453 | S015 step 29 min |
| U-C4 (26 Nov) | 792 | 52 min 54 s |
| Boxes 11 to 14 (27 Nov) | 836 | 52 min 08 s |
| C1-500 (29 Nov) | 1,048 | qualifying (run 2) |
| C1-188, first round (1 Dec) | — | stopped at about 2.5 hours |
| CI1H round 2 (1 Dec) | 806 kept | about 43 min |
| C1-188 round 2 (1 Dec) | 900 kept | 26 min 06 s; main's run 22 min 40 s |

[Sources: AP-4; AP-16; AP-18; AP-20; AP-21; AP-22.]

**The Human Governor's recorded time.** Clockify is his time record. His detailed report for 15 November to 4 December (`25c26dbcd4eece9c591176670f1fc732e4b6677a122fcf35202eee8615caa5af`, total 229 h 51 min, 89 entries) agrees entry for entry with his November report (`8a4038d3c9fe1499cada6a868159e41458a415dc04bb69360d053b3ad1e18fa9`) over 16 to 30 November. Entries before 14:32 on 16 November belong to the C series (21 h 28 min) and are excluded. Each remaining entry is attributed to the channel whose time window it started in, and each row is rounded to the nearest minute from the entries' seconds, so the rows add to the total; from the unit records' boot and split times, because his task names sometimes carried over from one channel to the next.

| Channel | Main work | Human time |
| - | - | -: |
| AP-1 and AP-2 | U-D1; the documentation unit; U-A | 12 h 48 min |
| AP-3 | U-A2 | 12 h 29 min |
| AP-4 | U-C1 | 17 h 20 min |
| AP-5 | U-D | 6 h 09 min |
| AP-6 | C1-183; D-3; first use on his PC | 7 h 34 min |
| AP-7 | U-TB | 4 h 35 min |
| AP-8 | Boxes 1 to 4; December reconciliation | 7 h 31 min |
| AP-9 | Boxes 4 and 5 | 6 h 07 min |
| AP-10 | Box 6; docstring bank | 7 h 06 min |
| AP-11 | Box 7 | 15 h 26 min |
| AP-12 | Part 0; box 8 | 10 h 44 min |
| AP-13 | Box 9 | 5 h 09 min |
| AP-14 | Posts box and box 10 candidate | 4 h 55 min |
| AP-15 | The run kit; the night of 25 November | 9 h 33 min |
| AP-16 | U-C4 | 7 h 05 min |
| AP-17 | C1-467 | 3 h 26 min |
| AP-18 | Boxes 11 to 14 | 5 h 23 min |
| AP-19 | C1-500 parts; LIC-1 | 17 h 23 min |
| AP-20 | C1-500 to landing | 9 h 43 min |
| AP-21 | C1-188; CI1H | 27 h 10 min |
| AP-22 | CI1H and C1-188 landings; use cases | 0 h 21 min |
| AP-23 | C1-644; recording the film | 10 h 26 min |
| **The series** | **25 units joined the shared code; the film recorded** | **208 h 23 min** |

- **17 working days logged, 16 November to 2 December,** every one of them over 8 hours; the longest, 28 November, logged 16 h 34 min.
- **About 8 h 20 min of his recorded time for each unit landed**, against 6 h 39 min in the C series. The series also carried the film, the PC deployment and four channel-level process changes.
- **AP-21 took 27 h 10 min,** the largest single channel: C1-188, the ILC reader, with the two-hour run and CI1H, the one-hour ceiling. AP-22's landings of both are logged separately.

Limits:
- The film's editing and publication (the night of 2 December and the morning of 3 December) is not in the report: no entries after 21:34 on 2 December. AP-22's evening (1 December after 18:22) is also unlogged. Both are owed as his figures if he wants them counted.
- Clockify records one activity at a time; parallel work is logged under whichever task was running.
- The figures are the Human Governor's time only. AI seat time and usage costs are not included.
- An entry that crossed a channel's split (28 November, 07:15 to 16:14) is attributed whole to the channel it started in.

## 13. What This Series Did Not Do — out of scope

- It did not put INTEVIA online. The Alpha runs on one PC.
- It did not build elections, Coordinator recovery or committees on screen, or the Board's request link.
- It did not switch TIMED EVENTS on: a due result is recorded by an active member's press.
- It did not bring EVENTS, SERVICE or EDUCATION onto pages; LIBRARY joined only through the law pages.
- It did not call a language model: CARE's words are composed by rule.
- It did not finish the December plan's first unit; that began in ALPHA-PREP-24.

## 14. Authority Boundary And Pending Human Disposition — what the Human Governor still needs to decide

- The Human Governor asked for this Datacron on 3 December 2026: "We need to capture all the work in Unit Records in a Datacron", meaning "the Nov 30 plan work", "more correctly, it was ALPHA_PREP".
- **The name** *The ALPHA-PREP Series — Screens, the Board's Decisions and the Film*, and its filename, are proposed for his approval.
- **To land with it:** a front-door refresh (READMEs, crosswalks and related pages), as the C-series Datacron landed with one (his direction, 3 Dec, 14:15).
- **Owed before acceptance:** confirm each Drive unit record byte-identical to its staging copy (§2); his ruling on how to treat the two unlogged periods in §12: the evening of 1 December after 18:22, and the film's editing and publication on the night of 2 December and the morning of 3 December. Until he rules, the measure is labelled "recorded time".
- **Review.** By past practice a Datacron draft is checked against its sources by a Reviewer before he accepts it. Each revision is a new file with its own digest.
- **Acceptance.** His authorisation to commit the Datacron is his acceptance, under the standing ruling of 19 October.

Limit: accepting this record does not close §9's open work or adopt new product scope.

Final authority remains with **Carmian Owen, Human Governor**.

## Glossary

| Term | Plain-English meaning |
| - | - |
| Datacron | A lasting account of what was built, its evidence, decisions and unfinished work. |
| ALPHA-PREP-1 … 23; AP-n | The twenty-three Alpha-preparation channels; the unit record of channel n. |
| Unit record | A channel's own account of its work, written at its close. |
| Alpha | INTEVIA's first usable release, run on the Human Governor's PC for the film. Beta follows in January. |
| The film; "The trustee's question"; "Six months later" | The funder film's working name and its published title. |
| U-A, U-A2, U-C1 … U-C4, U-D, U-TB | Alpha units: storyboard services, pages, deployment, the office timeline box. |
| Box; part; posts box | A bounded piece of a unit's design or build, of about 30 minutes. |
| C1-n | A row of the owed ledger: work due. C1-183 is CARE's account; C1-188 the ILC history reader; C1-467 the Board discussion for all members; C1-500 the bundled ballot; C1-644 the pre-film fixes. |
| CI1H | The unit that brought every CI run under an hour. |
| LIC-1 | The licence change to AGPL-3.0-only. |
| D-3 | The deploy-and-reset script the Human Governor runs on his PC. |
| Living Organism; organisation | INTEVIA's term for an organisation. |
| Board; Board Coordinator; Board Chair | An organisation's governing body, and its roles in INTEVIA. |
| Topic; Suggestion; Clarity; vote | A discussion thread; a proposal that can go to a vote; the step where members confirm they understand the wording; the members' decision. |
| Bundled ballot | One vote carrying a Policy revision and a payment, Policy first. |
| Policy; law; publication; adoption | An organisation's rule; its governed text; the vote that makes a version public; the vote that brings it into force. |
| CARE | INTEVIA's assistance and observation function, which can be switched off. |
| ILC | INTEVIA Lineage-Chain: the governed record of who did what, when, and under which rule. "View in ILC" opens a history row's record. |
| TIMED EVENTS | The engine that lets deadlines catch up by themselves. |
| CI; qualifying run; main run | GitHub's automatic checks; the run whose pass is the evidence before landing; the run on main after landing. |
| TAR-7 | The rule that a journey a person walks is tested by the use-case walk, not in CI. |
| Box test kit; lanes | The scripts that run a box's database tests on his PC, split into parallel lanes. |
| Use-case sheet; walk | The list of journeys he walks on a server built from a unit's code. |
| Main; commit; landing | The shared version; a precisely identified saved version; accepting a commit into main. |
| Migration | A numbered change to the database's structure. |
| Deliberate-defect check | A fault put in on purpose to show a test notices it. |
| Landing kit | One reusable set of scripts that commit, open, watch and land any unit. |
| IDOPT; HAT; AI | INTEVIA's development operating protocol; the Human–AI Team; artificial intelligence. |
| Human Governor; Vision Chamber; Lead Designer; Advisor; Reviewer; Making Engine | Final Human authority; coordinates and checks claims; designs and builds; reviews independently; reviews code or documentation; commits and pushes. |
| SHA-256 | A file fingerprint that identifies its exact contents. |

## Appendix: Source records

[Skip back to the story](#six-months-later-could-a-new-trustee-explain-the-boards-decision)

The unit records' SHA-256 fingerprints, of their staging copies in `C1_VC\SPLIT\`:
| Unit record | Days | SHA-256 |
| - | - | - |
| AP-1 (v1.0) | 16 Nov | `89019a0ba29c6976dbe3d63161ae5830dc41ec6007dd1ed76b228e6fd92468b7` |
| AP-2 (v1.1) | 16–17 Nov | `4bb4c4016d1314cc8decac57ab284e5d290f8699daad85dab1e89bb8c6cde307` |
| AP-3 (v1.0) | 17–18 Nov | `342b0acc61ccd2b195853afb3ee3bfd16b8ed321e570066748c47b49b0718318` |
| AP-4 (v1.0) | 18–19 Nov | `494d2e5d747a4ec382d7e1ab8dc2a213a7a86d2277b2b8eb20ade9f90f68c3d2` |
| AP-5 (v1.0) | 19 Nov | `075358b38fe0fb1907d3a64e8aee60a9da62e2846acd78994f85dc09ab06f618` |
| AP-6 (v1.0) | 19–20 Nov | `6e2e4523b9cbed03314adc4eeb90ba5cd9eb1ddc4602225c83fa1edaae5dc184` |
| AP-7 (v1.0) | 20 Nov | `89bc00d19a27ead0fcba6bb4d9d8dd646da83803a9706a7dd622ec1da06902e1` |
| AP-8 (v1.0) | 20–21 Nov | `ce61eab89c2953e6dbafd8b117ba3f7f25871bdb690aa9ac3058bf1d0c96bd6a` |
| AP-9 (v1.0) | 21–22 Nov | `129db14a30f841c16f6b62fe8455fd7eda89dc13c302db7b2b99952214c7ab82` |
| AP-10 (v1.0) | 22 Nov | `073a5a915ec4041229b0aa79933ef36cd48983db816bb7950a8567a9965c9ddb` |
| AP-11 (v1.0) | 22–23 Nov | `e893417edd9d672f812e20121c927384c5beaf5444291ca8b300ee6959332be8` |
| AP-12 (v1.0) | 23–24 Nov | `66aac79feb739dd0b49366944193de2b557be6de89bcbe174b82d821e60be115` |
| AP-13 (v1.0) | 24–25 Nov | `8fa12a3d4b8403f6ab8bda5c6d9490f10b284217bd4ba8c476d28ceec8dd9793` |
| AP-14 (v1.0) | 25 Nov | `886085e5e87b4e4ee1abc2eb48a826c77693599c0c47152a50e13f6f59d03e97` |
| AP-15 (v1.0) | 25–26 Nov | `ba81b589a6ecd71111bf1e9b3bbc250c11dbce86fc5d175550b621c4efb594d6` |
| AP-16 (v1.0) | 26 Nov | `e594df3fdbf0a802f80968796eca5e72bdbae820526113063c75c52a108f0363` |
| AP-17 (v1.0) | 26 Nov | `4587c5750da466f950fd4db9b02e1d95e484de09008ea090cc5516a88a9ad0d0` |
| AP-18 (v1.0) | 26–27 Nov | `e160939f5339fb585c2c6f79a3b7fd0012ef850e24d396b97c57fad581509b92` |
| AP-19 (v1.0) | 27–28 Nov | `06ec32f76b4e17c105d97d42dc84cdfd6a6e749e0b6e30810ccf3c66d901ccd6` |
| AP-20 (v1.0) | 28–29 Nov | `270ca7280d3a2d6f24d1076d3f09d481ee62e7169351a5e658ba973eb717d900` |
| AP-21 (v1.0) | 29 Nov–1 Dec | `05cae0169a2524388b1dce4199540f6da7ff7f2a6becab5a635da29e5f4ded79` |
| AP-22 (v1.0) | 1 Dec | `7664b1def098a9ab956605ffd35bb960bd4380c220c4363527d057c49925d0ab` |
| AP-23 (v1.0) | 2–3 Dec | `3d34c60a6dc35d2c160f2aaa30c0193c4836b7b02c70c2e71c3885d04cd5df31` |

The Clockify reports: 15 November to 4 December `25c26dbcd4eece9c591176670f1fc732e4b6677a122fcf35202eee8615caa5af`; November `8a4038d3c9fe1499cada6a868159e41458a415dc04bb69360d053b3ad1e18fa9`. The census script: `1dbb870d5794a62748ecc476ea83211826346d6abb4dda830556f2a052c69ad9`.

Final authority remains with **Carmian Owen, Human Governor**.
