# A restored database may open INTEVIA by four proofs (capture AQX, direction 800). This module gives the three answers
# that are shown to the Human Governor, and writes the opening once he has approved. It decides nothing about Fly.
from django.db import Error

from intevia import record_picture

JUDGED = ("form", "fingerprint", "chains", "entries", "words")
YES = "yes"


def last_removal(cursor):
    cursor.execute("SELECT c.n, c.mark FROM public.core_removalcount c ORDER BY c.n DESC LIMIT 1")
    return list(cursor.fetchone() or (0, ""))


def _reading(record):
    before = record.get("judge_before") or record.get("record_before")
    return before if isinstance(before, dict) else None


def read_record(cursor):
    return record_picture.heard(record_picture.line("judge", record_picture.picture(cursor, voices=False)))


def answers(cursor, record, *, backup, history, offsite, judge=read_record):
    # The three answers, each "yes" or the reason why not. ``record`` is the release's own record. ``backup`` is the backup
    # that this database was restored from. ``history`` is this database's list of migrations, as the way back reads it.
    # ``offsite`` is the number and mark of the last line of the newest list of removals in the off-site store.
    # The release wrote the last removal down at its first reading after the site closed (``removal_at_closing``).
    found = {}
    taken = record.get("backup") or {}
    note = record.get("predecessor") if isinstance(record.get("predecessor"), dict) else {}
    if not taken.get("id") or taken.get("id") != backup or taken.get("type") != "full":
        found["backup"] = "This is not the full backup that the release took."
    elif record.get("live_requested") or record.get("reopened") or not record.get("closed") or record.get("site") != "closed":
        found["backup"] = "The site may have opened after the backup. Somebody may have written."
    elif not history or any(history.get(key) != note.get(key) for key in ("count", "sha256")):
        found["backup"] = "The list of migrations is not the one from before the release."
    else:
        found["backup"] = YES
    before = _reading(record)
    try:
        now = judge(cursor)
    except Exception:
        now = None
    if before is None:
        found["record"] = "The release kept no reading of the record from before it."
    elif not isinstance(now, dict) or "word" in now:
        found["record"] = "The record could not be read on this database."
    elif now.get("faults") or any(before.get(key) is None or before.get(key) != now.get(key) for key in JUDGED):
        found["record"] = "The record differs from the reading before the release."
    else:
        found["record"] = YES
    here, written = last_removal(cursor), record.get("removal_at_closing")
    if not isinstance(written, list) or len(written) != 2:
        found["removals"] = "The release did not write down the last removal."
    elif list(written) != here:
        found["removals"] = "The last removal here is not the one that the release wrote down."
    elif not isinstance(offsite, (list, tuple)) or list(offsite) != here:
        found["removals"] = "The last removal here is not the last line of the newest list in the off-site store."
    else:
        found["removals"] = YES
    return dict(found, reading=now if found["record"] == YES else None, removal=here)


def whole(found):
    return all(found.get(key) == YES for key in ("backup", "record", "removals"))


def open_restored(cursor, record, found, *, home, approved_by, approval_run):
    # After his approval, and only with three answers of yes. The database checks the last removal once more as it writes,
    # and takes the row only from the login that was made for this one run (migration 0531).
    if not whole(found) or not approved_by or not approval_run:
        raise PermissionError("Not all four hold. The database stays shut.")
    from core import models
    try:
        return models.SiteOpening.objects.create(
            kind="OPENED", release_run=str(record["run"]), backup=record["backup"]["id"], from_home=record["database_target"],
            home=home, reading={key: found["reading"][key] for key in JUDGED}, removal_n=found["removal"][0],
            removal_mark=found["removal"][1], approved_by=approved_by, approval_run=str(approval_run),
            database_number=0, table_number=0, at=_now())
    except Error as error:
        raise PermissionError(str(error).splitlines()[0]) from None


def leave(record, *, home, approval_run):
    # On the database that is left: it is shut from now on, and kept as it is.
    from core import models
    return models.SiteOpening.objects.create(kind="LEFT", release_run=str(record["run"]), from_home=record["database_target"],
                                             home=home, approval_run=str(approval_run), database_number=0, table_number=0, at=_now())


def _now():
    from src.intevia.services.clock import database_now
    return database_now()
