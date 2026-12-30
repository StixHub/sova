"""State of a single, privately launched browser client. No password transport."""

import hashlib
import json
import re
import secrets
import threading
import time
from contextlib import suppress

from desktop.client import FINAL, Connection

DENIED = {"status": "denied"}
EXPIRED = {"status": "expired"}


def _key(value, size):
    return type(value) is str and bool(re.fullmatch(rf"[a-f0-9]{{{size}}}", value))


def _digest(key):
    return hashlib.sha256(key.encode("ascii")).digest()


class Site:
    """One local launch binds one tab for an hour. Each scan owns a new pipe."""

    def __init__(self, channel=Connection, *, clock=time.monotonic, authorize=None):
        self.channel = channel
        self.authorize = authorize
        self.clock = clock
        self.lock = threading.Lock()
        self.ticket = self.tab = self.pipe = self.flow = self.attempt = None
        self.ticket_end = self.tab_end = self.expires = self.qr_end = 0
        self.result = None

    def new_launch(self):
        with self.lock:
            ticket = secrets.token_urlsafe(32)
            self.ticket = _digest(ticket)
            self.ticket_end = self.clock() + 300
            return ticket

    def _stop(self, status=None):
        if self.pipe:
            with suppress(OSError):
                self.pipe.close()
        self.pipe = self.attempt = None
        self.result = {"status": status} if status else None
        if not status:
            self.flow = None

    def close(self):
        with self.lock:
            self._stop()
            self.ticket = self.tab = None

    def _sweep(self):
        now = self.clock()
        if now >= self.ticket_end:
            self.ticket = None
        if self.tab and now >= self.tab_end:
            self.tab = None
            self._stop()
        if self.pipe and now >= self.expires:
            self._stop("expired")

    def sweep(self):
        with self.lock:
            self._sweep()

    def _read(self):
        if self.result:
            return self.result
        while event := self.pipe.poll():
            status = event["status"]
            if status in FINAL or status == "idle":
                self._stop(status)
                return self.result
            if status == "qr":
                self.qr_end = self.clock() + 22
            if status == "verify":
                self.attempt = secrets.token_hex(16)
        self.expires = self.clock() + 30
        dialog = self.pipe.dialog
        if dialog.status == "checking":
            return {"status": "checking"}
        if dialog.status == "qr" and self.clock() < self.qr_end:
            return {
                "status": "qr",
                "matrix": dialog.event["matrix"],
                "remaining": max(0, int((self.qr_end - self.clock()) * 1000)),
            }
        if dialog.status == "verify":
            e = dialog.event
            return {
                "status": "verify",
                "attempt": self.attempt,
                "retry": e["retry"],
                "challenge": {
                    k: e["challenge"][k] for k in ("salt1", "salt2", "p", "g", "B")
                },
            }
        if dialog.status == "profile":
            return {"status": "profile", "name": dialog.event["name"]}
        if dialog.status == "verifying":
            return {"status": "verifying"}
        return {"status": "starting"}

    def _call(self, key, action, body):
        self._sweep()
        if not _key(key, 64):
            return 403, DENIED
        if type(body) is not dict:
            return 400, DENIED
        if action == "claim":
            ticket = body.get("grant")
            if (
                set(body) != {"grant"}
                or not self.ticket
                or type(ticket) is not str
                or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", ticket)
                or not secrets.compare_digest(_digest(ticket), self.ticket)
            ):
                return 403, DENIED
            self._stop()
            self.tab, self.ticket = _digest(key), None
            self.tab_end = self.clock() + 3600
            return 200, {"active": True}
        if not self.tab or not secrets.compare_digest(_digest(key), self.tab):
            return 401, DENIED
        if (result := self.extra(action, body)) is not None:
            return result
        if action == "authorize":
            if set(body) != {"challenge"} or not _key(body.get("challenge"), 64):
                return 400, DENIED
            if not self.authorize or self.result != {"status": "connected"}:
                return 409, DENIED
            if not self.authorize(body["challenge"]):
                return 503, {"status": "offline"}
            return 200, {"status": "approved"}
        if action in ("check", "status", "begin", "logout"):
            if body:
                return 400, DENIED
            if action == "check":
                return 200, {"active": True}
            if action == "logout":
                self.tab = None
                self._stop()
                return 200, {"active": False}
            if self.pipe:
                return 409, {"status": "busy"}
            self.pipe = self.channel(action == "begin")
            self.result = None
            self.flow = secrets.token_hex(16)
            self.expires = self.clock() + 30
            return 200, {"status": self.pipe.dialog.status, "flow": self.flow}
        if action not in ("poll", "cancel", "confirm"):
            return 404, DENIED
        if not self.flow or self.flow != body.get("flow"):
            return 409, EXPIRED
        if action == "confirm":
            if (
                set(body) != {"flow", "attempt", "A", "M1"}
                or not _key(body.get("A"), 512)
                or not _key(body.get("M1"), 64)
            ):
                return 400, DENIED
            if not self.attempt or body["attempt"] != self.attempt:
                return 409, EXPIRED
            self.attempt = None
            frame = (
                json.dumps({"A": body["A"], "M1": body["M1"]}).encode("ascii") + b"\n"
            )
            self.pipe.write_proof(frame)
            self.expires = self.clock() + 30
            return 200, {"status": "verifying"}
        if set(body) != {"flow"}:
            return 400, DENIED
        if action == "cancel":
            self._stop()
            return 200, {"status": "idle"}
        return 200, self._read()

    def extra(self, action, body):
        """Optional actions execute only inside the current verified tab."""
        return

    def call(self, key, action, body):
        with self.lock:
            try:
                return self._call(key, action, body)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                self._stop("offline")
                return 200, self.result
