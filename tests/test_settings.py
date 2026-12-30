import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from assistant import store as storage
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store

DIGEST = {
    "title": "Итоги",
    "source_ids": ["a"],
    "days": [1, 7],
    "time": "10:00",
    "timezone": "Europe/Moscow",
    "prompt": "",
    "delivery": "notice",
    "enabled": True,
}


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
    "deliver": True,
    "expires_at": "2099-01-01T00:00:00Z",
    "basis": "test",
}
SELECTION = {"dialog_id": "a", "topic_ids": ["1", "2"], "since": "2020-01-01"}


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "demo.db"
    store = Store(path, demo=True)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS)
    store.select(SELECTION)
    return SettingsRepo(store, Config(db_path=path, demo=True))


def test_grant_never_widens(repo):
    grant = repo.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": []}]}
    )
    assert grant["scopes"][0]["topic_ids"] == ["1", "2"]
    repo.store.select(SELECTION | {"topic_ids": ["1"]})
    assert repo.grants()[0]["scopes"][0]["topic_ids"] == ["1"]
    repo.store.select(SELECTION | {"topic_ids": []})
    assert SettingsRepo(repo.store, repo.config).grants()[0]["scopes"][0][
        "topic_ids"
    ] == ["1"]
    repo.revoke(grant["id"])
    assert repo.grants() == []


def test_grant_denied(repo):
    with pytest.raises(PermissionError):
        repo.grant({"label": "x", "scopes": [{"source_id": "a", "topic_ids": ["3"]}]})
    repo.grant({"label": "x", "scopes": [{"source_id": "a", "topic_ids": ["1"]}]})
    repo.store.block("a", "Отзыв")
    assert repo.grants() == []
    with pytest.raises(PermissionError):
        repo.grant({"label": "x", "scopes": [{"source_id": "a", "topic_ids": []}]})


def test_schedule(repo):
    result = repo.save_digest(DIGEST)
    assert repo.digests() == [result]
    for changes in [
        {"days": [True]},
        {"days": [8]},
        {"days": []},
        {"time": "24:00"},
        {"timezone": "Bad/Zone"},
        {"source_ids": []},
        {"delivery": "raw"},
    ]:
        with pytest.raises(ValueError):
            repo.save_digest(DIGEST | changes)
    with pytest.raises(PermissionError):
        repo.save_digest(DIGEST | {"source_ids": ["other"]})
    repo.store.action("a", "delete")
    assert repo.digests() == []


def test_settings(repo):
    original = repo.settings()
    repo.update_settings(original | {"retention_days": 7})
    with repo.store._db() as db:
        assert db.execute("SELECT retention FROM data_state").fetchone()[0] == 7
    for changes in [
        {"model_name": "new"},
        {"daily_budget_usd": float("inf")},
        {"retention_days": 0},
    ]:
        with pytest.raises(ValueError):
            repo.update_settings(original | changes)
    repo.erase()
    assert repo.settings() == original


def test_mode_and_owner_binding(repo):
    repo.store.demo = False
    with pytest.raises(PermissionError):
        SettingsRepo(
            repo.store, Config(db_path=repo.store.path, demo=False, owner_id="12")
        )


def test_collector_identity_is_shared(tmp_path):
    from assistant.collector import Collector

    store = Store(tmp_path / "personal.db")
    Collector(store, None, {}).bind_owner("42")
    with pytest.raises(PermissionError):
        SettingsRepo(store, Config(db_path=store.path, demo=False, owner_id="43"))
    SettingsRepo(store, Config(db_path=store.path, demo=False, owner_id="42"))


