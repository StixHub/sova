"""Cross-service acceptance using disposable installations and synthetic records only."""

import hmac
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from assistant.api import create_app
from assistant.bot import handle
from assistant.config import Config
from assistant.mcp_server import ScopedReader
from assistant.settings import SettingsRepo
from assistant.store import Store


def client(cfg):
    origin = cfg.webapp_url or "http://127.0.0.1:8765"
    return TestClient(
        create_app(cfg),
        base_url=origin,
        headers={"origin": origin},
        client=("127.0.0.1", 9000),
    )


def post(c, route, **data):
    response = c.post("/api/" + route, json=data)
    response.raise_for_status()
    return response.json()


def get(c, route, **params):
    response = c.get("/api/" + route, params=params)
    response.raise_for_status()
    return response.json()


def select(c, sid, *topics):
    since = (datetime.now(UTC) - timedelta(days=10)).date().isoformat()
    return post(
        c,
        "sources",
        dialog_id=sid,
        selection_version=next(
            d["selection_version"] for d in get(c, "catalog") if d["id"] == sid
        ),
        topic_ids=list(topics),
        since=since,
        label="",
        context="",
    )


def grant(c, repo, sid):
    data = post(c, "grants", label="Тест", scopes=[{"source_id": sid, "topic_ids": []}])
    return ScopedReader(repo, data["id"])


@pytest.fixture
def demo(tmp_path):
    cfg = Config(db_path=tmp_path / "demo.db", demo=True)
    with client(cfg) as c:
        post(c, "session", init_data="")
        assert not get(c, "state")["sources"]
        yield c, SettingsRepo(Store(cfg.db_path, demo=True), cfg)


def ready(c):
    for _ in range(5):
        sources = get(c, "state")["sources"]
        if sources and all(s["status"] == "ready" for s in sources):
            return sources
    pytest.fail(str(sources))


def test_demo(demo):
    c, repo = demo
    assert {"practice", "office", "lab"} <= {d["id"] for d in get(c, "catalog")}
    select(c, "office")
    select(c, "lab")
    select(c, "practice", "reports")
    first = get(c, "state")["sources"]
    assert any(s["loaded"] and s["status"] != "ready" for s in first)
    assert post(c, "ask", question="Срок практики?", source_ids=["practice"])["partial"]
    sources = ready(c)
    assert len(sources) == 3
    assert all(0 < s["loaded"] == s["indexed"] == s["reviewed"] for s in sources)
    assert get(c, "search", q="ОТЧЕТОМ", source_id="practice")
    assert not get(c, "search", q="подпись", source_id="practice")
    reader = grant(c, repo, "practice")
    assert reader.search_messages("practice", "дедлайн")
    assert not reader.search_messages("practice", "подпись")
    for group, date in [("П-21", "23 декабря 18:00 МСК"), ("П-22", "20 декабря")]:
        answer = post(
            c, "ask", question=f"Когда сдавать отчёт {group}?", source_ids=["practice"]
        )
        assert answer["mode"] == "demo" and not answer["partial"]
        assert group in answer["text"] and date in answer["text"]
        if group == "П-22":
            assert "23 декабря" not in answer["text"]
        assert any(group in m["text"] and date in m["text"] for m in answer["sources"])
        for m in answer["sources"]:
            assert m["topic_id"] == "reports" and m["source_id"] == "practice"
            assert get(c, "messages/practice/" + m["id"])["message"] == m
    rumor = post(c, "ask", question="Всем перенесли на 25 декабря?", source_ids=[])
    assert "не подтвержд" in rumor["text"] and rumor["sources"]
    for sid in ("practice", "office"):
        digest = {
            "title": sid,
            "source_ids": [sid],
            "days": list(range(1, 8)),
            "time": "09:00",
            "timezone": "Europe/Moscow",
            "prompt": "Что изменилось?",
            "delivery": "notice",
            "enabled": True,
        }
        preview = post(c, "preview", **digest)
        assert {m["source_id"] for m in preview["sources"]} == {sid}
        if sid == "practice":
            assert all(m["topic_id"] == "reports" for m in preview["sources"])
        post(c, "digests", **digest)
    assert len(get(c, "state")["digests"]) == 2
    history = get(c, "history")
    assert history and all(r["status"] == "demo" for r in history)
    for r in history:
        assert all(
            m["source_id"] != "practice" or m["topic_id"] == "reports"
            for m in r["answer"]["sources"]
        )


