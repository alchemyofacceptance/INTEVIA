# INTEVIA: public stamps of the record

INTEVIA keeps a linked record of what each organisation decides. Every hour, a list of where every record stands is written here and sent to independent timestamp services, which sign it with the time. Keep an independent copy and write down the comparisons below. A clone alone cannot establish that the history was never replaced.

**A service with a name like `sk-demo` is for practice.** A demo can answer successfully without proving the time. Check any other receipt separately.

## What this shows

- **A list for each hour**, in `stamps/year/month/day/hour/manifest.txt`. Each line is one chain of records: a code, how many entries it has, and the fingerprint of its newest entry. No names, no words, no organisation can be read from it.
- **Receipts for services that answered**, one file for each accepted reply (`.tsr`). A valid receipt from a named service shows that the list existed by the signed time. Only the fingerprint goes to the service. A list may have no receipt.
- **Each list names the one before it**, by hour and fingerprint, so a list cannot be removed or swapped without the next one showing it.
- **`status.txt`**, one line: which services answered, and what INTEVIA's own run found. Every hour it compares the newest link of each record with the last list, and says `previous=held`. It names the hour of the last whole reading (`last-whole=`) and, where there ever was a mismatch, how many hours had one and the last of them (`last-mismatch=`). Where one service was asked for three lists in a row and gave nothing good, it says `silent=`, with the service and the hour of the first of them. An hour with no list, or in which that service was not asked, neither counts nor ends the row.
- **`whole.txt`**, one line, about once a day. After the list and its receipts are published, INTEVIA reads every entry of every record and makes each link again. The hour's status says `whole=begun`, and the result comes beside it: `whole=match`, `whole=mismatch` with the codes of the chains, or `whole=failed`. If `begun` has no `whole.txt` yet, the reading may still be running, may have stopped or its result may not have reached the repository. Its list and receipts stand all the same.
- **`services.txt`**: the timestamp services that INTEVIA names, each with the hour from which it counts and the SHA-256 of its certificate file. The check counts no other. A line has one form, and anything else in the file is a fault. A line is only ever added.
- **`late/`**: lists that another run overtook. Two runs were at work at once, and the other published first. It does not count towards the hourly sequence. It may have no receipt. Its `why.txt` says which list came before it.
- **`LAPSES.md`**: every hour that was missed or incomplete, and why, written by hand.

## How to check it, with no help from INTEVIA

**First compare the services.** For each line of `services.txt`, open the page it names, and look for the same SHA-256. Nobody can do this step for you: whoever holds this repository could name a service of their own.

Then **clone this repository**. A ZIP (Code, Download ZIP) can be checked too, but it comes without the history, and the check then never says that everything is proved. You need `git` and `openssl`. Both come with Git for Windows: run the check in Git Bash. Where a tool is missing, the check names it.

```
bash verify.sh
```

It prints one line for each hour, and at the end it says how many hours have a receipt that holds, how many have none, and which. It fails a receipt that was signed more than an hour after its list says it was made, or more than five minutes before. It counts only the services in `services.txt`, each from its own hour and by its own certificate. It ends in one of four ways:

- **Every hour is proved** (exit 0). Each list follows the one before it, and each has a receipt that holds from a named service. The newest list is not late, the last reading of the whole record is not overdue, and the check read your copy's whole history. It is proof once you have made the three comparisons that the last lines name.
- **Nothing wrong was found, but not everything is proved** (exit 3). Some hours have no list, or no receipt that counts, or one hour is late, or a receipt's day cannot be shown to lie within the life of its certificate, or the reading of the whole record is overdue, or the newest hour lacks the receipt of one service, or your copy's history begins with lists already in it. **Or your copy's history was not read:** it is a ZIP or a shallow clone, or git is missing or refused. A first whole reading still in progress also ends with 3. Wait for its result and check again. The last lines say which.
- **Something is wrong, or the stamp has stopped, or no list of the last three hours has a receipt that counts** (exit 1). Each fault is named again at the end.
- **Nothing was checked** (exit 2). Your computer lacks a tool that the check needs, or the line ends of `verify.sh` were changed when it was copied. It says which, and it says nothing of the record.

