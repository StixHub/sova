"""Ephemeral Telegram previews. Only the current catalog can supply a photo location."""

import asyncio
import base64
import json
import time
from collections import OrderedDict, deque
from contextvars import ContextVar
from typing import Literal

from pydantic import Field

from .settings import Id, Input
from .store import _iso, _now

# The slash is deliberately outside the source ID alphabet. This target can
# only represent InputPeerSelf from the reader's verified Telegram session.
PROFILE = "profile/self"


class Batch(Input):
    small: bool = False
    source_ids: list[Id | Literal["profile/self"]] = Field(min_length=1, max_length=20)
    revision: str = Field(pattern=r"^[a-f0-9]{32,64}$")
    updated_at: str = Field(min_length=1, max_length=40)

    def matches(self, snapshot):
        return bool(
            snapshot
            and snapshot["linked"]
            and snapshot["status"] == "ready"
            and self.revision == snapshot["revision"]
            and self.updated_at == snapshot["updated_at"]
        )


def stripped(entity):
    data = getattr(getattr(entity, "photo", None), "stripped_thumb", None)
    if (
        isinstance(data, bytes)
        and 4 <= len(data) <= 1024
        and data[0] == 1
        and 0 < data[1] <= 64
        and 0 < data[2] <= 64
    ):
        return data


def _visible(catalog, batch):
    with catalog.store._db() as db:
        catalog.check(db)
        # Recheck access even for photos from a previous successful traversal.
        now = _iso(_now())
        ids = db.execute(
            """SELECT p.sid FROM account_peer p JOIN data_dialog d ON p.sid=d.sid
            JOIN account_state a JOIN account_access x
            WHERE a.linked=1 AND a.status='ready' AND a.revision=? AND a.updated=?
            AND x.valid_until>? AND d.blocked IS NULL AND d.expires>?
            AND p.sid IN (SELECT value FROM json_each(?))""",
            (batch.revision, batch.updated_at, now, now, json.dumps(batch.source_ids)),
        )
        result = [sid for (sid,) in ids]
        if (
            PROFILE in batch.source_ids
            and db.execute(
                """SELECT 1 FROM account_state a JOIN account_access x
            WHERE a.linked=1 AND a.status='ready' AND a.revision=? AND a.updated=?
            AND x.valid_until>?""",
                (batch.revision, batch.updated_at, now),
            ).fetchone()
        ):
            result.append(PROFILE)
        return result


# Telethon may need a DC-specific connection for the requested profile photo.
# Never accept a data center, peer, access hash, file reference or photo ID via RPC.
photo_dc = ContextVar("photo_dc", default=None)


class Photos:
    def __init__(self):
        self.client = None
        self.peers = {}
        self.cache = OrderedDict()
        self.pending = {}
        self.slots = asyncio.Semaphore(2)
        self.recent = deque(maxlen=80)
        self.retry_after = 0

    def clear(self):
        for task in self.pending.values():
            task.cancel()
        self.pending.clear()
        self.cache.clear()
        self.client = None
        self.peers = {}

    def connect(self, client, peers):
        self.clear()
        self.client = client
        self.peers = peers

    def discard(self, sid):
        if task := self.pending.pop(sid, None):
            task.cancel()
        self.cache.pop(sid, None)
        self.peers.pop(sid, None)

    async def download(self, sid, peer):
        from telethon import errors, types

        async with self.slots:
            now = time.monotonic()
            if now < self.retry_after or (
                len(self.recent) == self.recent.maxlen and now - self.recent[0] < 60
            ):
                return
            self.recent.append(now)
            loc = types.InputPeerPhotoFileLocation(
                peer=peer.input, photo_id=peer.photo_id, big=False
            )
            token = photo_dc.set(peer.photo_dc)
            image = None
            try:
                async with (
                    asyncio.timeout(3.5),
                    self.client.iter_download(
                        loc, dc_id=peer.photo_dc, limit=1, request_size=32768
                    ) as stream,
                ):
                    async for chunk in stream:
                        if (
                            len(chunk) <= 32768
                            and chunk.startswith(b"\xff\xd8\xff")
                            and chunk.endswith(b"\xff\xd9")
                        ):
                            image = bytes(chunk)
                        break
            except errors.FloodWaitError as exc:
                self.retry_after = max(self.retry_after, time.monotonic() + exc.seconds)
                return
            except Exception:  # noqa: BLE001 - optional images never interrupt account sync
                return
            finally:
                photo_dc.reset(token)
            if self.peers.get(sid) is peer:
                self.cache[sid] = image
                if len(self.cache) > 80:
                    self.cache.popitem(last=False)

    async def load(self, ids):
        tasks = []
        for sid in ids:
            peer = self.peers.get(sid)
            if not peer or not peer.photo_id or not peer.photo_dc:
                continue
            if sid in self.cache:
                self.cache.move_to_end(sid)
                continue
            if sid not in self.pending and len(self.pending) < 20:
                task = asyncio.create_task(self.download(sid, peer))
                self.pending[sid] = task
                task.add_done_callback(lambda t, key=sid: self.finished(key, t))
            if sid in self.pending:
                tasks.append(self.pending[sid])
        if tasks:
            await asyncio.wait(tasks, timeout=5)

    def finished(self, sid, task):
        if not task.cancelled():
            task.exception()
        if self.pending.get(sid) is task:
            del self.pending[sid]


async def images(catalog, thumbnails, photos, request):
    from telethon.utils import stripped_photo_to_jpg

    batch = Batch.model_validate(request)
    ids = _visible(catalog, batch)
    if ids and batch.small:
        await photos.load(ids)
        ids = _visible(catalog, batch)
    answer = {}
    for sid in ids:
        image = photos.cache.get(sid) if batch.small else None
        if not image and sid in thumbnails:
            image = stripped_photo_to_jpg(thumbnails[sid])
        if image:
            answer[sid] = base64.b64encode(image).decode("ascii")
    return answer