def test_corrected_deadline_and_release(demo):
    c, repo = demo
    select(c, "practice", "reports")
    ready(c)
    post(
        c,
        "digests",
        title="Практика",
        source_ids=["practice"],
        days=[1],
        time="09:00",
        timezone="Europe/Moscow",
        prompt="Сроки",
        delivery="notice",
        enabled=True,
    )
    old = get(c, "history")[0]["answer"]
    # The release heading includes today's date even if every fact changed.
    assert "23 декабря" in old["text"].partition("\n\n")[2]
    row = next(m for m in old["sources"] if "23 декабря" in m["text"])
    edit = dict(
        row,
        text=row["text"].replace("23 декабря", "24 декабря"),
        author_id=row["author"],
        edited_at=datetime.now(UTC).isoformat(),
    )
    assert repo.store.ingest("practice", [edit]) == 1
    assert not repo.store.evidence_valid(old["sources"])
    ready(c)
    answer = post(c, "ask", question="Срок П-21?", source_ids=["practice"])
    release = get(c, "history")[0]["answer"]
    for revised, facts in (
        (answer, answer["text"]),
        (release, release["text"].partition("\n\n")[2]),
    ):
        assert "24 декабря" in facts and "23 декабря" not in facts
        assert any("24 декабря" in m["text"] for m in revised["sources"])
        assert all("23 декабря" not in m["text"] for m in revised["sources"])
        assert repo.store.evidence_valid(revised["sources"])
    post(
        c,
        "sources/practice/pause",
        selection_version=get(c, "state")["sources"][0]["selection_version"],
    )
    assert get(c, "search", q="срок") and not get(c, "history")
    repo.store.block("practice", "Отзыв")
    assert not get(c, "search", q="срок")
    assert not get(c, "history")


def test_grant_lifetime(demo):
    c, repo = demo
    select(c, "practice")
    ready(c)
    reader = grant(c, repo, "practice")
    assert reader.search_messages("practice", "подпись")
    select(c, "practice", "reports")
    assert not reader.search_messages("practice", "подпись")
    select(c, "practice")
    ready(c)
    assert get(c, "search", q="подпись")
    assert not reader.search_messages("practice", "подпись")
    assert reader.search_messages("practice", "срок")
    post(
        c,
        "sources/practice/delete",
        selection_version=get(c, "state")["sources"][0]["selection_version"],
    )
    select(c, "practice")
    ready(c)
    with pytest.raises(PermissionError):
        reader.search_messages("practice", "срок")
    fresh = grant(c, repo, "practice")
    assert fresh.search_messages("practice", "срок")
    post(c, f"grants/{fresh.grant_id}/revoke")
    with pytest.raises(PermissionError):
        fresh.search_messages("practice", "срок")


@pytest.fixture
def personal(tmp_path):
    return Config(
        db_path=tmp_path / "personal.db",
        demo=False,
        owner_id="42",
        bot_token="synthetic-only",
        webapp_url="https://mini.example.org",
    )


def launch(cfg, owner=42, age=0, nonce="first"):
    fields = {
        "user": json.dumps({"id": owner, "first_name": "Ира"}),
        "query_id": nonce,
        "auth_date": str(int(datetime.now(UTC).timestamp()) - age),
    }
    body = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.digest(b"WebAppData", cfg.bot_token.encode(), "sha256")
    return urlencode(dict(fields, hash=hmac.digest(key, body.encode(), "sha256").hex()))