**When is it late?** A list is due each hour. Two hours after the newest one's hour began, one whole hour has gone by and left no list. That hour is late: a run can be slow, and one can be missed. It is said, and it is no alarm. After three hours, two whole hours went by with no list. Then the stamp has stopped, later lists were taken out, or your copy is old: take a new one first. When enabled, the watch reports absent statuses to Support. It does not read the receipts themselves. The whole record is read once in 24 hours, and again in the next hour where that fails. A reading more than 48 hours older than the newest list is overdue. A completed mismatch is an immediate fault.

**When is a missing receipt an alarm?** With no reported success backed by a reply in this hour or the preceding two, a recent list can give exit 1. A verified demo reply can show that a service answered, as can a verified reply whose certificate dates cannot be confirmed. Neither proves the time. The watch relies on reports alone. If another service signed the newest list and the only problem is one missing reply, the check ends with 3. Read the final result even when one service signed. A missing status line is a fault and the check ends with 1.

**When is one service silent?** Count the lists for which it was asked. Three in succession without a reply that counts mark a silence. Ignore hours without lists and lists that did not ask it. The watch, when running, reads this hour and the two before it. If it sees a silence and at least one reported success, the request names the service and the first hour in the count. A closed request can return after 24 hours if that same silence is still reported and no later success for that service is seen. When readable statuses report no success and there is no read error, the watch can send one request about all services instead.

**One outage may produce several requests.** A missing or unreadable status can restart the count. Three more unsuccessful attempts can give the same service a new starting hour. The old request may stay open or, if closed, stop coming back. The watch cannot tell from the later statuses alone whether the service answered in the gap. Compare the hours and any surviving receipts before joining the requests. Repeated gaps can prevent a run of three from being reported at all.

**What to do.** Send the last lines to INTEVIA Support, support@openintevia.org, and look in `LAPSES.md` for the hour. Where something is wrong, keep your copy: it shows what stood here that day.

**An hour without a receipt that counts proves nothing about its own time.** If the intervening lists all follow, the next verified receipt shows that the earlier list existed by then. It could have been written that same day, whatever hour it claims. If many old hours have no receipt, the history before the first signed one is INTEVIA's word and nothing more.

**Why a clone, and not a ZIP.** A clone holds the history, and the check then also names every published file that was deleted or changed afterwards. It also names a file that was added to an hour long published. A ZIP has no history. Without a more serious fault the check reports this and ends with 3. If git refuses because the folder belongs to another user of your computer, make a new clone in a folder of your own.

**What no copy can show: that its history was made hour by hour.** Whoever may write here can make a whole history at once, in as many commits as they like, with any dates. The receipts alone show time, because nobody here can sign for a service. And a history that was replaced whole looks as sound as the first one. So the last lines give two lists with their SHA-256: the first, and the newest. Write them down, with the date, where INTEVIA cannot change them: in your Board's minutes, or in a letter to another trustee. On a later day the first must be the same, and the list that was the newest then must still be here with the same number.

**The two lists do not show everything.** A new history could hold the same lists and the same receipts, and a status without the word "mismatch" that the real one had. So the last lines give a third number, the newest commit. Write it down with the other two. On a later day, make a new clone, and look for that commit in it:

```
git --no-replace-objects rev-list --first-parent HEAD | grep -c COMMIT
```

Put the number that was written down in the place of `COMMIT`. On Windows the line needs Git Bash, as the check does. **It should print 1.**

**At 0, stop and keep both copies.** Check all 40 lower-case characters of the written commit. Check that this is a full clone of the same repository and branch and that Git reported no error. A changed default branch alone can give zero. It means only that the comparison did not find the commit on the first-parent history it read. Ask Support and the other trustees to compare their copies.

Or check one hour yourself, with nothing of ours:

