from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from assistant.store import Store

DIALOG = {
    "id": "a",
    "title": "Учёба",
    "kind": "group",
    "allowed": True,
    "reason": None,
    "topics": [{"id": t, "title": t} for t in ("1", "2")],
}
RIGHTS = {
    "collect": True,
    "index": True,
    "model": True,
    "mcp": True,
    "deliver": False,
    "expires_at": "2099-01-01T00:00:00Z",
    "basis": "pilot",
    "authors": ["u"],
}
SCOPE = {
    "dialog_id": "a",
    "topic_ids": [],
    "since": "2020-01-01",
    "label": "",
    "context": "",
}
NOW = datetime.now(UTC)


def row(i=1, **fields):
    return {
        "id": str(i),
        "topic_id": "1",
        "author": "Анна",
        "author_id": "u",
        "sent_at": NOW.isoformat(),
        "text": "Отчёты для П-21",
        "link": None,
    } | fields


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "data.db")
    db.set_connected(True)
    db.register(DIALOG, rights=RIGHTS)
    db.select(SCOPE)
    return db


def test_scope_revocation(store):
    store.ingest("a", [row()])
    evidence = store.search("отчёт")
    assert evidence and store.evidence_valid(evidence, "mcp")
    assert not store.evidence_valid(evidence, "deliver")
    store.block("a", "Отзыв")
    assert store.search("отчёт") == []
    assert not store.evidence_valid(evidence)
    assert not store.pending()
    with pytest.raises(PermissionError):
        store.select(SCOPE)


def test_scope_and_context(store):
    store.ingest("a", [row(), row(2, topic_id="2"), row(3, topic_id=None), row(4)])
    old = store.search("")
    assert {m["id"] for m in store.context("a", "1")} == {"4"}
    store.select(SCOPE | {"topic_ids": ["1"]})
    assert store.ingest("a", [row(3, topic_id=None)]) == 0
    assert len(store.search("")) == 2
    assert not store.search("", source_ids=[])
    assert not store.allowed("a", "read", "2")
    with pytest.raises((KeyError, PermissionError)):
        store.message("a", "2")
    store.select(SCOPE)
    assert len(store.search("")) == 2
    assert not store.evidence_valid(old)
    with pytest.raises(ValueError):
        store.select(SCOPE | {"topic_ids": ["9"]})


def test_edits_reviews_and_tombstones(store):
    assert store.ingest("a", [row(), row()]) == 1
    old = store.pending()[0]
    assert not store.evidence_valid([old | {"text": "fake"}])
    assert store.mark_reviewed("a", "1", old["version"], [])
    store.progress("a", complete=True)
    store = Store(store.path)
    assert store.sources()[0]["status"] == "ready"
    assert not store.pending()
    assert store.ingest("a", [row(text="новое", edited_at=NOW.isoformat()), row()]) == 1
    assert not store.search("отчет")
    assert not store.mark_reviewed("a", "1", old["version"], [])
    assert not store.evidence_valid([old])
    assert store.pending()[0]["text"] == "новое"
    store.ingest("a", [{"id": "1", "deleted": True}])
    assert not store.ingest("a", [row()])
    assert not store.search("")


