"""Isolated owner-only Telegram adapter. No inbound TCP ports, bot or provider keys."""

import asyncio
import json
import os
import re
import time
from collections import deque
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient, errors, functions, types, utils

from . import account_desktop, avatars, lifecycle
from .account_login import client_for, locked_session, login
from .collector import verify_owner
from .collector.__main__ import remove_session
from .collector.telegram import Feed
from .home_reader import home_catalog, require_reauthentication
from .store import Store, _iso

_READS = frozenset(
    (
        functions.users.GetUsersRequest,
        functions.updates.GetStateRequest,
        functions.updates.GetDifferenceRequest,
        functions.updates.GetChannelDifferenceRequest,
        functions.help.GetConfigRequest,
        functions.messages.GetDialogsRequest,
        functions.messages.GetHistoryRequest,
        functions.messages.GetForumTopicsRequest,
        functions.channels.GetChannelsRequest,
        functions.messages.GetChatsRequest,
        functions.messages.GetPeerDialogsRequest,
        functions.PingRequest,
        functions.PingDelayDisconnectRequest,
    )
)


class ReadClient(TelegramClient):
    async def __call__(self, request, *args, **kwargs):
        if type(request) not in _READS and not (
            type(request) is functions.auth.ExportAuthorizationRequest
            and avatars.photo_dc.get() is not None
            and request.dc_id == avatars.photo_dc.get()
        ):
            raise PermissionError
        return await super().__call__(request, *args, **kwargs)

    async def end_session(self):
        # The only authorized mutation is explicit logout of this session.
        return await super().__call__(functions.auth.LogOutRequest())


@dataclass
class Peer:
    id: int
    input: object
    forum: bool
    topics_loaded: bool = False
    photo_id: int | None = None
    photo_dc: int | None = None


def describe(dialog, owner, *, legacy=False):
    entity = dialog.entity
    peer = utils.get_peer_id(entity)
    saved = peer == owner
    title = "Избранное" if saved else (utils.get_display_name(entity) or "Без имени")
    username = getattr(entity, "username", None) or ""
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", username):
        username = ""
    bot = bool(getattr(entity, "bot", False))
    forum = bool(getattr(entity, "forum", False))
    reason = None
    # Current installations identify their notification bot by its numeric ID.
    # An old catalog has no installed bot ID, so exclude bot dialogs there.
    if peer == 777000 or (legacy and bot):
        reason = "Служебный чат"
    elif getattr(entity, "noforwards", False):
        reason = "Защита содержимого"
    elif (
        isinstance(entity, (types.ChatForbidden, types.ChannelForbidden))
        or getattr(entity, "deleted", False)
        or getattr(entity, "left", False)
        or getattr(entity, "deactivated", False)
        or not dialog.input_entity
    ):
        reason = "Нет доступа к истории"
    kind = (
        "private"
        if peer > 0
        else "channel"
        if getattr(entity, "broadcast", False)
        else "group"
    )
    extra = {
        "archived": bool(dialog.archived),
        "saved": saved,
        "forum": forum,
        "bot": bot,
        "username": username,
    }
    return Peer(peer, dialog.input_entity, forum), (
        {"title": title[:256], "kind": kind},
        extra,
        reason,
    )


async def inventory(c, client, thumbnails=None):
    previews = {}
    peers = {}
    items = {}
    c.status("loading", 0)
    async for d in client.iter_dialogs(limit=None, ignore_migrated=True):
        peer, item = describe(d, c.owner, legacy=c.legacy_service)
        items[peer.id] = item
        sid = c.sid(peer.id)
        peers[sid] = peer
        photo = getattr(d.entity, "photo", None)
        if not item[2] and isinstance(photo, (types.ChatPhoto, types.UserProfilePhoto)):
            peer.photo_id = photo.photo_id
            peer.photo_dc = photo.dc_id
        # The dialog response already includes an optional stripped JPEG.
        # Keep at most 4 MiB compressed per active account, only in RAM.
        if (
            thumbnails is not None
            and not item[2]
            and len(previews) < 4096
            and (thumb := avatars.stripped(d.entity))
        ):
            previews[sid] = thumb
        if len(items) % 100 == 0:
            c.status("loading", len(items))
            with c.store._db() as db:
                c.check(db)
    c.publish(items)
    if thumbnails is not None:
        thumbnails.clear()
        thumbnails.update(previews)
    return peers


