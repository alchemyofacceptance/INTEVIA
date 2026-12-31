"""The website reads INTEVIA's public receipts and tells INTEVIA Support when something is wrong (direction 182).

The hourly stamp runs in its own small Machine, with a login that can change nothing, so it cannot tell Support
itself. This reads what anyone can read in the public receipts repository: the last hours' ``status.txt``, and
``whole.txt`` where an hour read the whole record. It also sees what the stamp never could: that the stamp did not
run. It keeps nothing itself. Each later status names the last hour with a mismatch, so one that came while this look
was away is still told.

Nothing here is a secret and nothing is written but the fault for Support. A fault names no organisation and no
person: an hour, a result, and the chain codes the run itself published.

``newest_list`` reads the newest list itself, for somebody who checks one record (core/record_check.py).
"""
from datetime import datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit
import re
import urllib.error
import urllib.request

MISMATCH, SILENT, UNREAD = "stamp-mismatch", "stamp-silent", "stamp-unread"
UNSIGNED, OPENING, NO_STATUS, NOT_WHOLE = "stamp-unsigned", "stamp-opening", "stamp-no-status", "stamp-not-whole"
#: The whole record is read once in 24 hours (ops/stamp/stamp.py). Twice that is late.
WHOLE_LATE = timedelta(hours=48)
#: A list is due each hour. The current hour may not be stamped yet, and one that is late or missed is no alarm. Support is
#: told when two whole hours went by with no list. A trustee is told by the same rule: LIST_STOPPED in ops/stamp/receipts/verify.sh.
HOURS_BACK = 3
#: How a run names a chain that does not hold, before the chain's code.
FAULTS = ("gone:", "shorter:", "rewritten:", "broken:")
SILENCE = "two whole hours"
#: One service that gave nothing good for list after list. The stamp says so in its status, with the hour in which that silence began,
#: and only the stamp says after how many lists (SILENT_AFTER in ops/stamp/stamp.py). The hour is in the key: one silence, one request.
SERVICE = "stamp-service"
#: The fact that a silence is over. Its request is then not brought back.
ENDED = "It answered again in the list of"
#: What the hour of a silence cannot say. The stamp counts lists for which the service was asked, and names the first of them. The look
#: reads three hours alone, so it cannot say whether other hours lie between, and tells Support that they can.
SINCE_MEANS = "This hour can lie before a stretch in which the service was not asked at all, or the stamp did not run. Such hours are not counted as silent."
#: While a service is silent, or no service signs, a request that Support closed comes back a day after it was closed (Carmian's ruling
#: AAJ1). It is told once until then: not one more time each hour.
BACK_AFTER = timedelta(hours=24)
SERVICE_SILENT = re.compile(r"silent=([a-z0-9-]{1,83}):(\d{4}-\d\d-\d\dT\d\d:00:00Z)")


def fetch(address, timeout=20, *, manifest=False):
    if manifest:
        return _manifest_page(address, timeout)
    # The text at a public https address. None where the page is not there. Raises OSError where it cannot be asked.
    if not address.startswith("https://"):
        raise OSError("The receipts' address is not https.")
    try:
        with urllib.request.urlopen(urllib.request.Request(address, headers={"User-Agent": "INTEVIA stamp watch"}),
                                    timeout=timeout) as reply:
            report = reply.read()
            return report.decode("utf-8", "replace")
    except urllib.error.HTTPError as refused:
        if refused.code == 404:
            return None
        raise OSError(f"The receipts answered {refused.code}.") from None
    except HTTPException as broken:
        raise OSError(f"The receipts' answer broke off: {type(broken).__name__}.") from None


def _reported_hour(value, hour):
    """A reported event needs a real UTC hour no later than the list reporting it."""
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:00:00Z")
    except ValueError:
        return False
    return value <= hour


