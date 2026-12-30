"""Fresh owner enrollment over the real private channel with a fake Telegram transport."""

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_account_login import fake

from assistant import enrollment
from assistant.home_reader import check_installation
from assistant.store import Store
from connector.home import HomePipe


def setup(tmp_path):
    store = Store(tmp_path / "db" / "archive")
    account = tmp_path / "account"
    account.mkdir(mode=0o700)
    path = account / "owner.session"
    client, qr = fake()
    me = SimpleNamespace(
        bot=False,
        id=12345678,
        first_name="Сергей",
        last_name="Комаров",
        username="tester",
    )
    qr.wait.return_value = me
    client.get_me.return_value = me
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=True)

    def factory(file):
        file.write_text("test-only")
        return client

    return store, path, client, enrollment.FirstOwner(store, path, factory)


async def event(pipe, expected):
    async with asyncio.timeout(2):
        while True:
            if row := pipe.poll():
                assert row["status"] == expected
                return row
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_profile_requires_explicit_confirmation_before_any_binding(tmp_path):
    store, path, client, service = setup(tmp_path)
    assert enrollment.owner_id(store.path) is None
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        socket = Path(work) / "private.sock"
        async with await service.serve(socket):
            pipe = HomePipe(True, socket)
            try:
                await event(pipe, "qr")
                profile = await event(pipe, "profile")
                assert "Сергей" in profile["name"] and "@tester" in profile["name"]
                assert enrollment.owner_id(store.path) is None and not path.exists()
                other = HomePipe(True, socket)
                try:
                    await event(other, "busy")
                finally:
                    other.close()
                pipe.accept_profile()
                await event(pipe, "connected")
            finally:
                pipe.close()
    assert enrollment.owner_id(store.path) == 12345678 and path.exists()
    assert store.catalog() == []
    check_installation(store, 12345678)
    with pytest.raises(PermissionError):
        check_installation(store, 11)
    client.log_out.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["cancel", "forged", "mismatch"])
async def test_cancel_before_confirm_never_installs_or_retains_a_pending_login(
    tmp_path, case
):
    store, path, client, service = setup(tmp_path)
    if case == "mismatch":
        client.get_me.return_value = SimpleNamespace(id=12, bot=False)
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        socket = Path(work) / "private.sock"
        async with await service.serve(socket):
            reader, writer = await asyncio.open_unix_connection(socket)
            writer.write(b"start\n")
            assert json.loads(await reader.readline())["status"] == "qr"
            response = json.loads(await reader.readline())
            if case == "mismatch":
                assert response["status"] == "wrong_owner"
            else:
                assert response["status"] == "profile"
                if case == "forged":
                    writer.write(b'{"accept":true,"id":777}\n')
                    await writer.drain()
            writer.close()
            await writer.wait_closed()
            async with asyncio.timeout(2):
                while service.busy:
                    await asyncio.sleep(0.01)
    assert not list(path.parent.glob("*.session*"))
    assert not store.connected()
    assert enrollment.owner_id(store.path) is None
    assert client.log_out.await_count >= 1


@pytest.mark.asyncio
async def test_installed_archive_cannot_return_to_unowned_wizard(tmp_path):
    from assistant.home_reader import home_catalog

    store, path, client, service = setup(tmp_path)
    home_catalog(store, 42)
    with pytest.raises(PermissionError):
        await service.serve(path.parent / "new.sock")
    client.connect.assert_not_awaited()
