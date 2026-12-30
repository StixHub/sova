"""Synthetic owner archive scale regressions. No Telegram connection."""

import sqlite3
from unittest.mock import patch

import pytest
from test_account_sync import client, msg, user

from assistant import answers
from assistant.account_sync import inventory, read_page
from assistant.home_reader import home_catalog
from assistant.settings import SettingsRepo
from assistant.store import Store
from connector.home import home_config


@pytest.mark.asyncio
async def test_owner_search_connections_do_not_grow_with_400_sources(tmp_path):
    cfg = home_config(tmp_path / "db", 42)
    catalog = home_catalog(Store(cfg.db_path), 42)
    store = catalog.store
    repo = SettingsRepo(store, cfg, authoritative=True)
    tg = client(*(user(i) for i in range(77, 477)))
    peers = await inventory(catalog, tg)
    dialogs = store.catalog()
    assert len(dialogs) == 400
    with store._db(True) as db:
        for d in dialogs:
            store._select(
                db,
                {"dialog_id": d["id"], "topic_ids": [], "since": "2024-01-01"},
                generation=d["selection_version"],
            )
    sid = catalog.sid(77)
    tg.get_messages.return_value = [msg(7, "Перламутровый макет")]
    await read_page(catalog, tg, peers[sid], sid)
    with patch("sqlite3.connect", wraps=sqlite3.connect) as connections:
        hits = answers.search(repo, "Перламутровый")
    assert [row["source_id"] for row in hits] == [sid]
    assert connections.call_count < 12
    # Verifying a cited message must not load all 400 source records. Each
    # result is checked independently, including while streaming a response.
    with store._db() as db:
        materialized = []

        def counted(cursor, row):
            materialized.append(1)
            return sqlite3.Row(cursor, row)

        db.row_factory = counted
        assert store._one(db, sid, "7") == hits[0]
        assert len(materialized) < 10, len(materialized)
    assert not answers.search(repo, "Перламутровый", source_ids=[])
    assert not answers.search(repo, "Перламутровый", source_ids=[catalog.sid(78)])
    assert sid not in answers._scope(repo, None, False, model=True)
    store.action(sid, "pause")
    assert sid not in answers._scope(repo, [sid], True)
    assert answers.search(repo, "Перламутровый") == hits
    store.action(sid, "delete")
    assert not answers.search(repo, "Перламутровый")


def test_archive_reconciliation_can_seek_both_edges_of_a_page(tmp_path):
    catalog = home_catalog(Store(tmp_path / "db"), 42)
    with catalog.store._db() as db:
        plan = list(
            db.execute(
                "EXPLAIN QUERY PLAN SELECT mid,fingerprint FROM study_row "
                "WHERE sid=? AND CAST(mid AS INTEGER)>=? AND CAST(mid AS INTEGER)<?",
                ("a", 100, 200),
            )
        )
        assert any("<expr>>? AND <expr><?" in row[3] for row in plan), [
            row[3] for row in plan
        ]


