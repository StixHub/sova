"""Bounded restartable review worker. Only the Store commits versioned results."""

import sqlite3
import time

from . import embeddings, provider
from .config import Config
from .settings import SettingsRepo
from .store import Store


def _take(repo):
    with repo.store._db(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ai_retry(
            version TEXT PRIMARY KEY, attempts INTEGER DEFAULT 0, due INTEGER)""")
        db.execute(
            "DELETE FROM ai_retry WHERE version<>'' AND NOT EXISTS (SELECT 1 FROM data_message m WHERE m.version=ai_retry.version AND m.review IS NULL)"
        )
        if db.execute(
            "SELECT 1 FROM ai_retry WHERE version='' AND due>unixepoch()"
        ).fetchone():
            return None
        rows = repo.store._read(
            db,
            operation="model",
            order="m.seq",
            limit=24,
            where="""m.review IS NULL AND NOT EXISTS (
            SELECT 1 FROM ai_retry r WHERE r.version=m.version AND r.due>unixepoch())""",
        )
        retries = {
            r[0]
            for r in db.execute(
                "SELECT version FROM ai_retry WHERE attempts>0 AND due<=unixepoch()"
            )
        }
        db.executemany(
            """INSERT INTO ai_retry(version,due) VALUES (?,unixepoch()+300)
            ON CONFLICT(version) DO UPDATE SET due=excluded.due""",
            [(m["version"],) for m in rows],
        )
        fresh = [m for m in rows if m["version"] not in retries]
        # Isolate a malformed response on retry so that the same neighbours
        # never have to wait for the problematic version again.
        return [fresh] + [[m] for m in rows if m["version"] in retries]


def _retry(repo, version):
    with repo.store._db(write=True) as db:
        db.execute(
            """INSERT INTO ai_retry VALUES(?,1,unixepoch()+60)
            ON CONFLICT(version) DO UPDATE SET attempts=attempts+1,
            due=unixepoch()+min(3600,60 << min(attempts,6))""",
            (version,),
        )


@provider.operation()
def tick(repo):
    repo.prune()
    if getattr(repo.config, "study_proxy", "") and repo.store.study_archive():
        from . import archive_review

        return archive_review.tick(repo)
    if not provider.enabled(repo):
        return
    batches = _take(repo)
    if batches is None:
        return
    rows = [m for batch in batches for m in batch]
    pending = {m["version"] for m in rows}
    try:
        embeddings.advance(repo)
        items = {v: [] for v in pending}
        remaining = {m["version"]: len(m["text"]) for m in rows}
        results = (
            result
            for batch in batches
            if batch
            for result in provider.review_batches(repo, batch)
        )
        for row, values, length in results:
            version = row["version"]
            if version not in pending:
                continue
            if values is None:
                _retry(repo, version)
                pending.remove(version)
                continue
            items[version].extend(values)
            remaining[version] -= length
            if remaining[version] == 0 and provider.enabled(repo):
                repo.store.mark_reviewed(
                    row["source_id"], row["id"], version, items[version]
                )
        if rows:
            with repo.store._db(write=True) as db:
                db.execute("DELETE FROM ai_retry WHERE version=''")
    except provider.AccessChanged:
        return
    except provider.Unavailable:
        _retry(repo, "")
    finally:
        with repo.store._db(write=True) as db:
            db.executemany(
                "DELETE FROM ai_retry WHERE version=?", [(v,) for v in pending]
            )


def main():
    config = Config.from_env()
    repo = SettingsRepo(Store(config.db_path, demo=config.demo), config)
    while True:
        try:
            tick(repo)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
        time.sleep(5)


if __name__ == "__main__":
    main()
