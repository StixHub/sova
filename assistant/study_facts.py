"""Store native findings and invalidate derived data on edits, removals and scope changes."""

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import lifecycle
from .store import _day, _iso, _stamp


def install(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS study_fact(
            id TEXT PRIMARY KEY, origin TEXT NOT NULL, updated TEXT NOT NULL,
            info TEXT NOT NULL, refs TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS study_dependency(
            version TEXT NOT NULL, fid TEXT NOT NULL, PRIMARY KEY(version,fid)) WITHOUT ROWID""",
        "CREATE INDEX IF NOT EXISTS study_fact_refs ON study_dependency(fid)",
        """CREATE TABLE IF NOT EXISTS study_note(
            id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS study_omit(rule TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS study_memo(
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL)""",
        """CREATE TRIGGER IF NOT EXISTS study_memo_reset AFTER DELETE ON study_binding
            BEGIN DELETE FROM study_omit; DELETE FROM study_memo; END""",
        """CREATE TRIGGER IF NOT EXISTS study_fact_delete AFTER DELETE ON study_fact
            BEGIN DELETE FROM study_dependency WHERE fid=old.id; END""",
        """CREATE TRIGGER IF NOT EXISTS study_private_reset AFTER DELETE ON study_binding
            BEGIN DELETE FROM study_fact; DELETE FROM study_note; END""",
        """CREATE TRIGGER IF NOT EXISTS study_note_retention AFTER UPDATE OF retention ON data_state
            WHEN old.retention IS NOT new.retention BEGIN DELETE FROM study_note; END""",
    ):
        db.execute(sql)
    lifecycle.install_scope_triggers(db)
    for name, event in (("deleted", "DELETE"), ("edited", "UPDATE OF version")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS study_{name} AFTER {event} ON data_message
            BEGIN DELETE FROM study_fact WHERE id IN
            (SELECT fid FROM study_dependency WHERE version=old.version); END""")


def _when(value):
    # The study archive uses local academic time when the stamp lacks a zone.
    # Keep date-only facts date-only. There is no implicit submission hour.
    if len(value) == 10:
        return _day(value)
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo("Europe/Moscow"))
    return _iso(parsed)


def _insert(db, origin, updated, item, refs, inputs):
    # Interpretation and source content must never become commands, automatic
    # links or additional numbered citations.
    if not refs or not all(refs) or not item.get("title"):
        return
    info = {
        k: item.get(k) for k in ("kind", "urgency", "deadline_at", "event_at", "status")
    }
    for k in ("title", "summary"):
        value = " ".join((item.get(k) or "").split())
        value = re.sub(
            r"(?:https?://|t\.me/|@)[^ ]+", "(см. источник)", value, flags=re.IGNORECASE
        )
        info[k] = re.sub(r"\[(\d+)\]", r"(\1)", value)[:1200]
    for k in ("event_at", "deadline_at"):
        if info[k]:
            info[k] = _when(info[k])
    key = json.dumps([origin, info, refs], sort_keys=True, ensure_ascii=False)
    fid = hashlib.sha256(key.encode()).hexdigest()
    db.execute(
        "INSERT OR IGNORE INTO study_fact VALUES(?,?,?,?,?)",
        (
            fid,
            origin,
            _stamp(updated),
            json.dumps(info, ensure_ascii=False),
            json.dumps(refs),
        ),
    )
    db.executemany(
        "INSERT OR IGNORE INTO study_dependency(fid,version) VALUES(?,?)",
        ((fid, r[2]) for r in inputs),
    )
