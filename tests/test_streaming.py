"""No external calls. Force real UDS, fragmented SSE, owner authorization and replay."""

import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_auth import TOKEN, launch, signed
from test_study_questions import archive as archive  # noqa: PLC0414
from test_study_sync import study as study  # noqa: PLC0414
from test_study_writer import PROXY
from test_study_writer import ready as ready  # noqa: PLC0414

from assistant import api, conversations
from assistant import study_writer as writer


def event(delta=None, *, finish=None, model=writer.MODEL):
    body = {
        "model": model,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(body, ensure_ascii=False) + "\r\n\r\n").encode()


def request():
    return writer.Request(
        task="answer",
        question="Что завтра?",
        now="2026-03-03",
        facts=[writer.Fact(title="Экзамен", role="official", activity="2026-03-03")],
    )


@pytest.mark.asyncio
async def test_real_socket_delivers_words_before_completion(monkeypatch):
    loop = asyncio.get_running_loop()
    seen = []
    opened = asyncio.Event()
    first = asyncio.Event()

    def preview(value, unfinished):
        seen.append((value.items[-1].text, unfinished))
        loop.call_soon_threadsafe((opened if unfinished else first).set)

    class SSE(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": keepalive\r\n\r\n"
            yield event({"reasoning_content": "private"})
            start = event(
                {
                    "content": '{"items":[{"refs":[1],"anchors":["экзамен"],"text":"Завтра экзамен по фин'
                }
            )
            for byte in start:
                yield bytes([byte])
            await asyncio.wait_for(opened.wait(), 2)
            yield event({"content": 'ансам."},'})
            await asyncio.wait_for(first.wait(), 2)
            yield event({"content": '{"text":"Возьми калькулятор.","refs":[1]}]}'})
            yield event(finish="stop")
            yield b'data: {"choices":[],"usage":{}}\n\ndata: [DONE]\n\n'

    async def transport(req):
        assert json.loads(req.content)["stream"] is True
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            stream=SSE(),
        )

    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = Path(tmp) / "s"
        monkeypatch.setattr(writer, "SOCKET", str(path))
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            service = writer.Service(PROXY, "synthetic", http)
            async with await asyncio.start_unix_server(service.handle, path=path):
                result = await asyncio.to_thread(
                    writer.request, request(), on_progress=preview
                )
    assert seen == [
        ("Завтра экзамен по", True),
        ("Завтра экзамен по финансам.", False),
        ("Возьми калькулятор.", False),
    ]
    assert [i.text for i in result.items] == [s for s, p in seen if not p]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "suffix",
    [
        b"",
        event(finish="length"),
        b"data: [DONE]\n\n",
        event(finish="stop", model="wrong"),
        event({"content": "bad"}) + event(finish="stop"),
    ],
)
async def test_truncated_or_mixed_stream_never_commits(suffix):
    async def transport(req):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=event({"content": '{"items":[]}'}) + suffix,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        service = writer.Service(PROXY, "synthetic", http)
        with pytest.raises(writer.Unavailable):
            await service.write(request(), on_progress=lambda *_: None)


@pytest.fixture
def owner(ready):
    repo, _, _ = ready
    cfg = replace(repo.config, bot_token=TOKEN)
    with TestClient(
        api.create_app(cfg),
        base_url=cfg.api_origin(),
        headers={"origin": cfg.api_origin()},
    ) as c:
        assert launch(c, signed()).status_code == 200
        c.headers["accept"] = "application/x-ndjson"
        src = next(
            s for s in c.get("/api/state").json()["sources"] if s["id"] == "news"
        )
        data = {
            "question": "Что мне понадобится?",
            "conversation_id": None,
            "request_id": str(uuid4()),
            "source_ids": ["news"],
            "selection_versions": {"news": src["selection_version"]},
        }
        yield c, data, repo


def read(c, data):
    r = c.post("/api/ask", json=data)
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert (
        r.headers["cache-control"] == "no-store"
        and r.headers["x-accel-buffering"] == "no"
    )
    return [json.loads(line) for line in r.iter_lines()]


def test_partials_are_checked_not_saved_and_retry_returns_only_final(
    owner, monkeypatch
):
    c, data, repo = owner
    calls = []

    def stream(req, on_progress):
        calls.append(req)
        n = next(i for i, f in enumerate(req.facts, 1) if "Corporate" in f.title)
        for text, refs in [
            ("Токен в https://invalid.example", [n]),
            ("Ваш номер 1234987", [n]),
            ("Другой предмет", [42]),
        ]:
            on_progress(writer.Output(items=[writer.Item(text=text, refs=refs)]), False)
        one = writer.Item(text="Завтра экзамен.", refs=[n], anchors=["экзамен"])
        on_progress(
            writer.Output(items=[one.model_copy(update={"text": "Завтра"})]), True
        )
        on_progress(writer.Output(items=[one]), False)
        with repo.store._db() as db:
            assert (
                db.execute("SELECT COUNT(*) FROM conversation_turn").fetchone()[0] == 0
            )
        return writer.Output(
            items=[one, writer.Item(text="Возьми калькулятор.", refs=[n])]
        )

    monkeypatch.setattr(writer, "request", stream)
    events = read(c, data)
    assert [e["type"] for e in events] == ["draft", "draft", "final"]
    assert events[0]["text"] == "Завтра"
    assert events[1]["text"] == "Завтра экзамен."
    assert events[-1]["answer"]["text"].endswith("Возьми калькулятор. [1]")
    assert read(c, data) == [events[-1]] and len(calls) == 1
    assert (
        len(
            c.get(
                "/api/conversations/" + events[-1]["answer"]["conversation_id"]
            ).json()["turns"]
        )
        == 1
    )
    data["selection_versions"]["news"] = "stale"
    assert read(c, data)[-1]["status"] == 409