def test_evidence_versions_follow_only_replaced_messages(store):
    store.register(DIALOG | {"id": "b"}, rights=RIGHTS)
    store.select(SCOPE | {"dialog_id": "b"})
    other = Store(store.path)

    def versions():
        return {s["id"]: s["evidence_version"] for s in store.sources()}

    initial = versions()
    assert all(isinstance(v, str) for v in initial.values())
    catalog = store.catalog()
    other.ingest("a", [row()])
    other.ingest("b", [row()])
    other.progress("a", total=1, complete=True)
    assert other.mark_reviewed("a", "1", other.message("a", "1")["version"], [])
    assert versions() == initial

    edited = row(text="New", edited_at=NOW.isoformat())
    other.ingest("a", [edited])
    changed = versions()
    assert changed["a"] != initial["a"] and changed["b"] == initial["b"]
    other.ingest("a", [edited, row(2)])
    assert versions() == changed
    with pytest.raises(ValueError):
        other.ingest("a", [{"id": "1", "deleted": True}, row(i="")])
    assert versions() == changed
    assert store.message("a", "1")["text"] == "New"

    other.ingest("b", [{"id": "1", "deleted": True}])
    deleted = versions()
    assert deleted["b"] != changed["b"] and deleted["a"] == changed["a"]
    other.ingest("b", [{"id": "1", "deleted": True}])
    assert versions() == deleted
    assert Store(store.path).catalog() == catalog
    assert {
        s["id"]: s["evidence_version"] for s in Store(store.path).sources()
    } == deleted
    with store._db(write=True) as db:
        db.execute("DELETE FROM data_dialog WHERE sid='b'")
        assert [r["sid"] for r in db.execute("SELECT sid FROM data_evidence")] == ["a"]


def test_evidence_rotation_retention_and_cleanup(store):
    store.ingest("a", [row(), row(2, sent_at=(NOW - timedelta(days=5)).isoformat())])
    initial = store.sources()[0]
    with store._db(write=True) as db:
        db.execute("UPDATE data_message SET version='rotated' WHERE mid='1'")
    rotated = store.sources()[0]
    assert rotated["generation"] == initial["generation"]
    assert rotated["selection_version"] == initial["selection_version"]
    assert rotated["evidence_version"] != initial["evidence_version"]
    with store._db(write=True) as db:
        db.execute("UPDATE data_message SET body=body,version=version")
    assert store.sources()[0]["evidence_version"] == rotated["evidence_version"]
    with store._db(write=True) as db:
        db.execute("UPDATE data_message SET body='Edited' WHERE mid='1'")
    edited = store.sources()[0]
    assert edited["evidence_version"] != rotated["evidence_version"]
    store.prune(1)
    purged = store.sources()[0]
    assert purged["loaded"] == 1
    assert purged["evidence_version"] != edited["evidence_version"]
    store.prune(1)
    assert store.sources()[0]["evidence_version"] == purged["evidence_version"]
    store.action("a", "delete")
    with store._db() as db:
        assert not db.execute("SELECT 1 FROM data_evidence").fetchone()
    assert store.select(SCOPE)["evidence_version"] != purged["evidence_version"]
    store.ingest("a", [row()])
    store.block("a", "Revoked")
    assert store.sources()[0]["evidence_version"] != initial["evidence_version"]
    store.erase()
    with store._db() as db:
        assert not db.execute("SELECT 1 FROM data_evidence").fetchone()


def test_pause_disconnect_and_reselect(store):
    store.ingest("a", [row()])
    old = store.search("")
    store.action("a", "pause")
    assert store.search("") and not store.pending()
    assert not store.allowed("a", "mcp")
    store.action("a", "resume")
    assert store.sources()[0]["status"] == "loading"
    store.action("a", "delete")
    store.select(SCOPE)
    store.ingest("a", [row()])
    assert not store.evidence_valid(old)
    store.set_connected(False)
    store.set_connected(True)
    assert not store.search("")
    assert not store.allowed("a", "collect")


@pytest.mark.parametrize(
    "change",
    [
        {"expires_at": "2022-01-01T00:00:00Z"},
        {"basis": ""},
        {"mcp": 1},
        {"authors": []},
    ],
)
def test_bad_rights(store, change):
    store.ingest("a", [row()])
    store.register(DIALOG, rights=RIGHTS | change)
    assert not store.search("")
    assert not store.catalog()[0]["allowed"]


def test_unapproved_author(store):
    store.ingest("a", [row(), row(2, author_id="x")])
    assert not store.search("")
    assert store.sources()[0]["status"] == "blocked"


def test_retention_and_dates(store):
    yesterday = NOW - timedelta(days=2)
    store.ingest("a", [row(), row(2, sent_at=yesterday.isoformat())])
    day = yesterday.date().isoformat()
    old = store.search("ОТЧЕТ", since=day, until=day)
    assert [m["id"] for m in old] == ["2"]
    store.prune(1)
    assert not Store(store.path).ingest("a", [row(2, sent_at=yesterday.isoformat())])
    assert not store.evidence_valid(old)
    assert len(store.search("")) == 1


