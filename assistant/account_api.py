"""The authenticated API only sees short-lived QR images, thumbnails and status codes."""

import asyncio
import hashlib
import json
from typing import Literal

from fastapi import Request
from pydantic import Field

from . import account_catalog, avatars
from .settings import Input

SOCKET = "/socket/account/reader.sock"


class Tab(Input):
    tab: str = Field(pattern="^[0-9a-f]{32}$")


async def rpc(action, claim):
    async with asyncio.timeout(10):
        reader, writer = await asyncio.open_unix_connection(
            SOCKET, limit=1048576 if action == "avatars" else 16384
        )
        try:
            writer.write(
                json.dumps([action, claim], ensure_ascii=False).encode() + b"\n"
            )
            await writer.drain()
            reply = json.loads(await reader.readline())
            if action == "avatars":
                return {
                    k: v
                    for k, v in reply["avatars"].items()
                    if k in claim["source_ids"]
                    and isinstance(v, str)
                    and v.startswith("/9j/")
                    and len(v) <= 43700
                }
            status = reply["status"]
            if status == "qr" and action in ("begin", "check"):
                matrix = reply["matrix"]
                if 24 <= len(matrix) <= 100 and all(
                    isinstance(line, str)
                    and len(line) == len(matrix)
                    and set(line) <= {"0", "1"}
                    for line in matrix
                ):
                    return {"status": status, "matrix": matrix}
            if status in {
                "idle",
                "loading",
                "ready",
                "limited",
                "two_factor",
                "wrong_owner",
                "local_only",
                "revoked",
                "starting",
                "expired",
                "failed",
                "busy",
                "offline",
            }:
                return {"status": status}
            raise ValueError
        finally:
            writer.close()


def mount(app, store, *, home=False):
    @app.post("/api/avatars")
    async def thumbnails(data: avatars.Batch):
        if not data.matches(account_catalog.snapshot(store)):
            return {}
        try:
            result = await rpc("avatars", data.model_dump(exclude_defaults=True))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}
        return result if data.matches(account_catalog.snapshot(store)) else {}

    @app.post("/api/account/{action}")
    async def account(
        action: Literal["begin", "check", "cancel", "refresh", "disconnect"],
        data: Tab,
        request: Request,
    ):
        if store.demo or not account_catalog.snapshot(store):
            raise PermissionError
        cookies = request.headers.getlist("cookie")
        if home:
            if (
                action not in ("refresh", "disconnect")
                or not request.state.browser_token
            ):
                raise PermissionError
            cookies = [request.state.browser_token]
        if not cookies:
            raise PermissionError
        claim = hashlib.sha256(json.dumps([cookies, data.tab]).encode()).hexdigest()
        try:
            return await rpc(action, claim)
        except (OSError, ValueError, TypeError, KeyError):
            return {"status": "offline"}
