"""Owner-local Mini App history. Never hold a SQLite transaction over model I/O."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import UUID, uuid4

from . import answers, lifecycle
from ._db import database
from .settings import check_selection_versions
from .store import _online, _permit

MAX_THREADS = 30
MAX_TURNS = 50
LIFETIME = timedelta(days=30)
_LOCKS = [Lock() for _ in range(64)]
UNSPECIFIED_PARENT = object()


class Conflict(Exception):
    """The client must refresh before submitting another question."""


@dataclass
class Context:
    previous: list
    model: bool = False
    cited: set | None = None
    previous_question: str = ""


# Store and collector connections do not necessarily enable foreign keys.
# Delete dependent rows in triggers, including on other processes' writes.
_SCHEMA = (
    """CREATE TABLE conversation (
        id TEXT PRIMARY KEY, title TEXT, scope TEXT, created TEXT, updated TEXT,
        last_turn TEXT, turns INTEGER)""",
    """CREATE TABLE conversation_turn (
        id TEXT PRIMARY KEY, cid TEXT, request TEXT UNIQUE, question TEXT,
        answer TEXT, created TEXT, initial INTEGER)""",
    "CREATE INDEX conversation_by_id ON conversation_turn(cid)",
    """CREATE TABLE conversation_ref (
        cid TEXT, turn TEXT, sid TEXT, version TEXT, model INTEGER, cited INTEGER)""",
    "CREATE INDEX conversation_version ON conversation_ref(version)",
    "CREATE INDEX conversation_dialog ON conversation_ref(cid)",
    "CREATE INDEX conversation_source ON conversation_ref(sid)",
    "CREATE TABLE conversation_request (request TEXT UNIQUE, retired INTEGER)",
    """CREATE TRIGGER conversation_bound AFTER INSERT ON conversation_request BEGIN
        DELETE FROM conversation_request WHERE rowid <=
            (SELECT rowid FROM conversation_request ORDER BY rowid DESC LIMIT 1 OFFSET 4096);
    END""",
    """CREATE TRIGGER conversation_cleanup AFTER DELETE ON conversation BEGIN
        INSERT INTO conversation_request SELECT request,1 FROM conversation_turn WHERE cid=old.id;
        DELETE FROM conversation_turn WHERE cid=old.id;
        DELETE FROM conversation_ref WHERE cid=old.id;
    END""",
    *(
        f"""CREATE TRIGGER conversation_{name} AFTER {event} ON data_message BEGIN
        DELETE FROM conversation WHERE id IN
            (SELECT cid FROM conversation_ref WHERE version=old.version);
    END"""
        for name, event in (("edit", "UPDATE OF version"), ("remove", "DELETE"))
    ),
    """CREATE TRIGGER conversation_reset AFTER UPDATE OF connected,created ON data_state
        WHEN old.connected IS NOT new.connected OR old.created IS NOT new.created BEGIN
        UPDATE conversation_request SET retired=1;
        DELETE FROM conversation;
    END""",
    """CREATE TRIGGER conversation_forget AFTER DELETE ON data_dialog BEGIN
        DELETE FROM conversation WHERE id IN
            (SELECT cid FROM conversation_ref WHERE sid=old.sid)
            OR old.sid IN (SELECT value FROM json_each(scope));
    END""",
)


def _installed(db):
    return db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='conversation'"
    ).fetchone()


def install_lifecycle(db):
    lifecycle.install_scope_triggers(db)
    # Upgrade existing v0.2 databases before the startup prune can extend retention.
    db.execute("DROP TRIGGER IF EXISTS conversation_shorten")
    db.execute("""CREATE TRIGGER IF NOT EXISTS conversation_retention
        AFTER UPDATE OF retention ON data_state BEGIN
        DELETE FROM conversation WHERE julianday(created)<=julianday('now')-
            min(coalesce(old.retention,30),coalesce(new.retention,30),30);
    END""")
    # A conversation can be created and removed between two state polls.
    # Remember that deletion even if the visible list is identical again.
    db.execute("""CREATE TABLE IF NOT EXISTS conversation_revision(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO conversation_revision VALUES(1,'')")
    db.execute("""CREATE TRIGGER IF NOT EXISTS conversation_deleted AFTER DELETE ON conversation BEGIN
        UPDATE conversation_revision SET token=lower(hex(randomblob(16)));
    END""")


def clear_installed(db):
    if _installed(db):
        db.execute("UPDATE conversation_request SET retired=1")
        db.execute("DELETE FROM conversation")


def _now():
    return datetime.now(UTC)


def _cutoff(db):
    lifetime = min(LIFETIME, timedelta(days=lifecycle.retention(db) or LIFETIME.days))
    return (_now() - lifetime).isoformat()


@contextmanager
def _transaction(repo):
    failure = None
    with repo.store._db(write=True) as db:
        if not _installed(db):
            for statement in _SCHEMA:
                db.execute(statement)
            install_lifecycle(db)
        db.execute("DELETE FROM conversation WHERE created<=?", (_cutoff(db),))
        # A stale GET or retry should still commit Store expiry and purges.
        db.execute("SAVEPOINT request")
        try:
            yield db
        except (Conflict, PermissionError, KeyError, lifecycle.StaleCollection) as exc:
            db.execute("ROLLBACK TO request")
            failure = exc
        db.execute("RELEASE request")
    if failure:
        raise failure


def _visible(db, row, permissions=None):
    if not _online(db):
        return False
    # Polling can visit 30 overlapping scopes of 500 chats each. Check each
    # permission once per SQLite snapshot, without reading message bodies.
    if permissions is None:
        permissions = {}
    required = dict.fromkeys(json.loads(row["scope"]), 0)
    required.update(
        db.execute(
            "SELECT sid,max(model) FROM conversation_ref WHERE cid=? GROUP BY sid",
            (row["id"],),
        )
    )
    for sid, needs_model in required.items():
        key = (sid, needs_model)
        if key not in permissions:
            source = db.execute(
                "SELECT selection,blocked,expires,rights,restoring,paused FROM data_dialog WHERE sid=?",
                (sid,),
            ).fetchone()
            permissions[key] = (
                source is not None
                and _permit(source, "read")
                and (not needs_model or _permit(source, "model"))
            )
        if not permissions[key]:
            return False
    return True


def _summary(row):
    return {
        "id": row["id"],
        "title": row["title"],
        "source_ids": json.loads(row["scope"]),
        "updated_at": row["updated"],
        "turn_count": row["turns"],
    }


def listing(repo):
    with _transaction(repo) as db:
        permissions = {}
        return [
            _summary(r)
            for r in db.execute(
                "SELECT * FROM conversation ORDER BY updated DESC,rowid DESC"
            )
            if _visible(db, r, permissions)
        ]


def version(repo):
    """Fingerprint visible heads without loading turns or taking a writer lock."""
    digest = hashlib.sha256()
    with database(repo.store.path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if _installed(db):
            token = db.execute("SELECT token FROM conversation_revision").fetchone()[0]
            digest.update(token.encode())
            permissions = {}
            for row in db.execute(
                "SELECT id,last_turn,scope FROM conversation WHERE created>? ORDER BY id",
                (_cutoff(db),),
            ):
                if _visible(db, row, permissions):
                    digest.update(json.dumps([row["id"], row["last_turn"]]).encode())
    return digest.hexdigest()


def _get(db, cid):
    row = db.execute("SELECT * FROM conversation WHERE id=?", (cid,)).fetchone()
    if not row or not _visible(db, row):
        raise KeyError(cid)
    return row


def _turns(repo, db, cid):
    # Rehydrate sources only from the live store. All archived context must
    # still be readable, including uncited rows shown to the model.
    refs = db.execute(
        "SELECT * FROM conversation_ref WHERE cid=? AND turn IS NOT NULL ORDER BY rowid",
        (cid,),
    ).fetchall()
    live = {}
    for model in (0, 1):
        versions = list({r["version"] for r in refs if r["model"] == model})
        for i in range(0, len(versions), 500):
            rows = repo.store._read(
                db,
                operation="model" if model else "read",
                where="m.version IN (SELECT value FROM json_each(?))",
                params=(json.dumps(versions[i : i + 500]),),
                limit=500,
            )
            live.update({(model, m["version"]): m for m in rows})
    turns = {}
    for t in db.execute(
        "SELECT * FROM conversation_turn WHERE cid=? ORDER BY rowid", (cid,)
    ):
        turns[t["id"]] = {
            "id": t["id"],
            "question": t["question"],
            "created_at": t["created"],
            "answer": json.loads(t["answer"]) | {"sources": []},
        }
    previous = []
    last = next(reversed(turns))
    for ref in refs:
        m = live[ref["model"], ref["version"]]
        turns[ref["turn"]]["answer"]["sources"].append(m)
        if ref["turn"] == last and ref["cited"]:
            previous.append(m)
    return turns, previous


def detail(repo, cid):
    with _transaction(repo) as db:
        summary = _summary(_get(db, cid))
        turns, _ = _turns(repo, db, cid)
        return summary | {"turns": list(turns.values())}


def delete(repo, cid=None):
    with _transaction(repo) as db:
        if cid is None:
            clear_installed(db)
        else:
            db.execute("DELETE FROM conversation WHERE id=?", (cid,))


def _snapshot(db, scope):
    if not _online(db):
        raise PermissionError
    permitted = {
        e["sid"]
        for e in db.execute("SELECT * FROM data_dialog WHERE selection IS NOT NULL")
        if _permit(e, "read")
    }
    if not set(scope) <= permitted:
        raise PermissionError
    selected = set(scope) if scope else permitted
    return {
        sid: token
        for sid, token in db.execute("SELECT sid,token FROM data_generation")
        if not sid or sid in selected
    }


def _retry(repo, db, request, question, cid, scope):
    if db.execute(
        "SELECT 1 FROM conversation_request WHERE request=? AND retired", (request,)
    ).fetchone():
        raise Conflict
    turn = db.execute(
        "SELECT * FROM conversation_turn WHERE request=?", (request,)
    ).fetchone()
    if not turn:
        return None
    target = turn["cid"]
    if (
        question != turn["question"]
        or cid != (None if turn["initial"] else target)
        or set(scope) != set(json.loads(_get(db, target)["scope"]))
    ):
        raise Conflict
    turns, _ = _turns(repo, db, target)
    return turns[turn["id"]]["answer"] | {
        "conversation_id": target,
        "turn_id": turn["id"],
        "created_at": turn["created"],
    }


def submit(
    repo,
    question,
    scope,
    cid,
    request_id,
    *,
    selection_versions=None,
    parent_turn_id=UNSPECIFIED_PARENT,
    on_progress=None,
):
    # Coalesce simultaneous retries within this server. SQLite also checks
    # uniqueness and the thread head when another process generates a reply.
    request = str(UUID(request_id))
    with _LOCKS[hash(request) % len(_LOCKS)]:
        return _submit(
            repo,
            question,
            scope,
            cid,
            request,
            selection_versions,
            parent_turn_id,
            on_progress,
        )


def _submit(
    repo,
    question,
    scope,
    cid,
    request,
    selection_versions=None,
    parent_turn_id=UNSPECIFIED_PARENT,
    on_progress=None,
):
    with _transaction(repo) as db:
        check_selection_versions(db, scope, selection_versions)
        if retry := _retry(repo, db, request, question, cid, scope):
            return retry
        previous = []
        previous_question = ""
        if cid is not None:
            current = _get(db, cid)
            if (
                (
                    parent_turn_id is not UNSPECIFIED_PARENT
                    and parent_turn_id != current["last_turn"]
                )
                or set(scope) != set(json.loads(current["scope"]))
                or current["turns"] >= MAX_TURNS
            ):
                raise Conflict
            turns, previous = _turns(repo, db, cid)
            latest = turns[current["last_turn"]]
            if latest["answer"].get("engine"):
                previous_question = latest["question"]
        elif parent_turn_id is not UNSPECIFIED_PARENT and parent_turn_id is not None:
            raise Conflict
        snapshot = _snapshot(db, scope)
        db.execute("INSERT OR IGNORE INTO conversation_request VALUES(?,0)", (request,))

    context = Context(previous, previous_question=previous_question)
    options = (
        {} if selection_versions is None else {"selection_versions": selection_versions}
    )
    if on_progress:

        def publish(draft):
            # A reset, deletion, newer turn or changed all-chats membership
            # invalidates a preview just as it would the final write.
            with repo.store._db() as db:
                if not db.execute(
                    "SELECT 1 FROM conversation_request WHERE request=? AND NOT retired",
                    (request,),
                ).fetchone():
                    raise Conflict
                if snapshot != _snapshot(db, scope) or (
                    cid and _get(db, cid)["last_turn"] != current["last_turn"]
                ):
                    raise Conflict
            on_progress(draft)

        options["on_progress"] = publish
    answer = answers.ask(repo, question, scope or None, thread=context, **options)
    target = cid or uuid4().hex
    turn = uuid4().hex
    with _transaction(repo) as db:
        check_selection_versions(db, scope, selection_versions)
        if retry := _retry(repo, db, request, question, cid, scope):
            return retry
        if not db.execute(
            "DELETE FROM conversation_request WHERE request=?", (request,)
        ).rowcount:
            raise Conflict
        try:
            if snapshot != _snapshot(db, scope):
                raise Conflict
            if cid and _get(db, cid)["last_turn"] != current["last_turn"]:
                raise Conflict
            for m in answer["sources"]:
                if scope and m["source_id"] not in scope:
                    raise Conflict
                for op in ("read", "model") if context.model else ("read",):
                    if repo.store._one(db, m["source_id"], m["id"], op) != m:
                        raise Conflict
        except (KeyError, PermissionError) as exc:
            raise Conflict from exc
        now = _now().isoformat()
        if cid is None:
            db.execute(
                "INSERT INTO conversation VALUES(?,?,?,?,?,?,1)",
                (
                    target,
                    " ".join(question.split())[:80],
                    json.dumps(scope),
                    now,
                    now,
                    turn,
                ),
            )
        else:
            db.execute(
                "UPDATE conversation SET updated=?,last_turn=?,turns=turns+1 WHERE id=?",
                (now, turn, cid),
            )
        payload = {k: v for k, v in answer.items() if k != "sources"}
        db.execute(
            "INSERT INTO conversation_turn VALUES(?,?,?,?,?,?,?)",
            (
                turn,
                target,
                request,
                question,
                json.dumps(payload, ensure_ascii=False),
                now,
                cid is None,
            ),
        )
        db.executemany(
            "INSERT INTO conversation_ref VALUES(?,?,?,?,?,?)",
            (
                (
                    target,
                    turn,
                    m["source_id"],
                    m["version"],
                    context.model,
                    (context.model or answer["mode"] == "archive")
                    and (context.cited is None or n in context.cited),
                )
                for n, m in enumerate(answer["sources"], 1)
            ),
        )
        # A published analysis can depend on additional messages. Remember
        # only their versions once per thread. The same erasure triggers cover
        # them, but they never become citations or follow-up suggestions.
        inputs = getattr(answer["sources"], "analysis_inputs", None)
        if inputs:
            versions = json.dumps(list(inputs))
            if db.execute(
                "SELECT count(*) FROM data_message WHERE version IN (SELECT value FROM json_each(?))",
                (versions,),
            ).fetchone()[0] != len(inputs):
                raise Conflict
            db.execute(
                """INSERT INTO conversation_ref
                SELECT ?, NULL, sid, version, 0, 0 FROM data_message
                WHERE version IN (SELECT value FROM json_each(?))
                AND version NOT IN (SELECT version FROM conversation_ref WHERE cid=?)""",
                (target, versions, target),
            )
        db.execute(
            "DELETE FROM conversation WHERE id IN (SELECT id FROM conversation ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET ?)",
            (MAX_THREADS,),
        )
        return answer | {"conversation_id": target, "turn_id": turn, "created_at": now}
