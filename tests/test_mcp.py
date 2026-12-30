"""Synthetic local MCP sessions. No Telegram account or model configuration."""

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client

from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store


def row(mid, topic, text):
    return {
        "id": mid,
        "topic_id": topic,
        "author": "Анна",
        "author_id": "u",
        "text": text,
        "sent_at": datetime.now(UTC).isoformat(),
        "link": None,
    }


def select(store, sid):
    store.select(
        {"dialog_id": sid, "since": "2020-01-01", "topic_ids": [], "context": "PRIVATE"}
    )


def grant(repo, topics):
    return repo.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": topics}]}
    )["id"]


@pytest.fixture
def repo(tmp_path):
    cfg = Config(tmp_path / "demo.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    store.set_connected(True)
    for sid in ("a", "b"):
        store.register(
            {
                "id": sid,
                "title": sid,
                "kind": "group",
                "allowed": True,
                "reason": None,
                "topics": [{"id": t, "title": t} for t in ("1", "2")],
            },
            rights={
                "collect": True,
                "index": True,
                "model": True,
                "mcp": True,
                "deliver": False,
                "basis": "test",
                "expires_at": "2099-01-01T00:00:00Z",
            },
        )
        select(store, sid)
    store.ingest(
        "a",
        [
            row("10", "1", "Отчёт сегодня"),
            row("11", "1", "Отчёт завтра"),
            row("12", "2", "Отчёт PRIVATE"),
            row("13", None, "Отчёт PRIVATE"),
        ],
    )
    store.ingest("b", [row("10", "1", "Отчёт PRIVATE")])
    return repo


def client(repo, gid):
    from assistant.mcp_server import ScopedReader

    return ScopedReader(repo, gid)


def test_scoped_search_and_guessed_ids(repo):
    reader = client(repo, grant(repo, ["1"]))
    assert reader.list_sources() == [{"id": "a", "title": "a", "topic_ids": ["1"]}]
    status = reader.source_status("a")
    assert (
        status["status"] == "loading"
        and "loaded" not in status
        and "PRIVATE" not in str(status)
    )
    assert [m["id"] for m in reader.search_messages("a", "отчёт", limit=1)] == ["11"]
    result = reader.message_context("a", "10")
    assert result["message"]["text"] == "Отчёт сегодня"
    assert [m["id"] for m in result["context"]] == ["11"]
    assert "version" not in str(result) and "seq" not in str(result)
    for sid, mid in (("a", "12"), ("a", "13"), ("a", "99"), ("b", "10")):
        with pytest.raises(PermissionError):
            reader.message_context(sid, mid)
    with pytest.raises(PermissionError):
        reader.source_status("b")
    with pytest.raises(PermissionError):
        reader.search_messages("a", "отчёт", topic_id="2")


@pytest.mark.parametrize(
    "change", ["revoke", "pause", "expire", "disconnect", "recreate", "block"]
)
def test_live_rights(repo, change, monkeypatch):
    gid = grant(repo, ["1"])
    reader = client(repo, gid)
    assert reader.list_sources()
    store = repo.store
    if change == "expire":
        monkeypatch.setattr(
            "assistant.store._now", lambda: datetime(2100, 1, 1, tzinfo=UTC)
        )
    elif change == "revoke":
        repo.revoke(gid)
    elif change == "disconnect":
        store.set_connected(False)
    elif change == "block":
        store.block("a", "test")
    elif change == "pause":
        store.action("a", "pause")
    else:
        store.action("a", "delete")
        select(store, "a")
        store.ingest("a", [row("10", "1", "Replacement")])
        reader = client(SettingsRepo(store, repo.config), gid)
    with pytest.raises(PermissionError):
        reader.list_sources()


@pytest.mark.parametrize("status", ["sent", "demo"])
def test_digest_checks_every_input_and_schedule(repo, monkeypatch, status):
    from assistant import digests

    schedule = repo.save_digest(
        {
            "title": "Итоги",
            "source_ids": ["a"],
            "days": [1],
            "time": "10:00",
            "timezone": "UTC",
            "prompt": "",
            "delivery": "notice",
            "enabled": True,
        }
    )
    mixed = repo.save_digest(
        {k: v for k, v in schedule.items() if k != "id"} | {"source_ids": ["a", "b"]}
    )
    narrow = client(repo, grant(repo, ["1"]))
    broad = client(repo, grant(repo, []))
    allowed = repo.store.message("a", "10")
    other = repo.store.message("a", "12")

    def release(key, schedule, rows):
        return {
            "id": key,
            "digest_id": schedule["id"],
            "title": "Итоги",
            "created_at": allowed["sent_at"],
            "status": status,
            "answer": {
                "text": key + " [1]",
                "sources": rows,
                "mode": "demo" if status == "demo" else "ai",
                "partial": False,
            },
        }

    history = [
        release("mixed", mixed, [allowed]),
        release("unknown", schedule, []),
        release("both", schedule, [allowed, other]),
        release("safe", schedule, [allowed]),
    ]
    monkeypatch.setattr(digests, "history", lambda repo: history)
    assert [r["id"] for r in narrow.digest_history()] == ["safe"]
    assert [r["id"] for r in broad.digest_history()] == ["both", "safe"]
    repo.store.ingest(
        "a",
        [
            row("10", "1", "edited")
            | {"edited_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat()}
        ],
    )
    assert broad.digest_history() == []


def params(repo, gid):
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "assistant.mcp_server", "--grant", gid],
        env={"ASSISTANT_MODE": "demo", "ASSISTANT_DB_PATH": str(repo.store.path)},
    )


