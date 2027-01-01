# If a release fails

For Carmian Owen, Human Governor. Check the site and the evidence before choosing a return.

**NOT TRIED** marks a step that nobody has done yet on Fly.

## Three rules

1. **Do not press Cancel once the site is closing.** GitHub then gives the run five minutes, and it may end before its record is kept. Without the record there is no way back.
2. **Never press Re-run** on a release or a way back. The script refuses it.
3. **Delete nothing on Fly,** unless a step below says so. The old database is evidence, and it is your second chance.

## 1. Read the page

1. On GitHub, open **Actions** and the failed or cancelled run. Check both addresses immediately if the site may have opened. Read **Write the evidence** when available. If it never appears, use step 2 and stop. **NOT TRIED**
2. Read **The one next step**. Use the release run ID from `/actions/runs/<R>` in the URL, never the displayed workflow number. For a failed way back, use the original release ID and the same route. Wait for the release run to finish. Never start a second opening after a possible live deployment.

**The release failed and the older version is open at both addresses.** People can use it. Check both addresses and sign in to read a page you know. Do not open again or restore a backup. Send the failed step and the evidence to the Vision Chamber for repair. If a stopped Machine was held, keep it for inspection. The failed release stays red. **NOT TRIED** on Fly.

**The site is closed.** Keep it closed. The last lines say which proof was missing or which check failed. Send the page for repair. Do not force a return from the migration list alone. If either address is uncertain or a live opening was requested without confirmation, use step 2 immediately.

On both sites, an automatic return requires the exact previous image, identical migration names in recorded order, matching public structure and rights, and proof that no pending migration could commit in parts. A release Machine must be gone or proved stopped, its login gone and no migration session or prepared transaction left. An interruption or a possible live opening rules out another opening. A first beginning has no older version.

Look in `release.json` for `history_result`, `structure_result`, `atomic_plan`, `return_reason` and `older_open`. Only an explicit verified opening counts. The checks do not compare ordinary rows. Missing content types or permissions that Django fills in after migration do not by themselves prevent a return.

The manual routes below remain for runs whose evidence expressly calls for them. They are not a substitute for a refused automatic return.

| The page says | Go to |
|---|---|
| No closure request is recorded | Check both addresses, then send the page to the Vision Chamber |
| Open both addresses now | Step 2 first, even if A or B appears later |
| There is no site yet, or this was the first release | There is no older version. Part C |
| Check the release app before part A | Inspect only. Use A only if the release app is empty |
| Part A | Part A |
| Check the release Machine first | Part C, step 3. Then part B |
| Part B | Part B |
| The script will refuse the way back | Leave the site closed. Part C. Send the page to the Vision Chamber |
| Early copy only, or no usable record | Step 2, then send the page to the Vision Chamber |
| Anything else | Do what it says, and nothing more |

## 2. Look at both addresses

Use the two addresses for the affected site. Record the time and what each shows.

- Production uses `https://alpha.openintevia.app/` and `https://intevia-alpha-production.fly.dev/`.
- Test uses `https://alpha.openintevia.dev/` and `https://intevia-alpha-test.fly.dev/`.
- If either is unreachable or uncertain, stop and tell the Vision Chamber.
- If a live deployment was requested, even if both are now closed, stop and check for later writes with the Vision Chamber.

- **One lets people in:** tell the Vision Chamber at once. Do not go on.
- **Both show the closed page:** do what the page says after the words "If both show the closed page". If it does not have those words, send it to the Vision Chamber, and do not go back.

For parts A and B, open PowerShell 7 and sign in with `gh` and `fly` first. Put your own values in place of the angle brackets.

## A. The older version, on the same database

Only where the page sends you here. After migration input on a failed Production release, use B even if the command succeeded. A Production plan check alone is different. After migration input on Test, require a proved successful end. The script checks history before opening.
For Test replace `stage=production` with `stage=test` in **both** commands before dispatch.
Done on the test site on 22 December 2026, from a site that was open. From a site that a failed release left closed, and on Production: **NOT TRIED**.

1. **Hold.** `gh workflow run way-back.yml --repo alchemyofacceptance/INTEVIA --ref fly-trial -f stage=production -f action=hold-code -f release_run='<R>'`
   Approve it on GitHub when it asks. It must end green. Copy the hold run ID from its URL, `<H>`.
2. **Open, within one hour of the hold.** Start no other way back between the two, and let nobody push to `fly-trial`: the script wants the same commit for both. If it expires before dispatch, hold again. Once opening has been requested, inspect the outcome first.
   `gh workflow run way-back.yml --repo alchemyofacceptance/INTEVIA --ref fly-trial -f stage=production -f action=open-code -f release_run='<R>' -f hold_run='<H>'`
   Approve it. It must end green, with the words `WAY BACK opened`.