def test_stable_page_during_writes(store):
    store.ingest("a", [row(i) for i in range(10)])
    first = store.page(limit=4)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda i: store.ingest("a", [row(i)]), range(10, 30)))
    rest = Store(store.path).page(before=first[-1]["seq"], limit=20)
    assert [r["id"] for r in first + rest] == list(map(str, reversed(range(10))))
    assert store.sources()[0]["loaded"] == 30


def test_expiry_and_staleness(store, monkeypatch):
    monkeypatch.setattr("assistant.store._now", lambda: NOW)
    store.register(
        DIALOG, rights=RIGHTS | {"expires_at": (NOW + timedelta(hours=1)).isoformat()}
    )
    store.ingest("a", [row()])
    store.progress("a", complete=True)
    evidence = store.search("")
    monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(minutes=31))
    assert store.sources()[0]["status"] == "stale"
    monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(hours=2))
    assert not store.search("") and not store.evidence_valid(evidence)
    assert store.sources()[0]["loaded"] == 0


def test_retention_cannot_resurrect_aged_rows(store, monkeypatch):
    store.prune(1)
    store.ingest("a", [row()])
    monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(days=2))
    assert not store.search("")
    store.prune(10)
    assert not store.search("")


def test_approval_since_and_invalid_scope(store):
    store.action("a", "delete")
    store.register(DIALOG, rights=RIGHTS | {"since": "2021-01-01"})
    with pytest.raises(PermissionError):
        store.select(SCOPE)
    store.select(SCOPE | {"since": "2022-01-01"})
    store.ingest("a", [row()])
    with pytest.raises(ValueError):
        store.search("", source_ids="ab")


def test_disconnect_requires_resync(store):
    store.ingest("a", [row()])
    store.set_connected(False)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS)
    assert not store.search("")
    assert store.allowed("a", "collect")


def test_index_disabled(store):
    store.register(DIALOG, rights=RIGHTS | {"index": False})
    store.ingest("a", [row()])
    assert not store.search("") and not store.pending()
    assert store.sources()[0]["indexed"] == 0


def test_reviewed_page_and_pause(store):
    store.ingest("a", [row()])
    msg = store.pending()[0]
    assert store.mark_reviewed("a", "1", msg["version"], [{"fact": "отчёты"}])
    assert store.page(reviewed=True)[0]["items"] == [{"fact": "отчёты"}]
    store.action("a", "pause")
    assert not store.page(reviewed=True)


def test_group_names_are_not_scattered_terms(store):
    store.ingest("a", [row(), row(2, text="П-22 сдаёт 21 декабря")])
    assert [m["id"] for m in store.search("п-21")] == ["1"]


def test_narrowed_approval_requires_valid_selection(store):
    store.register(DIALOG, rights=RIGHTS | {"since": "2025-01-01"})
    assert not store.allowed("a", "collect")
    store.select(SCOPE | {"since": "2025-01-01"})
    assert store.allowed("a", "collect")


def test_topic_edit_cannot_reappear_from_stale_history(store):
    store.select(SCOPE | {"topic_ids": ["1"]})
    store.ingest("a", [row()])
    store.ingest("a", [row(topic_id="2", edited_at=NOW.isoformat())])
    store.ingest("a", [row()])
    assert not store.search("")


def test_expiry_during_disconnect_purges_retained_history(store, monkeypatch):
    store.register(
        DIALOG, rights=RIGHTS | {"expires_at": (NOW + timedelta(days=1)).isoformat()}
    )
    store.ingest("a", [row()])
    store.set_connected(False)
    monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(days=2))
    assert store.sources()[0]["loaded"] == 0


@pytest.fixture
def settings(store):
    from assistant.config import Config
    from assistant.settings import SettingsRepo

    return SettingsRepo(
        store,
        Config(
            store.path,
            False,
            owner_id="42",
            model_name="test",
            model_url="https://invalid.example",
        ),
    )


