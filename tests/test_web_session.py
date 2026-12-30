"""A site's one-time proof of browser possession is never a Telegram credential."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from test_account_sync import linked as linked  # noqa: PLC0414
from test_study_sync import study as study  # noqa: PLC0414

from assistant.api import create_app
from assistant.auth import Sessions

KEY = "ac" * 32
HASH = hashlib.sha256(KEY.encode("ascii")).hexdigest()


@pytest.fixture
def web(study, linked):
    repo, _, _ = study
    app = create_app(repo.config)
    origin = repo.config.api_origin()
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as api:
        yield api, linked, Sessions(repo.config)


def test_no_public_approval_no_demo_no_unsigned_launch(web):
    api, _, _ = web
    for action in ("grant", "approve", "claim", "begin", "issue", "status", "verify"):
        assert api.post(
            "/api/browser/" + action, json={"challenge": HASH}
        ).status_code in (401, 403, 404)
    assert api.post("/api/session", json={"init_data": ""}).status_code == 403
    response = api.post("/api/browser/login", json={"verifier": KEY})
    assert response.status_code == 403 and "set-cookie" not in response.headers
    assert api.get("/api/state").status_code == 401
    assert (
        api.post(
            "/api/browser/login", json={"verifier": KEY, "password": "invalid"}
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/api/browser/login",
            json={"verifier": KEY},
            headers={"Origin": "http://127.0.0.1:8767"},
        ).status_code
        == 403
    )


def test_private_grant_only_after_reader_confirmation_and_bound_cookie(web):
    from assistant import browser_login as login

    api, c, s = web
    with pytest.raises(PermissionError):
        login.approve(s, HASH)
    c.status("loading")
    login.approve(s, HASH)
    assert api.post("/api/browser/login", json={"verifier": HASH}).status_code == 403
    assert (
        api.post("/api/browser/login", json={"verifier": "b" * 64}).status_code == 403
    )
    r = api.post("/api/browser/login", json={"verifier": KEY})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert r.headers["cache-control"] == "no-store"
    cookie = r.headers["set-cookie"]
    assert (
        s.cookie + "=" in cookie
        and "SameSite=strict" in cookie
        and "Secure" in cookie
        and "HttpOnly" in cookie
    )
    assert KEY not in cookie and HASH not in cookie
    assert api.get("/api/state").json()["browser_session"] is True
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403
    assert api.get("/api/state").status_code == 200
    stolen = api.cookies.get(s.cookie)
    assert api.post("/api/browser/logout", json={}).status_code == 200
    assert s.resolve(stolen) is None
    assert api.get("/api/state").status_code == 401


def test_close_revoke_and_late_exchange_are_consistent(web):
    from assistant import browser_login as login

    api, c, s = web
    c.status("loading")
    login.approve(s, HASH)
    with patch("time.time", return_value=3_000_000_000):
        assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403
    login.approve(s, HASH)
    c.detach()
    c.status("loading")
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403
    login.approve(s, HASH)
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 200
    assert api.get("/api/state").status_code == 200
    c.detach()
    assert api.get("/api/state").status_code == 401
    c.status("loading")
    login.approve(s, HASH)
    s.clear()
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403


def test_one_consumer_and_rotation(web):
    from assistant import browser_login as login

    _, c, s = web
    c.status("loading")
    login.approve(s, HASH)
    for attr in [
        {"owner_id": "43"},
        {"bot_token": "another"},
        {"webapp_url": "https://other.example.org/"},
    ]:
        with pytest.raises(PermissionError):
            login.redeem(Sessions(replace(s.config, **attr)), KEY)

    def exchange(_):
        try:
            return login.redeem(s, KEY)
        except PermissionError:
            return None

    with ThreadPoolExecutor(5) as pool:
        tokens = list(filter(None, pool.map(exchange, range(5))))
    assert len(tokens) == 1 and s.resolve(tokens[0]) == "Сова · Веб"
    with patch("time.time", return_value=3_000_000_000):
        assert not s.resolve(tokens[0])


def test_limited_owner_endpoint_rejects_malformed_and_expired_pairs(web):
    from assistant import browser_login as login

    api, c, s = web
    c.status("loading")
    for value in [KEY + "\n", "hello", None, {}, KEY + "1", "Z" * 64]:
        with pytest.raises((PermissionError, ValueError)):
            login.approve(s, value)
    login.approve(s, HASH)
    with c.store._db(True) as db:
        db.execute("UPDATE account_state SET heartbeat='1999'")
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403
    c.status("loading")
    login.approve(s, HASH)
    c.store.set_connected(False)
    assert api.post("/api/browser/login", json={"verifier": KEY}).status_code == 403
