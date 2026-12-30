"""Recovery never starts a Telegram session, bot, schedule or paid request."""

import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import pytest_asyncio
from test_account_sync import choose, client, msg, user

from assistant import recovery
from assistant.account_sync import Reader, inventory, read_page
from assistant.auth import Sessions
from assistant.enrollment import owner_id
from assistant.home_reader import home_catalog
from assistant.settings import SettingsRepo
from assistant.store import Store
from connector.home import home_config


def test_offline_recovery_does_not_load_the_telegram_reader():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, assistant.recovery; assert 'telethon' not in sys.modules",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


@pytest_asyncio.fixture
async def archive(tmp_path):
    path = tmp_path / "live" / "assistant.sqlite3"
    catalog = home_catalog(Store(path), 42, first_owner=True)
    config = home_config(path, 42)
    repo = SettingsRepo(catalog.store, config, authoritative=True)
    Sessions(config)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    tg.get_messages.return_value = [msg(7, "Чайная церемония"), msg(6, "Давно удалено")]
    await read_page(catalog, tg, peers[sid], sid)
    repo.save_digest(
        {
            "title": "Проект",
            "source_ids": [sid],
            "time": "17:00",
            "days": [1],
            "timezone": "UTC",
            "prompt": "",
            "delivery": "text",
            "enabled": True,
        }
    )
    with catalog.store._db(True) as db:
        db.execute("INSERT INTO mini_sessions VALUES('test-login','sample',9999999999)")
    return path, sid, tg


def rows(db, name):
    return db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]


def save(tmp_path, source):
    dest = tmp_path / "out"
    dest.mkdir(exist_ok=True)
    key = tmp_path / "recovery.key"
    file = recovery.backup(source, dest, key)
    return file, key