@pytest.mark.asyncio
async def test_long_read_picks_up_recent_messages_without_skipping_middle_after_restart(
    tmp_path,
):
    from datetime import UTC, datetime, timedelta

    from test_account_sync import choose

    store = Store(tmp_path / "long")
    c = home_catalog(store, 42)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)
    now = datetime.now(UTC)
    messages = {i: msg(i, "Новость номер " + str(i)) for i in range(1, 481)}
    top = 300

    async def page(offset, seconds):
        tg.get_messages.return_value = [
            messages[i] for i in range(offset - 1 if offset else top, 0, -1)
        ][:100]
        with patch(
            "assistant.account_catalog._now",
            return_value=now + timedelta(seconds=seconds),
        ):
            await read_page(c, tg, peers[sid], sid)
        assert tg.get_messages.await_args.kwargs["offset_id"] == offset

    await page(0, 0)
    await page(201, 5)
    assert c.store.sources()[0]["status"] == "loading"
    top = 480
    await page(0, 70)
    assert store.message(sid, "480")
    with pytest.raises(KeyError):
        store.message(sid, "310")
    assert c.store.sources()[0]["status"] == "loading"
    c = home_catalog(Store(store.path), 42)
    # Even hours apart, the refresh itself may never starve the older cursor.
    await page(101, 135)
    assert c.store.sources()[0]["status"] == "loading"
    await page(0, 137)
    await page(381, 138)
    assert store.message(sid, "310")
    source = c.store.sources()[0]
    assert (source["loaded"], source["status"]) == (480, "ready")


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [47070, 94070])
async def test_long_restore_catches_up_before_an_overdue_sweep(tmp_path, resume):
    from datetime import UTC, datetime, timedelta

    from test_account_sync import choose

    store = Store(tmp_path / "restored")
    c = home_catalog(store, 42)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)
    with store._db(True) as db:
        db.execute("UPDATE data_dialog SET restoring=1 WHERE sid=?", (sid,))
    now = datetime.now(UTC)
    messages = {i: msg(i, "Новость номер " + str(i)) for i in range(1, 302)}

    async def page(seconds, top, offset, expected):
        tg.get_messages.return_value = [messages[i] for i in range(top, top - 100, -1)]
        with patch(
            "assistant.account_catalog._now",
            return_value=now + timedelta(seconds=seconds),
        ):
            assert c.plan(sid).watermark == expected
            await read_page(c, tg, peers[sid], sid)
        assert tg.get_messages.await_args.kwargs["offset_id"] == offset

    await page(0, 300, 0, 0)
    await page(70, 200, 201, 0)
    await page(140, 301, 0, 0)
    await page(47000, 100, 101, 0)
    c = home_catalog(Store(store.path), 42)
    with store._db() as db:
        assert db.execute(
            "SELECT restoring FROM data_dialog WHERE sid=?", (sid,)
        ).fetchone()[0]
    # Even a long offline interval cannot discard the pending catch-up.
    await page(resume, 301, 0, 300)
    source = c.store.sources()[0]
    assert (source["loaded"], source["status"]) == (301, "ready")
    assert store.message(sid, "301")
    with patch(
        "assistant.account_catalog._now",
        return_value=now + timedelta(seconds=resume + 65),
    ):
        assert c.plan(sid).watermark == 301
    with patch(
        "assistant.account_catalog._now",
        return_value=now + timedelta(seconds=resume + 44000),
    ):
        assert c.plan(sid).watermark == 0


@pytest.mark.asyncio
async def test_pace_accounts_for_time_spent_reading_one_page():
    from unittest.mock import AsyncMock

    from assistant.account_sync import pace_history

    with (
        patch("assistant.account_sync.time.monotonic", return_value=8.75),
        patch("assistant.account_sync.asyncio.sleep", new_callable=AsyncMock) as pause,
    ):
        await pace_history(8)
        assert pause.await_args.args[0] == pytest.approx(0.30)
        pause.reset_mock()
        await pace_history(7)
        assert not pause.await_args.args[0]


