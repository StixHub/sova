"""Personal editions are committed locally. The bot only drains delivery IDs.

A dispatch references a release and the bot selected when it was created.
Deletion of an input purges the release and its dispatch atomically. No
message text, credentials, or copies of a generated body enter the outbox.
"""

import json
import os
from datetime import UTC, timedelta

from . import digests
from .local_settings import read_options
from .store import _close, _iso, _now, _online, _permit


def _current(repo):
    options = repo.config.installation
    if not options or not options.ready:
        raise PermissionError
    if os.getenv("SOVA_CONFIG_REVISION") and read_options() != options:
        raise PermissionError
    return options


def _schema(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS home_outbox(
             release TEXT PRIMARY KEY, bot INTEGER NOT NULL,
             retry_at TEXT NOT NULL, expires TEXT NOT NULL, attempts INTEGER NOT NULL)""",
        """CREATE TRIGGER IF NOT EXISTS home_outbox_drop AFTER DELETE ON digest_release
             BEGIN DELETE FROM home_outbox WHERE release=old.id; END""",
        """CREATE TRIGGER IF NOT EXISTS home_outbox_cancel AFTER UPDATE OF data ON mini_items
           WHEN old.kind='digest' AND old.data<>new.data
           BEGIN
             DELETE FROM home_outbox WHERE release IN (SELECT id FROM digest_release WHERE schedule=old.id);
             UPDATE digest_release SET status='local' WHERE schedule=old.id AND status='pending';
           END""",
        """CREATE TRIGGER IF NOT EXISTS home_outbox_pause AFTER UPDATE OF paused,blocked,restoring ON data_dialog
           WHEN new.paused IS NOT NULL OR new.blocked IS NOT NULL OR new.restoring
           BEGIN
             UPDATE digest_release SET status='local' WHERE status='pending' AND schedule IN (
               SELECT id FROM mini_items WHERE kind='digest'
               AND new.sid IN (SELECT value FROM json_each(data,'$.source_ids')));
             DELETE FROM home_outbox WHERE release IN (SELECT id FROM digest_release WHERE status='local');
           END""",
        """CREATE TABLE IF NOT EXISTS home_offsets(
             bot INTEGER PRIMARY KEY, next_update INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS home_services(sid TEXT PRIMARY KEY)""",
        "CREATE TABLE IF NOT EXISTS bot_offset(id INTEGER PRIMARY KEY,next_update INTEGER)",
    ):
        db.execute(sql)


def configure(repo):
    """Switch bots transactionally. A new bot receives no older approvals."""
    from . import answers
    from .account_catalog import source_key

    digests._init(repo)
    with repo.store._db(True) as db:
        _schema(db)
        options = _current(repo)
        new = options.bot.id if options.bot else None
        row = db.execute("SELECT bot FROM home_bot").fetchone()
        old = row[0] if row else None
        if new:
            key = source_key(repo.config.owner_id, new)
            alias = db.execute(
                "SELECT sid FROM account_alias WHERE peer_key=?", (key,)
            ).fetchone()
            sid = alias[0] if alias else key
            db.execute("INSERT OR IGNORE INTO home_services VALUES(?)", (sid,))
            if db.execute(
                "SELECT 1 FROM data_dialog WHERE sid=? AND blocked IS NOT 'Служебный чат'",
                (sid,),
            ).fetchone():
                _close(db, sid, "Служебный чат")
                db.execute(
                    "UPDATE data_dialog SET selection=NULL,paused=NULL WHERE sid=?",
                    (sid,),
                )
                db.execute(
                    "UPDATE account_state SET revision=lower(hex(randomblob(16)))"
                )
        if old == new:
            return

        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='browser_sessions'"
        ).fetchone():
            # A later re-addition of the original bot must not reactivate
            # a previous Mini App session. Local browser access is separate.
            db.execute(
                "DELETE FROM mini_sessions WHERE digest NOT IN (SELECT digest FROM browser_sessions)"
            )
        if old:
            db.execute(
                "INSERT OR REPLACE INTO home_offsets SELECT ?,next_update FROM bot_offset WHERE id=1",
                (old,),
            )
        db.execute("DELETE FROM home_bot")
        db.execute("DELETE FROM bot_offset")
        if new:
            db.execute("INSERT INTO home_bot(id,bot,observed) VALUES(1,?,0)", (new,))
            db.execute(
                "INSERT INTO bot_offset SELECT 1,next_update FROM home_offsets WHERE bot=?",
                (new,),
            )

        owner = repo.config.owner_id + ":telegram"
        answers._context(db)
        db.execute("DELETE FROM ai_context WHERE owner=?", (owner,))
        db.execute(
            "INSERT OR REPLACE INTO ai_reset VALUES(?,lower(hex(randomblob(16))))",
            (owner,),
        )
        db.execute("DELETE FROM home_outbox")
        db.execute("UPDATE digest_release SET status='local' WHERE status='pending'")
        digests.trim_history(db, local=True)
        # A previous choice to send the full text only applied to the old bot.
        db.execute("""UPDATE mini_items SET data=json_set(data,'$.delivery','local')
             WHERE kind='digest' AND json_extract(data,'$.delivery')<>'local'""")


def bound(db, repo):
    """Both the manifest and the durable destination must agree."""
    options = _current(repo)
    target = options.bot.id if options.bot else None
    row = db.execute("SELECT bot FROM home_bot").fetchone()
    if target != (row[0] if row else None):
        raise PermissionError
    return target


def scope(db, d):
    """Read only the selected chat metadata and permissions, in one snapshot."""
    if not _online(db) or not db.execute("SELECT 1 FROM study_binding").fetchone():
        raise PermissionError
    sources = {
        r["sid"]: r
        for r in db.execute(
            "SELECT * FROM data_dialog WHERE sid IN (SELECT value FROM json_each(?))",
            (json.dumps(d["source_ids"]),),
        )
    }
    partial = False
    shape = []
    oldest = _iso(_now() - timedelta(minutes=30))
    for sid in d["source_ids"]:
        row = sources.get(sid)
        if (
            not row
            or not _permit(row, "archive")
            or (d["delivery"] == "text" and not _permit(row, "deliver"))
        ):
            raise PermissionError
        source = json.loads(row["selection"])
        shape.append(
            [
                sid,
                source["since"],
                source["topic_ids"],
                source["context"],
                source["label"],
            ]
        )
        partial |= (
            not row["complete"]
            or bool(row["error"])
            or not row["last_sync"]
            or row["last_sync"] <= oldest
        )
    return digests.scope_id(shape, True), partial


def _verify(db, repo, d, expected):
    target = bound(db, repo)
    row = db.execute(
        "SELECT data FROM mini_items WHERE id=? AND kind='digest'", (d["id"],)
    ).fetchone()
    if (
        not row
        or not d["enabled"]
        or json.loads(row[0]) != d
        or scope(db, d)[0] != expected
    ):
        raise PermissionError
    if d["delivery"] != "local" and not target:
        raise PermissionError
    return target


def enqueue(db, repo, d, expected, key, now, *, has_sources):
    target = _verify(db, repo, d, expected)
    # A quiet check is useful feedback, but repeated quiet days should
    # not push real reports out of the owner's bounded history.
    db.execute(
        "DELETE FROM digest_release WHERE schedule=? AND status='checked'", (d["id"],)
    )
    if not has_sources:
        return "checked"
    if d["delivery"] == "local":
        return "local"
    db.execute(
        "INSERT INTO home_outbox VALUES(?,?,?,?,0)",
        (key, target, now.isoformat(), (now + timedelta(days=1)).isoformat()),
    )
    return "pending"


def expire(repo, now):
    stamp = now.isoformat()
    with repo.store._db() as db:
        if not db.execute(
            "SELECT 1 FROM home_outbox WHERE expires<=?", (stamp,)
        ).fetchone():
            return
    with repo.store._db(True) as db:
        db.execute(
            """UPDATE digest_release SET status='failed' WHERE status='pending' AND id IN (
          SELECT release FROM home_outbox WHERE expires<=?)""",
            (stamp,),
        )
        db.execute("DELETE FROM home_outbox WHERE expires<=?", (stamp,))
        digests.trim_history(db, local=True)


def reserve_delivery(repo, *, now=None):
    """Claim an edition once, marking it uncertain until the sender replies."""
    now = (now or _now()).astimezone(UTC)
    expire(repo, now)
    with repo.store._db() as db:
        target = bound(db, repo)
        if (
            not target
            or not db.execute(
                "SELECT 1 FROM home_bot WHERE bot=? AND started AND observed BETWEEN unixepoch()-60 AND unixepoch()+1",
                (target,),
            ).fetchone()
        ):
            return None
        row = db.execute(
            """SELECT r.*,o.attempts,o.expires,i.data FROM home_outbox o
            JOIN digest_release r ON r.id=o.release JOIN mini_items i ON i.id=r.schedule AND i.kind='digest'
            WHERE o.retry_at<=? AND r.status='pending' AND o.bot=? ORDER BY r.created,r.rowid LIMIT 1""",
            (now.isoformat(), target),
        ).fetchone()
    if not row:
        return None
    d = json.loads(row["data"])
    key = row["id"]
    try:
        # The body only leaves SQLite after a fresh evidence and scope check.
        rows = digests._versions(
            repo, d, [v for _, _, v in json.loads(row["refs"])], archive=True
        )
        if not rows:  # Older versions could queue a receipt without any citations.
            raise PermissionError
        recommendation = (
            digests.telegram_text(
                {"text": row["body"], "partial": bool(row["partial"]), "sources": rows}
            )
            if d["delivery"] == "text"
            else "Готов новый дайджест. Откройте Сову и выберите «История выпусков»."
        )
        with repo.store._db(True) as db:
            if _verify(db, repo, d, row["scope"]) != target or d["delivery"] == "local":
                raise PermissionError
            # Mark as uncertain *before* attempting network I/O. Never automatically
            # resubmit after an ambiguous response, crash or shutdown. Keep
            # the outbox row as a retention pin until settlement or expiry.
            if not db.execute(
                """UPDATE digest_release SET status='uncertain'
                WHERE id=? AND status='pending' AND EXISTS (
                    SELECT 1 FROM home_outbox WHERE release=digest_release.id
                    AND bot=? AND attempts=? AND retry_at<=? AND expires>?)""",
                (key, target, row["attempts"], now.isoformat(), now.isoformat()),
            ).rowcount:
                return None
        return {"release": key, "attempt": row["attempts"], "text": recommendation}
    except PermissionError:
        with repo.store._db(True) as db:
            db.execute("DELETE FROM home_outbox WHERE release=?", (key,))
            db.execute(
                "UPDATE digest_release SET status='local' WHERE id=? AND status='pending'",
                (key,),
            )
            digests.trim_history(db, local=True)
        return None


def settle_delivery(repo, key, attempts, outcome, *, now=None, retry_after=0):
    """Settle only the specific reserved attempt. Ambiguous failures never retry."""
    if (
        outcome not in ("failed", "sent", "uncertain")
        or type(attempts) is not int
        or not 0 <= attempts <= 2
        or type(retry_after) is not int
        or retry_after < 0
    ):
        raise ValueError
    now = (now or _now()).astimezone(UTC)
    with repo.store._db(True) as db:
        row = db.execute(
            """SELECT o.bot, o.expires, r.scope, i.data FROM home_outbox o
                JOIN digest_release r ON r.id=o.release
                JOIN mini_items i ON i.id=r.schedule AND i.kind='digest'
                WHERE o.release=? AND o.attempts=? AND r.status='uncertain'""",
            (key, attempts),
        ).fetchone()
        if not row:
            return False
        target, expires, expected, data = row
        if outcome == "failed" and attempts < 2:
            delay = max((60, 600)[attempts], min(retry_after, 86400))
            at = (now + timedelta(seconds=delay)).isoformat()
            try:
                retry = (
                    at < expires
                    and _verify(db, repo, json.loads(data), expected) == target
                )
            except PermissionError:
                retry = False
            if (
                retry
                and db.execute(
                    """UPDATE home_outbox SET retry_at=?, attempts=attempts+1
                   WHERE release=? AND bot=? AND attempts=?""",
                    (at, key, target, attempts),
                ).rowcount
            ):
                outcome = "pending"
        if outcome != "pending":
            db.execute("DELETE FROM home_outbox WHERE release=?", (key,))
        db.execute(
            "UPDATE digest_release SET status=? WHERE id=? AND status='uncertain'",
            (outcome, key),
        )
        digests.trim_history(db, local=True)
        return True


def flush(repo, send, *, now=None):
    """One bounded send in the bot process. A failure never regenerates the text."""
    shipment = reserve_delivery(repo, now=now)
    if not shipment:
        return
    try:
        send(shipment["text"])
    except digests.Rejected:
        outcome = "failed"
    except Exception:  # noqa: BLE001 - ambiguous result, preserve the receipt
        outcome = "uncertain"
    else:
        outcome = "sent"
    settle_delivery(repo, shipment["release"], shipment["attempt"], outcome, now=now)


def tick(repo, *, now=None):
    now = (now or _now()).astimezone(UTC)
    _current(repo)
    expire(repo, now)
    digests.tick(repo, None, now=now)


def arm(db, d):
    """Anchor a new schedule at save, even if the worker is down at its first slot."""
    if not d["enabled"]:
        db.execute("DELETE FROM digest_job WHERE id=?", (d["id"],))
        db.execute("DELETE FROM digest_clock WHERE id=?", (d["id"],))
        return
    initial = digests._previous(
        d, _now().replace(second=0, microsecond=0) - timedelta(seconds=1)
    )
    value = initial.isoformat()
    # The scope hash is resolved by the worker, after pause/reconnect checks.
    # A nonempty marker preserves this anchor when the scope is first resolved.
    db.execute(
        """INSERT INTO digest_clock VALUES (?,'pending',?,?,'',0)
            ON CONFLICT(id) DO UPDATE SET last=max(last,excluded.last),scope='pending'
            WHERE digest_clock.scope=''""",
        (d["id"], value, value),
    )


def summary(repo):
    from .home_usage import alive

    with repo.store._db() as db:
        waiting = db.execute(
            """SELECT count(*) FROM home_outbox o JOIN digest_release r
            ON r.id=o.release WHERE r.status='pending'"""
        ).fetchone()[0]
        started = db.execute(
            "SELECT count(*) FROM digest_retry WHERE reason='started'"
        ).fetchone()[0]
    return {
        "active": alive(
            repo.store.path.with_name("scheduler.live"),
            repo.config.installation.revision,
        ),
        "waiting": waiting,
        "preparing": started,
    }
