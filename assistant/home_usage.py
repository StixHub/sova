"""Per-installation accounting for outbound model calls, without content or keys.

One reservation precedes each inference HTTP request. We count attempts, even
if the process exits, as the provider may already have billed them. Only the
writer can update the meter. The app and scheduler mount it read-only.
"""

import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .store import _iso
from .study_writer import Unavailable

DB = Path("/meter/usage.sqlite3")


def iso(epoch):
    return _iso(datetime.fromtimestamp(epoch, UTC)) if epoch else None


def allows(model, task):
    if model is None:
        return False
    if task == "digest":
        return model.digests
    if task == "review":
        return model.background == "all" or (
            model.background == "new" and bool(model.since)
        )
    return task in ("answer", "lookup") and model.questions


def _snapshot(db, model, now):
    today = now - now % 86400
    used, background, tokens, missing, failed = db.execute(
        """SELECT count(*), coalesce(sum(task='review'), 0),
        coalesce(sum(tokens),0), count(*)-count(tokens), count(*)-count(success)
        FROM calls WHERE at>=?""",
        (today,),
    ).fetchone()
    window = db.execute(
        "SELECT at FROM calls WHERE at>? ORDER BY at DESC LIMIT 12", (now - 60,)
    ).fetchall()
    cooldown = db.execute(
        "SELECT reason,until FROM cooldown WHERE until>?", (now,)
    ).fetchone()

    def status(review):
        if used >= model.daily:
            return "daily_limit", today + 86400
        if review and not allows(model, "review"):
            return "off", None
        if review and background >= model.background_daily:
            return "background_limit", today + 86400
        if review and model.questions and used + 1 >= model.daily and model.daily > 1:
            return "priority", today + 86400
        if cooldown:
            return cooldown
        limit = 10 if review else 12
        if len(window) >= limit:
            return "rate_limit", window[limit - 1][0] + 60
        return "ready", None

    state, until = status(False)
    reviewing, next_review = status(True)
    return {
        "used": used,
        "limit": model.daily,
        "background_used": background,
        "background_limit": model.background_daily,
        "tokens": tokens,
        "missing_usage": missing,
        "unconfirmed": failed,
        "status": state,
        "retry_at": iso(until),
        "review_status": reviewing,
        "review_retry_at": iso(next_review),
        "resets_at": iso(today + 86400),
    }


class Meter:
    def __init__(self, model, path=DB, *, clock=time.time):
        self.model = model
        self.path = path
        self.clock = clock
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS calls(
              id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
              task TEXT NOT NULL, tokens INTEGER, success INTEGER);
            CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
            CREATE TABLE IF NOT EXISTS cooldown(
              singleton INTEGER PRIMARY KEY CHECK(singleton=1),reason TEXT,until INTEGER);
            """)

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            return _snapshot(db, self.model, int(self.clock()))

    @contextmanager
    def reserve(self, task):
        if not allows(self.model, task):
            raise Unavailable
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            stats = _snapshot(db, self.model, now)
            if stats["review_status" if task == "review" else "status"] != "ready":
                raise Unavailable
            if task == "lookup" and (
                stats["used"] + 1 >= self.model.daily
                or db.execute(
                    "SELECT count(*) FROM calls WHERE at>?", (now - 60,)
                ).fetchone()[0]
                >= 11
            ):
                # The last request is more useful for synthesis than query expansion.
                raise Unavailable
            db.execute("DELETE FROM calls WHERE at<?", (now - 86400,))
            call = db.execute(
                "INSERT INTO calls(at,task) VALUES(?,?)", (now, task)
            ).lastrowid

        tokens = None

        def record(usage):
            nonlocal tokens
            total = usage.get("total_tokens") if isinstance(usage, dict) else None
            if type(total) is int and 0 <= total <= 1_000_000_000:
                tokens = total

        success = None
        delay = 0
        reason = "provider_error"
        try:
            yield record
            success = 1
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 429:
                reason = "provider_limit"
                raw = exc.response.headers.get("retry-after", "")
                delay = (
                    max(1, min(86400, int(raw)))
                    if raw.isascii() and raw.isdigit() and len(raw) <= 9
                    else 60
                )
            elif code in (401, 403):
                reason = "provider_auth"
                delay = 120
            elif code in (400, 404, 405, 415, 422):
                # An incompatible endpoint can reject every background attempt.
                reason = "provider_config"
                delay = 120
            elif code >= 500:
                delay = 30
            raise
        except (httpx.TransportError, TimeoutError):
            delay = 20
            raise
        finally:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "UPDATE calls SET tokens=?,success=? WHERE id=?",
                    (tokens, success, call),
                )
                if delay:
                    db.execute(
                        """INSERT INTO cooldown VALUES(1,?,?)
                    ON CONFLICT(singleton) DO UPDATE SET reason=excluded.reason,until=excluded.until
                    WHERE excluded.until>cooldown.until""",
                        (reason, int(self.clock()) + delay),
                    )


def pulse(path, revision):
    temp = path.with_suffix(".new")
    temp.write_text(revision)
    os.replace(temp, path)


def alive(path, revision):
    try:
        return (
            0 <= time.time() - path.stat().st_mtime < 55
            and path.read_text() == revision
        )
    except (OSError, ValueError):
        return False


def status(options, path=DB):
    model = options.model
    if not model:
        return {"status": "off", "review_status": "off"}
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)
        ) as db:
            db.execute("BEGIN")
            stats = _snapshot(db, model, int(time.time()))
    except (sqlite3.Error, OSError):
        stats = {}
    if not stats or not alive(path.with_name("writer.live"), options.revision):
        stats.update(status="offline", review_status="offline")
    return stats