@pytest.mark.asyncio
async def test_common_search_keeps_global_date_order_without_sorting_every_hit(
    tmp_path,
):
    """Bound SQLite work rather than elapsed time. All 6000 rows match."""
    from datetime import UTC, datetime, timedelta

    from assistant.search import expression

    c = home_catalog(Store(tmp_path / "common"), 42)
    await inventory(c, client(*(user(i) for i in range(77, 80))))
    ids = [c.sid(i) for i in range(77, 80)]
    now = datetime.now(UTC)
    with c.store._db(True) as db:
        for sid in ids:
            c.store._select(
                db,
                {"dialog_id": sid, "topic_ids": [], "since": "2024-01-01"},
                generation=None,
            )
        # The newest messages arrive first, timestamps tie across chats.
        db.executemany(
            "INSERT INTO data_message(sid,mid,sent,body,version) VALUES(?,?,?,?,?)",
            (
                (
                    sid,
                    str(i),
                    (now - timedelta(minutes=i)).isoformat(),
                    "заказ",
                    sid + str(i),
                )
                for i in range(2000)
                for sid in ids
            ),
        )
        db.execute(
            "INSERT INTO data_fts(rowid,words) SELECT seq,body FROM data_message"
        )

    for scope in (ids, ids[1:], ids[:1]):
        with c.store._db() as db:
            work = []
            db.set_progress_handler(lambda work=work: work.append(1) or 0, 1000)
            rows = c.store._read(
                db, source_ids=scope, limit=30, match=expression("заказ", False)
            )
        assert [(row["source_id"], row["id"]) for row in rows] == [
            (sid, str(i)) for i in range(30 // len(scope)) for sid in reversed(scope)
        ]
        assert len(work) < 70, len(work)


@pytest.mark.asyncio
async def test_owner_catalog_and_state_poll_minimize_wire_bytes_without_caching(
    tmp_path,
):
    from dataclasses import replace

    from fastapi.testclient import TestClient
    from test_home_account import ORIGIN, approve

    from assistant.api import create_app
    from assistant.auth import Sessions
    from assistant.local_settings import Options

    cfg = replace(
        home_config(tmp_path / "home", 42),
        installation=Options(app="a" * 32, step="ready"),
    )
    c = home_catalog(Store(cfg.db_path), 42, first_owner=True)
    with TestClient(
        create_app(cfg),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
        client=("127.0.0.1", 5234),
    ) as api:
        auth = approve(c, Sessions(cfg), api)
        api.headers.update(auth)
        await inventory(c, client(*(user(i) for i in range(77, 177))))
        with c.store._db(True) as db:
            for d in c.store.catalog():
                c.store._select(
                    db,
                    {"dialog_id": d["id"], "topic_ids": [], "since": "2024-01-01"},
                    generation=d["selection_version"],
                )
        for path in ("/api/catalog", "/api/state"):
            data = api.get(path, headers={"Accept-Encoding": "gzip, deflate, br"})
            assert data.status_code == 200
            assert data.headers.get("content-encoding") == "gzip"
            assert int(data.headers["content-length"]) < len(data.content) // 2
            assert "no-store" in data.headers["cache-control"]
            assert "Accept-Encoding" in data.headers["vary"]
            for encoding in ("identity", "gzip;q=0, identity"):
                other = api.get(path, headers={"Accept-Encoding": encoding})
                assert "content-encoding" not in other.headers
                if path.endswith("state"):
                    before, after = data.json()["sources"], other.json()["sources"]
                    for row in before + after:
                        # The rolling retention horizon advances on each read.
                        row.pop("retention_since")
                    assert before == after
                else:
                    assert data.json() == other.json()


@pytest.mark.asyncio
async def test_incremental_burst_is_partial_until_the_gap_is_closed_across_restart(
    tmp_path,
):
    from test_account_sync import choose

    from assistant import home_schedule

    cfg = home_config(tmp_path / "burst", 42)
    c = home_catalog(Store(cfg.db_path), 42)
    repo = SettingsRepo(c.store, cfg)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(c, tg)
    sid = choose(c)
    schedule = {"source_ids": [sid], "delivery": "local"}

    async def apply(high, low):
        tg.get_messages.return_value = [
            msg(i, "Макет " + str(i)) for i in range(high, low - 1, -1)
        ]
        await read_page(c, tg, peers[sid], sid)

    def verify(expected, count):
        status = c.store.sources()[0]
        assert status["status"] == ("loading" if expected else "ready")
        assert status["indexed"] == count
        with c.store._db() as db:
            assert home_schedule.scope(db, schedule)[1] is expected
        answer = answers.ask(repo, "/search Макет", [sid])
        assert answer["sources"] and answer["partial"] is expected

    await apply(5, 1)
    verify(False, 5)
    await apply(255, 156)
    verify(True, 105)
    c = home_catalog(Store(cfg.db_path), 42)
    assert c.plan(sid).before == 156
    await apply(155, 56)
    verify(True, 205)
    await apply(55, 1)
    verify(False, 255)
