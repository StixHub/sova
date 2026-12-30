"""Isolated Mac client and private reader. No live accounts or secrets."""

import asyncio
import json
import stat
import tempfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors, functions, types
from test_account_sync import client, user
from test_account_sync import linked as linked  # noqa: PLC0414
from test_study_sync import study as study  # noqa: PLC0414

from assistant import account_api, account_sync


def parameters(index):
    return types.account.Password(
        new_algo=None,
        new_secure_algo=None,
        secure_random=b"not-part-of-request",
        current_algo=types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow(
            b"1" * 24, b"2" * 24, 3, b"3" * 256
        ),
        srp_B=b"4" * 256,
        srp_id=-200 - index,
        hint="NEVER-EXPOSE",
        email_unconfirmed_pattern="private@example.invalid",
        has_password=True,
    )


class Telegram:
    def __init__(self):
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()
        self.scan = asyncio.Event()
        self.owner = types.User(id=42, bot=False)
        self.get_me = AsyncMock(return_value=self.owner)
        self.log_out = AsyncMock()
        self.is_user_authorized = AsyncMock(return_value=False)
        self.attempts = []
        self.failure = []
        self.reads = 0
        self.factor = True

    def is_connected(self):
        return True

    async def qr_login(self):
        async def wait(**opts):
            await self.scan.wait()
            if self.factor:
                raise errors.SessionPasswordNeededError(request=None)
            return self.owner

        return SimpleNamespace(
            url="tg://login?token=testing",
            wait=wait,
            expires=datetime.now(UTC) + timedelta(seconds=30),
        )

    async def __call__(self, request):
        if isinstance(request, functions.account.GetPasswordRequest):
            self.reads += 1
            return parameters(self.reads)
        assert isinstance(request, functions.auth.CheckPasswordRequest)
        self.attempts.append(request.password)
        if self.failure:
            raise self.failure.pop(0)(request=None)
        return types.auth.Authorization(user=self.owner)


