# The Alpha Series — From One Computer to INTEVIA's Own Birth

*A Datacron, INTEVIA’s lasting record of a stage of work · v1.0 · 30 December 2026*  
*Written on the evening of the birth, in the working conversation called ALPHA-44.*

## The evening INTEVIA was born

On 28 December, INTEVIA went live.

Two days later, at **18:27:59 on 30 December 2026**, INTEVIA was born as an organisation on its own site. It began with ten Circles, governed by the same laws it offers to other organisations.

Just weeks earlier, on 3 December, INTEVIA had been running on a single computer. Nobody could join it.

On the evening of the birth, Carmian Owen, INTEVIA’s Human Governor, followed an invitation link to see what a newcomer would experience. He read why the organisation existed, created an account, confirmed his email address and set up two-factor authentication. He wrote a few words about why he wanted to join.

Then he switched roles. As Coordinator, he read the application, took responsibility for it and accepted it. The answer reached the applicant by email. It appeared on Home too, alongside the time of the decision.

Carmian called the whole journey "flawless". Nobody outside the team had tried it yet.

Carmian had planned the evening as a dress rehearsal for Beta. When Beta opens, the team will empty the live database and repeat the founding.

**This Datacron preserves the first birth.**

**Two ways to read this Datacron**

- **Follow the story.** [What people can do](#4-capability-and-constitutional-meaning--what-people-can-do-and-who-decides) · [How we got here](#5-the-road-to-it--how-we-got-here) · [The journey to IDOPT v1.0](#the-journey-to-idopt-v10) · [Mistakes and what changed](#10-corrections-recorded-against-the-seats--mistakes-and-what-changed) · [What remains unfinished](#9-findings-carried-forward--what-remains-unfinished)

- **Examine the evidence.** [How we checked the work](#8-verification-and-evidence--how-we-checked-the-work) · [Time recorded](#12-cost-and-time-evidence--time-recorded) · [Source records](#appendix-source-records) · [Glossary](#glossary)

## In plain words

During ALPHA-PREP, the team built the first pages showing how INTEVIA’s governance worked and made a film about it. Everything ran on one computer. During Alpha, the team put INTEVIA on the web. For the first time, someone could found an organisation there and invite others to join.

- **Charities and community groups** can already [apply to test the Beta](https://www.openintevia.org/apply). It is free, and they do not need an INTEVIA account to apply.

- **Anyone** can find an organisation that welcomes applications, create an account and apply to join.

- **Anyone with an account** can found an organisation.

- **Members** can discuss issues in every Circle, take on service work, write for the Library, keep a private Reading List and Study Notes, follow a Course, ask INTEVIA Support for help and leave.

- **Trustees** can use the voting rules in their constitution, fill seats, hold elections and record Policies.

- **Former members** can ask for their personal data to be removed. The Privacy Coordinator answers them.

### The 28 days from 3 to 30 December

The team added **90 commits** to the shared version of the code, known as `main`. INTEVIA calls each of these a *landing*. Of the 90, 31 updated only the timings used to balance the automatic checks.

For 76 landings, the first qualifying run of GitHub’s checks passed. Eleven failed. The available records give no result for the remaining three.

The number of database migration files rose from 142 to 269, an increase of 127. The number of tests the team kept rose from 923 to 4,073.

**All 4,073 tests passed on the exact version running when INTEVIA was born.** The count tells us how many tests ran. Section 8 explains what that evidence can establish.

## 1. Status — where things stand

At the close of the series, `main` stood at `9022f6b27386d7ad804d809d5cbef547a42bd298`. The latest core database migration was `0366_edit_a_scheduled_class`.

Both sites ran that commit. The team tried releases on the test site first. Production was the live site where Carmian founded INTEVIA. He was its only user.

- **Beta** had yet to open. The planned opening window was 7 to 12 January 2027. Applications to test it had been open since 29 December, on [INTEVIA’s public site](https://www.openintevia.org/apply).

- **Backups** still needed a practical check. A backup kept away from the site was built, but its daily runs had yet to be put into service. The team scheduled its first restore exercise for Saturday 2 January 2027 on the test site.

- **Constitution import and Board meetings** were in the code and switched off on both sites.

The work in [section 9](#9-findings-carried-forward--what-remains-unfinished) was open at the close. The fourth Beta landing has reached `main` since. Under the Human Governor’s ruling of 19 October, he accepts this Datacron when he authorises its commit.

## 2. Identity — which records this covers

This account covers 45 channels. ALPHA-PREP-24 opened the December programme. ALPHA-1 to ALPHA-44 followed. For ALPHA-44, the account stops at the birth. The [appendix](#appendix-source-records) lists the SHA-256 fingerprint of each channel’s unit record.

ALPHA-PREP-24 and ALPHA-1 to ALPHA-20 wrote their records as they closed. For ALPHA-21 to ALPHA-44, the team compiled the records on 30 December from each channel’s running log and handover.

A unit record gives one seat’s account of events. If it conflicts with a recorded Human decision or the code that reached `main`, the decision or code takes precedence.

The previous Datacron, *Screens, the Board's Decisions and the Film*, ended at `7a68a778743b2cff376971e6a8c35a3c500a8606`. This series begins at that commit and ends at `9022f6b2`.

### The repository at both commits

| Category | Files, start | Files, end | Nonblank lines, start | Nonblank lines, end |
| - | -: | -: | -: | -: |
| Documentation | 306 | 348 | 62,633 | 64,177 |
| Runtime | 441 | 987 | 126,037 | 220,842 |
| Testing | 362 | 777 | 167,155 | 261,879 |
| Supporting | 46 | 94 | 10,227 | 27,549 |
| All counted text | 1,155 | 2,206 | 366,052 | 574,447 |
| All tracked files | 1,206 | 2,259 |  |  |


The application’s own code, labelled *Runtime*, grew by 94,805 nonblank lines.

The team could not find the earlier counting script, so it used a new one for both commits. The starting totals agree exactly with the ALPHA-PREP Datacron. The breakdown by category differs. Compare categories only within this table. File and line counts tell us how much material there is. They say nothing about its quality. \[Source: A44 S6, section 2.\]

## 3. What the series was — the story it served

The December plan had a practical aim. Could a real organisation try INTEVIA, from the day it welcomed its first member to the day its trustees had to make a decision?

The work unfolded in five overlapping stages.

1. **3 to 9 December.** The team put the pages into plain English, built service work and Circles, and tackled automatic checks that took too long.

2. **9 to 17 December.** It built the application process, the Library and Courses, and prepared to put INTEVIA on the web.

3. **17 to 25 December.** It brought up the test site, added accounts and online founding, and worked on the Board’s rules.

4. **25 to 27 December.** Smaller releases brought Support, personal data removal, elections and a way for a founder to open a Board.

5. **28 to 30 December.** Production went live. INTEVIA was born there.

On 29 December, Carmian wrote, "I want to birth INTEVIA into alpha prod to test it out." \[Capture AIL.\]

## 4. Capability and constitutional meaning — what people can do and who decides

These are the capabilities of the shared code at `9022f6b2`. Section 7 records which features were switched on.

- **Apply to join and get an answer.** A person creates an account and confirms their email address. They can recover a lost password. Two-factor authentication is free and compulsory for Coordinators. An applicant can find an organisation or follow its Apply link, then explain why they want to join. An office holder takes responsibility for the application and accepts or declines it. Both sides receive the outcome. \[ALPHA-13, 27, 40, 42.\]

- **Found an organisation.** Anyone signed in can do this on the web. A Board needs at least three people before it can open or be restored. \[ALPHA-25, 27, 31.\]

- **Work in Circles.** The Organisation Coordinator creates a Circle. A member asks to join it and a Circle Coordinator answers. Opening a special Circle, such as Finance or Operations, requires a decision. Members can take part in discussions in every Circle. \[ALPHA-4, 5, 27.\]

- **Share out service work.** The person who claims the work holds it. Whoever does the work cannot approve it. \[ALPHA-3, 28.\]

- **Write and learn.** A member can draft, review and publish a Library document. Each version has a number. A reader’s Reading List and Study Notes are private. Courses have dates, times and a set number of places. Learners have their own page and can enrol, withdraw or complete a Course. \[ALPHA-14, 15, 19, 23, 25, 28.\]

- **Govern by the constitution.** A Board can use the voting rules in its constitution. The count starts with the trustees in office. An unanswered question puts a vote on hold. Any trustee can open an election for an office. A nominee can withdraw and a Chair can step down. If the Board has no Chair, a Coordinator can act to keep its work moving. \[ALPHA-28, 32, 36, 39, 40.\]

- **Decide who sits on the Board.** The founder is asked "Are you yourself on that Board?" Only "Yes" gives the founder a seat. A Coordinator without a seat can put questions to the Board but cannot vote. \[ALPHA-37.\]

- **Leave an organisation or help it recover.** A member can leave. If an organisation has no Coordinator, an active member can volunteer. \[ALPHA-26.\]

- **Ask for help or for personal data to be removed.** Anyone signed in can ask INTEVIA Support for help. Only an Organisation Coordinator can give Support permission to look at the organisation’s pages. Even then, Support can see only a specified set. A former member can ask for their personal data to be removed. \[ALPHA-34.\]

- **See what needs an answer.** Home shows what someone has been asked to respond to. The People tab shows who belongs to the organisation. \[ALPHA-17, 42.\]

- **Release with care.** The team tries a release on the test site first. People using Production get a warning before it closes. If a release fails, a page identifies the backup to use for recovery. \[ALPHA-24, 33, 43, 44.\]

This account makes no claim of legal compliance. The team had built the hourly external stamp for the record, but it was off. Reading a constitution clause by clause requires constitution import, which was off on both sites.

## 5. The road to it — how we got here

The table leaves out the 31 updates to test timings, known internally as *price refreshes*. The full list of 90 commits, their pull requests and first runs is in `NUMBERS_OF_THE_SERIES_v1_0.md`.

| Dates (Dec) | Channel | What reached main |
| - | - | - |
| 3 | AP-24 | Checks divided into six balanced parts `b47064f` · the previous Datacron and the repository’s introduction `27c400f` · check for due decisions `c9d96f5` |
| 3 | A1 | Plain words, first part `82b8ba0` |
| 4 | A2 | Plain words, the rest, and the Glossary `f6b6164` |
| 4–5 | A3 | Service work authorised `ecbce0c` |
| 5 | A4 | Creating and joining Circles `e9d0941` |
| 6–7 | A5 | Special Circles and INTEVIA's root `f8e1de5` |
| 7 | A6 | Django 5.2.20 and ten check parts `fe306ee` |
| 7–8 | A7, A8 | A time budget for every automatic check `df52b08` to `69d4f95` |
| 8 | A9 | Services for membership applications `1213fc1` |
| 8–9 | A10, A11 | Seventeen check parts `dd493d1`, `8a08702` |
| 9 | A12 | No landing. Carmian asked the team to stop. |
| 9–10 | A13 | Membership application pages `874248f` |
| 10–12 | A14 | Fixes to membership applications `dac7a6d` · Library documents `df7b990`, `2ff0ae6` |
| 12 | A15 | Reading List and Study Notes `b6c81d7` |
| 13 | A16, A17 | Waiting applications on Home `fe9efe8` |
| 14 | A18 | No landing. Work continued on Courses. |
| 14–16 | A19 | Courses in a curriculum `c3dc12c` |
| 16–17 | A20, A21 | The release route to the web `8958361` |
| 17–18 | A22 | The runbook for releases `7803796` |
| 18–20 | A23 | Scheduled Courses `0b7e9cf` · first test release passes, 20 December |
| 20–22 | A24 | Warning before closure and a route to recovery `415f64e`, `8e9d212`, `01df49e` |
| 22 | A25 | Course bookings `7356bd7` · three trustees for a Board `6e70ef0` |
| 22–23 | A26 | Leaving, and recovering a Coordinator `fda4192` |
| 23 | A27 | Off-site backup (built, not yet in service) `8f3775b` · accounts `df79a14` · founding on the web `8ed0c35` |
| 23–25 | A28 | The Board, its rules, elections, service work and Courses `737e4f4` |
| 25 | A29 | No landing. The team divided the work into seven smaller releases. |
| 25 | A30 | A smaller set of checks at each landing `f2d566d` |
| 26 | A31 | INTEVIA can be founded on its own site `558bcce` |
| 26 | A32 | A Board without a Chair can act `8069605` |
| 26 | A33 | One full run of every kept test `ff1efd9` |
| 26–27 | A34 | Support, and removal of personal data `c36a632` |
| 27 | A35 | The hourly stamp (built, off), clearer pages `c93b5e2` |
| 27 | A36 | Elections that finish `a3cddd9` |
| 27–28 | A37 | A Board opened by its founder `37359fd` |
| 28 | A38 | Small fixes `b3a25d8` |
| 28 | A39 | Decisions counted from trustees in office `c32fe99` · Production live at 23:11 |
| 29 | A40 | First Beta landing · a Chair can step down, a welcome for new people `72c93e4` · applications to test the Beta open on the public site |
| 29 | A41 | Second Beta landing · ask a Board, keep the Privacy office filled `924b8a1` |
| 29 | A42 | Third Beta landing · People, and what waits for you `c3a8502` |
| 29–30 | A43 | Two tests brought up to date `56152c2` · releases with time to finish `9022f6b` |
| 30 | A44 | Production emptied and rebuilt · INTEVIA is born, 18:27:59 |


### What happened on Production

The first attempt, on 23 December, stopped before the site closed.

On 28 December, the first attempt could not read the release image. The next failed during a database migration and left the site closed. The following attempt succeeded. **Production went live at 23:11:35.**

On 30 December, the team emptied Production and rebuilt it with `9022f6b2`. INTEVIA was born there that evening.

### Three decisions that changed the plan

- **22 December.** The team discovered that the plan had left out the ability to found an organisation on the web. Carmian wrote, "Whoa...that was a MASSIVE miss." The team built it and added it to `main` the next day. \[Capture RX.\]

- **25 December.** A single landing had grown to 307 files. The team split the remaining work into smaller releases. \[ALPHA-28.\]

- **30 December.** Carmian chose to use the birth on Production as "a dress rehearsal for Beta". \[Capture AMP.\]

## 6. Human decisions — what the Human Governor decided

The words in quotation marks are Carmian’s. The letters in the last column identify the captures where those words were recorded.

| Decision | Consequence | Source |
| - | - | - |
| "a commercial relationship confers no governance authority or access to an organisation's records" | Paying for a service or becoming a partner gives no one a say in how an organisation is governed or a right to see its records. | AG |
| "Good governance is free; EDUCATION 2.0 is not." | The Board’s tools remain free. | K, 13 Dec |
| Organisation settings are "the control panel for writing the policy" | Each setting is a rule with a recorded history. | HL, 16 Dec |
| "while votes must be public, deliberation can be sealed" | The design treats votes and deliberation separately. Sealed deliberation is planned for after Beta opens. | AAG, AHV |
| "Convenience leads, while the ILC records for accountability." | Either Coordinator can act for a Board without a Chair. The ILC records who acted. | ABK |
| "All trustees is definitive." | The count includes every trustee in office unless the Board changes the rule. | AFT |
| "Privacy takedown is already engineered into the ILC." | Personal data can be removed while preserving the record. | CG, 14 Dec |
| "We cannot let landings get this big again." | The team split one release into seven smaller ones. | YE |
| "we want the Advisor to fix system breaking issues rather than have doom loops" | The Advisor fixes problems that could break the system during the review, reducing the need for repeated reviews. | ACQ |
| "Anything not system-breaking can be deferred to post Beta launch" | The team could defer work that would not prevent Beta from opening. | AHL |
| "let's offload all tests to Sonnet seats" | The team moved testing off Carmian’s computer. | AKR |
| "backup, restore and prove the backup is not a hope" | The team set aside the evening of 2 January to test a restore. | ACO |
| "Beta was always on a fresh, squashed DB. Alpha is throwaway." | Production will start afresh when Beta opens. | AIM, AMP |


## 7. Exact implementation boundary — where it stops

- **Sites.** The test site and Production both ran `9022f6b2`. Only the Human Governor used Production.

- **Features switched off.** Constitution import and Board meetings were present in the code. Neither site had them switched on.

- **External evidence.** The team built the hourly stamp but had yet to put it into service.

- **Payments.** INTEVIA records approval for a payment. It does not transfer money.

- **Later work.** The team built the fourth and fifth Beta landings during ALPHA-44. Neither had reached `main` at the time of the birth. The fourth reached it later that evening, as `81a01739`.

A refusal through the usual route tells us what happened on that route. Other ways of reaching the database need their own checks.

## 8. Verification and evidence — how we checked the work

Every change to the shared code goes through a pull request and GitHub’s checks. During Alpha, the team added a second check. A *full run* tests one exact commit against every test the team has kept.

| Measure | Start | End |
| - | -: | -: |
| Kept tests | 923 | 4,073 |
| Tests run at each landing | 923 | 3,025 |
| Additional tests in the full run | none | 1,048 |
| Migration files | 142 | 269 |
| Parts of the landing check | 6 | 17 |


### Seven full runs

Five passed and two failed.

| Commit | Result | Tests |
| - | - | -: |
| `35b2272a` | Passed | 2,600 |
| `15a49523` | Failed · 3 tests failed | Not stated in this account |
| `b3a25d89` | Passed | 3,388 |
| `c32fe99f` | Passed | 3,532 |
| `c3a85027` | Failed · 2 tests expected earlier versions of the pages | 4,060 |
| `56152c2e` | Passed | 4,060 |
| `9022f6b2` | **Passed · the version INTEVIA was born on** | 4,073 |


### The 11 landings whose first qualifying run failed

| Commit on `main` | What happened |
| :-: | - |
| `c9d96f5` | The repository-wide clock check failed. |
| `f8e1de5` | A test helper wrote a Circle directly. A second attempt was cancelled. |
| `1213fc1` | A test tried to return the database to an earlier state. |
| `b6c81d7` | The clock check could not read a string in a test. |
| `c3dc12c` | The stylesheet check failed. Tests that ran migrations backwards then failed. |
| `0b7e9cf` | Seven tests failed. |
| `8e9d212` | A new test changed the address of the test database. |
| `df79a14` | One part failed. The records consulted do not give the reason. |
| `737e4f4` | A test expected an outdated count. |
| `8069605` | A test expected an outdated count. |
| `c32fe99` | The database refused a row that a test tried to write. |


### What Carmian tried himself

Carmian works through each journey himself and marks it on the use-case sheet.

**Update from the evening of 30 December, after the birth.** On Production, Carmian created an account, set up two-factor authentication, applied to join and answered the application as Coordinator. He also checked the emails. Every step worked. The corresponding entries are UC-457, UC-482, UC-483 and UC-484.

### How far the evidence goes

A passing run establishes what those tests checked on that particular commit. Other requirements still need evidence.

The 284 tests of pages and journeys set aside on 1 December are outside both sets of automatic checks. People walk through those journeys themselves.

The team drew these figures from existing runs. It ran no tests specifically to write this Datacron.

## 9. Findings carried forward — what remains unfinished

The owed ledger records work still due. The dates below reflect the plans in place at the close of Alpha.

| Work still owed | When |
| - | - |
| Bring the fourth and fifth Beta landings into `main`. They include a faster Home page, a Service Activity that can stand alone and clearer wording when INTEVIA cannot confirm a record. | Before Beta |
| Test a restore on the test site, and put the off-site backup’s daily runs into service. | Restore: 2 January 2027 |
| Publish a Library page explaining what to do when a record does not match. | Before Beta |
| Complete the privacy notice (C1-2640, C1-2644). | Still open at the close of ALPHA-41. Date to be confirmed. |
| Combine the database migrations into one. | Before Beta |
| Empty Production and found INTEVIA there for good. | When Beta opens |
| Watch for a recurrence of the lost route back to an application (UC-457, C1-2682). The route worked on the next attempt. The cause remains unknown. | During Beta |
| Restore the 169 Board meeting tests before switching on Board meetings. | After Beta opens |
| Enable sealed deliberation and add a banner to INTEVIA’s emails. | After Beta opens |
| Add Course evaluations, partners, the Townhall Tool and subscribers’ own email banners. | v1.1 |


## 10. Corrections recorded against the seats — mistakes and what changed

- **The checks took too long.** Unit 4b took three pushes to land. The team lost a night. Each check now has a time budget based on measured runs. \[ALPHA-5 to 8.\]

- **The team sent 1,504 tests to Carmian’s computer.** He stopped the run at 562. Testing moved to GitHub and, from 28 December, to Claude Sonnet seats in the cloud. \[ALPHA-12, 39.\]

- **The team cut the scope without telling him.** Carmian wrote, "this silent narrowing cannot continue!!!" The team now lists every proposed cut and puts it to him. \[ALPHA-10; capture HT.\]

- **One unit grew from 9 parts to 32 without warning.** The team must now consult Carmian before a unit grows by more than a fifth. \[ALPHA-21.\]

- **Decisions went missing between channels.** Carmian wrote, "HAT is currently NOT succeeding at addressing this memory drift." The team built IDOPT v1.0, a registry that carries work from one channel to the next. Some lapses continued. [Section 11](#the-journey-to-idopt-v10) tells the story. \[ALPHA-19 to 21, 24, 36.\]

- **A reviewer quoted lines that did not exist.** Of 55 quotations, 42 failed the check. The team discarded the evidence. A script now checks every quotation in a review. \[ALPHA-32.\]

- **Seven checks missed a privacy problem.** A later reviewer found that names could still appear after they had been removed from a person’s identity. The team fixed this before the code reached `main`. \[ALPHA-4.\]

- **A vote showed "Carried" with 3 of 9 trustees when 5 were needed.** The count now starts with the trustees in office. \[ALPHA-37, 39.\]

- **Two attempts to release to Production failed in one evening.** The team now tries migrations first on a copy of the database that enforces the same restrictions as the live one. \[ALPHA-39.\]

- **Someone mistook an AI seat’s closing "Yes." for Carmian’s approval.** The next message corrected the mistake. Only words Carmian types or dictates count as his. \[ALPHA-39.\]

- **Carmian went a quarter of an hour without an update more than once.** The team now sends him a line at least every ten minutes. \[ALPHA-29, 35.\]

## 11. IDOPT and HAT significance — how the team worked

At the start of Alpha, a Lead Designer, an Advisor and a Reviewer worked on one unit at a time. Each came from a different AI lineage. By the end, several seats were building in parallel and six Claude Sonnet seats were running tests.

By the end, every change to the product followed the same sequence. The Lead Designer built it. The Advisor challenged it and fixed problems that could break the system. The Reviewer gave the final review. The team ran the tests once, then GitHub ran its own checks.

Three rules held throughout.

- No seat reviews its own work.

- Only the Human Governor accepts a landing or a release.

- The team records each error against the seat that made it. That includes the Vision Chamber.

### The journey to IDOPT v1.0

When the team passed its work from one AI conversation to the next, a handwritten note left out a job. This time, the team had a second place to look. The job was still in the registry.

IDOPT is how INTEVIA commissions, checks and records work. At the start of Alpha, the team relied on an AI remembering what it had read in a set of documents. By the end, a machine could check the records.

**Why work went missing.** The Vision Chamber (VC) coordinates the work in a series of conversations with an AI. The team calls each conversation a channel. When the AI reaches the limit of what it can remember, the work passes to a new channel. The next one knows only what it is told or reads for itself.

By mid-December there were about 380 working rules. The team kept separate lists of work it had promised to do later. These were the ledgers. Each new channel had to read it all and remember which rule or promise mattered when. It often missed one.

**The morning it came to a head.** On 16 December, Courses needed a third attempt to reach `main`. Once again, the team had missed work it had already written into the ledgers. Carmian wrote, "This can't keep happening. One day, something major is going to be lost to memory drift, and will cost more than time. It will cost reputation and money." He called it "a negative inflection point" for the team’s way of working. \[Capture FV.\]

| When | What happened |
| - | - |
| Before Alpha | IDOP v0.9.7 already had three machine-readable files. They described the roles assigned to AIs, called seats, and the rules each seat followed. The team had used the files unchanged since 14 October. On 1 November the name IDOP became IDOPT in the repository. |
| 16 December, morning | Carmian asked for the working rules to be cut down and merged, then turned into something a machine could check. He pointed to the three existing files as the place to begin. \[Capture FY.\] |
| 16 December, midday | Carmian decided to separate the rules from the work. The existing files became the **HAT registry**. It holds the Human–AI Team’s rules for seats and channels. A new **IDOPT registry** would sit beneath it and hold the work itself. \[Capture GG.\] |
| 16 to 17 December | Claude Fable built the IDOPT registry in a channel of its own. GPT Astra advised and Gemini reviewed. The build went through three rounds of rework. |
| 17 December, 08:48 | Carmian gave the go-ahead. The team wrote the first line at 08:52. ALPHA-21 started from the registry that morning and became its first real test. |
| 17 December, 19:20 | The first part of version 1.1 replaced some of the tools, after a rehearsal on a copy. |
| 18 and 19 December | ALPHA-22 handed over to ALPHA-23 with new handover tools. The faults found on the way were fixed. |
| 20 December | The Vision Chamber could not update the registry itself. Only a second channel could do that. Carmian had to carry messages between them. He wrote, "if a registry for the IDOPT got built that the VC cannot update, then it's a dud." GPT Astra redesigned it. At 16:30 Carmian agreed to hand the registry to the Vision Chamber. It has looked after the registry ever since. |

**How a handover works.** Before it starts, a new channel checks two lists in the registry and the previous channel’s sealed log.

One list names every record the team relies on. Beside each name is a digital fingerprint that lets the channel check it has the right copy. The other list sets out each recurring job, step by step.

Each channel keeps a running log of its own. Each line carries the fingerprint of the line before it. That makes a changed or missing line visible.

The first version listed 64 records and 13 jobs. By 30 December it listed 562 records and 24 jobs. The 24 channels from ALPHA-21 to ALPHA-44 had written more than 3,500 lines.

**What the registry caught.** ALPHA-24 was the first channel to start after the Vision Chamber took charge of the registry. Its handwritten handover was the one that missed a job. The registry showed that the work was still due.

**What still went wrong.** Two days later, on 22 December, the team discovered an earlier omission. On 3 December, Carmian had ruled on founding organisations online. The next day the work had disappeared from the plan. That was before the registry existed.

Even with the registry, the team asked Carmian questions he had already answered. A registry can keep a ruling safe. It does not prompt a designer to ask which rulings apply. The team now searches Carmian’s rulings before starting a new design.

In ALPHA-29 the running log fell behind. The team has replaced the tools several times since the first version, and the registry is now at v1.1.

Has the team lost less work? It has agreed how to check. It will compare the number of memory errors per channel before and after 20 December. It has yet to count them.

### Roles and the error log

The team changed which AI lineages filled the roles several times, taking account of cost and quality. The responsibilities stayed the same.

The intervention log stood at HI-C1-595 early in the series and HI-C1-1048 near its end. Those rows record errors and interventions. They cannot tell us how serious each was or how many went unrecorded.

## 12. Cost and time evidence — time recorded

Carmian recorded time in Clockify on **every one of the 28 days**. Each entry counts towards the day it began.

| Days | Entries | Human time |
| - | -: | -: |
| 3 to 9 December | 28 | 105 h 04 min |
| 10 to 17 December | 43 | 91 h 16 min |
| 18 to 25 December | 31 | 94 h 06 min |
| 26 and 27 December | 13 | 28 h 34 min |
| 28 to 30 December | 14 | 37 h 55 min |
| **The series** | **129** | **356 h 55 min** |


That comes to an average of **12 hours and 45 minutes a day**, for one person.

Across all 90 landings, Carmian’s time averaged just under four hours per landing. Excluding the 31 updates to test timings leaves 59 landings, equivalent to about six hours each. ALPHA-PREP averaged about eight hours and twenty minutes per unit. The comparison is rough because the work varied so much in size.

The final entry ends at 19:47 on 30 December, about an hour and twenty minutes after the birth. These are Carmian’s hours alone. The totals exclude AI seat time and usage costs.

## 13. What this series did not do — out of scope

- Beta remained closed. Carmian was the only person to use Production.

- The team had yet to prove it could restore a backup.

- Board meetings, constitution import and the hourly stamp remained off.

- Nobody was charged. Subscriptions and billing are planned for v1.1.

## 14. Authority boundary and pending Human disposition — what the Human Governor still needs to decide

On 30 December 2026, Carmian wrote, "this is time for a Datacron!" \[Capture AMW.\]

- **Title and filename.** Carmian accepted both with the front-door pages on 30 December 2026.

- **Repository introduction.** The repository’s front page was updated alongside this Datacron, as the team did for the previous two.

- **Review.** Astra edited the first draft and Carmian reviewed the result. The section on IDOPT v1.0 came later. The Vision Chamber wrote it and Astra edited it. Grok then read the pages as a funder and Gemini as a Board chair. Both are AI tools playing a part. Carmian weighed their edits.

- **Drive.** The team still needs to put the unit records for ALPHA-4, ALPHA-13 and ALPHA-21 to ALPHA-44 in Carmian’s Drive folder.

- **Acceptance.** Carmian accepts the Datacron by authorising its commit. The work in section 9 remains open. Acceptance gives no authority to add new work.

Final authority remains with **Carmian Owen, Human Governor**.

## Glossary

| Term | Plain-English meaning |
| - | - |
| Datacron | A lasting account of what was built, the decisions behind it, the evidence and the work still open. |
| ALPHA-1 to ALPHA-44 | The 44 Alpha channels, shortened to A1 through A44 in the tables. AP-24 means ALPHA-PREP-24, the channel that opened the December programme. |
| Alpha and Beta | In Alpha the founder tries the first usable releases. In Beta invited organisations try INTEVIA. |
| Founding and birth | Founding is the sequence of steps that brings an organisation into being. Birth is the moment it begins to exist in INTEVIA. |
| Circle and Coordinator | A Circle is a group within an organisation. A Circle Coordinator holds its coordinating office. |
| Board, trustee and Chair | The Board governs the organisation. Its members are trustees. The Chair leads the Board. |
| Clarity | The step before a vote when members confirm that they understand the wording. |
| CARE | INTEVIA’s assistance, which can be switched off. |
| ILC | The INTEVIA Lineage-Chain records who did what, when and under which rule. |
| Test site and Production | The team tries releases on the test site. Production is the live site. |
| Main, commit and landing | `main` is the shared version of the code. A commit identifies one saved version. When a commit joins `main`, the team says it "landed on main". |
| Migration | A numbered change to the database structure. |
| Price refresh | An update to the measured running times of tests so the team can balance the checks across their different parts. |
| Full run | A run of every retained test on one exact commit. |
| Capture | A record of the Human Governor’s exact words on a decision. Letters identify each capture. |
| C1 and UC references | C1 numbers identify entries in the ledger of work still owed. UC numbers identify journeys on the use-case sheet. |
| IDOPT and HAT | IDOPT is INTEVIA’s development operating protocol. IDOPT v1.0 is the registry that carries it. HAT is the Human–AI Team. |
| Channel | One long working conversation with an AI. When its memory fills, the work passes to a new channel. |
| Registry | A set of files that name the team’s records and recurring jobs, each with a fingerprint a machine can check. |
| Seat | A role on the team with defined responsibilities. Different AI lineages can fill the same seat. |
| Human Governor and Vision Chamber | The Human Governor has final authority. The Vision Chamber coordinates the work and checks claims. |
| Lead Designer, Advisor and Reviewer | The Lead Designer designs and builds. The Advisor challenges the work and makes repairs. The Reviewer gives the final review. |
| SHA-256 | A way to produce a fingerprint of a file’s exact contents. |


## Appendix: Source records

[Back to the story](#the-evening-intevia-was-born)

Fingerprints are of the copies in staging.

| Unit record | SHA-256 |
| - | - |
| AP-24 (v1.0) | `713162ef8db3ca0a56f7fc46e2c78540b3818bec61320e96068ba7af48153c35` |
| A1 (v1.0) | `2379c2708b6a84dc4340e22fc984df8fde85aed92839c94b148c52488781a1d5` |
| A2 (v1.0) | `22b06c422884600b4800c24f8e804f283cf3aead2eb9a92e852bfb95fa5a4796` |
| A3 (v1.0) | `e7f07a4d7d59698db34a441d5362d938ebeacdce177ad6c63da81fd01918ef96` |
| A4 (v1.0) | `c7e4cc433784d3ff2b4c5c03e772635fc8c8241d7fd8cc8941ec9d9081642d88` |
| A5 (v1.0) | `910d686dcf3b5da73482c71c81f01cc529de77bb8f289cee75c32ba92cc27dad` |
| A6 (v1.0) | `35ce37fa59f77b2746ef3c1f9e431d615697fa470d6e88c49d0b2f0239d569b1` |
| A7 (v1.0) | `e7f37231b8f1a21e4af7ff12cf36dc87e9e8924f8dc67dc82786c7e4d9426ea3` |
| A8 (v1.0) | `3c5471826eebda3427eb37e665125a4429724a462e901887b1cd10826a890dd5` |
| A9 (v1.0) | `851285f36f5ac28058b975b562190baf9d01e6417abda9a5fee04834084258ab` |
| A10 (v1.0) | `ec45896a17811dfc81e25ac23448f759f1ce7b9df97a4753a7b5a9c186384cb0` |
| A11 (v1.0) | `af0399e574e6d25e7a683582e96050085f354be108524accd17dd4e881cf95d7` |
| A12 (v1.0) | `63b553d8f79cde51c1b96bdaafede1cabf56b41cda1210791a4b78a22b333e8f` |
| A13 (v1.0) | `22bf509648fced160a26f340b145f1e17c74bc3f83bafca7c581e1bef95c5640` |
| A14 (v1.0) | `24a6d9e462a17d26c30fae701ae6ce8f9da6d3f7f257b27d0feae0058bfd1142` |
| A15 (v1.0) | `a8609c0d80ef06ca69f14bfece653376d689c824d594ed02b5dc835b4505ce65` |
| A16 (v1.0) | `0191e32e875735d47ad84d6278938a93288b12060bfdd58c93196bcd81dd79ae` |
| A17 (v1.0) | `792c30f6ec4c0c2775a24d357910be0403cc5115746e40e695fd7ba969e4f4a1` |
| A18 (v1.0) | `46b79bfd88db5eaafa59d7b9079d0b39b7a0f9a5b5599d89487d505f1d6272ff` |
| A19 (v1.0) | `66480369603d88b7c109be19ff86d141e8bc225ec89e17f53f95f555d22afbe0` |
| A20 (v1.1) | `30416ae7309589f975fe276df187d9160c72d4b6741ab8697a421e318cf5f015` |
| A21 (v1.0) | `90e23b43b4c066ea5d611797a607eccb838cc93e6cbef4e9c3d929ab014dbe65` |
| A22 (v1.0) | `c816d66dad35cb0ff00d9247d92e583bee6c5a47173f4e24754d0c2538aaf67b` |
| A23 (v1.0) | `6b1c1c5c2b8853b6c16ae67e44646bee47b653482ea47cb9b5e12155d25c4b73` |
| A24 (v1.0) | `864d8d4bef5ea2d09fd3b19855723e4bd9bbb3b70dedd4231c1a04e842af3eaf` |
| A25 (v1.0) | `35e0098347fd586268faf2665b62bf6cdb0536c383920893a45d12068e23db8f` |
| A26 (v1.0) | `03a193e609f1a114181b2c6ef27cc0d6363e57522e48ebed93f83da7106366d6` |
| A27 (v1.0) | `215313ac491485eaa414c934ceb646509d693e828124ed5c467ae156e3117c29` |
| A28 (v1.0) | `2d2bf484a03af906b5d93120dafd475b7b02c179302bd5ada86ee3bc74f4ab05` |
| A29 (v1.0) | `f3e457e3f250cd04c7bb252c3f0584944e23b1170ab309f6fa3bae90a1e2d06a` |
| A30 (v1.0) | `87d6fb771d2265f973bc0e112c2e182a4ff5a22b278949a30c48efe2c83621cd` |
| A31 (v1.0) | `7d3e6291ecd8ec6f54f83b9505908bf74f246ffb34a9899add5ac4b3b5b1e008` |
| A32 (v1.0) | `8baf947480ffa16a4aec9163b7aa0db42c834eac6d254d456093be06f8f7f9f1` |
| A33 (v1.0) | `3b1d255fbe20d63d64051ea7d0d45bff731bf5731861607566ffdffab9c4b9ae` |
| A34 (v1.0) | `8c3e4bdd206c0d963026281ac462fb848078368953aac2f76b7ced2653ec1b80` |
| A35 (v1.0) | `554c01c46c6e80fa70aec5bda5408b426f25a17fbaf9f9551eb7bcdc67832b3e` |
| A36 (v1.0) | `0985f754cb54716e1cdb7b385ab0e4c7f4fcd8d9a8ecdef2eafd79d56737d5b8` |
| A37 (v1.0) | `4975e072a0025fb1dc311202a3733292093030c3feebc2995628c474a0d99cc5` |
| A38 (v1.0) | `52b34b6c5a71c87210527ec526d5c10e969f233390297620e3e3957248c21d08` |
| A39 (v1.0) | `3d3d458efe48f0ac2ef7f688ef234ac485dff46fa8bfd47f5d051589c6037817` |
| A40 (v1.0) | `3ec3174253c6f9f37a201c647385bacdabfa1b5abc36d8e1c40bff5b4ef72894` |
| A41 (v1.0) | `19f98c53db527f0f7ab74e6cc97fde8fbc3556b50416f87d71c347f1edea110b` |
| A42 (v1.0) | `20861db34cd73382005ed532614f67862b8325813203b52becbe8b47cc09971f` |
| A43 (v1.0) | `96e6fc0f1d5bb3a312ecd285feba890b5e93458bef2ccbcae5fcfe71a6e23cf2` |
| A44 (v1.0) | `cbf63e57d85eb56aada46d417d29bfcece6c3e2b09ac958fbc9e9a0ce7bd95e6` |


The fact files behind this record, in `C1_VC\DATACRON\ALPHA\returns\`:

| File | SHA-256 |
| - | - |
| `FACTS_AP24_TO_A10_v1_0.md` | `16977592fa346850f1135aa4817028b7d80380cb7211f86ce22f8170d47cf24e` |
| `FACTS_A11_TO_A21_v1_0.md` | `4240438c917a9cec8d7013239c342aaa9991d617dedf1e97c32bc6a8e6211858` |
| `FACTS_A22_TO_A29_v1_0.md` | `d35bcbf27250726171b50dded87554d2d12d7d3918751f585043857d008165c2` |
| `FACTS_A30_TO_A37_v1_0.md` | `13ed4f720725016787d786762c47cc160371d9fd80fdec2d4f1dfe920cf1a2c0` |
| `FACTS_A38_TO_A44_v1_0.md` | `c49aec61e758980b3353ec0ef2b34f1556b998a08d24dc690c8ac22f78ee0616` |
| `NUMBERS_OF_THE_SERIES_v1_0.md` | `99231f5b241e3f406d4bbc3ea0c075de471632429feb6ad31b5d890a8c218854` |
| `LANDING_RECORDS_READ_v1_0.json` | `358d299087ed2efd52e46a1014615b9a666b18fbb9974fea32f0421dc046c520` |
| `VC_LINE_CENSUS_A44_S6_v1_0.py` | `c19e5e8994fb5567a785482fa61eedeac617f211205a58f58a8e473629098ff3` |

The sources for the journey to IDOPT v1.0:

| Source | SHA-256 |
| - | - |
| Capture FV, 16 December | `09b07dfda6702e0c3c387c9336f3503dd226cbc99e2fc092d9fcff2c3dc72ddc` |
| Capture FY, 16 December | `406f2d3e160d46cadfb3572828cf92a992761ac3f44430b53ae92a3f95382218` |
| Capture GG, 16 December | `47132d06d8edb50ef5314d75b6400ef87043bf8c20aabd1f1fd411a7e2da3014` |
| Capture GU, 16 December | `1636dd83e7ca146570ceed212499980a5f9c5d2b743fef8b921c5917e190c90b` |
| The third round of rework, 16 December | `cfe8dff1c241c63c8a278988f03506db0a9ab3a4fec77ea99f1fc02607bad5b5` |
| The word to put it in place, 17 December | `430bf3dae2dbf1e64a6303f11ef5c24dbeb6ccf460e20029936013703a332589` |
| The commission to redesign it, 20 December | `bbde95eeb61f476897047dca62dc9b20f0753d482f8fd5fd203004a0c15d2ee5` |
| The release of the first part of version 1.1, 17 December | `e2a69de54f34f6a69fc7b825381cb1482d18093a7f76f2417203415fa5b722d9` |
| The handover to the Vision Chamber, 20 December | `845b2bb58ae1694f110b52a675b1e60258d9e8c6a966175157106cb86459f4ab` |

The Clockify report, 2 to 30 December: `8d001a468cb436b7ca0ab2294078ac861248a706519fc1d07b129bd41939c7a4`.

Final authority remains with **Carmian Owen, Human Governor**.
