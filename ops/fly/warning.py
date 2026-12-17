"""Runner-only control. Execute recovery separately from migration cleanup."""
import json
import os
from pathlib import Path
import queue
import re
import secrets
import ssl
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from intevia.fly_notice import CONTROL, HOSTS, canonical, ed25519


def check(ok, message):
    if not ok:
        raise SystemExit(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Temporary(Exception):
    pass


def exchange(url, *, data=None, proof=None, page=False, token=None):
    host = url.split("/")[2]
    headers = {"Cache-Control": "no-cache, no-store"}
    if token:
        check(host == "api.machines.dev", "Wrong Machine endpoint.")
        headers["Authorization"] = "Bearer " + token
    if proof:
        headers.update({"Content-Type": "application/json", "X-Notice-Proof": proof})
    try:
        try:
            response = build_opener(ProxyHandler({}), NoRedirect).open(
                Request(url, data=data, headers=headers), timeout=9)
        except HTTPError as error:
            response = error
        with response:
            if response.status in (502, 504) or (response.status == 503 and url.endswith("/_ready")):
                raise Temporary(host)
            check(response.status == (503 if page else 200), "Unexpected HTTP status at " + host)
            maximum = 1048576 if page or token else 4096
            body = response.read(maximum + 1)
            check(not response.headers.get("Link") and len(body) <= maximum
                  and response.headers.get("Age", "0") == "0",
                  "Large or stale release response at " + host)
            return body, response.headers
    except (URLError, OSError) as exc:
        if isinstance(getattr(exc, "reason", exc), ssl.SSLError):
            raise SystemExit("TLS verification failed at " + host) from None
        raise Temporary(host) from None


def bounded(items, operation, deadline):
    """Bound the whole round including resolver stalls. Never pool evidence across rounds."""
    stop = min(deadline, time.monotonic() + 10)
    check(stop > time.monotonic(), "No verification time remaining.")
    results = queue.Queue()

    def worker(item):
        try:
            result = operation(item)
        except BaseException as error:
            result = error
        results.put((item, result))

    for item in items:
        threading.Thread(target=worker, args=(item,), daemon=True).start()
    answers = {}
    for _ in items:
        try:
            item, result = results.get(timeout=max(0, stop - time.monotonic()))
        except queue.Empty:
            raise Temporary(", ".join(x for x in items if x not in answers)) from None
        answers[item] = result
    for item, result in answers.items():
        if isinstance(result, BaseException) and not isinstance(result, Temporary):
            if isinstance(result, SystemExit):
                raise result
            raise SystemExit("Unverified release response at " + item) from None
    for result in answers.values():
        if isinstance(result, Temporary):
            raise result
    check(time.monotonic() < stop, "Late verification response.")
    return [answers[x] for x in items]


def retry(operation, deadline, label):
    start = time.monotonic()
    cause = "deadline"
    for _ in range(24):
        if time.monotonic() >= deadline:
            break
        try:
            return operation()
        except Temporary as error:
            cause = str(error)
            time.sleep(min(5, max(0, deadline - time.monotonic())))
        except SystemExit as error:
            raise SystemExit(f"{label} stopped after {time.monotonic()-start:.1f}s. {error}") from None
    raise SystemExit(f"{label} unconfirmed after {time.monotonic()-start:.1f}s at {cause}.")


def inventory(app, deadline):
    def fetch(host):
        return json.loads(exchange("https://" + host + "/v1/apps/" + app + "/machines",
                                   token=os.environ["FLY_API_TOKEN"])[0])
    rows, = bounded(["api.machines.dev"], fetch, deadline)
    return [row for row in rows if row["state"] != "destroyed"]


def machine(app, digest, mode, deadline):
    rows = inventory(app, deadline)
    check(len(rows) <= 1, "Competing website Machines.")
    if not rows or rows[0]["state"] != "started":
        raise Temporary("website Machine")
    m = rows[0]
    check(m["region"] == "lhr" and m["image_ref"]["digest"] == digest
          and m["config"]["env"]["INTEVIA_MODE"] == mode, "Wrong website digest, region or mode.")
    if m.get("host_status") != "ok" or not m.get("checks") or any(
            c["status"] != "passing" for c in m["checks"]):
        raise Temporary("website health checks")
    check(m.get("id") and m.get("instance_id"), "Missing Machine generation.")
    return m["id"], m["instance_id"]


def ready(stage, mode, pattern, deadline):
    def probe(host):
        body, headers = exchange("https://" + host + "/_ready")
        if mode == "closed":
            check(body == b"closed", "Closure unconfirmed at " + host)
            return "closed"
        head = headers.get("X-Intevia-Core-Applied", "")
        check(body == b"ready" and re.fullmatch(pattern, head), "Schema unconfirmed at " + host)
        return head

    a, b = bounded(HOSTS[stage], probe, deadline)
    check(a == b, "Different schema heads at " + " and ".join(HOSTS[stage]))
    return a


def pages(stage, deadline):
    def probe(host):
        body, headers = exchange("https://" + host + "/", page=True)
        check(b"back shortly" in body and "no-store" in headers.get("Cache-Control", "")
              and headers.get("Retry-After") == "60", "Maintenance page unconfirmed at " + host)
    bounded(HOSTS[stage], probe, deadline)


def plan(stage, commit, previous):
    # A takes the reviewed UTC announcement and conservative cutoff as inputs.
    # B computes and checks the safe gap independently before dispatch and close.
    values = os.environ.get("WARNING_PLAN", "").split("|")
    check(len(values) == 5 and values[0] == commit and values[1] == previous
          and values[4] in ("live", "empty-proved")
          and all(re.fullmatch("[0-9]{10}", x) for x in values[2:4]), "Check the protected warning plan.")
    target, cutoff = map(int, values[2:4])
    check(target % 60 == 0 and target < cutoff <= target + 300, "Invalid warning interval.")
    check(target - 2700 <= time.time() <= target - 1020, "Allow a full warning and discovery margin.")
    return dict(stage=stage, run=os.environ["GITHUB_RUN_ID"], attempt="1", target=target, expiry=cutoff + 60), values[4]


class Operator:
    def __init__(self, owner, key, boot=None):
        self.owner, self.key, self.boot = owner, key, boot
        self.hosts = HOSTS[owner["stage"]]

    def send(self, host, op):
        issued = int(time.time()) - 1
        message = dict(self.owner, op=op, method="POST", path=CONTROL, host=host,
                       nonce=secrets.token_hex(24), issued=issued, until=issued + 20)
        if op != "discover":
            message["boot"] = self.boot
        payload = canonical(message)
        body, headers = exchange("https://" + host + CONTROL, data=payload, proof=ed25519(payload, self.key))
        result = json.loads(body)
        check("no-store" in headers.get("Cache-Control", "") and result["nonce"] == message["nonce"]
              and re.fullmatch("[0-9a-f]{48}", result["boot"]) and time.time() < message["until"]
              and (op == "discover" or result["boot"] == self.boot), "Unconfirmed warning at " + host)
        return result

    def pair(self, op, deadline, *, empty=False, closing=False):
        results = retry(lambda: bounded(self.hosts, lambda h: self.send(h, op), deadline),
                        deadline, "Warning " + op)
        check(results[0]["boot"] == results[1]["boot"], "Warning process differs at " + " and ".join(self.hosts))
        if op == "discover":
            return results[0]["boot"]
        for host, answer in zip(self.hosts, results):
            check(answer["boot"] == self.boot and answer["record"] == (None if empty else self.owner),
                  "Warning owner, boot or times differ at " + host)
            if closing:
                check(type(answer["elapsed"]) is int and answer["elapsed"] >= 900,
                      "The full 15-minute warning was not proved at " + host)
        return min(r["elapsed"] for r in results)

    def change(self, op, deadline):
        response, = bounded(self.hosts[:1], lambda h: self.send(h, op), deadline)
        check(response["record"] == (None if op == "clear" else self.owner), "Unconfirmed warning change.")

    def reopened(self, deadline):
        boot = self.pair("discover", deadline)
        check(boot != self.boot, "Old live process still serving.")
        fresh = Operator(self.owner, self.key, boot)
        fresh.pair("inspect", deadline, empty=True)
        fresh.change("clear", deadline)
        fresh.pair("inspect", deadline, empty=True)


def receipt():
    return Path(os.environ["RUNNER_TEMP"]) / "notice.json"


def save(owner, boot, phase):
    path = receipt()
    temp = path.with_suffix(".new")
    temp.write_bytes(canonical(dict(owner=owner, boot=boot, phase=phase)))
    temp.replace(path)


def arm(record, key, predecessor):
    previous = predecessor["image_ref"]["digest"] if predecessor else "initial"
    owner, audience = plan(record["stage"], record["commit"], previous)
    operator = Operator(owner, key)
    record["notice_target"] = owner["target"]
    if not predecessor:
        check(audience == "empty-proved" and previous == "initial", "No empty-site attestation.")
        # Validate the runner signing capability locally. There is no live boot to challenge.
        ed25519(canonical(dict(purpose="bootstrap", **owner)), key)
        record["notice"] = "No live audience. No boot. Arming and closing reads skipped."
        save(owner, None, "empty")
    else:
        check(audience == "live", "The declared empty target is serving.")
        deadline = time.monotonic() + 45
        operator.boot = operator.pair("discover", deadline)
        operator.pair("inspect", deadline, empty=True)
        save(owner, operator.boot, "intent")
        operator.change("set", deadline)
        operator.pair("inspect", deadline)
        # The release runner still requires read-back by T-1020, the stricter deadline.
        check(time.time() < owner["target"] - 900, "The warning was armed late.")
        record["notice"] = "Armed and verified at both addresses"
    operator.earliest = time.monotonic() + 900
    return operator


def wait(operator):
    while True:
        delay = max(operator.owner["target"] - time.time(), operator.earliest - time.monotonic())
        if delay <= 0:
            return
        time.sleep(min(delay, 5))


def final_check(operator, record, deadline=float("inf")):
    stop = min(deadline, time.monotonic() + operator.owner["expiry"] - 60 - time.time())
    if operator.boot:
        record["warning_seconds"] = operator.pair("inspect", min(stop, time.monotonic() + 10), closing=True)
    check(stop > time.monotonic() >= operator.earliest and
          operator.owner["target"] <= time.time() < operator.owner["expiry"] - 60,
          "The announced closure cannot start now.")
    save(operator.owner, operator.boot, "closing")
    operator.close_by = stop


def cleanup():
    path = receipt()
    if not path.exists():
        return
    check(not path.is_symlink(), "Inspect the warning record.")
    state = json.loads(path.read_bytes())
    owner = state["owner"]
    stage = {"push": "test", "workflow_dispatch": "production"}[os.environ["GITHUB_EVENT_NAME"]]
    check(owner["stage"] == stage and owner["run"] == os.environ["GITHUB_RUN_ID"]
          and owner["attempt"] == os.environ["GITHUB_RUN_ATTEMPT"] == "1", "Wrong warning record.")
    if state["phase"] in ("done", "empty", "closed"):
        return
    check(state["phase"] in ("intent", "closing"), "Unknown warning phase.")
    deadline = time.monotonic() + 45
    # An empty-target closing attempt has no predecessor to clear.
    if state["boot"] is None:
        check(state["phase"] == "closing", "Unbound warning record.")
        return
    operator = Operator(owner, os.environ["WARNING_SIGNING_KEY"], state["boot"])
    current = operator.pair("discover", deadline)
    if current == operator.boot:
        operator.change("clear", deadline)
    else:
        operator = Operator(owner, operator.key, current)
    operator.pair("inspect", deadline, empty=True)
    save(owner, operator.boot, "done")


if __name__ == "__main__":
    try:
        check(sys.argv[1:] == ["cleanup"], "Only warning cleanup is available.")
        cleanup()
    except Exception:
        raise SystemExit("Warning clearance unconfirmed. Check both addresses. Do not reopen automatically.") from None