3. Sign in to the site and read a page that you know. Then go to part C.

If either run fails, check both addresses and read its evidence. Do not retry an uncertain opening.

## B. The older version, on its restored backup

This is your rule for a release that failed after its change to the database began. What people did after the backup was made is not in it. Stop if anyone may have written since then. Never use an early copy.
**The whole of part B: NOT TRIED.** It has run only against made-up answers.
Before the deliberate stop, confirm that the version already serving Production includes the B8 inspection change and both opening migrations. The restored version needs them to pass its checks while closed. They come with an ordinary release first, and the stop belongs to a later one. A release that is asked to stop refuses before it closes the site where the two migrations are missing.

**A release that was stopped on purpose** says so on its page: "stopped on purpose, after its changes were made final". It was asked to, by two keys: the choice on its form, and the variable `PROVE_WAY_BACK_COMMIT`, which names that one commit. Its only road is this part. Part A and part C refuse its record. When the way back is done, delete the variable (`gh variable delete PROVE_WAY_BACK_COMMIT --repo alchemyofacceptance/INTEVIA`): while it is set, other Production commits are refused. That refusal tells you nothing about whether the site is open.

**B1. Copy three things from the page and the record.** Use the release ID `<R>`, full backup ID `<B>` and source cluster ID `<S>`.

```powershell
$dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
gh run download '<R>' --repo alchemyofacceptance/INTEVIA --name 'fly-production-<R>' --dir $dir
if ($LASTEXITCODE -ne 0) { throw 'Release download failed.' }
$rec = Get-Content (Join-Path $dir 'release.json') -Raw | ConvertFrom-Json
if ($rec.run -ne '<R>' -or $rec.stage -ne 'production' -or $rec.live_requested) { throw 'Stop and check this release.' }
"Started     $(([DateTimeOffset]$rec.backup.started_at).UtcDateTime.ToString('u'))"
"Backup B    $($rec.backup.id)   $($rec.backup.type)   $(([DateTimeOffset]$rec.backup.finished_at).UtcDateTime.ToString('u'))   $($rec.backup.size_bytes) bytes"
"Database S  $($rec.backup.cluster)"
"Cleanup     $($rec.cleanup_verified)"
```

Stop if the backup differs from the page, or if the backup or the database is empty. The cleanup may be empty only where the page sent you to part C, step 3, first.

**B2. See that the backup is still there.** `fly mpg backup list '<S>' --all`
Find that exact completed full backup. Compare start with start and finish with finish in UTC where shown. Never take another. Stop on doubt or if it is unavailable. The date on the page is a reminder only.

**Before restoring**, check the Production environment variable `WAY_BACK_ROW` with `gh variable get WAY_BACK_ROW --repo alchemyofacceptance/INTEVIA --env fly-production` in private. Require the approved table, key column, number, field and numeric value for a known row. Stop if missing or uncertain. Do not copy it to the page.

**B3. Restore it, once.** `fly mpg restore '<S>' --backup-id '<B>'`
Fly makes a new database beside the old one, and bills it. It leaves the old one as it is. **Record the new cluster ID `<N>` and its connection to this restore.** If uncertain, do not restore again. Look with `fly mpg list` and stop until the exact copy is identified.

**B4. Wait until it is ready.** `fly mpg status '<N>'`
Verify readiness and London (lhr). Confirm PostgreSQL 17 in Fly before approval. The script checks the server version before opening.

**B5. Check the IDs.** Confirm `<N>` differs from `<S>` and came from `<B>`. The script checks history and a row. Those alone do not prove which backup made the copy.

**B6. Approve the new database.** This is your approval, and nobody else gives it.
`gh variable set MPG_CLUSTER_ID --repo alchemyofacceptance/INTEVIA --env fly-production --body '<N>'`

**B7. Hold.** `gh workflow run way-back.yml --repo alchemyofacceptance/INTEVIA --ref fly-trial -f stage=production -f action=hold-data -f release_run='<R>'`
Approve it. It must end green and name `production:<N>` and `<B>`. Copy the hold run ID from its URL, `<H>`.
*The script then checks:* the record is this run's. The cleanup was proved, or the release Machine is gone now. The backup is the full one that this release took. No release Machine and no migration login is there. The site is closed.

