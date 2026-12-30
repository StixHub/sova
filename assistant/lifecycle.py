"""Coordinate Store transitions with optional Mini App tables in one transaction."""

import json
import sqlite3

# Restoring=1 temporarily closes all reads while the reader revalidates the
# account and its messages. Real denials clear restoring and invalidate data.
_PERMANENT_BLOCK_CHANGE = """(CASE WHEN old.restoring<>1 THEN old.blocked END)
    IS NOT (CASE WHEN new.restoring<>1 THEN new.blocked END)"""


def install_scope_triggers(db: sqlite3.Connection) -> None:
    """Install or upgrade before the first Store read can expire a lease."""
    for table, trigger, body in (
        (
            "conversation",
            "conversation_change",
            f"""AFTER UPDATE OF rights,selection,expires,blocked ON data_dialog
            WHEN old.rights IS NOT new.rights OR old.selection IS NOT new.selection
            OR old.expires IS NOT new.expires OR {_PERMANENT_BLOCK_CHANGE} BEGIN
            DELETE FROM conversation WHERE id IN
                (SELECT cid FROM conversation_ref WHERE sid=old.sid)
                OR old.sid IN (SELECT value FROM json_each(scope));
            END""",
        ),
        (
            "study_note",
            "study_note_scope",
            f"""AFTER UPDATE OF selection,blocked,paused ON data_dialog
            WHEN old.selection IS NOT new.selection OR {_PERMANENT_BLOCK_CHANGE}
            OR old.paused IS NOT new.paused BEGIN DELETE FROM study_note; END""",
        ),
    ):
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
        ).fetchone():
            continue
        required = f"CREATE TRIGGER {trigger} {body}"
        existing = db.execute(
            "SELECT sql FROM sqlite_schema WHERE type='trigger' AND name=?", (trigger,)
        ).fetchone()
        if existing and existing[0] == required:
            continue
        db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        db.execute(required)


def _installed(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='mini_items'"
        ).fetchone()
        is not None
    )


def model_stages(db: sqlite3.Connection, demo: bool) -> tuple[bool, str | None]:
    """The settings owner resets opt-ins on provider changes. Demo has no vectors."""
    if not _installed(db):
        return demo, None
    row = db.execute(
        "SELECT data FROM mini_items WHERE kind='settings' AND id='1'"
    ).fetchone()
    if not row:
        return demo, None
    settings = json.loads(row[0])
    if settings.get("model_enabled") is not True:
        return False, None
    if not demo and settings.get("semantic_enabled") is True:
        return True, settings["provider"]
    return True, None


def vector_count(db: sqlite3.Connection, sid: str, cutoff: str, provider: str) -> int:
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ai_vector'"
    ).fetchone():
        return 0
    return db.execute(
        """SELECT count(*) FROM data_message m
        JOIN ai_vector v ON v.version=m.version
        WHERE m.sid=? AND m.sent>=? AND v.provider=? AND v.vector IS NOT NULL""",
        (sid, cutoff, provider),
    ).fetchone()[0]


def reset_scan(db: sqlite3.Connection, sid: str | None = None, *, forget=False) -> None:
    """Force the next scan to include the full retained interval."""
    tables = ["collector_cursor", "collector_latest"]
    if forget:
        tables.extend(("collector_seen", "collector_pending"))
    for name in tables:
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
        ).fetchone():
            if sid is None:
                db.execute(f"DELETE FROM {name}")
            else:
                db.execute(f"DELETE FROM {name} WHERE sid=?", (sid,))


def prune_tracking(db: sqlite3.Connection) -> None:
    """Drop orphan IDs including hints recorded by pre-retention collectors."""
    for name in ("collector_seen", "collector_pending"):
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
        ).fetchone():
            db.execute(f"""DELETE FROM {name} AS t WHERE NOT EXISTS(
                SELECT 1 FROM data_message m WHERE m.sid=t.sid AND m.mid=CAST(t.mid AS TEXT))""")


def retention(db: sqlite3.Connection) -> int | None:
    days = db.execute("SELECT retention FROM data_state").fetchone()[0]
    if days is not None or not _installed(db):
        return days
    row = db.execute(
        "SELECT data FROM mini_items WHERE kind='settings' AND id='1'"
    ).fetchone()
    return json.loads(row[0])["retention_days"] if row else 90


