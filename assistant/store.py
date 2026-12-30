"""Single-owner SQLite store. Only the current revision retains message content."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from uuid import uuid4

from . import lifecycle
from .search import expression, normalize

_FLAGS = ("collect", "index", "model", "mcp", "deliver")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS data_state(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), demo INTEGER, connected INTEGER DEFAULT 0,
 retention INTEGER, created TEXT NOT NULL);
-- An installation bound to an external archive needs a recent successful
-- reconciliation. A stopped reader cannot leave private evidence open forever.
CREATE TABLE IF NOT EXISTS study_binding(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), policy TEXT NOT NULL,
 snapshot TEXT NOT NULL, valid_until TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS study_disconnect AFTER UPDATE OF connected ON data_state
WHEN new.connected=0
BEGIN DELETE FROM study_binding; END;
CREATE TABLE IF NOT EXISTS data_dialog(
 sid TEXT PRIMARY KEY, dialog TEXT NOT NULL, rights TEXT NOT NULL, expires TEXT,
 blocked TEXT, selection TEXT, paused TEXT, restoring INTEGER DEFAULT 0, complete INTEGER DEFAULT 0,
 total INTEGER, last_sync TEXT, error TEXT);
-- Only the isolated account reader activates these tables. Never store
-- Telegram login tokens, access hashes, last-message previews or sessions here.
CREATE TABLE IF NOT EXISTS account_state(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), policy TEXT NOT NULL,
 status TEXT NOT NULL, updated TEXT, seen INTEGER NOT NULL, revision TEXT NOT NULL,
 heartbeat TEXT NOT NULL, linked INTEGER NOT NULL DEFAULT 0);
-- Only verified Telegram activity renews this lease. Reader heartbeats do not.
CREATE TABLE IF NOT EXISTS account_wait(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),retry_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS account_wait_end AFTER DELETE ON account_state
BEGIN DELETE FROM account_wait; END;
CREATE TABLE IF NOT EXISTS account_access(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),valid_until TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS account_access_end AFTER DELETE ON account_state
BEGIN DELETE FROM account_access; END;
CREATE TABLE IF NOT EXISTS account_peer(
 sid TEXT PRIMARY KEY, position INTEGER NOT NULL, managed INTEGER NOT NULL,
 extra TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account_cursor(
 sid TEXT PRIMARY KEY, generation TEXT NOT NULL, before_id INTEGER NOT NULL,
 next_run TEXT NOT NULL, sweep TEXT NOT NULL, watermark INTEGER NOT NULL DEFAULT 0);
-- The first head of a long scan is its safe checkpoint. Interleaved head
-- refreshes can expose newer messages before every intervening page is read.
CREATE TABLE IF NOT EXISTS account_pass(
 sid TEXT PRIMARY KEY, ceiling INTEGER NOT NULL, catch_up INTEGER NOT NULL DEFAULT 0);
CREATE TRIGGER IF NOT EXISTS account_pass_end AFTER DELETE ON account_cursor
BEGIN DELETE FROM account_pass WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS account_unselect AFTER UPDATE OF selection ON data_dialog
WHEN new.selection IS NULL
BEGIN DELETE FROM account_cursor WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS account_forget AFTER DELETE ON data_dialog
BEGIN
 DELETE FROM account_cursor WHERE sid=old.sid;
 DELETE FROM account_peer WHERE sid=old.sid;
END;
CREATE TRIGGER IF NOT EXISTS account_end AFTER DELETE ON study_binding
BEGIN
 DELETE FROM data_message WHERE sid IN (SELECT sid FROM account_peer WHERE managed);
 DELETE FROM data_revision WHERE sid IN (SELECT sid FROM account_peer WHERE managed);
 DELETE FROM data_dialog WHERE sid IN (SELECT sid FROM account_peer WHERE managed);
 DELETE FROM account_peer;
 DELETE FROM account_cursor;
 DELETE FROM account_state;
END;
-- An unpredictable identity distinguishes even delete/reselect with equal settings.
-- The empty key fences existing and not-yet-registered peers on reconnect/erase.
CREATE TABLE IF NOT EXISTS data_generation(sid TEXT PRIMARY KEY, token TEXT NOT NULL);
INSERT OR IGNORE INTO data_generation VALUES('',lower(hex(randomblob(16))));
INSERT OR IGNORE INTO data_generation SELECT sid,lower(hex(randomblob(16))) FROM data_dialog;
CREATE TRIGGER IF NOT EXISTS data_generation_insert AFTER INSERT ON data_dialog
BEGIN INSERT OR REPLACE INTO data_generation VALUES(new.sid,lower(hex(randomblob(16)))); END;
CREATE TRIGGER IF NOT EXISTS data_generation_delete AFTER DELETE ON data_dialog
BEGIN DELETE FROM data_generation WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS data_generation_change
AFTER UPDATE OF dialog,rights,blocked,selection,paused,expires ON data_dialog
WHEN old.dialog IS NOT new.dialog OR old.rights IS NOT new.rights
 OR old.selection IS NOT new.selection OR old.paused IS NOT new.paused
 OR old.blocked IS NOT new.blocked OR old.expires IS NOT new.expires
BEGIN UPDATE data_generation SET token=lower(hex(randomblob(16))) WHERE sid=new.sid; END;
CREATE TRIGGER IF NOT EXISTS data_generation_installation
AFTER UPDATE OF connected,created,retention ON data_state
WHEN old.connected IS NOT new.connected OR old.created IS NOT new.created
 OR old.retention IS NOT new.retention
BEGIN UPDATE data_generation SET token=lower(hex(randomblob(16))) WHERE sid=''; END;
CREATE TABLE IF NOT EXISTS data_folder(
 id TEXT PRIMARY KEY, title TEXT NOT NULL, version TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS data_member(
 folder_id TEXT NOT NULL, sid TEXT NOT NULL, PRIMARY KEY(folder_id,sid));
CREATE INDEX IF NOT EXISTS data_member_source ON data_member(sid);
CREATE TRIGGER IF NOT EXISTS data_folder_delete AFTER DELETE ON data_folder
BEGIN DELETE FROM data_member WHERE folder_id=old.id; END;
-- Follow the same source and installation fences as selection_version. A
-- normal sync updates progress only, so it leaves folder edits valid.
CREATE TRIGGER IF NOT EXISTS data_member_change AFTER UPDATE OF token ON data_generation
BEGIN
 UPDATE data_folder SET version=lower(hex(randomblob(16)))
 WHERE new.sid='' OR id IN (SELECT folder_id FROM data_member WHERE sid=new.sid);
END;
CREATE TRIGGER IF NOT EXISTS data_member_unselect AFTER UPDATE OF selection ON data_dialog
WHEN old.selection IS NOT NULL AND new.selection IS NULL
BEGIN DELETE FROM data_member WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS data_member_forget AFTER DELETE ON data_dialog
BEGIN DELETE FROM data_member WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS data_member_remove AFTER DELETE ON data_member
BEGIN UPDATE data_folder SET version=lower(hex(randomblob(16))) WHERE id=old.folder_id; END;
CREATE TABLE IF NOT EXISTS data_message(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL, mid TEXT NOT NULL,
 topic TEXT, sent TEXT NOT NULL, edited TEXT, author TEXT, uid TEXT, body TEXT,
 link TEXT, version TEXT UNIQUE NOT NULL, review TEXT, UNIQUE(sid,mid));
CREATE INDEX IF NOT EXISTS data_time ON data_message(sid,sent);
-- Shared by pending() and the worker's retry-aware selection. Once caught up,
-- historical reviews no longer participate in either pending scan.
CREATE INDEX IF NOT EXISTS data_pending ON data_message(sid,sent) WHERE review IS NULL;
CREATE INDEX IF NOT EXISTS data_retention ON data_message(sent);
-- One invalidation token per selected chat, independent of collection fences.
-- Ingest replaces edited rows by deletion and insertion. Appends and review
-- writes leave all existing evidence valid, including on an upgraded database.
CREATE TABLE IF NOT EXISTS data_evidence(
 sid TEXT PRIMARY KEY, token TEXT NOT NULL) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS data_evidence_remove AFTER DELETE ON data_message
BEGIN
 INSERT OR REPLACE INTO data_evidence SELECT sid,lower(hex(randomblob(16)))
 FROM data_dialog WHERE sid=old.sid AND selection IS NOT NULL;
END;
CREATE TRIGGER IF NOT EXISTS data_evidence_change
AFTER UPDATE OF version,topic,sent,edited,author,uid,body,link ON data_message
WHEN old.version IS NOT new.version OR old.topic IS NOT new.topic
 OR old.sent IS NOT new.sent OR old.edited IS NOT new.edited
 OR old.author IS NOT new.author OR old.uid IS NOT new.uid
 OR old.body IS NOT new.body OR old.link IS NOT new.link
BEGIN
 INSERT OR REPLACE INTO data_evidence SELECT sid,lower(hex(randomblob(16)))
 FROM data_dialog WHERE sid=old.sid AND selection IS NOT NULL;
END;
CREATE TRIGGER IF NOT EXISTS data_evidence_unselect AFTER UPDATE OF selection ON data_dialog
WHEN new.selection IS NULL
BEGIN DELETE FROM data_evidence WHERE sid=old.sid; END;
CREATE TRIGGER IF NOT EXISTS data_evidence_forget AFTER DELETE ON data_dialog
BEGIN DELETE FROM data_evidence WHERE sid=old.sid; END;
CREATE TABLE IF NOT EXISTS data_revision(sid TEXT,mid TEXT,edited TEXT,PRIMARY KEY(sid,mid));
CREATE VIRTUAL TABLE IF NOT EXISTS data_fts USING fts5(words);
CREATE TRIGGER IF NOT EXISTS data_unindex AFTER DELETE ON data_message
BEGIN DELETE FROM data_fts WHERE rowid=old.seq; END;
"""


