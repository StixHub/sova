"""Owner requests against a private in-process demo and temporary SQLite file."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from assistant.api import create_app
from assistant.config import Config
from assistant.store import Store


def register(store, sid, **rights):
    store.register(
        {
            "id": sid,
            "title": "Same",
            "topics": [{"id": "1", "title": "topic"}],
            "allowed": True,
        },
        rights={
            "collect": True,
            "index": True,
            "model": True,
            "mcp": True,
            "deliver": True,
            "basis": "test",
            "expires_at": "2099-01-01T00:00:00Z",
        }
        | rights,
    )


@pytest.fixture
def owner(tmp_path):
    path = tmp_path / "demo.db"
    app = create_app(Config(db_path=path, demo=True))
    local = "http://127.0.0.1:8765"
    client = TestClient(
        app, base_url=local, headers={"origin": local}, client=("127.0.0.1", 1)
    )
    assert client.post("/api/session", json={"init_data": ""}).status_code == 200
    store = Store(path, demo=True)
    register(store, "a")
    register(store, "b", since="2030-01-01")
    return client, store


def selection(store, sid, **fields):
    entry = next(d for d in store.catalog() if d["id"] == sid)
    return {"dialog_id": sid, "selection_version": entry["selection_version"]} | fields


def edit(store, *ids):
    versions = {
        s["id"]: s["selection_version"] for s in store.sources() if s["id"] in ids
    }
    return {"title": "Group", "source_ids": list(ids), "selection_versions": versions}


def folders(client):
    return client.get("/api/state").json()["folders"]


def batch(client, *rows, **target):
    return client.post("/api/sources/batch", json=dict(selections=list(rows), **target))


def test_defaults_and_append(owner):
    client, store = owner
    before = datetime.now(UTC).date() - timedelta(days=30)
    assert batch(client, selection(store, "a"), folder_title=" Group ").json() == {
        "ok": True
    }
    (first,) = folders(client)
    assert first["title"] == "Group" and first["source_ids"] == ["a"]
    target = {"folder_id": first["id"], "folder_version": first["version"]}
    assert batch(client, selection(store, "b"), **target).json() == {"ok": True}
    (current,) = folders(client)
    assert (
        current["source_ids"] == ["a", "b"] and current["version"] != first["version"]
    )
    a, b = sorted(store.sources(), key=lambda s: s["id"])
    assert (
        before.isoformat()
        <= a["since"]
        <= (datetime.now(UTC).date() - timedelta(days=30)).isoformat()
    )
    assert b["since"] == "2030-01-01"
    assert a["topic_ids"] == [] and a["context"] == a["label"] == ""
    register(store, "c")
    assert batch(client, selection(store, "c"), **target).status_code == 409
    assert len(store.sources()) == 2


@pytest.mark.parametrize(
    "change,status",
    [
        ({"since": "2020-01-01"}, 403),
        ({"since": "20300102"}, 422),
        ({"selection_version": "old"}, 409),
        ({"selection_version": None}, 409),
        ({"topic_ids": ["x"]}, 422),
        ({"topic_ids": ["1", "1"]}, 422),
        ({"context": "x" * 4001}, 422),
    ],
)
def test_bad_last_selection_rolls_back(owner, change, status):
    client, store = owner
    initial = store.catalog()
    assert (
        batch(
            client,
            selection(store, "a"),
            selection(store, "b", **change),
            folder_title="G",
        ).status_code
        == status
    )
    assert store.catalog() == initial and not folders(client)


def test_duplicate_and_blocked_sources(owner):
    client, store = owner
    a = selection(
        store, "a", since="2026-01-02", topic_ids=["1"], label="l", context="keep"
    )
    assert batch(client, a, a).status_code == 422
    assert batch(client, a).json() == {"ok": True}
    previous = store.sources()
    assert previous[0]["context"] == "keep" and previous[0]["topic_ids"] == ["1"]
    assert (
        batch(client, selection(store, "b"), selection(store, "a")).status_code == 409
    )
    (current,) = store.sources()
    assert current["selection_version"] == previous[0]["selection_version"]
    assert current["context"] == "keep" and current["topic_ids"] == ["1"]
    store.block("b", "blocked")
    assert batch(client, selection(store, "b")).status_code == 403


def test_multiple_folders_stale_edits_and_delete(owner):
    client, store = owner
    assert batch(client, selection(store, "a"), selection(store, "b")).is_success
    for ids in [("a",), ("b", "a")]:
        assert client.post("/api/folders", json=edit(store, *ids)).json() == {
            "ok": True
        }
    one, two = folders(client)
    assert one["id"] != two["id"]
    path = "/api/folders/" + one["id"]
    update = edit(store, "b") | {"title": "Renamed", "version": one["version"]}
    assert client.post(path, json=update).is_success
    assert client.post(path, json=update).status_code == 409
    assert (
        client.post(path + "/delete", json={"version": one["version"]}).status_code
        == 409
    )
    renamed, other = folders(client)
    assert (
        renamed["title"] == "Renamed"
        and renamed["source_ids"] == ["b"]
        and other == two
    )
    assert client.post(
        path + "/delete", json={"version": renamed["version"]}
    ).is_success
    assert folders(client) == [two] and len(store.sources()) == 2
    stale = edit(store, "a")
    store.action("a", "pause")
    assert client.post("/api/folders", json=stale).status_code == 409
    assert folders(client)[0]["version"] != two["version"]


def test_direct_store_changes_and_reopen(owner):
    client, store = owner
    assert batch(client, selection(store, "a"), folder_title="G").is_success
    assert client.post("/api/folders", json=edit(store, "a")).is_success
    before = folders(client)
    reopened = Store(store.path, demo=True)
    assert folders(client) == before
    reopened.prune(17)
    after = folders(client)
    assert all(x["version"] != y["version"] for x, y in zip(before, after, strict=True))
    reopened.action("a", "delete")
    reopened.select({"dialog_id": "a", "topic_ids": [], "since": "2026-01-01"})
    for current, old in zip(folders(client), after, strict=True):
        assert current["source_ids"] == [] and current["version"] != old["version"]
    reopened.erase()
    assert folders(client) == []


@pytest.mark.parametrize("route", ["/api/demo/reset", "/api/erase"])
def test_clear_empty_and_populated(owner, route):
    client, store = owner
    assert batch(client, selection(store, "a"), folder_title="G").is_success
    assert client.post("/api/folders", json=edit(store)).is_success
    assert client.post(route, json={}).is_success
    assert folders(client) == []


def test_legacy_database(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE data_state(singleton INTEGER PRIMARY KEY,demo INTEGER,connected INTEGER,
          retention INTEGER,created TEXT NOT NULL);
        INSERT INTO data_state VALUES(1,1,1,30,'2026-01-01T00:00:00+00:00');
        CREATE TABLE data_dialog(sid TEXT PRIMARY KEY,dialog TEXT NOT NULL,rights TEXT NOT NULL,
          expires TEXT,blocked TEXT,selection TEXT,paused TEXT,restoring INTEGER DEFAULT 0,
          complete INTEGER DEFAULT 0,total INTEGER,last_sync TEXT,error TEXT);
        INSERT INTO data_dialog(sid,dialog,rights,expires,selection) VALUES
          ('a','{"id":"a","title":"Old","topics":[]}','{"index":true,"collect":true,"model":false}',
           '2099-01-01T00:00:00+00:00','{"since":"2025-01-01","topic_ids":[],"context":"saved","label":""}');
        CREATE TABLE data_generation(sid TEXT PRIMARY KEY,token TEXT NOT NULL);
        INSERT INTO data_generation VALUES('','installation'),('a','original');
        CREATE TABLE data_message(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL, mid TEXT NOT NULL,
          topic TEXT, sent TEXT NOT NULL, edited TEXT, author TEXT, uid TEXT, body TEXT,
          link TEXT, version TEXT UNIQUE NOT NULL, review TEXT, UNIQUE(sid,mid));
        INSERT INTO data_message(sid,mid,sent,author,body,version)
          VALUES('a','1',strftime('%Y-%m-%dT%H:%M:%fZ','now'),'Test','Old message','message-v1');
        """)
    from assistant.folders import snapshot
    from assistant.settings import SettingsRepo

    config = Config(db_path=path, demo=True, demo_port=8991)
    store = Store(path, demo=True)
    assert snapshot(SettingsRepo(store, config)) == []
    assert store.sources()[0]["context"] == "saved"
    assert store.sources()[0]["selection_version"] == "installation:original"
    local = "http://127.0.0.1:8991"
    with TestClient(
        create_app(config),
        base_url=local,
        headers={"origin": local},
        client=("127.0.0.1", 1),
    ) as c:
        assert c.post("/api/session", json={"init_data": ""}).is_success
        (before,) = c.get("/api/state").json()["sources"]
        assert before["loaded"] == 1
        assert before["evidence_version"] == store.sources()[0]["evidence_version"]
        store.ingest("a", [{"id": "1", "deleted": True}])
        (after,) = c.get("/api/state").json()["sources"]
        assert after["loaded"] == 0
        assert after["evidence_version"] != before["evidence_version"]
        assert after["selection_version"] == before["selection_version"]


