"""External fixtures copied exclusively into the private Docker acceptance run.

Telethon and the outbound HTTP transports are replaced before importing Sova.
The production composition has no injectable test mode or test entry point.
"""

import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace


def install():
    import httpx
    import telethon
    from telethon import types

    owner = types.User(id=42, first_name="Алексей", username="sample", access_hash=42)

    class QR:
        url = "tg://login?token=simulated"

        @property
        def expires(self):
            return datetime.now(UTC) + timedelta(seconds=30)

        async def wait(self, *, timeout):
            await asyncio.sleep(1.3)
            return owner

    class FakeTelegram:
        def __init__(self, session, app_id, app_hash, **kwargs):
            assert app_id == 12345 and app_hash == "f" * 32
            self.session = session

        async def connect(self):
            pass

        async def disconnect(self):
            self.session.close()

        async def log_out(self):
            return True

        async def is_user_authorized(self):
            return True

        async def qr_login(self):
            return QR()

        async def get_me(self):
            return owner

        async def __call__(self, request):
            if isinstance(request, telethon.functions.auth.LogOutRequest):
                return True
            raise AssertionError

        async def iter_dialogs(self, **kwargs):
            for uid, name in [(77, "Студия"), (78, "Офис")]:
                yield SimpleNamespace(
                    entity=types.User(id=uid, first_name=name, access_hash=124),
                    input_entity=types.InputPeerUser(uid, 124),
                    archived=False,
                )

        async def get_messages(self, peer, *, limit, offset_id):
            if offset_id:
                return []
            return [
                SimpleNamespace(
                    id=7,
                    message="Завтра сдаём отчёт по практике.",
                    date=datetime.now(UTC).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    ),
                    peer_id=types.PeerUser(peer.user_id),
                    sender=None,
                    edit_date=None,
                    ttl_period=None,
                    noforwards=False,
                    file=None,
                    media=None,
                    reply_to=None,
                    action=None,
                )
            ]

    def respond(request):
        if request.url.host == "api.telegram.org":
            assert request.url.path.startswith("/bot7654321:" + "t" * 36 + "/")
            result = {
                "getMe": {"id": 7654321, "is_bot": True, "username": "ExampleBot"},
                "getWebhookInfo": {"url": ""},
                "getUpdates": [],
                "sendMessage": {"message_id": 45},
            }[request.url.path.rsplit("/", 1)[-1]]
            if isinstance(result, list):
                time.sleep(0.8)
            return httpx.Response(200, json={"ok": True, "result": result})
        assert str(request.url) == "https://provider.invalid/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer fake-model-key"
        body = json.loads(request.content)
        assert body["model"] == "demo-model"
        data = body["messages"][1]["content"]
        task = "check" if data == "Проверка подключения" else json.loads(data)["task"]
        report = {
            "items": [
                {
                    "refs": [1],
                    "anchors": ["отчёт"],
                    "text": "**Завтра** сдаём отчёт по практике.",
                }
            ]
        }
        result = {
            "check": {"items": []},
            "lookup": {"items": [], "searches": ["отчёт"]},
            "review": {
                "items": [
                    {
                        "kind": "task",
                        "text": "Завтра сдаём отчёт по практике.",
                        "refs": [1],
                        "when": "Завтра",
                        "clock": "",
                    }
                ]
            },
            "answer": report,
            "digest": report,
        }[task]
        raw = json.dumps(result, ensure_ascii=False)
        usage = {"prompt_tokens": 25, "completion_tokens": 7, "total_tokens": 32}
        if body.get("stream"):

            def frame(fragment, stop=None):
                return (
                    "data: "
                    + json.dumps(
                        {
                            "model": "demo-model",
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": fragment},
                                    "finish_reason": stop,
                                }
                            ],
                            **({"usage": usage} if stop else {}),
                        }
                    )
                    + "\n\n"
                )

            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=(
                    frame(raw[:-15]) + frame(raw[-15:], "stop") + "data: [DONE]\n\n"
                ).encode(),
            )
        return httpx.Response(
            200,
            json={
                "model": "demo-model",
                "choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
                "usage": usage,
            },
        )

    def sync(self, request):
        return respond(request)

    async def asynchronous(self, request):
        return respond(request)

    telethon.TelegramClient = FakeTelegram
    httpx.HTTPTransport.handle_request = sync
    httpx.AsyncHTTPTransport.handle_async_request = asynchronous


if os.environ.get("SOVA_SYNTHETIC") == "1":
    try:
        install()
    except Exception:  # noqa: BLE001 - prevent any real transport fallback
        os._exit(77)
