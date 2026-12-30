"""Проверка домашнего архива на 36 000 синтетических сообщений. Telegram и модель имитируются."""

import asyncio
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from telethon import types

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_account_sync import client, msg, user
from test_home_account import ORIGIN, approve

from assistant import answers, archive_review, study_writer
from assistant.account_sync import inventory, read_page
from assistant.api import create_app
from assistant.auth import Sessions
from assistant.home_reader import home_catalog
from assistant.local_settings import ActiveModel, Options
from assistant.settings import SettingsRepo
from assistant.store import Store
from connector.home import home_config


@contextmanager
def timed(name):
    t = time.perf_counter()
    yield
    print(name, round((time.perf_counter() - t) * 1000, 1), "ms", flush=True)


async def run(root, D, N, M):
    print(f"\nДанные: {D} диалогов в каталоге, {N} источников по {M} сообщений")
    cfg = home_config(root / "db", 42, writer_url="https://example.invalid/v1")
    opts = Options(
        step="ready",
        app="1" * 32,
        model=ActiveModel(
            url=cfg.study_proxy,
            name="benchmark",
            effort="none",
            secret="2" * 32,
            daily=300,
            background_daily=96,
            questions=True,
            digests=True,
            background="all",
        ),
    )
    cfg = replace(cfg, installation=opts)
    s = Store(cfg.db_path)
    c = home_catalog(s, 42)
    repo = SettingsRepo(s, cfg, authoritative=True)
    with TestClient(
        create_app(cfg),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
        client=("127.0.0.1", 5234),
    ) as a:
        auth = approve(c, Sessions(cfg), a)
        a.headers.update(auth)
        tg = client(
            *(user(i + 10000, username="DesignOffice" + str(i)) for i in range(D))
        )
        with timed("inventory"):
            peers = await inventory(c, tg)

        def series(endpoint, repeat=5):
            out = []
            for _ in range(repeat):
                start = time.perf_counter()
                r = a.get("/api/" + endpoint)
                r.raise_for_status()
                out.append(round(1000 * (time.perf_counter() - start), 1))
            print(
                endpoint,
                "size",
                len(r.content),
                "wire",
                int(r.headers["content-length"]),
                "median",
                statistics.median(out),
                "ms",
                "p95",
                sorted(out)[int(0.95 * (len(out) - 1))],
                flush=True,
            )
            return r.json()

        catalog = series("catalog")
        assert len(catalog) == D
        select = [
            {"dialog_id": t["id"], "selection_version": t["selection_version"]}
            for t in catalog[:N]
        ]
        with timed("batch"):
            p = a.post(
                "/api/sources/batch",
                json={"folder_title": "Проекты", "selections": select},
            )
            if p.status_code != 200:
                print(p.status_code, p.text[:250])
            p.raise_for_status()
        assert len(series("state", 3)["sources"]) == N
        ids = c.jobs()
        assert len(ids) == N
        now = datetime.now(UTC)

        def make(j, i):
            x = msg(
                i,
                ("Перламутровый " if i == 3 and j == 0 else "")
                + f"Подтвердили план проекта {j} и заявку на печать, версия {i}. Образцы будут готовы в пятницу утром.",
            )
            x.peer_id = types.PeerUser(peers[ids[j]].id)
            x.date = now - timedelta(hours=3, minutes=M - i)
            return x

        with timed("ingest synthetic pages incl. SQLite+FTS, no network/pacing"):
            for j, sid in enumerate(ids):
                for b in range(M, -1, -100):
                    tg.get_messages.return_value = [
                        make(j, i) for i in range(b, max(b - 100, 0), -1)
                    ]
                    await read_page(c, tg, peers[sid], sid)
        assert s.search("Перламутровый")
        with s._db() as db:
            total = db.execute("SELECT count(*) FROM data_message").fetchone()[0]
            print(
                "messages",
                total,
                "dir bytes",
                sum(f.stat().st_size for f in root.iterdir()),
            )
            assert total == M * N
        before = series("state", 12)
        assert sum(r["background"]["queued"] for r in before["sources"]) == total
        with (
            timed("96 background batches, synthetic empty output (no request/pacing)"),
            patch.object(
                study_writer, "request", return_value=study_writer.Report(items=[])
            ) as calls,
        ):
            for _ in range(96):
                archive_review.tick(repo)
                with s._db(True) as db:
                    db.execute("UPDATE sova_review SET available=0")
            assert calls.call_count == 96
        queued = series("state", 12)["sources"]
        processed = sum(r["background"]["complete"] for r in queued)
        assert processed == sum(len(c.args[0].facts) for c in calls.call_args_list)
        assert sum(r["background"]["queued"] for r in queued) == total - processed
        print("reviewed", processed, "queued", total - processed, flush=True)
        for word in ("Перламутровый", "печать"):
            with patch("sqlite3.connect", wraps=sqlite3.connect) as connections:
                rows = answers.search(repo, word)
                assert rows and connections.call_count < 12
                print("connections for answers.search", connections.call_count)
            hits = series("search?q=" + word, 100)
            assert hits
        with timed("reconciliation of one unchanged page per source"):
            for j, sid in enumerate(ids):
                tg.get_messages.return_value = [
                    make(j, i) for i in range(M, max(M - 100, 0), -1)
                ]
                await read_page(c, tg, peers[sid], sid)
        assert s.search("Перламутровый")
        with timed("detach"):
            c.detach()
        assert not s.search("Перламутровый")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sova-scale-") as tmp:
        asyncio.run(run(Path(tmp), 2000, 400, 90))
