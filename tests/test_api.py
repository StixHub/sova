import os
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from assistant.api import create_app
from assistant.config import Config

LOCAL = "http://127.0.0.1:8765"


def test_modes(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("ASSISTANT_"):
            monkeypatch.delenv(k)
    with pytest.raises(ValueError):
        Config.from_env()
    monkeypatch.setenv("ASSISTANT_MODE", "demo")
    demo = Config.from_env()
    assert demo.demo and not demo.bot_token and not demo.model_key
    monkeypatch.setenv("ASSISTANT_BOT_TOKEN", "test-token")
    with pytest.raises(ValueError):
        Config.from_env()
    monkeypatch.delenv("ASSISTANT_BOT_TOKEN")
    monkeypatch.setenv("ASSISTANT_MODE", "personal")
    monkeypatch.setenv("ASSISTANT_OWNER_ID", "42")
    personal = Config.from_env()
    assert personal.db_path != demo.db_path
    with pytest.raises(ValueError):
        create_app(personal)


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setitem(
        sys.modules,
        "assistant.demo",
        SimpleNamespace(seed=lambda s: s.set_connected(True), advance=lambda s: None),
    )
    return create_app(Config(db_path=tmp_path / "demo.db", demo=True))


def test_boundary(app):
    c = TestClient(app, base_url=LOCAL, client=("127.0.0.1", 1))
    body = {"init_data": ""}
    for headers in [
        {},
        {"origin": "null"},
        {"origin": "http://localhost:8765"},
        {"host": "evil.invalid", "origin": LOCAL},
    ]:
        assert c.post("/api/session", json=body, headers=headers).status_code == 403
    c.headers["origin"] = LOCAL
    assert c.post("/api/session", content="{}").status_code == 415
    response = c.post("/api/session", json=body)
    assert response.json()["mode"] == "demo"
    assert "samesite=strict" in response.headers["set-cookie"].lower()
    assert "partitioned" not in response.headers["set-cookie"].lower()
    assert c.get("/api/state").json()["sources"] == []
    r = c.post("/api/settings", json={"password": "do-not-reflect"})
    assert r.status_code == 422 and "do-not-reflect" not in r.text
    assert c.post("/api/sources", json={"dialog_id": "1"}).status_code == 422
    assert c.get("/api/unknown").json()["detail"]
    assert (
        c.get("/api/state", headers={"origin": "https://example.org"}).status_code
        == 403
    )
    remote = TestClient(
        app, base_url=LOCAL, headers={"origin": LOCAL}, client=("203.0.113.1", 1)
    )
    assert remote.post("/api/session", json=body).status_code == 403


def test_batch_body_limit(app):
    c = TestClient(
        app, base_url=LOCAL, client=("127.0.0.1", 1), headers={"origin": LOCAL}
    )
    c.post("/api/session", json={"init_data": ""})
    for path in (
        "sources/batch",
        "folders",
        "folders/id",
        "ask",
        "preview",
        "digests",
        "digests/id",
    ):
        assert c.post("/api/" + path, json={"bad": "x" * 65536}).status_code == 422
        assert c.post("/api/" + path, json={"bad": "x" * 1048576}).status_code == 413
    for path in (
        "digests/id/delete",
        "folders/id/delete",
        "sources",
        "settings",
        "grants",
    ):
        assert c.post("/api/" + path, json={"bad": "x" * 65536}).status_code == 413


def test_stale_history(app, monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "assistant.digests",
        SimpleNamespace(
            history=lambda repo: [
                {"answer": {"text": "hidden", "sources": [{"source_id": "x"}]}}
            ]
        ),
    )
    c = TestClient(
        app, base_url=LOCAL, headers={"origin": LOCAL}, client=("127.0.0.1", 1)
    )
    assert c.post("/api/session", json={"init_data": ""}).is_success
    assert c.get("/api/history").json() == []


def test_real_demo_journey(tmp_path, monkeypatch):
    cfg = Config(db_path=tmp_path / "d.db", demo=True, demo_docker=True)
    origin = "http://localhost:8765"
    c = TestClient(
        create_app(cfg),
        base_url=origin,
        headers={"origin": origin},
        client=("172.18.0.1", 1),
    )

    def post(path, data=None):
        response = c.post("/api/" + path, json=data or {})
        assert response.status_code == 200, response.text
        return response.json()

    post("session", {"init_data": ""})
    assert c.get("/api/catalog").json()
    selection = {
        "dialog_id": "practice",
        "topic_ids": [],
        "since": "2020-01-01",
        "label": "",
        "context": "",
    }
    post("sources", selection | {"selection_version": _dialog(c)["selection_version"]})
    for _ in range(5):
        state = c.get("/api/state").json()
    assert state["sources"][0]["status"] == "ready"
    recorded = []
    queries = []

    def search(repo, q, **filters):
        queries.append((q, filters))
        return repo.store.search(q, **filters)

    monkeypatch.setitem(
        sys.modules,
        "assistant.answers",
        SimpleNamespace(
            search=search,
            ask=lambda repo, q, ids: answer if ids is None else None,
            reset_legacy=lambda repo: recorded.append("legacy"),
            reset=lambda repo: recorded.append("reset"),
        ),
    )
    rows = c.get("/api/search?source_id=practice&topic_id=documents").json()
    assert rows
    path = "/api/messages/practice/" + rows[0]["id"]
    assert c.get(path).json()["message"] == rows[0]
    answer = {"text": "test", "sources": rows, "mode": "demo", "partial": False}
    assert queries == [
        (
            "",
            {
                "source_ids": ["practice"],
                "topic_id": "documents",
                "since": None,
                "until": None,
            },
        )
    ]
    monkeypatch.setitem(
        sys.modules,
        "assistant.digests",
        SimpleNamespace(
            history=lambda repo: [{"answer": answer, "status": "demo"}],
            preview=lambda repo, data: answer,
        ),
    )
    assert post("ask", {"question": "Срок?", "source_ids": []}) == answer
    post("new")
    assert recorded == ["legacy"]
    assert (
        post(
            "settings",
            state["settings"] | {"settings_version": state["settings_version"]},
        )
        == state["settings"]
    )
    digest = {
        "title": "Раз в неделю",
        "source_ids": ["practice"],
        "days": [1],
        "time": "12:00",
        "timezone": "UTC",
        "prompt": "",
        "delivery": "notice",
        "enabled": True,
    }
    key = post("digests", digest)["id"]
    assert post("digests/" + key, digest | {"enabled": False})["enabled"] is False
    assert post("preview", digest) == answer
    assert c.get("/api/history").json()
    post("digests/" + key + "/delete")
    grant = {
        "label": "demo",
        "scopes": [{"source_id": "practice", "topic_ids": ["documents"]}],
    }
    assert (
        c.post(
            "/api/grants",
            json={
                "label": "missing",
                "scopes": [{"source_id": "practice", "topic_ids": ["unknown"]}],
            },
        ).status_code
        == 403
    )
    post("grants/" + post("grants", grant)["id"] + "/revoke")
    post("grants", grant)
    post(
        "sources",
        selection
        | {
            "topic_ids": ["reports"],
            "selection_version": state["sources"][0]["selection_version"],
        },
    )
    assert not c.get("/api/history").json()
    assert c.get(path).status_code in (403, 404)
    assert c.get("/api/state").json()["grants"] == []
    post("sources/practice/pause", _view(c))
    post("sources/practice/resume", _view(c))
    post("sources/practice/delete", _view(c))
    post("disconnect")
    assert not c.get("/api/state").json()["connected"]
    post("erase")
    post("demo/reset")
    assert recorded == ["legacy", "reset", "reset"]
    assert c.get("/api/state").json()["connected"]


def test_invalid_json_and_duplicate_keys(app):
    c = TestClient(
        app,
        base_url=LOCAL,
        headers={"origin": LOCAL, "content-type": "application/json"},
        client=("127.0.0.1", 1),
    )
    for raw in ['{"init_data":"x","init_data":""}', "null", "{", '{"init_data":"  "}']:
        assert c.post("/api/session", content=raw).status_code in (400, 403, 422)


def test_demo_default_retention(tmp_path):
    from datetime import UTC, datetime, timedelta

    from assistant.store import Store

    cfg = Config(db_path=tmp_path / "d.db", demo=True)
    create_app(cfg)
    store = Store(cfg.db_path, demo=True)
    store.select(
        {
            "dialog_id": "practice",
            "topic_ids": [],
            "since": "2020-01-01",
            "label": "",
            "context": "",
        }
    )
    assert not store.ingest(
        "practice",
        [
            {
                "id": "old",
                "author": "x",
                "author_id": "x",
                "topic_id": "reports",
                "sent_at": (datetime.now(UTC) - timedelta(days=91)).isoformat(),
                "text": "old",
                "link": None,
            }
        ],
    )


def test_demo_rejects_collector_credentials(monkeypatch):
    monkeypatch.setenv("ASSISTANT_MODE", "demo")
    monkeypatch.setenv("ASSISTANT_API_HASH", "fixture")
    with pytest.raises(ValueError):
        Config.from_env()


def test_explicit_demo_port(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_MODE", "demo")
    monkeypatch.setenv("ASSISTANT_DB_PATH", str(tmp_path / "db"))
    for value in ["-1", "0", "65536", "1.5", "8888:8877"]:
        monkeypatch.setenv("ASSISTANT_DEMO_PORT", value)
        with pytest.raises(ValueError):
            Config.from_env()
    monkeypatch.setenv("ASSISTANT_DEMO_PORT", "18765")
    app = create_app()
    for origin in [LOCAL, "http://127.0.0.1:18765", "http://localhost:18765"]:
        c = TestClient(
            app, base_url=origin, headers={"origin": origin}, client=("127.0.0.1", 1)
        )
        assert c.post("/api/session", json={"init_data": ""}).status_code == (
            403 if origin == LOCAL else 200
        )


def test_demo_csp_and_suspended_grant_remains_revocable(tmp_path):
    cfg = Config(tmp_path / "demo.db", True)
    c = TestClient(
        create_app(cfg),
        base_url=LOCAL,
        headers={"origin": LOCAL},
        client=("127.0.0.1", 1),
    )
    policy = c.get("/").headers["content-security-policy"]
    for directive in [
        "default-src 'none'",
        "script-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
    ]:
        assert directive in policy.split("; ")

    def post(path, data=None):
        response = c.post("/api/" + path, json=data or {})
        assert response.is_success
        return response.json()

    post("session", {"init_data": ""})
    post(
        "sources",
        {
            "selection_version": _dialog(c)["selection_version"],
            "dialog_id": "practice",
            "topic_ids": [],
            "since": "2020-01-01",
            "label": "",
            "context": "",
        },
    )
    for _ in range(5):
        state = c.get("/api/state").json()
    assert state["model_origin"] is None and state["embedding_model"] is None
    grant = post(
        "grants",
        {"label": "x", "scopes": [{"source_id": "practice", "topic_ids": ["reports"]}]},
    )
    post("sources/practice/pause", _view(c))
    assert c.get("/api/state").json()["grants"] == [grant]
    post("grants/" + grant["id"] + "/revoke")
    post("sources/practice/resume", _view(c))
    assert c.get("/api/state").json()["grants"] == []


def _dialog(c, sid="practice"):
    return next(d for d in c.get("/api/catalog").json() if d["id"] == sid)


@pytest.fixture
def windows(tmp_path):
    cfg = Config(tmp_path / "windows.db", True)
    clients = []
    for _ in range(2):
        c = TestClient(
            create_app(cfg),
            base_url=LOCAL,
            headers={"origin": LOCAL},
            client=("127.0.0.1", 1),
        )
        assert c.post("/api/session", json={"init_data": ""}).is_success
        clients.append(c)
    return clients


def _selection(c):
    return {
        "dialog_id": "practice",
        "topic_ids": [],
        "since": "2020-01-01",
        "label": "",
        "context": "",
        "selection_version": _dialog(c)["selection_version"],
    }


def _view(c):
    source = next(
        s for s in c.get("/api/state").json()["sources"] if s["id"] == "practice"
    )
    return {"selection_version": source["selection_version"]}


def _prefs(c):
    state = c.get("/api/state").json()
    return state["settings"] | {"settings_version": state["settings_version"]}


def test_two_window_settings_conflict_precedes_pruning(windows):
    a, b = windows
    assert a.post("/api/sources", json=_selection(a)).is_success
    for _ in range(5):
        original = _prefs(a)
    assert _prefs(b) == original
    rows = a.get("/api/search").json()
    assert len(rows) > 1
    assert b.post("/api/settings", json=original | {"daily_budget_usd": 2}).is_success
    for stale in ({"retention_days": 1}, {"daily_budget_usd": 8}):
        response = a.post("/api/settings", json=original | stale)
        assert response.status_code == 409 and "заново" in response.json()["detail"]
    assert a.get("/api/search").json() == rows
    latest = _prefs(a)
    assert latest["daily_budget_usd"] == 2 and latest["retention_days"] == 90
    assert a.post("/api/settings", json=latest | {"retention_days": 7}).is_success
    assert (
        b.post("/api/settings", json=latest | {"daily_budget_usd": 6}).status_code
        == 409
    )
    assert _prefs(b)["retention_days"] == 7 and _prefs(b)["daily_budget_usd"] == 2
    assert (
        b.post("/api/settings", json=b.get("/api/state").json()["settings"]).status_code
        == 409
    )


def test_two_window_source_editor_after_narrow_delete_and_reselect(windows):
    a, b = windows
    draft = _selection(a)
    assert _dialog(a)["min_since"] is None
    assert _dialog(a)["selected"] is False
    selected = b.post("/api/sources", json=draft).json()
    assert selected["selection_version"] != draft["selection_version"]
    assert a.post("/api/sources", json=draft).status_code == 409
    assert _dialog(a)["selected"] is True
    initial = _selection(a)
    for _ in range(5):
        current = b.get("/api/state").json()["sources"][0]
        assert current["selection_version"] == initial["selection_version"]
    assert b.post("/api/sources", json=initial | {"topic_ids": ["reports"]}).is_success
    assert a.post("/api/sources", json=initial | {"label": "A"}).status_code == 409
    assert a.get("/api/state").json()["sources"][0]["topic_ids"] == ["reports"]
    narrowed = _selection(a)
    assert b.post("/api/sources/practice/delete", json=_view(b)).is_success
    for _ in range(2):
        r = a.post("/api/sources", json=narrowed | {"label": "B"})
        assert r.status_code == 409 and "заново" in r.json()["detail"]
        assert not a.get("/api/state").json()["sources"]
    assert _dialog(a)["selected"] is False
    unversioned = {k: v for k, v in draft.items() if k != "selection_version"}
    assert a.post("/api/sources", json=unversioned).status_code == 409
    assert b.post("/api/sources", json=_selection(b)).is_success
    assert a.post("/api/sources", json=initial).status_code == 409


@pytest.mark.parametrize("route", ["sources", "settings"])
def test_only_one_concurrent_form_can_commit(windows, route):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start = Barrier(2)

    def submit(i):
        c = windows[i]
        data = (
            (_prefs(c) | {"retention_days": 7 + i})
            if route == "settings"
            else (_selection(c) | {"label": str(i)})
        )
        start.wait(timeout=5)
        return c.post("/api/" + route, json=data).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, range(2))) == [200, 409]