async def until(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def isolated(linked, monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        root = Path(work)
        path = root / "owner.session"
        link = root / "api"
        link.mkdir()
        tg = Telegram()
        read = client(user(77, username="DesignOffice"))
        read.get_me = AsyncMock(return_value=tg.owner)
        read.connect = AsyncMock()
        read.disconnect = AsyncMock()
        read.end_session = AsyncMock()

        def create(name, **options):
            if name == path:
                assert options == {"factory": account_sync.ReadClient, "updates": False}
                return read
            name.touch()
            return tg

        monkeypatch.setattr(account_sync, "client_for", create)
        socket = link / "reader.sock"
        monkeypatch.setattr(account_api, "SOCKET", str(socket))
        svc = account_sync.Reader(linked, path)
        worker = asyncio.create_task(svc.serve(socket, private_desktop=True))
        try:
            await until(socket.exists)
            yield svc, tg, root / "desktop.sock"
        finally:
            await svc.cancel()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if svc.session:
                svc.session.cancel()
                await asyncio.gather(svc.session, return_exceptions=True)


async def receive(reader):
    msg = await asyncio.wait_for(reader.readline(), timeout=4)
    assert b"private@example" not in msg and b"NEVER-EXPOSE" not in msg
    assert b"not-part-of-request" not in msg and b"tg://login" not in msg
    if msg == b'{"status": "clear"}\n':
        return await receive(reader)
    return json.loads(msg)


async def pair(socket, tg):
    reader, writer = await asyncio.open_unix_connection(socket)
    writer.write(b"start\n")
    qr = await receive(reader)
    assert qr["status"] == "qr" and qr["matrix"]
    tg.scan.set()
    return reader, writer


@pytest.mark.asyncio
async def test_real_private_socket_to_read_only_catalog(linked, monkeypatch):
    async with isolated(linked, monkeypatch) as (svc, tg, socket):
        assert socket.is_socket() and stat.S_IMODE(socket.stat().st_mode) == 0o600
        rd, wr = await asyncio.open_unix_connection(socket)
        wr.write(b"status\n")
        assert await receive(rd) == {"status": "idle"}
        assert not tg.connect.await_count
        wr.close()
        reader, writer = await pair(socket, tg)
        challenge = await receive(reader)
        assert challenge["status"] == "verify"
        assert not svc.matrix and not svc.path.exists()
        assert await account_api.rpc("begin", "c" * 64) == {"status": "busy"}
        assert await account_api.rpc("check", svc.claim) == {"status": "expired"}
        assert await account_api.rpc("cancel", svc.claim) == {"status": "expired"}
        assert await account_api.rpc("disconnect", "a" * 64) == {"status": "busy"}
        from telethon import password

        from desktop.client import confirm

        def local_only(request, value):
            assert value == "LOCAL-ONLY-TEST" and request.srp_id == -201
            assert (
                request.srp_B == b"4" * 256 and request.current_algo.salt1 == b"1" * 24
            )
            return types.InputCheckPasswordSRP(request.srp_id, b"X" * 256, b"Y" * 32)

        monkeypatch.setattr(password, "compute_check", local_only)
        frame = confirm(challenge, "LOCAL-ONLY-TEST")
        assert b"LOCAL-ONLY-TEST" not in frame
        writer.write(frame)
        assert await receive(reader) == {"status": "connected"}
        await until(lambda: svc.status == "ready")
        assert svc.path.is_file() and len(tg.attempts) == 1
        assert tg.attempts[0] == types.InputCheckPasswordSRP(
            -201, b"X" * 256, b"Y" * 32
        )
        assert tg.get_me.await_count == 1
        assert len(linked.store.catalog()) == 3 and not linked.jobs()
        assert await account_api.rpc("disconnect", "a" * 64) == {"status": "idle"}
        assert not svc.path.exists() and len(linked.store.catalog()) == 2
        writer.close()


@pytest.mark.asyncio
async def test_web_stops_without_requesting_a_challenge(linked, monkeypatch):
    async with isolated(linked, monkeypatch) as (svc, tg, socket):
        tab = "a" * 64
        await account_api.rpc("begin", tab)
        await until(lambda: svc.matrix)
        rd, wr = await asyncio.open_unix_connection(socket)
        wr.write(b"start\n")
        assert await receive(rd) == {"status": "busy"}
        wr.close()
        tg.scan.set()
        await until(lambda: svc.login.done())
        assert await account_api.rpc("check", tab) == {"status": "two_factor"}
        assert not tg.attempts and not tg.reads and not svc.path.exists()
        assert not svc.path.with_name("pending.session").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["malformed", "disconnect", "extra", "too_big", "early"]
)
async def test_abort_discards_pending_session(linked, monkeypatch, operation):
    async with isolated(linked, monkeypatch) as (svc, tg, socket):
        if operation == "early":
            reader, writer = await asyncio.open_unix_connection(socket)
            writer.write(b"start\n")
            await receive(reader)
        else:
            reader, writer = await pair(socket, tg)
            assert (await receive(reader))["status"] == "verify"
        if operation == "disconnect":
            writer.close()
        elif operation == "too_big":
            writer.write(b"a" * 2000 + b"\n")
        elif operation == "extra":
            writer.write(b'{"A":"X","M1":"Y","password":"NO"}\n')
        else:
            writer.write(b'{"password":"NO"}\n')
        await until(lambda: svc.login is not None and svc.login.done())
        assert not tg.attempts and not svc.path.exists()
        assert not svc.path.with_name("pending.session").exists()
        writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mismatch", "fresh", "limit", "no_2fa", "expired"])
async def test_owner_checks_and_bounded_attempts(linked, monkeypatch, kind):
    async with isolated(linked, monkeypatch) as (svc, tg, socket):
        if kind == "mismatch":
            tg.owner = types.User(id=43)
        if kind in ("fresh", "limit"):
            tg.failure = [errors.PasswordHashInvalidError] * (
                1 if kind == "fresh" else 3
            )
        if kind == "expired":
            tg.failure = [errors.SrpIdInvalidError]
        if kind == "no_2fa":
            tg.factor = False
        reader, writer = await pair(socket, tg)
        n = 0
        while (item := await receive(reader))["status"] == "verify":
            assert item["retry"] == (n > 0) and n < 3
            writer.write(
                json.dumps({"A": "22" * 256, "M1": "33" * 32}).encode() + b"\n"
            )
            n += 1
        assert n == len(tg.attempts)
        if kind == "mismatch":
            assert item == {"status": "wrong_owner"}
            assert not svc.path.exists() and tg.log_out.await_count == 1
        elif kind == "limit":
            assert item == {"status": "limited"} and n == 3 and not svc.path.exists()
            assert await account_api.rpc("begin", "b" * 64) == {"status": "limited"}
        elif kind == "expired":
            assert item == {"status": "expired"} and not svc.path.exists()
        else:
            assert item == {"status": "connected"} and svc.path.exists()
            assert [x.srp_id for x in tg.attempts] == (
                [-201, -202] if kind == "fresh" else []
            )
        writer.close()


def example():
    from assistant.account_desktop import challenge

    return {"status": "verify", "challenge": challenge(parameters(1)), "retry": False}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("salt1", "zz"),
        ("salt2", "0" * 999),
        ("p", "00" * 257),
        ("g", True),
        ("g", 1),
        ("B", "00" * 260),
        ("id", 1 << 64),
        ("hint", "forbidden"),
    ],
)
def test_bad_challenges_never_reach_the_library(key, value, monkeypatch):
    from telethon import password

    from desktop.client import confirm

    monkeypatch.setattr(
        password, "compute_check", lambda *_: pytest.fail("invalid frame")
    )
    frame = example()
    frame["challenge"][key] = value
    with pytest.raises(ValueError):
        confirm(frame, "unused")


