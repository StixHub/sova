"""Construct previous Sova installations in tests. No production service uses this importer."""

import hashlib
import json
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from assistant import folders, study_facts
from assistant.archive_rows import insert, install_rows
from assistant.migrate_owner import Policy, _rights
from assistant.store import _close, _cutoff, _day, _get, _iso, _stamp
from assistant.study_facts import _insert

MAX_AGE = timedelta(minutes=5)
LEASE = timedelta(minutes=3)


def _policy(repo, data, now):
    p = Policy.model_validate(data)
    if (
        repo.config.demo
        or repo.config.owner_id != p.owner
        or _stamp(p.until) <= _iso(now)
        or _day(p.since) > now.date().isoformat()
        or len({v.peer for v in p.chats.values()}) != len(p.chats)
        or any(v.peer >= 0 for v in p.chats.values())
    ):
        raise PermissionError("Проверьте владельца, срок и список источников.")
    return p


def reader(path):
    # No ATTACH, SQLite extensions, external URLs or writable journal files.
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise PermissionError("Нет снимка архива.")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("BEGIN")
    return closing(conn)


def _catalog(source, alias, peer):
    rows = source.execute(
        """SELECT c.id,c.title,c.telegram_chat_id,c.enabled,c.topic_policy,
        s.initial_backfill_complete,s.last_success_at,s.last_error
        FROM chats c JOIN ingestion_state s ON s.chat_id=c.id WHERE c.alias=?""",
        (alias,),
    ).fetchall()
    if len(rows) != 1:
        return None
    chat = rows[0]
    if (
        chat["telegram_chat_id"] != peer.peer
        or chat["enabled"] != 1
        or chat["topic_policy"] not in ("all", "only")
    ):
        return None
    allowed = None
    if chat["topic_policy"] == "only":
        allowed = {
            r[0]
            for r in source.execute(
                "SELECT topic_key FROM allowed_topics WHERE chat_id=?", (chat["id"],)
            )
        }
        if not allowed:
            return None
    topics = [
        {"id": str(t), "title": (title or f"Тема {t}")[:160]}
        for t, title in source.execute(
            "SELECT topic_id,title FROM topics WHERE chat_id=? ORDER BY topic_id",
            (chat["id"],),
        )
        if allowed is None or t in allowed
    ]
    dialog = {
        "id": alias,
        "title": chat["title"][:160],
        "kind": "group",
        "topics": topics,
    }
    return chat, dialog


def _enroll(repo, db, policy):
    if (
        db.execute("SELECT 1 FROM data_dialog").fetchone()
        or db.execute("SELECT connected FROM data_state").fetchone()[0]
        or db.execute("SELECT 1 FROM mini_items WHERE kind='settings'").fetchone()
    ):
        raise PermissionError("Для первичного подключения нужна пустая установка.")
    repo.store._prune(db, policy.retention_days)
    repo._rotate_settings(db)
    settings = {
        "retention_days": policy.retention_days,
        "model_enabled": False,
        "semantic_enabled": False,
        "daily_budget_usd": 0.0,
        "model_name": "",
        "provider": repo._provider,
    }
    db.execute(
        "INSERT INTO mini_items VALUES ('settings','1',?)", (json.dumps(settings),)
    )
    db.execute("UPDATE data_state SET connected=1")
    install_rows(db)


def _sync_chat(db, source, sid, chat, dialog, peer):
    entry = _get(db, sid)
    if not entry["selection"] or entry["blocked"]:
        return
    selected = json.loads(entry["selection"])
    topics = set(selected["topic_ids"])
    known = {t["id"] for t in dialog["topics"]}
    if topics - known:
        _close(db, sid, "Одна из выбранных тем больше недоступна")
        return
    floor = max(selected["since"], _cutoff(db), json.loads(entry["rights"])["since"])
    old = dict(db.execute("SELECT mid,fingerprint FROM study_row WHERE sid=?", (sid,)))
    for row in source.execute(
        """
        SELECT m.message_id,m.topic_id,m.sender_name,m.sent_at,m.edited_at,m.text,
          m.reply_to_message_id,m.permalink,m.media_kind,m.media_name,m.content_hash
        FROM messages m JOIN chats c ON c.id=m.chat_id
        WHERE m.chat_id=? AND c.enabled=1 AND m.deleted_at IS NULL
          AND m.policy_excluded_at IS NULL AND (c.topic_policy='all' OR
          (c.topic_policy='only' AND EXISTS (SELECT 1 FROM allowed_topics a
           WHERE a.chat_id=c.id AND a.topic_key=coalesce(m.topic_id,0))))
        ORDER BY m.message_id
    """,
        (chat["id"],),
    ):
        topic = str(row["topic_id"]) if row["topic_id"] is not None else None
        if (
            (topic is not None and topic not in known)
            or (topics and topic not in topics)
            or _stamp(row["sent_at"]) < floor
        ):
            continue
        mid = str(row["message_id"])
        fingerprint = hashlib.sha256(repr(tuple(row)).encode()).digest()
        existing = old.pop(mid, None)
        if existing == fingerprint:
            continue
        if existing is not None:
            db.execute("DELETE FROM data_message WHERE sid=? AND mid=?", (sid, mid))
        if not entry["paused"]:
            insert(db, sid, peer.peer, row, fingerprint)
    # Removed, narrowed and superseded records also disappear on paused sources.
    db.executemany(
        "DELETE FROM data_message WHERE sid=? AND mid=?", ((sid, k) for k in old)
    )
    if not entry["paused"]:
        error = "Не удалось обновить архив" if chat["last_error"] else None
        complete = bool(chat["initial_backfill_complete"])
        last = _stamp(chat["last_success_at"]) if chat["last_success_at"] else None
        db.execute(
            """UPDATE data_dialog SET complete=?,last_sync=?,error=?, restoring=0,
            total=(SELECT count(*) FROM data_message WHERE sid=?) WHERE sid=?""",
            (complete, last, error, sid, sid),
        )


