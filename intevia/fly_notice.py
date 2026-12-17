"""Single live web process. Public display and authenticated operator control are separate."""
import base64
import json
import os
import re
import secrets
import subprocess
import threading
import time
from contextlib import ExitStack

CONTROL = "/_update-control"
HOSTS = {"production": ("intevia-alpha-production.fly.dev", "alpha.openintevia.app"),
         "test": ("intevia-alpha-test.fly.dev", "alpha.openintevia.dev")}


def instant():
    from src.intevia.services.clock import database_now
    return database_now().timestamp()


def require(ok):
    if not ok:
        raise ValueError("Warning request refused.")


def canonical(message):
    return json.dumps(message, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def ed25519(data, key, signature=None):
    """Linux OpenSSL 3. Only fixed-length Ed25519 DER. No keys in argv or temporary files."""
    verify = signature is not None
    der = base64.b64decode(key, validate=True)
    prefix = bytes.fromhex("302a300506032b6570032100" if verify else "302e020100300506032b657004220420")
    require(der.startswith(prefix) and len(der) == len(prefix) + 32)
    with ExitStack() as stack:
        fds = []

        def memory(content):
            fd = os.memfd_create("notice")
            stack.callback(os.close, fd)
            fds.append(fd)
            require(os.write(fd, content) == len(content))
            os.lseek(fd, 0, os.SEEK_SET)
            return "/proc/self/fd/" + str(fd)

        args = ["/usr/bin/openssl", "pkeyutl", "-rawin", "-keyform", "DER",
                "-inkey", memory(der), "-in", memory(data)]
        if verify:
            proof = base64.b64decode(signature, validate=True)
            require(len(proof) == 64)
            args.extend(["-verify", "-pubin", "-sigfile", memory(proof)])
        else:
            args.append("-sign")
        result = subprocess.run(args, env={}, pass_fds=tuple(fds), timeout=2, capture_output=True)
        require(result.returncode == 0)
        if not verify:
            require(len(result.stdout) == 64)
            return base64.b64encode(result.stdout).decode("ascii")


class Notice:
    def __init__(self):
        self.boot = secrets.token_hex(24)
        self.lock = threading.RLock()
        self.active = None
        self.cancelled = {}
        self.used = {}

    def _current(self, wall, tick):
        if self.active:
            if wall >= self.active["expiry"] or tick >= self.end:
                self.cancelled[self.active["run"]] = self.active["expiry"]
                self.active = None
            elif abs(wall - self.anchor - (tick - self.started)) > 2:
                self.cancelled[self.active["run"]] = self.active["expiry"]
                self.active = None
        return self.active

    def display(self):
        with self.lock:
            now, tick = instant(), time.monotonic()
            record = self._current(now, tick)
            result = {"now": now}
            if record:
                result.update(target=record["target"], expiry=record["expiry"])
            return result

    def control(self, raw, signature, stage, host, key):
        msg = json.loads(raw)
        require(isinstance(msg, dict) and raw == canonical(msg))
        op = msg["op"]
        require(op in ("discover", "set", "inspect", "clear"))
        keys = {"op", "stage", "host", "run", "attempt", "nonce", "issued", "until",
                "target", "expiry", "path", "method"}
        require(set(msg) == (keys if op == "discover" else keys | {"boot"}))
        require(msg["stage"] == stage and msg["host"] == host and host in HOSTS[stage])
        require(msg["method"] == "POST" and msg["path"] == CONTROL and msg["attempt"] == "1")
        require(re.fullmatch("[1-9][0-9]{0,19}", msg["run"]) and re.fullmatch("[0-9a-f]{48}", msg["nonce"]))
        require(op == "discover" or msg["boot"] == self.boot)
        require(all(type(msg[k]) is int for k in ("issued", "until", "target", "expiry")))
        target, expiry = msg["target"], msg["expiry"]
        require(target % 60 == 0 and target + 60 < expiry <= target + 360)
        require(msg["until"] == msg["issued"] + 20)
        ed25519(raw, key, signature)
        with self.lock:
            now, tick = instant(), time.monotonic()
            require(msg["issued"] <= now < msg["until"])
            self.used = {n: end for n, end in self.used.items() if end > now}
            self.cancelled = {r: end for r, end in self.cancelled.items() if end > now}
            require(msg["nonce"] not in self.used)
            self.used[msg["nonce"]] = msg["until"]
            answer = {"nonce": msg["nonce"], "boot": self.boot}
            if op == "discover":
                return answer
            owner = {k: msg[k] for k in ("stage", "run", "attempt", "target", "expiry")}
            active = self._current(now, tick)
            if op == "set":
                require(target - 2700 <= now <= target - 960 and msg["run"] not in self.cancelled)
                require(active is None)
                self.active = owner
                self.anchor, self.started = now, tick
                self.activation = tick + (target - 900 - now)
                self.end = tick + (expiry - now)
            elif op == "clear":
                require(active is None or active == owner)
                self.cancelled[msg["run"]] = max(expiry, self.cancelled.get(msg["run"], 0))
                self.active = None
            return dict(answer, record=self.active, elapsed=(
                max(0, int(tick - self.activation)) if self.active else 0))


NOTICE = Notice()
