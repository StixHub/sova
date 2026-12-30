"""One owner per personal Store. Only Telegram reads cross the Feed boundary."""

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime

from assistant import lifecycle
from assistant.store import _close, _cutoff, _stamp


def verify_owner(user, owner):
    if not user or user.bot or user.id != owner:
        raise PermissionError(
            "Аккаунт не совпадает с владельцем. Отзовите вход в Telegram."
        )


async def authorize(client, owner, display):
    # Other processes use Collector only for local identity and cursor checks.
    # Import the Telegram SDK solely for the live account adapter.
    from telethon import errors

    try:
        qr = await client.qr_login()
        display(qr.url)
        verify_owner(await qr.wait(), owner)
    except errors.SessionPasswordNeededError:
        raise PermissionError(
            "Вход с 2FA пока недоступен. Не отключайте защиту."
        ) from None
    except TimeoutError:
        raise PermissionError("Срок QR истёк. Начните вход заново.") from None


def _message_link(channel_id, topic, message_id):
    parts = (
        (channel_id, message_id) if topic is None else (channel_id, topic, message_id)
    )
    if not all(re.fullmatch(r"[1-9][0-9]{0,19}", str(part)) for part in parts):
        return None
    return "https://t.me/c/" + "/".join(map(str, parts))


def normalize(message, channel_id, *, forum=False):
    from telethon import types

    reply = message.reply_to
    service = isinstance(message, types.MessageService)
    topic = 1 if forum and not service else None
    if not service and reply and getattr(reply, "forum_topic", False):
        topic = reply.reply_to_top_id or reply.reply_to_msg_id
    sender = getattr(message, "sender", None)
    name = " ".join(
        filter(
            None,
            (getattr(sender, "first_name", None), getattr(sender, "last_name", None)),
        )
    )
    return {
        "id": str(message.id),
        "service": service,
        "topic_id": str(topic) if topic else None,
        "author": name or str(message.sender_id),
        "author_id": str(message.sender_id),
        "text": message.message or "",
        "sent_at": message.date.isoformat(),
        "edited_at": message.edit_date.isoformat() if message.edit_date else None,
        "link": _message_link(channel_id, topic, message.id),
        "deleted": False,
    }


def approved(rule):
    return (
        rule
        and rule["collect"] is True
        and rule["basis"].strip()
        and rule["authors"]
        and datetime.fromisoformat(rule["expires_at"]) > datetime.now(UTC)
    )


class IncompleteHistory(ValueError):
    """The transport cannot certify the returned range."""


class PendingRepair(Exception):
    """An edit arrived between the last check and checkpoint completion."""