def test_reopen_preserves_versions_but_demo_reset_invalidates_them(tmp_path):
    cfg = Config(tmp_path / "demo.db", True)

    def reopen():
        c = TestClient(
            create_app(cfg),
            base_url=LOCAL,
            headers={"origin": LOCAL},
            client=("127.0.0.1", 1),
        )
        assert c.post("/api/session", json={"init_data": ""}).is_success
        return c

    first = reopen()
    draft = _selection(first)
    prefs = _prefs(first)
    second = reopen()
    assert _selection(second) == draft and _prefs(second) == prefs
    assert second.post("/api/demo/reset", json={}).is_success
    assert first.post("/api/sources", json=draft).status_code == 409
    assert first.post("/api/settings", json=prefs).status_code == 409


def test_stale_confirmation_preserves_replacement_and_grant(windows):
    a, b = windows
    assert b.post("/api/sources", json=_selection(b)).is_success
    confirmation = _view(a)
    route = "/api/sources/practice/"
    assert b.post(route + "delete", json=_view(b)).is_success
    assert a.post(route + "delete", json=confirmation).status_code == 409
    assert b.post("/api/sources", json=_selection(b)).is_success
    for _ in range(5):
        current = _view(b)
    assert current != confirmation
    grant = b.post(
        "/api/grants",
        json={
            "label": "Hermes",
            "scopes": [{"source_id": "practice", "topic_ids": ["reports"]}],
        },
    )
    assert grant.is_success
    rows = b.get("/api/search").json()
    assert rows
    for action in ("delete", "pause", "resume"):
        for invalid in ({}, confirmation):
            response = a.post(route + action, json=invalid)
            assert response.status_code == 409 and "заново" in response.json()["detail"]
    assert _view(b) == current
    assert b.get("/api/state").json()["grants"] == [grant.json()]
    assert b.get("/api/search").json() == rows


