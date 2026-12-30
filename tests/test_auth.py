"""Simulate signed launches with disposable test values and an empty catalog."""

import hashlib
import hmac
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from assistant.api import create_app
from assistant.config import Config

URL = "https://mini.example.org"
TOKEN = "fixture-only"


def signed(user=42, offset=0, **extra):
    fields = dict(
        user=json.dumps({"id": user, "first_name": "Ира"}),
        auth_date=str(int(time.time()) + offset),
        **extra,
    )
    body = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    return urlencode(
        dict(fields, hash=hmac.new(key, body.encode(), hashlib.sha256).hexdigest())
    )


@pytest.fixture
def client(tmp_path):
    cfg = Config(
        db_path=tmp_path / "personal.db",
        demo=False,
        owner_id="42",
        bot_token=TOKEN,
        webapp_url=URL,
    )
    return lambda: TestClient(create_app(cfg), base_url=URL, headers={"Origin": URL})


def launch(c, data):
    return c.post("/api/session", json={"init_data": data})


def test_replay(client):
    data = signed(signature="sample")
    c = client()
    result = launch(c, data)
    assert result.json() == {"mode": "personal", "name": "Ира"}
    assert all(
        x in result.headers["set-cookie"].lower()
        for x in ("secure", "httponly", "samesite=strict")
    )
    assert c.get("/api/catalog").json() == []
    assert launch(client(), "&".join(reversed(data.split("&")))).status_code == 403
    assert launch(c, data).status_code == 403
    assert launch(c, "").status_code == 200


def test_outsider_first(client):
    c = client()
    for data in [
        signed(99),
        signed(True),
        signed("42"),
        signed(offset=-301),
        signed(offset=60),
        signed() + "&user=x",
        signed() + "x",
        "",
        "%ZZ",
    ]:
        assert launch(c, data).status_code in (401, 403)
        assert not c.cookies
    assert c.get("/api/catalog").status_code == 401
    assert launch(c, signed()).is_success


def test_concurrent_launch(client):
    data = signed()
    with ThreadPoolExecutor(2) as pool:
        assert sorted(
            pool.map(lambda c: launch(c, data).status_code, [client(), client()])
        ) == [200, 403]


def _clock_sample(tmp_path, stamp, *, method="getUpdates", ok=True):
    from email.utils import formatdate

    import httpx

    from assistant.bot import Telegram
    from assistant.digests import Rejected

    cfg = Config(
        tmp_path / "personal.db", False, owner_id="42", bot_token=TOKEN, webapp_url=URL
    )

    def request(req):
        assert req.url.host == "api.telegram.org" and req.url.scheme == "https"
        return httpx.Response(
            200 if ok else 400,
            headers={
                "date": formatdate(stamp, usegmt=True)
                if isinstance(stamp, int)
                else stamp
            },
            json={"ok": ok, "result": []},
        )

    with httpx.Client(transport=httpx.MockTransport(request)) as http:
        api = Telegram(cfg, http)
        if ok:
            assert api.call(method) == []
        else:
            with pytest.raises(Rejected):
                api.call(method)


def test_slow_host_accepts_fresh_launch_only_after_trusted_telegram_sample(
    tmp_path, client, monkeypatch
):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    ticket = signed(offset=19)
    assert launch(client(), ticket).status_code == 403
    _clock_sample(tmp_path, now + 19)
    assert launch(client(), ticket).status_code == 200
    assert launch(client(), ticket).status_code == 403
    assert launch(client(), signed(offset=60)).status_code == 403
    assert launch(client(), signed(offset=19 - 300)).status_code == 403
    assert launch(client(), signed(43, offset=19)).status_code == 403
    monkeypatch.setattr(time, "time", lambda: now + 150)
    assert launch(client(), signed(offset=19)).status_code == 403
    assert launch(client(), ticket).status_code == 403
    assert launch(client(), signed()).status_code == 200


def test_no_clock_adjustment_from_failed_other_or_unreasonable_samples(
    tmp_path, client
):
    now = int(time.time())
    _clock_sample(tmp_path, now + 19, ok=False)
    _clock_sample(tmp_path, now + 19, method="sendMessage")
    _clock_sample(tmp_path, "malformed")
    _clock_sample(tmp_path, now + 90)
    _clock_sample(tmp_path, now - 20)
    assert launch(client(), signed(offset=18)).status_code == 403
    assert launch(client(), signed(offset=-310)).status_code == 403
    assert launch(client(), signed()).status_code == 200