class Collector:
    def __init__(self, store, feed, rules):
        if store.demo:
            raise PermissionError("Нужен отдельный личный экземпляр.")
        self.store, self.feed, self.rules = store, feed, rules
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            self.persisted = bool(
                db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='data_message'"
                ).fetchone()
            )
            db.execute("""CREATE TABLE IF NOT EXISTS collector_cursor(
                sid TEXT PRIMARY KEY, scope TEXT, high INTEGER, edge INTEGER, floor INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_pending(
                sid TEXT, mid INTEGER, PRIMARY KEY(sid,mid))""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_latest(
                sid TEXT PRIMARY KEY, scope TEXT, high INTEGER, deep REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS collector_seen(
                sid TEXT, mid INTEGER, PRIMARY KEY(sid,mid))""")

            for table, field in (
                ("collector_pending", "generation"),
                ("collector_cursor", "phase"),
                ("collector_cursor", "deep"),
            ):
                if field not in {
                    r[1] for r in db.execute(f"PRAGMA table_info({table})")
                }:
                    db.execute(
                        f"ALTER TABLE {table} ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0"
                    )
            if self.persisted:
                lifecycle.install_approval_tracking(db)
            self.validate = lambda: None

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.store.path, timeout=10)) as db, db:
            yield db

    def _guard(self, source):
        return {"generation": source["generation"]} if self.persisted else {}

    @contextmanager
    def _write(self, source):
        if not self.persisted:
            with self.db() as db:
                yield db
            return
        with self.store._db(write=True) as db:
            lifecycle.check_generation(db, source["id"], source["generation"])
            yield db

    def bind_owner(self, owner):
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS collector_owner(singleton INTEGER PRIMARY KEY, uid TEXT)"
            )
            db.execute("INSERT OR IGNORE INTO collector_owner VALUES(1,?)", (owner,))
            if (
                db.execute(
                    "SELECT uid FROM collector_owner WHERE singleton=1"
                ).fetchone()[0]
                != owner
            ):
                raise PermissionError("База привязана к другому владельцу.")

    def cleanup(self):
        keep = (
            {s["id"] for s in self.store.sources() if s["status"] != "blocked"}
            if self.store.connected()
            else set()
        )
        with self.db() as db:
            known = {
                sid
                for (sid,) in db.execute(
                    "SELECT sid FROM collector_cursor UNION SELECT sid FROM collector_seen UNION SELECT sid FROM collector_latest UNION SELECT sid FROM collector_pending"
                )
            }
        for sid in known - keep:
            self.forget(sid)

    def forget(self, sid, source=None):
        with self._write(source) if source else self.db() as db:
            db.execute("DELETE FROM collector_cursor WHERE sid=?", (sid,))
            db.execute("DELETE FROM collector_seen WHERE sid=?", (sid,))
            db.execute("DELETE FROM collector_latest WHERE sid=?", (sid,))
            db.execute("DELETE FROM collector_pending WHERE sid=?", (sid,))

    def changed(self, sid, ids):
        # Event bodies are untrusted. Persist only hints for previously selected IDs.
        with self.db() as db:
            db.executemany(
                """INSERT INTO collector_pending(sid,mid)
                SELECT sid,mid FROM collector_seen WHERE sid=? AND mid=?
                ON CONFLICT(sid,mid) DO UPDATE SET generation=generation+1""",
                [(sid, mid) for mid in ids],
            )

    def deny(self, sid, approval, reason):
        """Apply a remote denial to the same approval, even after a local pause."""
        if not self.persisted:
            self.store.block(sid, reason)
            self.forget(sid)
            return
        with self.store._db(write=True) as db:
            if approval is not None and lifecycle.approval(db, sid) == approval:
                _close(db, sid, reason)

    async def _page(self, source, before, minimum, cutoff):
        # Validate remote evidence before the stale-write guard drops the page.
        # Neither an edit to local settings nor an excluded topic masks a denial.
        sid = source["id"]
        authors = set(self.rules[sid]["authors"])
        rows = await self.feed.page(sid, before, minimum)
        for row in rows:
            if row.get("service") or _stamp(row["sent_at"]) < cutoff:
                continue
            author = row.get("author_id")
            if not isinstance(author, str) or not author or author not in authors:
                raise PermissionError
        return rows

    async def repair(self, source):
        sid = source["id"]
        with self.db() as db:
            pending = db.execute(
                "SELECT mid,generation FROM collector_pending WHERE sid=? LIMIT 11",
                (sid,),
            ).fetchall()
        for mid, generation in pending[:10]:
            if not self.active(source):
                return False
            rows = await self._page(source, mid + 1, mid - 1, self.horizon(source)[0])
            if not self.active(source):
                return False
            if rows and (len(rows) != 1 or int(rows[0]["id"]) != mid):
                raise IncompleteHistory
            self.apply(source, rows, mid + 1, mid)
            with self._write(source) as db:
                db.execute(
                    "DELETE FROM collector_pending WHERE sid=? AND mid=? AND generation=?",
                    (sid, mid, generation),
                )
        return len(pending) <= 10

    def active(self, source):
        self.validate()
        sid = source["id"]
        rule = self.rules.get(sid)
        if not approved(rule) or date.fromisoformat(
            source["since"]
        ) < date.fromisoformat(rule["since"]):
            self.store.block(
                sid,
                "Нет подтверждённого разрешения на выбранный период.",
                **self._guard(source),
            )
            return False
        if not self.store.allowed(sid, "collect"):
            return False
        if self.persisted:
            # Do not compute every source's review and vector counts on each page.
            with self.store._db() as db:
                lifecycle.check_generation(db, sid, source["generation"])
                row = db.execute(
                    "SELECT selection,last_sync FROM data_dialog WHERE sid=?", (sid,)
                ).fetchone()
            if not row or not row[0] or row[1] != source["last_sync"]:
                return False
            selection = json.loads(row[0])
            return (
                selection["topic_ids"] == source["topic_ids"]
                and selection["since"] == source["since"]
            )
        return self.store.connected() and any(
            s["id"] == sid
            and s["status"] not in ("blocked", "paused")
            and s["topic_ids"] == source["topic_ids"]
            and s["since"] == source["since"]
            for s in self.store.sources()
        )

    async def check_members(self, sid):
        if await self.feed.roster(sid) != set(self.rules[sid]["authors"]):
            raise PermissionError("Не удалось подтвердить состав группы.")

    async def sync(self, source, *, page_budget=32) -> bool:
        """True means this source needs another turn in the current round."""
        try:
            return await self._turn(source, page_budget)
        except lifecycle.StaleCollection:
            # Local lifecycle changes invalidate this turn without revoking access.
            return False
        except PendingRepair:
            return True

    async def _turn(self, source, page_budget):
        from telethon import errors

        if not 1 <= page_budget <= 32:
            raise ValueError("Недопустимый размер пакета.")
        sid = source["id"]
        if source["status"] == "blocked":
            self.forget(sid, source)
            return False
        approval = None
        if self.persisted:
            with self.store._db() as db:
                lifecycle.check_generation(db, sid, source["generation"])
                approval = lifecycle.approval(db, sid)
        try:
            if source["status"] == "paused":
                if self.store.connected() and approved(self.rules.get(sid)):
                    await self.check_members(sid)
                return False
            if not self.active(source):
                return False
            self.store.progress(sid, complete=False, **self._guard(source))
            await self.check_members(sid)
            return await self.scan(source, page_budget=page_budget)
        except IncompleteHistory:
            self.store.progress(
                sid,
                complete=False,
                error="История неполная. Повторим сверку.",
                **self._guard(source),
            )
        except (
            PermissionError,
            errors.ChannelPrivateError,
            errors.ChannelInvalidError,
            errors.ChatAdminRequiredError,
            errors.UserNotParticipantError,
        ):
            self.deny(
                sid, approval, "Доступ, автор или состав группы требуют проверки."
            )

        return False

    def horizon(self, source):
        if not self.persisted:
            return source["since"], None
        with self.store._db() as db:
            return max(source["since"], _cutoff(db)), lifecycle.retention(db)

    def seed(self, sid, source):
        # Store can retain messages across a disconnect while tracking is reset.
        # SQLite copies IDs locally without materializing the archive in Python.
        if self.persisted:
            with self._write(source) as db:
                db.execute(
                    """INSERT OR IGNORE INTO collector_seen(sid,mid)
                    SELECT sid,CAST(mid AS INTEGER) FROM data_message WHERE sid=?""",
                    (sid,),
                )

    async def scan(self, source, *, page_budget=32):
        sid = source["id"]
        cutoff, days = self.horizon(source)
        scope = json.dumps(
            [source["since"], source["topic_ids"], days, source.get("generation")]
        )
        with self.db() as db:
            state = db.execute(
                "SELECT scope,high,edge,floor,phase,deep FROM collector_cursor WHERE sid=?",
                (sid,),
            ).fetchone()
            latest = db.execute(
                "SELECT scope,high,deep FROM collector_latest WHERE sid=?", (sid,)
            ).fetchone()
        if (state and state[0] != scope) or (latest and latest[0] != scope):
            self.forget(sid, source)
            state = latest = None
        if state:
            high, edge, floor, phase, deep = state[1:]
        else:
            high = latest[1] if latest else 0
            deep = (
                not latest
                or time.time() - latest[2] >= 86400
                or (
                    "last_sync" in source
                    and (
                        not source["last_sync"]
                        or source["status"] in ("loading", "error")
                    )
                )
            )
            if deep:
                self.seed(sid, source)
            edge, floor, phase = 0, 0 if deep else max(0, high - 300), 0
            # Store resets this row on resume, deletion and retention expansion.
            # An in-flight page must never recreate an invalidated checkpoint.
            with self._write(source) as db:
                db.execute(
                    """INSERT INTO collector_cursor
                    (sid,scope,high,edge,floor,phase,deep) VALUES(?,?,?,?,?,?,?)""",
                    (sid, scope, high, edge, floor, phase, deep),
                )
        # First descend the snapshot, then make exactly one catch-up pass.
        # Newer arrivals beyond the second captured head belong to the next cycle.
        for n in range(page_budget):
            if n and n % 10 == 0:
                await self.check_members(sid)
            if not self.active(source):
                return False
            if phase == 2:
                break
            rows = await self._page(source, edge, floor, cutoff)
            if not self.active(source):
                return False
            cutoff, current_days = self.horizon(source)
            if current_days != days:
                return True
            if rows:
                ids = [int(r["id"]) for r in rows]
                if (
                    ids != sorted(set(ids), reverse=True)
                    or ids[-1] <= floor
                    or (edge and ids[0] >= edge)
                ):
                    raise IncompleteHistory
                high = max(high, ids[0])
                self.apply(source, rows, edge, ids[-1], cutoff)
                edge = ids[-1]
            if not rows or _stamp(rows[-1]["sent_at"]) < cutoff:
                self.apply(source, [], edge, floor + 1, cutoff)
                phase = 2 if phase or high == floor else 1
                floor, edge = high, 0
            # Store commits first. A crash in this gap replays an idempotent batch.
            with self._write(source) as db:
                if not db.execute(
                    """UPDATE collector_cursor SET high=?,edge=?,floor=?,phase=?
                    WHERE sid=? AND scope=?""",
                    (high, edge, floor, phase, sid, scope),
                ).rowcount:
                    return True
            self.store.progress(sid, complete=False, **self._guard(source))
            if phase == 2:
                break
        if phase != 2 or not await self.repair(source):
            return True
        await self.check_members(sid)
        if not self.active(source):
            return False
        if self.horizon(source)[1] != days:
            return True

        def finish(db):
            # Executed under the same BEGIN IMMEDIATE as restoration and ready status.
            if db.execute(
                "SELECT 1 FROM collector_pending WHERE sid=? LIMIT 1", (sid,)
            ).fetchone():
                raise PendingRepair
            if not db.execute(
                "DELETE FROM collector_cursor WHERE sid=? AND scope=?", (sid, scope)
            ).rowcount:
                raise lifecycle.StaleCollection
            db.execute(
                "INSERT OR REPLACE INTO collector_latest VALUES(?,?,?,?)",
                (sid, scope, high, time.time() if deep else latest[2]),
            )

        if self.persisted:
            self.store.progress(
                sid, complete=True, checkpoint=finish, **self._guard(source)
            )
        else:
            with self.db() as db:
                finish(db)
            self.store.progress(sid, complete=True)
        return False

    def apply(self, source, rows, edge, bottom, cutoff=None):
        sid = source["id"]
        cutoff = cutoff or self.horizon(source)[0]
        topics = source["topic_ids"]
        batch = []
        permitted = {}
        for row in rows:
            if row.get("service") or _stamp(row["sent_at"]) < cutoff:
                continue
            if row.get("author_id") not in self.rules[sid]["authors"]:
                raise PermissionError
            topic = row["topic_id"]
            if topics and topic not in topics:
                continue
            if topic not in permitted:
                permitted[topic] = self.store.allowed(sid, "collect", topic)
            if permitted[topic]:
                batch.append(row)
        present = {int(r["id"]) for r in batch}
        if batch:
            self.store.ingest(sid, batch, **self._guard(source))
        # A large deletion can span many thousands of retained IDs.
        while True:
            with self.db() as db:
                known = db.execute(
                    """SELECT mid FROM collector_seen WHERE sid=? AND mid>=? AND mid<?
                    ORDER BY mid LIMIT 500""",
                    (sid, bottom, edge or 2**63 - 1),
                ).fetchall()
            missing = [i for (i,) in known if i not in present]
            if missing:
                self.store.ingest(
                    sid,
                    [{"id": str(i), "deleted": True, "text": ""} for i in missing],
                    **self._guard(source),
                )
                if not self.persisted:
                    with self.db() as db:
                        db.executemany(
                            "DELETE FROM collector_seen WHERE sid=? AND mid=?",
                            [(sid, i) for i in missing],
                        )
            if len(known) < 500:
                break
            bottom = known[-1][0] + 1
        if not self.persisted:
            with self.db() as db:
                db.executemany(
                    "INSERT OR IGNORE INTO collector_seen VALUES(?,?)",
                    [(sid, i) for i in present],
                )
