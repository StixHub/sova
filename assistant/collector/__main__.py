"""Operator entry point. Never imported by the HTTP service."""

import argparse
import asyncio
import fcntl
import json
import logging
import os
import sys
import time
from pathlib import Path

from telethon import TelegramClient, errors, events
from telethon.sessions import SQLiteSession

from assistant import lifecycle
from assistant.config import Config
from assistant.store import _close

from . import Collector, approved, authorize, verify_owner
from .telegram import Feed, read_rules


def private_session(directory, db_path):
    info = directory.lstat()
    data = Path(db_path).resolve().parent
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or directory.resolve().is_relative_to(data)
        or data.is_relative_to(directory.resolve())
    ):
        raise PermissionError
    path = directory / "owner.session"
    if path.is_symlink() or (
        path.exists()
        and (
            path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
            or path.stat().st_nlink != 1
            or not path.is_file()
        )
    ):
        raise PermissionError
    return path


def remove_session(path):
    for suffix in ("", "-journal", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def display(url):
    import qrcode

    qr = qrcode.QRCode()
    qr.add_data(url)
    qr.print_ascii(invert=True)


class RulesChanged(Exception):
    """Stop using the current catalog and reacquire it from a new approval snapshot."""


def withdraw(collector, rules):
    """A valid withdrawal must purge even already disconnected/restoring rows."""
    store = collector.store
    reason = "Разрешение отозвано или изменено."
    with store._db(write=True) as db:
        affected = [
            sid
            for sid, rights, blocked in db.execute(
                "SELECT sid,rights,blocked FROM data_dialog"
            )
            if blocked != reason
            and (not approved(rules.get(sid)) or json.loads(rights) != rules[sid])
        ]
        for sid in affected:
            _close(db, sid, reason)


async def refresh(collector, reapprove=None):
    store, feed, rules = collector.store, collector.feed, collector.rules
    withdraw(collector, rules)
    if not store.connected():
        return
    with store._db() as db:
        existing = {
            sid: blocked
            for sid, blocked in db.execute("SELECT sid,blocked FROM data_dialog")
        }
        approvals = {sid: lifecycle.approval(db, sid) for sid in existing}
        identities = {
            sid: lifecycle.generation(db, sid) for sid in existing.keys() | rules.keys()
        }
    catalog = await feed.catalog(rules)
    collector.validate()
    if not store.connected():
        return
    for sid, expected in identities.items():
        try:
            if sid not in catalog:
                if sid in existing and not existing[sid]:
                    collector.deny(
                        sid,
                        approvals[sid],
                        "Источник отсутствует в разрешённом списке.",
                    )
                continue
            if existing.get(sid) and sid != reapprove:
                continue
            try:
                await collector.check_members(sid)
            except (
                PermissionError,
                errors.ChannelPrivateError,
                errors.ChatAdminRequiredError,
                errors.ChannelInvalidError,
                errors.UserNotParticipantError,
            ):
                if sid in existing:
                    collector.deny(
                        sid, approvals[sid], "Не удалось подтвердить состав группы."
                    )
                continue
            collector.validate()
            if approved(rules[sid]):
                store.register(catalog[sid], rights=rules[sid], generation=expected)
        except lifecycle.StaleCollection:
            # A local transition superseded this metadata or membership result.
            continue


async def service(client, store, path, reapprove, owner):
    def load_rules():
        try:
            return read_rules(path)
        except (OSError, ValueError):
            raise ValueError("Проверьте файл разрешений.") from None

    rules = load_rules()
    feed = Feed(client, owner)
    collector = Collector(store, feed, rules)
    wake = asyncio.Event()
    busy = asyncio.Event()

    def validate():
        replacement = load_rules()
        if replacement != rules:
            withdraw(collector, replacement)
            raise RulesChanged

    collector.validate = validate

    async def dirty(event):
        sid = str(event.chat_id)
        if sid in rules:
            if isinstance(event, events.MessageDeleted.Event):
                collector.changed(sid, event.deleted_ids)
            elif isinstance(event, events.MessageEdited.Event):
                collector.changed(sid, [event.id])
            wake.set()

    for kind in (
        events.NewMessage,
        events.MessageEdited,
        events.MessageDeleted,
        events.ChatAction,
    ):
        client.add_event_handler(dirty, kind())

    async def monitor():
        previous = set()
        while store.connected():
            replacement = load_rules()
            if replacement != rules:
                withdraw(collector, replacement)
                wake.set()
            if not client.is_connected():
                raise PermissionError
            collector.cleanup()
            loading = {
                (s["id"], s["since"], tuple(s["topic_ids"]))
                for s in store.sources()
                if s["status"] == "loading"
            }
            if not busy.is_set():
                if loading - previous:
                    wake.set()
                previous = loading
            await asyncio.sleep(3)

    async def collect():
        first = True
        while store.connected():
            started = time.monotonic()
            wake.clear()
            busy.set()
            try:
                validate()
                await refresh(collector, reapprove if first else None)
                first = False
                # A long backfill yields to each other source before continuing.
                pending = {s["id"] for s in store.sources()}
                while pending and store.connected():
                    more = set()
                    for source in store.sources():
                        if source["id"] in pending and await collector.sync(
                            source, page_budget=5
                        ):
                            more.add(source["id"])
                    pending = more
                    await asyncio.sleep(0)
                    # A stream of edits can keep the repair queue nonempty.
                    # Revisit completed peers and renew the catalog on schedule.
                    elapsed = time.monotonic() - started
                    if elapsed >= 900 or (wake.is_set() and elapsed >= 60):
                        wake.set()
                        break
            except RulesChanged:
                first = False
                replacement = load_rules()
                rules.clear()
                rules.update(replacement)
                continue
            busy.clear()
            await asyncio.sleep(max(0, 15 - (time.monotonic() - started)))
            try:
                await asyncio.wait_for(
                    wake.wait(), max(1, 900 - (time.monotonic() - started))
                )
            except TimeoutError:
                pass

    tasks = {asyncio.create_task(monitor()), asyncio.create_task(collect())}
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        collector.cleanup()


async def run(config, store, session, args):
    login = args.command == "login"
    if not login and (approvals := os.environ.get("ASSISTANT_APPROVALS")):
        try:
            replacement = read_rules(Path(approvals))
        except (ValueError, OSError):
            # Invalid input is not proof of withdrawal. Never authorize a run.
            if store.connected():
                store.set_connected(False)
            remove_session(session)
            Collector(store, None, {}).cleanup()
            raise PermissionError("Проверьте файл разрешений.") from None
        withdraw(Collector(store, None, {}), replacement)
    if login:
        import qrcode  # noqa: F401 - fail before connecting if terminal support is missing

        if (
            not sys.stdin.isatty()
            or not sys.stdout.isatty()
            or session.exists()
            or store.connected()
        ):
            raise PermissionError
    elif not store.connected() or not session.exists():
        if store.connected():
            store.set_connected(False)
        remove_session(session)
        Collector(store, None, {}).cleanup()
        raise PermissionError
    cooldown = session.parent / "retry-after"
    if cooldown.exists() and float(cooldown.read_text()) > time.time():
        raise PermissionError
    local = SQLiteSession(str(session))
    local.save_entities = False
    success = False
    try:
        client = TelegramClient(
            local,
            int(os.environ["ASSISTANT_API_ID"]),
            os.environ["ASSISTANT_API_HASH"],
            request_retries=0,
            flood_sleep_threshold=0,
            device_model="Personal Assistant",
        )
        try:
            await client.connect()
            if login:
                print(
                    "Подтвердите вход в Telegram на другом устройстве. Для отмены нажмите Ctrl+C."
                )
                try:
                    await authorize(client, int(config.owner_id), display)
                finally:
                    print("\033[2J\033[3J\033[H", end="", flush=True)
            verify_owner(await client.get_me(), int(config.owner_id))
            if login:
                store.set_connected(True)
                success = True
                print("Владелец подтверждён.")
            else:
                await service(
                    client,
                    store,
                    Path(os.environ["ASSISTANT_APPROVALS"]),
                    args.reapprove,
                    config.owner_id,
                )
        finally:
            await client.disconnect()
    except errors.FloodWaitError as exc:
        cooldown.write_text(str(time.time() + exc.seconds + 1))
        for source in store.sources():
            store.progress(
                source["id"],
                complete=False,
                error="Telegram ограничил частоту запросов.",
            )
        raise
    except (
        errors.UnauthorizedError,
        errors.AuthKeyError,
        errors.ChannelPrivateError,
        errors.ChannelInvalidError,
        errors.ChatAdminRequiredError,
        PermissionError,
        ValueError,
        KeyError,
    ):
        store.set_connected(False)
        raise
    finally:
        local.close()
        if (login and not success) or not store.connected():
            remove_session(session)
            Collector(store, None, {}).cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["login", "run"], nargs="?", default="run")
    parser.add_argument("--reapprove", metavar="PEER_ID")
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        from assistant.store import Store

        config = Config.from_env()
        if config.demo:
            raise PermissionError
        directory = Path(os.environ["ASSISTANT_SESSION_DIR"])
        session = private_session(directory, config.db_path)
        with (directory / "collector.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            store = Store(config.db_path, demo=False)
            Collector(store, None, {}).bind_owner(config.owner_id)
            asyncio.run(run(config, store, session, args))
    except (KeyboardInterrupt, Exception) as exc:  # noqa: BLE001 - never expose SDK details
        if isinstance(exc, PermissionError) and exc.args and exc.errno is None:
            print(exc.args[0], file=sys.stderr)
        print(
            "Сборщик остановлен. Проверьте разрешения, подключение и срок ожидания. "
            "При незавершённом входе отзовите сеанс в Telegram.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