def test_only_a_started_desktop_login_can_offer_verification():
    from desktop.client import Dialog

    for start in [False, True]:
        flow = Dialog(start)
        with pytest.raises(ValueError):
            flow.accept(example())
        with pytest.raises(ValueError):
            flow.submit("never")
    matrix = ["01" * 18] * 36
    qr = {"status": "qr", "matrix": matrix}
    with pytest.raises(ValueError):
        Dialog(False).accept(qr)
    flow = Dialog(True)
    flow.accept(qr)
    flow.accept({"status": "clear"})
    flow.accept(example())
    assert flow.status == "verify"
    with pytest.raises(ValueError):
        flow.accept(example())
    with pytest.raises(ValueError):
        flow.accept(qr)


@pytest.mark.parametrize(
    "event",
    [
        {"status": "verify", "challenge": {}, "retry": True},
        {"status": "qr", "matrix": ["A" * 28] * 28},
        {"status": "qr", "matrix": ["0" * 27] * 28},
        {"status": "qr", "matrix": ["0" * 400] * 400},
        {"status": "url", "url": "https://example.invalid"},
        {"status": "connected", "message": "unexpected"},
        {"status": "idle"},
    ],
)
def test_unexpected_peer_reply_is_rejected(event):
    from desktop.client import Dialog

    with pytest.raises(ValueError):
        Dialog(True).accept(event)


@pytest.mark.asyncio
async def test_mac_process_bridge_with_synthetic_reader(linked, monkeypatch):
    """Real pipe/Unix socket framing, with neither SSH nor real credentials."""
    import sys

    from telethon import password

    from desktop import client as mac

    async def next_screen(conn):
        async with asyncio.timeout(8):
            while True:
                event = conn.poll()
                if event:
                    return event["status"]
                await asyncio.sleep(0.01)

    async with isolated(linked, monkeypatch) as (service, tg, socket):
        # Give the isolated child the package location without forwarding arbitrary env.
        monkeypatch.setattr(
            mac,
            "SSH",
            (
                sys.executable,
                "-B",
                "-c",
                (
                    "import sys; sys.path.insert(0,sys.argv[2]); "
                    "from assistant import account_desktop as a; a.SOCKET = sys.argv[1]; a.bridge()"
                ),
                str(socket),
                str(Path(__file__).resolve().parents[1]),
            ),
        )
        monkeypatch.setattr(
            password,
            "compute_check",
            lambda req, value: types.InputCheckPasswordSRP(
                req.srp_id, b"X" * 256, b"Y" * 32
            ),
        )
        conn = mac.Connection(False)
        try:
            assert await next_screen(conn) == "idle"
        finally:
            conn.close()
        conn = mac.Connection(True)
        try:
            assert await next_screen(conn) == "qr"
            tg.scan.set()
            assert await next_screen(conn) == "clear"
            assert await next_screen(conn) == "verify"
            conn.verify("LOCAL-ONLY-TEST")
            assert await next_screen(conn) == "connected"
            await until(lambda: service.status == "ready")
        finally:
            conn.close()
        assert len(tg.attempts) == 1
        conn = mac.Connection(False)
        try:
            assert await next_screen(conn) == "connected"
        finally:
            conn.close()
