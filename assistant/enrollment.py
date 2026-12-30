"""First login for a pristine, single-owner installation. Runs only in the reader."""

import asyncio
import os
import sqlite3
import time
from collections import deque
from contextlib import closing, suppress
from pathlib import Path

from telethon import errors

from .account_desktop import DesktopLink
from .account_login import client_for, scan
from .collector import verify_owner
from .collector.__main__ import remove_session
from .home_reader import home_catalog


def owner_id(path: Path):
    if not Path(path).exists():
        return None
    with closing(sqlite3.connect(path)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='local_owner'"
        ).fetchone():
            return None
        row = db.execute("SELECT owner FROM local_owner WHERE id=1").fetchone()
        if not row:
            raise PermissionError
        return row[0]


def profile_name(user):
    label = " ".join(
        text
        for text in (getattr(user, "first_name", ""), getattr(user, "last_name", ""))
        if text
    ).strip()
    handle = getattr(user, "username", None)
    if handle:
        label += " · @" + handle
    return (label.strip() or f"Аккаунт {user.id}")[:160]


class FirstOwner:
    """A closed connection cancels the login before approval. No user id comes from HTTP."""

    def __init__(self, store, path, factory=client_for):
        self.store = store
        self.path = path
        self.factory = factory
        self.complete = asyncio.Event()
        self.busy = False
        self.throttle = path.with_name("retry-after")
        self.attempts = deque(maxlen=5)

    async def serve(self, socket):
        with self.store._db() as db:
            if (
                self.path.exists()
                or db.execute("SELECT 1 FROM data_state WHERE connected").fetchone()
                or db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name IN ('home_installation','local_owner','mini_install')"
                ).fetchone()
                or db.execute("SELECT 1 FROM data_dialog LIMIT 1").fetchone()
            ):
                raise PermissionError
        remove_session(self.path.with_name("enroll.session"))
        if socket.is_socket():
            socket.unlink()
        server = await asyncio.start_unix_server(self.handle, path=socket, limit=1024)
        socket.chmod(0o600)
        return server

    async def handle(self, read, write):
        link = DesktopLink(read, write)
        active = False
        try:
            async with asyncio.timeout(6):
                command = await read.readline()
            if self.busy or self.complete.is_set():
                link.send("busy")
            elif command == b"status\n":
                link.send("idle")
            elif command == b"start\n":
                if (
                    self.throttle.exists()
                    and float(self.throttle.read_text()) > time.time()
                ) or (
                    len(self.attempts) == 5
                    and time.monotonic() - self.attempts[0] < 300
                ):
                    link.send("limited")
                else:
                    self.attempts.append(time.monotonic())
                    self.busy = active = True
                    link.send(await self.run(link))
            await write.drain()
        except (ValueError, OSError, TimeoutError):
            return
        finally:
            write.close()
            if active:
                self.busy = False
                if self.path.is_file():
                    self.complete.set()

    async def run(self, link):
        listening = asyncio.create_task(link.listen())
        login = asyncio.create_task(self.authorize(link))
        try:
            async with asyncio.timeout(320):
                done, _ = await asyncio.wait(
                    (login, listening), return_when=asyncio.FIRST_COMPLETED
                )
                if listening in done:
                    return "expired"
                await login
                return "connected"
        except (errors.FloodWaitError, errors.PasswordHashInvalidError) as error:
            self.throttle.write_text(
                str(time.time() + getattr(error, "seconds", 300) + 2)
            )
            return "limited"
        except PermissionError:
            return "wrong_owner"
        except TimeoutError:
            return "expired"
        except Exception:  # noqa: BLE001 - never forward an exception from Telegram
            return "failed"
        finally:
            listening.cancel()
            login.cancel()
            await asyncio.gather(login, listening, return_exceptions=True)

    async def authorize(self, link):
        pending = self.path.with_name("enroll.session")
        remove_session(pending)
        client = self.factory(pending)
        try:
            await client.connect()

            def show(matrix):
                if matrix:
                    link.send("qr", matrix=matrix)
                else:
                    link.send("clear")

            user = await scan(client, show, desktop=link)
            owner = getattr(user, "id", None)
            if type(owner) is not int or not 1 <= owner < 10**16:
                raise PermissionError
            verify_owner(user, owner)
            profile = await client.get_me()
            verify_owner(profile, owner)
            link.confirm_profile = asyncio.get_running_loop().create_future()
            link.send("profile", name=profile_name(profile))
            await link.writer.drain()
            async with asyncio.timeout(100):
                await link.confirm_profile
            verify_owner(await client.get_me(), owner)
            await client.disconnect()
            # A crash after binding requires a new login to the same account.
            # The regular reader never accepts an unbound pending session.
            catalog = home_catalog(self.store, owner, first_owner=True)
            catalog.status("loading")
            os.replace(pending, self.path)
        finally:
            if not self.path.exists():
                with suppress(Exception):
                    async with asyncio.timeout(4):
                        if await client.is_user_authorized():
                            await client.log_out()
                with suppress(Exception):
                    await client.disconnect()
                remove_session(pending)