def record(m, peer):
    if not m.peer_id or utils.get_peer_id(m.peer_id) != peer.id or m.date is None:
        raise ValueError
    protected = bool(
        m.ttl_period or m.noforwards or getattr(m.media, "ttl_seconds", None)
    )
    skip = bool(m.action or protected)
    reply = m.reply_to
    rid = getattr(reply, "reply_to_msg_id", None)
    topic = None
    if peer.forum and isinstance(m.action, types.MessageActionTopicCreate):
        # A thread starts at the creation service message. It has no parent.
        topic = m.id
    elif peer.forum:
        topic = (
            (getattr(reply, "reply_to_top_id", None) or rid or 1)
            if getattr(reply, "forum_topic", False)
            else 1
        )
    url = None
    channel, kind = utils.resolve_id(peer.id)
    if kind == types.PeerChannel:
        url = f"https://t.me/c/{channel}/" + (f"{topic}/" if topic else "") + str(m.id)
    return {
        "message_id": m.id,
        # A legacy answer may depend on the presence of an empty service
        # marker. Never import new ones, or retain any protected content.
        **(
            {"empty_event": True}
            if m.action and not protected and not m.media and not m.message
            else {}
        ),
        "topic_id": topic,
        "permalink": url,
        "sent_at": _iso(m.date),
        "edited_at": _iso(m.edit_date) if m.edit_date else None,
        "media_kind": type(m.media).__name__ if m.media else None,
        "media_name": (getattr(m.file, "name", None) or "")[:300] if not skip else "",
        "text": (m.message or "") if not skip else "",
        "skip": skip,
        "sender_name": utils.get_display_name(m.sender)
        if m.sender and not skip
        else "",
        "reply_to_message_id": rid,
    }


async def pace_history(start):
    # Keep a conservative interval *between starts*. Network time and local
    # indexing count towards that interval. FloodWait still stops the account.
    await asyncio.sleep(max(0, 1.05 - (time.monotonic() - start)))


async def read_page(c, client, peer, sid):
    if c.sid(peer.id) != sid:
        raise PermissionError
    plan = c.plan(sid)
    if peer.forum and not peer.topics_loaded:
        topics = await Feed(client, c.owner).topics(peer.input)
        if not c.topics(sid, plan[0], sorted(topics, key=lambda t: t["id"])):
            return
        peer.topics_loaded = True
        plan = c.plan(sid)
    messages = await client.get_messages(peer.input, limit=100, offset_id=plan[1])
    rows = [record(m, peer) for m in messages]
    c.apply(sid, peer.id, plan, rows, len(rows) < 100)


