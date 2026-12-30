"""Owner-only, bounded use of Telegram's existing dialog thumbnails."""

import asyncio
import base64
import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from telethon import types, utils
from test_account_sync import client, user
from test_account_sync import linked as linked  # noqa: PLC0414
from test_auth import TOKEN, launch, signed
from test_study_sync import study as study  # noqa: PLC0414

from assistant import account_api, account_sync, api
from assistant.account_catalog import snapshot
from assistant.config import Config

THUMB = b"\x01\x20\x20\x2b\x65\xa5\x0f"


def photo(data=THUMB):
    return types.UserProfilePhoto(photo_id=1, dc_id=1, stripped_thumb=data)


def data(c, ids):
    state = snapshot(c.store)
    return {
        "revision": state["revision"],
        "updated_at": state["updated_at"],
        "source_ids": ids,
    }


@pytest.mark.asyncio
async def test_minis_are_volatile_and_restricted_to_visible_catalog_entries(
    linked, tmp_path, monkeypatch
):
    c = linked
    reader = account_sync.Reader(c, tmp_path / "test.session")
    tg = client(
        user(77, photo=photo()),
        user(78),
        user(777000, photo=photo()),
        user(79, photo=photo(b"X")),
        user(80, photo=photo(b"\x01\x40\x40" + b"x" * 2049)),
        user(81, photo=photo(), deleted=True),
    )
    await account_sync.inventory(c, tg, reader.thumbnails)
    tg.get_messages.assert_not_called()
    assert reader.thumbnails == {c.sid(77): THUMB}
    assert "stripped" not in json.dumps(c.store.catalog())
    assert base64.b64encode(THUMB).decode() not in json.dumps(c.store.catalog())
    ids = list(map(c.sid, (77, 78, 79, 80, 81, 777000)))
    request = data(c, ids)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = Path(tmp) / "rpc"
        monkeypatch.setattr(account_api, "SOCKET", str(path))
        async with await asyncio.start_unix_server(reader.rpc, path=path):

            async def get(body):
                return await account_api.rpc("avatars", body)

            res = await get(request)
            assert set(res) == {c.sid(77)}
            assert base64.b64decode(res[c.sid(77)]) == utils.stripped_photo_to_jpg(
                THUMB
            )
            assert await get(data(c, ids[1:])) == {}
            assert await get(request | {"revision": "a" * 64}) == {}
            c.store.block(c.sid(77), "Закрыто")
            assert await get(request) == {}
            await account_sync.inventory(
                c, client(user(77, photo=photo())), reader.thumbnails
            )
            assert await get(request) == {}
            assert await get(data(c, ids))
            await account_sync.inventory(c, client(user(77)), reader.thumbnails)
            assert not reader.thumbnails
            assert not await get(data(c, ids))
            await account_sync.inventory(
                c, client(user(77, photo=photo())), reader.thumbnails
            )
            await reader.disconnect()
            assert not reader.thumbnails
            assert not await get(request)