def _hour(status, hour):
    """Read the service answers and the ordered fields produced by stamp.status."""
    if len(status.splitlines()) != 1:
        return None
    words = status.split()
    if (len(words) < 8 or words[:2] != [hour, "checked"]
            or not re.fullmatch(hour[:13] + r":[0-5][0-9]:[0-5][0-9]\.[0-9]{6}Z", words[2])):
        return None
    answers = {}
    index = 3
    while index < len(words) and not words[index].startswith("previous="):
        service = re.fullmatch(r"([a-z0-9]{1,20}(?:-[a-z0-9]{1,20}){0,3})=(ok|missing|unnamed|invalid)", words[index])
        if not service or service[1] in answers:
            return None
        answers[service[1]] = service[2]
        index += 1
    if not answers or index + 3 >= len(words):
        return None
    prior, whole, last = words[index:index + 3]
    if (prior not in ("previous=held", "previous=opening", "previous=mismatch")
            or whole not in ("whole=begun", "whole=not-read")
            or not re.fullmatch(r"last-whole=(never|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z)", last)
            or last != "last-whole=never" and not _reported_hour(last.removeprefix("last-whole="), hour)):
        return None
    result = "mismatch" if prior == "previous=mismatch" else "stamped" if set(answers.values()) == {"ok"} else "incomplete"
    tail = words[index + 3:]
    if tail[0].startswith("mismatched-hours="):
        if (len(tail) < 3 or not re.fullmatch("mismatched-hours=[1-9][0-9]*", tail[0])
                or not re.fullmatch(r"last-mismatch=[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z", tail[1])
                or not _reported_hour(tail[1].removeprefix("last-mismatch="), hour)):
            return None
        tail = tail[2:]
    while tail and (quiet := SERVICE_SILENT.fullmatch(tail[0])):
        if answers.get(quiet[1]) in (None, "ok") or not _reported_hour(quiet[2], hour):
            return None
        tail = tail[1:]
    if not tail or tail[0] != "result=" + result:
        return None
    if len(tail) > 1 and (result != "mismatch" or not all(re.fullmatch(r"(gone|shorter|rewritten):[a-f0-9]{1,32}", w) for w in tail[1:])):
        return None
    return words


def _result(page, hour):
    # A missing file, an empty file and a valid report are different observations.
    if len(page.splitlines()) != 1:
        return None
    words = page.split()
    if len(words) < 2 or words[0] != hour or not words[1].startswith("whole="):
        return None
    result = words[1][6:]
    if result == "mismatch" and all(re.fullmatch(r"broken:([a-f0-9]{1,32}|-)", w) for w in words[2:]):
        return result
    return result if len(words) == 2 and result in ("match", "failed") else None


def _said(words, name):
    return next((word.removeprefix(name + "=") for word in words if word.startswith(name + "=")), None)


def _long_unread(last, at):
    # True where the whole record was last read too long before this hour's list, or never. verify.sh counts from the list too.
    try:
        age = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(last or "", "%Y-%m-%dT%H:%M:%SZ")
        return age <= timedelta(0) or age > WHOLE_LATE
    except ValueError:
        return True


def _not_whole(hours):
    # The hour whose words show that the whole record was not read when it should have been, or None. Newest first.
    for place, (at, words, whole) in enumerate(hours):
        began = "whole=begun" in words
        if whole in ("match", "mismatch", "unread"):
            return None
        if whole == "failed" or began and place:  # begun, with no result, though a later hour has its list: it was cut off
            return at
        last = _said(words, "last-whole")
        if _long_unread(last, at) and not (began and last == "never"):  # the first reading of all may still be going on
            return at
        if not began:
            return None
    return None


def _published(chains):
    # Support keeps 200 characters per fact. Keep the watch's two facts within
    # its former 400-character allowance, and never pass off half a code as a whole one.
    if not chains:
        return {"What the run published": "mismatch"}
    facts, index = {}, 0
    for label in ("What the run published", "More chain codes"):
        words = ""
        while index < len(chains):
            longer = (words + " " + chains[index]).strip()
            if len(longer) > 200:
                break
            words = longer
            index += 1
        facts[label] = words
        if index == len(chains):
            break
    if index < len(chains):
        facts["Further codes in the public report"] = str(len(chains) - index)
    return facts


