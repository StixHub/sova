"""Offline regression fixtures for the independent collector review."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from assistant.collector import Collector, IncompleteHistory
from assistant.collector import __main__ as cli
from assistant.store import Store


def message(mid, text="current", days=0, topic="8", author="11"):
    return {
        "id": str(mid),
        "text": text,
        "author_id": author,
        "author": "A",
        "topic_id": topic,
        "sent_at": (datetime.now(UTC) - timedelta(days=days)).isoformat(),
        "link": None,
    }


def rule():
    return {
        "collect": True,
        "index": True,
        "model": True,
        "mcp": True,
        "deliver": True,
        "authors": ["11", "12"],
        "basis": "fixture",
        "since": "2020-01-01",
        "expires_at": "2099-01-01T00:00:00Z",
    }


class Feed:
    def __init__(self):
        self.rows = {
            sid: {1: message(1, "old " + sid), 2: message(2, "keep " + sid)}
            for sid in ("-7", "-8")
        }
        self.calls = []
        self.members = {"11", "12"}

    async def catalog(self, rules):
        return {
            sid: {
                "id": sid,
                "title": sid,
                "kind": "group",
                "allowed": True,
                "reason": None,
                "topics": [{"id": t, "title": t} for t in ("8", "9")],
            }
            for sid in rules
        }

    async def roster(self, sid):
        return self.members

    async def page(self, sid, before, minimum):
        self.calls.append((sid, before, minimum))
        return [
            self.rows[sid][i]
            for i in sorted(self.rows[sid], reverse=True)
            if minimum < i and (not before or i < before)
        ][:100]


def select(store, sid, topics=None):
    return store.select(
        {"dialog_id": sid, "since": "2020-01-01", "topic_ids": topics or []}
    )


def source(store, sid="-7"):
    return next(s for s in store.sources() if s["id"] == sid)


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "data.db")
    store.set_connected(True)
    feed = Feed()
    collector = Collector(store, feed, {sid: rule() for sid in feed.rows})
    asyncio.run(cli.refresh(collector))
    for sid in feed.rows:
        select(store, sid)
    return store, feed, collector


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["reconnect", "narrow"])
async def test_missing_after_reset(env, transition):
    store, feed, c = env
    await c.sync(source(store))
    evidence = store.search("old")
    assert evidence
    del feed.rows["-7"][1]
    if transition == "reconnect":
        store.set_connected(False)
        c.cleanup()
        store.set_connected(True)
        await cli.refresh(c, "-7")
    else:
        select(store, "-7", ["8"])
    for _ in range(2):
        await c.sync(source(store))
        assert not store.search("old")
        for operation in ("model", "deliver", "mcp"):
            assert not store.evidence_valid(evidence, operation)
            assert [
                m["id"] for m in store.page(operation=operation, source_ids=["-7"])
            ] == ["2"]
        assert [m["id"] for m in store.pending() if m["source_id"] == "-7"] == ["2"]
        with c.db() as db:
            db.execute("UPDATE collector_latest SET deep=0")


@pytest.mark.asyncio
async def test_other_topic_unknown_author(env):
    store, feed, c = env
    select(store, "-7", ["8"])
    await c.sync(source(store))
    evidence = store.search("")
    feed.rows["-7"][3] = message(3, "excluded", topic="9", author="22")
    await c.sync(source(store))
    assert source(store)["status"] == "blocked"
    assert not store.search("") and not store.evidence_valid(evidence)


def assert_withdrawn(store):
    with store._db() as db:
        assert (
            db.execute("SELECT count(*) FROM data_message WHERE sid='-8'").fetchone()[0]
            == 2
        )
        assert not db.execute("SELECT 1 FROM data_message WHERE sid='-7'").fetchone()
        assert db.execute("SELECT count(*) FROM data_fts").fetchone()[0] == 2
        assert not db.execute("SELECT 1 FROM collector_seen WHERE sid='-7'").fetchone()


@pytest.mark.asyncio
async def test_offline_withdrawal(env):
    store, _feed, c = env
    for s in store.sources():
        await c.sync(s)
    store.set_connected(False)
    del c.rules["-7"]
    await cli.refresh(c)
    assert_withdrawn(store)
    store.set_connected(True)
    await cli.refresh(c, "-8")
    await c.sync(source(store, "-8"))
    assert len(store.search("")) == 2


@pytest.mark.asyncio
async def test_live_withdrawal(env, tmp_path, monkeypatch):
    store, feed, c = env
    for s in store.sources():
        await c.sync(s)
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(c.rules))

    class Client:
        def add_event_handler(self, *args):
            pass

        def is_connected(self):
            return True

    monkeypatch.setattr(cli, "Feed", lambda *_: feed)
    original = feed.page

    async def replace(*args):
        path.write_text(json.dumps({"-8": c.rules["-8"]}))
        return await original(*args)

    feed.page = replace
    task = asyncio.create_task(cli.service(Client(), store, path, None, "11"))
    try:
        for _ in range(100):
            await asyncio.sleep(0.01)
            if source(store)["status"] == "blocked":
                break
        assert_withdrawn(store)
        assert store.connected() and store.allowed("-8", "read")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_edit_during_repair(env):
    store, feed, c = env
    feed.rows["-7"][999] = message(999)
    await c.sync(source(store))
    original = feed.page

    async def race(sid, before, minimum):
        rows = await original(sid, before, minimum)
        if before == 2 and minimum == 0 and 1 in feed.rows[sid]:
            del feed.rows[sid][1]
            c.changed(sid, [1])
        return rows

    feed.page = race
    c.changed("-7", [1])
    await c.sync(source(store))
    assert source(store)["status"] != "ready" or not store.search("old")
    await c.sync(source(store))
    assert not store.search("old") and source(store)["status"] == "ready"


@pytest.mark.asyncio
async def test_continuous_head_fair_restart(env):
    store, feed, c = env
    feed.rows["-7"].update({i: message(i) for i in range(3, 651)})
    original = feed.page

    async def growing(sid, before, minimum):
        if sid == "-7" and not before:
            assert len(feed.calls) < 35
            mid = max(feed.rows[sid]) + 1
            feed.rows[sid][mid] = message(mid)
        return await original(sid, before, minimum)

    feed.page = growing
    await c.sync(source(store), page_budget=3)
    assert source(store)["status"] == "loading"
    await c.sync(source(store, "-8"), page_budget=3)
    assert source(store, "-8")["status"] == "ready"
    for _ in range(5):
        c = Collector(store, feed, c.rules)
        await c.sync(source(store), page_budget=3)
        if source(store)["status"] == "ready":
            break
    assert source(store)["status"] == "ready" and source(store)["loaded"] >= 652
    feed.page = original
    await c.sync(source(store))
    assert source(store)["loaded"] == len(feed.rows["-7"])


@pytest.mark.asyncio
async def test_retention_and_expansion(env):
    store, feed, c = env
    store.prune(90)
    feed.rows["-7"] = {i: message(i, days=92) for i in range(1, 501)}
    await c.sync(source(store))
    assert len(feed.calls) <= 2
    c.changed("-7", [1])
    with c.db() as db:
        assert not db.execute("SELECT * FROM collector_seen").fetchall()
        assert not db.execute("SELECT * FROM collector_pending").fetchall()
    store.prune(120)
    await Collector(store, feed, c.rules).sync(source(store))
    assert source(store)["loaded"] == 500
    c.changed("-7", [1])
    store.prune(7)
    await Collector(store, feed, c.rules).sync(source(store))
    with c.db() as db:
        assert not db.execute("SELECT * FROM collector_seen").fetchall()
        assert not db.execute("SELECT * FROM collector_pending").fetchall()


@pytest.mark.asyncio
async def test_interrupted_resume_checks_old_deletion(env):
    store, feed, c = env
    feed.rows["-7"][999] = message(999)
    await c.sync(source(store))
    store.action("-7", "pause")
    del feed.rows["-7"][1]
    store.action("-7", "resume")
    original = feed.page

    async def interrupt(*args):
        raise IncompleteHistory

    feed.page = interrupt
    await c.sync(source(store))
    assert source(store)["status"] == "error"
    for operation in ("model", "deliver", "mcp"):
        assert not store.allowed("-7", operation)
    assert not store.pending()
    feed.page = original
    await c.sync(source(store))
    assert not store.search("old")
    store.action("-7", "pause")
    store.action("-7", "resume")
    feed.members = {"11"}
    await c.sync(source(store))
    assert source(store)["status"] == "blocked" and not store.pending()


@pytest.mark.asyncio
async def test_resume_while_page_in_flight(env):
    store, feed, c = env
    feed.rows["-7"][999] = message(999)
    await c.sync(source(store))
    original = feed.page

    async def pause_during_request(*args):
        rows = await original(*args)
        store.action("-7", "pause")
        del feed.rows["-7"][1]
        store.action("-7", "resume")
        feed.page = original
        return rows

    feed.page = pause_during_request
    await c.sync(source(store))
    assert not store.allowed("-7", "model")
    await c.sync(source(store))
    assert store.allowed("-7", "model") and not store.search("old")


@pytest.mark.asyncio
async def test_withdrawal_while_disconnected_without_session(
    env, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    store, _feed, c = env
    for s in store.sources():
        await c.sync(s)
    store.set_connected(False)
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"-8": c.rules["-8"]}))
    monkeypatch.setenv("ASSISTANT_APPROVALS", str(path))
    with pytest.raises(PermissionError):
        await cli.run(
            None, store, tmp_path / "unused.session", SimpleNamespace(command="run")
        )
    assert_withdrawn(store)


@pytest.mark.asyncio
async def test_default_settings_horizon(env):
    from assistant.config import Config
    from assistant.settings import SettingsRepo

    store, feed, c = env
    SettingsRepo(store, Config(db_path=store.path, demo=False, owner_id="11"))
    feed.rows["-7"][1] = message(1, days=91)
    await c.sync(source(store))
    c.changed("-7", [1, 2])
    with c.db() as db:
        for table in ("collector_seen", "collector_pending"):
            assert db.execute(f"SELECT mid FROM {table}").fetchall() == [(2,)]


@pytest.mark.asyncio
async def test_changed_approval_requires_new_confirmation(env):
    store, _feed, c = env
    for s in store.sources():
        await c.sync(s)
    c.rules["-7"]["model"] = False
    await cli.refresh(c)
    assert_withdrawn(store)
    assert source(store)["status"] == "blocked"
    await cli.refresh(c, "-7")
    await c.sync(source(store))
    assert store.allowed("-7", "read") and not store.allowed("-7", "model")


@pytest.mark.asyncio
async def test_crash_after_ingest_commit(env, monkeypatch):
    store, feed, collector = env
    original = store.ingest

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("simulated process loss")

    monkeypatch.setattr(store, "ingest", crash)
    with pytest.raises(OSError):
        await collector.sync(source(store))
    assert source(store)["status"] == "loading"
    del feed.rows["-7"][1]
    reopened = Store(store.path)
    resumed = Collector(reopened, feed, collector.rules)
    resumed.changed("-7", [1])
    await resumed.sync(source(reopened))
    assert source(reopened)["status"] == "ready"
    for op in ("read", "model", "mcp", "deliver"):
        assert [m["id"] for m in reopened.page(operation=op)] == ["2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["pause", "delete", "reselect", "disconnect", "resume"]
)
async def test_stopped_local_write_is_not_lost_authorization(env, monkeypatch, change):
    from assistant.config import Config
    from assistant.settings import SettingsRepo

    store, feed, collector = env
    repo = SettingsRepo(store, Config(db_path=store.path, demo=False, owner_id="11"))
    await collector.sync(source(store))
    grant = repo.grant(
        {"label": "test", "scopes": [{"source_id": "-7", "topic_ids": []}]}
    )
    other = Store(store.path)
    original = store.ingest
    feed.rows["-7"][3] = message(3, "late")

    def before_commit(*args, **kwargs):
        if change == "disconnect":
            other.set_connected(False)
        elif change in ("delete", "reselect"):
            other.action("-7", "delete")
            if change == "reselect":
                select(other, "-7")
        else:
            other.action("-7", "pause")
            if change == "resume":
                other.action("-7", "resume")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "ingest", before_commit)
    await collector.sync(source(store))
    with store._db() as db:
        count = db.execute(
            "SELECT count(*) FROM data_message WHERE sid='-7'"
        ).fetchone()[0]
        assert count == (0 if change in ("delete", "reselect") else 2)
    if change in ("pause", "resume"):
        assert repo._items("grant") == [grant] and not repo.grants()
        assert source(store)["status"] == ("paused" if change == "pause" else "loading")
    if change == "delete":
        assert "-7" not in [s["id"] for s in store.sources()]


@pytest.mark.asyncio
async def test_resume_between_cursor_and_ready(env, monkeypatch):
    store, feed, collector = env
    await collector.sync(source(store))
    other = Store(store.path)
    original = store.progress

    def before_ready(sid, **kwargs):
        if kwargs["complete"]:
            other.action(sid, "pause")
            del feed.rows[sid][1]
            other.action(sid, "resume")
        return original(sid, **kwargs)

    monkeypatch.setattr(store, "progress", before_ready)
    await collector.sync(source(store))
    assert source(store)["status"] == "loading"
    for op in ("model", "mcp", "deliver"):
        assert not store.page(operation=op)
    monkeypatch.setattr(store, "progress", original)
    await collector.sync(source(store))
    assert source(store)["status"] == "ready" and not store.search("old")


@pytest.mark.asyncio
async def test_remote_denial_for_replaced_source_is_stale(env):
    store, feed, collector = env

    async def replaced(sid):
        other = Store(store.path)
        other.action(sid, "delete")
        select(other, sid)
        return set()

    feed.roster = replaced
    await collector.sync(source(store))
    assert source(store)["status"] == "loading" and store.allowed("-7", "collect")


@pytest.mark.asyncio
async def test_catalog_cannot_reopen_changed_approval(env):
    store, feed, collector = env

    async def revoked(sid):
        Store(store.path).block(sid, "withdrawn")
        return feed.members

    feed.roster = revoked
    await cli.refresh(collector)
    assert source(store)["status"] == "blocked" and not store.allowed("-7", "collect")


@pytest.mark.asyncio
async def test_final_progress_failure_rolls_back_cursor(env):
    store, _feed, collector = env
    with store._db(write=True) as db:
        db.execute("""CREATE TRIGGER abort_ready BEFORE UPDATE OF complete ON data_dialog
            WHEN NEW.complete=1 BEGIN SELECT RAISE(ABORT,'crash'); END""")
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        await collector.sync(source(store))
    with store._db(write=True) as db:
        assert (
            db.execute("SELECT phase FROM collector_cursor WHERE sid='-7'").fetchone()[
                0
            ]
            == 2
        )
        assert not db.execute(
            "SELECT * FROM collector_latest WHERE sid='-7'"
        ).fetchone()
        db.execute("DROP TRIGGER abort_ready")
    assert source(store)["status"] == "loading"


@pytest.mark.asyncio
async def test_tracking_failure_rolls_back_message(env):
    import sqlite3

    store, _, collector = env
    with store._db(write=True) as db:
        db.execute("""CREATE TRIGGER abort_tracking BEFORE INSERT ON collector_seen
            BEGIN SELECT RAISE(ABORT,'tracking failed'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        await collector.sync(source(store))
    assert not store.search("") and not store.pending()
    with store._db(write=True) as db:
        assert not db.execute("SELECT 1 FROM data_fts").fetchone()
        db.execute("DROP TRIGGER abort_tracking")
    await collector.sync(source(store))
    assert len(store.search("")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["reconnect", "erase"])
async def test_catalog_cannot_add_peer_after_stale_connection(env, transition):
    store, feed, collector = env
    store.erase()
    store.set_connected(True)
    original = feed.catalog

    async def replaced(rules):
        other = Store(store.path)
        if transition == "erase":
            other.erase()
        else:
            other.set_connected(False)
        other.set_connected(True)
        return await original(rules)

    feed.catalog = replaced
    await cli.refresh(collector)
    assert not store.catalog()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["label", "pause", "retention"])