def _now():
    return datetime.now(UTC)


def _iso(value):
    return (
        value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )


def _stamp(value):
    if (
        not isinstance(value, str)
        or (dt := datetime.fromisoformat(value)).tzinfo is None
    ):
        raise ValueError("Нужна дата с часовым поясом")
    return _iso(dt)


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Неверная дата")
    return value


class ApprovalPeriodError(PermissionError):
    """The requested date precedes the approved period."""


def _min_since(entry):
    day = json.loads(entry["rights"]).get("since")
    if day is None:
        return None
    try:
        return _day(day)
    except ValueError:
        return None


def _valid(value):
    return isinstance(value, str) and bool(value.strip())


def _limit(n):
    if type(n) != int or n < 1:
        raise ValueError("Неверный размер страницы")
    return min(n, 500)


def _cutoff(db):
    days = lifecycle.retention(db)
    return _iso(_now() - timedelta(days=days)) if days else ""


def _expire_messages(db, cutoff) -> bool:
    if (
        not cutoff
        or not db.execute(
            "SELECT 1 FROM data_message WHERE sent<? LIMIT 1", (cutoff,)
        ).fetchone()
    ):
        return False
    db.execute(
        """UPDATE data_dialog SET total=max(0,total-(
        SELECT count(*) FROM data_message WHERE sid=data_dialog.sid AND sent<?))
        WHERE total IS NOT NULL""",
        (cutoff,),
    )
    db.execute(
        """DELETE FROM data_revision WHERE (sid,mid) IN
        (SELECT sid,mid FROM data_message WHERE sent<?)""",
        (cutoff,),
    )
    db.execute("DELETE FROM data_message WHERE sent<?", (cutoff,))
    return True


