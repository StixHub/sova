"""Independent owner installation. No inherited archive, live login or Bot API."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_account_sync import choose, client, msg, user
from test_account_sync import linked as linked  # noqa: PLC0414
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers, browser_login, digests
from assistant.account_catalog import snapshot
from assistant.account_sync import inventory, read_page
from assistant.auth import Sessions
from assistant.settings import SettingsRepo
from assistant.store import Store

ORIGIN = "http://127.0.0.1:8768"
VERIFIER = "1" * 64
CHALLENGE = hashlib.sha256(VERIFIER.encode()).hexdigest()


def test_empty_install_is_owner_bound_and_never_takes_over_an_archive(tmp_path, linked):
    from assistant.home_reader import home_catalog

    store = Store(tmp_path / "home.db")
    for owner in [0, -42, 4.2, True, "42"]:
        with pytest.raises((ValueError, PermissionError)):
            home_catalog(store, owner)
    with pytest.raises(PermissionError):
        home_catalog(linked.store, linked.owner)
    c = home_catalog(store, 42)
    assert c.store.connected() and not c.store.catalog()
    assert snapshot(store)["status"] == "idle"
    with pytest.raises(PermissionError):
        home_catalog(store, 88)
    again = home_catalog(Store(store.path), 42)
    assert again.signature == c.signature
    assert snapshot(store)["revision"] == snapshot(again.store)["revision"]
    with pytest.raises(PermissionError):
        home_catalog(Store(tmp_path / "demo", demo=True), 42)


@pytest.mark.asyncio
async def test_standalone_read_scope_is_persistent_and_disconnect_purges(tmp_path):
    from assistant.home_reader import home_catalog
    from connector.home import home_config

    config = home_config(tmp_path / "home.db", 42)
    c = home_catalog(Store(config.db_path), 42)
    repo = SettingsRepo(c.store, config, authoritative=True)
    tg = client(user(77, username="DesignOffice"), user(91, username="OtherChat"))
    c.status("loading")
    peers = await inventory(c, tg)
    assert len(c.store.catalog()) == 2 and not c.store.sources()
    assert not c.jobs() and not tg.get_messages.called
    sid = choose(c)
    assert c.jobs() == [sid]
    tg.get_messages.return_value = [
        msg(7, "Согласовали макет сайта. Правки до пятницы.")
    ]
    await read_page(c, tg, peers[sid], sid)
    assert c.store.search("макет")[0]["id"] == "7"
    assert answers.ask(repo, "Что нового?", [sid])["sources"][0]["id"] == "7"
    d = {
        "title": "Дом",
        "source_ids": [sid],
        "prompt": "",
        "time": "17:00",
        "days": [1],
        "timezone": "Europe/Moscow",
        "delivery": "text",
        "enabled": True,
    }
    assert digests.preview(repo, d)["sources"][0]["id"] == "7"
    assert not c.store.allowed(sid, "model") and not c.store.allowed(sid, "mcp")
    again = home_catalog(Store(config.db_path), 42)
    assert again.store.search("макет")
    again.detach()
    assert not c.store.catalog() and not c.store.sources()
    assert not c.store.search("макет")
    with pytest.raises(PermissionError):
        home_catalog(Store(config.db_path), 91)


@pytest.fixture
def home(tmp_path):
    from assistant.api import create_app
    from assistant.home_reader import home_catalog
    from connector.home import home_config

    cfg = home_config(tmp_path / "db", 42)
    c = home_catalog(Store(cfg.db_path), 42)
    app = create_app(cfg)
    sessions = Sessions(cfg)
    with TestClient(
        app, base_url=ORIGIN, headers={"Origin": ORIGIN}, client=("127.0.0.1", 3421)
    ) as api:
        yield c, sessions, api


@pytest.mark.asyncio
async def test_native_sync_recovers_missing_channel_link_and_keeps_the_turn(home):
    from types import SimpleNamespace
    from uuid import uuid4

    from telethon import types

    from assistant import conversations

    catalog, sessions, _ = home
    repo = SettingsRepo(catalog.store, sessions.config)
    channel = types.Channel(
        id=123,
        title="Студия",
        photo=types.ChatPhotoEmpty(),
        date=datetime.now(UTC),
        megagroup=True,
        username="DesignOffice",
    )
    tg = client(
        SimpleNamespace(
            entity=channel, input_entity=types.InputPeerChannel(123, 1), archived=False
        )
    )
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    item = msg(7, "Согласовали макет сайта.")
    item.peer_id = types.PeerChannel(123)
    tg.get_messages.return_value = [item]
    await read_page(catalog, tg, peers[sid], sid)
    with catalog.store._db(True) as db:
        db.execute("UPDATE data_message SET link=NULL WHERE sid=?", (sid,))
    answer = conversations.submit(repo, "Что нового?", [sid], None, str(uuid4()))
    source = answer["sources"][0]
    assert not source.get("link")
    await read_page(catalog, tg, peers[sid], sid)
    history = conversations.detail(repo, answer["conversation_id"])
    restored = history["turns"][0]["answer"]["sources"][0]
    assert restored["version"] == source["version"]
    assert restored["link"] == "https://t.me/c/123/7"


def approve(c, sessions, api):
    with pytest.raises(PermissionError):
        browser_login.approve(sessions, CHALLENGE)
    c.status("loading")
    browser_login.approve(sessions, CHALLENGE)
    result = api.post("/api/browser/login", json={"verifier": VERIFIER})
    assert result.status_code == 200 and result.json()["ok"]
    assert "set-cookie" not in result.headers
    secret = result.json()["session"]
    assert len(secret) == 43
    assert (
        api.post("/api/browser/login", json={"verifier": VERIFIER}).status_code == 403
    )
    return {"X-Sova-Browser": secret}


def test_home_portal_one_tab_no_cookie_no_miniapp_logout(home):
    c, sessions, api = home
    assert not sessions.config.bot_token
    assert api.get("/api/state").status_code == 401
    assert api.post("/api/session", json={"init_data": ""}).status_code == 403
    auth = approve(c, sessions, api)
    state = api.get("/api/state", headers=auth).json()
    assert state["browser_session"] and state["mode"] == "personal"
    assert state["account_catalog"]["linked"]
    assert api.get("/api/catalog").status_code == 401
    assert (
        api.get(
            "/api/state",
            headers={"Cookie": f"{sessions.cookie}={auth['X-Sova-Browser']}"},
        ).status_code
        == 401
    )
    assert (
        api.post("/api/account/begin", json={"tab": "a" * 32}, headers=auth).status_code
        == 403
    )
    assert api.post("/api/browser/logout", headers=auth, json={}).status_code == 200
    assert api.get("/api/state", headers=auth).status_code == 401


def test_home_rejects_nonlocal_requests_and_disconnect_revokes(home):
    c, sessions, api = home
    auth = approve(c, sessions, api)
    for extra in (
        {"Origin": "https://portal.example.test"},
        {"Host": "127.0.0.1:8767"},
        {"Host": "host.docker.internal:8768"},
        {"Host": "localhost:8768"},
        {"Sec-Fetch-Site": "cross-site"},
        {"X-Forwarded-Host": "attacker.invalid"},
    ):
        assert api.get("/api/state", headers=auth | extra).status_code == 403
    assert api.get(
        "/api/state", headers=[*auth.items(), *auth.items()]
    ).status_code in (401, 403)
    with TestClient(
        api.app, base_url=ORIGIN, headers=auth, client=("8.8.8.8", 344)
    ) as public:
        assert public.get("/api/state").status_code == 403
    c.detach()
    assert api.get("/api/state", headers=auth).status_code == 401


def test_home_expired_reader_may_not_approve(home):
    c, sessions, _api = home
    c.status("loading")
    with c.store._db(True) as db:
        db.execute(
            "UPDATE account_state SET heartbeat=?",
            ((datetime.now(UTC) - timedelta(minutes=3)).isoformat(),),
        )
    with pytest.raises(PermissionError):
        browser_login.approve(sessions, CHALLENGE)


def test_home_portal_requires_a_matching_installed_owner(tmp_path, linked):
    from assistant.api import create_app
    from assistant.home_reader import home_catalog
    from connector.home import home_config

    db = tmp_path / "home.db"
    with pytest.raises(PermissionError):
        create_app(home_config(db, 42))
    with pytest.raises(PermissionError):
        create_app(home_config(linked.store.path, linked.owner))
    home_catalog(Store(db), 42)
    with pytest.raises(PermissionError):
        create_app(home_config(db, 43))
    create_app(home_config(db, 42))


def test_home_key_is_a_private_runtime_option_and_cannot_enable_mini_app(tmp_path):
    from dataclasses import replace

    from connector.home import home_config

    cfg = home_config(tmp_path / "home.db", 42)
    assert cfg.home_key and cfg.home_key not in repr(cfg)
    assert cfg.api_origin() == ORIGIN
    for changes in (
        {"bot_token": "invalid"},
        {"webapp_url": "https://example.org"},
        {"demo": True},
        {"model_url": "https://example.com"},
    ):
        with pytest.raises(ValueError):
            replace(cfg, **changes)


def test_docker_control_channel_only_on_private_socket(tmp_path, monkeypatch):
    import json
    import socket
    import subprocess

    from test_desktop import example
    from test_owner_web import QR

    from connector.home import HomePipe

    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **k: pytest.fail("No SSH or shell")
    )
    monkeypatch.chdir(tmp_path)
    path = "home.sock"
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(path))
        sock.listen()
        pipe = HomePipe(False, path)
        with sock.accept()[0] as peer:
            assert peer.recv(64) == b"status\n" and pipe.poll() is None
            peer.sendall(b'{"status":"idle"}\n')
            assert pipe.poll() == {"status": "idle"}
            pipe.close()
            assert peer.recv(10) == b""
        pipe = HomePipe(True, path)
        with sock.accept()[0] as peer:
            assert peer.recv(64) == b"start\n"
            with pytest.raises(ValueError):
                pipe.write_proof(b'{"password":"not-a-login"}\n')
            events = [QR, {"status": "clear"}, example()]
            payload = b"".join(json.dumps(e).encode() + b"\n" for e in events)
            peer.sendall(payload[:31])
            assert pipe.poll() is None
            peer.sendall(payload[31:])
            assert [pipe.poll() for _ in events] == events
            proof = json.dumps({"A": "ab" * 256, "M1": "ef" * 32}).encode() + b"\n"
            pipe.write_proof(proof)
            assert peer.recv(1024) == proof
            with pytest.raises(ValueError):
                pipe.write_proof(proof)
            peer.sendall(b'{"status":"connected"}\n')
            assert pipe.poll() == {"status": "connected"}
        pipe.close()


def test_standalone_client_only_targets_local_portal(tmp_path):
    import threading

    import httpx

    from connector.control import Site
    from connector.server import server

    (tmp_path / "index.html").write_text('<html lang="ru"><body>Сова</body></html>')
    with server(tmp_path, 0, Site(), home=True) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=srv.origin, trust_env=False) as c:
                response = c.get("/connect")
                assert response.status_code == 200
                assert 'data-home="true"' in response.text and "Сова" in response.text
                assert (
                    c.get("/connect", headers={"Host": "127.0.0.1:8768"}).status_code
                    == 403
                )
                assert (
                    c.get(
                        "/connect", headers={"X-Forwarded-Host": "127.0.0.1"}
                    ).status_code
                    == 403
                )
        finally:
            srv.shutdown()
            thread.join()


def test_notification_bot_cannot_sign_in_and_requires_verified_owner(tmp_path):
    import httpx
    from test_bot import update

    from assistant import bot, home_bot
    from assistant.home_reader import home_catalog

    path = tmp_path / "home.db"
    store = Store(path)
    c = home_catalog(store, 42)
    assert home_bot.availability(store) == "off"
    token = "123456:" + "x" * 36
    repo = home_bot.repository(path, 42, token)
    records = []

    def fixture(req):
        method = req.url.path.rsplit("/", 1)[-1]
        records.append(method)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "getMe": {"id": 123456, "is_bot": True},
                    "getWebhookInfo": {"url": ""},
                    "getUpdates": [],
                }[method],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(fixture)) as client_:
        service = home_bot.connect(repo, client_)
        assert records == ["getMe", "getWebhookInfo"]
        assert home_bot.availability(store) == "start"
        sent = []
        bot.handle(repo, update(1, "/start", sender=8), sent.append)
        bot.handle(repo, update(2, "/start", kind="group"), sent.append)
        assert not sent and home_bot.availability(store) == "start"
        bot.handle(repo, update(3, "/start"), sent.append)
        assert "браузер" in sent[-1] and "Mini App" not in sent[-1]
        assert home_bot.availability(store) == "ready"
        assert not snapshot(store)["linked"]
        bot.handle(repo, update(4, "/connect"), sent.append)
        assert "Сова.html" in sent[-1] and "пароль" in sent[-1]
        assert records == ["getMe", "getWebhookInfo"]
        assert home_bot.availability(store) == "ready"
        bot.poll(repo, service)
        assert records[-1] == "getUpdates"
        assert not snapshot(c.store)["linked"]
        with store._db(True) as db:
            db.execute("UPDATE home_bot SET observed=0")
        assert home_bot.availability(store) == "off"
        with pytest.raises(PermissionError):
            home_bot.repository(path, 43, token)

    using_webhook = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "id": 123456,
                    "is_bot": True,
                    "url": "https://active.example/webhook",
                },
            },
        )
    )
    with httpx.Client(transport=using_webhook) as other, pytest.raises(PermissionError):
        home_bot.connect(repo, other)


def test_home_web_key_never_acts_as_bot_key(home):
    from assistant.bot import Telegram

    _, s, _ = home
    with pytest.raises(PermissionError):
        Telegram(s.config, None)


@pytest.mark.asyncio
async def test_never_collect_own_delivery_bot_even_with_another_name(tmp_path):
    from assistant.home_reader import home_catalog

    catalog = home_catalog(Store(tmp_path / "db"), 42)
    with catalog.store._db(True) as db:
        db.execute("INSERT INTO home_bot VALUES (1, 123456, 0, 0)")
    await inventory(
        catalog,
        client(
            user(123456, bot=True, username="LocalSovaNotify"),
            user(79, bot=True, username="OtherUserBot"),
        ),
    )
    byname = {item["username"]: item for item in catalog.store.catalog()}
    assert not byname["LocalSovaNotify"]["allowed"]
    assert byname["OtherUserBot"]["allowed"]


def test_reboot_cannot_relink_a_stale_telegram_session(tmp_path):
    from assistant.home_reader import home_catalog, require_reauthentication

    store = Store(tmp_path / "db")
    path = tmp_path / "owner.session"
    catalog = home_catalog(store, 42)
    catalog.status("loading")
    path.write_text("synthetic")
    require_reauthentication(catalog, path)
    assert path.is_file()
    store.erase()
    assert not snapshot(store)
    fresh = home_catalog(store, 42)
    require_reauthentication(fresh, path)
    assert not path.exists()
    assert snapshot(store)["status"] == "idle"


def test_explicit_self_hosted_model_reaches_web_and_bot_but_not_local_default(
    tmp_path, monkeypatch
):
    from assistant import home_bot
    from assistant.home_reader import home_catalog
    from connector.home import home_config

    path = tmp_path / "home.db"
    home_catalog(Store(path), 42)
    token = "12345:" + "s" * 40
    url = "https://models.example.org/v1"
    monkeypatch.setenv("ASSISTANT_STUDY_PROXY", url)
    assert not home_config(path, 42).study_proxy
    assert not home_bot.repository(path, 42, token).config.study_proxy
    web = home_config(path, 42, writer_url=url)
    bot = home_bot.repository(path, 42, token, writer_url=url)
    assert web.study_proxy == bot.config.study_proxy == url
    assert not web.model_key and not bot.config.model_key
    assert web.home_key and not web.bot_token
    assert not bot.config.home_key and bot.config.bot_mode == "home"


def test_standalone_status_describes_only_own_reader(home):
    from assistant import study

    c, sessions, _ = home
    repo = SettingsRepo(c.store, sessions.config)
    status = study.control(repo, "/status")
    assert (
        "обновляется отдельно" not in status
        and "учебный архив" not in status.casefold()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["", "https://models.example.org/v1"])
async def test_home_bot_uses_its_own_archive_and_model_status(home, writer):
    from test_bot import update

    from assistant import bot, home_bot

    catalog, sessions, _ = home
    repo = home_bot.repository(
        sessions.config.db_path, 42, "123456:" + "x" * 36, writer_url=writer
    )
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    tg.get_messages.return_value = [
        msg(7, "Согласовали макет сайта. Правки до пятницы.")
    ]
    await read_page(catalog, tg, peers[sid], sid)
    sent = []

    def command(n, text, **kwargs):
        bot.handle(repo, update(n, text, **kwargs), sent.append)

    command(1, "/status")
    assert "Обновлено чатов — 1 из 1" in sent[-1]
    assert ("Ответы с источниками и дайджесты включены" in sent[-1]) == bool(writer)
    command(2, "/search макет")
    assert "Правки до пятницы" in sent[-1]
    command(3, "/remember проверить прототип")
    assert "Запомнила" in sent[-1]
    command(4, "/forget 1", sender=8)
    command(5, "/me", kind="group")
    assert len(sent) == 3
    command(6, "/me")
    assert "проверить прототип" in sent[-1]
    command(7, "/forget 1")
    assert "Удалила" in sent[-1]
    command(8, "/help")
    assert "/search" in sent[-1] and "/source" in sent[-1] and "Сова.html" in sent[-1]
    command(9, "/start mac_does_not_log_in")
    assert "Сова.html" in sent[-1]
    command(10, "/unknown")
    assert "Сова.html" in sent[-1]
    assert not any("Mini App" in reply for reply in sent)


def test_source_command_shows_the_release_only_to_its_owner(home, monkeypatch):
    from test_bot import update

    from assistant import bot, home_bot

    _, sessions, _ = home
    repo = home_bot.repository(sessions.config.db_path, 42, "123456:" + "x" * 36)
    url = "https://github.com/StixHub/sova/tree/" + "a" * 40
    monkeypatch.setenv("SOVA_SOURCE_URL", url)
    sent = []
    bot.handle(repo, update(1, "/source", sender=8), sent.append)
    bot.handle(repo, update(2, "/source", kind="group"), sent.append)
    assert sent == []
    bot.handle(repo, update(3, "/source"), sent.append)
    assert len(sent) == 1 and url in sent[0] and "GNU AGPLv3" in sent[0]
    assert "https://www.gnu.org/licenses/agpl-3.0.txt" in sent[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after", ["unchanged", "upgrade", "changed", "withdrawn", "disconnect", "permanent"]
)
async def test_long_shutdown_hides_history_until_the_same_messages_are_verified(
    tmp_path, after
):
    from uuid import uuid4

    from assistant import conversations
    from assistant.home_reader import home_catalog
    from connector.home import home_config

    config = home_config(tmp_path / "standalone.db", 42)
    catalog = home_catalog(Store(config.db_path), 42)
    repo = SettingsRepo(catalog.store, config, authoritative=True)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    tg.get_messages.return_value = [
        msg(7, "Согласовали макет сайта. Правки до пятницы.")
    ]
    await read_page(catalog, tg, peers[sid], sid)
    args = ("Что нового?", [sid], None, str(uuid4()))
    answer = conversations.submit(repo, *args)
    assert answer["sources"] and conversations.listing(repo)
    with repo.store._db(True) as db:
        db.execute("INSERT INTO study_note VALUES(1, 'stored note')")
        if after == "upgrade":
            # Simulate the trigger definitions in a pre-upgrade installation.
            for name, table in (
                ("conversation_change", "conversation"),
                ("study_note_scope", "study_note"),
            ):
                db.execute(f"DROP TRIGGER {name}")
                db.execute(f"""CREATE TRIGGER {name} AFTER UPDATE OF blocked ON data_dialog
                    WHEN old.blocked IS NOT new.blocked BEGIN DELETE FROM {table}; END""")
        db.execute("UPDATE account_access SET valid_until='2001-01-01T00:00:00Z'")

    # The reader is first after a shutdown, before the web process starts.
    reopened = home_catalog(Store(config.db_path), 42)
    assert not conversations.listing(repo)
    assert not reopened.store.search("макет")
    assert not reopened.store.allowed(sid, "deliver")
    if after == "permanent":
        reopened.store.block(sid, "Доступ отозван")
    elif after == "disconnect":
        reopened.detach()
    elif after == "withdrawn":
        await inventory(reopened, client(user(91, username="OtherChat")))
    else:
        peers = await inventory(reopened, tg)
        assert not conversations.listing(repo)
        assert not reopened.store.search("макет")
        if after == "changed":
            tg.get_messages.return_value = [msg(7, "Другая версия")]
        await read_page(reopened, tg, peers[sid], sid)
    if after in ("unchanged", "upgrade"):
        assert conversations.submit(repo, *args) == answer
        assert len(conversations.listing(repo)) == 1
        with repo.store._db() as db:
            assert (
                db.execute("SELECT body FROM study_note").fetchone()[0] == "stored note"
            )
    else:
        assert not conversations.listing(repo)
        with repo.store._db() as db:
            assert not db.execute("SELECT 1 FROM conversation_turn").fetchone()


@pytest.mark.asyncio
async def test_service_chat_is_identified_by_installed_bot_not_an_operator_name(
    tmp_path,
):
    from assistant.home_reader import home_catalog

    c = home_catalog(Store(tmp_path / "home.db"), 42, bot_id=89)
    tg = client(
        user(88, bot=True, username="SampleArchiveBot"),
        user(89, bot=True, username="OwnerInstalledBot"),
        user(777000),
    )
    await inventory(c, tg)
    by_id = {row["id"]: row for row in c.store.catalog()}
    assert by_id[c.sid(88)]["allowed"]
    assert not by_id[c.sid(89)]["allowed"]
    assert not by_id[c.sid(777000)]["allowed"]
