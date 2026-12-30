"""Synthetic-only tests for the owner connection, catalog and incremental reader."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import legacy_archive as study_sync
import pytest
from telethon import functions, types
from test_study_sync import study as study  # noqa: PLC0414

from assistant import lifecycle
from assistant.account_catalog import Catalog, snapshot
from assistant.account_sync import ReadClient, inventory, read_page


@pytest.fixture
def linked(study):
    repo, path, raw = study
    study_sync.refresh(repo, path, raw, enroll=True)
    obj = Catalog(repo.store, study_sync.Policy.model_validate(raw), 42)
    obj.attach()
    return obj


def user(uid, **kwargs):
    e = types.User(id=uid, first_name="Чат " + str(uid), access_hash=124, **kwargs)
    return SimpleNamespace(
        entity=e, input_entity=types.InputPeerUser(uid, 124), archived=True
    )


def client(*dialogs):
    async def items(**kwargs):
        assert kwargs["limit"] is None and kwargs["ignore_migrated"]
        for d in dialogs:
            yield d

    return SimpleNamespace(iter_dialogs=items, get_messages=AsyncMock())


def msg(mid, text="Заявка на согласование", days=1):
    return SimpleNamespace(
        id=mid,
        message=text,
        date=datetime.now(UTC) - timedelta(days=days),
        sender=None,
        peer_id=types.PeerUser(77),
        edit_date=None,
        ttl_period=None,
        noforwards=False,
        file=None,
        media=None,
        reply_to=None,
        action=None,
    )


def choose(c):
    d = next(x for x in c.store.catalog() if x.get("username") == "DesignOffice")
    c.store.select(
        {"dialog_id": d["id"], "topic_ids": [], "since": "2024-01-01"},
        generation=d["selection_version"],
    )
    return d["id"]


@pytest.mark.asyncio
async def test_catalog_privacy_and_selection(linked):
    c = linked
    assert snapshot(c.store)["status"] == "idle"
    existing = c.store.catalog()
    tg = client(
        user(42),
        user(77, username="DesignOffice", phone="9998887766"),
        user(777000),
        user(99, bot=True, username="SampleArchiveBot"),
        user(78, deleted=True),
    )
    peers = await inventory(c, tg)
    assert len(peers) == 5
    rows = c.store.catalog()
    assert len(rows) == 7 and rows[0]["saved"] and rows[1]["archived"]
    assert rows[-2:] == existing and not any(x["allowed"] for x in rows[2:5])
    assert snapshot(c.store)["count"] == 5
    assert "9998887766" not in json.dumps(rows)
    tg.get_messages.assert_not_called()
    assert not c.jobs()
    sid = choose(c)
    assert not c.store.allowed(sid, "model") and not c.store.allowed(sid, "mcp")
    tg.get_messages.return_value = [msg(2), msg(1, days=800)]
    await read_page(c, tg, peers[sid], c.jobs()[0])
    assert len(c.store.search("заявка")) == 1
    assert next(x for x in c.store.sources() if x["id"] == sid)["status"] == "ready"
    c.detach()
    assert c.store.catalog() == existing and not c.store.search("заявка")
    assert snapshot(c.store)["status"] == "idle"


@pytest.mark.asyncio
async def test_withdrawal_and_inflight_pause(linked):
    c = linked
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)

    async def page(*args, **kwargs):
        c.store.action(sid, "pause")
        return [msg(9)]

    tg.get_messages.side_effect = page
    with pytest.raises(lifecycle.StaleCollection):
        await read_page(c, tg, peers[sid], c.jobs()[0])
    assert not c.jobs() and not c.store.search("заявка")
    c.store.action(sid, "resume")
    tg.get_messages.side_effect = None
    tg.get_messages.return_value = [msg(9)]
    await read_page(c, tg, peers[sid], c.jobs()[0])
    assert c.store.search("заявка")
    await inventory(c, client(user(42)))
    assert not c.store.search("заявка")
    c.store.erase()
    assert snapshot(c.store) is None
    with pytest.raises(PermissionError):
        await inventory(c, tg)


@pytest.mark.asyncio
async def test_no_message_mutations():
    obj = object.__new__(ReadClient)
    for op in [
        functions.messages.ReadHistoryRequest(types.InputPeerSelf(), 1),
        functions.messages.SendMessageRequest(types.InputPeerSelf(), "text"),
    ]:
        with pytest.raises(PermissionError):
            await obj(op)


@pytest.mark.asyncio
async def test_qr_is_confined_to_requester_and_never_appears_in_state(
    linked, tmp_path, monkeypatch
):
    import asyncio

    from assistant import account_sync

    url = "tg://login?token=testing"
    event = asyncio.Event()
    fake = SimpleNamespace(
        is_connected=lambda: False,
        connect=AsyncMock(),
        disconnect=AsyncMock(),
        qr_login=AsyncMock(
            return_value=SimpleNamespace(
                url=url,
                wait=lambda timeout: event.wait(),
                expires=datetime.now(UTC) + timedelta(seconds=30),
            )
        ),
    )
    monkeypatch.setattr(account_sync, "client_for", lambda path: fake)
    svc = account_sync.Reader(linked, tmp_path / "owner.session")
    a, b = "a" * 64, "b" * 64
    assert (await svc.command("begin", a))["status"] == "starting"
    await asyncio.sleep(0.01)
    result = await svc.command("check", a)
    assert result["status"] == "qr" and len(result["matrix"]) > 24
    assert url not in json.dumps(result) and "matrix" not in snapshot(linked.store)
    assert snapshot(linked.store)["status"] == "pairing"
    assert not snapshot(linked.store)["linked"]
    assert (await svc.command("begin", b)) == {"status": "busy"}
    assert (await svc.command("cancel", b)) == {"status": "expired"}
    assert "matrix" in await svc.command("check", a)
    assert (await svc.command("cancel", a)) == {"status": "idle"}
    assert snapshot(linked.store)["status"] == "idle"
    assert "matrix" not in await svc.command("check", a)
    assert not svc.path.exists()


def test_http_owner_only_and_cookie_bound(linked, monkeypatch):
    from fastapi.testclient import TestClient
    from test_auth import TOKEN, launch, signed

    from assistant import account_api, api
    from assistant.config import Config

    calls = []

    async def transport(action, claim):
        calls.append((action, claim))
        return {"status": "starting"}

    monkeypatch.setattr(account_api, "rpc", transport)
    url = "https://app.example.org"
    app = api.create_app(
        Config(linked.store.path, False, owner_id="42", bot_token=TOKEN, webapp_url=url)
    )
    one, two = [
        TestClient(app, base_url=url, headers={"origin": url}) for _ in range(2)
    ]
    data = {"tab": "0" * 32}
    endpoint = "/api/account/begin"
    assert one.post(endpoint, json=data).status_code == 401
    for i, tester in enumerate((one, two)):
        assert launch(tester, signed(query_id=str(i))).status_code == 200
        assert tester.get("/api/state").json()["account_catalog"]["status"] == "idle"
        assert (
            tester.post(endpoint, json=data | {"password": "illegal"}).status_code
            == 422
        )
        assert (
            tester.post(
                endpoint, json=data, headers={"origin": "https://other.invalid"}
            ).status_code
            == 403
        )
        assert tester.post(endpoint, json=data).headers["cache-control"] == "no-store"
    assert len(calls) == 2 and calls[0][1] != calls[1][1]
    assert len(calls[0][1]) == 64 and calls[0][1] not in json.dumps(data)


@pytest.mark.asyncio
async def test_real_socket_login_to_catalog_and_search(linked, monkeypatch, tmp_path):
    import asyncio
    import tempfile
    from pathlib import Path

    from assistant import account_api, account_sync
    from assistant.account_login import matrix

    c = linked
    path = tmp_path / "owner.session"
    authorize = asyncio.Event()
    owner = SimpleNamespace(bot=False, id=42)

    async def scan(timeout):
        await authorize.wait()
        return owner

    qr = SimpleNamespace(
        url="tg://login?token=testing",
        wait=scan,
        expires=datetime.now(UTC) + timedelta(seconds=30),
    )
    new = SimpleNamespace(
        connect=AsyncMock(),
        disconnect=AsyncMock(),
        qr_login=AsyncMock(return_value=qr),
        get_me=AsyncMock(return_value=owner),
    )
    team = SimpleNamespace(
        entity=types.Chat(
            id=456,
            title="Команда",
            photo=types.ChatPhotoEmpty(),
            participants_count=12,
            date=datetime.now(UTC),
            version=1,
        ),
        input_entity=types.InputPeerChat(456),
        archived=False,
    )
    read = client(user(77, username="DesignOffice"), team)
    read.get_me = AsyncMock(return_value=owner)
    read.connect = AsyncMock()
    read.disconnect = AsyncMock()
    read.end_session = AsyncMock()
    read.get_messages.return_value = [
        types.Message(
            id=7,
            date=datetime.now(UTC),
            message="Заявка на согласование",
            peer_id=types.PeerUser(77),
        )
    ]

    def factory(filename, **opts):
        if filename == path:
            assert opts == {"factory": ReadClient, "updates": False}
            return read
        filename.touch()
        return new

    monkeypatch.setattr(account_sync, "client_for", factory)
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        socket = Path(work) / "test.sock"
        monkeypatch.setattr(account_api, "SOCKET", str(socket))
        svc = account_sync.Reader(c, path)
        worker = asyncio.create_task(svc.serve(socket))

        async def eventually(pred):
            async with asyncio.timeout(4):
                while not pred():
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(0.02)

        try:
            await eventually(socket.exists)
            tab = "7" * 64
            assert (await account_api.rpc("begin", tab))["status"] == "starting"
            await eventually(lambda: svc.matrix is not None)
            assert (await account_api.rpc("check", tab))["matrix"] == matrix(qr.url)
            authorize.set()
            await eventually(lambda: snapshot(c.store)["status"] == "ready")
            assert (await account_api.rpc("check", tab)) == {"status": "ready"}
            assert path.exists()
            assert len(c.store.catalog()) == 3
            assert len(c.store.sources()) == 2
            assert not read.get_messages.await_count
            choose(c)
            await eventually(lambda: c.store.search("заявка"))
            assert read.get_messages.await_count == 1
            assert await account_api.rpc("disconnect", tab) == {"status": "idle"}
            assert not path.exists()
            assert len(c.store.catalog()) == 2 and not c.store.search("заявка")
            read.end_session.assert_awaited_once()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if svc.session:
                svc.session.cancel()
                await asyncio.gather(svc.session, return_exceptions=True)


@pytest.mark.asyncio
async def test_real_source_uses_scoped_cited_updates_for_questions_and_schedules(
    linked, study, monkeypatch
):
    from assistant import answers, digests
    from assistant.study import respond

    def forbidden(*args, **kwargs):
        pytest.fail("No model access for private Telegram history")

    monkeypatch.setattr(answers.provider, "enabled", forbidden)
    repo = study[0]
    c = linked
    tg = client(user(77, username="DesignOffice"), user(78, username="OtherWorkspace"))
    peers = await inventory(c, tg)
    sid = choose(c)
    tg.get_messages.return_value = [
        msg(8, "Оплату счёта согласовали. Перевод до пятницы."),
        msg(7, "Выбрали дизайн нового сайта для магазина."),
        msg(6, "Старая оплата за прошлый месяц", days=19),
    ]
    await read_page(c, tg, peers[sid], sid)
    assert repo.source_permissions(c.store.sources())[-1]["live"]
    d = {
        "title": "Работа",
        "source_ids": [sid],
        "prompt": "",
        "time": "17:00",
        "days": [1, 2],
        "timezone": "Europe/Moscow",
        "delivery": "text",
        "enabled": True,
    }
    out = digests.preview(repo, d)
    assert [m["id"] for m in out["sources"]] == ["8", "7"]
    assert "Оплату" in out["text"] and "прошлый месяц" not in out["text"]
    assert "[1]" in out["text"] and "[2]" in out["text"]
    narrow = digests.preview(repo, d | {"prompt": "дизайн"})
    assert [m["id"] for m in narrow["sources"]] == ["7"]
    assert not digests.preview(repo, d | {"prompt": "космос"})["sources"]
    assert not digests.preview(repo, d | {"source_ids": ["news"]})["sources"]
    assert answers.ask(repo, "Что нового?", [sid])["sources"]
    assert not answers.ask(repo, "Что по учёбе?")["sources"]
    assert "Оплату" in answers.ask(repo, "Что нового?", [sid], delivery=True)["text"]
    body, evidence = respond(
        repo,
        "/briefing ",
        [sid],
        since=datetime.now(UTC) - timedelta(days=7),
        seen={m["version"] for m in out["sources"]},
    )
    assert not evidence and "новых сообщений" in body
    c.store.action(sid, "pause")
    assert not answers.ask(repo, "Что нового?", [sid])["sources"]
    with pytest.raises(PermissionError):
        digests.preview(repo, d)


@pytest.mark.asyncio
async def test_finished_incremental_page_removes_deleted_lower_tail(linked):
    c = linked
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)
    tg.get_messages.return_value = [msg(9), msg(6, "нижнее сообщение")]
    await read_page(c, tg, peers[sid], sid)
    assert c.store.search("нижнее")
    tg.get_messages.return_value = [msg(9)]
    await read_page(c, tg, peers[sid], sid)
    assert not c.store.search("нижнее")


@pytest.mark.asyncio
async def test_loss_of_reader_blocks_direct_data_only_until_verified_again(linked):
    c = linked
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)
    tg.get_messages.return_value = [msg(45)]
    await read_page(c, tg, peers[sid], sid)
    assert c.store.search("заявка")
    with c.store._db(True) as db:
        db.execute("UPDATE account_access SET valid_until='2001-01-01T00:00:00Z'")
    assert not c.store.search("заявка")
    assert not c.store.allowed(sid, "deliver")
    assert c.store.message("news", "1")
    assert all(not x["allowed"] for x in c.store.catalog() if x["id"] == sid)
    assert snapshot(c.store)["status"] == "offline"
    c.status("ready")
    assert not c.store.search("заявка")
    peers = await inventory(c, tg)
    assert not c.store.search("заявка")
    tg.get_messages.return_value = [msg(46, "Только актуальная информация")]
    await read_page(c, tg, peers[sid], c.jobs()[0])
    assert not c.store.search("заявка") and c.store.search("актуальная")


@pytest.mark.asyncio
async def test_foreign_inventory_or_account_can_never_be_used(linked):
    from assistant import account_sync

    c = linked
    reader = account_sync.Reader(c, c.store.path.parent / "mock.session")
    tg = client(user(77, username="DesignOffice"))
    tg.get_me = AsyncMock(return_value=SimpleNamespace(bot=False, id=45))
    with pytest.raises(account_sync.errors.UnauthorizedError):
        await reader.verify(tg)
    assert len(c.store.catalog()) == 2


@pytest.mark.asyncio
async def test_canonical_mode_commands_explain_separate_account(linked, study):
    from assistant import study as study_answers

    repo = study[0]
    assert "браузер" in study_answers.control(repo, "/start")
    assert "Показать QR-код" in study_answers.control(repo, "/start")
    assert "не подключён" in study_answers.control(repo, "/status")
    await inventory(linked, client(user(77, username="DesignOffice")))
    assert "В списке Telegram — 1" in study_answers.control(repo, "/status")
    assert "Выбрать" in study_answers.control(repo, "/help")
    assert not any(
        w in study_answers.control(repo, "/help") for w in ["терминал", "ssh", "пароль"]
    )


@pytest.mark.asyncio
async def test_phone_shortcut_is_owner_only_and_carries_no_login_material(
    linked, study
):
    from dataclasses import replace

    import httpx

    from assistant import bot

    repo = study[0]
    sent = []

    def request(req):
        body = json.loads(req.content)
        sent.append(body)
        if len(sent) == 3:
            return httpx.Response(
                400,
                json={"ok": False, "description": "Bad Request: BUTTON_URL_INVALID"},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 45}})

    def ask(i, text="/connect", mode="study_app", **extra):
        repo.config = replace(repo.config, bot_mode=mode)
        msg = {
            "chat": {"type": "private", "id": 42},
            "from": {"id": 42},
            "text": text,
            **extra,
        }
        with httpx.Client(transport=httpx.MockTransport(request)) as http:
            bot.handle(
                repo,
                {"update_id": i, "message": msg},
                bot.Telegram(repo.config, http).send,
            )

    ask(1, **{"from": {"id": 43}})
    ask(2, chat={"type": "group", "id": 42})
    ask(3, forward_origin={"type": "user"})
    assert not sent
    ask(4, "/start connect")
    assert "компьютере" in sent[-1]["text"]
    assert "браузер" in sent[-1]["text"] and "Показать QR-код" in sent[-1]["text"]
    app = {"url": "https://app.example.org/?view=connect"}
    assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"] == app
    assert "tg://" not in json.dumps(sent)
    linked.status("pairing")
    ask(5, "/connect@SampleArchiveBot", mode="study")
    assert "Устройства" in sent[-1]["text"]
    keys = sent[-1]["reply_markup"]["inline_keyboard"]
    assert len(keys) == 1 and keys[0][0]["url"] == "tg://settings/devices/link-desktop"
    ask(6, "/start connect")
    assert len(sent) == 4  # only retry on a definitive unsupported-button rejection
    assert "tg://" in json.dumps(sent[2]) and "tg://" not in json.dumps(sent[3])
    assert sent[3]["reply_markup"]["inline_keyboard"][0][0]["web_app"] == app
    await inventory(linked, client(user(77, username="DesignOffice")))
    ask(7)
    assert "уже подключён" in sent[-1]["text"] and "tg://" not in json.dumps(sent[-1])
    assert not any(
        t in json.dumps(sent)
        for t in ("token=", "DesignOffice", "matrix", "tg://login")
    )