@pytest.mark.asyncio
async def test_stdio(repo):
    gid = grant(repo, ["1"])
    async with (
        stdio_client(params(repo, gid)) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        assert {t.name for t in (await session.list_tools()).tools} == {
            "list_sources",
            "source_status",
            "search_messages",
            "message_context",
            "digest_history",
        }
        result = await session.call_tool(
            "search_messages", {"source_id": "a", "q": "отчёт"}
        )
        body = result.model_dump_json(by_alias=True)
        assert "завтра" in body and "PRIVATE" not in body
        for name, args in [
            ("list_sources", {}),
            ("source_status", {"source_id": "a"}),
            ("message_context", {"source_id": "a", "message_id": "11"}),
            ("digest_history", {}),
        ]:
            reply = await session.call_tool(name, args)
            assert not reply.model_dump(by_alias=True)["isError"]
            assert "PRIVATE" not in reply.model_dump_json(by_alias=True)
        for name, args in [
            ("search_messages", {"source_id": "a", "q": "отчёт", "limit": 200}),
            ("message_context", {"source_id": "a", "message_id": "12"}),
            ("list_sources", {"limit": 21}),
            ("digest_history", {"limit": 6}),
            ("search_messages", {"source_id": "a", "q": "отчёт", "topic_id": "2"}),
        ]:
            error = await session.call_tool(name, args)
            assert error.model_dump(by_alias=True)["isError"]
        repo.revoke(gid)
        error = await session.call_tool("list_sources", {})
        assert error.model_dump(by_alias=True)["isError"]


@pytest.mark.asyncio
async def test_stdout_only_protocol_and_wrong_grant(repo):
    grant(repo, ["1"])
    p = params(repo, "wrong")
    requests = [
        (
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        ),
        ("notifications/initialized", {}),
        ("tools/call", {"name": "list_sources", "arguments": {}}),
    ]
    proc = await asyncio.create_subprocess_exec(
        p.command,
        *p.args,
        env=p.env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(15):
            for i, (name, args) in enumerate(requests):
                req = {"jsonrpc": "2.0", "method": name, "params": args}
                if i != 1:
                    req["id"] = i
                proc.stdin.write(json.dumps(req).encode() + b"\n")
                await proc.stdin.drain()
                if i != 1:
                    reply = json.loads(await proc.stdout.readline())
                    assert reply["id"] == i
            assert reply["result"]["isError"]
            proc.stdin.close()
            assert await proc.stdout.read() == b""
            assert await proc.wait() == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_bounds_and_topic_selection(repo):
    reader = client(repo, grant(repo, ["1", "2"]))
    repo.store.ingest(
        "a", [row(str(i), "1", "Отчёт " + "я" * 3000) for i in range(100, 125)]
    )
    hits = reader.search_messages("a", "Отчёт", limit=20)
    assert len(hits) == 20 and all(
        m["truncated"] and len(m["text"]) == 1500 for m in hits
    )
    assert [m["id"] for m in reader.search_messages("a", "Отчёт", topic_id="2")] == [
        "12"
    ]
    assert len(reader.message_context("a", "100")["context"]) == 8
    with pytest.raises(ValueError):
        reader.search_messages("a", "  ")


def test_partial_withdrawal_during_search(repo, monkeypatch):
    from assistant.mcp_server import _guard

    gid = repo.grant(
        {
            "label": "Hermes",
            "scopes": [{"source_id": sid, "topic_ids": ["1"]} for sid in ("a", "b")],
        }
    )["id"]
    reader = client(repo, gid)
    search = repo.store.search

    def withdraw(*a, **kw):
        rows = search(*a, **kw)
        repo.store.action("a", "pause")
        repo.grants()
        repo.store.action("a", "resume")
        return rows

    monkeypatch.setattr(repo.store, "search", withdraw)
    with pytest.raises(ValueError):
        _guard(reader.search_messages)("a", "отчёт")


def test_real_demo_history(repo):
    repo.save_digest(
        {
            "title": "Итоги",
            "source_ids": ["a"],
            "days": [1],
            "time": "10:00",
            "timezone": "UTC",
            "prompt": "",
            "delivery": "notice",
            "enabled": True,
        }
    )
    assert client(repo, grant(repo, ["1"])).digest_history() == []
    history = client(repo, grant(repo, [])).digest_history()
    assert history[0]["status"] == "demo" and "PRIVATE" in history[0]["text"]


@pytest.mark.parametrize("status", ["sent", "demo"])
def test_numbered_digest_references_resolve_to_scoped_context(
    repo, monkeypatch, status
):
    from assistant import digests

    schedule = repo.save_digest(
        {
            "title": "Итоги",
            "source_ids": ["a"],
            "days": [1],
            "time": "10:00",
            "timezone": "UTC",
            "prompt": "",
            "delivery": "notice",
            "enabled": True,
        }
    )
    messages = [row(str(n + 100), "1", f"Отчёт {n} " + "я" * 500) for n in range(1, 13)]
    messages[1]["link"] = "https://t.me/c/123/102"
    messages[2]["link"] = "https://example.invalid/103"
    messages[4]["link"] = "https://t.me/c/123/2/105"
    messages[6]["link"] = "https://t.me/c/123/1/108"
    messages[7]["link"] = "https://t.me/c/123/1/108"
    repo.store.ingest("a", messages)
    rows = [repo.store.message("a", m["id"]) for m in messages]
    text = "Перенос [12]. Подтверждения [2] [12] [3]." + "я" * 4000 + " [1]"
    release = {
        "id": "issued",
        "digest_id": schedule["id"],
        "title": "я" * 500,
        "created_at": rows[0]["sent_at"],
        "status": status,
        "answer": {
            "text": text,
            "sources": rows,
            "mode": "demo" if status == "demo" else "ai",
            "partial": False,
        },
    }
    monkeypatch.setattr(digests, "history", lambda repo: [release])
    reader = client(repo, grant(repo, ["1"]))
    (result,) = reader.digest_history()
    assert result["truncated"] and len(result["title"]) <= 200
    refs = result["references"]
    assert [r["number"] for r in refs] == [12, 2, 3]
    assert refs[0] == {
        "number": 12,
        "source_id": "a",
        "topic_id": "1",
        "message_id": "112",
        "link": None,
        "excerpt": "Отчёт 12 " + "я" * 151,
    }
    assert refs[1]["link"] == "https://t.me/c/123/102"
    assert refs[2]["link"] is None
    context = reader.message_context(refs[0]["source_id"], refs[0]["message_id"])
    assert context["message"]["text"].startswith(refs[0]["excerpt"])
    release["answer"]["text"] = "[8] [5] [7] [4] [6] [8] [99] [7]"
    refs = reader.digest_history()[0]["references"]
    assert [(r["number"], r["message_id"]) for r in refs] == [
        (8, "108"),
        (5, "105"),
        (7, "107"),
        (4, "104"),
        (6, "106"),
    ]
    assert refs[0]["link"] == "https://t.me/c/123/1/108"
    assert all(r["link"] is None for r in refs[1:])
    for text in ("[0] [0001] [9999]", "[99]", "я" * 3998 + "[4]", "я" * 4000 + "[7]"):
        release["answer"]["text"] = text
        assert reader.digest_history()[0]["references"] == []
    rows.append(repo.store.message("a", "10"))
    release["answer"]["text"] = " ".join(f"[{n}]" for n in range(13, 0, -1))
    refs = reader.digest_history()[0]["references"]
    assert len(refs) == 12 and refs[0]["number"] == 13

    # Uncited dependencies still gate the whole release.
    rows.append(repo.store.message("a", "12"))
    assert reader.digest_history() == []


@pytest.mark.asyncio
async def test_demo_practice_evidence_with_numbers(tmp_path):
    from assistant import demo

    cfg = Config(tmp_path / "practice.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    select(store, "practice")
    for _ in range(5):
        demo.advance(store)
    repo.save_digest(
        {
            "title": "Итоги",
            "source_ids": ["practice"],
            "days": [1],
            "time": "10:00",
            "timezone": "UTC",
            "prompt": "",
            "delivery": "notice",
            "enabled": True,
        }
    )
    gid = repo.grant(
        {"label": "Hermes", "scopes": [{"source_id": "practice", "topic_ids": []}]}
    )["id"]
    async with (
        stdio_client(params(repo, gid)) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        reply = await session.call_tool("digest_history", {})
        payload = reply.model_dump(by_alias=True)["structuredContent"]
        (result,) = payload["result"] if isinstance(payload, dict) else payload
    assert [
        (r["number"], r["message_id"], r["topic_id"]) for r in result["references"]
    ] == [(1, "5", "reports"), (2, "6", "reports"), (3, "4", "documents")]
    assert all(r["excerpt"] and r["link"] is None for r in result["references"])


def test_demo_multichat_references_and_context(tmp_path, monkeypatch):
    from assistant import demo, digests
    from assistant.mcp_server import _guard

    cfg = Config(tmp_path / "demo.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    ids = ["practice", "office"]
    for sid in ids:
        select(store, sid)
    for _ in range(5):
        demo.advance(store)
    repo.save_digest(
        {
            "title": "Новости",
            "source_ids": ids,
            "days": [1],
            "time": "10:00",
            "timezone": "UTC",
            "prompt": "",
            "delivery": "notice",
            "enabled": True,
        }
    )
    scopes = [{"source_id": sid, "topic_ids": []} for sid in ids]
    limited = repo.grant({"label": "One", "scopes": scopes[:1]})
    assert client(repo, limited["id"]).digest_history() == []
    reader = client(repo, repo.grant({"label": "Both", "scopes": scopes})["id"])
    (result,) = reader.digest_history()
    refs = result["references"]
    assert len(refs) == 6
    assert [(r["source_id"], r["message_id"]) for r in refs] == [
        ("practice", "5"),
        ("practice", "6"),
        ("office", "3"),
        ("office", "2"),
        ("office", "1"),
        ("practice", "4"),
    ]
    for i, ref in enumerate(refs, 1):
        assert ref["number"] == i and f"[{i}]" in result["text"]
        message = reader.message_context(ref["source_id"], ref["message_id"])["message"]
        assert message["topic_id"] == ref["topic_id"]
        assert message["text"][:160] == ref["excerpt"]

    history = digests.history

    def withdraw(repo):
        releases = history(repo)
        store.action("office", "pause")
        return releases

    monkeypatch.setattr(digests, "history", withdraw)
    with pytest.raises(ValueError):
        _guard(reader.digest_history)()


def test_legacy_demo_examples_remain_bounded_and_demo_only():
    from assistant.mcp_server import _references

    rows = [row(str(n), "1", f"Example {n}") | {"source_id": "a"} for n in range(1, 6)]
    refs = _references("Legacy summary", rows, demo=True)
    assert [r["message_id"] for r in refs] == ["1", "2", "3"]
    assert _references("No citations", rows, demo=False) == []


@pytest.mark.parametrize(
    "link,valid",
    [
        ("https://t.me/c/123/42/92", True),
        ("https://t.me/c/123/92", True),
        (["https://t.me/c/123/92"], False),
        ("https://t.me/c/123/43/92", False),
        ("https://t.me/c/123/42/93", False),
        ("https://t.me/c/123/42/92?x", False),
        ("https://t.me/c/0123/42/92", False),
        ("https://t.me/c/123/42/92/92", False),
        ("https://t.me/example/92", True),
    ],
)
def test_mcp_forum_reference(link, valid):
    from assistant.mcp_server import _message, _references

    evidence = row("92", "42", "test") | {"source_id": "a", "link": link}
    (ref,) = _references("[1]", [evidence], demo=False)
    assert ref["link"] == (link if valid else None)
    assert _references("[1]", [evidence], demo=True) == [ref]
    assert _message(evidence)["link"] == (link if valid else None)


@pytest.mark.parametrize("field", ["topic_id", "id", "link"])
@pytest.mark.parametrize("malformed", [False, True])
def test_partial_forum_reference_keeps_text_without_link(field, malformed):
    from assistant.mcp_server import _message, _references

    evidence = row("92", "42", "test") | {
        "source_id": "a",
        "link": "https://t.me/c/123/42/92",
    }
    if malformed:
        evidence[field] = 42
    else:
        del evidence[field]
    (ref,) = _references("[1]", [evidence], demo=False)
    assert ref["link"] is None and ref["excerpt"] == "test"
    assert _message(evidence)["link"] is None
