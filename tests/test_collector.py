import asyncio
from types import SimpleNamespace as Obj

import pytest
from telethon import errors

from assistant.collector import Collector, authorize, normalize


class Store:
    demo = False

    def __init__(self, path):
        self.path = path
        self.enabled = True
        self.data = {}
        self.source = {
            "id": "-1000000000007",
            "since": "2026-01-01",
            "topic_ids": ["8"],
            "status": "loading",
        }
        self.done = False
        self.blocked = None
        self.writes = []

    def sources(self):
        return [self.source]

    def connected(self):
        return self.enabled

    def allowed(self, sid, op, topic_id=None):
        return self.enabled and not self.blocked and topic_id in (None, "8")

    def ingest(self, sid, rows):
        assert self.allowed(sid, "collect")
        for row in rows:
            self.writes.append(row["text"])
            if row["deleted"]:
                self.data.pop(row["id"], None)
            else:
                self.data[row["id"]] = row
        return len(rows)

    def progress(self, sid, *, complete, **kwargs):
        self.done = complete

    def block(self, sid, reason):
        self.blocked = reason


def row(i, text="ok", topic="8"):
    return {
        "id": str(i),
        "topic_id": topic,
        "author": "A",
        "author_id": "11",
        "text": text,
        "sent_at": "2026-02-01T00:00:00+00:00",
        "link": None,
        "deleted": False,
    }


class Feed:
    def __init__(self):
        self.rows = {i: row(i) for i in range(1, 251)}
        self.calls = []
        self.members = {"11"}

    async def roster(self, sid):
        return self.members

    async def page(self, sid, before, minimum):
        self.calls.append((before, minimum))
        return [
            self.rows[i]
            for i in sorted(self.rows, reverse=True)
            if minimum < i and (not before or i < before)
        ][:100]


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path / "test.db")
    feed = Feed()
    rule = {
        "authors": ["11"],
        "since": "2026-01-01",
        "collect": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "basis": "test",
    }
    return store, feed, {store.source["id"]: rule}


def sync(setup):
    asyncio.run(Collector(*setup).sync(setup[0].source))


def test_live_during_cursor_resume(setup):
    store, feed, _ = setup
    page = feed.page

    async def crash(*args):
        if feed.calls:
            raise OSError
        return await page(*args)

    feed.page = crash
    with pytest.raises(OSError):
        sync(setup)
    assert len(store.data) == 100 and not store.done
    feed.rows.update({i: row(i) for i in range(251, 451)})
    feed.page = page
    sync(setup)
    assert feed.calls[1][0] == 151
    assert len(store.data) == len(store.writes) == 450 and store.done


def test_revoked_scope(setup):
    store, feed, _ = setup
    page = feed.page

    async def revoke(*args):
        store.enabled = False
        return await page(*args)

    feed.page = revoke
    sync(setup)
    assert not store.writes and not store.done


def test_exclusions_edits_deletions(setup):
    store, feed, _ = setup
    feed.rows[249] = row(249, "excluded", "99")
    feed.rows[250] = row(250, "excluded", None)
    sync(setup)
    assert "excluded" not in store.writes
    feed.rows[5] = row(5, "updated")
    del feed.rows[21]
    sync(setup)
    assert store.data["5"]["text"] == "updated" and "21" not in store.data


@pytest.mark.parametrize("reason", ["roster", "access", "expired", "period", "paused"])
def test_permissions(setup, reason):
    store, feed, rules = setup
    if reason == "roster":
        feed.members.add("12")
    elif reason == "access":
        feed.members.clear()
    elif reason == "expired":
        rules[store.source["id"]]["expires_at"] = "2020-01-01T00:00:00Z"
    elif reason == "period":
        store.source["since"] = "2025-01-01"
    else:
        store.source["status"] = "paused"
    sync(setup)
    assert not feed.calls
    assert bool(store.blocked) == (reason != "paused")


@pytest.mark.parametrize(
    "error",
    [errors.SessionPasswordNeededError(None), TimeoutError(), asyncio.CancelledError()],
)
def test_qr_failure(error):
    async def wait():
        raise error

    async def login():
        return Obj(url="dummy", wait=wait)

    with pytest.raises((PermissionError, asyncio.CancelledError)):
        asyncio.run(authorize(Obj(qr_login=login), 11, lambda url: None))


