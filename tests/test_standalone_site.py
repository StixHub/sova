"""Opt-in owner Mini App. Offline signed launch fixtures only."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import test_auth
from fastapi.testclient import TestClient

from assistant import home_bot, standalone
from assistant.api import create_app
from assistant.home_reader import home_catalog
from assistant.local_settings import Bot, Options
from assistant.store import Store

SITE = "https://sova.example.org"
TOKEN = "1234567:" + "t" * 36


@pytest.fixture
def ready(tmp_path, monkeypatch):
    cfg = Options(
        app="1" * 32,
        step="ready",
        bot=Bot(id=1234567, username="ExampleBot", secret="2" * 32),
    )
    monkeypatch.setenv("SOVA_MINIAPP", f"{cfg.bot.id} {SITE}")
    monkeypatch.setattr(test_auth, "TOKEN", TOKEN)
    return cfg


@pytest.mark.parametrize(
    "address",
    (
        "http://example.org",
        "https://127.0.0.1",
        "https://example.org:8080",
        "https://example.org/#123",
        "https://test:me@example.org",
        "https://-example.org",
        "https://example.org?q=x",
        "https://example.org/x",
        "https://example.org\\path",
        "https://example.org\n",
        "https://localhost",
    ),
)
def test_requires_a_dedicated_https_origin(ready, address):
    from assistant.home_site import binding

    with pytest.raises(ValueError):
        binding(ready, address)


def test_separate_service_requires_explicit_opt_in_and_matching_bot(ready, monkeypatch):
    from assistant.home_site import binding, origin

    assert binding(ready, SITE + "/") == f"1234567 {SITE}"
    assert origin(ready) == SITE
    assert standalone.enabled("miniapp", ready)
    changed = ready.model_copy(
        update={"bot": ready.bot.model_copy(update={"id": 1234568})}
    )
    assert not origin(changed)
    assert not standalone.enabled("miniapp", changed)
    assert not standalone.enabled("miniapp", ready.model_copy(update={"bot": None}))
    with pytest.raises(ValueError):
        binding(Options(), SITE)
    monkeypatch.delenv("SOVA_MINIAPP")
    assert not standalone.enabled("miniapp", ready)
    assert standalone.enabled("bot", ready)


def test_site_consumes_only_signed_owner_launch_and_uses_same_archive(ready, tmp_path):
    from assistant.home_site import configuration

    path = tmp_path / "db"
    c = home_catalog(Store(path), 42, first_owner=True)
    c.status("loading")
    cfg = configuration(path, 42, ready, TOKEN)
    assert not cfg.setup_port and not cfg.home_key
    headers = {"origin": SITE}
    with TestClient(create_app(cfg), base_url=SITE, headers=headers) as app:
        assert app.get("/api/state").status_code == 401
        assert app.get("/connect").status_code == 404
        assert (
            app.post("/api/browser/login", json={"verifier": "0" * 64}).status_code
            == 404
        )
        assert (
            app.post(
                "/api/session", json={"init_data": test_auth.signed(41)}
            ).status_code
            == 403
        )
        assert (
            app.post("/api/session", json={"init_data": test_auth.signed()}).status_code
            == 200
        )
        reply = app.get("/api/state")
        assert reply.status_code == 200
        assert TOKEN not in reply.text and ready.bot.secret not in reply.text
        assert reply.json()["home_setup"]["bot"]["username"] == "ExampleBot"
        assert not reply.json()["browser_session"]
        assert app.post("/api/account/begin", json={"tab": "f" * 32}).status_code == 403
        assert (
            app.get("/api/state", headers={"host": "elsewhere.example.org"}).status_code
            == 403
        )
    with TestClient(create_app(cfg), base_url=SITE.replace("https:", "http:")) as app:
        assert app.get("/api/state").status_code == 403
    with pytest.raises(ValueError):
        configuration(path, 42, ready, "1234568:" + "t" * 36)


def test_bot_buttons_only_use_own_opt_in_site(ready, tmp_path, monkeypatch):
    db = tmp_path / "db"
    home_catalog(Store(db), 42, first_owner=True)
    repo = home_bot.repository(db, 42, TOKEN, installation=ready)
    tg = home_bot.Notifications(repo.config, Mock())
    send = Mock(return_value={"message_id": 1})
    monkeypatch.setattr(tg, "call", send)
    tg.send("Готово", history=True)
    key = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
    assert key["web_app"]["url"] == SITE + "?view=history"
    assert key["style"] == "primary" and "🗞" in key["text"]
    monkeypatch.delenv("SOVA_MINIAPP")
    tg.send("Готово")
    assert "reply_markup" not in send.call_args.kwargs


def test_private_endpoint_has_no_tcp_listener(tmp_path):
    import socket
    import tempfile

    from assistant.home_site import listen

    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        path = Path(work) / "miniapp.sock"
        with listen(path) as sock:
            assert sock.family == socket.AF_UNIX
            assert path.is_socket() and path.stat().st_mode & 0o777 == 0o600
        assert not path.exists()
        path.write_text("owner data")
        with pytest.raises(FileExistsError), listen(path):
            pytest.fail()
        assert path.read_text() == "owner data"


def test_socket_starts_private_on_filesystems_without_chmod(monkeypatch):
    import os
    import tempfile

    from assistant.home_site import listen

    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        path = Path(work) / "miniapp.sock"
        original = Path.chmod

        def unsupported(self, *args, **kwargs):
            if self == path:
                raise OSError("filesystem cannot chmod sockets")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "chmod", unsupported)
        old = os.umask(0o022)
        try:
            with listen(path):
                assert path.stat().st_mode & 0o777 == 0o600
                assert os.umask(0o022) == 0o022
        finally:
            os.umask(old)


def test_owner_help_reflects_available_paths_and_generic_archive(
    ready, tmp_path, monkeypatch
):
    from assistant import bot

    db = tmp_path / "db"
    home_catalog(Store(db), 42, first_owner=True)
    repo = home_bot.repository(db, 42, TOKEN, installation=ready)
    sent = []
    message = {"chat": {"type": "private", "id": 42}, "from": {"id": 42}}
    for n, cmd in enumerate(("/start", "/help", "/unsupported"), 1):
        bot.handle(
            repo, {"update_id": n, "message": {**message, "text": cmd}}, sent.append
        )
        assert "Открыть Сову" in sent[-1]
        assert "🦉" in sent[-1] and "<strong>" in sent[-1].classic_html
        assert "<strong>" not in str(sent[-1])
        assert "/search" in sent[-1] and "ВКР" not in sent[-1]
        assert "модель" in sent[-1].lower()
    monkeypatch.delenv("SOVA_MINIAPP")
    bot.handle(
        repo, {"update_id": 4, "message": {**message, "text": "/start"}}, sent.append
    )
    assert "Открыть Сову" not in sent[-1]
    assert "командой open" in sent[-1] and "ВКР" not in sent[-1]
    assert "/source" in sent[-1]


def test_removing_a_bot_retires_its_miniapp_without_closing_local_browser(
    ready, tmp_path
):
    from assistant.home_site import configuration
    from assistant.settings import SettingsRepo

    path = tmp_path / "db"
    store = Store(path)
    home_catalog(store, 42, first_owner=True)
    cfg = configuration(path, 42, ready, TOKEN)
    with TestClient(create_app(cfg), base_url=SITE, headers={"origin": SITE}) as app:
        assert (
            app.post("/api/session", json={"init_data": test_auth.signed()}).status_code
            == 200
        )
        assert app.get("/api/state").status_code == 200
        with store._db(True) as db:
            db.execute("INSERT INTO mini_sessions VALUES('local', 'Owner', 4000000000)")
            db.execute("INSERT INTO browser_sessions VALUES('local')")
        SettingsRepo(
            store,
            standalone.configuration(path, 42, ready.model_copy(update={"bot": None})),
        )
        with store._db() as db:
            assert [r[0] for r in db.execute("SELECT digest FROM mini_sessions")] == [
                "local"
            ]
        assert app.get("/api/state").status_code in (401, 403)
        assert (
            app.post(
                "/api/session", json={"init_data": test_auth.signed(query_id="new")}
            ).status_code
            == 403
        )