@pytest.mark.parametrize("kind", ["grant", "digest", "edit"])
@pytest.mark.parametrize("change", ["delete", "replace", "narrow"])
def test_scope_change_cannot_interleave_validation_and_save(
    repo, monkeypatch, kind, change
):
    """Force an independent writer immediately after the final permission check."""
    other = Store(repo.store.path, demo=True)
    permit = storage._permit
    existing = repo.save_digest(DIGEST)["id"] if kind == "edit" else None
    blocked = []

    def revoke():
        if change == "delete":
            other.action("a", "delete")
        elif change == "replace":
            other.register(DIALOG, rights=RIGHTS | {"basis": "replacement"})
        else:
            other.select(SELECTION | {"topic_ids": ["1"]})
        # Restore immediately, before any read-time cleanup could mask the race.
        other.select(SELECTION)

    def after_check(entry, operation, topic=None):
        allowed = permit(entry, operation, topic)
        target = ("mcp", "2") if kind == "grant" else ("read", None)
        if not allowed or (operation, topic) != target:
            return allowed
        # A zero busy timeout gives a deterministic contention result without sleeps.
        connect = sqlite3.connect
        with monkeypatch.context() as patch, ThreadPoolExecutor(1) as pool:
            patch.setattr(
                sqlite3,
                "connect",
                lambda path, **kw: connect(path, **(kw | {"timeout": 0})),
            )
            try:
                pool.submit(revoke).result()
            except sqlite3.OperationalError as exc:
                assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
                blocked.append(change)
        return allowed

    monkeypatch.setattr(storage, "_permit", after_check)
    if kind == "grant":
        repo.grant(
            {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": ["2"]}]}
        )
    else:
        repo.save_digest(DIGEST | {"title": "Новое"}, existing)
    if blocked:
        revoke()
    assert not repo._items("grant") and not repo._items("digest")
    assert blocked == [change]


def test_pause_suspends_without_destroying_scope(repo):
    grant = repo.grant(
        {"label": "Hermes", "scopes": [{"source_id": "a", "topic_ids": []}]}
    )
    repo.store.action("a", "pause")
    assert repo.grants() == []
    assert repo._items("grant") == [grant]
    repo.store.select(SELECTION | {"topic_ids": ["1"]})
    assert repo.grants() == []
    repo.store.action("a", "resume")
    assert repo.grants() == []
    repo.store.progress("a", complete=False, error="retry")
    assert repo.grants() == []
    repo.store.progress("a", complete=True)
    reopened = SettingsRepo(Store(repo.store.path, demo=True), repo.config)
    assert reopened.grants() == [
        grant | {"scopes": [{"source_id": "a", "topic_ids": ["1"]}]}
    ]
    reopened.store.action("a", "pause")
    reopened.revoke(grant["id"])
    reopened.store.action("a", "resume")
    reopened.store.progress("a", complete=True)
    assert reopened.grants() == []


def test_provider_change_persists_opt_out_without_reader_side_effects(tmp_path):
    from dataclasses import replace
    from datetime import UTC, datetime

    from assistant._db import database

    store = Store(tmp_path / "personal.db")
    cfg = Config(
        store.path, False, "1", model_name="chat", model_url="https://a.example/v1"
    )
    repo = SettingsRepo(store, cfg)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS | {"authors": ["1"]})
    store.select(SELECTION)
    store.ingest(
        "a",
        [
            {
                "id": "m",
                "author": "A",
                "author_id": "1",
                "text": "test",
                "topic_id": "1",
                "sent_at": datetime.now(UTC).isoformat(),
                "link": None,
            }
        ],
    )
    store.progress("a", complete=True)
    enabled = repo.update_settings(
        repo.settings()
        | {
            "model_enabled": True,
            "semantic_enabled": True,
            "daily_budget_usd": 2,
            "retention_days": 45,
        }
    )
    version = store.search("")[0]["version"]
    with database(store.path, write=True) as db:
        db.execute(
            "INSERT INTO ai_vector(version,provider,vector) VALUES(?,?,?)",
            (version, repo.provider_id, b"stub"),
        )
    assert store.sources()[0]["status"] == "reviewing"
    for reader_config in [
        Config(store.path, False, "1"),
        replace(cfg, model_url=""),
        replace(cfg, model_name=""),
    ]:
        reader = SettingsRepo(store, reader_config)
        assert not reader.settings()["model_enabled"]
        with pytest.raises(PermissionError):
            reader.update_settings(reader.settings())
        with pytest.raises(PermissionError):
            reader.erase()
        assert repo.settings() == enabled
        with database(store.path) as db:
            assert db.execute("SELECT COUNT(*) FROM ai_vector").fetchone()[0] == 1
    switched = SettingsRepo(store, replace(cfg, model_url="https://b.example/v1"))
    disabled = enabled | {"model_enabled": False, "semantic_enabled": False}
    assert switched.settings() == disabled
    assert store.sources()[0]["status"] == "ready"
    assert SettingsRepo(store, cfg).settings() == disabled
    with database(store.path) as db:
        assert not db.execute("SELECT * FROM ai_vector").fetchall()


