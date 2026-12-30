"""Offline owner archive backups. No network, active session or provider files.

SQLite snapshots are streamed through the age library, never home-grown
cryptography. The destination of a restore must be new. Recovery preserves
the original account binding, selections, folders and disabled schedules.
"""

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pyrage
from pyrage.x25519 import Identity

from .account_catalog import policy_signature
from .home_policy import HomeArchive

FORMAT = 1
FREE_MARGIN = 64 * 1024**2


class Invalid(Exception):
    """Unusable archive or recovery key."""


class Incompatible(Invalid):
    """Stop before writing to a different or a newer installation."""


class NotEnoughSpace(Invalid):
    pass


def free_space(path):
    return shutil.disk_usage(path).free


def space(path, expected):
    if free_space(path) < expected + FREE_MARGIN:
        raise NotEnoughSpace()


def _regular(path):
    if path.is_symlink() or not path.is_file():
        raise Invalid()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _new_file(path):
    """Publish a complete file exclusively without replacing a previous one."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        tmp = Path(output.name)
        try:
            yield output
            output.flush()
            os.fsync(output.fileno())
            os.link(tmp, path)
            sync_directory(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def _identity(key, create=False):
    if create and not key.exists() and not key.is_symlink():
        identity = Identity.generate()
        with _new_file(key) as file:
            file.write((str(identity) + "\n").encode())
    _regular(key)
    if key.stat().st_mode & 0o077 or key.stat().st_size > 1024:
        raise Invalid()
    try:
        return Identity.from_str(key.read_text().strip())
    except (ValueError, TypeError, RuntimeError, pyrage.IdentityError) as exc:
        raise Invalid() from exc


def tables(db):
    return {
        r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }


def validate(db, legacy=None, *, sealed=False):
    """Read identity and format before running any schema migrations."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    names = tables(db)
    if (
        version not in (0, FORMAT)
        or not {"data_state", "home_installation"} <= names
        or ("home_snapshot" in names) != sealed
        or ("local_owner" in names) != (legacy is None)
        or db.execute("SELECT demo FROM data_state").fetchall() != [(0,)]
    ):
        raise Incompatible()
    if legacy is None:
        row = db.execute("SELECT owner FROM local_owner WHERE id=1").fetchone()
        if not row:
            raise Incompatible()
        owner = row[0]
    else:
        owner = legacy
    if type(owner) is not int or not 1 <= owner < 10**16:
        raise Incompatible()
    expected = policy_signature(HomeArchive(owner=str(owner)))
    if db.execute("SELECT policy FROM home_installation").fetchall() != [(expected,)]:
        raise Incompatible()
    for name in ("study_binding", "account_state"):
        if name in names and any(
            row[0] != expected for row in db.execute(f"SELECT policy FROM {name}")
        ):
            raise Incompatible()
    if sealed and db.execute("SELECT format FROM home_snapshot").fetchall() != [
        (FORMAT,)
    ]:
        raise Incompatible()
    return owner


def readonly(path, *, immutable=False):
    _regular(path)
    return sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else ""),
        uri=True,
        timeout=20,
    )


def check(path, *, thorough=False, legacy=None):
    with closing(readonly(path)) as db:
        db.execute("BEGIN")
        owner = validate(db, legacy)
        if thorough:
            _integrity(db)
        return owner