def invalidate(
    db: sqlite3.Connection, sid: str | None = None, *, topics: list[str] | None = None
) -> None:
    """Drop affected schedules as a unit. Never encode an empty intersection as all topics.

    No sid means the whole installation. Supplying topics preserves the intersection
    on a topic-only change. Other transitions invalidate that source's grant scope.
    """
    if not _installed(db):
        return
    if sid is None:
        db.execute("DELETE FROM mini_items WHERE kind IN ('digest','grant')")
        return
    db.execute(
        """DELETE FROM mini_items WHERE kind='digest'
        AND ? IN (SELECT value FROM json_each(data,'$.source_ids'))""",
        (sid,),
    )
    grants = db.execute(
        """SELECT id,data FROM mini_items WHERE kind='grant'
        AND ? IN (SELECT json_extract(value,'$.source_id') FROM json_each(data,'$.scopes'))""",
        (sid,),
    ).fetchall()
    for gid, raw in grants:
        grant = json.loads(raw)
        scopes = []
        for scope in grant["scopes"]:
            if scope["source_id"] != sid:
                scopes.append(scope)
            elif topics:
                kept = [t for t in (scope["topic_ids"] or topics) if t in topics]
                if kept:
                    scopes.append({"source_id": sid, "topic_ids": kept})
        if not scopes:
            db.execute("DELETE FROM mini_items WHERE kind='grant' AND id=?", (gid,))
        elif scopes != grant["scopes"]:
            db.execute(
                "UPDATE mini_items SET data=? WHERE kind='grant' AND id=?",
                (json.dumps(grant | {"scopes": scopes}), gid),
            )


class StaleCollection(Exception):
    """The owner changed the source after a collector request started."""


def generation(db: sqlite3.Connection, sid: str) -> str:
    installation, source = db.execute(
        """SELECT (SELECT token FROM data_generation WHERE sid=''),
                  (SELECT token FROM data_generation WHERE sid=?)""",
        (sid,),
    ).fetchone()
    return installation + ":" + (source or "")


def check_generation(db: sqlite3.Connection, sid: str, expected: str | None) -> None:
    if expected is not None and expected != generation(db, sid):
        raise StaleCollection


def track(db: sqlite3.Connection, sid: str, rows: list[dict]) -> None:
    """Commit retained IDs alongside message versions. Never cache rejected rows."""
    db.executemany(
        """INSERT OR IGNORE INTO collector_seen(sid,mid)
        SELECT sid,CAST(mid AS INTEGER) FROM data_message WHERE sid=? AND mid=?""",
        ((sid, r["id"]) for r in rows if not r.get("deleted")),
    )
    db.executemany(
        "DELETE FROM collector_seen WHERE sid=? AND mid=?",
        ((sid, r["id"]) for r in rows if r.get("deleted")),
    )


def install_approval_tracking(db: sqlite3.Connection) -> None:
    """Track approval lifetimes independently of local collection settings.

    Rights can change and then return to the same value while Telegram is
    answering. Equality of the current rights or dialog ID is insufficient.
    """
    db.executescript("""
        CREATE TABLE IF NOT EXISTS collector_approval(sid TEXT PRIMARY KEY, token TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS collector_approval_insert AFTER INSERT ON data_dialog
        BEGIN INSERT OR REPLACE INTO collector_approval VALUES(new.sid,lower(hex(randomblob(16)))); END;
        CREATE TRIGGER IF NOT EXISTS collector_approval_delete AFTER DELETE ON data_dialog
        BEGIN DELETE FROM collector_approval WHERE sid=old.sid; END;
        CREATE TRIGGER IF NOT EXISTS collector_approval_change
        AFTER UPDATE OF rights,expires,blocked,selection ON data_dialog
        WHEN old.rights IS NOT new.rights OR old.expires IS NOT new.expires
          OR old.blocked IS NOT new.blocked
          OR (old.selection IS NOT NULL AND new.selection IS NULL)
        BEGIN UPDATE collector_approval SET token=lower(hex(randomblob(16))) WHERE sid=new.sid; END;
        CREATE TRIGGER IF NOT EXISTS collector_approval_connection
        AFTER UPDATE OF connected,created ON data_state
        WHEN old.connected IS NOT new.connected OR old.created IS NOT new.created
        BEGIN UPDATE collector_approval SET token=lower(hex(randomblob(16))); END;
        INSERT OR IGNORE INTO collector_approval SELECT sid,lower(hex(randomblob(16))) FROM data_dialog;
    """)


def approval(db: sqlite3.Connection, sid: str) -> str | None:
    row = db.execute(
        "SELECT token FROM collector_approval WHERE sid=?", (sid,)
    ).fetchone()
    return row[0] if row else None
