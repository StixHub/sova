"""Loopback HTTP and cross-service setup handoff, offline only."""

import hashlib
import threading
from contextlib import contextmanager

import httpx
from fastapi.testclient import TestClient
from test_setup_site import APP, KEY, ok

from assistant.api import create_app
from assistant.auth import Sessions
from assistant.home_reader import home_catalog
from assistant.local_settings import Installation, Options
from assistant.standalone import configuration, enabled, grant, serve_gate
from assistant.store import Store
from connector.server import server
from connector.setup import SetupSite


@contextmanager
def serve(http):
    with http:
        t = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
        t.start()
        try:
            yield
        finally:
            http.shutdown()
            t.join()


def test_setup_actions_require_a_claim_and_are_absent_on_the_legacy_site(tmp_path):
    (tmp_path / "index.html").write_text('<html lang="ru"></html>')
    with httpx.Client(transport=httpx.MockTransport(ok)) as provider:
        site = SetupSite(Installation(tmp_path / "config"), provider)
        http = server(tmp_path, 0, site, home=True, portal=18778)
        with serve(http), httpx.Client(base_url=http.origin, trust_env=False) as c:
            assert 'data-portal="18778"' in c.get("/connect").text
            h = {"Origin": http.origin, "X-Sova-Tab": KEY}

            def post(action, **data):
                return c.post("/private/" + action, json=data, headers=h)

            assert post("setup").status_code == 401
            assert post("claim", grant=site.new_launch()).is_success
            state = post("setup").json()
            assert state["step"] == "telegram"
            assert post("telegram", revision=state["revision"], **APP).is_success
            assert APP["api_hash"] not in post("setup").text
            assert post("logout").is_success
            assert post("setup").status_code == 401
        from connector.control import Site

        with_other = server(tmp_path, 0, Site(), home=True)
        with (
            serve(with_other),
            httpx.Client(base_url=with_other.origin, trust_env=False) as c,
        ):
            assert c.post("/private/setup", json={}).status_code == 404


def test_gate_is_bound_to_matching_revision_and_one_time_browser_entry(
    tmp_path, monkeypatch
):
    import tempfile
    from pathlib import Path

    monkeypatch.setenv("SOVA_SETUP_PORT", "18777")
    monkeypatch.setenv("SOVA_WEB_PORT", "18778")
    cfg = Options(app="d" * 32, step="ready", revision="e" * 32)
    system = configuration(tmp_path / "db", 42, cfg)
    assert system.api_origin() == "http://127.0.0.1:18778"
    catalog = home_catalog(Store(system.db_path), 42)
    catalog.status("loading")
    session = Sessions(system)
    value = "2" * 64
    challenge = hashlib.sha256(value.encode()).hexdigest()
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        path = Path(work) / "gate.sock"
        with serve_gate(session, cfg, path):
            assert not grant(challenge, Options(), path)
            assert grant(challenge, cfg, path)
    assert not grant(challenge, cfg, path)
    with TestClient(
        create_app(system),
        base_url=system.api_origin(),
        headers={"Origin": system.api_origin()},
        client=("127.0.0.1", 3333),
    ) as c:
        if (Path(__file__).parents[1] / "web/dist/index.html").exists():
            assert 'name="sova-setup" content="18777"' in c.get("/connect").text
        reply = c.post("/api/browser/login", json={"verifier": value})
        assert reply.status_code == 200
        assert c.post("/api/browser/login", json={"verifier": value}).status_code == 403
        state = c.get(
            "/api/state", headers={"X-Sova-Browser": reply.json()["session"]}
        ).json()
        assert state["home_setup"]["timezone"] == "UTC"
        assert state["home_setup"]["bot"] is None
        assert "app" not in state["home_setup"]


def test_roles_wait_for_setup_and_do_not_need_a_bot_or_model():
    opts = Options()
    roles = {"web", "writer", "reader", "bot", "jobs"}
    assert not any(enabled(r, opts) for r in roles)
    opts = Options(app="d" * 32)
    assert {r for r in roles if enabled(r, opts)} == {"reader"}
    opts = Options(app="d" * 32, step="ready")
    assert {r for r in roles if enabled(r, opts)} == {"reader", "web", "jobs"}