def test_max_batch_and_overflow(owner):
    client, store = owner
    ids = {f"synthetic-source-with-long-id-number-{i}" for i in range(500)}
    for sid in sorted(ids):
        register(store, sid)
    rows = [
        {
            "dialog_id": d["id"],
            "selection_version": d["selection_version"],
            "topic_ids": [],
            "context": "",
            "label": "",
            "since": "2026-01-01",
        }
        for d in store.catalog()
        if d["id"] in ids
    ]
    assert batch(client, *rows, selection(store, "a")).status_code == 422
    assert batch(client, *rows, folder_title="Big").is_success
    (full,) = folders(client)
    assert len(full["source_ids"]) == 500
    assert (
        batch(
            client,
            selection(store, "a"),
            folder_id=full["id"],
            folder_version=full["version"],
        ).status_code
        == 422
    )
    assert len(store.sources()) == 500 and folders(client) == [full]
    update = edit(store, *sorted(ids, reverse=True)) | {"version": full["version"]}
    assert client.post("/api/folders/" + full["id"], json=update).is_success
    assert folders(client)[0]["source_ids"] == update["source_ids"]


def test_storage_failure_leaves_no_folder_or_selections(owner):
    client, store = owner
    before = store.catalog()
    with store._db(write=True) as db:
        db.execute("""CREATE TRIGGER reject_member BEFORE INSERT ON data_member
                   WHEN new.sid='b' BEGIN SELECT raise(ABORT,'synthetic failure'); END""")
    response = batch(
        client, selection(store, "a"), selection(store, "b"), folder_title="G"
    )
    assert response.status_code == 500 and "synthetic failure" not in response.text
    assert store.catalog() == before and folders(client) == []


def test_invalid_folder_input(owner):
    client, store = owner
    a = selection(store, "a")
    for target in [
        {"folder_title": " "},
        {"folder_title": "x" * 65},
        {"folder_id": "x"},
        {"folder_version": "x"},
        {"folder_title": "g", "folder_id": "i", "folder_version": "v"},
    ]:
        assert batch(client, a, **target).status_code == 422
    assert batch(client).status_code == 422
    assert (
        client.post(
            "/api/folders",
            json={
                "title": "G",
                "source_ids": ["a"],
                "selection_versions": {"a": a["selection_version"]},
            },
        ).status_code
        == 409
    )
    assert not store.sources() and not folders(client)
