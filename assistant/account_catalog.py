"""Catalog and history transactions for a single verified Telegram owner.

The catalog stores display metadata only. An explicit, versioned selection is
required before a history page can be requested or committed. Existing imported
chats retain their narrower study permissions and one canonical identity.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from uuid import uuid4

from . import archive_rows, lifecycle
from .store import _close, _cutoff, _get, _iso, _now, _online, _stamp


class PagePlan(NamedTuple):
    generation: str
    before: int
    sweep: str
    watermark: int


class HeadRefresh(PagePlan):
    """Read the head without advancing an older scan."""


def snapshot(store):
    if store.demo:
        return None
    with store._db() as db:
        data = db.execute("SELECT * FROM account_state").fetchone()
        if not data:
            return None
        status = data["status"]
        if data["heartbeat"] < _iso(_now() - timedelta(seconds=45)) or (
            status == "ready"
            and not db.execute("SELECT 1 FROM account_access").fetchone()
        ):
            status = "offline"
        retry = (
            db.execute("SELECT retry_at FROM account_wait").fetchone()
            if status == "limited"
            else None
        )
        return {
            **({"retry_at": retry[0]} if retry and retry[0] > _iso(_now()) else {}),
            "status": status,
            "linked": bool(data["linked"]),
            "count": data["seen"],
            "updated_at": data["updated"],
            "revision": data["revision"],
        }


def _drop(db, sid):
    if _get(db, sid)["selection"]:
        _close(db, sid, "Доступ отозван")
    db.execute("DELETE FROM data_dialog WHERE sid=?", (sid,))


def _digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def source_key(owner, peer):
    return "tg_" + hashlib.sha256(f"{owner}/{peer}".encode()).hexdigest()[:28]


def policy_signature(policy):
    return hashlib.sha256(policy.model_dump_json().encode()).hexdigest()


class Catalog:
    legacy_service = True

    def __init__(self, store, policy, owner):
        self.store = store
        self.policy = policy
        self.owner = owner
        self.signature = policy_signature(policy)
        self.aliases = {}
        self.imported = {p.peer: s for s, p in policy.chats.items()}
        if (
            store.demo
            or int(policy.owner) != owner
            or owner <= 0
            or len(self.imported) != len(policy.chats)
        ):
            raise PermissionError

    def check(self, db, *, online=True):
        bound = db.execute("SELECT policy FROM study_binding").fetchone()
        if (
            not bound
            or bound[0] != self.signature
            or _stamp(self.policy.until) <= _iso(_now())
            or (online and not _online(db))
        ):
            raise PermissionError

    def attach(self):
        with self.store._db(True) as db:
            self.check(db)
            db.execute(
                """INSERT OR IGNORE INTO account_state VALUES(1,?,'idle',NULL,0,?,?,0)""",
                (self.signature, uuid4().hex, _iso(_now())),
            )
            if (
                db.execute("SELECT policy FROM account_state").fetchone()[0]
                != self.signature
            ):
                raise PermissionError

    def status(self, phase, seen=None, *, retry=None):
        with self.store._db(True) as db:
            self.check(db, online=False)
            if retry and phase == "limited":
                db.execute(
                    "INSERT OR REPLACE INTO account_wait VALUES(1,?)",
                    (_iso(datetime.fromtimestamp(retry, UTC)),),
                )
            db.execute(
                """UPDATE account_state SET status=?,heartbeat=?,seen=coalesce(?,seen),
                       linked=CASE WHEN ?='loading' THEN 1 ELSE linked END""",
                (phase, _iso(_now()), seen, phase),
            )

    def renew(self):
        with self.store._db(True) as db:
            self.check(db)
            return bool(
                db.execute(
                    "UPDATE account_access SET valid_until=?",
                    (_iso(_now() + timedelta(minutes=5)),),
                ).rowcount
            )

    def start_unlinked(self):
        self.detach()

    def detach(self):
        with self.store._db(True) as db:
            for (sid,) in db.execute(
                "SELECT sid FROM account_peer WHERE managed"
            ).fetchall():
                _drop(db, sid)
            if self.aliases:
                db.execute("DELETE FROM account_alias")
                self.aliases.clear()
            db.execute("DELETE FROM account_peer")
            db.execute("DELETE FROM account_cursor")
            db.execute("DELETE FROM account_access")
            db.execute(
                """UPDATE account_state SET status='idle',seen=0,updated=NULL,linked=0,
                revision=?,heartbeat=?""",
                (uuid4().hex, _iso(_now())),
            )

    def key(self, peer):
        return source_key(self.owner, peer)

    def exclusions(self, db):
        return set()

    def sid(self, peer):
        key = self.key(peer)
        return self.imported.get(peer) or self.aliases.get(key, key)

    def publish(self, items):
        """Install one complete traversal. Never infer revocation from a partial list."""
        with self.store._db(True) as db:
            self.check(db)
            hidden = self.exclusions(db)
            old = {r["sid"]: r for r in db.execute("SELECT * FROM account_peer")}
            current = []
            for pos, (peer, entry) in enumerate(items.items()):
                sid = self.sid(peer)
                managed = peer not in self.imported
                basic, extra, reason = entry
                if sid in hidden:
                    reason = "Служебный чат"
                    entry = (basic, extra, reason)
                existing = db.execute(
                    "SELECT * FROM data_dialog WHERE sid=?", (sid,)
                ).fetchone()
                if not managed:
                    if not existing:
                        raise PermissionError
                else:
                    if existing and (sid not in old or not old[sid]["managed"]):
                        raise PermissionError
                    topics = (
                        json.loads(existing["dialog"])["topics"]
                        if existing and extra["forum"]
                        else []
                    )
                    dialog = basic | {"id": sid, "topics": topics}
                    rights = {
                        "archive": True,
                        "live": True,
                        "role": "telegram",
                        "subject": basic["title"],
                        "since": "2013-08-14",
                        "expires_at": self.policy.until,
                        "collect": False,
                        "index": True,
                        "deliver": True,
                        "mcp": False,
                        "model": False,
                    }
                    # Keep the original bounds, roles and exact serialisation
                    # of an adopted selection. The owner source is active via
                    # account_peer, independent of the old snapshot binding.
                    keep = (
                        existing
                        and existing["selection"]
                        and self.key(peer) in self.aliases
                    )
                    encoded = (
                        existing["rights"]
                        if keep
                        else json.dumps(rights, ensure_ascii=False)
                    )
                    expires = existing["expires"] if keep else _stamp(self.policy.until)
                    if existing and existing["selection"] and reason:
                        _drop(db, sid)
                    db.execute(
                        """INSERT INTO data_dialog(sid,dialog,rights,expires,blocked) VALUES(?,?,?,?,?)
                        ON CONFLICT(sid) DO UPDATE SET dialog=excluded.dialog,rights=excluded.rights,
                        blocked=excluded.blocked,expires=excluded.expires WHERE data_dialog.dialog<>excluded.dialog OR data_dialog.expires<>excluded.expires OR
                        data_dialog.rights<>excluded.rights OR data_dialog.blocked IS NOT excluded.blocked""",
                        (
                            sid,
                            json.dumps(dialog, ensure_ascii=False),
                            encoded,
                            expires,
                            reason,
                        ),
                    )
                db.execute(
                    """INSERT INTO account_peer VALUES(?,?,?,?) ON CONFLICT(sid) DO UPDATE SET
                    position=excluded.position,extra=excluded.extra WHERE account_peer.position<>excluded.position
                    OR account_peer.extra<>excluded.extra""",
                    (sid, pos, managed, json.dumps(extra, ensure_ascii=False)),
                )
                old.pop(sid, None)
                current.append((sid, entry))
            for sid, row in old.items():
                if row["managed"]:
                    _drop(db, sid)
                else:
                    db.execute("DELETE FROM account_peer WHERE sid=?", (sid,))
            now = _iso(_now())
            db.execute(
                "INSERT OR REPLACE INTO account_access VALUES(1,?)",
                (_iso(_now() + timedelta(minutes=5)),),
            )
            db.execute(
                """UPDATE account_state SET status='ready',heartbeat=?,updated=?,seen=?,
                  revision=?,linked=1""",
                (now, now, len(items), _digest(current)),
            )

    def jobs(self):
        with self.store._db() as db:
            self.check(db)
            return [
                r[0]
                for r in db.execute(
                    """SELECT d.sid FROM data_dialog d
                JOIN account_peer p ON p.sid=d.sid JOIN data_generation g ON d.sid=g.sid
                LEFT JOIN account_cursor c ON c.sid=d.sid
                WHERE p.managed AND d.selection IS NOT NULL AND d.blocked IS NULL
                AND d.paused IS NULL AND (c.next_run IS NULL OR c.next_run<=? OR
                c.generation<>(SELECT token FROM data_generation WHERE sid='')||':'||g.token)
                ORDER BY coalesce(c.next_run,''),p.position""",
                    (_iso(_now()),),
                )
            ]

    def _active(self, db, sid, generation=None):
        self.check(db)
        lifecycle.check_generation(db, sid, generation)
        e = _get(db, sid)
        if (
            not db.execute(
                "SELECT 1 FROM account_peer WHERE sid=? AND managed", (sid,)
            ).fetchone()
            or not e["selection"]
            or e["blocked"]
            or e["paused"]
            or e["expires"] <= _iso(_now())
        ):
            raise PermissionError
        return e

    def plan(self, sid):
        with self.store._db() as db:
            e = self._active(db, sid)
            generation = lifecycle.generation(db, sid)
            r = db.execute(
                "SELECT * FROM account_cursor WHERE sid=? AND generation=?",
                (sid, generation),
            ).fetchone()
            if r and (
                r["before_id"]
                or r["sweep"] > _iso(_now())
                # The last historical page can require another tail read.
                # Preserve its boundary even across prolonged downtime.
                or (r["watermark"] and not e["complete"])
            ):
                # Alternate older pages with a fresh head when a large archive
                # is still loading. next_run == last_sync after a head read, so
                # a long round across many chats never starves the older pages.
                refresh = bool(
                    r["before_id"]
                    and e["last_sync"]
                    and r["next_run"] > e["last_sync"]
                    and e["last_sync"] <= _iso(_now() - timedelta(seconds=60))
                    and db.execute(
                        "SELECT 1 FROM account_pass WHERE sid=?", (sid,)
                    ).fetchone()
                )
                if refresh:
                    return HeadRefresh(generation, 0, r["sweep"], r["watermark"])
                return PagePlan(generation, r["before_id"], r["sweep"], r["watermark"])
            if (
                not r
                and e["complete"]
                and not e["restoring"]
                and sid in self.aliases.values()
            ):
                # Catch up the live tail before the first full reconciliation.
                mid = db.execute(
                    "SELECT coalesce(max(cast(mid AS integer)),0) FROM data_message WHERE sid=?",
                    (sid,),
                ).fetchone()[0]
                return PagePlan(generation, 0, _iso(_now() + timedelta(minutes=3)), mid)
            return PagePlan(generation, 0, _iso(_now() + timedelta(hours=12)), 0)

    def topics(self, sid, generation, topics):
        with self.store._db(True) as db:
            e = self._active(db, sid, generation)
            allowed = {t["id"] for t in topics}
            if set(json.loads(e["selection"])["topic_ids"]) - allowed:
                _close(db, sid, "Выбранная тема недоступна")
                return False
            doc = json.loads(e["dialog"])
            for removed in {t["id"] for t in doc["topics"]} - allowed:
                db.execute(
                    "DELETE FROM data_message WHERE sid=? AND topic=?", (sid, removed)
                )
            doc["topics"] = topics
            db.execute(
                "UPDATE data_dialog SET dialog=? WHERE sid=?",
                (json.dumps(doc, ensure_ascii=False), sid),
            )
            return True

    def deny(self, sid):
        with self.store._db(True) as db:
            self.check(db)
            if db.execute(
                "SELECT 1 FROM account_peer WHERE sid=? AND managed", (sid,)
            ).fetchone():
                _drop(db, sid)
                db.execute(
                    "UPDATE account_state SET revision=?,seen=max(0,seen-1)",
                    (uuid4().hex,),
                )

    def apply(self, sid, peer, plan, page, finished):
        generation, before, sweep, watermark = plan
        if self.sid(peer) != sid:
            raise PermissionError
        with self.store._db(True) as db:
            e = self._active(db, sid, generation)
            sel = json.loads(e["selection"])
            cutoff = max(sel["since"], _cutoff(db))
            ids = [raw["message_id"] for raw in page]
            if ids != sorted(set(ids), reverse=True) or (
                ids and (min(ids) <= 0 or (before and max(ids) >= before))
            ):
                raise ValueError
            # Reconcile a contiguous returned range, including removed messages.
            done = (
                finished
                or not page
                or page[-1]["sent_at"] < cutoff
                or min(ids) <= max(watermark, 1)
            )
            low = (
                0 if finished or (done and not watermark) else (min(ids) if ids else 0)
            )
            rows = {
                str(r["message_id"]): r
                for r in page
                if r["sent_at"] >= cutoff
                and (
                    not r["skip"]
                    or (r.get("empty_event") and sid in self.aliases.values())
                )
                and (not sel["topic_ids"] or str(r["topic_id"]) in sel["topic_ids"])
            }
            existing = {
                mid: fp
                for mid, fp in db.execute(
                    """SELECT mid,fingerprint FROM study_row
                WHERE sid=? AND CAST(mid AS INTEGER)>=? AND CAST(mid AS INTEGER)<?""",
                    (sid, low, before or 2**63 - 1),
                )
            }
            for mid in existing.keys() - rows.keys():
                db.execute("DELETE FROM data_message WHERE sid=? AND mid=?", (sid, mid))
            for mid, r in rows.items():
                fingerprint = _digest(r)
                if existing.get(mid) == fingerprint:
                    # Previously stored rows may lack links for short channel IDs.
                    # Keep the version, conversation history and analysis intact.
                    if r.get("permalink"):
                        archive_rows.refresh_link(db, sid, peer, r)
                else:
                    if isinstance(existing.get(mid), bytes) and archive_rows.adopt(
                        db, sid, peer, r, fingerprint
                    ):
                        continue
                    if mid in existing:
                        db.execute(
                            "DELETE FROM data_message WHERE sid=? AND mid=?", (sid, mid)
                        )
                    if not r["skip"]:
                        archive_rows.insert(db, sid, peer, r, fingerprint)
            now = _now()
            high = max(ids, default=0)
            if isinstance(plan, HeadRefresh):
                db.execute(
                    "UPDATE account_pass SET catch_up=max(catch_up,ceiling<?) WHERE sid=?",
                    (high, sid),
                )
                db.execute(
                    "UPDATE account_cursor SET next_run=? WHERE sid=?", (_iso(now), sid)
                )
                db.execute(
                    """UPDATE data_dialog SET last_sync=?, error=NULL,
                    complete=CASE WHEN (SELECT catch_up FROM account_pass WHERE sid=?) THEN 0 ELSE complete END
                    WHERE sid=?""",
                    (_iso(now), sid, sid),
                )
                return
            if not before:
                db.execute(
                    "INSERT OR REPLACE INTO account_pass VALUES (?,?,0)", (sid, high)
                )
            if done:
                # Never discard the result of a long scan just because its
                # original deadline elapsed. A delayed incremental pass still
                # needs a full reconciliation soon after the gap is closed.
                if sweep <= _iso(now):
                    delay = timedelta(minutes=3) if watermark else timedelta(hours=12)
                    sweep = _iso(now + delay)
                first = db.execute(
                    "SELECT ceiling,catch_up FROM account_pass WHERE sid=?", (sid,)
                ).fetchone()
                if first:  # Existing installations may be midway through an old scan.
                    watermark = first["ceiling"]
                else:
                    watermark = db.execute(
                        "SELECT coalesce(max(CAST(mid AS INTEGER)),0) FROM data_message WHERE sid=?",
                        (sid,),
                    ).fetchone()[0]
                db.execute("DELETE FROM account_pass WHERE sid=?", (sid,))
            caught_up = done and not (first and first["catch_up"])
            db.execute(
                """INSERT INTO account_cursor VALUES(?,?,?,?,?,?)
                ON CONFLICT(sid) DO UPDATE SET generation=excluded.generation,
                before_id=excluded.before_id,next_run=excluded.next_run,
                sweep=excluded.sweep,watermark=excluded.watermark""",
                (
                    sid,
                    generation,
                    0 if done else min(ids),
                    _iso(now + timedelta(seconds=60 if caught_up else 0)),
                    sweep,
                    watermark,
                ),
            )
            # A previously complete chat can have a gap between a new head
            # and its old watermark. Keep search available, but a full page
            # alone cannot certify this pass for questions or digests.
            db.execute(
                """UPDATE data_dialog SET error=NULL,complete=?,last_sync=?,total=NULL,
                       restoring=CASE WHEN ? THEN 0 ELSE restoring END WHERE sid=?""",
                (
                    caught_up,
                    _iso(now) if not before else e["last_sync"] or _iso(now),
                    caught_up,
                    sid,
                ),
            )
