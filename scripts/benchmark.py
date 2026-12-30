"""Run with python -m scripts.benchmark. Local SQLite only, no model or Telegram."""

import json
import platform
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from assistant.store import Store

SOURCES = tuple(str(i) for i in range(9))


def fixture(base, start, size, burst=False):
    for i in range(start, start + size):
        sid = "0" if burst else SOURCES[i % len(SOURCES)]
        yield (
            sid,
            {
                "id": str(i),
                "topic_id": "reports",
                "author": "Ирина",
                "author_id": "7",
                "text": f"Отчёты по практике, вариант {i}",
                "link": None,
                "sent_at": (
                    base + timedelta(seconds=i if i < 35000 else i + 51400)
                ).isoformat(),
            },
        )


def prepare(store, base):
    store.set_connected(True)
    for sid in SOURCES:
        store.register(
            {
                "id": sid,
                "title": f"Группа {sid}",
                "kind": "group",
                "allowed": True,
                "topics": [{"id": "reports", "title": "Отчёты"}],
            },
            rights={
                "collect": True,
                "index": True,
                "model": True,
                "mcp": False,
                "deliver": False,
                "basis": "fixture",
                "authors": ["7"],
                "expires_at": (base + timedelta(days=7)).isoformat(),
            },
        )
        store.select(
            {
                "dialog_id": sid,
                "topic_ids": ["reports"],
                "label": "",
                "context": "",
                "since": base.date().isoformat(),
            }
        )


def run():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    with TemporaryDirectory() as root:
        return measure(Path(root) / "volume.db")


def measure(path):
    base = datetime.now(UTC) - timedelta(days=1, minutes=20)
    store = Store(path)
    prepare(store, base)
    observer = Store(path)
    expected = {}
    result = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "machine": platform.machine(),
        "sources": len(observer.sources()),
        "arrivals": [],
        "review_writes": 0,
        "review_s": 0.0,
        "max_progress_gap_s": 0.0,
        "snapshots": 0,
    }
    previous = (0, 0, 0)

    def sample():
        nonlocal previous, last
        sources = observer.sources()
        counts = tuple(
            sum(s[k] for s in sources) for k in ("loaded", "indexed", "reviewed")
        )
        assert counts != previous
        assert all(s["status"] != "ready" for s in sources)
        now = perf_counter()
        result["max_progress_gap_s"] = max(result["max_progress_gap_s"], now - last)
        result["snapshots"] += 1
        previous, last = counts, now

    def load(size, burst=False):
        batches = {sid: [] for sid in SOURCES}
        for sid, row in fixture(base, len(expected), size, burst):
            expected[sid, row["id"]] = row["text"]
            batches[sid].append(row)
        start = perf_counter()
        for sid, rows in batches.items():
            for offset in range(0, len(rows), 250):
                page = rows[offset : offset + 250]
                changed = store.ingest(sid, page)
                assert changed == len(page)
                if "first_result_s" not in result:
                    assert observer.search("ОТЧЕТ", source_ids=[sid])
                    result["first_result_s"] = perf_counter() - start
                sample()
        result["arrivals"].append(size)
        return perf_counter() - start

    def account(rows):
        for row in rows:
            saved = store.mark_reviewed(row["source_id"], row["id"], row["version"], [])
            assert saved
            result["review_writes"] += 1
        sample()

    started = last = perf_counter()
    result["history_s"] = load(35000)
    result["increment_s"] = load(350)
    start = perf_counter()
    first = store.pending(250)
    account(first)
    result["review_s"] += perf_counter() - start
    assert 0 < previous[2] < previous[0]
    result["burst_s"] = load(200, burst=True)

    old = first[0]
    sid, mid = old["source_id"], old["id"]
    original = next(fixture(base, int(mid), 1))[1]
    edit = dict(
        original, edited_at=datetime.now(UTC).isoformat(), text="Исправление срока"
    )
    changed = store.ingest(sid, [edit])
    assert changed == 1
    expected[sid, mid] = edit["text"]
    sample()
    store = Store(path)
    replay = [row for _, row in fixture(base, 35350, 200, burst=True)]
    changed = store.ingest("0", replay)
    assert changed == 0
    changed = store.ingest(sid, [original, edit])
    assert changed == 0
    assert not store.mark_reviewed(sid, mid, old["version"], [])
    assert not store.evidence_valid([old])
    assert observer.search("исправление")[0]["id"] == mid
    start = perf_counter()
    while rows := store.pending(250):
        account(rows)
    result["review_s"] += perf_counter() - start
    for sid in SOURCES:
        store.progress(sid, complete=True)
    sources = observer.sources()
    assert all(s["status"] == "ready" for s in sources)
    result["elapsed_s"] = perf_counter() - started
    with closing(sqlite3.connect(path)) as db:
        actual = {
            (s, m): text
            for s, m, text in db.execute("SELECT sid,mid,body FROM data_message")
        }
        assert actual == expected
        indexed = db.execute(
            "SELECT count(*) FROM data_message m JOIN data_fts f ON m.seq=f.rowid"
        ).fetchone()[0]
        assert indexed == db.execute("SELECT count(*) FROM data_fts").fetchone()[0]
        reviewed = db.execute("SELECT count(review) FROM data_message").fetchone()[0]
    assert previous == (len(expected), indexed, reviewed)
    result.update(loaded=len(actual), indexed=indexed, reviewed=reviewed)
    return result


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