def test_other_owner():
    async def wait():
        return Obj(id=99, bot=False)

    async def login():
        return Obj(url="dummy", wait=wait)

    with pytest.raises(PermissionError):
        asyncio.run(authorize(Obj(qr_login=login), 11, lambda url: None))


def test_topic_root():
    from datetime import UTC, datetime

    message = Obj(
        id=33,
        date=datetime.now(UTC),
        sender_id=11,
        message="text",
        reply_to=Obj(forum_topic=True, reply_to_top_id=8, reply_to_msg_id=32),
        edit_date=None,
    )
    assert normalize(message, 7)["topic_id"] == "8"


def test_unknown_author_blocks(setup):
    store, feed, _ = setup
    feed.rows[249]["author_id"] = "999"
    sync(setup)
    assert store.blocked and not store.writes


def test_private_rules(tmp_path):
    import json

    from assistant.collector.telegram import read_rules

    path = tmp_path / "pilot.json"
    valid = {
        "authors": ["11"],
        "since": "2026-01-01",
        "collect": True,
        "index": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "basis": "test",
        "model": False,
        "deliver": False,
        "mcp": False,
    }
    for bad in (
        {"collect": 1},
        {"authors": []},
        {"basis": ""},
        {"since": None},
        {"topic_ids": ["8"]},
    ):
        path.write_text(json.dumps({"-1000000000007": valid | bad}))
        with pytest.raises(ValueError):
            read_rules(path)
    path.write_text(json.dumps({"-1000000000007": valid}))
    assert read_rules(path)["-1000000000007"] == valid


def test_metadata_limited_to_approved_groups(setup):
    from datetime import UTC, datetime

    from telethon.types import Channel

    from assistant.collector.telegram import Feed as TelegramFeed

    class Client:
        async def get_dialogs(self, limit):
            assert limit == 100
            return [
                Obj(
                    entity=Channel(
                        id=i,
                        title="group",
                        photo=None,
                        date=datetime.now(UTC),
                        megagroup=True,
                        access_hash=42,
                    )
                )
                for i in [7, 8]
            ] + [Obj(entity=None)]

    catalog = asyncio.run(TelegramFeed(Client(), 11).catalog(setup[2]))
    assert list(catalog) == ["-1000000000007"]


def test_session_directory(tmp_path):
    from assistant.collector.__main__ import private_session

    tmp_path.chmod(0o755)
    with pytest.raises(PermissionError):
        private_session(tmp_path, tmp_path.parent / "data" / "db")
    tmp_path.chmod(0o700)
    with pytest.raises(PermissionError):
        private_session(tmp_path, tmp_path / "db")


def test_real_store_scope_and_reapproval(setup):
    from assistant.collector.__main__ import refresh
    from assistant.store import Store as RealStore

    fake, feed, rules = setup
    sid = fake.source["id"]
    rules[sid].update(index=True, model=False, deliver=False, mcp=False)
    store = RealStore(fake.path)
    store.set_connected(True)

    async def catalog(_):
        return {
            sid: {
                "id": sid,
                "allowed": True,
                "title": "group",
                "reason": None,
                "kind": "group",
                "topics": [{"id": "8", "title": "topic"}],
            }
        }

    feed.catalog = catalog
    collector = Collector(store, feed, rules)
    asyncio.run(refresh(collector))
    store.select({"dialog_id": sid, "since": "2026-01-01", "topic_ids": ["8"]})
    feed.rows[2] = row(2, "forbidden", "99")
    asyncio.run(collector.sync(store.sources()[0]))
    assert store.sources()[0]["loaded"] == 249
    assert b"forbidden" not in fake.path.read_bytes()
    store.block(sid, "withdrawn")
    asyncio.run(refresh(collector))
    assert not store.allowed(sid, "read")
    store.erase()
    collector.cleanup()
    with collector.db() as db:
        assert not db.execute("SELECT * FROM collector_seen").fetchall()


def test_repeated_full_refresh(setup):
    store, feed, _ = setup
    sync(setup)
    feed.rows[251] = row(251)
    sync(setup)
    assert len(store.data) == 251


def test_qr_accepted_once():
    seen = []

    async def wait():
        return Obj(id=11, bot=False)

    async def login():
        return Obj(url="dummy", wait=wait)

    asyncio.run(authorize(Obj(qr_login=login), 11, seen.append))
    assert seen == ["dummy"]


