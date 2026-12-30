"""Per-schedule UTC checkpoints and version-bound releases."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from . import answer_markup
from ._db import database
from .links import message_link
from .settings import DigestInput, check_selection_versions

BATCH = 12
CARDS_PER_TICK = 128
HISTORY_LIMIT = 50
FAILURES = {
    "unavailable": "Модель недоступна. Проверьте подключение и бюджет.",
    "invalid_evidence": "Не удалось подтвердить выводы модели по сообщениям.",
    "budget": "Дневной бюджет модели исчерпан.",
    "cancelled": "Обработка остановлена. После восстановления доступа проверим выпуск снова.",
    "started": "Результат обращения к модели пока неизвестен.",
}


class Rejected(Exception):
    """Telegram explicitly rejected a request before delivery."""


def _ask(*args, **kwargs):
    from .answers import ask

    return ask(*args, **kwargs)


def _init(repo):
    with database(repo.store.path) as db:
        db.executescript("""
        -- Install the receipt table and its revision triggers together.
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS digest_clock (
          id TEXT PRIMARY KEY, scope TEXT, floor TEXT, last TEXT, retry TEXT, baseline INTEGER);
        CREATE TABLE IF NOT EXISTS digest_release (
          id TEXT PRIMARY KEY, schedule TEXT, scope TEXT, created TEXT, status TEXT,
          body TEXT, partial INTEGER, refs TEXT);
        CREATE TABLE IF NOT EXISTS digest_revision (
          singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS digest_seen (
          version TEXT, schedule TEXT, release TEXT, PRIMARY KEY(version,schedule));
        -- An imminent date can appear in more than one study reminder.
        CREATE TABLE IF NOT EXISTS digest_archive_ref (
          version TEXT, release TEXT, PRIMARY KEY(version,release));
        CREATE INDEX IF NOT EXISTS digest_archive_by_release ON digest_archive_ref(release);
        CREATE TRIGGER IF NOT EXISTS digest_archive_removed AFTER DELETE ON digest_release
          BEGIN DELETE FROM digest_archive_ref WHERE release=OLD.id; END;
        CREATE INDEX IF NOT EXISTS digest_schedule ON digest_seen(schedule);
        CREATE TABLE IF NOT EXISTS digest_turn (id INTEGER PRIMARY KEY, next_id TEXT);
        CREATE TABLE IF NOT EXISTS digest_attempt (
          schedule TEXT PRIMARY KEY, attempt TEXT);
        CREATE TABLE IF NOT EXISTS digest_retry (
          id TEXT PRIMARY KEY, token TEXT, failures INTEGER, reason TEXT, next TEXT);
        CREATE TABLE IF NOT EXISTS digest_job (
          id TEXT PRIMARY KEY, due TEXT, token TEXT, empty INTEGER, body TEXT, refs TEXT, partial INTEGER);
        CREATE TABLE IF NOT EXISTS digest_queue (
          schedule TEXT, version TEXT, score INTEGER, PRIMARY KEY(schedule,version));
        CREATE INDEX IF NOT EXISTS digest_by_version ON digest_queue(version);
        CREATE INDEX IF NOT EXISTS digest_by_score ON digest_queue(schedule,score);
        CREATE TRIGGER IF NOT EXISTS digest_clear_retry AFTER DELETE ON digest_job BEGIN
          DELETE FROM digest_retry WHERE id=OLD.id;
        END;
        CREATE TRIGGER IF NOT EXISTS digest_budget_changed AFTER INSERT ON mini_items
        WHEN NEW.kind='settings' BEGIN
          DELETE FROM digest_retry WHERE reason='budget';
        END;
        CREATE TRIGGER IF NOT EXISTS digest_attempt_removed AFTER DELETE ON digest_clock BEGIN
          DELETE FROM digest_attempt WHERE schedule=OLD.id;
        END;
        -- Store rotates versions on metadata changes. Invalidate the summary
        -- while transferring the delivery marker to the same unchanged row.
        -- Real edits delete the old row and insert a fresh one.
        CREATE TRIGGER IF NOT EXISTS digest_relabel BEFORE UPDATE OF version ON data_message
        WHEN OLD.seq=NEW.seq AND OLD.sid=NEW.sid AND OLD.mid=NEW.mid AND OLD.body IS NEW.body
          AND OLD.topic IS NEW.topic AND OLD.sent=NEW.sent AND OLD.edited IS NEW.edited
          AND OLD.author IS NEW.author AND OLD.uid IS NEW.uid AND OLD.link IS NEW.link BEGIN
          DELETE FROM digest_release WHERE id IN
            (SELECT release FROM digest_seen WHERE version=OLD.version);
          UPDATE digest_seen SET version=NEW.version WHERE version=OLD.version;
        END;

        CREATE TRIGGER IF NOT EXISTS digest_discard AFTER DELETE ON mini_items
        WHEN OLD.kind='digest' BEGIN
          DELETE FROM digest_job WHERE id=OLD.id;
          DELETE FROM digest_queue WHERE schedule=OLD.id;
        END;
        CREATE TRIGGER IF NOT EXISTS digest_reconfigure AFTER UPDATE OF data ON mini_items
        WHEN OLD.kind='digest' AND json_remove(OLD.data,'$.enabled')<>json_remove(NEW.data,'$.enabled')
        BEGIN
          DELETE FROM digest_job WHERE id=OLD.id;
          DELETE FROM digest_queue WHERE schedule=OLD.id;
          UPDATE digest_clock SET retry='' WHERE id=OLD.id;
          UPDATE digest_clock SET scope='' WHERE id=OLD.id AND
            (json_extract(OLD.data,'$.time','$.timezone','$.days')<>
             json_extract(NEW.data,'$.time','$.timezone','$.days'));
        END;
        CREATE TRIGGER IF NOT EXISTS digest_wake AFTER UPDATE OF review ON data_message
        WHEN NEW.review IS NOT NULL AND OLD.review IS NULL BEGIN
          DELETE FROM digest_job WHERE empty=1 AND due>=NEW.sent AND id IN (
            SELECT id FROM mini_items WHERE kind='digest'
              AND NEW.sid IN (SELECT value FROM json_each(data,'$.source_ids')));
        END;
        CREATE TRIGGER IF NOT EXISTS digest_changed AFTER UPDATE OF data ON mini_items
        WHEN OLD.kind='digest' AND
          json_extract(OLD.data,'$.source_ids')<>json_extract(NEW.data,'$.source_ids')
        BEGIN
          DELETE FROM digest_release WHERE schedule=OLD.id;
        END;
        CREATE TRIGGER IF NOT EXISTS digest_removed AFTER DELETE ON mini_items
        WHEN OLD.kind='digest' BEGIN
          DELETE FROM digest_clock WHERE id=OLD.id;
          DELETE FROM digest_release WHERE schedule=OLD.id;
          DELETE FROM digest_seen WHERE schedule=OLD.id;
        END;
        """)
        # A release can appear and disappear between two polls, including via
        # evidence invalidation or a late rejection after the receipt was read.
        for action in ("INSERT", "UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS digest_revision_{action}
                AFTER {action} ON digest_release BEGIN
                INSERT INTO digest_revision VALUES(1,lower(hex(randomblob(32))))
                ON CONFLICT(singleton) DO UPDATE SET token=excluded.token;
                END""")
        # Store replaces a revision by deletion or rotates its version in place.
        # Purge the entire summary in the same transaction, even if the bot is down.
        for event, action in (("deleted", "DELETE"), ("rotated", "UPDATE OF version")):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS digest_queue_{event}
                AFTER {action} ON data_message BEGIN
                DELETE FROM digest_job WHERE id IN
                    (SELECT schedule FROM digest_queue WHERE version=OLD.version);
                DELETE FROM digest_queue WHERE version=OLD.version;
                END""")
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS digest_{event}
                AFTER {action} ON data_message BEGIN
                DELETE FROM digest_release WHERE id IN
                    (SELECT release FROM digest_seen WHERE version=OLD.version);
                DELETE FROM digest_seen WHERE version=OLD.version;
                END""")
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS digest_archive_{event}
                AFTER {action} ON data_message BEGIN
                DELETE FROM digest_release WHERE id IN
                    (SELECT release FROM digest_archive_ref WHERE version=OLD.version);
                END""")


def _previous(d, at):
    zone = ZoneInfo(d["timezone"])
    local = at.astimezone(zone).date()
    for days in range(15):
        day = local - timedelta(days=days)
        if day.isoweekday() in d["days"]:
            wall = datetime.combine(day, time.fromisoformat(d["time"]), zone)
            slot = wall.astimezone(UTC)
            if slot <= at and slot.astimezone(zone) == wall:
                return slot
    raise ValueError("Неверное расписание")


def scope_id(shape, archive):
    identity = json.dumps(shape, sort_keys=True)
    return ("archive:" if archive else "") + hashlib.sha256(
        identity.encode()
    ).hexdigest()


def _scope(repo, d):
    if getattr(repo.config, "installation", None):
        from . import home_schedule

        with repo.store._db() as db:
            return home_schedule.scope(db, d)
    sources = {s["id"]: s for s in repo.store.sources()}
    archive = repo.store.study_archive()
    shape = []
    partial = False
    for sid in d["source_ids"]:
        source = sources.get(sid)
        if (
            not source
            or source["status"] in ("paused", "blocked")
            or not repo.store.allowed(sid, "archive" if archive else "model")
        ):
            raise PermissionError
        if d["delivery"] == "text" and not repo.store.allowed(sid, "deliver"):
            raise PermissionError
        shape.append(
            [
                sid,
                source["since"],
                source["topic_ids"],
                source["context"],
                source["label"],
            ]
        )
        partial |= source["status"] != "ready"
    return scope_id(shape, archive), partial


def _check(repo, d, scope, rows, *, allow_disabled=False):
    if any(m["source_id"] not in d["source_ids"] for m in rows):
        raise PermissionError
    if "id" in d:
        current = repo.digests()
        if d not in current and not (
            allow_disabled and (d | {"enabled": False}) in current
        ):
            raise PermissionError
    if _scope(repo, d)[0] != scope:
        raise PermissionError
    if rows and (
        not repo.store.evidence_valid(
            rows, "archive" if scope.startswith("archive:") else "model"
        )
        or (d["delivery"] == "text" and not repo.store.evidence_valid(rows, "deliver"))
    ):
        raise PermissionError


def _check_preview(repo, request):
    if request is not None and request.selection_versions is not None:
        with repo.store._db() as db:
            check_selection_versions(db, request.source_ids, request.selection_versions)


def _generate(repo, d, scope, rows, partial, start, end, *, request=None):
    # Review annotations belong to the background worker, not to the evidence
    # contract returned by the API or shared with the question adapter.
    rows = [{k: v for k, v in m.items() if k != "items"} for m in rows]
    prompt = (
        "Перечисли изменения и нерешённые вопросы со ссылками на источники. "
        + d["prompt"]
    )
    texts = []
    mode = "demo" if repo.store.demo else "ai"
    if rows:
        # Only the provider knows the serialized request size. Keep every
        # selected dependency, including corrections that span HTTP batches.
        batch = sorted(rows, key=lambda m: m["sent_at"])
        _check(repo, d, scope, batch)
        _check_preview(repo, request)
        result = _ask(repo, prompt, d["source_ids"], messages=batch)
        _check(repo, d, scope, batch, allow_disabled=True)
        if result["mode"] != mode:
            reason = result.get("reason")
            if reason not in ("invalid_evidence", "budget"):
                reason = "unavailable"
            return {
                "text": FAILURES[reason] + " Доступен поиск по словам.",
                "sources": [],
                "partial": True,
                "mode": "search",
                "reason": reason,
            }
        if (
            result.get("no_findings") is True
            and mode == "ai"
            and result["text"] == ""
            and result["sources"] == batch
        ):
            return {
                "mode": "ai",
                "text": "",
                "sources": batch,
                "no_findings": True,
                "partial": partial or result["partial"],
            }
        if (
            result.get("no_findings")
            or not result["text"].strip()
            or not result["sources"]
            or any(m not in batch for m in result["sources"])
        ):
            return {
                "mode": "search",
                "reason": "invalid_evidence",
                "sources": [],
                "partial": True,
                "text": FAILURES["invalid_evidence"],
            }
        # A model may rank cited rows first. Keep that order and bind every
        # input version, including rows which only supplied context.
        rows = result["sources"] + [m for m in batch if m not in result["sources"]]
        texts.append(result["text"])
        partial |= result["partial"]
    _check(repo, d, scope, rows, allow_disabled=True)
    zone = ZoneInfo(d["timezone"])
    if repo.store.demo:
        from . import digest_demo

        _check_preview(repo, request)
        texts, rows = digest_demo.summarize(rows)
        if len(texts) == len(rows):
            texts = [f"{text} [{i}]" for i, text in enumerate(texts, 1)]
        period = digest_demo.period(start, end, zone)
    else:
        period = f"{start.astimezone(zone):%Y-%m-%d %H:%M} — {end.astimezone(zone):%Y-%m-%d %H:%M} · {zone.key}"
    if not texts:
        texts.append("Пока нет обработанных сообщений.")
    if partial:
        texts.insert(0, "Данные неполные. Часть сообщений ещё не вошла в выпуск.")
    if any(datetime.fromisoformat(m["sent_at"]) < start for m in rows):
        texts.insert(
            0, "Включены сообщения за прошлые периоды, обработанные с задержкой."
        )
    return {
        "text": "\n\n".join([period, *texts]),
        "sources": rows,
        "partial": partial,
        "mode": mode,
    }


def preview(repo, data):
    # The persisted schedule deliberately excludes the request's selection versions.
    request = DigestInput.model_validate(data)
    d = repo.validate_digest(request)
    try:
        return _preview(repo, d, request)
    except (PermissionError, KeyError):
        # A concurrent removal may fail a scope or evidence check first.
        _check_preview(repo, request)
        raise


def _preview(repo, d, request):
    scope, partial = _scope(repo, d)
    if scope.startswith("archive:"):
        from .study import briefing

        _check_preview(repo, request)
        answer = briefing(
            repo,
            d,
            scope,
            partial,
            datetime.now(UTC),
            preview=True,
            check_scope=lambda: _check_preview(repo, request),
        )
        _check_preview(repo, request)
        _check(repo, d, scope, answer["sources"])
        return answer
    rows = repo.store.page(
        source_ids=d["source_ids"],
        operation="model",
        reviewed=not repo.store.demo,
        limit=BATCH + 1,
    )
    _check_preview(repo, request)
    now = datetime.now(UTC)
    rows.sort(key=lambda m: m["sent_at"])
    start = datetime.fromisoformat(rows[0]["sent_at"]) if rows else now
    answer = _generate(
        repo,
        d,
        scope,
        rows[-BATCH:],
        partial or len(rows) > BATCH,
        start,
        now,
        request=request,
    )
    if answer.pop("no_findings", False):
        answer.update(
            text="По этой инструкции значимых изменений не найдено.", sources=[]
        )
    return answer


def _demo(repo):
    releases = []
    schedules = {d["id"]: d for d in repo.digests()}
    for d in reversed(schedules.values()):
        try:
            answer = preview(repo, {k: v for k, v in d.items() if k != "id"})
            if answer["sources"]:
                releases.append(
                    {
                        "id": "demo-" + d["id"],
                        "digest_id": d["id"],
                        "title": d["title"],
                        "status": "demo",
                        "created_at": max(m["sent_at"] for m in answer["sources"]),
                        "answer": answer,
                    }
                )
                if len(releases) >= HISTORY_LIMIT:
                    break
        except (PermissionError, KeyError):
            continue
    current = {d["id"]: d for d in repo.digests()}
    return [
        release
        for release in releases
        if current.get(release["digest_id"]) == schedules[release["digest_id"]]
        and repo.store.evidence_valid(release["answer"]["sources"], "model")
    ]


# Quiet checks explain a schedule's last run. They must not displace
# editions with evidence. Select and trim exactly the same two windows.
_HISTORY_ROWS = """SELECT rowid FROM digest_release WHERE rowid IN (
  SELECT rowid FROM digest_release WHERE status IS NOT 'checked'
  ORDER BY created DESC, rowid DESC LIMIT ?1
) OR rowid IN (
  SELECT rowid FROM digest_release WHERE status='checked'
  ORDER BY created DESC, rowid DESC LIMIT ?1
)"""


def trim_history(db, *, local):
    protected = (
        " AND NOT EXISTS (SELECT 1 FROM home_outbox WHERE release=digest_release.id)"
        if local
        else ""
    )
    db.execute(
        f"DELETE FROM digest_release WHERE rowid NOT IN ({_HISTORY_ROWS})" + protected,
        (HISTORY_LIMIT,),
    )


def releases_version(repo):
    """Read the durable receipt revision without initializing the scheduler."""
    if repo.store.demo:
        return "demo"
    path = Path(repo.store.path).resolve()
    receipts = []
    if path.is_file():
        # The regular database helper sets WAL mode, even for an old installation.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            tables = {
                name
                for (name,) in db.execute(
                    """SELECT name FROM sqlite_schema WHERE type='table'
                       AND name IN ('digest_release', 'digest_revision')"""
                )
            }
            if "digest_revision" in tables:
                marker = db.execute(
                    "SELECT token FROM digest_revision WHERE singleton=1"
                ).fetchone()
                if marker:
                    return marker[0]
            # Retain the old fingerprint until the first receipt mutation after upgrade.
            if "digest_release" in tables:
                receipts = db.execute(
                    f"""SELECT id, status, created FROM digest_release
                       WHERE rowid IN ({_HISTORY_ROWS}) ORDER BY created DESC, rowid DESC""",
                    (HISTORY_LIMIT,),
                ).fetchall()
    return hashlib.sha256(json.dumps(receipts).encode()).hexdigest()


def history(repo):
    if repo.store.demo:
        return _demo(repo)
    _init(repo)
    schedules = {d["id"]: d for d in repo.digests()}
    with database(repo.store.path) as db:
        receipts = db.execute(
            f"""SELECT * FROM digest_release WHERE rowid IN ({_HISTORY_ROWS})
            ORDER BY created DESC, rowid DESC""",
            (HISTORY_LIMIT,),
        ).fetchall()
    result = []
    for key, sid, scope, created, status, body, partial, refs in receipts:
        try:
            d = schedules[sid]
            archive = scope.startswith("archive:")
            rows = _versions(
                repo, d, [v for _, _, v in json.loads(refs)], archive=archive
            )
            _check(repo, d, scope, rows)
            result.append(
                {
                    "id": key,
                    "digest_id": sid,
                    "title": d["title"],
                    "created_at": created,
                    "status": status,
                    "answer": {
                        "text": body,
                        "sources": rows,
                        "partial": bool(partial),
                        "mode": "archive" if archive else "ai",
                    },
                }
            )
        except (KeyError, PermissionError):
            continue
    return result


def _references(answer):
    rows = answer["sources"]
    cited = [n for n in answer_markup.numbers(answer["text"]) if n <= len(rows)]
    for number in cited or range(1, len(rows) + 1):
        m = rows[number - 1]
        link = message_link(m)
        if not link:
            mid = m.get("id")
            link = "№" + mid[:128] if isinstance(mid, str) and mid else "Сообщение"
            excerpt = " ".join((m.get("text") or "").split())
            if excerpt:
                link += " · " + excerpt[:160] + ("…" if len(excerpt) > 160 else "")
        title = (m.get("source_title") or "")[:60]
        date = (m.get("sent_at") or "")[:10]
        label = " · ".join(part for part in (title, date, link) if part)
        yield f"[{number}] {label}"


def _units(text):
    return len(text.encode("utf-16-le")) // 2


class LinkedText(str):
    """Plain fallback text for transports without support for Telegram entities."""

    entities: list[dict]


def _linked(body, answer, *, release=False):
    if answer.get("engine") or answer.get("mode") == "ai":
        from .telegram_markup import format_answer

        if rich := format_answer(body, answer["sources"], release=release):
            return rich
    if not answer.get("engine") or _units(body) > 4096:
        return None
    from .study_text import _time, clean

    references = []
    missing = {}
    for mark in re.finditer(r"\[([1-9]\d{0,2})\]", body):
        i = int(mark[1]) - 1
        if i >= len(answer["sources"]):
            return None
        row = answer["sources"][i]
        url = message_link(row)
        if not url:
            # Basic groups don't have message permalinks. Keep valid links
            # on other paragraphs, never invent a channel ID or a topic.
            if i not in missing:
                title = clean(row.get("source_title") or "Сообщение", 46)
                try:
                    stamp = _time(row["sent_at"])
                except (KeyError, TypeError, ValueError):
                    stamp = ""
                missing[i] = f"[{i + 1}] {title}" + (" · " + stamp if stamp else "")
            continue
        references.append(
            {
                "type": "text_link",
                "url": url,
                "offset": _units(body[: mark.start()]),
                "length": len(mark[0]),
            }
        )
    if (not references and not missing) or len(references) > 80:
        return None
    if missing:
        hint = (
            "Оригиналы без ссылок можно открыть в выпуске."
            if release
            else f"Для просмотра сообщения напиши «Источник {next(iter(missing)) + 1}»."
        )
        body += "\n\n" + "\n".join([*missing.values(), hint])
        if _units(body) > 4096:
            return None
        if not references:
            return body
    result = LinkedText(body)
    result.entities = references
    return result


def direct_messages(answer):
    """Split chat answers without cutting references or relying on a stored release."""
    body = ("Данные неполные.\n" if answer["partial"] else "") + answer["text"]
    if linked := _linked(body, answer):
        return [linked]
    chunks = []
    while _units(body) > 4096:
        cut = 4096
        while _units(body[:cut]) > 4096:
            cut -= max(1, (_units(body[:cut]) - 4096 + 1) // 2)
        boundary = body.rfind(" ", cut // 2, cut)
        if boundary > 0:
            cut = boundary
        chunks.append(body[:cut])
        body = body[cut:]
    for line in _references(answer):
        if _units(body) + 1 + _units(line) > 4096:
            chunks.append(body)
            body = line
        else:
            body += "\n" + line
    return chunks + [body]


def telegram_text(answer):
    # A scheduled release has one delivery receipt. Never split that send.
    text = ("Данные неполные.\n" if answer["partial"] else "") + answer["text"]
    if linked := _linked(text, answer, release=True):
        return linked
    more = "\nПолный выпуск и источники — в Mini App."
    if _units(text) > 3000:
        text = text[:1450] + "…" + more
    for line in _references(answer):
        if _units(text + line + more) + 1 > 4096:
            if not text.endswith(more):
                text += more
            break
        text += "\n" + line
    return text


def _versions(repo, d, versions, *, reviews=False, archive=False):
    """Reuse Store authorization on a single snapshot, even for a full batch."""
    if not versions:
        return []
    with repo.store._db() as db:
        rows = repo.store._read(
            db,
            source_ids=d["source_ids"],
            operation="archive" if archive else "model",
            where="m.version IN (SELECT value FROM json_each(?))",
            params=(json.dumps(versions),),
            limit=len(versions),
            reviews=reviews,
        )
    by_version = {m["version"]: m for m in rows}
    if set(by_version) != set(versions):
        raise PermissionError
    return [by_version[v] for v in versions]


def _stamp(t):
    return t.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _window(repo, d, scope, now):
    """Snapshot version IDs once. No bodies or review excerpts enter the queue."""
    sid = d["id"]
    due = _previous(d, now)
    initial = _previous(d, now.replace(second=0, microsecond=0) - timedelta(seconds=1))
    with database(repo.store.path, write=True) as db:
        live = db.execute(
            "SELECT data FROM mini_items WHERE kind='digest' AND id=?", (sid,)
        ).fetchone()
        if not live or json.loads(live[0]) != d:
            return None
        row = db.execute(
            "SELECT scope,floor,last,retry,baseline FROM digest_clock WHERE id=?",
            (sid,),
        ).fetchone()
        if not row:
            baseline = db.execute(
                "SELECT coalesce(max(seq),0) FROM data_message"
            ).fetchone()[0]
            floor = last = initial
            db.execute(
                "INSERT INTO digest_clock VALUES(?,?,?,?,?,?)",
                (sid, scope, last.isoformat(), last.isoformat(), "", baseline),
            )
        else:
            old, floor, last, retry, baseline = row
            floor, last = map(datetime.fromisoformat, (floor, last))
            if old != scope:
                if not old:
                    # A new wall time applies prospectively, never replay a past slot.
                    last = max(last, initial)
                db.execute(
                    "UPDATE digest_clock SET scope=?,last=? WHERE id=?",
                    (scope, last.isoformat(), sid),
                )
            if retry > now.isoformat():
                return None
        if last >= due:
            return None
        job = db.execute(
            "SELECT due,token,empty FROM digest_job WHERE id=?", (sid,)
        ).fetchone()
        if job and job[0] == _stamp(due):
            if job[2]:
                return None
            return last, due, job[1]
        token = uuid4().hex
        db.execute("DELETE FROM digest_job WHERE id=?", (sid,))
        if scope.startswith("archive:"):
            db.execute(
                "INSERT INTO digest_job(id,due,token,empty) VALUES(?,?,?,0)",
                (sid, _stamp(due), token),
            )
            return last, due, token
        # A newer due boundary coalesces missed periods. INSERT OR IGNORE keeps
        # completed scores, including explicit 'no significant facts' results.
        db.execute(
            """INSERT OR IGNORE INTO digest_queue(schedule,version)
             SELECT ?,m.version FROM data_message m
             WHERE m.sid IN (SELECT value FROM json_each(?))
             AND m.review IS NOT NULL AND m.sent<=? AND (m.sent>=? OR m.seq>?)
             AND NOT EXISTS (SELECT 1 FROM digest_seen s WHERE s.schedule=? AND s.version=m.version)""",
            (
                sid,
                json.dumps(d["source_ids"]),
                _stamp(due),
                _stamp(floor),
                baseline,
                sid,
            ),
        )
        empty = not db.execute(
            "SELECT 1 FROM digest_queue WHERE schedule=? LIMIT 1", (sid,)
        ).fetchone()
        db.execute(
            "INSERT OR REPLACE INTO digest_job(id,due,token,empty) VALUES(?,?,?,?)",
            (sid, _stamp(due), token, empty),
        )
        if not empty:
            return last, due, token
    return None


def _rank(row, terms):
    if not row["items"]:
        return 0
    card = " ".join(item.get("text", "") for item in row["items"]).casefold()
    return (
        1
        + 10 * len(terms.intersection(re.findall(r"\w+", card)))
        + int("?" in card)
        + 2 * int(bool(re.search(r"уточн|измен|исправ|перенес|отмен", card)))
    )


def _step(repo, d, token):
    sid = d["id"]
    with database(repo.store.path) as db:
        cached = db.execute(
            "SELECT body,refs,partial FROM digest_job WHERE id=? AND token=? AND body IS NOT NULL",
            (sid, token),
        ).fetchone()
        if cached:
            return json.loads(cached[1]), cached[0], bool(cached[2])
        pending = [
            v
            for (v,) in db.execute(
                "SELECT version FROM digest_queue WHERE schedule=? AND score IS NULL LIMIT ?",
                (sid, CARDS_PER_TICK + 1),
            )
        ]
    rows = _versions(repo, d, pending[:CARDS_PER_TICK], reviews=True)
    terms = set(re.findall(r"\w{4,}", d["prompt"].casefold()))
    scores = [(_rank(m, terms), sid, m["version"]) for m in rows]
    with database(repo.store.path, write=True) as db:
        if not db.execute(
            "SELECT 1 FROM digest_job WHERE id=? AND token=?", (sid, token)
        ).fetchone():
            return None
        db.executemany(
            "UPDATE digest_queue SET score=? WHERE schedule=? AND version=? AND score IS NULL",
            scores,
        )
        if len(pending) > CARDS_PER_TICK:
            return None
        versions = [
            v
            for (v,) in db.execute(
                """SELECT q.version FROM digest_queue q
            JOIN data_message m ON m.version=q.version
            WHERE q.schedule=? AND q.score>0
            ORDER BY q.score DESC,m.sent DESC,m.seq DESC LIMIT ?""",
                (sid, BATCH),
            )
        ]
        return versions, None, False


def _commit(repo, d, scope, last, due, now, token, answer):
    from . import home_schedule

    key = uuid4().hex
    sid = d["id"]
    local = getattr(repo.config, "installation", None)
    session = repo.store._db(True) if local else database(repo.store.path, write=True)
    with session as db:
        if not db.execute(
            "SELECT 1 FROM digest_job WHERE id=? AND token=?", (sid, token)
        ).fetchone():
            return None
        if scope.startswith("archive:") and answer:
            versions = {m["version"] for m in answer["sources"]}
            # Erase on withdrawal of any analysis input, but only the
            # displayed sources below count as covered by this edition.
            versions.update(getattr(answer["sources"], "analysis_inputs", ()))
            if db.execute(
                "SELECT count(*) FROM data_message WHERE version IN (SELECT value FROM json_each(?))",
                (json.dumps(list(versions)),),
            ).fetchone()[0] != len(versions):
                return None
        if not db.execute(
            "UPDATE digest_clock SET last=? WHERE id=? AND scope=? AND last=?",
            (due.isoformat(), sid, scope, last.isoformat()),
        ).rowcount:
            return None
        db.execute(
            """INSERT INTO digest_seen SELECT version,schedule,? FROM digest_queue
            WHERE schedule=?""",
            (key, sid),
        )
        if not answer:
            _finish(db, sid, token)
            return None
        db.execute("INSERT OR REPLACE INTO digest_attempt VALUES(?,?)", (sid, key))
        refs = [(m["source_id"], m["id"], m["version"]) for m in answer["sources"]]
        if scope.startswith("archive:"):
            db.executemany(
                "INSERT INTO digest_archive_ref VALUES(?,?)",
                ((v, key) for v in versions),
            )
        db.execute(
            "INSERT INTO digest_release VALUES(?,?,?,?,?,?,?,?)",
            (
                key,
                sid,
                scope,
                now.isoformat(),
                home_schedule.enqueue(
                    db, repo, d, scope, key, now, has_sources=bool(refs)
                )
                if local
                else "uncertain",
                (
                    "В выбранных чатах новых пунктов не нашла."
                    + (
                        " Часть чатов обновлена не полностью."
                        if answer["partial"]
                        else ""
                    )
                )
                if local and not refs
                else answer["text"],
                answer["partial"],
                json.dumps(refs),
            ),
        )
        trim_history(db, local=local)
        _finish(db, sid, token)
    return key


def _finish(db, sid, token):
    if db.execute(
        "DELETE FROM digest_job WHERE id=? AND token=?", (sid, token)
    ).rowcount:
        db.execute("DELETE FROM digest_queue WHERE schedule=?", (sid,))


def _reject(repo, d, key, answer, last, due, now):
    # A definite rejection can retry the same verified body without spending
    # another model request. Version invalidation purges both receipt and job.
    sid = d["id"]
    with database(repo.store.path, write=True) as db:
        if not db.execute(
            "DELETE FROM digest_attempt WHERE schedule=? AND attempt=?", (sid, key)
        ).rowcount:
            return
        valid = db.execute("DELETE FROM digest_release WHERE id=?", (key,)).rowcount
        # If evidence changed during send, the purge trigger already removed
        # the body. Roll back the remaining inputs even in that case.
        if not valid:
            db.execute("DELETE FROM digest_seen WHERE release=?", (key,))
        if not db.execute(
            "UPDATE digest_clock SET last=?,retry=? WHERE id=? AND last=?",
            (
                last.isoformat(),
                (now + timedelta(minutes=5)).isoformat(),
                sid,
                due.isoformat(),
            ),
        ).rowcount:
            return
        live = db.execute(
            "SELECT data FROM mini_items WHERE kind='digest' AND id=?", (sid,)
        ).fetchone()
        if valid and live and json.loads(live[0]) == d and answer["mode"] != "archive":
            refs = [m["version"] for m in answer["sources"]]
            token = uuid4().hex
            db.execute(
                """INSERT INTO digest_job VALUES(?,?,?,0,?,?,?)""",
                (
                    sid,
                    _stamp(due),
                    token,
                    answer["text"],
                    json.dumps(refs),
                    answer["partial"],
                ),
            )
            db.execute(
                """INSERT INTO digest_queue(schedule,version)
                SELECT schedule,version FROM digest_seen WHERE release=?""",
                (key,),
            )
        db.execute("DELETE FROM digest_seen WHERE release=?", (key,))


def _claim_generation(repo, sid, token, now):
    """Reserve before contacting the model. A crash may have consumed budget."""
    with database(repo.store.path, write=True) as db:
        if not db.execute(
            "SELECT 1 FROM digest_job WHERE id=? AND token=? AND body IS NULL",
            (sid, token),
        ).fetchone():
            return False
        previous = db.execute(
            "SELECT failures,next FROM digest_retry WHERE id=? AND token=?",
            (sid, token),
        ).fetchone()
        if previous and (not previous[1] or previous[1] > now.isoformat()):
            return False
        failures = previous[0] if previous else 0
        db.execute(
            "INSERT OR REPLACE INTO digest_retry VALUES(?,?,?,'started',?)",
            (
                sid,
                token,
                failures,
                (now + timedelta(minutes=4)).isoformat()
                if getattr(repo.config, "installation", None)
                else None,
            ),
        )
        return True


def _stage(repo, sid, token, answer):
    """Settle a completed generation before delivery or suspension.

    An empty string represents a validated empty interval. NULL means there
    is no result. Existing version and schedule triggers purge both states.
    """
    refs = [m["version"] for m in answer["sources"]]
    with database(repo.store.path, write=True) as db:
        saved = db.execute(
            """UPDATE digest_job SET body=?,refs=?,partial=?
                        WHERE id=? AND token=? AND body IS NULL""",
            (answer["text"], json.dumps(refs), answer["partial"], sid, token),
        ).rowcount
        if saved:
            db.execute("DELETE FROM digest_retry WHERE id=? AND token=?", (sid, token))
        return bool(saved)


def _failed(repo, sid, token, reason, now):
    with database(repo.store.path, write=True) as db:
        previous = db.execute(
            "SELECT failures FROM digest_retry WHERE id=? AND token=?", (sid, token)
        ).fetchone()
        if not previous:
            return
        count = previous[0] + 1
        retry = None
        if reason == "budget":
            retry = datetime.combine(now.date() + timedelta(days=1), time.min, UTC)
        elif count <= 2:
            delays = (30, 120) if reason == "invalid_evidence" else (5, 30)
            retry = now + timedelta(minutes=delays[count - 1])
        db.execute(
            "UPDATE digest_retry SET failures=?,reason=?,next=? WHERE id=? AND token=?",
            (count, reason, retry.isoformat() if retry else None, sid, token),
        )


def status(repo):
    """Owner-visible state without source IDs, schedule titles or model output."""
    _init(repo)
    lines = []
    settings = repo.settings()
    if not settings["model_enabled"]:
        lines.append("Модель отключена.")
    elif not settings["daily_budget_usd"]:
        lines.append("Бюджет модели не задан.")
    with repo.store._db() as db:
        for reason, retry in db.execute(
            "SELECT DISTINCT reason,next FROM digest_retry LIMIT 12"
        ):
            when = (
                f"Повтор {datetime.fromisoformat(retry):%d.%m %H:%M} UTC."
                if retry
                else "Следующая попытка по расписанию или после изменения инструкции."
            )
            lines.append(FAILURES[reason] + " " + when)
        if db.execute("SELECT 1 FROM digest_job WHERE body IS NOT NULL").fetchone():
            lines.append(
                "Результат сохранён. Перед выпуском бот повторно проверит доступ и настройки."
            )
        if db.execute(
            "SELECT 1 FROM digest_release WHERE status='uncertain'"
        ).fetchone():
            lines.append("Проверьте доставку в чате. Автоматического повтора нет.")
    return "\n".join(lines) or "Ошибок выпуска дайджестов нет."


def _run(repo, d, send, now):
    scope, partial = _scope(repo, d)
    window = _window(repo, d, scope, now)
    if not window:
        return
    last, due, token = window
    settings = repo.settings()
    if scope.startswith("archive:"):
        from .study import briefing

        if getattr(repo.config, "installation", None) and not _claim_generation(
            repo, d["id"], token, now
        ):
            return
        answer = briefing(
            repo, d, scope, partial, now, check_scope=lambda: _check(repo, d, scope, [])
        )
        _deliver(repo, d, send, now, settings, scope, last, due, token, answer)
        return
    if not settings["model_enabled"] or not settings["daily_budget_usd"]:
        return
    step = _step(repo, d, token)
    if not step:
        return
    versions, body, incomplete = step
    if not versions:
        _commit(repo, d, scope, last, due, now, token, None)
        return
    rows = _versions(repo, d, versions)
    if body is not None:
        answer = {
            "text": body,
            "sources": rows,
            "partial": incomplete,
            "mode": "ai",
        }
    else:
        if not _claim_generation(repo, d["id"], token, now):
            return
        try:
            answer = _generate(repo, d, scope, rows, partial, last, due)
        except (KeyError, PermissionError):
            _failed(repo, d["id"], token, "cancelled", now)
            return
        except (TypeError, ValueError):
            _failed(repo, d["id"], token, "invalid_evidence", now)
            return
        except (RuntimeError, OSError):
            _failed(repo, d["id"], token, "unavailable", now)
            return
        if answer["mode"] != "ai":
            _failed(repo, d["id"], token, answer["reason"], now)
            return
        if not _stage(repo, d["id"], token, answer):
            return
    _deliver(repo, d, send, now, settings, scope, last, due, token, answer)


def _deliver(repo, d, send, now, settings, scope, last, due, token, answer):
    if repo.settings() != settings:
        return
    _check(repo, d, scope, answer["sources"])
    if answer["text"] == "":
        _commit(repo, d, scope, last, due, now, token, None)
        return
    text = "Готов новый дайджест. Откройте Mini App."
    if d["delivery"] == "text":
        text = telegram_text(answer)
    key = _commit(repo, d, scope, last, due, now, token, answer)
    if not key or getattr(repo.config, "installation", None):
        return
    try:
        _check(repo, d, scope, answer["sources"])
        if repo.settings() != settings:
            raise PermissionError
        with database(repo.store.path) as db:
            if not db.execute(
                "SELECT 1 FROM digest_release WHERE id=?", (key,)
            ).fetchone():
                raise PermissionError
    except (PermissionError, KeyError):
        _reject(repo, d, key, answer, last, due, now)
        return
    try:
        send(text)
    except Rejected:
        _reject(repo, d, key, answer, last, due, now)
    except Exception:  # noqa: BLE001 - any exception from the injected transport is ambiguous
        return
    else:
        with database(repo.store.path, write=True) as db:
            db.execute("UPDATE digest_release SET status='sent' WHERE id=?", (key,))


def _due(repo, now):
    # Read schedule metadata only. Store._db still applies retention and expiry.
    # Avoid calculating per-source review counts while all windows are idle.
    with repo.store._db() as db:
        records = db.execute("""SELECT i.data,c.last,c.retry,c.scope,j.due,j.empty,r.id,r.next
            FROM mini_items i LEFT JOIN digest_clock c ON i.id=c.id
            LEFT JOIN digest_job j ON i.id=j.id
            LEFT JOIN digest_retry r ON r.id=j.id AND r.token=j.token
            WHERE i.kind='digest' AND json_extract(i.data,'$.enabled') ORDER BY i.id""").fetchall()
    for raw, last, retry, scope, job, empty, failed, next_retry in records:
        d = json.loads(raw)
        due = _previous(d, now)
        if scope and (
            retry > now.isoformat()
            or datetime.fromisoformat(last) >= due
            or (
                job == _stamp(due)
                and (
                    empty
                    or (failed and (not next_retry or next_retry > now.isoformat()))
                )
            )
        ):
            continue
        yield d


def tick(repo, send, *, now=None):
    if repo.store.demo:
        return
    now = (now or datetime.now(UTC)).astimezone(UTC)
    if not getattr(repo.config, "installation", None):
        _init(repo)
    enabled = list(_due(repo, now))
    if len(enabled) > 2:
        with database(repo.store.path, write=True) as db:
            cursor = db.execute("SELECT next_id FROM digest_turn WHERE id=1").fetchone()
            start = next(
                (i for i, d in enumerate(enabled) if cursor and d["id"] >= cursor[0]), 0
            )
            enabled = enabled[start:] + enabled[:start]
            db.execute(
                "INSERT OR REPLACE INTO digest_turn VALUES(1,?)", (enabled[2]["id"],)
            )
    for d in enabled[:2]:
        try:
            _run(repo, d, send, now)
        except (PermissionError, KeyError):
            continue