def _selected(db, ids):
    if ids is None:
        return db.execute("SELECT * FROM data_dialog WHERE selection IS NOT NULL")
    if len(ids) == 1:
        return db.execute(
            "SELECT * FROM data_dialog WHERE sid=? AND selection IS NOT NULL",
            (next(iter(ids)),),
        )
    return db.execute(
        """SELECT * FROM data_dialog WHERE selection IS NOT NULL
           AND sid IN (SELECT value FROM json_each(?))""",
        (json.dumps(list(ids)),),
    )


def _get(db, sid):
    entry = db.execute("SELECT * FROM data_dialog WHERE sid=?", (sid,)).fetchone()
    if not entry:
        raise KeyError(sid)
    return entry


def _close(db, sid, reason):
    lifecycle.invalidate(db, sid)
    lifecycle.reset_scan(db, sid, forget=True)
    db.execute("DELETE FROM data_message WHERE sid=?", (sid,))
    db.execute("DELETE FROM data_revision WHERE sid=?", (sid,))
    db.execute(
        "UPDATE data_dialog SET blocked=?, restoring=0,complete=0,total=NULL,last_sync=NULL,error=NULL WHERE sid=?",
        (reason, sid),
    )


def _online(db):
    return bool(
        db.execute(
            """SELECT connected AND NOT EXISTS (
          SELECT 1 FROM study_binding WHERE valid_until <= ?
        ) FROM data_state""",
            (_iso(_now()),),
        ).fetchone()[0]
    )


def _topics(dialog):
    return {t["id"] for t in dialog["topics"]}


def _permit(entry, operation, topic=None):
    if not entry["selection"] or entry["blocked"] or entry["expires"] <= _iso(_now()):
        return False
    selection = json.loads(entry["selection"])
    topics = selection["topic_ids"]
    if topic is not None and topic not in (
        topics or _topics(json.loads(entry["dialog"]))
    ):
        return False
    rights = json.loads(entry["rights"])
    if selection["since"] < rights.get("since", ""):
        return False
    # A disconnected account (1) must revalidate even local reads. On owner
    # resume (2), only the existing local search remains open until reconciliation.
    if entry["restoring"] == 2 and operation == "read":
        return rights["index"]
    if entry["restoring"] and operation != "collect":
        return False
    if operation == "read":
        return rights["index"]
    if operation == "archive":
        return rights.get("archive") is True and not entry["paused"] and rights["index"]
    if operation not in _FLAGS or entry["paused"]:
        return False
    return rights[operation] and (operation == "collect" or rights["index"])