**B8. Open within one hour of the hold.** The second job must reach the writing step within 50 minutes of the hold. It checks the full hour again before asking the website to go live. Start no other way back between the two, and let nobody push to `fly-trial`. If it expires before dispatch, hold again (B7). Once opening has been requested, inspect the outcome first.
First read the last line of the newest list in `copies/removals/` in the off-site store, which only you can open. Give its number and its mark as `<L>`, with one space between them; where the list has no line, give `0 -`.
`gh workflow run way-back.yml --repo alchemyofacceptance/INTEVIA --ref fly-trial -f stage=production -f action=open-data -f release_run='<R>' -f hold_run='<H>' -f last_removal='<L>'`
Approve it. This is the first of two approvals in this run.
*The first job then checks,* with the site still closed: the older version runs on `<N>`. Its list of migrations is the one from before the release, by number and by fingerprint. The known row is there exactly once. **It opens nothing.** It asks the three answers of B8a and writes them on the run's page. If a check fails earlier, there may be no answers. Stop.

**B8a. The opening, by four proofs (capture AQX).** A restored database opens INTEVIA only when all four hold:
1. You checked at B3–B5 that Fly made this exact `<N>` from `<B>`. Check that link again before approval. The job checks the release’s full backup record, closure and migration history. It cannot tell which backup Fly used from the restored data alone.
2. The record on `<N>` reads exactly as the release read it before it began (`judge_before`).
3. The last row of `core_removalcount` on `<N>` is the one that the release wrote down when it closed the site (`removal_at_closing`), and the last line `<L>` that you gave. If a removal is missing, somebody who was removed is back: it stays shut, and nothing here mends that.
4. You approve it yourself, with those three answers before you.

*If one answer is not "yes",* the run ends red there, with its reason on the page and the site shut. Nothing opens it. Send the page to the Vision Chamber.
*If all three are "yes",* the second job of the same run, "Open the restored database", waits for you. **Read the three answers on the run's page, and approve only then.** That is the fourth proof. The script refuses where GitHub shows no second approval of yours.
*What the second job then does, in this order:* it asks the three answers again and stops if one has changed. It makes one login, `opening_` and this run's number, on `<S>` and on `<N>`. It tries that login on both with a row that the database is sure to refuse (on a retry it accepts a matching departure on `<S>` instead), and tries the opening itself on `<N>` in a transaction that it takes back. Only then does it write one row on `<S>` that says it was left for `<N>`; `<S>` is shut from then on, and nothing on it is deleted. If the reply is missing, the departure may already be final. Without confirmation it stops and `<N>` stays shut (capture ARB2). Then it writes the opening on `<N>`: which release, which backup, from where, to where, what was compared, whose approval and when. It asks for both logins to be removed and must see each absent twice. Only then does it ask the site to open, and look again.
*Who may write the two rows:* only that login. The database refuses every other writer: the website's login, a release's login, and the owner of the tables (migration 0531).
**If the second job fails or is cancelled, never repeat B3 or use Re-run.** Read its log and the evidence page.

1. Inspect both addresses immediately. If live was requested, might have started, or the record is missing or uncertain, **never start this opening again**. People may have written. Send the evidence to the Vision Chamber.
2. Even if there is no URGENT message, check `fly mpg users list <S>` and `fly mpg users list <N>` for `opening_<run>` using the failed B8 run number. A job can end before cleanup finishes. If present, use `fly mpg users delete <S> -u opening_<run> --yes` on the affected cluster, substituting `<N>` for the copy. Confirm absence twice on each. If uncertain, stop and seek help from the Vision Chamber.
3. Only with both addresses closed, no live request, cleanup confirmed and the cause resolved may you make a fresh B7 hold and B8 run on the same copy and release. A lost reply can mean a row was written. The job checks for the matching rows and keeps the first approvals. If the opening is unconfirmed or the evidence differs, send the page to the Vision Chamber before proceeding.

*After success the job says whether `PROVE_WAY_BACK_COMMIT` is still set.* The message reflects the setting supplied to this run. While set, it blocks other Production commits and requires the stop choice on the named commit. Delete it now: `gh variable delete PROVE_WAY_BACK_COMMIT --repo alchemyofacceptance/INTEVIA`.

**Before an evening on which B8a is to be used, try the login once,** with the site open. It keeps no opening row. It makes the login on the cluster that `MPG_CLUSTER_ID` names, sends one row that the database refuses, and drops the login.
`gh workflow run way-back.yml --repo alchemyofacceptance/INTEVIA --ref fly-trial -f stage=production -f action=try-login -f release_run='1'`
Approve it. *Green* means that a login with Fly's role for an opening can add a row to the table of openings. *Red or cancelled* means stop. Verify removal on the approved cluster as above even if no warning appeared. **NOT TRIED on Fly:** nobody has yet seen Fly make a login with that role, a restore by Fly, or GitHub hold the second job.

**B9. Only after B8a has opened the site**, sign in and read a page that you know.