def refresh(repo, path, data, *, enroll=False, review=None, archive=None, notes=None):
    """Match one pinned snapshot, including removals, in a single transaction."""
    now = datetime.now(UTC)
    policy = _policy(repo, data, now)
    signature = hashlib.sha256(policy.model_dump_json().encode()).hexdigest()
    published = datetime.fromtimestamp(Path(path).stat().st_mtime, UTC)
    if not timedelta(seconds=-20) <= now - published <= MAX_AGE:
        raise PermissionError("Нет свежего снимка.")
    with reader(path) as source, repo.store._db(write=True) as db:
        # SQLite's sorter also observes the page cache budget on an upgrade.
        # Keep the initial sort in memory on a read-only container filesystem.
        db.execute("PRAGMA temp_store=MEMORY")
        binding = db.execute("SELECT * FROM study_binding").fetchone()
        if enroll:
            _enroll(repo, db, policy)
        elif (
            not binding
            or binding["policy"] != signature
            or binding["snapshot"] > _iso(published)
            or not db.execute("SELECT connected FROM data_state").fetchone()[0]
        ):
            raise PermissionError("Требуется явная привязка архива.")
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='index' AND name='study_replies'"
        ).fetchone():
            db.execute("PRAGMA cache_size=-16384")
            db.execute("CREATE INDEX study_replies ON study_row(sid,reply)")
        db.execute(
            """INSERT INTO study_binding VALUES (1,?,?,?) ON CONFLICT(singleton) DO
               UPDATE SET snapshot=excluded.snapshot,valid_until=excluded.valid_until""",
            (
                signature,
                _iso(published),
                min(_stamp(policy.until), _iso(min(now + LEASE, published + MAX_AGE))),
            ),
        )
        for sid, peer in policy.chats.items():
            current = _catalog(source, sid, peer)
            if not current:
                if enroll:
                    raise PermissionError("Проверьте состав архива.")
                if not _get(db, sid)["blocked"]:
                    _close(db, sid, "Доступ к архиву чата отозван")
                continue
            chat, dialog = current
            payload = json.dumps(dialog, ensure_ascii=False)
            if enroll:
                db.execute(
                    """INSERT INTO data_dialog(sid,dialog,rights,expires)
                            VALUES(?,?,?,?)""",
                    (sid, payload, _rights(policy, peer), _stamp(policy.until)),
                )
                repo.store._select(
                    db,
                    {"dialog_id": sid, "since": policy.since, "topic_ids": []},
                    generation=None,
                )
            elif _get(db, sid)["rights"] != _rights(policy, peer):
                raise PermissionError("Права архива изменились.")
            else:
                db.execute(
                    "UPDATE data_dialog SET dialog=? WHERE sid=? AND dialog<>?",
                    (payload, sid, payload),
                )
            _sync_chat(db, source, sid, chat, dialog, peer)
        if enroll:
            folders._append(db, folders._create(db, policy.folder), list(policy.chats))
            if policy.briefings:
                for label, hour in (("Утро", "09:00"), ("Вечер", "19:00")):
                    digest = repo._validate_digest(
                        db,
                        {
                            "title": f"{label} · {policy.folder}"[:160],
                            "source_ids": list(policy.chats),
                            "days": list(range(1, 8)),
                            "time": hour,
                            "timezone": "Europe/Moscow",
                            "delivery": "text",
                            "prompt": "",
                            "enabled": True,
                        },
                    )
                    repo._save(db, "digest", digest)
        study_facts.install(db)
        refresh_facts(
            db,
            source,
            policy,
            review=review,
            archive=archive,
            notes=notes,
        )


def cycle(repo, root, *, enroll=False):
    refresh(
        repo,
        root / "source" / "monitor.db",
        json.loads((root / "policy.json").read_text()),
        enroll=enroll,
        review=root / "review.db",
        archive=root / "map.json",
        notes=root / "notes.md",
    )


