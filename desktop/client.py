"""Trusted device half of Sova's personal Telegram client. No bot dependency."""

import json
import os
import re
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from telethon import password, types

try:
    from .endpoint import APPROVAL, SSH
except ModuleNotFoundError:
    # Docker uses the local Unix socket transport.
    SSH = ()
    APPROVAL = ""

FINAL = frozenset(
    {"failed", "busy", "expired", "limited", "wrong_owner", "connected", "offline"}
)


def _unhex(value, size=256):
    if (
        type(value) is not str
        or len(value) % 2
        or not 2 <= len(value) <= 2 * size
        or not re.fullmatch("[0-9a-f]+", value)
    ):
        raise ValueError
    return bytes.fromhex(value)


def _params(event):
    if (
        event.keys() != {"status", "challenge", "retry"}
        or event["status"] != "verify"
        or type(event["retry"]) is not bool
        or type(event["challenge"]) is not dict
    ):
        raise ValueError
    data = event["challenge"]
    if (
        data.keys() != {"salt1", "salt2", "p", "g", "B", "id"}
        or type(data["g"]) is not int
        or data["g"] not in range(2, 8)
        or type(data["id"]) is not int
        or not -(1 << 63) <= data["id"] < 1 << 63
    ):
        raise ValueError
    p = _unhex(data["p"])
    if len(p) != 256:
        raise ValueError
    algo = types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow(
        _unhex(data["salt1"], 128), _unhex(data["salt2"], 128), data["g"], p
    )
    return types.account.Password(
        new_algo=None,
        new_secure_algo=None,
        secure_random=b"",
        has_password=True,
        current_algo=algo,
        srp_B=_unhex(data["B"]),
        srp_id=data["id"],
    )


def confirm(event, value):
    """Only Telegram's standard one-time verification goes to our reader."""
    check = password.compute_check(_params(event), value)
    if (
        type(check) is not types.InputCheckPasswordSRP
        or len(check.A) != 256
        or len(check.M1) != 32
    ):
        raise ValueError
    return (
        json.dumps({"A": check.A.hex(), "M1": check.M1.hex()}).encode("ascii") + b"\n"
    )


class Dialog:
    def __init__(self, start):
        self.status = "starting" if start else "checking"
        self.event = None
        self.displayed_qr = False
        self.attempts = 0

    def accept(self, event):
        state = self.status
        if type(event) is not dict or state in FINAL or state == "idle":
            raise ValueError
        status = event["status"]
        if status == "qr":
            matrix = event["matrix"]
            if (
                state not in ("starting", "clear")
                or self.attempts
                or event.keys() != {"status", "matrix"}
                or type(matrix) is not list
                or not 24 <= len(matrix) <= 100
                or any(
                    type(row) is not str
                    or len(row) != len(matrix)
                    or set(row) - {"0", "1"}
                    for row in matrix
                )
            ):
                raise ValueError
            self.displayed_qr = True
        elif status == "profile":
            if (
                state not in ("qr", "verifying")
                or not self.displayed_qr
                or event.keys() != {"status", "name"}
                or not isinstance(event["name"], str)
                or not 1 <= len(event["name"]) <= 160
            ):
                raise ValueError
        elif status == "verify":
            _params(event)
            if (
                not self.displayed_qr
                or self.attempts >= 3
                or state != ("verifying" if self.attempts else "clear")
                or event["retry"] != bool(self.attempts)
            ):
                raise ValueError
        elif event.keys() != {"status"} or not (
            status in FINAL
            or status == "clear"
            and state == "qr"
            or status == "idle"
            and state == "checking"
        ):
            raise ValueError
        self.status = status
        self.event = event

    def submit(self, value):
        if self.status != "verify" or not value:
            raise ValueError
        event, self.event = self.event, None
        self.status = "verifying"
        self.attempts += 1
        return confirm(event, value)


class OwnerChannel:
    """Shared bounded, validated protocol for the trusted private client."""

    def __init__(self, start):
        self.dialog = Dialog(start)
        self.buffer = b""
        self.timeout = time.monotonic() + (330 if start else 20)
        self.qr_until = 0

    def _read(self):
        raise NotImplementedError

    def _write(self, data):
        raise NotImplementedError

    def poll(self):
        if time.monotonic() > self.timeout:
            raise TimeoutError
        chunk = self._read()
        if chunk == b"" and b"\n" not in self.buffer:
            raise OSError
        self.buffer += chunk or b""
        if len(self.buffer) > 32768:
            raise ValueError
        if b"\n" not in self.buffer:
            return None
        line, self.buffer = self.buffer.split(b"\n", 1)
        event = json.loads(line)
        self.dialog.accept(event)
        if self.dialog.status == "qr":
            self.qr_until = time.monotonic() + 22
        return event

    def accept_profile(self):
        if self.dialog.status != "profile":
            raise ValueError
        self.dialog.status = "starting"
        self.dialog.event = None
        self._write(b'{"accept":true}\n')

    def write_proof(self, data):
        """Only one typed response to the current challenge, never free-form data."""
        if self.dialog.status != "verify" or not re.fullmatch(
            rb'\{"A": "[0-9a-f]{512}", "M1": "[0-9a-f]{64}"\}\n', data
        ):
            raise ValueError
        self.dialog.status = "verifying"
        self.dialog.event = None
        self.dialog.attempts += 1
        self._write(data)


class Connection(OwnerChannel):
    """One bounded, interactive login to a fixed SSH destination. No shell or TTY."""

    def __init__(self, start):
        super().__init__(start)
        if not SSH:
            raise OSError("No standalone SSH endpoint")
        env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C"}
        if "SSH_AUTH_SOCK" in os.environ:
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        self.process = subprocess.Popen(
            SSH,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd="/",
            bufsize=0,
        )
        try:
            os.set_blocking(self.process.stdout.fileno(), False)
            self.process.stdin.write(b"start\n" if start else b"status\n")
        except OSError:
            self.close()
            raise

    def _read(self):
        return self.process.stdout.read(16384)

    def verify(self, value):
        self._write(self.dialog.submit(value))

    def _write(self, data):
        if self.process.stdin.write(data) != len(data):
            raise OSError

    def close(self):
        with suppress(OSError):
            self.process.stdin.close()
        self.process.stdout.close()
        try:
            self.process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=0.35)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1)