class Store:
    def __init__(self, path: str | Path, *, demo: bool = False):
        self.path = Path(path)
        self.demo = demo
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO data_state(singleton,demo,created) VALUES(1,?,?)",
                    (demo, _iso(_now())),
                )
                if db.execute("SELECT demo FROM data_state").fetchone()[0] != demo:
                    raise PermissionError("База принадлежит другому режиму")
                lifecycle.install_scope_triggers(db)

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            # Recheck persisted approval deadlines on every access, including restarts.
            expired = "SELECT sid FROM data_dialog WHERE (blocked IS NULL OR restoring=1) AND expires<=?"
            cutoff = _cutoff(db)
            aged = (
                cutoff
                and db.execute(
                    "SELECT 1 FROM data_message WHERE sent<? LIMIT 1", (cutoff,)
                ).fetchone()
            )
            stale_account = "SELECT 1 FROM account_access WHERE valid_until<=?"
            stamp = _iso(_now())
            if (
                write
                or aged
                or db.execute(expired, (stamp,)).fetchone()
                or db.execute(stale_account, (stamp,)).fetchone()
            ):
                db.execute("BEGIN IMMEDIATE")
                if db.execute(stale_account, (_iso(_now()),)).fetchone():
                    db.execute("DELETE FROM account_access")
                    db.execute("""UPDATE data_dialog SET restoring=1,complete=0,
                        blocked='Ждём подтверждения доступа к Telegram'
                        WHERE blocked IS NULL AND sid IN (SELECT sid FROM account_peer WHERE managed)""")
                    db.execute(
                        """UPDATE account_state SET revision=lower(hex(randomblob(16))),status='offline'"""
                    )
                if _expire_messages(db, _cutoff(db)):
                    lifecycle.prune_tracking(db)
                for row in db.execute(expired, (_iso(_now()),)).fetchall():
                    _close(db, row[0], "Срок разрешения истёк")
            else:
                db.execute("BEGIN")
            yield db

    def connected(self):
        with self._db() as db:
            return _online(db)

    def study_archive(self):
        if self.demo:
            return False
        with self._db() as db:
            return bool(db.execute("SELECT 1 FROM study_binding").fetchone())

    def set_connected(self, value: bool):
        if type(value) != bool:
            raise ValueError("Неверное состояние подключения")
        with self._db(True) as db:
            db.execute("UPDATE data_state SET connected=?", (value,))
            if not value:
                lifecycle.invalidate(db)
                lifecycle.reset_scan(db)
                db.execute(
                    "UPDATE data_dialog SET blocked='Требуется проверка доступа',restoring=1,complete=0 WHERE blocked IS NULL"
                )
                db.execute(
                    "UPDATE data_message SET version=lower(hex(randomblob(16))),review=NULL"
                )

    def register(self, dialog: dict, *, rights: dict, generation=None):
        sid = dialog["id"]
        if not _valid(sid):
            raise ValueError("Неверный источник")
        authors = rights.get("authors")
        try:
            expires = _stamp(rights.get("expires_at"))
            if "since" in rights:
                _day(rights["since"])
        except ValueError:
            expires = ""
        valid = (
            dialog.get("allowed") is True
            and expires > _iso(_now())
            and _valid(rights.get("basis"))
            and all(type(rights.get(k)) is bool for k in _FLAGS)
            and rights["collect"]
            and (
                self.demo
                or (isinstance(authors, list) and authors and all(map(_valid, authors)))
            )
        )
        reason = (
            None if valid else dialog.get("reason") or "Нет действующего разрешения"
        )
        encoded = json.dumps(rights, sort_keys=True)
        with self._db(True) as db:
            lifecycle.check_generation(db, sid, generation)
            old = db.execute("SELECT * FROM data_dialog WHERE sid=?", (sid,)).fetchone()
            if old and (reason or old["rights"] != encoded):
                _close(db, sid, reason)
            if old and old["selection"]:
                topics = json.loads(old["selection"])["topic_ids"]
                known = _topics(dialog)
                if set(topics) - known:
                    reason = "Выбранная тема недоступна"
                    _close(db, sid, reason)
                elif not topics and (
                    removed := _topics(json.loads(old["dialog"])) - known
                ):
                    lifecycle.invalidate(db, sid, topics=sorted(known))
                    db.execute(
                        "DELETE FROM data_message WHERE sid=? AND topic IN (SELECT value FROM json_each(?))",
                        (sid, json.dumps(sorted(removed))),
                    )
                    lifecycle.reset_scan(db, sid)
                    lifecycle.prune_tracking(db)
            db.execute(
                """INSERT INTO data_dialog(sid,dialog,rights,expires,blocked) VALUES(?,?,?,?,?)
                ON CONFLICT(sid) DO UPDATE SET dialog=excluded.dialog,rights=excluded.rights,
                expires=excluded.expires,blocked=excluded.blocked""",
                (sid, json.dumps(dialog), encoded, expires, reason),
            )

    def catalog(self):
        with self._db() as db:
            online = _online(db)
            install = db.execute(
                "SELECT token FROM data_generation WHERE sid=''"
            ).fetchone()[0]
            rows = db.execute("""SELECT d.*, g.token, p.extra FROM data_dialog d
                JOIN data_generation g ON g.sid=d.sid
                LEFT JOIN account_peer p ON p.sid=d.sid
                ORDER BY p.position IS NULL,p.position,d.rowid""")
            return [
                json.loads(e["dialog"])
                | (json.loads(e["extra"]) if e["extra"] else {})
                | {
                    "selected": e["selection"] is not None,
                    "selection_version": install + ":" + e["token"],
                    "min_since": _min_since(e),
                    "allowed": online and not e["blocked"],
                    "reason": e["blocked"] if online else "Нет подключения",
                }
                for e in rows
            ]

    def permitted_sources(self, source_ids=None, *, delivery=False, model=False):
        """Read only access predicates, without counting every chat's messages."""
        scope = None if source_ids is None else set(source_ids)
        with self._db() as db:
            if not _online(db):
                return []
            return [
                e["sid"]
                for e in _selected(db, scope)
                if _permit(e, "model" if model else "read")
                and (not delivery or _permit(e, "deliver"))
            ]

    def permitted_rows(self, rows, operation, *, delivery=False):
        with self._db() as db:
            if not _online(db):
                return []
            by_source = {}
            result = []
            for row in rows:
                sid = row["source_id"]
                if sid not in by_source:
                    try:
                        by_source[sid] = _get(db, sid)
                    except KeyError:
                        by_source[sid] = None
                entry = by_source[sid]
                topic = row["topic_id"]
                if (
                    entry
                    and _permit(entry, operation, topic)
                    and (not delivery or _permit(entry, "deliver", topic))
                ):
                    result.append(row)
            return result

    def allowed(self, source_id, operation, topic_id=None):
        with self._db() as db:
            try:
                return _online(db) and _permit(_get(db, source_id), operation, topic_id)
            except KeyError:
                return False

    def block(self, source_id, reason, *, generation=None):
        with self._db(True) as db:
            lifecycle.check_generation(db, source_id, generation)
            _get(db, source_id)
            _close(db, source_id, reason or "Доступ закрыт")

    def select(self, data, *, generation=None):
        with self._db(True) as db:
            self._select(db, data, generation=generation)
            return self._source(db, _get(db, data["dialog_id"]))

    def _select(self, db, data, *, generation, new_only=False, default_since=None):
        sid = data["dialog_id"]
        topics = data.get("topic_ids")
        lifecycle.check_generation(db, sid, generation)
        e = _get(db, sid)
        if not _online(db) or e["blocked"]:
            raise PermissionError("Нет доступа к источнику")
        if new_only and e["selection"] is not None:
            raise lifecycle.StaleCollection
        minimum = _min_since(e)
        if default_since is not None and "since" not in data:
            since = max(default_since, minimum or "")
        else:
            since = _day(data.get("since"))
        if minimum and since < minimum:
            raise ApprovalPeriodError(
                f"Доступна история с {minimum}. Выберите эту дату или более позднюю."
            )
        known = _topics(json.loads(e["dialog"]))
        if not isinstance(topics, list) or not all(
            _valid(t) and t in known for t in topics
        ):
            raise ValueError("Неверный список тем")
        selection = {
            "since": since,
            "topic_ids": sorted(set(topics)),
            "label": data.get("label", ""),
            "context": data.get("context", ""),
        }
        previous = json.loads(e["selection"]) if e["selection"] else None
        if previous != selection:
            if not previous or previous["since"] != since:
                lifecycle.invalidate(db, sid)
            elif previous["topic_ids"] != selection["topic_ids"]:
                # Even a widening must retain the previous bound. Grants cannot
                # express date constraints, so a period change revokes access.
                lifecycle.invalidate(
                    db, sid, topics=selection["topic_ids"] or previous["topic_ids"]
                )
            db.execute(
                """DELETE FROM data_message WHERE sid=? AND
                (sent<? OR (? AND (topic IS NULL OR topic NOT IN (SELECT value FROM json_each(?)))))""",
                (sid, since, bool(topics), json.dumps(topics)),
            )
            lifecycle.reset_scan(db, sid)
            if previous:
                lifecycle.prune_tracking(db)
            # Even a label or context change invalidates in-flight reviews:
            # both fields enter the model prompt, whose commit checks version.
            db.execute(
                "UPDATE data_message SET version=lower(hex(randomblob(16))),review=NULL WHERE sid=?",
                (sid,),
            )
            db.execute(
                """UPDATE data_dialog SET selection=?,complete=0,error=NULL,total=NULL,last_sync=NULL
                WHERE sid=?""",
                (json.dumps(selection), sid),
            )

    def action(self, source_id, action, *, generation=None):
        with self._db(True) as db:
            lifecycle.check_generation(db, source_id, generation)
            e = _get(db, source_id)
            if not e["selection"]:
                raise KeyError(source_id)
            if action == "delete":
                lifecycle.invalidate(db, source_id)
                lifecycle.reset_scan(db, source_id, forget=True)
                db.execute("DELETE FROM data_message WHERE sid=?", (source_id,))
                db.execute("DELETE FROM data_revision WHERE sid=?", (source_id,))
                db.execute(
                    "UPDATE data_dialog SET selection=NULL,paused=NULL,restoring=0,complete=0,total=NULL,last_sync=NULL,error=NULL WHERE sid=?",
                    (source_id,),
                )
            elif action == "pause":
                db.execute(
                    "UPDATE data_dialog SET paused=coalesce(paused,?) WHERE sid=?",
                    (_iso(_now()), source_id),
                )
            elif action == "resume":
                if e["paused"]:
                    lifecycle.reset_scan(db, source_id)
                if e["blocked"] or not _online(db):
                    raise PermissionError("Нет доступа к источнику")
                db.execute(
                    """UPDATE data_dialog SET paused=NULL,complete=0,error=NULL,last_sync=NULL,
                       restoring=CASE WHEN restoring=1 THEN 1 ELSE 2 END WHERE sid=? AND paused IS NOT NULL""",
                    (source_id,),
                )
            else:
                raise ValueError("Неизвестное действие")

    def erase(self):
        with self._db(True) as db:
            lifecycle.invalidate(db)
            lifecycle.reset_scan(db, forget=True)
            db.execute("DELETE FROM data_message")
            db.execute("DELETE FROM data_revision")
            db.execute("DELETE FROM data_folder")
            db.execute("DELETE FROM data_dialog")
            db.execute(
                "UPDATE data_state SET connected=0,retention=NULL,created=?",
                (_iso(_now()),),
            )

    def prune(self, retention_days: int):
        with self._db(True) as db:
            self._prune(db, retention_days)

    def _prune(self, db: sqlite3.Connection, retention_days: int):
        if type(retention_days) != int or not 1 <= retention_days <= 36500:
            raise ValueError("Неверный срок хранения")
        previous = lifecycle.retention(db)
        if previous is not None and retention_days > previous:
            lifecycle.reset_scan(db)
            db.execute("""UPDATE data_dialog SET last_sync=NULL,complete=0,total=NULL
                WHERE selection IS NOT NULL""")
        db.execute("UPDATE data_state SET retention=?", (retention_days,))
        _expire_messages(db, _cutoff(db))
        lifecycle.prune_tracking(db)

    def progress(
        self,
        source_id,
        *,
        complete,
        total=None,
        error=None,
        generation=None,
        checkpoint=None,
    ):
        with self._db(True) as db:
            lifecycle.check_generation(db, source_id, generation)
            if not _online(db) or not _permit(_get(db, source_id), "collect"):
                if checkpoint is not None:
                    raise lifecycle.StaleCollection
                return
            if checkpoint is not None:
                checkpoint(db)
            if complete and total is not None:
                loaded = db.execute(
                    "SELECT count(*) FROM data_message WHERE sid=?", (source_id,)
                ).fetchone()[0]
                complete = loaded >= total
            db.execute(
                """UPDATE data_dialog SET complete=?,total=?,error=?,
                restoring=CASE WHEN ? THEN 0 ELSE restoring END,last_sync=coalesce(?,last_sync) WHERE sid=?""",
                (
                    complete,
                    total,
                    error,
                    bool(complete and not error),
                    _iso(_now()) if complete and not error else None,
                    source_id,
                ),
            )

    def _source(self, db, e):
        cutoff = _cutoff(db)
        loaded, reviewed, evidence_version = db.execute(
            """SELECT count(*),count(review),
               coalesce((SELECT token FROM data_evidence WHERE sid=?1),'')
               FROM data_message WHERE sid=?1 AND sent>=?2""",
            (e["sid"], cutoff),
        ).fetchone()
        rights = json.loads(e["rights"])
        indexed = loaded if rights.get("index") is True else 0
        model, provider = lifecycle.model_stages(db, self.demo)
        eligible = model and _online(db) and _permit(e, "model")
        review_total = loaded if eligible else None
        semantic_total = loaded if eligible and provider else None
        semantic_indexed = (
            lifecycle.vector_count(db, e["sid"], cutoff, provider)
            if semantic_total
            else 0
        )
        if (
            e["blocked"]
            or e["expires"] <= _iso(_now())
            or not rights.get("index")
            or not _online(db)
            or json.loads(e["selection"])["since"] < rights.get("since", "")
        ):
            status = "blocked"
        elif e["paused"]:
            status = "paused"
        elif e["error"]:
            status = "error"
        elif not e["complete"]:
            status = "loading"
        elif not e["last_sync"] or e["last_sync"] <= _iso(
            _now() - timedelta(minutes=30)
        ):
            status = "stale"
        elif semantic_total is not None and semantic_indexed < semantic_total:
            status = "indexing"
        elif review_total is not None and reviewed < review_total:
            status = "reviewing"
        else:
            status = "ready"
        generation = lifecycle.generation(db, e["sid"])
        return dict(
            id=e["sid"],
            generation=generation,
            selection_version=generation,
            evidence_version=evidence_version,
            min_since=_min_since(e),
            title=json.loads(e["dialog"])["title"],
            **json.loads(e["selection"]),
            status=status,
            loaded=loaded,
            indexed=indexed,
            reviewed=reviewed,
            review_total=review_total,
            semantic_indexed=semantic_indexed,
            semantic_total=semantic_total,
            retention_since=cutoff or None,
            total=e["total"],
            last_sync=e["last_sync"],
            paused_at=e["paused"],
            error=e["blocked"] or e["error"],
        )

    def sources(self):
        with self._db() as db:
            return self._sources(db)

    def _sources(self, db):
        return [
            self._source(db, e)
            for e in db.execute("SELECT * FROM data_dialog WHERE selection IS NOT NULL")
        ]

    def ingest(self, source_id, rows, *, generation=None):
        sid = source_id
        with self._db(True) as db:
            lifecycle.check_generation(db, sid, generation)
            entry = _get(db, sid)
            if not _online(db) or not _permit(entry, "collect"):
                if generation is not None:
                    raise lifecycle.StaleCollection
                raise PermissionError("Загрузка остановлена")
            selection = json.loads(entry["selection"])
            topics = selection["topic_ids"]
            known = _topics(json.loads(entry["dialog"]))
            floor = max(
                selection["since"],
                _cutoff(db),
                json.loads(entry["rights"]).get("since", ""),
            )
            rights = json.loads(entry["rights"])
            authors = set(rights.get("authors", []))
            changed = 0
            for row in rows:
                mid = row["id"]
                if not _valid(mid):
                    raise ValueError("Неверный номер сообщения")
                key = (sid, mid)
                if row.get("deleted"):
                    changed += db.execute(
                        """INSERT INTO data_revision VALUES(?,?,NULL)
                        ON CONFLICT(sid,mid) DO UPDATE SET edited=NULL WHERE edited IS NOT NULL""",
                        key,
                    ).rowcount
                    db.execute("DELETE FROM data_message WHERE sid=? AND mid=?", key)
                    continue
                # NULL marks a permanent deletion. For edits keep only the timestamp
                # so reselecting a topic cannot resurrect an older history page.
                marker = db.execute(
                    "SELECT edited FROM data_revision WHERE sid=? AND mid=?", key
                ).fetchone()
                if marker and marker["edited"] is None:
                    continue
                topic = row.get("topic_id")
                sent = _stamp(row["sent_at"])
                edited = _stamp(row["edited_at"]) if row.get("edited_at") else None
                old = db.execute(
                    "SELECT * FROM data_message WHERE sid=? AND mid=?", key
                ).fetchone()
                if marker and (not edited or edited < marker["edited"]):
                    continue
                excluded = (
                    sent < floor
                    or (topics and topic not in topics)
                    or (topic is not None and topic not in known)
                )
                if edited and (old or marker or not excluded):
                    db.execute(
                        "INSERT OR REPLACE INTO data_revision VALUES(?,?,?)",
                        (*key, edited),
                    )
                if excluded:
                    changed += db.execute(
                        "DELETE FROM data_message WHERE sid=? AND mid=?", key
                    ).rowcount
                    continue
                if not self.demo and row.get("author_id") not in authors:
                    _close(db, sid, "Автор не входит в согласованный состав")
                    return 0
                fields = {
                    "topic": topic,
                    "sent": sent,
                    "edited": edited,
                    "author": row["author"],
                    "uid": row.get("author_id"),
                    "body": row["text"],
                    "link": row.get("link"),
                }
                if old and all(old[k] == v for k, v in fields.items()):
                    continue
                if old:
                    db.execute("DELETE FROM data_message WHERE seq=?", (old["seq"],))
                seq = db.execute(
                    """INSERT INTO data_message(sid,mid,topic,sent,edited,author,uid,body,link,version)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (*key, *fields.values(), uuid4().hex),
                ).lastrowid
                if rights["index"]:
                    db.execute(
                        "INSERT INTO data_fts(rowid,words) VALUES(?,?)",
                        (seq, normalize(fields["body"], self.demo)),
                    )
                changed += 1
            if generation is not None:
                lifecycle.track(db, sid, rows)
            return changed

    def _read(
        self,
        db,
        *,
        source_ids=None,
        operation="read",
        limit=30,
        where="1",
        params=(),
        match="",
        order="m.sent DESC,m.seq DESC",
        reviews=False,
        balanced=False,
    ):
        """One snapshot for the permission check, scope constraints and the bounded result."""
        if not _online(db) or operation == "collect":
            return []
        if source_ids is not None and (
            not isinstance(source_ids, list) or not all(map(_valid, source_ids))
        ):
            raise ValueError("Неверная область поиска")
        scope_ids = set(source_ids) if source_ids is not None else None
        scopes = {}
        for e in _selected(db, scope_ids):
            if reviews and not _permit(e, "model"):
                continue
            if _permit(e, operation):
                scopes[e["sid"]] = (
                    json.loads(e["selection"])["label"]
                    or json.loads(e["dialog"])["title"]
                )
        if not scopes:
            return []
        join = "JOIN data_fts ON data_fts.rowid=m.seq" if match else ""
        clause = "AND data_fts MATCH ?" if match else ""
        # Only internal SQL fragments enter the query. User-supplied values are bound.
        cutoff = _cutoff(db)
        limit = _limit(limit)
        single = len(scopes) == 1
        selection = (
            "m.sid=?"
            if balanced or single
            else "m.sid IN (SELECT value FROM json_each(?))"
        )
        index = ""
        if (
            match
            and not balanced
            and order == "m.sent DESC,m.seq DESC"
            and db.execute(
                "SELECT rowid FROM data_fts WHERE data_fts MATCH ? LIMIT 1 OFFSET 511",
                (match,),
            ).fetchone()
        ):
            # A common term can match the entire archive. Materialize only its
            # integer IDs and visit rows in date order until enough *permitted*
            # results remain. Rare terms still use direct FTS rowid seeks.
            join = ""
            clause = "AND m.seq IN (SELECT rowid FROM data_fts WHERE data_fts MATCH ?)"
            index = "INDEXED BY data_time" if single else "INDEXED BY data_retention"
        query = f"""SELECT m.* FROM data_message m {index} JOIN data_dialog d ON d.sid=m.sid {join}
            WHERE {selection} AND m.sent>=?
            AND m.sent>=json_extract(d.selection,'$.since')
            AND (json_array_length(d.selection,'$.topic_ids')=0
            OR m.topic IN (SELECT value FROM json_each(d.selection,'$.topic_ids')))
            AND ({where}) {clause} ORDER BY {order} LIMIT ?"""

        def fetch(selected, count):
            return db.execute(
                query, (selected, cutoff, *params, *([match] if match else []), count)
            )

        if balanced:
            # One indexed seek per chat. A window function would sort every
            # message body in the archive before applying the outer LIMIT.
            # Advance active cursors round-robin so unused places from an
            # empty chat go to busier chats without another archive scan.
            batches = [fetch(sid, limit) for sid in scopes]
            rows = []
            for group in zip_longest(*batches):
                rows.extend(
                    sorted(
                        (r for r in group if r is not None),
                        key=lambda r: (r["sent"], r["seq"]),
                        reverse=True,
                    )
                )
                if len(rows) >= limit:
                    rows = rows[:limit]
                    break
        else:
            rows = fetch(
                next(iter(scopes)) if single else json.dumps(list(scopes)), limit
            )
        result = []
        for r in rows:
            msg = {
                "source_id": r["sid"],
                "id": r["mid"],
                "topic_id": r["topic"],
                "source_title": scopes[r["sid"]],
                "author": r["author"],
                "text": r["body"],
                "sent_at": r["sent"],
                "link": r["link"],
                "version": r["version"],
                "seq": r["seq"],
            }
            if reviews:
                msg["items"] = json.loads(r["review"])
            result.append(msg)
        return result

    def search(
        self, q, *, source_ids=None, topic_id=None, since=None, until=None, limit=30
    ):
        match = expression(q, self.demo)
        if q.strip() and not match:
            return []
        where = ["1"]
        params = []
        if topic_id is not None:
            where.append("m.topic=?")
            params.append(topic_id)
        if since:
            where.append("m.sent>=?")
            params.append(_day(since))
        if until:
            where.append("substr(m.sent,1,10)<=?")
            params.append(_day(until))
        with self._db() as db:
            return self._read(
                db,
                source_ids=source_ids,
                match=match,
                limit=limit,
                where=" AND ".join(where),
                params=params,
            )

    def page(
        self,
        *,
        source_ids=None,
        before=None,
        limit=100,
        operation="read",
        reviewed=False,
    ):
        """Newest first. Pass the last seq as exclusive before to keep paging despite arrivals."""
        with self._db() as db:
            return self._read(
                db,
                source_ids=source_ids,
                operation=operation,
                limit=limit,
                where="m.seq<?" + (" AND m.review IS NOT NULL" if reviewed else ""),
                params=(before if before is not None else 2**63 - 1,),
                order="m.seq DESC",
                reviews=reviewed,
            )

    def _one(self, db, sid, mid, operation="read"):
        rows = self._read(
            db,
            source_ids=[sid],
            operation=operation,
            where="m.mid=?",
            params=(mid,),
            limit=1,
        )
        if not rows:
            raise KeyError(mid)
        return rows[0]

    def message(self, source_id, message_id):
        with self._db() as db:
            return self._one(db, source_id, message_id)

    def context(self, source_id, message_id, limit=8):
        with self._db() as db:
            msg = self._one(db, source_id, message_id)
            return sorted(
                self._read(
                    db,
                    source_ids=[source_id],
                    where="m.topic IS ? AND m.mid<>?",
                    params=(msg["topic_id"], message_id, msg["sent_at"]),
                    limit=limit,
                    order="abs(julianday(m.sent)-julianday(?)),m.seq",
                ),
                key=lambda m: (m["sent_at"], m["seq"]),
            )

    def evidence_valid(self, messages, operation="read"):
        with self._db() as db:
            for msg in messages:
                try:
                    current = self._one(db, msg["source_id"], msg["id"], operation)
                except (KeyError, TypeError):
                    return False
                if any(msg.get(k) != v for k, v in current.items() if k != "seq"):
                    return False
            return bool(messages)

    def pending(self, limit=40):
        with self._db() as db:
            return self._read(
                db,
                operation="model",
                where="m.review IS NULL",
                order="m.seq",
                limit=limit,
            )

    def mark_reviewed(self, source_id, message_id, version, items):
        with self._db(True) as db:
            try:
                current = self._one(db, source_id, message_id, "model")
            except KeyError:
                return False
            if current["version"] != version:
                return False
            return bool(
                db.execute(
                    "UPDATE data_message SET review=? WHERE version=? AND review IS NULL",
                    (json.dumps(items, ensure_ascii=False), version),
                ).rowcount
            )
