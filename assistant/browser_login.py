"""A device that operates the reader can approve a one-time web login.

Only an operator process on the host can register a challenge. The approved
hash is useless as a credential. The originating HTTPS page holds its preimage.
Telegram login, password verification and the reader socket stay out of HTTP.
"""

import hashlib
import re
import secrets
import sys
import time
from datetime import timedelta

from ._db import database
from .auth import LIFETIME, Sessions
from .store import _iso, _now, _online

TTL = 45


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS browser_grants(
        verifier_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS browser_sessions(
        digest TEXT PRIMARY KEY)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS web_session_closed AFTER DELETE ON mini_sessions
        BEGIN DELETE FROM browser_sessions WHERE digest=old.digest; END""")
    for suffix, condition in (
        ("end", "DELETE ON account_state"),
        ("leave", "UPDATE OF linked ON account_state WHEN new.linked=0"),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS web_session_{suffix} AFTER {condition}
        BEGIN
            DELETE FROM browser_grants;
            DELETE FROM mini_sessions WHERE digest IN (SELECT digest FROM browser_sessions);
            DELETE FROM browser_sessions;
        END""")


def _identity(s, raw):
    if (
        s.config.demo
        or not s.config.owner_id
        or not (s.config.bot_token or s.config.home_key)
        or not isinstance(raw, str)
        or not re.fullmatch("[0-9a-f]{64}", raw)
    ):
        raise PermissionError
    return s._digest(f"web-v1/{s.config.api_origin()}/{s.config.owner_id}/{raw}")


def _fresh(db):
    if (
        not _online(db)
        or not db.execute(
            """SELECT 1 FROM account_state WHERE linked=1 AND status IN ('loading','ready')
        AND heartbeat>=?""",
            (_iso(_now() - timedelta(seconds=45)),),
        ).fetchone()
    ):
        raise PermissionError


def approve(s, challenge):
    key = _identity(s, challenge)
    with database(s.config.db_path, write=True) as db:
        _fresh(db)
        now = int(time.time())
        db.execute("DELETE FROM browser_grants WHERE expires<=?", (now,))
        if db.execute("SELECT COUNT(*) FROM browser_grants").fetchone()[0] >= 8:
            raise PermissionError
        db.execute(
            "INSERT OR REPLACE INTO browser_grants VALUES(?,?)", (key, now + TTL)
        )


def redeem(s, verifier):
    if not isinstance(verifier, str) or not re.fullmatch("[0-9a-f]{64}", verifier):
        raise PermissionError
    key = _identity(s, hashlib.sha256(verifier.encode("ascii")).hexdigest())
    # Most requests are denials. Avoid writing anything for an unknown verifier.
    with database(s.config.db_path) as db:
        if not db.execute(
            "SELECT 1 FROM browser_grants WHERE verifier_hash=?", (key,)
        ).fetchone():
            raise PermissionError
    with database(s.config.db_path, write=True) as db:
        _fresh(db)
        now = int(time.time())
        if not db.execute(
            "DELETE FROM browser_grants WHERE verifier_hash=? AND expires>? RETURNING 1",
            (key, now),
        ).fetchone():
            raise PermissionError
        token = secrets.token_urlsafe(32)
        digest = s._digest(token)
        db.execute("DELETE FROM mini_sessions WHERE expires<=?", (now,))
        db.execute(
            "INSERT INTO mini_sessions VALUES(?,?,?)",
            (digest, "Сова · Веб", now + LIFETIME),
        )
        db.execute("INSERT INTO browser_sessions VALUES(?)", (digest,))
        return token


def is_browser(s, token, *, logout=False):
    if s.config.demo or not token or not re.fullmatch("[a-zA-Z0-9_-]{43}", token):
        return False
    digest = s._digest(token)
    with database(s.config.db_path, write=logout) as db:
        if not db.execute(
            "SELECT 1 FROM browser_sessions WHERE digest=?", (digest,)
        ).fetchone():
            return False
        if logout:
            db.execute("DELETE FROM mini_sessions WHERE digest=?", (digest,))
        return True


def main():
    """Private stdio, no terminal, no secrets in command arguments or output."""
    from start import load

    from .config import Config

    if sys.stdin.isatty() or sys.stdout.isatty():
        raise PermissionError
    load("bot", {"BOT_TOKEN"})
    config = Config.from_env()
    challenge = sys.stdin.buffer.read(65)
    if len(challenge) != 64:
        raise PermissionError
    approve(Sessions(config), challenge.decode("ascii"))
    print("ok")


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        sys.exit(1)
