"""Independent Telegram user login. The web and bot processes never mount this session."""

import fcntl
import logging
import os
import re
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import qrcode
from telethon import TelegramClient
from telethon.sessions import SQLiteSession

from .collector import verify_owner
from .collector.__main__ import private_session


def matrix(url):
    """Render the short-lived challenge in memory. Never serialize the URL."""
    if not re.fullmatch(r"tg://login[?]token=[A-Za-z0-9_=-]{1,256}", url):
        raise ValueError
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=4)
    code.add_data(url)
    return ["".join("1" if bit else "0" for bit in row) for row in code.get_matrix()]


async def scan(client, show, *, rounds=6, desktop=None):
    from telethon import errors

    qr = await client.qr_login()
    for attempt in range(rounds):
        if attempt:
            await qr.recreate()
        # Telegram normally issues 30-second tokens. Bound waiting by elapsed time
        # as well as the reported expiry in case the machine's UTC clock lags.
        remaining = (qr.expires - datetime.now(UTC)).total_seconds()
        if remaining <= 1:
            continue
        show(matrix(qr.url))
        try:
            user = await qr.wait(timeout=min(24, remaining - 1))
        except errors.SessionPasswordNeededError:
            show(None)
            if desktop is None:
                raise
            user = await desktop.verify(client)
        except TimeoutError:
            # Clear the image immediately, even if renewal hangs or fails.
            show(None)
            continue
        return user
    raise TimeoutError


async def login(client, owner, show, *, rounds=6, desktop=None):
    user = await scan(client, show, rounds=rounds, desktop=desktop)
    try:
        verify_owner(user, owner)
        verify_owner(await client.get_me(), owner)
    except PermissionError:
        # This can only happen in a new, interactive login.
        with suppress(Exception):
            await client.log_out()
        raise


@contextmanager
def locked_session(directory=Path("/account")):
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    path = private_session(directory, "/db/assistant.sqlite3")
    with (directory / "access.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield path


def client_for(path, *, factory=TelegramClient, updates=True):
    app_id, app_hash = (
        Path(os.environ.get("SOVA_APP_FILE", "/app-keys")).read_text().split()
    )
    if not app_id.isdecimal() or not re.fullmatch(r"[a-fA-F0-9]{32}", app_hash):
        raise ValueError
    session = SQLiteSession(str(path))
    session.save_entities = False
    return factory(
        session,
        int(app_id),
        app_hash,
        device_model="Sova · local"
        if os.environ.get("SOVA_HOME_READER") == "1"
        else "Sova · server",
        system_version="Linux",
        app_version="1.0",
        lang_code="ru",
        system_lang_code="ru",
        receive_updates=updates,
        request_retries=1,
        connection_retries=2,
        flood_sleep_threshold=0,
        raise_last_call_error=True,
    )