def _integrity(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise Invalid()


def _isolate(db, legacy=None, *, sealed=False):
    owner = validate(db, legacy, sealed=sealed)
    names = tables(db)
    if legacy is not None:
        db.execute(
            "CREATE TABLE local_owner(id INTEGER PRIMARY KEY CHECK(id=1),owner INTEGER NOT NULL)"
        )
        db.execute("INSERT INTO local_owner VALUES(1,?)", (owner,))
    # These are disposable capabilities or unfinished actions, not content.
    for name in (
        "account_access",
        "account_wait",
        "account_cursor",
        "account_pass",
        "mini_sessions",
        "mini_used",
        "browser_grants",
        "browser_sessions",
        "home_outbox",
        "home_bot",
        "bot_offset",
        "home_offsets",
        "ai_context",
        "digest_attempt",
        "digest_job",
        "digest_queue",
        "digest_retry",
    ):
        if name in names:
            db.execute(f"DELETE FROM {name}")
    if "mini_items" in names:
        db.execute("DELETE FROM mini_items WHERE kind='grant'")
        db.execute("""UPDATE mini_items SET data=json_set(data,'$.enabled',json('false'),'$.delivery','local')
                      WHERE kind='digest'""")
    if "digest_release" in names:
        db.execute("UPDATE digest_release SET status='local' WHERE status='pending'")
    db.execute("""UPDATE data_dialog SET restoring=1,complete=0,last_sync=NULL,total=NULL,
        blocked='Требуется повторная проверка Telegram' WHERE blocked IS NULL OR restoring=1""")
    db.execute("""UPDATE account_state SET linked=0,status='idle',updated=NULL,
        revision=lower(hex(randomblob(16))),heartbeat=''""")
    db.execute(
        "CREATE TABLE IF NOT EXISTS home_recovery(id INTEGER PRIMARY KEY CHECK(id=1))"
    )
    db.execute("INSERT OR REPLACE INTO home_recovery VALUES(1)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS home_recovered AFTER INSERT ON account_access
        BEGIN DELETE FROM home_recovery; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS home_recovery_leave AFTER DELETE ON account_state
        BEGIN DELETE FROM home_recovery; END""")
    if sealed:
        db.execute("DROP TABLE home_snapshot")
    elif legacy is None:
        db.execute(
            "CREATE TABLE home_snapshot(format INTEGER NOT NULL, created TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO home_snapshot VALUES(?,?)",
            (FORMAT, datetime.now(UTC).isoformat()),
        )
    db.execute(f"PRAGMA user_version={FORMAT}")


def _finish_copy(path, *, legacy=None, sealed=False):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA secure_delete=ON")
        with db:
            _isolate(db, legacy, sealed=sealed)
        db.execute("VACUUM")
        _integrity(db)
    with path.open("rb") as file:
        os.fsync(file.fileno())


def _snapshot(source, target, legacy=None):
    with closing(readonly(source)) as live, closing(sqlite3.connect(target)) as copy:
        validate(live, legacy)
        live.backup(copy, pages=256, sleep=0.1)
    _finish_copy(target, legacy=legacy)


def backup(source, dest, key, *, staging=None):
    check(source)
    scratch = staging or source.parent
    size = source.stat().st_size
    wal = source.with_name(source.name + "-wal")
    if wal.exists():
        size += wal.stat().st_size
    space(scratch, size * 3)
    space(dest, size)
    identity = _identity(key, create=True)
    name = datetime.now(UTC).strftime("sova-%Y%m%d-%H%M%SZ-") + uuid4().hex[:8] + ".age"
    target = dest / name
    with tempfile.TemporaryDirectory(dir=scratch) as root:
        temp = Path(root) / "copy.sqlite3"
        _snapshot(source, temp)
        with temp.open("rb") as plain, _new_file(target) as encrypted:
            try:
                pyrage.encrypt_io(plain, encrypted, [identity.to_public()])
            except (pyrage.EncryptError, pyrage.RecipientError) as exc:
                raise Invalid() from exc
    return target


@contextmanager
def _destination(path):
    if any(
        p.exists() or p.is_symlink()
        for p in (
            path,
            *[path.with_name(path.name + s) for s in ("-wal", "-shm", "-journal")],
        )
    ):
        raise FileExistsError
    with tempfile.TemporaryDirectory(dir=path.parent) as root:
        tmp = Path(root) / "restore.sqlite3"
        yield tmp
        tmp.chmod(0o600)
        os.link(tmp, path)
        sync_directory(path.parent)


def restore(archive, key, target):
    _regular(archive)
    identity = _identity(key)
    space(target.parent, archive.stat().st_size * 3)
    with _destination(target) as tmp:
        with archive.open("rb") as encrypted, tmp.open("xb") as plain:
            try:
                pyrage.decrypt_io(encrypted, plain, [identity])
            except (pyrage.DecryptError, OSError, ValueError) as exc:
                raise Invalid() from exc
        try:
            _finish_copy(tmp, sealed=True)
        except sqlite3.Error as exc:
            raise Invalid() from exc


def _source_files(source):
    files = {}
    for suffix in ("", "-wal", "-journal"):
        f = source.with_name(source.name + suffix)
        if suffix and not f.exists() and not f.is_symlink():
            continue
        _regular(f)
        st = f.stat()
        files[suffix] = (st.st_ino, st.st_size, st.st_mtime_ns)
    return files


def migrate(source, owner, target):
    """Import a stopped 0.x install without opening SQLite on its read-only mount.

    SQLite in WAL mode may need to create shared memory even for a read-only
    connection. Stage the DB and any uncheckpointed journal together. Only the
    disposable copy may rebuild shared memory or perform recovery.
    """
    before = _source_files(source)
    space(target.parent, sum(size for _inode, size, _time in before.values()) * 3)
    with _destination(target) as tmp:
        for suffix in before:
            shutil.copyfile(str(source) + suffix, str(tmp) + suffix)
        if _source_files(source) != before:
            raise Invalid()
        check(tmp, legacy=owner)
        _finish_copy(tmp, legacy=owner)
