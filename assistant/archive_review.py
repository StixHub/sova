"""Small, durable, topic-local review batches for the owner's own Telegram reader."""

import json
import re
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4

from . import lifecycle, study, study_ai, study_facts
from . import study_writer as writer
from .store import _cutoff, _iso, _now, _online
from .study_dates import calendar_query
from .study_text import MSK, clean

# Leave capacity for interactive questions and scheduled summaries.
DAILY = 96


def install(db, *, adopted=False):
    for sql in (
        """CREATE TABLE IF NOT EXISTS sova_review(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),highwater INTEGER NOT NULL,
        available INTEGER NOT NULL,day INTEGER NOT NULL,attempts INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS sova_pending(
        seq INTEGER PRIMARY KEY, version TEXT UNIQUE NOT NULL, due INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,claim TEXT)""",
        """CREATE TRIGGER IF NOT EXISTS sova_pending_drop AFTER DELETE ON data_message
        BEGIN DELETE FROM sova_pending WHERE seq=old.seq; END""",
        """CREATE TRIGGER IF NOT EXISTS sova_pending_edit AFTER UPDATE OF version ON data_message
        WHEN new.version IS NOT old.version
        BEGIN INSERT OR REPLACE INTO sova_pending(seq,version) VALUES(new.seq,new.version); END""",
        """CREATE TRIGGER IF NOT EXISTS sova_review_reset AFTER DELETE ON study_binding
        BEGIN DELETE FROM sova_pending; DELETE FROM sova_review; END""",
    ):
        db.execute(sql)
    # Invalidating a batch removes all derived facts, even if a different
    # input was cited. Revisit surviving messages without replaying the archive.
    for name, event in (("remove", "DELETE"), ("change", "UPDATE OF version")):
        condition = "" if name == "remove" else "WHEN new.version IS NOT old.version"
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS sova_revisit_{name}
            BEFORE {event} ON data_message {condition}
            BEGIN INSERT OR IGNORE INTO sova_pending(seq,version)
            SELECT m.seq,m.version FROM study_dependency a
                JOIN study_fact f ON f.id=a.fid AND f.origin='sova'
                JOIN study_dependency b ON b.fid=f.id
                JOIN data_message m ON m.version=b.version
                WHERE a.version=old.version AND m.seq<>old.seq; END""")
    floor = (
        db.execute("SELECT coalesce(max(seq),0) FROM data_message").fetchone()[0]
        if adopted
        else 0
    )
    db.execute("INSERT OR IGNORE INTO sova_review VALUES (1,?,0,0,0)", (floor,))


def progress(db, sources, model):
    """Count pending plus not-yet-enqueued versions in the same source snapshot."""
    from .home_usage import allows, iso

    if not sources or not allows(model, "review"):
        return
    since = model.since if model.background == "new" else ""
    edge = max(_cutoff(db), since)
    stats = {}
    now = int(_now().timestamp())
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sova_review'"
    ).fetchone():
        # A row waiting to be picked up can also have been edited before
        # highwater advanced. A single left join counts that version once.
        stats = {
            row["sid"]: row
            for row in db.execute(
                """
            SELECT m.sid,count(*) AS total,
            sum(m.seq>coalesce((SELECT highwater FROM sova_review),0) OR q.seq IS NOT NULL) AS queued,
            sum(CASE WHEN q.due>?1 AND q.claim IS NOT NULL THEN 1 ELSE 0 END) AS active,
            sum(CASE WHEN q.due>?1 AND q.claim IS NULL THEN 1 ELSE 0 END) AS retrying,
            min(CASE WHEN q.due>?1 AND q.claim IS NULL THEN q.due END) AS retry
            FROM data_message m LEFT JOIN sova_pending q ON q.seq=m.seq
            WHERE m.sent>=?2 GROUP BY m.sid""",
                (now, edge),
            )
        }
    elif since:
        stats = {
            sid: {"total": total}
            for sid, total in db.execute(
                "SELECT sid,count(*) FROM data_message WHERE sent>=? GROUP BY sid",
                (edge,),
            )
        }
    for source in sources:
        row = dict(stats.get(source["id"], {}))
        total = row.get("total", 0 if since else source["loaded"])
        queued = row.get("queued", total)
        source["background"] = {
            "total": total,
            "queued": queued,
            "complete": max(0, total - queued),
            "in_flight": row.get("active", 0),
            "retrying": row.get("retrying", 0),
            "retry_at": iso(row.get("retry")),
        }


def _take(repo):
    from .home_usage import allows

    options = getattr(repo.config, "installation", None)
    if options and not allows(options.model, "review"):
        return None
    since = options.model.since if options and options.model.background == "new" else ""

    with repo.store._db(True) as db:
        if not _online(db) or not db.execute("SELECT 1 FROM study_binding").fetchone():
            return None
        install(db)
        clock = int(_now().timestamp())
        day = clock // 86400
        state = db.execute("SELECT * FROM sova_review").fetchone()
        attempts = state["attempts"] if day == state["day"] else 0
        if state["available"] > clock or (not options and attempts >= DAILY):
            return None
        floor = state["highwater"]
        db.execute(
            """INSERT OR IGNORE INTO sova_pending(seq,version)
        SELECT seq,version FROM data_message WHERE seq>?""",
            (floor,),
        )
        db.execute(
            "UPDATE sova_review SET highwater=max(highwater,coalesce((SELECT max(seq) FROM data_message),0))"
        )
        if not db.execute(
            "SELECT 1 FROM sova_pending WHERE due<=? LIMIT 1", (clock,)
        ).fetchone():
            return None
        scope = study._scope(db, None)
        live = [sid for sid, r in scope.items() if r.get("live")]
        # Keep retries and older work from stalling a busy channel.
        if not live:
            return None
        order = "ASC" if attempts % 4 == 3 else "DESC"
        head_order = "m.sent" if options else "q.seq"
        head = db.execute(
            f"""SELECT m.sid,m.topic FROM sova_pending q
            JOIN data_message m ON m.seq=q.seq AND m.version=q.version
            WHERE q.due<=? AND m.sent>=? AND m.sid IN (SELECT value FROM json_each(?))
            ORDER BY {head_order} {order},q.seq {order} LIMIT 1""",
            (clock, since, json.dumps(live)),
        ).fetchone()
        if not head:
            return None
        sid, topic = head
        rows = repo.store._read(
            db,
            source_ids=[sid],
            operation="archive",
            limit=32 if options else 24,
            where="""m.topic IS ? AND m.sent>=? AND EXISTS
            (SELECT 1 FROM sova_pending q WHERE q.seq=m.seq AND q.due<=?)""",
            params=(topic, since, clock),
            order=f"m.sent {order},m.seq {order}" if options else f"m.seq {order}",
        )
        selected = []
        facts = []
        versions = []
        omit = study._exclusions(db)
        total = 0
        for row in sorted(rows, key=lambda row: (row["sent_at"], int(row["id"]))):
            text = clean(row["text"], 16000)
            if (
                not text
                or text in ("Опрос", "Фотография", "Документ", "Сообщение без текста")
                or study._muted(omit, text)
            ):
                db.execute(
                    "DELETE FROM sova_pending WHERE version=?", (row["version"],)
                )
                continue
            parts = [text[i : i + 1200] for i in range(0, len(text), 1200)]
            if len(facts) + len(parts) > 32 or total + len(text) > 16000:
                break
            for part in parts:
                facts.append(
                    writer.Fact(
                        role=scope[sid]["role"],
                        activity=study_ai._local(row["sent_at"]),
                        title=part,
                        kind="original",
                    )
                )
                selected.append(row)
            versions.append(row["version"])
            total += len(text)
        if not facts:
            return None
        claim = uuid4().hex
        db.executemany(
            "UPDATE sova_pending SET claim=?,attempts=attempts+1,due=? WHERE version=?",
            ((claim, clock + 90, v) for v in versions),
        )
        db.execute(
            "UPDATE sova_review SET available=?,day=?,attempts=?",
            (clock + (6 if options else 30), day, attempts + 1),
        )
        req = writer.Request(
            task="review", question="", now=study_ai._local(_iso(_now())), facts=facts
        )
        return sid, lifecycle.generation(db, sid), claim, req, selected


def _date(item, evidence):
    # A model cannot introduce a new date. Interpret only a literal date
    # found in the cited original, relative to its posting day.
    stamp = item.when.casefold()
    if not stamp or item.kind not in ("task", "schedule"):
        return None
    for m in evidence:
        text = m["text"].casefold()
        if not re.search(r"(?<!\w)" + re.escape(stamp) + r"(?!\w)", text):
            continue
        posted = datetime.fromisoformat(m["sent_at"]).astimezone(MSK)
        days, tail = calendar_query(stamp, posted)
        if not days or len(days) != 1 or tail.strip():
            continue
        day = next(iter(days))
        if day < posted.date() or day > posted.date() + timedelta(days=180):
            continue
        if (
            item.clock
            and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item.clock)
            and re.search(r"(?<!\d)" + item.clock + r"(?!\d)", text)
        ):
            return _iso(datetime.combine(day, time.fromisoformat(item.clock), MSK))
        return day.isoformat()
    return None


def _prepare(report, req, rows):
    result = []
    for item in report.items:
        if len(set(item.refs)) != len(item.refs) or max(item.refs) > len(rows):
            raise writer.Unavailable
        chosen = [rows[i - 1] for i in item.refs]
        study_ai._validate(
            item.text,
            [SimpleNamespace(fact=req.facts[i - 1]) for i in item.refs],
            req.now,
            report=True,
        )
        stamp = _date(item, chosen)
        info = {
            "title": item.text,
            "kind": item.kind,
            "deadline_at" if item.kind == "task" else "event_at": stamp,
        }
        result.append((info, chosen))
    return result


def _active(repo, db, sid, generation, claim, rows):
    if not _online(db) or lifecycle.generation(db, sid) != generation:
        return False
    scope = study._scope(db, [sid])
    expected = {m["version"] for m in rows}
    return bool(
        sid in scope
        and expected
        == {
            r[0]
            for r in db.execute(
                "SELECT version FROM sova_pending WHERE claim=?", (claim,)
            )
        }
        and study._sources(repo, db, scope, list(expected))
    )


def _refs(rows):
    return list(dict.fromkeys((m["source_id"], m["id"], m["version"]) for m in rows))


def tick(repo):
    batch = _take(repo)
    if not batch:
        return
    sid, generation, claim, req, rows = batch
    try:
        with repo.store._db() as db:
            if not _active(repo, db, sid, generation, claim, rows):
                return
        prepared = _prepare(writer.request(req), req, rows)
        with repo.store._db(True) as db:
            if not _active(repo, db, sid, generation, claim, rows):
                return
            for info, chosen in prepared:
                study_facts._insert(
                    db, "sova", _iso(_now()), info, _refs(chosen), _refs(rows)
                )
            db.execute("DELETE FROM sova_pending WHERE claim=?", (claim,))
    except (
        writer.Unavailable,
        ValueError,
        PermissionError,
        KeyError,
        lifecycle.StaleCollection,
    ):
        with repo.store._db(True) as db:
            db.execute(
                """UPDATE sova_pending SET claim=NULL,
                due=unixepoch()+min(21600,60 << min(attempts,9)) WHERE claim=?""",
                (claim,),
            )