**If B7 or B8 fails or is cancelled,** read its page, "Write the evidence". Follow the checks in B8a before any new hold on the same copy. Never repeat B3. If it says that the site may be open, look at both addresses, and never start that opening again. If the reason is the website's password on `<N>`, stop and send the page to the Vision Chamber. Nobody has seen whether a restored database keeps it.

**B10. Before the next release,** confirm with the Vision Chamber that the approved cluster ID has changed from `<S>` to `<N>` in `fly.production.toml`, and wherever the off-site backup names it. Do not release until the configuration and the first off-site backup of the new cluster are verified.

## C. The evidence, and the cause

When directed here before A or B, use step 3 first. Do not assume cleanup or closure from an early copy. If a login was attempted and is not confirmed absent, contact the Vision Chamber immediately for authorised cleanup.

1. Keep the available artifacts in staging. For a release look for `evidence-<R>` and `fly-production-<R>` or `fly-test-<R>`. For a failed way back use its own run ID with `evidence-` and `way-back-failed-`. A separate early copy is for diagnosis only.
2. Send the page to the Vision Chamber. Keep raw log lines on Fly, including lines with familiar headings.
3. **If the Machine may remain**, inspect it. **NOT TRIED**. Use the Machine ID from the record and the stage's release app, `intevia-alpha-release-production` or `intevia-alpha-release-test`, for `<App>`.

   `fly machine list --app '<App>'`

   `fly machine status '<Machine>' --app '<App>'`

   `fly logs --app '<App>' --machine '<Machine>' --no-tail`

   Record only the exit code, memory flag and time. If no Machine is listed, check again. After two empty lists, skip removal. If an ID is unavailable and a Machine is listed, stop and tell the Vision Chamber. If present, require the exact ID, app, name `migration-<R>`, stopped state and confirmed login removal. Stop on any uncertainty or other Machine. Only on explicit direction from the full Production page to do C3 before B, remove that stopped Machine without force. If the command fails, stop.

   `fly machine destroy '<Machine>' --app '<App>'`

   Verify the app is empty before B. Otherwise leave the Machine alone and tell the Vision Chamber.
4. Keep the old database until the return and its backups are verified and the Human Governor decides.
5. **To read the record again**, where the page says that it could not be read. It changes nothing, and it is no new release. **NOT TRIED** on Fly. Keep the site closed. In PowerShell 7, with the website's app for `<App>`:

   `"import sys; sys.path.insert(0, '/app'); from intevia import record_picture; record_picture.judge()" | fly ssh console --app '<App>' --pty=false -C '/usr/local/bin/python -'`

   It prints one line. Its form, fingerprint, chains, entries and words must be those of `judge_before` in `release.json`, or of `record_before` where that one is missing, and its faults must be 0. Send the line to the Vision Chamber either way. A line that agrees does not open the site by itself.

An observed exit is diagnostic only. It does not prove an on-time success.

| Exit code | What it means |
|---|---|
| 0 | The process reported success |
| 41 | The check before the migration failed |
| 42 | The check before the migration ran over its time |
| 43 | The migration command failed |
| 44 | The migration ran over its time |
| 45 | A child process on the release Machine ended on a signal |
| 46 | An operating system error interrupted the command or its launch |
| 47 | The release was approved as one without a migration. Its plan could not be read, or it holds one |
| 48 | Reading the migration plan ran over its time |
| 49 | The database has a migration history table. Nothing was changed in the database |
| 50 | The database contains a table, view, sequence or other relation. Nothing was changed in the database |
| 51 | The database contains a function or procedure. Nothing was changed in the database |
| 52 | The database contains a type. Nothing was changed in the database |
| 53 | The database contains an extra schema. Nothing was changed in the database |
| 54 | The database contains an unexpected extension or object. Nothing was changed in the database |
| 55 | No recorded migration was found. This release needs an existing database. Nothing was changed in the database |
| 56 | The database contents could not be verified. Nothing was changed in the database |
| 57 | The record did not read whole before the release. Nothing was changed |
| 58 | The record could not be read before the release. Nothing was changed |
| 59 | The record differs after the migrations. All of them were undone |
| 60 | The record could not be read after the migrations. All of them were undone |
| 61 | A migration of this release cannot be undone with the others. Nothing was changed |
| 1 | The exit alone does not show how far it got |
| Any other | Not one of ours. Send it to the Vision Chamber |

The mend goes forward: a new version, through the test site, like any other release.
Production promotion still requires the successful test push and exact tested image receipt.
Only Production requires the full 15-minute warning proved at both of its addresses before closure.
A warning rehearsal on Test is optional, manually started by the Human Governor; if started, it still checks the full warning. Its result is not a promotion prerequisite.