def _match(db, source, sid, record):
    # Revalidate even the non-cited inputs. Only the current Sova selection has
    # a matching data_message row. Never accept a saved card's URL as authority.
    mid = record["message_id"]
    if type(mid) is not int or mid <= 0:
        return None
    local = db.execute(
        """SELECT m.version FROM data_message m JOIN data_dialog d ON d.sid=m.sid
        WHERE m.sid=? AND m.mid=? AND d.selection IS NOT NULL AND d.blocked IS NULL
          AND d.paused IS NULL AND d.restoring=0""",
        (sid, str(mid)),
    ).fetchone()
    if not local:
        return None
    raw = source.execute(
        """SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat_id
        WHERE c.alias=? AND c.enabled=1 AND m.message_id=?
        AND m.deleted_at IS NULL AND m.policy_excluded_at IS NULL""",
        (sid, mid),
    ).fetchone()
    if not raw or any(
        raw[k] != record.get(k)
        for k in (
            "topic_id",
            "sender_name",
            "sent_at",
            "edited_at",
            "reply_to_message_id",
            "permalink",
            "media_kind",
            "media_name",
            "content_hash",
        )
    ):
        return None
    text = raw["text"] or ""
    previous = record.get("text") or ""
    if record.get("text_truncated"):
        if not text.startswith(previous.removesuffix("…[TRUNCATED]")):
            return None
    elif text != previous:
        return None
    return [sid, str(mid), local[0]]


def _cards(db, source, review, policy):
    current = review.execute("""SELECT st.chat_alias,st.chat_id,st.topic_id,c.updated_at,c.items_json,c.sources_json
        FROM cards c JOIN stream_state st ON st.stream_key=c.stream_key WHERE c.current=1""")
    for row in current:
        sid = row["chat_alias"]
        if (
            sid not in policy.chats
            or not source.execute(
                "SELECT 1 FROM chats WHERE alias=? AND id=? AND telegram_chat_id=? AND enabled=1",
                (sid, row["chat_id"], policy.chats[sid].peer),
            ).fetchone()
        ):
            continue
        try:
            records = json.loads(row["sources_json"])
            if (
                not records
                or len(records) > 48
                or any(s["topic_id"] != row["topic_id"] for s in records)
            ):
                continue
            lookup = {r["message_id"]: _match(db, source, sid, r) for r in records}
            if len(lookup) != len(records) or not all(lookup.values()):
                continue
            for item in json.loads(row["items_json"]):
                ids = item["source_message_ids"]
                if not ids or not all(
                    type(mid) is int and mid in lookup for mid in ids
                ):
                    continue
                _insert(
                    db,
                    "review",
                    row["updated_at"],
                    item,
                    [lookup[x] for x in dict.fromkeys(ids)],
                    lookup.values(),
                )
        except (ValueError, TypeError, KeyError, AttributeError):
            continue


def _map(db, source, path, policy):
    if path.stat().st_size > 16_000_000:
        return
    payload = json.loads(path.read_text())
    ledger = {}
    for record in payload["source_ledger"]:
        sid = record["chat_alias"]
        if sid in policy.chats and record["ref"] == f"{sid}:{record['message_id']}":
            ledger[record["ref"]] = record
    seen = {}
    for section in payload["sections"]:
        refs = []
        for key in dict.fromkeys(section["source_refs"]):
            if key not in seen:
                raw = ledger.get(key)
                seen[key] = _match(db, source, raw["chat_alias"], raw) if raw else None
            refs.append(seen[key])
        _insert(db, "map", payload["freshness"]["valid_at"], section, refs, refs)


def _published(path):
    # A bind mount can keep the previously published inode accessible even
    # after its host path was deleted or replaced.
    if not path:
        return False
    try:
        info = Path(path).stat(follow_symlinks=False)
        return info.st_nlink > 0 and stat.S_ISREG(info.st_mode)
    except OSError:
        return False


def refresh_facts(db, source, policy, *, review=None, archive=None, notes=None):
    """Treat optional analysis caches as disposable. Raw retrieval remains available."""

    db.execute("DELETE FROM study_fact")
    db.execute("DELETE FROM study_note")
    db.execute("DELETE FROM study_omit")
    db.executemany(
        "INSERT INTO study_omit VALUES(?)", ((json.dumps(r),) for r in policy.omit)
    )
    malformed = (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        sqlite3.OperationalError,
    )
    if _published(review):
        try:
            with reader(review) as reviews:
                _cards(db, source, reviews, policy)
        except malformed:
            db.execute("DELETE FROM study_fact WHERE origin='review'")
    if _published(archive):
        try:
            _map(db, source, Path(archive), policy)
        except malformed:
            db.execute("DELETE FROM study_fact WHERE origin='map'")
    if (
        _published(notes)
        and _cutoff(db) <= policy.since
        and db.execute(
            """SELECT count(*) FROM data_dialog
            WHERE selection IS NOT NULL AND paused IS NULL AND blocked IS NULL AND restoring=0
            AND json_array_length(selection,'$.topic_ids')=0
            AND sid IN (SELECT value FROM json_each(?))
            AND json_extract(selection,'$.since')=?""",
            (json.dumps(list(policy.chats)), policy.since),
        ).fetchone()[0]
        == len(policy.chats)
    ):
        try:
            if Path(notes).stat().st_size <= 65536:
                db.execute(
                    "INSERT INTO study_note VALUES(1,?)", (Path(notes).read_text(),)
                )
        except (OSError, ValueError):
            pass
