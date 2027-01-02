# If INTEVIA is shut because it is a copy

Every page says that INTEVIA is being updated, and it does not end. The log says "this database is a copy, or is not where INTEVIA made it".

**Why.** Almost always, the database came from a backup. Anybody whose data was removed after that backup is in it again, with
their name and their sign-in. So the site stays shut. Leaving it shut harms nobody's data.

**Do not try to open it. Call a builder.** No command opens an ordinary copy.

**One copy alone may open:** the full backup that a failed release took, restored once, by four proofs and the Human Governor's
own approval. That is step B8a of `ops/fly/IF_A_RELEASE_FAILS.md` (capture AQX), and nothing on this page. Every other copy
stays shut, as before. A copy of a database that was opened in that way is a copy again.

**Keep safe while you wait:**

1. The newest list of removals: the newest file in `copies/removals/` in the off-site store.
2. Every email "A removal was carried out". Each holds the exact line of one removal. One may be newer than the newest list.
3. The old database, if it still answers. Delete nothing.

**Never do these. INTEVIA cannot see them, and would open:**

- Put rows from a backup into the open database.
- Turn the disk of the open cluster, or of the test site, back to an earlier day in its own place.
- Put a backup from before release 3 into the first cluster and then release onto it.
- Go back to a version from before release 3 on a restored database, once anybody's data has been removed.
- Run a copy on another computer for people to use, or put a copy of the real site on the test site.

## For the builder: is it a copy, or the true site that was moved?

The company that runs the database may move the true one to a new cluster. INTEVIA cannot tell that from a backup, and shuts.
The log line shows the numbers that INTEVIA compares, each as it was and as it is now, and the place. They say **that**
something changed. They do not say which of the two it was. Ask three things:

1. **The company:** did they move this database, on what day, and from which cluster to which? Have it in writing.
2. **The last removal:** the last row of `core_removalcount` must have the same number and the same mark as the newest line you
   hold, in the emails and in the newest list. An older row means a copy, and somebody who was removed is back in it.
3. **The last thing that happened:** the newest act on the record must be from the minutes before the site shut or the move
   began. An older one means a copy, even where no removal is missing.

If all three agree, it is the true site. If one does not, or cannot be answered, treat it as a copy.

**What opens the true one:** a release, and nothing else. It has a new migration that writes the two numbers again, as the last
part of migration 0279 did (`ORIGINAL`). Where the cluster is a new one it also has the new cluster's name in `FIRST_HOME`,
in `intevia/fly_database.py`. The Human Governor decides on it, with the three answers in front of him.
Nobody writes the numbers by hand in the database. Never make that release for a copy.
A database that was left for a restored one (B8a) says so in `core_siteopening`, and never opens again, wherever it is joined.

**A major update of PostgreSQL, such as from 17 to 18, is another thing.** The site then fails an older check: the log says
"PostgreSQL version, login limits or ownership check failed" and does not say "copy". A builder changes the version that
`intevia/fly_health.py` asks for, in a release. If the update also made a new cluster, both things are true, and the copy comes first in the log.
