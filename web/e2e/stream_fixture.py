"""Private, synthetic direct reader + proxy fixture. The browser controls SSE progress."""

import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import httpx
from telethon import types

from assistant import study_writer
from assistant.account_sync import Peer, record
from assistant.api import create_app
from assistant.home_reader import home_catalog
from assistant.store import Store


def event(content, finish=None):
    reply = {
        "model": study_writer.MODEL,
        "choices": [{"delta": {"content": content}, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(reply, ensure_ascii=False) + "\n\n").encode()


class Controlled(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield event(
            '{"items":[{"refs":[1],"anchors":["отчёт"],"text":"**Завтра** сдаём отчёт по пра'
        )
        async with asyncio.timeout(12):
            while not Path("received").exists():
                await asyncio.sleep(0.035)
        yield event('ктике."}]}', "stop")
        yield b"data: [DONE]\n\n"


def stream_app(cfg):
    site = os.getenv("TEST_SITE") == "1"
    catalog = home_catalog(Store(cfg.db_path), 42, first_owner=site)
    peer = Peer(-1000000000123, types.InputPeerChannel(123, 1), False)
    sid = catalog.sid(peer.id)
    catalog.publish(
        {
            peer.id: (
                {"title": "Практика", "kind": "group"},
                {
                    "forum": False,
                    "archived": False,
                    "saved": False,
                    "bot": False,
                    "username": "",
                },
                None,
            )
        }
    )
    today = datetime.now(UTC)
    catalog.store.select(
        {
            "dialog_id": sid,
            "topic_ids": [],
            "since": (today - timedelta(days=7)).date().isoformat(),
        }
    )
    m = types.Message(
        id=7,
        peer_id=types.PeerChannel(123),
        date=today,
        message="Завтра сдаём отчёт по практике.",
    )
    catalog.apply(sid, peer.id, catalog.plan(sid), [record(m, peer)], True)

    async def respond(request):
        body = json.loads(request.content)
        if body.get("stream"):
            Path("received").unlink(missing_ok=True)
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=Controlled()
            )
        return httpx.Response(
            200,
            json={
                "model": study_writer.MODEL,
                "choices": [
                    {
                        "message": {"content": '{"items":[],"searches":["отчёт"]}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    cfg = replace(cfg, study_proxy="https://synthetic.invalid/v1")
    meter = None
    if site:
        from assistant import home_usage
        from assistant.local_settings import ActiveModel, Bot, Options

        model = ActiveModel(
            url=cfg.study_proxy,
            name=study_writer.MODEL,
            effort=study_writer.EFFORT,
            questions=True,
            digests=True,
            background="off",
            daily=50,
            background_daily=10,
            secret="2" * 32,
        )
        options = Options(
            app="1" * 32,
            step="ready",
            model=model,
            bot=Bot(id=1234567, username="ExampleBot", secret="3" * 32),
        )
        cfg = replace(cfg, installation=options)
        path = Path("meter.sqlite3").resolve()
        meter = home_usage.Meter(model, path)
        home_usage.status = partial(home_usage.status, path=path)
        for role in ("writer", "review", "scheduler"):
            home_usage.pulse(path.with_name(role + ".live"), options.revision)
    app = create_app(cfg)
    study_writer.SOCKET = "sova-test.sock"
    writer = study_writer.Service(
        cfg.study_proxy,
        "fixture",
        httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        meter=meter,
    )

    async def startup():
        app.state.server = await asyncio.start_unix_server(
            writer.handle, path=study_writer.SOCKET
        )

    async def shutdown():
        app.state.server.close()
        await app.state.server.wait_closed()
        await writer.client.aclose()

    app.router.add_event_handler("startup", startup)
    app.router.add_event_handler("shutdown", shutdown)
    return app