def share(settings):
    grant = settings.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": []}]}
    )
    settings.save_digest(
        {
            "title": "Итоги",
            "source_ids": ["a"],
            "days": [1],
            "time": "09:00",
            "timezone": "UTC",
            "delivery": "notice",
            "prompt": "",
            "enabled": True,
        }
    )
    return grant


@pytest.mark.parametrize(
    "event", ["delete", "block", "expire", "disconnect", "rights", "erase", "since"]
)
def test_removed_scope_cannot_reactivate_existing_clients(
    store, settings, event, monkeypatch
):
    from assistant.settings import SettingsRepo

    if event == "expire":
        store.register(
            DIALOG,
            rights=RIGHTS | {"expires_at": (NOW + timedelta(days=1)).isoformat()},
        )
    share(settings)
    if event == "delete":
        store.action("a", "delete")
    elif event == "block":
        store.block("a", "Отзыв")
    elif event == "expire":
        monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(days=2))
    elif event == "disconnect":
        store.set_connected(False)
    elif event == "rights":
        store.register(DIALOG, rights=RIGHTS | {"mcp": False, "model": False})
    elif event == "erase":
        store.erase()
    elif event == "since":
        store.select(SCOPE | {"since": "2021-01-01"})
    # No settings reads until after reinstating the very same source.
    store = Store(store.path)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS)
    store.select(SCOPE)
    store.progress("a", complete=True)
    reopened = SettingsRepo(store, settings.config)
    assert reopened.grants() == []
    assert reopened.digests() == []


def test_reselection_retains_only_permitted_topics(store, settings):
    grant = share(settings)
    store.select(SCOPE | {"topic_ids": ["1"]})
    store.select(SCOPE)
    assert settings.grants() == [
        grant | {"scopes": [{"source_id": "a", "topic_ids": ["1"]}]}
    ]
    assert not settings.digests()