def test_schedule_distinguishes_permission_from_pause_and_budget(repo):
    repo.store.register(DIALOG, rights=RIGHTS | {"model": False})
    with pytest.raises(PermissionError, match="модел"):
        repo.save_digest(DIGEST)
    assert not repo.digests()
    repo.store.register(DIALOG, rights=RIGHTS)
    repo.update_settings(
        repo.settings()
        | {"model_enabled": False, "semantic_enabled": False, "daily_budget_usd": 0}
    )
    repo.store.action("a", "pause")
    digest = repo.save_digest(DIGEST | {"delivery": "text"})
    assert repo.digests() == [digest]
    repo.store.action("a", "resume")
    assert repo.save_digest(DIGEST, digest["id"])["enabled"]
    repo.store.progress("a", complete=True)
    repo.store.register(DIALOG, rights=RIGHTS | {"deliver": False})
    assert repo.save_digest(DIGEST)
    with pytest.raises(PermissionError, match="достав"):
        repo.save_digest(DIGEST | {"delivery": "text"})


def test_api_removal_is_authoritative_across_old_workers_and_reinstalls(tmp_path):
    from dataclasses import replace
    from datetime import UTC, datetime

    from assistant._db import database
    from assistant.api import create_app

    path = tmp_path / "p.db"
    store = Store(path)
    config = Config(
        path,
        False,
        "1",
        bot_token="synthetic",
        webapp_url="https://mini.example",
        model_name="same",
        model_url="https://a.example/v1",
    )
    worker = SettingsRepo(store, config)
    store.set_connected(True)
    store.register(DIALOG, rights=RIGHTS | {"authors": ["1"]})
    store.select(SELECTION)
    store.ingest(
        "a",
        [
            {
                "id": "m",
                "author": "A",
                "author_id": "1",
                "text": "test",
                "topic_id": "1",
                "sent_at": datetime.now(UTC).isoformat(),
                "link": None,
            }
        ],
    )
    store.progress("a", complete=True)
    enabled = worker.update_settings(
        worker.settings()
        | {"model_enabled": True, "semantic_enabled": True, "retention_days": 45}
    )
    with database(path, write=True) as db:
        db.execute(
            "INSERT INTO ai_vector(version,provider,vector) VALUES('v',?,x'01')",
            (worker.provider_id,),
        )
    reader = SettingsRepo(store, Config(path, False, "1"))
    assert not reader.settings()["model_enabled"]
    assert store.sources()[0]["semantic_total"] == 1
    create_app(replace(config, model_name="", model_url=""))
    assert store.sources()[0]["status"] == "ready"
    assert worker.settings() == enabled | {
        "model_enabled": False,
        "semantic_enabled": False,
    }
    with database(path) as db:
        assert db.execute("SELECT COUNT(*) FROM ai_vector").fetchone()[0] == 0
    create_app(config)
    assert not SettingsRepo(store, config).settings()["model_enabled"]
    # A worker with the old model environment cannot restore approval or erase
    # settings after the API takes ownership, even if the same model returns.
    with pytest.raises(PermissionError):
        worker.update_settings(enabled)
    with pytest.raises(PermissionError):
        worker.erase()