def judge(base, now, read=fetch):
    # Everything Support should be told, the gravest first: a list of (key, title, cause, facts), empty where all is well.
    #
    # base is the address the receipts repository's files are read from. now is the INTEVIA Clock's time.
    # The current hour and the two before it are read, each by itself: one that cannot be read is told, and hides nothing
    # of the others. Nothing hides anything else either. A key that names its hour is told once, however often that hour is
    # seen. One service that did not answer for a list or two tells nobody. One that the stamp calls silent is told, one request for each
    # silence, and the public check stays as it is (3). Three hours in which no service signed anything are told, and there the
    # public check ends with 1 (quiet in ops/stamp/receipts/verify.sh). No single service is then named beside it.
    now = now.astimezone(timezone.utc) if now.tzinfo is not None else now
    base, when = base.rstrip("/"), f"{now:%Y-%m-%dT%H:%M}Z"
    listed, unread, strange, found = [], {}, [], []
    for back in range(HOURS_BACK):
        hour = now - timedelta(hours=back)
        at, folder = f"{hour:%Y-%m-%dT%H}:00:00Z", f"{base}/stamps/{hour:%Y/%m/%d/%H}/"
        try:
            status = read(folder + "status.txt")
        except OSError as failed:
            unread[at] = str(failed)[:200]
            status = None
        words = _hour(status, at) if status is not None else None
        whole, page = None, None
        chains = [word for word in (words or []) if word.startswith(FAULTS)]
        if words is None or "whole=begun" in words:  # the result has a page of its own, and is read even where the status is no status
            try:
                page = read(folder + "whole.txt")
            except OSError as failed:
                unread[at], whole = str(failed)[:200], "unread"
            else:
                whole = _result(page, at) if page is not None else None
                if page is not None and whole is None:
                    strange.append(at)
                    whole = "unread"
                chains += [word for word in (page or "").split() if whole == "mismatch" and word.startswith(FAULTS)]
        if status is None and page is None:
            continue
        if words is None and (status is not None or at not in unread):
            strange.append(at)
        listed.append((at, words or [], whole))
        if whole == "mismatch" or "result=mismatch" in (words or []):
            found.append((f"{MISMATCH}:{at}", "The hourly stamp reports a mismatch in the record",
                          "A link did not agree or a chain was shorter or absent. Check the record, the earlier list and the chain code settings",
                          {"The hour": at, **_published(chains)}))
    hours = [row for row in listed if row[1]]
    told = {key for key, *_ in found}
    for at, words, _ in hours:
        past = _said(words, "last-mismatch")
        if past and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:00:00Z", past) and f"{MISMATCH}:{past}" not in told:
            told.add(f"{MISMATCH}:{past}")
            found.append((f"{MISMATCH}:{past}", "The hourly stamp reports a mismatch in the record",
                          "A link did not agree or a chain was shorter or absent. Check the record, the earlier list and the chain code settings",
                          {"The hour": past, "Said by the list of": at, "Hours with a mismatch in all": (_said(words, "mismatched-hours") or "not said")[:10]}))
    for at in dict.fromkeys(strange):
        found.append((f"{NO_STATUS}:{at}", "A page in INTEVIA's public receipts is not a status",
                      "The page is not what the hourly stamp writes", {"The hour": at}))
    for at, words, _ in hours:
        if "previous=opening" in words:
            found.append((f"{OPENING}:{at}", "INTEVIA's public receipts begin at this hour",
                          "The list names no list before it. That is right once, on the day the stamp was first started. "
                          "Otherwise check the repository, branch and earlier lists", {"The hour": at}))
    if not listed and not unread:
        found.append((SILENT, "No hourly status for " + SILENCE, "No status was found. Check the stamp, the receipts address and the repository",
                      {"Looked at": when, "Hours with no status": str(HOURS_BACK)}))
    signed = any(word.endswith("=ok") for _, words, _ in hours for word in words)
    for name, since in dict.fromkeys(one.groups() for _, words, _ in hours for one in map(SERVICE_SILENT.fullmatch, words) if one and signed):
        place = next(n for n, (_, words, _) in enumerate(hours) if f"silent={name}:{since}" in words)
        again = next((at for at, words, _ in reversed(hours[:place]) if name + "=ok" in words), None)
        found.append((f"{SERVICE}:{name}:{since}", "One timestamp service has fallen silent",
                      "For successive lists that asked this service, it gave no reply that counted. At least one status in the last three hours reports a good reply",
                      {"The service": name, "Silent since": since, "About the hour it fell silent": SINCE_MEANS} | ({ENDED: again} if again else {})))
    if hours and not unread and not signed:
        found.append((UNSIGNED, "No readable hourly status reports a good reply in the last three hours",
                      "The available statuses report missing, invalid or unnamed replies. Check the receipts themselves",
                      {"Looked at": when, "The newest hour with a list": hours[0][0]}))
    late = _not_whole(hours)
    if late:
        found.append((NOT_WHOLE, "The hourly stamp has not read the whole record when it should",
                      "The daily reading of the whole record failed, was cut off or did not run",
                      {"The hour": late, "Last read whole": (_said(next(words for at, words, _ in hours if at == late), "last-whole") or "never")[:40]}))
    if unread:
        found.append((UNREAD, "INTEVIA's public receipts could not be read", "Some of the public receipts could not be read",
                      {"When": when, "Hours that could not be read": " ".join(unread), "Why": next(iter(unread.values()))}))
    return found


