"""The private, operator-launched website has no Telegram bot dependency."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_desktop import example

from desktop.client import Dialog

TAB = "a" * 64
OTHER = "b" * 64
QR = {"status": "qr", "matrix": ["0101" * 8] * 32}


class Pipe:
    def __init__(self, start):
        self.open = True
        self.dialog = Dialog(start)
        self.events = []
        self.sent = []

    def poll(self):
        if not self.events:
            return None
        e = self.events.pop(0)
        self.dialog.accept(e)
        return e

    def write_proof(self, proof):
        assert self.dialog.status == "verify"
        self.sent.append(proof)
        self.dialog.status = "verifying"
        self.dialog.event = None
        self.dialog.attempts += 1

    def close(self):
        self.open = False


@pytest.fixture
def site():
    from connector.control import Site

    pipes = []
    now = [1000]

    def channel(start):
        pipes.append(Pipe(start))
        return pipes[-1]

    s = Site(channel, clock=lambda: now[0])
    return s, pipes, now


def test_trusted_local_launch_is_single_use_expires_and_is_not_a_telegram_login(site):
    s, pipes, now = site
    grant = s.new_launch()
    assert len(grant) >= 43
    assert s.call(TAB, "begin", {})[0] == 401
    assert s.call(TAB, "claim", {"grant": "x" * 43})[0] == 403
    assert not pipes
    with ThreadPoolExecutor(4) as pool:
        assert (
            sum(
                pool.map(
                    lambda i: s.call(str(i) * 64, "claim", {"grant": grant})[0] == 200,
                    range(4),
                )
            )
            == 1
        )
    assert s.call(TAB, "claim", {"grant": grant})[0] == 403
    grant = s.new_launch()
    now[0] += 301
    assert s.call(TAB, "claim", {"grant": grant})[0] == 403
    assert not pipes


def claim(site):
    s, _, _ = site
    assert s.call(TAB, "claim", {"grant": s.new_launch()}) == (200, {"active": True})
    assert s.call(TAB, "check", {}) == (200, {"active": True})
    return site


def test_login_is_explicit_tab_bound_and_has_no_raw_credential_endpoint(site):
    s, pipes, now = claim(site)
    assert not pipes
    assert s.call(TAB, "begin", {"password": "bad"})[0] == 400
    assert s.call(TAB, "password", {})[0] == 404
    assert not pipes
    start = s.call(TAB, "begin", {})[1]
    flow = start["flow"]
    assert start["status"] == "starting"
    assert s.call(TAB, "begin", {})[0] == 409
    assert len(pipes) == 1
    pipe = pipes[0]
    pipe.events.append(QR)
    assert s.call(OTHER, "poll", {"flow": flow})[0] == 401
    assert s.call(TAB, "poll", {"flow": "f" * 32})[0] == 409
    assert s.call(TAB, "poll", {"flow": flow})[1]["matrix"] == QR["matrix"]
    now[0] += 23
    assert "matrix" not in s.call(TAB, "poll", {"flow": flow})[1]
    pipe.events.extend([{"status": "clear"}, example()])
    event = s.call(TAB, "poll", {"flow": flow})[1]
    assert event["status"] == "verify" and "matrix" not in event
    assert set(event["challenge"]) == {"salt1", "salt2", "g", "B", "p"}
    proof = {
        "flow": flow,
        "attempt": event["attempt"],
        "A": "11" * 256,
        "M1": "22" * 32,
    }
    for bad in (
        {"password": "NO"},
        {"otp": 1},
        {"A": "01"},
        {"M1": "3" * 65},
        {"attempt": "0" * 32},
    ):
        assert s.call(TAB, "confirm", proof | bad)[0] in (400, 409)
    assert not pipe.sent
    assert s.call(TAB, "confirm", proof)[1]["status"] == "verifying"
    assert s.call(TAB, "confirm", proof)[0] == 409
    assert [json.loads(p) for p in pipe.sent] == [{"A": "11" * 256, "M1": "22" * 32}]
    pipe.events.append(example() | {"retry": True})
    again = s.call(TAB, "poll", {"flow": flow})[1]
    assert again["retry"] and again["attempt"] != event["attempt"]
    assert s.call(TAB, "confirm", proof)[0] == 409
    assert s.call(TAB, "confirm", proof | {"attempt": again["attempt"]})[0] == 200
    pipe.events.append({"status": "connected"})
    assert s.call(TAB, "poll", {"flow": flow})[1] == {"status": "connected"}
    assert not pipe.open
    assert s.call(TAB, "poll", {"flow": flow})[1] == {"status": "connected"}
    assert s.call(TAB, "logout", {})[0] == 200
    assert s.call(TAB, "begin", {})[0] == 401


@pytest.mark.parametrize(
    "reason",
    [
        "timeout",
        "close",
        "cancel",
        "broken",
        "expired",
        "mismatch",
        "session-timeout",
        "retry",
    ],
)
def test_failed_flow_stops_only_its_own_channel(site, reason):
    s, pipes, now = claim(site)
    data = {"flow": s.call(TAB, "begin", {})[1]["flow"]}
    pipe = pipes[0]
    assert s.call(OTHER, "cancel", data)[0] == 401
    if reason == "timeout":
        now[0] += 31
        s.sweep()
    elif reason == "close":
        s.close()
    elif reason == "cancel":
        assert s.call(TAB, "cancel", data)[0] == 200
    elif reason == "session-timeout":
        now[0] += 3601
        assert s.call(TAB, "poll", data)[0] == 401
    elif reason == "retry":
        s.call(TAB, "cancel", data)
        second = s.call(TAB, "begin", {})[1]
        assert second["flow"] != data["flow"]
        assert s.call(TAB, "cancel", data)[0] == 409
        assert pipes[1].open
    else:
        evt = {
            "broken": example(),
            "expired": {"status": "expired"},
            "mismatch": {"status": "wrong_owner"},
        }[reason]
        pipe.events.append(evt)
        res = s.call(TAB, "poll", data)
        assert res[1]["status"] == ("offline" if reason == "broken" else evt["status"])
    assert not pipe.open


def test_strange_tab_and_out_of_sequence_payloads_are_rejected(site):
    s, pipes, _ = claim(site)
    for value in ("", None, 0, False, "f" * 65, "f" * 63 + chr(0), "q" * 64):
        assert s.call(value, "check", {})[0] in (400, 401, 403)
    for body in ([], None, True, 0, '{"password":"..."}', {"flow": []}, {"flow": 1}):
        assert s.call(TAB, "confirm", body)[0] in (400, 409)
    assert not pipes


def test_confirm_does_not_echo_when_channel_drops(site):
    s, pipes, _ = claim(site)
    flow = s.call(TAB, "begin", {})[1]["flow"]
    pipe = pipes[0]
    pipe.events.extend([QR, {"status": "clear"}, example()])
    attempt = s.call(TAB, "poll", {"flow": flow})[1]["attempt"]

    def broken(proof):
        raise OSError("sensitive data")

    pipe.write_proof = broken
    assert s.call(
        TAB,
        "confirm",
        {"flow": flow, "attempt": attempt, "A": "aa" * 256, "M1": "bb" * 32},
    )[1] == {"status": "offline"}
    assert not pipe.open and not pipe.sent


def test_web_channel_cannot_write_early_arbitrary_or_duplicate_frames():
    import io
    from types import SimpleNamespace

    from desktop.client import Connection

    conn = object.__new__(Connection)
    conn.dialog = Dialog(True)
    conn.process = SimpleNamespace(stdin=io.BytesIO())
    payload = json.dumps({"A": "44" * 256, "M1": "22" * 32}).encode() + b"\n"
    with pytest.raises(ValueError):
        conn.write_proof(payload)
    for event in (QR, {"status": "clear"}, example()):
        conn.dialog.accept(event)
    for bad in (
        b"password\n",
        payload + payload,
        payload.replace(b"}", b',"otp":"no"}'),
    ):
        with pytest.raises(ValueError):
            conn.write_proof(bad)
    assert not conn.process.stdin.getvalue()
    conn.write_proof(payload)
    assert conn.process.stdin.getvalue() == payload
    assert conn.dialog.status == "verifying" and conn.dialog.event is None
    with pytest.raises(ValueError):
        conn.write_proof(payload)