def test_pause_and_resume_each_require_current_view(windows):
    a, b = windows
    assert a.post("/api/sources", json=_selection(a)).is_success
    active = _view(a)
    route = "/api/sources/practice/"
    assert b.post(route + "pause", json=active).is_success
    paused = _view(b)
    assert paused != active
    assert a.post(route + "resume", json=active).status_code == 409
    assert b.get("/api/state").json()["sources"][0]["status"] == "paused"
    assert b.post(route + "resume", json=paused).is_success
    assert _view(b) not in (active, paused)
    for old in (active, paused):
        assert a.post(route + "pause", json=old).status_code == 409


def test_concurrent_delete_and_scope_change_have_one_winner(windows):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    a, b = windows
    assert a.post("/api/sources", json=_selection(a)).is_success
    confirmation = _view(a)
    edit = _selection(b) | {"topic_ids": ["reports"]}
    start = Barrier(2)

    def submit(client, route, data):
        start.wait(timeout=5)
        return client.post(route, json=data).status_code

    with ThreadPoolExecutor(2) as pool:
        delete = pool.submit(submit, a, "/api/sources/practice/delete", confirmation)
        change = pool.submit(submit, b, "/api/sources", edit)
    assert sorted([delete.result(), change.result()]) == [200, 409]
    sources = a.get("/api/state").json()["sources"]
    if delete.result() == 200:
        assert sources == []
    else:
        assert sources[0]["topic_ids"] == ["reports"]


def test_current_selection_version_still_requires_session_and_origin(windows):
    a, b = windows
    assert a.post("/api/sources", json=_selection(a)).is_success
    viewed = _view(a)
    route = "/api/sources/practice/delete"
    assert (
        b.post(
            route, json=viewed, headers={"origin": "https://other.invalid"}
        ).status_code
        == 403
    )
    b.cookies.clear()
    assert b.post(route, json=viewed).status_code == 401
    assert _view(a) == viewed