def test_http_avatars_bound_by_owner_current_epoch_and_count(linked, monkeypatch):
    c = linked
    asyncio.run(account_sync.inventory(c, client(user(77, photo=photo()))))
    url = "https://app.example.org"
    app = api.create_app(
        Config(c.store.path, False, owner_id="42", bot_token=TOKEN, webapp_url=url)
    )
    tester = TestClient(app, base_url=url, headers={"origin": url})
    endpoint = "/api/avatars"
    request = data(c, [c.sid(77)])
    calls = []

    async def transport(action, claim):
        calls.append((action, claim))
        if len(calls) == 2:
            c.detach()
        return {c.sid(77): "image"}

    monkeypatch.setattr(account_api, "rpc", transport)
    assert tester.post(endpoint, json=request).status_code == 401
    assert launch(tester, signed()).status_code == 200
    assert (
        tester.post(
            endpoint, json=request, headers={"origin": "https://evil.invalid"}
        ).status_code
        == 403
    )
    for extra in [
        {"extra": 1},
        {"source_ids": []},
        {"source_ids": ["a", "a"]},
        {"source_ids": [str(i) for i in range(21)]},
    ]:
        assert tester.post(endpoint, json=request | extra).status_code == 422
    assert tester.post(endpoint, json=request | {"revision": "1" * 64}).json() == {}
    assert not calls
    response = tester.post(endpoint, json=request)
    assert response.headers["cache-control"] == "no-store" and response.json() == {
        c.sid(77): "image"
    }
    assert calls == [("avatars", request)]
    assert tester.post(endpoint, json=request).json() == {}
    assert tester.post(endpoint, json=request).json() == {}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_visible_photos_use_only_known_small_locations_and_expire(
    linked, tmp_path
):
    from types import SimpleNamespace

    from telethon import functions

    from assistant import avatars

    c = linked
    reader = account_sync.Reader(c, tmp_path / "unneeded")
    service = reader.photos
    tg = client(
        user(77, photo=photo()), user(78, photo=photo(), deleted=True), user(79)
    )
    rows = await account_sync.inventory(c, tg, reader.thumbnails)
    calls = []
    jpeg = b"\xff\xd8\xffsmall\xff\xd9"

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(0.01)
            return jpeg

    def download(loc, **kwargs):
        assert isinstance(loc, types.InputPeerPhotoFileLocation) and not loc.big
        assert loc.peer.user_id == 77 and loc.photo_id == 1
        assert (
            kwargs["limit"] == 1
            and kwargs["request_size"] <= 32768
            and kwargs["dc_id"] == 1
        )
        calls.append(loc)
        return Stream()

    service.connect(SimpleNamespace(iter_download=download), rows)
    sid = c.sid(77)
    body = data(c, [sid, c.sid(78), c.sid(79), c.sid(83)]) | {"small": True}

    async def get():
        return await avatars.images(c, reader.thumbnails, service, body)

    first, duplicate = await asyncio.gather(get(), get())
    assert first == duplicate == {sid: base64.b64encode(jpeg).decode()}
    assert await get() == first and len(calls) == 1
    assert (await avatars.images(c, reader.thumbnails, service, data(c, [sid])))[
        sid
    ] != first[sid]
    c.deny(sid)
    assert not await get()
    service.clear()
    assert not service.cache and not service.peers
    obj = object.__new__(account_sync.ReadClient)
    for op in [
        functions.auth.ExportAuthorizationRequest(1),
        functions.upload.GetFileRequest(calls[0], offset=0, limit=32768),
    ]:
        with pytest.raises(PermissionError):
            await obj(op)


@pytest.mark.asyncio
async def test_logout_while_photo_is_downloading_and_flood_limit(linked):
    from types import SimpleNamespace

    from telethon import errors

    from assistant import avatars

    c = linked
    pool = avatars.Photos()
    sid = c.sid(77)
    previews = {}
    peers = await account_sync.inventory(c, client(user(77, photo=photo())), previews)
    count = 0

    def busy(*args, **kwargs):
        nonlocal count
        count += 1
        raise errors.FloodWaitError(None, capture=60)

    pool.connect(SimpleNamespace(iter_download=busy), peers)
    req = data(c, [sid]) | {"small": True}
    for _ in range(2):
        assert sid in await avatars.images(c, previews, pool, req)
    assert count == 1 and not pool.cache
    pool.retry_after = 0

    def detach(*args, **kwargs):
        c.detach()
        raise TimeoutError

    pool.connect(SimpleNamespace(iter_download=detach), peers)
    assert await avatars.images(c, previews, pool, req) == {}


@pytest.mark.asyncio
async def test_profile_without_saved_messages_is_bound_to_the_verified_owner(
    linked, tmp_path
):
    from unittest.mock import AsyncMock

    from telethon import errors

    from assistant import avatars

    c = linked
    reader = account_sync.Reader(c, tmp_path / "test.session")
    tg = client(user(77))
    tg.get_me = AsyncMock(return_value=user(42, photo=photo()).entity)
    await reader.verify(tg)
    await reader.refresh_catalog(tg)
    assert c.sid(42) not in [r["id"] for r in c.store.catalog()]
    key = "profile/self"
    peer = reader.photos.peers[key]
    assert isinstance(peer.input, types.InputPeerSelf) and peer.photo_id == 1
    request = data(c, [key])

    async def get():
        return await avatars.images(c, reader.thumbnails, reader.photos, request)

    assert await get() == {
        key: base64.b64encode(utils.stripped_photo_to_jpg(THUMB)).decode()
    }
    assert key not in json.dumps(c.store.catalog())
    tg.get_me.return_value = user(42).entity
    await reader.verify(tg)
    assert not await get() and key not in reader.photos.peers
    tg.get_me.return_value = user(79, photo=photo()).entity
    with pytest.raises(errors.AuthKeyUnregisteredError):
        await reader.verify(tg)
    assert not await get()
    tg.get_me.return_value = user(42, photo=photo()).entity
    await reader.verify(tg)
    assert await get()
    c.detach()
    assert not await get()
