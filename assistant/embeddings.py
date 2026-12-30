"""Versioned vectors. Reuse Store's snapshot and permission predicate for every page."""

import heapq
import json
import math
from array import array
from uuid import uuid4

from . import lifecycle, provider
from ._db import database

BATCH = 32


def initialize(db, provider_id):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_vector(
        version TEXT PRIMARY KEY, provider TEXT NOT NULL, vector BLOB,
        lease TEXT, expires INTEGER)""")
    # Store updates versions on narrowing, edits and disconnect. Deletions
    # include expiry, withdrawal, retention and erase, in the same transaction.
    for event, action in (("delete", "DELETE"), ("change", "UPDATE OF version")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS ai_vector_{event}
            AFTER {action} ON data_message
            BEGIN DELETE FROM ai_vector WHERE version=old.version; END""")
    if provider_id is not None:
        db.execute("DELETE FROM ai_vector WHERE provider<>?", (provider_id,))


def _page(
    repo, db, filters, delivery, *, missing=False, before=2**63 - 1, coverage=False
):
    clauses = ["m.seq<?"]
    params = [before]
    if delivery:
        clauses.append("json_extract(d.rights,'$.deliver')=1")
    for field, condition in (
        ("topic_id", "m.topic=?"),
        ("since", "m.sent>=?"),
        ("until", "substr(m.sent,1,10)<=?"),
    ):
        if filters.get(field) is not None:
            clauses.append(condition)
            params.append(filters[field])
    if coverage:
        clauses.append("""NOT EXISTS (SELECT 1 FROM ai_vector v WHERE v.version=m.version
            AND v.provider=? AND v.vector IS NOT NULL)""")
    elif missing:
        clauses.append("""NOT EXISTS (SELECT 1 FROM ai_vector v WHERE v.version=m.version
            AND v.provider=? AND (v.vector IS NOT NULL OR v.expires>unixepoch()))""")
    else:
        clauses.append("""EXISTS (SELECT 1 FROM ai_vector v WHERE v.version=m.version
            AND v.provider=? AND v.vector IS NOT NULL)""")
    params.append(repo.provider_id)
    return repo.store._read(
        db,
        operation="model",
        source_ids=filters.get("source_ids"),
        where=" AND ".join(clauses),
        params=params,
        limit=1 if coverage else (BATCH if missing else 500),
        order="m.seq" if missing else "m.seq DESC",
    )


def _check_scope(db, selection_versions):
    # The active model subset can be narrower than the owner's full selection.
    for sid, version in (selection_versions or {}).items():
        lifecycle.check_generation(db, sid, version)


def advance(repo, filters=None, delivery=False, *, selection_versions=None):
    """Claim one bounded batch. A crashed process leaves only expiring leases."""
    if not provider.enabled(repo, semantic=True):
        return 0
    token = uuid4().hex
    with repo.store._db(write=True) as db:
        rows = _page(repo, db, filters or {}, delivery, missing=True)
        _check_scope(db, selection_versions)
        if not rows:
            return 0
        inputs = []
        size = 0
        for row in rows:
            text = row["text"][:1500]
            cost = len(json.dumps(text, ensure_ascii=False).encode()) + 2
            if size + cost > provider.INPUT_LIMIT - 1024:
                break
            inputs.append(text)
            size += cost
        rows = rows[: len(inputs)]
        db.executemany(
            """INSERT OR REPLACE INTO ai_vector(version,provider,lease,expires)
            VALUES(?,?,?,unixepoch()+180)""",
            [(m["version"], repo.provider_id, token) for m in rows],
        )
    try:
        vectors = provider.embed(repo, rows, inputs, delivery)
        with repo.store._db(write=True) as db:
            if not provider.enabled(repo, semantic=True):
                return 0
            # Validate in the writer snapshot. Opening a second Store transaction
            # here could deadlock if an approval expires during the HTTP call.
            try:
                for row in rows:
                    for op in ("model", "deliver") if delivery else ("model",):
                        if (
                            repo.store._one(db, row["source_id"], row["id"], op)[
                                "version"
                            ]
                            != row["version"]
                        ):
                            return 0
            except KeyError:
                return 0
            return db.executemany(
                """UPDATE ai_vector SET vector=?,lease=NULL,expires=NULL
                WHERE version=? AND lease=?""",
                [
                    (array("f", v).tobytes(), row["version"], token)
                    for row, v in zip(rows, vectors, strict=True)
                ],
            ).rowcount
    except provider.Unavailable:
        return 0
    finally:
        with database(repo.store.path, write=True) as db:
            db.execute("DELETE FROM ai_vector WHERE lease=?", (token,))


def incomplete(repo, filters, delivery):
    with repo.store._db() as db:
        return bool(_page(repo, db, filters, delivery, coverage=True))


def nearest(repo, query, filters, limit, delivery=False, *, selection_versions=None):
    # Warm one batch even on installations where the worker has just started.
    advance(repo, filters, delivery, selection_versions=selection_versions)
    with repo.store._db() as db:
        first = _page(repo, db, filters, delivery)
        _check_scope(db, selection_versions)
    if not first:
        return []
    (target,) = provider.embed(repo, first[:1], [query], delivery, query=True)
    best = []
    with repo.store._db() as db:
        before = 2**63 - 1
        while rows := _page(repo, db, filters, delivery, before=before):
            before = rows[-1]["seq"]
            messages = {m["version"]: m for m in rows}
            for version, blob in db.execute(
                """SELECT version,vector FROM ai_vector
                WHERE provider=? AND version IN (SELECT value FROM json_each(?))""",
                (repo.provider_id, json.dumps(list(messages))),
            ):
                vector = array("f", blob)
                if len(vector) != len(target):
                    continue
                score = math.sumprod(target, vector)
                if score < 0.45:
                    continue
                row = messages[version]
                heapq.heappush(best, (score, row["seq"], row))
                if len(best) > min(limit, 500):
                    heapq.heappop(best)
    hits = [m for _, _, m in sorted(best, reverse=True)]
    if (
        not provider.enabled(repo, semantic=True)
        or not repo.store.evidence_valid(hits, "model")
        or (delivery and not repo.store.evidence_valid(hits, "deliver"))
    ):
        return []
    return hits