```
cd stamps/2027/01/12/14
openssl ts -verify -data manifest.txt -in sk.tsr -CAfile ../../../../../certs/sk.pem
openssl ts -reply -in sk.tsr -text
openssl dgst -sha256 ../13/manifest.txt
```

The first should say `Verification: OK`. If the certificate has run out since, add `-attime` and the signed time in seconds. The second shows the signed time: allow at most five minutes before the boundary or an hour after it, comparing whole seconds. A list signed long after its own hour proves nothing about that hour. The third should equal the fingerprint on the `previous` line of `manifest.txt`. Use the hour named there, which may be earlier than 13. Skip the third step for the opening list.

**If you are a trustee,** ask for your organisation’s private record, its chain codes and the expected number of chains. Keep this file on your computer. Use a public list you have already checked. Run the following in the receipts folder with Python 3.9 or newer, substituting the paths to your two files.

```
python check_record.py record.txt stamps/2027/01/12/14/manifest.txt
```

Start with the last list made before the export. You can give more than one list. The program checks the links, the references to exported texts and each available stamped position. An older matching position does not cover later entries. A later list may have more entries simply because the chain grew.

- Exit 0 means that each supplied chain matched through its final entry in at least one supplied list. Read the notes on missing words and Policy texts.
- Exit 3 means that the comparison was incomplete. A new chain or a new entry can cause this. Compare again after a fresh stamp and a fresh export.
- Exit 1 means that the files disagree or a check failed. Check the organisation, dates and files before concluding that a record changed.

The file cannot tell you that a whole chain of yours was omitted. Check your codes and count independently. The program does not verify the receipts or the history of the supplied lists. Send no private record to Support.

## What it does not show

- **Nothing before the first list.** The record is covered from the first stamp onward.
- **Not words that were removed.** A person can ask for their words to be removed. The checker can confirm that a reported removal names a fingerprint in the corresponding act. It cannot establish why the words are absent.
- **Not the words.** A list holds fingerprints. Comparing them with a real record needs that record, which only its organisation can ask for.
- **Not the words of a law.** The export includes versions adopted directly and by vote. The checker compares the Policy text with the fingerprint in that file. That comparison alone cannot establish the adopted wording. Compare it with your independent copy.
- **Not every kind of word is in your record's file.** Those of Guiding Intentions and of the organisation's settings are left out, and so are five kinds of chain, among them the one that says on whose authority something rests. The check counts the entries whose words are not there.
- **Not that a decision was right, or was ever entered.** Only that what was entered has not been changed since.
- **Not, each hour, that every older entry is unchanged.** An hour without `whole=match` in its `whole.txt` compared the newest links alone. An older entry changed without its link is found by the next whole reading. That is within a day when the reading runs and finishes. Where it fails, is cut off or is missed, it takes as much longer: `last-whole=` in the newest `status.txt` says how old the last one is.
- **Not the hour in between.** A change made and undone between two lists leaves no trace here.
- **Not that INTEVIA's own check was honest.** `status.txt` is INTEVIA's word. The receipts and the lists are not: check them yourself.
- **Not that a certificate is really the service's own.** Compare its SHA-256 with the service's page before you rely on it. A clone shows a certificate or a service that was changed, or named after its day.
- **Not more than the certificate allows.** A receipt is judged by the day it was signed. When a service's certificate runs out later, its receipts stay good. If the day it bears is outside the certificate's life, it is not counted, and that alone is no sign of a change. If your OpenSSL cannot check the signed time, the receipt cannot prove the hour here. Check again with OpenSSL 3. What openssl cannot know is whether a service's key was stolen after its certificate ran out.

## The format of a list

Plain text, one space between words, a line feed at the end of each line. `intevia-stamp 1`; `period` (the hour, UTC); `boundary` (the instant the record was read); `previous` (the hour and SHA-256 of the list before, or `opening`); `schema` (a fingerprint of the record's table layout); `chains` (how many); then one `chain` line each, sorted by code: code, number of entries, newest fingerprint (`none` when empty). The list's own SHA-256 is what the services sign. The program that writes it is `ops/stamp/stamp.py` in INTEVIA's code repository.