def comes_back(key, facts, closed_at, now):
    # Whether a request that Support closed, at closed_at, is due to come back: a silence that still lasts, a day after the closing.
    lasting = key == UNSIGNED or key.startswith(SERVICE + ":") and ENDED not in facts
    return lasting and closed_at is not None and now - closed_at >= BACK_AFTER


#: The heads of every line in the newest public list are kept this long, so that many checks do not read it many times.
KEPT = timedelta(minutes=5)
PAGE_WAITS = 2
PAGE_BYTES = 1024 * 1024
_kept = {}
_reading = Lock()
_CHAIN = re.compile(r"chain ([0-9a-f]{32}) (0 none|[1-9][0-9]{0,18} s015r1:[0-9a-f]{64})")
_PRIOR = re.compile(r"previous ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z) [0-9a-f]{64}")


def public_base(value):
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and url.username is None and url.port != 0
                and not url.query and not url.fragment and value.isascii()
                and not re.search(r"[\s\\\x00-\x1f\x7f]", value)):
            return value.rstrip("/")
    except ValueError:
        pass
    return ""


def _manifest_page(address, timeout):
    # One configured HTTPS origin. No redirect, compressed body or partial response.
    url = urlsplit(address)
    deadline = monotonic() + timeout
    connection = HTTPSConnection(url.hostname, url.port, timeout=timeout)
    try:
        connection.request("GET", url.path, headers={"User-Agent": "INTEVIA record check"})
        with connection.getresponse() as reply:
            if reply.status != 200 or reply.getheader("Content-Encoding", "identity") != "identity" or reply.getheader("Content-Range"):
                return None
            length = reply.getheader("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > PAGE_BYTES):
                return None
            data = bytearray()
            while len(data) <= PAGE_BYTES and monotonic() < deadline:
                chunk = reply.read1(PAGE_BYTES + 1 - len(data))
                if not chunk:
                    break
                data.extend(chunk)
            else:
                return None
            if length is not None and len(data) != int(length):
                return None
            return data.decode("ascii")
    finally:
        connection.close()


def _read_list(base, now, read):
    # Match the stamp writer's complete ordered format, including its final newline.
    hour = now.replace(minute=0, second=0, microsecond=0)
    address = f"{base}/stamps/{hour:%Y/%m/%d/%H}/manifest.txt"
    page = read(address)
    if not isinstance(page, str) or len(page) > PAGE_BYTES or not page.isascii() or not page.endswith("\n"):
        return None
    lines = page[:-1].split("\n")
    if (len(lines) < 7 or lines[0] != "intevia-stamp 1" or lines[1] != f"period {hour:%Y-%m-%dT%H}:00:00Z"
            or not re.fullmatch(r"boundary \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", lines[2])
            or not re.fullmatch(r"schema [0-9a-f]{64}", lines[4]) or lines[5] != f"chains {len(lines)-6}"):
        return None
    at = datetime.strptime(lines[2][9:], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    if not hour <= at <= now:
        return None
    if lines[3] != "previous opening":
        prior = _PRIOR.fullmatch(lines[3])
        if not prior or datetime.strptime(prior[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) >= hour:
            return None
    heads, last = {}, ""
    for line in lines[6:]:
        row = _CHAIN.fullmatch(line)
        if not row or row[1] <= last:
            return None
        last = row[1]
        place, head = row[2].split()
        if head != "none":
            if head in heads or int(place) > 2**63 - 1:
                return None
            heads[head] = int(place)
    return {"at": at, "address": address, "heads": heads} if heads else None


def newest_list(base, now, read=None):
    base = public_base(base)
    now = now.astimezone(timezone.utc)
    if not base:
        return None
    if read is None:
        start, until, known = _kept.get(base, (now, now, None))
        if start <= now < until and start.hour == now.hour:
            return known
    # One outstanding read per process, no waiting queue. A socket timeout alone
    # cannot bound DNS or an answer that keeps arriving one byte at a time.
    if not _reading.acquire(blocking=False):
        return None
    done = Event()
    listed = None

    def look():
        nonlocal listed
        try:
            listed = _read_list(base, now, read or (lambda url: fetch(url, timeout=PAGE_WAITS, manifest=True)))
        except (OSError, HTTPException, ValueError, OverflowError):
            pass
        finally:
            _reading.release()
            done.set()

    try:
        Thread(target=look, daemon=True).start()
    except RuntimeError:
        _reading.release()
        return None
    if not done.wait(PAGE_WAITS):
        return None
    if read is None:
        _kept.clear()
        _kept[base] = (now, now + (KEPT if listed else timedelta(seconds=10)), listed)
    return listed
