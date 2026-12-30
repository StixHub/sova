"""One-time transition from a paired Sova snapshot to its own Telegram reader.

Run against a quiescent Sova database. Does not read the previous source
database, a Telegram session, bot token, or any LLM credential.
"""

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from .account_catalog import Catalog
from .archive_review import install
from .home_reader import HomeArchive, install_owner
from .settings import Id, Input, Title
from .store import Store, _iso, _now, _stamp


class Peer(Input):
    peer: int
    role: Literal["official", "discussion", "group", "seminar", "thesis"]
    subject: Annotated[str, Field(max_length=100)] = ""


class Policy(Input):
    owner: str
    since: str
    until: str
    folder: Title
    chats: dict[Id, Peer] = Field(min_length=1, max_length=100)
    retention_days: int = Field(default=90, ge=1, le=366)
    briefings: bool = False
    omit: list[Annotated[list[Title], Field(min_length=1, max_length=8)]] = Field(
        default_factory=list, max_length=64
    )


def _rights(p, peer):
    return json.dumps(
        {
            "archive": True,
            "role": peer.role,
            "subject": peer.subject,
            "since": p.since,
            "expires_at": p.until,
            "collect": False,
            "index": True,
            "deliver": True,
            "mcp": False,
            "model": False,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def transfer(store, owner, policy, confirmed_topics):
    legacy = Catalog(store, Policy.model_validate(policy), owner)
    target = Catalog(store, HomeArchive(owner=str(owner)), owner)
    now = _iso(_now())
    with store._db(True) as db:
        legacy.check(db)
        if not db.execute(
            """SELECT 1 FROM account_state s JOIN account_access a USING(singleton)
                               WHERE s.policy=? AND s.linked AND s.status='ready' AND a.valid_until>?""",
            (legacy.signature, now),
        ).fetchone():
            raise PermissionError
        install_owner(db)
        if db.execute("SELECT 1 FROM home_installation").fetchone():
            raise PermissionError
        db.execute("INSERT INTO home_installation VALUES(1,?)", (target.signature,))
        existing = {
            sid
            for (sid,) in db.execute("SELECT sid FROM account_peer WHERE NOT managed")
        }
        if set(confirmed_topics) != existing or set(legacy.policy.chats) != existing:
            raise PermissionError
        for sid, peer in legacy.policy.chats.items():
            row = db.execute("SELECT * FROM data_dialog WHERE sid=?", (sid,)).fetchone()
            key = target.key(peer.peer)
            if (
                not row
                or row["blocked"]
                or row["restoring"]
                or row["rights"] != _rights(legacy.policy, peer)
                or row["expires"] != _stamp(legacy.policy.until)
                or db.execute(
                    "SELECT 1 FROM data_dialog WHERE sid=?", (key,)
                ).fetchone()
            ):
                raise PermissionError
            # Empty topic_ids means all. Do not silently widen an old allowlist.
            allowed = confirmed_topics[sid]
            if allowed != "all":
                if not isinstance(allowed, list) or not allowed or not row["selection"]:
                    raise PermissionError
                chosen = json.loads(row["selection"])["topic_ids"]
                if not chosen or set(chosen) - set(allowed):
                    raise PermissionError
            db.execute("INSERT INTO account_alias VALUES(?,?)", (key, sid))
            db.execute("UPDATE account_peer SET managed=1 WHERE sid=?", (sid,))
            db.execute(
                "UPDATE data_generation SET token=? WHERE sid=?", (uuid4().hex, sid)
            )
        # UPDATE in place. Deleting the binding would revoke account data.
        db.execute(
            "UPDATE account_state SET policy=?,revision=?",
            (target.signature, uuid4().hex),
        )
        db.execute(
            "UPDATE study_binding SET policy=?,snapshot=?,valid_until=?",
            (target.signature, now, target.policy.until),
        )
        # The prior archive already went through historical analysis. Only
        # subsequent direct arrivals and edits enter the background queue.
        install(db, adopted=True)
        target.check(db)
    return len(existing)


def main():
    try:
        # Distinct read-only migration inputs. They are never service mounts.
        count = transfer(
            Store("/db/assistant.sqlite3"),
            int(os.environ["ASSISTANT_OWNER_ID"]),
            json.loads(Path("/migration/policy.json").read_bytes()),
            json.load(sys.stdin),
        )
    except Exception:  # noqa: BLE001 - prevent leaking peer IDs and policy contents
        raise SystemExit(
            "Перенос отменён. Проверьте владельца, доступ и темы."
        ) from None
    print("Перенесено источников", count)


if __name__ == "__main__":
    main()
