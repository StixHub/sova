"""Only dummy QR objects are used in automated checks."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors

from assistant.account_login import login

OWNER = SimpleNamespace(id=42, bot=False)


def fake():
    qr = SimpleNamespace(
        url="tg://login?token=test",
        expires=datetime.now(UTC) + timedelta(seconds=30),
        wait=AsyncMock(return_value=OWNER),
        recreate=AsyncMock(),
    )
    return SimpleNamespace(
        qr_login=AsyncMock(return_value=qr),
        sign_in=AsyncMock(return_value=OWNER),
        log_out=AsyncMock(),
        get_me=AsyncMock(return_value=OWNER),
    ), qr


@pytest.mark.asyncio
async def test_rotating_qr_never_asks_for_a_password_without_two_factor():
    client, qr = fake()
    qr.wait.side_effect = [TimeoutError(), OWNER]
    shown = []
    await login(client, 42, shown.append)
    assert len(shown) == 3 and shown[0] and shown[1] is None and shown[2]
    assert qr.recreate.await_count == 1
    assert client.get_me.await_count == 1
    assert client.sign_in.await_count == 0


@pytest.mark.asyncio
async def test_never_request_credentials_in_bot_or_webapp():
    client, qr = fake()
    qr.wait.side_effect = errors.SessionPasswordNeededError(request=None)
    with pytest.raises(errors.SessionPasswordNeededError):
        await login(client, 42, lambda u: None)
    client.sign_in.assert_not_awaited()
    client.get_me.assert_not_awaited()


@pytest.mark.asyncio
async def test_different_account_is_signed_out_before_any_catalog_read():
    client, qr = fake()
    qr.wait.return_value = SimpleNamespace(id=177, bot=False)
    with pytest.raises(PermissionError):
        await login(client, 42, lambda u: None)
    assert client.log_out.await_count == 1
    assert not client.get_me.await_count


@pytest.mark.asyncio
async def test_expired_qr_not_reused_forever():
    client, qr = fake()
    qr.wait.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await login(client, 42, lambda u: None, rounds=2)
    assert qr.wait.await_count == 2 and qr.recreate.await_count == 1
    assert not client.sign_in.await_count


@pytest.mark.asyncio
async def test_qr_lifetime_is_bounded_even_on_slow_host():
    client, qr = fake()
    qr.expires = datetime.now(UTC) + timedelta(seconds=49)
    await login(client, 42, lambda u: None)
    assert 15 <= qr.wait.await_args.kwargs["timeout"] <= 25
    qr.expires = datetime.now(UTC) + timedelta(seconds=9)
    await login(client, 42, lambda u: None)
    assert 0 < qr.wait.await_args.kwargs["timeout"] < 9