def test_clear_in_flight_stops_drafts_and_history(owner, monkeypatch):
    c, data, repo = owner

    def stream(req, on_progress):
        conversations.delete(repo)
        r = writer.Output(items=[writer.Item(text="Завтра экзамен.", refs=[1])])
        on_progress(r, False)
        return r

    monkeypatch.setattr(writer, "request", stream)
    events = read(c, data)
    assert len(events) == 1 and events[0]["status"] == 409
    assert c.get("/api/conversations").json() == []


@pytest.mark.parametrize("unsupported", [False, True])
def test_telegram_draft_is_ephemeral_owner_only_and_final_once(
    ready, monkeypatch, unsupported
):
    from test_bot import update

    from assistant import bot

    repo, _, _ = ready
    repo.config = replace(repo.config, bot_mode="study_app")
    calls = []

    def stream(req, on_progress):
        n = next(i for i, f in enumerate(req.facts, 1) if "Corporate" in f.title)
        result = writer.Output(
            items=[writer.Item(text="Завтра экзамен.", refs=[n], anchors=["экзамен"])]
        )
        on_progress(result, True)
        result.items.append(
            writer.Item(
                text="Возьми **калькулятор**.", refs=[n], anchors=["калькулятор"]
            )
        )
        on_progress(result, False)
        return result

    monkeypatch.setattr(writer, "request", stream)

    def capture(r):
        p = json.loads(r.content)
        m = r.url.path.split("/")[-1]
        if m == "getUpdates":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        update(10, "Лишний", sender=9),
                        update(11, "Как подготовиться?"),
                        update(11, "Как подготовиться?"),
                    ],
                },
            )
        if m == "sendChatAction":
            return httpx.Response(200, json={"ok": True, "result": True})
        calls.append((m, p))
        if m == "sendRichMessageDraft":
            assert p["draft_id"] > 0 and p["chat_id"] == repo.config.owner_id
            assert "Завтра" in p["rich_message"]["html"]
            if unsupported:
                return httpx.Response(400, json={"ok": False})
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 111}})

    with httpx.Client(transport=httpx.MockTransport(capture)) as http:
        bot.poll(repo, bot.Telegram(repo.config, http))
    assert [m for m, p in calls] == ["sendRichMessageDraft", "sendRichMessage"]
    assert "калькулятор" in calls[-1][1]["rich_message"]["html"]


def test_dropped_model_stream_is_retryable_and_never_part_of_context(
    owner, monkeypatch
):
    c, data, _ = owner

    def drop(req, on_progress):
        on_progress(
            writer.Output(items=[writer.Item(text="Шёл ответ.", refs=[1])]), True
        )
        raise writer.Unavailable

    monkeypatch.setattr(writer, "request", drop)
    events = read(c, data)
    assert events[0]["text"] == "Шёл ответ."
    assert events[-1] == {"type": "error", "status": 503}
    assert c.get("/api/conversations").json() == []
    monkeypatch.setattr(
        writer,
        "request",
        lambda req, on_progress: writer.Output(
            items=[writer.Item(text="Экзамен.", refs=[1])]
        ),
    )
    assert read(c, data)[-1]["type"] == "final"


def test_model_configurable_in_operator_environment_only(monkeypatch):
    opts = {
        "ASSISTANT_STUDY_MODEL": "demo-organ/chat:7b",
        "ASSISTANT_STUDY_EFFORT": "none",
    }
    assert writer.model_options(opts) == ("demo-organ/chat:7b", "none")
    assert writer.model_options({}) == ("gpt-6.3-astra", "low")
    for model in [
        "",
        "invalid name",
        "bad\r\nX-Leak: 1",
        "https://evil",
        "x" * 131,
        "../secret",
    ]:
        with pytest.raises(ValueError):
            writer.model_options(opts | {"ASSISTANT_STUDY_MODEL": model})
    with pytest.raises(ValueError):
        writer.model_options(opts | {"ASSISTANT_STUDY_EFFORT": "unknown"})
    monkeypatch.setattr(writer, "MODEL", opts["ASSISTANT_STUDY_MODEL"])
    monkeypatch.setattr(writer, "EFFORT", "none")
    body = writer.payload(request(), stream=True)
    assert (
        body["stream"] is True
        and body["model"] == "demo-organ/chat:7b"
        and "reasoning_effort" not in body
    )
    assert (
        writer.endpoint("http://host.docker.internal:1234/v1")
        == "http://host.docker.internal:1234/v1"
    )
    for host in [
        "host.docker.internal.evil",
        "host.docker.internal@malicious",
        "192.168.100.100",
    ]:
        with pytest.raises(ValueError):
            writer.endpoint("http://" + host + ":1234/v1")


@pytest.mark.asyncio
async def test_exact_or_dated_model_snapshot_only(monkeypatch):
    monkeypatch.setattr(writer, "MODEL", "example")
    for version in [
        "example-2026-03-01",
        "example",
        "example-ab",
        "example-2026-99-99",
    ]:
        value = '{"items":[]}'

        async def handler(req, version=version, value=value):
            if json.loads(req.content).get("stream"):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=event({"content": value}, model=version)
                    + event(finish="stop", model=version),
                )
            return httpx.Response(
                200,
                json={
                    "model": version,
                    "choices": [
                        {"message": {"content": value}, "finish_reason": "stop"}
                    ],
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            service = writer.Service(PROXY, "test", http)
            for cb in (None, asyncio.sleep):
                if version in ("example", "example-2026-03-01"):
                    assert not (await service.write(request(), on_progress=cb)).items
                else:
                    with pytest.raises(writer.Unavailable):
                        await service.write(request(), on_progress=cb)