def test_cleanup_rolls_back_with_source(store, settings):
    import sqlite3

    from assistant._db import database

    grant = share(settings)
    with database(store.path, write=True) as db:
        db.execute("""CREATE TRIGGER stop_delete BEFORE DELETE ON mini_items
            WHEN OLD.kind='digest' BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        store.action("a", "delete")
    assert store.allowed("a", "read")
    assert settings.grants() == [grant]


def test_progress_tracks_enabled_stages(store, settings):
    store.ingest("a", [row()])
    store.progress("a", complete=True)
    assert store.sources()[0]["status"] == "ready"
    settings.update_settings(settings.settings() | {"model_enabled": True})
    assert store.sources()[0]["status"] == "reviewing"
    settings.update_settings(settings.settings() | {"model_enabled": False})
    assert Store(store.path).sources()[0]["status"] == "ready"
    store.register(DIALOG, rights=RIGHTS | {"index": False})
    store.progress("a", complete=True)
    assert store.sources()[0]["status"] == "blocked"


def test_reinstalled_default_retention(store, settings):
    store.prune(365)
    store.erase()
    settings.erase()
    store = Store(store.path)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS)
    store.select(SCOPE)
    assert not store.ingest("a", [row(sent_at=(NOW - timedelta(days=91)).isoformat())])


def test_removed_catalog_topic_does_not_restore_grant(store, settings):
    settings.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": ["2"]}]}
    )
    store.ingest("a", [row(2, topic_id="2")])
    store.register(DIALOG | {"topics": [DIALOG["topics"][0]]}, rights=RIGHTS)
    assert not store.search("", topic_id="2")
    store.register(DIALOG, rights=RIGHTS)
    assert not settings.grants()


def test_mixed_grant_drops_only_removed_source(store, settings):
    store.register(DIALOG | {"id": "b"}, rights=RIGHTS)
    store.select(SCOPE | {"dialog_id": "b"})
    remaining = {"source_id": "b", "topic_ids": []}
    grant = settings.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": []}, remaining]}
    )
    store.action("a", "delete")
    store.select(SCOPE)
    assert settings.grants() == [grant | {"scopes": [remaining]}]


def test_empty_topic_intersection_never_means_everything(store, settings):
    settings.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": ["2"]}]}
    )
    store.select(SCOPE | {"topic_ids": ["1"]})
    store.select(SCOPE)
    assert not settings.grants()


def test_resume_requires_successful_reconciliation(store, settings):
    from assistant._db import database

    store.register(DIALOG, rights=RIGHTS | {"deliver": True})
    store.ingest("a", [row()])
    store.progress("a", complete=True)
    evidence = store.search("")
    message = evidence[0]
    with database(store.path, write=True) as db:
        db.execute("INSERT INTO collector_cursor(sid) VALUES('a')")
        db.execute("INSERT INTO collector_latest(sid) VALUES('a')")
    store.action("a", "pause")
    assert store.search("") == evidence
    store.action("a", "resume")
    assert store.allowed("a", "collect")
    assert store.sources()[0]["last_sync"] is None
    with database(store.path) as db:
        for table in ("collector_cursor", "collector_latest"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE sid='a'").fetchone()
    for failure in (None, "Прервано"):
        store.progress("a", complete=bool(failure), error=failure)
        store = Store(store.path)
        for op in ("model", "deliver", "mcp"):
            assert not store.allowed("a", op)
            assert not store.evidence_valid(evidence, op)
            assert not store.page(operation=op)
        assert not store.pending()
        assert not store.mark_reviewed("a", "1", message["version"], [])
    store.progress("a", complete=True)
    assert store.pending() == evidence
    assert all(store.allowed("a", op) for op in ("model", "deliver", "mcp"))


def test_roster_failure_during_resume(store):
    store.ingest("a", [row()])
    store.action("a", "pause")
    store.action("a", "resume")
    assert not store.pending()
    store.block("a", "Состав изменился")
    store.progress("a", complete=True)
    assert store.sources()[0]["status"] == "blocked"
    assert not store.search("") and not store.pending()


def test_expired_collector_tracking(store, settings, monkeypatch):
    from assistant._db import database

    store.ingest("a", [row(1, sent_at=(NOW - timedelta(days=2)).isoformat()), row(2)])
    with database(store.path, write=True) as db:
        for table in ("collector_seen", "collector_pending"):
            db.executemany(
                f"INSERT INTO {table}(sid,mid) VALUES('a',?)", [(1,), (2,), (3,)]
            )
    store.prune(1)
    with database(store.path) as db:
        for table in ("collector_seen", "collector_pending"):
            assert db.execute(f"SELECT mid FROM {table}").fetchall() == [(2,)]
    monkeypatch.setattr("assistant.store._now", lambda: NOW + timedelta(days=2))
    assert not Store(store.path).search("")
    with database(store.path) as db:
        for table in ("collector_seen", "collector_pending"):
            assert not db.execute(f"SELECT mid FROM {table}").fetchall()


def test_retention_expansion_requires_history_backfill(store, settings):
    store.prune(1)
    store.progress("a", complete=True)
    assert store.sources()[0]["status"] == "ready"
    store.prune(15)
    source = store.sources()[0]
    assert source["status"] == "loading" and source["last_sync"] is None
    assert datetime.fromisoformat(source["retention_since"]) < NOW - timedelta(days=14)


def test_progress_tracks_vectors_per_provider_and_revision(
    store, settings, monkeypatch
):
    from assistant import embeddings, provider
    from assistant._db import database

    store.ingest("a", [row()])
    message = store.pending()[0]
    assert store.mark_reviewed("a", "1", message["version"], [])
    store.progress("a", complete=True)
    assert store.sources()[0]["semantic_total"] is None
    settings.update_settings(
        settings.settings()
        | {"model_enabled": True, "semantic_enabled": True, "daily_budget_usd": 1}
    )
    source = store.sources()[0]
    assert source["semantic_total"] == source["review_total"] == source["indexed"] == 1
    assert source["semantic_indexed"] == 0 and source["status"] == "indexing"
    with database(store.path, write=True) as db:
        db.execute(
            "INSERT INTO ai_vector(version,provider,vector) VALUES(?,?,?)",
            (message["version"], "other", b"old"),
        )
    assert not store.sources()[0]["semantic_indexed"]

    def unavailable(*args):
        raise provider.Unavailable()

    monkeypatch.setattr(provider, "embed", unavailable)
    assert embeddings.advance(settings) == 0
    assert store.sources()[0]["status"] == "indexing"
    monkeypatch.setattr(provider, "embed", lambda *args: [[1.0, 0.0]])
    assert embeddings.advance(settings) == 1
    source = Store(store.path).sources()[0]
    assert source["semantic_indexed"] == 1 and source["status"] == "ready"
    store.ingest("a", [row(text="Правка", edited_at=NOW.isoformat())])
    source = store.sources()[0]
    assert source["semantic_indexed"] == source["reviewed"] == 0
    assert source["status"] != "ready"
    store.register(DIALOG, rights=RIGHTS | {"model": False})
    store.ingest("a", [row()])
    store.progress("a", complete=True)
    source = store.sources()[0]
    assert source["semantic_total"] is source["review_total"] is None
    assert source["status"] == "ready"


def test_replaced_provider_removes_progress_requirements(store, settings):
    from dataclasses import replace

    from assistant.settings import SettingsRepo

    settings.update_settings(
        settings.settings() | {"model_enabled": True, "semantic_enabled": True}
    )
    store.ingest("a", [row()])
    store.progress("a", complete=True)
    other = SettingsRepo(
        Store(store.path), replace(settings.config, model_url="https://other.invalid")
    )
    assert not other.settings()["model_enabled"]
    source = other.store.sources()[0]
    assert source["status"] == "ready"
    assert source["semantic_total"] is source["review_total"] is None


def test_incomplete_count_does_not_unlock_resume(store):
    store.ingest("a", [row()])
    store.action("a", "pause")
    store.action("a", "resume")
    store.progress("a", complete=True, total=2)
    assert store.sources()[0]["status"] == "loading"
    assert not store.pending()
    store.ingest("a", [row(2)])
    assert not store.pending()
    store.progress("a", complete=True, total=2)
    assert len(store.pending()) == 2


def test_narrowed_history_forgets_excluded_collector_ids(store, settings):
    from assistant._db import database

    store.ingest("a", [row(), row(2, topic_id="2")])
    with database(store.path, write=True) as db:
        for table in ("collector_seen", "collector_pending"):
            db.executemany(f"INSERT INTO {table}(sid,mid) VALUES('a',?)", [(1,), (2,)])
        db.execute("INSERT INTO collector_cursor(sid) VALUES('a')")
    store.select(SCOPE | {"topic_ids": ["1"]})
    store.select(SCOPE)
    with database(store.path) as db:
        for table in ("collector_seen", "collector_pending"):
            assert db.execute(f"SELECT mid FROM {table}").fetchall() == [(1,)]
        assert not db.execute("SELECT sid FROM collector_cursor").fetchall()


def test_settings_prune_participates_in_rollback(store):
    store.ingest("a", [row(sent_at=(NOW - timedelta(days=15)).isoformat())])
    before = store.sources()[0]["generation"]
    with pytest.raises(RuntimeError), store._db(write=True) as db:
        store._prune(db, 1)
        assert not db.execute("SELECT 1 FROM data_message").fetchone()
        raise RuntimeError("abort settings write")
    assert store.sources()[0]["generation"] == before
    assert len(store.search("")) == 1


@pytest.mark.parametrize("field", ["label", "context"])
def test_prompt_metadata_makes_old_review_stale(store, field):
    store.ingest("a", [row()])
    message = store.pending()[0]
    store.select(SCOPE | {field: "Обновлённое описание"})
    assert not store.mark_reviewed("a", "1", message["version"], [])
    assert not store.evidence_valid([message], "model")
    assert store.pending()[0]["version"] != message["version"]