@pytest.mark.parametrize(
    "demo,detail",
    [
        (True, "Сессия демо истекла. Нажмите «Повторить», чтобы продолжить."),
        (False, "Откройте приложение заново через бота"),
    ],
    ids=["demo", "personal"],
)
def test_expiry(client, monkeypatch, tmp_path, demo, detail):
    if demo:
        cfg = Config(tmp_path / "demo.db", demo=True, demo_port=8991)
        origin = "http://127.0.0.1:8991"
        c = TestClient(
            create_app(cfg),
            base_url=origin,
            headers={"Origin": origin},
            client=("127.0.0.1", 1),
        )
    else:
        c = client()

    def assert_unauthorized():
        response = c.get("/api/catalog")
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"detail": detail}

    assert_unauthorized()
    assert launch(c, "" if demo else signed()).is_success
    assert c.get("/api/catalog").is_success
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 86400)
    assert_unauthorized()


def test_wrong_origin_and_insecure_transport(client):
    c = client()
    data = {"init_data": signed()}
    for url, headers in [
        ("http://mini.example.org", {}),
        (URL, {"origin": "https://other.invalid"}),
        (URL, {"host": "other.invalid"}),
    ]:
        assert (
            c.post(url + "/api/session", json=data, headers=headers).status_code == 403
        )
    assert not c.cookies
    assert c.post("/api/session", json=data).status_code == 200
    assert c.post("/api/demo/reset", json={}).status_code == 403


def test_secrets_and_owner_binding(tmp_path, monkeypatch):
    reset = []
    monkeypatch.setitem(
        sys.modules,
        "assistant.answers",
        SimpleNamespace(reset=lambda repo: reset.append(repo.config.owner_id)),
    )
    cfg = Config(
        db_path=tmp_path / "p.db",
        demo=False,
        owner_id="42",
        bot_token=TOKEN,
        webapp_url=URL,
        model_key="private-value",
        model_url="https://provider.invalid",
    )
    assert all(
        value not in repr(cfg) for value in (TOKEN, cfg.model_key, cfg.model_url)
    )
    c = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    assert launch(c, signed()).is_success
    assert "private-value" not in c.get("/api/state").text
    from dataclasses import replace

    with pytest.raises(PermissionError):
        create_app(replace(cfg, owner_id="43"))
    rotated = TestClient(
        create_app(replace(cfg, bot_token="rotated")), base_url=URL, cookies=c.cookies
    )
    assert rotated.get("/api/state").status_code == 401
    assert c.post("/api/erase", json={}).is_success
    assert reset == ["42"]
    assert c.get("/api/state").status_code == 401


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("https://API.example.org:8443/path-secret/v1", "https://api.example.org:8443"),
        (
            "https://user:pass-secret@api.example.org:443/path-secret?key=q-secret#f-secret",
            "https://api.example.org",
        ),
        ("http://[::1]:8001/v1", "http://[::1]:8001"),
        ("http://remote.invalid/path-secret", None),
        ("https://broken:invalid/path-secret", None),
        ("https://broken%40example.org/path-secret", None),
        ("file:///path-secret", None),
    ],
)
def test_state_only_discloses_provider_origin(tmp_path, endpoint, expected):
    cfg = Config(
        tmp_path / "p.db",
        False,
        "42",
        bot_token=TOKEN,
        webapp_url=URL,
        model_url=endpoint,
        model_name="chat",
        model_key="k-secret",
        embedding_model="vectors",
    )
    c = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    assert c.get("/api/state").status_code == 401
    assert c.post("/api/settings", json={}).status_code == 401
    assert launch(c, signed()).is_success
    response = c.get("/api/state")
    state = response.json()
    assert state["model_origin"] == expected
    assert state["embedding_model"] == "vectors"
    assert "-secret" not in response.text
    assert set(state["settings"]) == {
        "model_enabled",
        "semantic_enabled",
        "retention_days",
        "model_name",
        "daily_budget_usd",
    }
    assert (
        c.post(
            "/api/settings",
            json=state["settings"] | {"settings_version": state["settings_version"]},
        ).json()
        == state["settings"]
    )


def test_csp_bundled_sdk_in_telegram_only(client):
    c = client()
    assert launch(c, signed()).is_success
    policy = c.get("/api/state").headers["content-security-policy"]
    assert "script-src 'self';" in policy and "connect-src 'self';" in policy
    assert "frame-ancestors https://web.telegram.org" in policy
    assert "unsafe-eval" not in policy


