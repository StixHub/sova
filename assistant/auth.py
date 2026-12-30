"""Exchange a fresh signed Mini App launch once for a bounded opaque session."""

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl

from ._db import database
from .config import Config

FRESH = 300
LIFETIME = 3600
_CLOCK = """CREATE TABLE IF NOT EXISTS mini_clock (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), observed INTEGER, ahead INTEGER
)"""


def record_telegram_clock(path, header):
    """Only the bot calls this, with Date from a successful HTTPS getUpdates response."""
    if not header:
        return
    try:
        stamp = parsedate_to_datetime(header)
        if stamp.tzinfo is None:
            return
        now = int(time.time())
        delta = int(stamp.timestamp()) - now
        # Never turn the clock back or accept grossly inconsistent samples.
        if not 0 <= delta <= 30:
            return
        with database(path, write=True) as db:
            db.execute(_CLOCK)
            db.execute("INSERT OR REPLACE INTO mini_clock VALUES(1,?,?)", (now, delta))
    except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error):
        # Missing clock evidence cannot prevent polling or relax authentication.
        return


def _launch_time(db, now):
    sample = db.execute(
        "SELECT ahead FROM mini_clock WHERE singleton=1 AND ? - observed BETWEEN 0 AND 90 AND ahead BETWEEN 1 AND 30",
        (now,),
    ).fetchone()
    # HTTP Date is rounded to seconds. The extra second covers its granularity.
    return now + min(30, sample[0] + 1) if sample else now


def _unique(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError
    return values


def _verify(data: str, config: Config, now: int):
    try:
        if not data.isascii() or re.search(r"%(?![0-9a-fA-F]{2})", data):
            raise ValueError
        fields = _unique(
            parse_qsl(
                data,
                keep_blank_values=True,
                strict_parsing=True,
                errors="strict",
                max_num_fields=32,
            )
        )
        signature = fields.pop("hash")
        if any(
            not re.fullmatch("[a-z_]+", k) or "\n" in v or "\r" in v
            for k, v in fields.items()
        ):
            raise ValueError
        checked = "\n".join(
            f"{key}={value}" for key, value in sorted(fields.items())
        ).encode()
        key = hmac.digest(b"WebAppData", config.bot_token.encode(), "sha256")
        if not hmac.compare_digest(
            hmac.digest(key, checked, "sha256").hex(), signature
        ):
            raise ValueError
        stamp = fields["auth_date"]
        if (
            not re.fullmatch("[1-9][0-9]{0,10}", stamp)
            or not 0 <= now - int(stamp) < FRESH
        ):
            raise ValueError
        user = json.loads(fields["user"], object_pairs_hook=_unique)
        if type(user["id"]) is not int or str(user["id"]) != config.owner_id:
            raise ValueError
        name = user.get("first_name", "Владелец")
        if not isinstance(name, str) or len(name.encode()) > 1024:
            raise ValueError
        return name, hashlib.sha256(signature.encode()).hexdigest(), int(stamp) + FRESH
    except (TypeError, KeyError, ValueError, RecursionError):
        raise PermissionError from None


class Sessions:
    frame_cookie = "__Host-mini_frame"

    def __init__(self, config: Config):
        self.config = config
        self.cookie = "demo_session" if config.demo else "__Host-mini_session"
        with database(config.db_path, write=True) as db:
            db.execute(_CLOCK)
            db.execute(
                "CREATE TABLE IF NOT EXISTS mini_used (signature TEXT PRIMARY KEY, expires INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS mini_sessions (digest TEXT PRIMARY KEY, name TEXT, expires INTEGER)"
            )
            if (
                not config.demo
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_state'"
                ).fetchone()
            ):
                from .browser_login import setup

                setup(db)

    def _digest(self, token, *, embedded=False):
        if embedded:
            token = "frame:" + token
        return hmac.digest(
            (self.config.home_key or self.config.bot_token).encode(),
            token.encode(),
            "sha256",
        ).hex()

    def login(self, data: str, *, embedded=False):
        if self.config.home_key:
            raise PermissionError
        token = secrets.token_urlsafe(32)
        with database(self.config.db_path, write=True) as db:
            if self.config.installation:
                # The retiring Mini App process might still be handling a
                # launch while a different bot has taken over the archive.
                active = self.config.installation.bot
                if (
                    not active
                    or not db.execute(
                        "SELECT 1 FROM home_bot WHERE bot=?", (active.id,)
                    ).fetchone()
                ):
                    raise PermissionError
            now = int(time.time())
            db.execute("DELETE FROM mini_sessions WHERE expires<=?", (now,))
            db.execute("DELETE FROM mini_used WHERE expires<=?", (now,))
            if self.config.demo:
                if data:
                    raise PermissionError
                name = "Демо"
            else:
                name, signature, expires = _verify(
                    data, self.config, _launch_time(db, now)
                )
                # Keep the replay entry until the *uncorrected* wall clock also
                # passes the signed cutoff, even if the offset sample expires.
                if not db.execute(
                    "INSERT OR IGNORE INTO mini_used VALUES (?,?)", (signature, expires)
                ).rowcount:
                    raise PermissionError
            db.execute(
                "INSERT INTO mini_sessions VALUES (?,?,?)",
                (self._digest(token, embedded=embedded), name, now + LIFETIME),
            )
        return token, name

    def resolve_cookies(self, headers: list[str]):
        # A cookie dict would silently discard duplicates. A real browser sends
        # only one of the top-level and partitioned cookies for this context.
        names = {self.cookie} if self.config.demo else {self.cookie, self.frame_cookie}
        matches = []
        for header in headers:
            for field in header.split(";"):
                name, _, value = field.strip().partition("=")
                if name.strip() in names:
                    matches.append((name.strip(), value))
        if len(matches) != 1:
            return None
        name, token = matches[0]
        return self.resolve(token, embedded=name == self.frame_cookie)

    def resolve(self, token, *, embedded=False):
        if not token or not re.fullmatch("[a-zA-Z0-9_-]{43}", token):
            return None
        with database(self.config.db_path) as db:
            row = db.execute(
                "SELECT name FROM mini_sessions WHERE digest=? AND expires>?",
                (self._digest(token, embedded=embedded), int(time.time())),
            ).fetchone()
            return row[0] if row else None

    def clear(self):
        with database(self.config.db_path, write=True) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='browser_grants'"
            ).fetchone():
                db.execute("DELETE FROM browser_grants")
            db.execute("DELETE FROM mini_sessions")