@pytest.mark.parametrize(
    "denial",
    ["roster", "catalog", "missing_peer", "missing_author", "unknown_author", "repair"],
)
async def test_remote_denial_survives_local_change(env, change, denial):
    from assistant.config import Config
    from assistant.mcp_server import ScopedReader
    from assistant.settings import SettingsRepo

    store, feed, collector = env
    repo = SettingsRepo(store, Config(db_path=store.path, demo=False, owner_id="11"))
    await collector.sync(source(store))
    grant = repo.grant(
        {"label": "fixture", "scopes": [{"source_id": "-7", "topic_ids": []}]}
    )
    reader = ScopedReader(repo, grant["id"])
    assert reader.search_messages("-7", "old")
    other = Store(store.path)

    def update():
        if change == "label":
            other.select(
                {
                    "dialog_id": "-7",
                    "since": "2020-01-01",
                    "topic_ids": [],
                    "label": "renamed",
                }
            )
        elif change == "pause":
            other.action("-7", "pause")
        else:
            other.prune(60)

    async def mismatch(sid):
        if sid == "-7":
            update()
            return {"11", "12", "13"}
        return feed.members

    original_catalog = feed.catalog

    async def missing_peer(rules):
        update()
        return {"-8": (await original_catalog(rules))["-8"]}

    original_page = feed.page

    async def invalid_author(sid, before, minimum):
        rows = await original_page(sid, before, minimum)
        if denial == "repair" and before != 2:
            return rows
        update()
        rows[0] = dict(rows[0])
        if denial == "unknown_author":
            rows[0]["author_id"] = "13"
        else:
            del rows[0]["author_id"]
        return rows

    if denial == "missing_peer":
        feed.catalog = missing_peer
        await cli.refresh(collector)
    elif denial in ("roster", "catalog"):
        feed.roster = mismatch
        if denial == "catalog":
            await cli.refresh(collector)
        else:
            await collector.sync(source(store))
    else:
        if denial == "repair":
            collector.changed("-7", [1])
        feed.page = invalid_author
        await collector.sync(source(store))
    assert source(store)["status"] == "blocked"
    assert not store.search("old")
    for op in ("model", "deliver", "mcp", "read"):
        assert not store.allowed("-7", op)
    with pytest.raises(PermissionError):
        reader.search_messages("-7", "old")
    assert not repo._items("grant")
    with store._db() as db:
        assert not db.execute("SELECT 1 FROM data_message WHERE sid='-7'").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement", ["new_basis", "reprovision", "erase", "reconnect", "delete_reselect"]
)
@pytest.mark.parametrize("path", ["refresh", "sync", "author"])
async def test_old_denial_cannot_purge_replacement(env, replacement, path):
    store, feed, collector = env
    await collector.sync(source(store))
    other = Store(store.path)
    dialog = (await feed.catalog(collector.rules))["-7"]

    def replace():
        rights = rule()
        if replacement == "new_basis":
            rights["basis"] = "new authorization"
        elif replacement == "erase":
            other.erase()
            other.set_connected(True)
        elif replacement == "reconnect":
            other.set_connected(False)
            other.set_connected(True)
        elif replacement == "reprovision":
            other.block("-7", "withdrawn")
        else:
            other.action("-7", "delete")
        other.register(dialog, rights=rights)
        select(other, "-7")
        other.ingest("-7", [message(10, "replacement")])
        other.progress("-7", complete=True)

    async def mismatch(sid):
        if sid == "-7":
            replace()
            return set()
        return feed.members

    async def bad_author(*args):
        replace()
        return [message(4, author="99")]

    if path == "author":
        feed.page = bad_author
    else:
        feed.roster = mismatch
    if path == "refresh":
        await cli.refresh(collector)
    else:
        await collector.sync(source(store))
    assert source(store)["status"] == "ready"
    assert store.search("replacement")
    assert store.allowed("-7", "model")