class Reader:
    """One challenge per owner. The capability is derived from session + random tab."""

    def __init__(self, catalog, path):
        self.catalog = catalog
        self.thumbnails = {}
        self.photos = avatars.Photos()
        self.portrait = None
        self.path = path
        self.throttle = path.with_name("retry-after")
        self.attempts = deque(maxlen=5)
        self.claim = None
        self.matrix = None
        self.status = "loading" if path.is_file() else "idle"
        self.last_check = 0
        self.session = None
        self.lock = asyncio.Lock()
        self.reload = asyncio.Event()
        self.login = None
        self.desktop = None
        self.retry = float(self.throttle.read_text()) if self.throttle.exists() else 0
        self.last_refresh = 0

    def phase(self, status):
        if status not in ("ready", "loading"):
            self.thumbnails.clear()
            self.photos.clear()
            self.portrait = None
        self.status = status
        self.catalog.status(
            status
            if status
            in ("pairing", "loading", "ready", "limited", "offline", "revoked")
            else "idle",
            retry=self.retry if status == "limited" else None,
        )

    def show(self, matrix):
        # A second device learns only that the owner's QR is ready to scan.
        # Only the requesting session + tab may receive its short-lived pixels.
        if self.desktop is not None:
            if matrix:
                self.desktop.send("qr", matrix=matrix)
            else:
                self.desktop.send("clear")
        else:
            self.matrix = matrix
        self.phase("pairing" if matrix else "starting")

    def delay(self, seconds):
        self.retry = time.time() + seconds + 2
        self.throttle.write_text(str(self.retry))
        self.phase("limited")

    async def command(self, action, claim, *, desktop=None):
        async with self.lock:
            if not re.fullmatch("[a-f0-9]{64}", claim):
                raise PermissionError
            with self.catalog.store._db() as db:
                self.catalog.check(db, online=action not in ("cancel", "disconnect"))
            now = time.monotonic()
            if action == "disconnect":
                if self.login and not self.login.done():
                    return {"status": "busy"}
                return await self.disconnect()
            if self.path.is_file():
                if (
                    action == "refresh"
                    and now - self.last_refresh >= 30
                    and self.status != "loading"
                ):
                    self.reload.set()
                return {"status": self.status}
            if action == "begin":
                if self.login and not self.login.done():
                    if self.claim != claim or self.desktop is not desktop:
                        return {"status": "busy"}
                elif time.time() < self.retry or (
                    len(self.attempts) == 5 and now - self.attempts[0] < 300
                ):
                    return {"status": "limited"}
                else:
                    self.attempts.append(now)
                    self.claim = claim
                    self.desktop = desktop
                    self.status = "starting"
                    self.last_check = now
                    self.login = asyncio.create_task(self.authorize())
            elif self.claim != claim or self.desktop is not desktop:
                return {"status": "expired"}
            if action == "cancel":
                await self.cancel()
                return {"status": "idle"}
            self.last_check = now
            if self.matrix is not None:
                return {"status": "qr", "matrix": self.matrix}
            return {"status": self.status}

    async def cancel(self):
        if self.login and not self.login.done():
            self.login.cancel()
            with suppress(asyncio.CancelledError):
                await self.login
        self.matrix = self.claim = None
        if not self.path.exists():
            self.phase("idle")

    async def authorize(self):
        pending = self.path.with_name("pending.session")
        remove_session(pending)
        client = None
        verified = False
        try:
            client = client_for(pending)
            async with asyncio.timeout(315 if self.desktop else 195):
                await client.connect()
                await login(
                    client,
                    self.catalog.owner,
                    self.show,
                    desktop=self.desktop,
                )
                verified = True
                self.matrix = None
                with self.catalog.store._db() as db:
                    self.catalog.check(db)
                await client.disconnect()
                with self.catalog.store._db() as db:
                    self.catalog.check(db)
                os.replace(pending, self.path)
                self.phase("loading")
                self.session = asyncio.create_task(self.run())
        except errors.SessionPasswordNeededError:
            self.phase("two_factor")
        except errors.PasswordHashInvalidError:
            self.delay(300)
        except errors.FloodWaitError as exc:
            self.delay(exc.seconds)
        except PermissionError:
            self.phase("wrong_owner")
        except TimeoutError:
            self.phase("expired")
        except Exception:  # noqa: BLE001 - bound SDK failures, never log personal data
            self.phase("failed")
        finally:
            self.matrix = None
            if not self.path.is_file():
                if client:
                    if verified or client.is_connected():
                        with suppress(Exception):
                            async with asyncio.timeout(3):
                                if verified or await client.is_user_authorized():
                                    await client.log_out()
                    with suppress(Exception):
                        await client.disconnect()
                remove_session(pending)

    async def disconnect(self):
        self.thumbnails.clear()
        self.photos.clear()
        if self.session and not self.session.done():
            self.session.cancel()
            with suppress(asyncio.CancelledError):
                await self.session
        self.catalog.detach()
        remote = False
        self.matrix = self.claim = None
        if self.path.exists():
            client = None
            try:
                async with asyncio.timeout(5):
                    client = client_for(self.path, factory=ReadClient, updates=False)
                    await client.connect()
                    verify_owner(await client.get_me(), self.catalog.owner)
                    await client.end_session()
                    remote = True
            except Exception:  # noqa: BLE001 - report failure to revoke without leaking SDK errors
                remote = False
            finally:
                if client:
                    with suppress(Exception):
                        await client.disconnect()
                remove_session(self.path)
        self.phase("idle")
        return {"status": "idle" if remote else "local_only"}

    async def verify(self, client):
        async with asyncio.timeout(15):
            me = await client.get_me()
            if not me or me.id != self.catalog.owner or me.bot:
                raise errors.AuthKeyUnregisteredError(request=None)
        photo = getattr(me, "photo", None)
        portrait = (
            (photo.photo_id, photo.dc_id, avatars.stripped(me))
            if isinstance(photo, types.UserProfilePhoto)
            else None
        )
        if portrait != self.portrait:
            self.portrait = portrait
            self.install_portrait()
        self.next_verify = time.monotonic() + 90

    def install_portrait(self):
        self.photos.discard(avatars.PROFILE)
        self.thumbnails.pop(avatars.PROFILE, None)
        if self.portrait and self.photos.client:
            photo_id, dc_id, thumb = self.portrait
            self.photos.peers[avatars.PROFILE] = Peer(
                self.catalog.owner,
                types.InputPeerSelf(),
                False,
                photo_id=photo_id,
                photo_dc=dc_id,
            )
            if thumb:
                self.thumbnails[avatars.PROFILE] = thumb

    async def refresh_catalog(self, client):
        peers = await inventory(self.catalog, client, self.thumbnails)
        # A profile is not a chat. Never include it in collection or rely on
        # Saved Messages being present in the user's list of dialogs.
        self.photos.connect(client, peers.copy())
        self.install_portrait()
        return peers

    async def run(self):
        while self.path.is_file():
            if time.time() < self.retry:
                self.phase("limited")
                await asyncio.sleep(min(60, self.retry - time.time()))
                continue
            client = None
            try:
                client = client_for(self.path, factory=ReadClient, updates=False)
                async with asyncio.timeout(30):
                    await client.connect()
                    await self.verify(client)
                await self.sync(client)
            except (
                errors.UnauthorizedError,
                errors.AuthKeyDuplicatedError,
                errors.UserDeactivatedError,
            ):
                self.catalog.detach()
                self.phase("revoked")
                remove_session(self.path)
                return
            except errors.FloodWaitError as exc:
                self.delay(exc.seconds)
            except Exception:  # noqa: BLE001 - bound SDK failures, never log personal data
                self.phase("offline")
            finally:
                if client:
                    with suppress(Exception):
                        await client.disconnect()
            await asyncio.sleep(10)

    async def sync(self, client):
        failures = {}
        while True:
            self.reload.clear()
            self.last_refresh = time.monotonic()
            self.phase("loading")
            async with asyncio.timeout(300):
                peers = await self.refresh_catalog(client)
            self.phase("ready")
            while (
                not self.reload.is_set() and time.monotonic() - self.last_refresh < 900
            ):
                if time.monotonic() >= self.next_verify:
                    await self.verify(client)
                    if not self.catalog.renew():
                        break
                jobs = self.catalog.jobs()
                if not jobs or all(failures.get(s, 0) > time.monotonic() for s in jobs):
                    await asyncio.sleep(1)
                    continue
                for sid in jobs:
                    if sid not in peers or failures.get(sid, 0) > time.monotonic():
                        continue
                    started = time.monotonic()
                    try:
                        async with asyncio.timeout(60):
                            await read_page(self.catalog, client, peers[sid], sid)
                    except (
                        errors.FloodWaitError,
                        errors.UnauthorizedError,
                        errors.AuthKeyDuplicatedError,
                    ):
                        raise
                    except (
                        errors.ChannelPrivateError,
                        errors.ChatIdInvalidError,
                        errors.ChannelInvalidError,
                    ):
                        self.catalog.deny(sid)
                        self.thumbnails.pop(sid, None)
                        self.photos.discard(sid)
                    except (lifecycle.StaleCollection, KeyError):
                        continue
                    except Exception:  # noqa: BLE001 - bound SDK failures, never log personal data
                        failures[sid] = time.monotonic() + 120
                        with self.catalog.store._db(True) as db:
                            db.execute(
                                """UPDATE data_dialog SET error='Не удалось загрузить историю. Повторим автоматически.'
                                WHERE sid=? AND selection IS NOT NULL AND paused IS NULL""",
                                (sid,),
                            )
                    await pace_history(started)
                    if self.reload.is_set() or time.monotonic() >= self.next_verify:
                        break

    async def rpc(self, reader, writer):
        try:
            async with asyncio.timeout(9):
                action, claim = json.loads(await reader.readline())
                if action == "avatars":
                    result = {
                        "avatars": await avatars.images(
                            self.catalog, self.thumbnails, self.photos, claim
                        )
                    }
                else:
                    result = await self.command(action, claim)
                writer.write(json.dumps(result).encode() + b"\n")
                await writer.drain()
        except (TimeoutError, OSError, ValueError, TypeError, PermissionError):
            return
        finally:
            writer.close()

    async def serve(self, socket, *, private_desktop=False, desktop_socket=None):
        self.catalog.attach()
        remove_session(self.path.with_name("pending.session"))
        if self.path.is_file():
            self.session = asyncio.create_task(self.run())
        else:
            self.catalog.start_unlinked()
        socket.unlink(missing_ok=True)
        async with AsyncExitStack() as stack:
            if private_desktop:
                await stack.enter_async_context(
                    await account_desktop.serve(self, path=desktop_socket)
                )
            server = await asyncio.start_unix_server(self.rpc, path=socket, limit=16384)
            socket.chmod(0o600)
            async with server:
                await self.health()

    async def health(self):
        while True:
            await asyncio.sleep(4)
            if (
                self.login
                and self.desktop is None
                and not self.login.done()
                and time.monotonic() - self.last_check > 40
            ):
                async with self.lock:
                    if self.desktop is None and time.monotonic() - self.last_check > 40:
                        await self.cancel()
            try:
                self.phase(self.status)
            except PermissionError:
                async with self.lock:
                    await self.cancel()
                    await self.disconnect()
                return


def main():
    try:
        with locked_session() as path:
            c = home_catalog(
                Store("/db/assistant.sqlite3"),
                int(os.environ["ASSISTANT_OWNER_ID"]),
            )
            c.legacy_service = True
            require_reauthentication(c, path)
            asyncio.run(
                Reader(c, path).serve(Path("/link/reader.sock"), private_desktop=True)
            )
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - sanitize all startup errors
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