def test_provider_change_state_and_owner_only_cleanup(tmp_path):
    from dataclasses import replace

    from assistant._db import database

    cfg = Config(
        tmp_path / "personal.db",
        False,
        "42",
        bot_token=TOKEN,
        webapp_url=URL,
        model_name="same",
        model_url="https://first.example/private",
        model_key="k-secret",
    )
    c = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    assert launch(c, signed()).is_success
    state = c.get("/api/state").json()
    assert (
        state["model_origin"] == "https://first.example"
        and state["embedding_model"] == "same"
    )
    enabled = state["settings"] | {"model_enabled": True, "semantic_enabled": True}
    initial_form = enabled | {"settings_version": state["settings_version"]}
    previous = initial_form | {"model_config_version": state["model_config_version"]}
    assert c.post("/api/settings", json=initial_form).status_code == 409
    assert c.post("/api/settings", json=previous).json() == enabled
    with database(cfg.db_path, write=True) as db:
        db.execute("""INSERT INTO ai_vector(version,provider,vector)
                   SELECT 'v',json_extract(data,'$.provider'),x'01' FROM mini_items WHERE kind='settings'""")
    outsider = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    for path, body in [("settings", state["settings"]), ("erase", {})]:
        assert outsider.post("/api/" + path, json=body).status_code == 401
    assert c.get("/api/state").json()["settings"] == enabled
    with database(cfg.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM ai_vector").fetchone()[0] == 1
    second = TestClient(
        create_app(replace(cfg, model_url="https://second.example/private")),
        base_url=URL,
        headers={"origin": URL},
        cookies=c.cookies,
    )
    after = second.get("/api/state").json()
    assert after["model_origin"] == "https://second.example"
    assert after["settings"] == state["settings"]
    with database(cfg.db_path) as db:
        assert not db.execute("SELECT * FROM ai_vector").fetchall()
    assert second.post("/api/settings", json=previous).status_code == 409
    assert c.post("/api/settings", json=previous).status_code == 409
    approved = enabled | {
        "model_config_version": after["model_config_version"],
        "settings_version": after["settings_version"],
    }
    assert (
        second.post(
            "/api/settings",
            json=approved | {"model_config_version": state["model_config_version"]},
        ).status_code
        == 409
    )
    assert second.post("/api/settings", json=approved).json() == enabled
    assert second.post("/api/erase", json={}).is_success
    with database(cfg.db_path) as db:
        for table in ["mini_items", "ai_vector", "mini_sessions"]:
            assert not db.execute(f"SELECT * FROM {table}").fetchall()


def test_approval_is_bound_to_hidden_config_changes_and_no_retention_side_effects(
    tmp_path,
):
    from dataclasses import replace

    from assistant._db import database

    cfg = Config(
        tmp_path / "p.db",
        False,
        "42",
        bot_token=TOKEN,
        webapp_url=URL,
        model_name="same",
        model_url="https://a.example/tenant-A",
    )

    def start(config):
        return TestClient(create_app(config), base_url=URL, headers={"origin": URL})

    first = start(cfg)
    assert launch(first, signed()).is_success
    state = first.get("/api/state").json()
    token = state["model_config_version"]
    assert token and "tenant" not in str(state)
    old = state["settings"] | {
        "model_enabled": True,
        "model_config_version": token,
        "settings_version": state["settings_version"],
        "retention_days": 1,
    }
    second = start(replace(cfg, model_url="https://a.example/tenant-B"))
    second.cookies.update(first.cookies)
    after = second.get("/api/state").json()
    assert after["model_origin"] == state["model_origin"]
    assert after["model_config_version"] != token
    for client in (first, second):
        response = client.post("/api/settings", json=old)
        assert response.status_code == 409 and "измен" in response.json()["detail"]
    with database(cfg.db_path) as db:
        assert db.execute("SELECT retention FROM data_state").fetchone()[0] == 90
    third = start(cfg)
    third.cookies.update(first.cookies)
    assert third.post("/api/settings", json=old).status_code == 409
    # A provider change cannot strand a legitimate erase halfway through.
    assert second.post("/api/erase", json={}).is_success
    assert third.get("/api/state").status_code == 401


def test_source_permissions_and_digest_feedback(tmp_path):
    from assistant.store import Store

    cfg = Config(tmp_path / "p.db", False, "42", bot_token=TOKEN, webapp_url=URL)
    c = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    assert launch(c, signed()).is_success
    store = Store(cfg.db_path)
    store.set_connected(True)
    store.register(
        {"id": "a", "title": "A", "kind": "group", "allowed": True, "topics": []},
        rights={
            "collect": True,
            "index": True,
            "model": False,
            "mcp": True,
            "deliver": True,
            "expires_at": "2099-01-01T00:00:00Z",
            "basis": "test",
            "authors": ["1"],
        },
    )
    source = c.post(
        "/api/sources",
        json={
            "selection_version": c.get("/api/catalog").json()[0]["selection_version"],
            "dialog_id": "a",
            "topic_ids": [],
            "since": "2020-01-01",
            "label": "",
            "context": "",
        },
    ).json()
    assert source["model_allowed"] is False and source["delivery_allowed"] is True
    current = c.get("/api/state").json()["sources"][0]
    assert current["model_allowed"] is False and current["delivery_allowed"] is True
    data = {
        "title": "Test",
        "source_ids": ["a"],
        "days": [1],
        "time": "09:00",
        "timezone": "UTC",
        "delivery": "notice",
        "prompt": "",
        "enabled": True,
    }
    for path in ("/api/digests", "/api/preview"):
        denied = c.post(path, json=data)
        assert denied.status_code == 403 and "модел" in denied.json()["detail"]


def test_approval_since_is_public_and_policy_edits_invalidate_forms(tmp_path):
    from datetime import UTC, datetime, timedelta

    from assistant.store import Store

    cfg = Config(tmp_path / "p.db", False, "42", bot_token=TOKEN, webapp_url=URL)
    c = TestClient(create_app(cfg), base_url=URL, headers={"origin": URL})
    assert launch(c, signed()).is_success
    store = Store(cfg.db_path)
    store.set_connected(True)
    day = datetime.now(UTC).date()
    since = (day - timedelta(days=7)).isoformat()
    dialog = {"id": "a", "title": "A", "kind": "group", "allowed": True, "topics": []}
    rights = {
        "collect": True,
        "index": True,
        "model": True,
        "mcp": True,
        "deliver": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "basis": "private-approval",
        "authors": ["1"],
        "since": since,
    }
    store.register(dialog, rights=rights)
    row = c.get("/api/catalog").json()[0]
    assert row["min_since"] == since and "private-approval" not in str(row)
    data = {
        "dialog_id": "a",
        "topic_ids": [],
        "since": (day - timedelta(days=30)).isoformat(),
        "label": "",
        "context": "",
        "selection_version": row["selection_version"],
    }
    result = c.post("/api/sources", json=data)
    assert result.status_code == 403 and since in result.json()["detail"]
    selected = c.post("/api/sources", json=data | {"since": since}).json()
    assert selected["min_since"] == since
    assert c.get("/api/state").json()["sources"][0]["min_since"] == since
    store.register(dialog, rights=rights | {"since": day.isoformat()})
    stale = data | {
        "selection_version": selected["selection_version"],
        "since": day.isoformat(),
    }
    assert c.post("/api/sources", json=stale).status_code == 409
    assert c.get("/api/catalog").json()[0]["min_since"] == day.isoformat()


def test_embedded_session_partitioned_only_after_verified_personal_launch(client):
    top = client()
    native = launch(top, signed(query_id="native"))
    assert native.is_success
    assert "partitioned" not in native.headers["set-cookie"].lower()
    assert "__Host-mini_session" in top.cookies
    c = client()
    request = {"init_data": signed(query_id="web"), "embedded": True}
    for wrong in (
        {"origin": "https://web.telegram.org"},
        {"sec-fetch-site": "cross-site"},
    ):
        assert c.post("/api/session", json=request, headers=wrong).status_code == 403
    assert (
        c.post("/api/session", json={"init_data": "", "embedded": True}).status_code
        == 403
    )
    assert not c.cookies
    response = c.post(
        "/api/session", json=request, headers={"sec-fetch-site": "same-origin"}
    )
    assert response.status_code == 200
    assert response.json() == {"mode": "personal", "name": "Ира"}
    (header,) = response.headers.get_list("set-cookie")
    assert header.startswith("__Host-mini_frame=")
    flags = {s.strip().lower() for s in header.split(";")[1:]}
    assert {"secure", "httponly", "path=/", "samesite=none", "partitioned"} <= flags
    assert not any(flag.startswith("domain=") for flag in flags)
    assert c.get("/api/state").is_success
    assert (
        c.get("/api/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    )
    assert (
        client().post("/api/session", json=request | {"embedded": False}).status_code
        == 403
    )
    # Cookies for two contexts must not be confused by parser ordering.
    token = c.cookies["__Host-mini_frame"]
    for cookies in [
        f"__Host-mini_session={token}",
        f"__Host-mini_frame=invalid; __Host-mini_frame={token}",
        f"__Host-mini_session={top.cookies['__Host-mini_session']}; __Host-mini_frame={token}",
    ]:
        assert (
            client().get("/api/state", headers={"cookie": cookies}).status_code == 401
        )
    assert top.get("/api/state").is_success