def test_single_use_launch(personal):
    valid = launch(personal)
    with client(personal) as c:
        for bad in (launch(personal, 43), launch(personal, age=3600)):
            assert c.post("/api/session", json={"init_data": bad}).status_code in (
                401,
                403,
            )
            assert c.get("/api/state").status_code == 401
        post(c, "session", init_data=valid)
        assert get(c, "state")["mode"] == "personal"
    with client(personal) as c:
        assert c.post("/api/session", json={"init_data": valid}).status_code in (
            401,
            403,
        )
        assert c.get("/api/state").status_code == 401


def bot(repo, n, query, owner=42):
    sent = []
    message = {
        "from": {"id": owner},
        "chat": {"id": owner, "type": "private"},
        "text": query,
    }
    handle(repo, {"update_id": n, "message": message}, sent.append)
    return sent


@pytest.mark.parametrize("event", ["erase", "block", "disconnect"])
def test_personal_lifecycle(personal, event, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr("assistant.store._now", lambda: now)
    with client(personal) as c:
        post(c, "session", init_data=launch(personal))
        writer = Store(personal.db_path)
        repo = SettingsRepo(Store(personal.db_path), personal)
        writer.set_connected(True)
        writer.register(
            {
                "id": "group",
                "kind": "group",
                "title": "Группа",
                "topics": [],
                "allowed": True,
            },
            rights={
                "collect": True,
                "index": True,
                "deliver": True,
                "mcp": True,
                "model": False,
                "basis": "fixture",
                "authors": ["1"],
                "expires_at": (now + timedelta(days=7)).isoformat(),
            },
        )
        select(c, "group")
        row = {
            "id": "1",
            "author": "Мария",
            "author_id": "1",
            "topic_id": None,
            "link": None,
            "sent_at": (now - timedelta(days=4)).isoformat(),
            "text": "Архивный протокол",
        }
        recent = dict(row, id="2", sent_at=now.isoformat(), text="Календарь занятий")
        assert writer.ingest("group", [row, recent]) == 2
        writer.progress("group", complete=True)
        state = get(c, "state")
        assert state["sources"][0]["status"] == "ready"
        now += timedelta(minutes=31)
        assert get(c, "state")["sources"][0]["status"] == "stale"
        writer.progress("group", complete=True)
        reader = grant(c, repo, "group")
        assert reader.search_messages("group", "протокол")
        assert get(c, "search", q="протокол")
        assert not bot(repo, 1, "протокол", owner=43)
        assert "№1" in bot(repo, 2, "протокол")[0]
        post(
            c,
            "settings",
            settings_version=state["settings_version"],
            **(state["settings"] | {"retention_days": 1}),
        )
        assert not get(c, "search", q="протокол")
        assert not reader.search_messages("group", "протокол")
        assert "№1" not in bot(repo, 3, "протокол")[0]
        evidence = post(c, "ask", question="календарь", source_ids=[])["sources"]
        assert evidence and repo.store.evidence_valid(evidence)
        assert (
            writer.ingest(
                "group",
                [dict(recent, text="Расписание лекций", edited_at=now.isoformat())],
            )
            == 1
        )
        assert not repo.store.evidence_valid(evidence)
        assert not get(c, "search", q="календарь")
        assert not reader.search_messages("group", "календарь")
        current = get(c, "search", q="лекций")
        assert current and reader.search_messages("group", "лекций")
        assert "№2" in bot(repo, 4, "лекций")[0]
        if event == "block":
            writer.block("group", "Отзыв")
        else:
            post(c, event)
        if event == "erase":
            assert c.get("/api/state").status_code == 401
            post(c, "session", init_data=launch(personal, nonce="after"))
            cleared = get(c, "state")
            assert not any(
                cleared[k] for k in ("connected", "sources", "grants", "digests")
            )
            assert not get(c, "history")
        assert not get(c, "search", q="лекций")
        assert c.get("/api/messages/group/2").status_code in (403, 404)
        assert not repo.store.evidence_valid(current)
        with pytest.raises(PermissionError):
            reader.search_messages("group", "лекций")
        assert "№2" not in bot(repo, 5, "лекций")[0]