def test_database_owner_binding(setup):
    collector = Collector(*setup)
    collector.bind_owner("11")
    Collector(*setup).bind_owner("11")
    with pytest.raises(PermissionError):
        Collector(*setup).bind_owner("22")


def test_lost_telegram_access(setup):
    store, feed, _ = setup

    async def lost(*args):
        raise errors.ChannelPrivateError(None)

    feed.page = lost
    sync(setup)
    assert store.blocked and not store.writes


def test_private_session_purge(tmp_path):
    from assistant.collector.__main__ import remove_session

    path = tmp_path / "synthetic.session"
    for suffix in ("", "-journal", "-wal", "-shm"):
        (tmp_path / (path.name + suffix)).touch()
    remove_session(path)
    assert list(tmp_path.iterdir()) == []


def test_throttle_respects_flood_wait(tmp_path, monkeypatch):
    from assistant.collector import __main__ as cli
    from assistant.store import Store as RealStore

    class FakeSession:
        def __init__(self, path):
            pass

        def close(self):
            pass

    class Client:
        attempts = 0

        def __init__(self, *args, **kwargs):
            assert kwargs["flood_sleep_threshold"] == kwargs["request_retries"] == 0

        async def connect(self):
            Client.attempts += 1
            raise errors.FloodWaitError(None, capture=60)

        async def disconnect(self):
            pass

    monkeypatch.setattr(cli, "TelegramClient", Client)
    monkeypatch.setattr(cli, "SQLiteSession", FakeSession)
    monkeypatch.setenv("ASSISTANT_API_ID", "1")
    monkeypatch.setenv("ASSISTANT_API_HASH", "fake")
    store = RealStore(tmp_path / "store.db")
    store.set_connected(True)
    session = tmp_path / "test.session"
    session.touch()
    args = Obj(command="run")
    with pytest.raises(errors.FloodWaitError):
        asyncio.run(cli.run(None, store, session, args))
    with pytest.raises(PermissionError):
        asyncio.run(cli.run(None, store, session, args))
    assert Client.attempts == 1
    store.set_connected(False)
    with pytest.raises(PermissionError):
        asyncio.run(cli.run(None, store, session, args))
    assert not session.exists()


def test_incremental_after_restart_and_deep_repair(setup):
    store, feed, _ = setup
    feed.rows.update({i: row(i) for i in range(251, 2501)})
    sync(setup)
    feed.calls.clear()
    del feed.rows[3]
    del feed.rows[2498]
    feed.rows[2] = row(2, "edited")
    feed.rows[2501] = row(2501)
    sync(setup)
    assert len(feed.calls) <= 6 and feed.calls[0][1] > 0
    assert "2501" in store.data and "2498" not in store.data
    with Collector(*setup).db() as db:
        db.execute("UPDATE collector_latest SET deep=0")
    sync(setup)
    assert "3" not in store.data and store.data["2"]["text"] == "edited"


def test_pause_resume_catches_large_burst(setup):
    store, feed, _ = setup
    sync(setup)
    feed.calls.clear()
    store.source["status"] = "paused"
    feed.rows.update({i: row(i) for i in range(251, 1001)})
    sync(setup)
    assert not feed.calls
    store.source["status"] = "loading"
    sync(setup)
    assert len(store.data) == 1000 and store.done


def test_incomplete_sync_stays_pending(setup):
    from assistant.collector import IncompleteHistory

    store, feed, _ = setup
    original = feed.page

    async def incomplete(*args):
        if feed.calls:
            raise IncompleteHistory
        return await original(*args)

    feed.page = incomplete
    sync(setup)
    assert not store.done and len(store.data) == 100
    feed.page = original
    sync(setup)
    assert store.done and len(store.data) == 250


def test_old_event_rechecks_only_known_message(setup):
    store, feed, _ = setup
    feed.rows.update({i: row(i) for i in range(251, 1001)})
    sync(setup)
    feed.calls.clear()
    collector = Collector(*setup)
    del feed.rows[1]
    feed.rows[2] = row(2, "edited")
    collector.changed(store.source["id"], [1, 2])
    asyncio.run(collector.sync(store.source))
    assert "1" not in store.data and store.data["2"]["text"] == "edited"
    assert len(feed.calls) <= 8