@pytest.mark.asyncio
async def test_protected_snapshot_on_active_db_reopens_only_after_owner_and_reconciliation(
    tmp_path, archive, monkeypatch
):
    path, sid, tg = archive
    with closing(sqlite3.connect(path)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        file, key = save(tmp_path, path)
        assert rows(live, "mini_sessions") == 1
        assert rows(live, "account_access") == 1
        assert (
            live.execute(
                "SELECT COUNT(*) FROM mini_items WHERE kind='digest'"
            ).fetchone()[0]
            == 1
        )
    assert file.read_bytes().startswith(b"age-encryption.org/")
    assert "Чайная церемония".encode() not in file.read_bytes()
    assert file.stat().st_mode & 0o077 == key.stat().st_mode & 0o077 == 0
    assert list(file.parent.glob("*")) == [file]
    assert key.parent != file.parent
    new = tmp_path / "restored" / "assistant.sqlite3"
    new.parent.mkdir()
    recovery.restore(file, key, new)
    assert owner_id(new) == 42
    restored = Store(new)
    with pytest.raises(PermissionError):
        home_catalog(restored, 84)
    with restored._db() as db:
        assert rows(db, "data_message") == 2
        assert rows(db, "account_access") == rows(db, "mini_sessions") == 0
        assert not db.execute("SELECT 1 FROM mini_items WHERE kind='grant'").fetchone()
        saved = json.loads(
            db.execute("SELECT data FROM mini_items WHERE kind='digest'").fetchone()[0]
        )
        assert saved["enabled"] is False and saved["delivery"] == "local"
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not restored.search("церемония")
    catalog = home_catalog(restored, 42)
    # The first restart has no session. A normal detach would destroy the archive.
    reader = Reader(catalog, tmp_path / "no-session")
    ready = asyncio.Event()

    async def once():
        ready.set()

    reader.health = once
    monkeypatch.chdir(tmp_path)
    await reader.serve(Path("read.sock"))
    assert ready.is_set()
    with restored._db() as db:
        assert rows(db, "data_message") == 2
    peers = await inventory(catalog, tg)
    assert not restored.search("церемония")
    tg.get_messages.return_value = [msg(7, "Чайная церемония")]
    await read_page(catalog, tg, peers[sid], sid)
    assert len(restored.search("церемония")) == 1
    assert not restored.search("удалено")
    catalog.detach()
    with restored._db() as db:
        assert rows(db, "data_message") == 0


def test_repeated_backup_wrong_key_short_copy_and_existing_target(tmp_path, archive):
    path, _sid, _ = archive
    first, key = save(tmp_path, path)
    original = key.read_bytes()
    second, _ = save(tmp_path, path)
    assert first != second and key.read_bytes() == original
    dest = tmp_path / "target.db"
    other = tmp_path / "other.key"
    recovery.backup(path, first.parent, other)
    with pytest.raises(recovery.Invalid):
        recovery.restore(first, other, dest)
    assert not dest.exists()
    second.write_bytes(second.read_bytes()[:-32])
    with pytest.raises(recovery.Invalid):
        recovery.restore(second, key, dest)
    assert not dest.exists()
    dest.write_bytes(b"untouched")
    with pytest.raises(FileExistsError):
        recovery.restore(first, key, dest)
    assert dest.read_bytes() == b"untouched"
    assert Store(path).search("церемония")[0]["id"] == "7"


def test_space_guard_and_atomic_interruption(tmp_path, archive, monkeypatch):
    path, _, _ = archive
    file, key = save(tmp_path, path)
    first = file.read_bytes()
    original = recovery.free_space
    monkeypatch.setattr(recovery, "free_space", lambda p: 100)
    with pytest.raises(recovery.NotEnoughSpace):
        save(tmp_path, path)
    with pytest.raises(recovery.NotEnoughSpace):
        recovery.restore(file, key, tmp_path / "bad")
    monkeypatch.setattr(recovery, "free_space", original)

    def interrupted(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr(recovery.pyrage, "encrypt_io", interrupted)
    with pytest.raises(OSError):
        save(tmp_path, path)
    assert file.read_bytes() == first
    assert list(file.parent.glob("*")) == [file]
    assert not (tmp_path / "bad").exists()


def test_refuse_newer_data_and_non_owner_dbs(tmp_path, archive):
    path, _, _ = archive
    recovery.check(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=9")
    with pytest.raises(recovery.Incompatible):
        recovery.check(path)
    with pytest.raises(recovery.Incompatible):
        save(tmp_path, path)
    demo = Store(tmp_path / "demo", demo=True)
    with pytest.raises(recovery.Incompatible):
        save(tmp_path, demo.path)


def test_one_time_import_requires_correct_legacy_binding_and_leaves_it_intact(
    tmp_path, archive
):
    path, _, _ = archive
    legacy = path.parent
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE local_owner")
    new = tmp_path / "imported.db"
    with pytest.raises(recovery.Incompatible):
        recovery.migrate(path, 84, new)
    assert not new.exists()
    recovery.migrate(path, 42, new)
    assert owner_id(new) == 42 and not owner_id(path)
    with closing(sqlite3.connect(new)) as db:
        assert rows(db, "mini_sessions") == 0 and rows(db, "account_access") == 0
        assert rows(db, "data_message") == 2
    assert Store(legacy / "assistant.sqlite3").search("церемония")
    with pytest.raises(FileExistsError):
        recovery.migrate(path, 42, new)


def test_legacy_readonly_media_keeps_uncheckpointed_rows_and_does_not_create_sidecars(
    tmp_path, archive
):
    import shutil

    path, _, _ = archive
    disk = tmp_path / "disk"
    disk.mkdir()
    original = disk / "assistant.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("DROP TABLE local_owner")
        db.execute("UPDATE data_message SET body='Лимонад' WHERE mid='7'")
        db.commit()
        for suffix in ("", "-wal"):
            shutil.copyfile(str(path) + suffix, str(original) + suffix)
    files = {p.name: p.read_bytes() for p in disk.iterdir()}
    new = tmp_path / "new.db"
    recovery.migrate(original, 42, new)
    with closing(sqlite3.connect(new)) as db:
        assert db.execute("SELECT body FROM data_message WHERE mid='7'").fetchone() == (
            "Лимонад",
        )
    assert files == {p.name: p.read_bytes() for p in disk.iterdir()}


def test_invalid_key_is_a_clean_error_and_never_replaced(tmp_path, archive):
    path, _, _ = archive
    file, key = save(tmp_path, path)
    marker = b"broken key material"
    key.write_bytes(marker)
    with pytest.raises(recovery.Invalid):
        recovery.restore(file, key, tmp_path / "other.sqlite3")
    with pytest.raises(recovery.Invalid):
        save(tmp_path, path)
    assert key.read_bytes() == marker
    assert list(file.parent.glob("*")) == [file]
