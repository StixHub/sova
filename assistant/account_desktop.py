"""Private control channel for the owner's browser and desktop clients.

Only the reader mounts /account. The private server uses an SSH entry point
under its own uid. A local Docker installation shares the control socket with
the loopback web client. The bot has access to neither socket nor session.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import selectors
import socket
from contextlib import suppress
from pathlib import Path

from telethon import errors, functions, types

SOCKET = Path("/account/desktop.sock")
ALGORITHM = types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow


def challenge(params):
    # No account hint, email, recovery data or other Telegram fields cross the link.
    algo = params.current_algo
    if (
        not params.has_password
        or type(algo) is not ALGORITHM
        or not 1 <= len(algo.salt1) <= 128
        or not 1 <= len(algo.salt2) <= 128
        or len(algo.p) != 256
        or not 1 <= len(params.srp_B) <= 256
        or type(params.srp_id) is not int
    ):
        raise ValueError
    return {
        "salt1": algo.salt1.hex(),
        "salt2": algo.salt2.hex(),
        "g": algo.g,
        "p": algo.p.hex(),
        "B": params.srp_B.hex(),
        "id": params.srp_id,
    }


class DesktopLink:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.pending = None
        self.confirm_profile = None
        self.claim = secrets.token_hex(32)

    def send(self, status, **body):
        self.writer.write(json.dumps({"status": status, **body}).encode() + b"\n")

    async def listen(self):
        while line := await self.reader.readline():
            reply = json.loads(line)
            if self.confirm_profile is not None:
                if line != b'{"accept":true}\n' or self.confirm_profile.done():
                    raise ValueError
                self.confirm_profile.set_result(True)
                continue
            if (
                self.pending is None
                or self.pending.done()
                or type(reply) is not dict
                or reply.keys() != {"A", "M1"}
                or not re.fullmatch("[0-9a-f]{512}", reply["A"])
                or not re.fullmatch("[0-9a-f]{64}", reply["M1"])
            ):
                raise ValueError
            self.pending.set_result(reply)

    async def verify(self, client):
        async with asyncio.timeout(120):
            for attempt in range(3):
                params = await client(functions.account.GetPasswordRequest())
                self.pending = asyncio.get_running_loop().create_future()
                try:
                    self.send(
                        "verify", retry=bool(attempt), challenge=challenge(params)
                    )
                    await self.writer.drain()
                    reply = await self.pending
                finally:
                    self.pending = None
                check = types.InputCheckPasswordSRP(
                    params.srp_id, bytes.fromhex(reply["A"]), bytes.fromhex(reply["M1"])
                )
                try:
                    auth = await client(functions.auth.CheckPasswordRequest(check))
                except errors.PasswordHashInvalidError:
                    continue
                except (errors.SrpIdInvalidError, errors.SrpPasswordChangedError):
                    raise TimeoutError from None
                if type(auth) is not types.auth.Authorization:
                    raise PermissionError
                return auth.user
        raise errors.PasswordHashInvalidError(request=None)

    async def handle(self, service):
        listening = None
        started = False
        try:
            async with asyncio.timeout(6):
                first = await self.reader.readline()
            if first == b"status\n":
                with service.catalog.store._db() as db:
                    service.catalog.check(db)
                if service.path.is_file():
                    self.send("connected")
                elif service.login and not service.login.done():
                    self.send("busy")
                else:
                    self.send("idle")
            elif first == b"start\n":
                result = await service.command("begin", self.claim, desktop=self)
                if service.desktop is not self:
                    self.send(
                        "connected" if service.path.is_file() else result["status"]
                    )
                else:
                    started = True
                    login = service.login
                    listening = asyncio.create_task(self.listen())
                    done, _ = await asyncio.wait(
                        (login, listening), return_when=asyncio.FIRST_COMPLETED
                    )
                    if listening in done:
                        return
                    await login
                    self.send("connected" if service.path.is_file() else service.status)
            await self.writer.drain()
        except (OSError, TimeoutError, ValueError, PermissionError):
            return
        finally:
            if listening:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)
            if started:
                async with service.lock:
                    if service.desktop is self:
                        if not service.login.done():
                            await service.cancel()
                        service.desktop = None
            self.writer.close()


async def serve(service, *, path=None):
    path = path or service.path.with_name("desktop.sock")
    if path.is_socket():
        path.unlink(missing_ok=True)

    async def accept(reader, writer):
        await DesktopLink(reader, writer).handle(service)

    server = await asyncio.start_unix_server(accept, path=path, limit=1024)
    path.chmod(0o600)
    return server


def bridge():
    """Only invoked by the owner's SSH session. No arguments, shell or TTY."""
    if os.isatty(0) or os.isatty(1):
        raise PermissionError
    with socket.socket(socket.AF_UNIX) as link, selectors.DefaultSelector() as sel:
        link.settimeout(8)
        link.connect(str(SOCKET))
        sel.register(0, selectors.EVENT_READ)
        sel.register(link, selectors.EVENT_READ)
        while events := sel.select(210):
            for key, _ in events:
                chunk = os.read(key.fd, 16384)
                if not chunk:
                    return
                if key.fd == 0:
                    link.sendall(chunk)
                else:
                    while chunk:
                        chunk = chunk[os.write(1, chunk) :]


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    with suppress(OSError, ValueError):
        bridge()
        raise SystemExit(0)
    raise SystemExit(1)
