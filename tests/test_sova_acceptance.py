"""In-process Sova journeys. Run pytest -s to see local timing and size samples."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import uuid4

from test_acceptance import client, get, launch, post, ready

from assistant.config import Config
from assistant.store import Store


def personal(path):
    return Config(
        path,
        False,
        owner_id="42",
        bot_token="synthetic-only",
        webapp_url="https://sova.example.org",
    )


def approve(store, sid):
    store.register(
        {"id": sid, "kind": "group", "title": sid, "topics": [], "allowed": True},
        rights={
            "collect": True,
            "index": True,
            "model": True,
            "deliver": False,
            "mcp": False,
            "authors": ["1"],
            "basis": "fixture",
            "expires_at": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
        },
    )


def selections(c, ids):
    catalog = {d["id"]: d["selection_version"] for d in get(c, "catalog")}
    return [{"dialog_id": sid, "selection_version": catalog[sid]} for sid in ids]


def versions(state):
    return {s["id"]: s["selection_version"] for s in state["sources"]}


def ask(c, ids, question, cid=None):
    return post(
        c,
        "ask",
        source_ids=ids,
        question=question,
        conversation_id=cid,
        request_id=str(uuid4()),
    )


def test_large_personal_installation(tmp_path):
    cfg = personal(tmp_path / "owner.db")
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))
        store = Store(cfg.db_path)
        store.set_connected(True)
        ids = [f"group-{i:03}" for i in range(520)]
        # Keep SQLite from tearing down the WAL between fixture registrations.
        with closing(sqlite3.connect(cfg.db_path)) as db:
            db.execute("SELECT COUNT(*) FROM data_dialog").fetchone()
            for sid in ids:
                approve(store, sid)
        rows = selections(c, ids)
        selected = ids[:300]
        start = perf_counter()
        assert post(c, "sources/batch", selections=rows[:300], folder_title="ВШЭ") == {
            "ok": True
        }
        batch_ms = (perf_counter() - start) * 1000
        polls = []
        for _ in range(3):
            start = perf_counter()
            response = c.get("/api/state")
            polls.append(round((perf_counter() - start) * 1000, 2))
            response.raise_for_status()
            state = response.json()
            assert set(versions(state)) == set(selected)
        size = sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file())
        print(
            f"520 catalog, 300 selected: batch={batch_ms:.2f} ms, state={polls} ms, "
            f"response={len(response.content)} bytes, directory={size} bytes"
        )
        (first,) = state["folders"]
        assert set(first["source_ids"]) == set(selected)
        post(
            c,
            "digests",
            title="ВШЭ",
            source_ids=first["source_ids"],
            days=[1],
            time="09:00",
            timezone="Europe/Moscow",
            prompt="Сроки",
            delivery="notice",
            enabled=True,
        )
        overlap = selected[150:]
        current = versions(state)
        post(
            c,
            "folders",
            title="Проекты",
            source_ids=overlap,
            selection_versions={sid: current[sid] for sid in overlap},
        )
        post(
            c,
            "sources/batch",
            selections=rows[300:301],
            folder_id=first["id"],
            folder_version=first["version"],
        )
        state = get(c, "state")
        assert {f["title"]: set(f["source_ids"]) for f in state["folders"]} == {
            "ВШЭ": set(ids[:301]),
            "Проекты": set(overlap),
        }
        (digest,) = state["digests"]
        assert set(digest["source_ids"]) == set(selected)

        sid = overlap[0]
        other = selected[0]
        for source, word in [(sid, "Лазурь"), (other, "Гранит")]:
            assert (
                store.ingest(
                    source,
                    [
                        {
                            "id": "1",
                            "author": "Ира",
                            "author_id": "1",
                            "topic_id": None,
                            "link": None,
                            "sent_at": datetime.now(UTC).isoformat(),
                            "text": f"Проект {word}",
                        }
                    ],
                )
                == 1
            )
            store.progress(source, complete=True)
        a = ask(c, overlap, "Проект")
        b = ask(c, [other], "Проект")
        for answer, source, excluded in [(a, sid, "Гранит"), (b, other, "Лазурь")]:
            assert {m["source_id"] for m in answer["sources"]} == {source}
            assert excluded not in str(answer)
        store.block(sid, "Отзыв")
        assert not get(c, "search", q="Лазурь", source_id=sid)
        assert (
            c.post(
                "/api/ask",
                json={
                    "question": "Проект",
                    "source_ids": overlap,
                    "conversation_id": None,
                    "request_id": str(uuid4()),
                },
            ).status_code
            == 403
        )
        assert [t["id"] for t in get(c, "conversations")] == [b["conversation_id"]]
        post(
            c, f"sources/{sid}/delete", selection_version=versions(get(c, "state"))[sid]
        )
        approve(store, sid)
        post(c, "sources/batch", selections=selections(c, [sid]))
        state = get(c, "state")
        assert sid in versions(state)
        assert {f["title"]: set(f["source_ids"]) for f in state["folders"]} == {
            "ВШЭ": set(ids[:301]) - {sid},
            "Проекты": set(overlap) - {sid},
        }
        assert c.get("/api/conversations/" + a["conversation_id"]).status_code == 404
        assert "Гранит" in str(get(c, "conversations/" + b["conversation_id"]))


def test_demo_interleaved_questions(tmp_path):
    with client(Config(tmp_path / "demo.db", True)) as c:
        post(c, "session", init_data="")
        for sid in ("practice", "office"):
            post(c, "sources/batch", selections=selections(c, [sid]), folder_title=sid)
        ready(c)
        scopes = {f["title"]: f["source_ids"] for f in get(c, "state")["folders"]}
        a = ask(c, scopes["practice"], "Срок П-21?")
        b = ask(c, scopes["office"], "Справки об обучении")
        follow = ask(c, scopes["practice"], "А во сколько?", a["conversation_id"])
        other = ask(c, scopes["practice"], "А для другой группы?", a["conversation_id"])
        for answer, scope, expected, excluded in [
            (a, "practice", "23 декабря 18:00 МСК", "204"),
            (b, "office", "204", "П-21"),
            (follow, "practice", "23 декабря 18:00 МСК", "204"),
            (other, "practice", "20 декабря", "23 декабря"),
        ]:
            assert answer["mode"] == "demo" and expected in answer["text"]
            assert excluded not in answer["text"]
            assert {m["source_id"] for m in answer["sources"]} == {scope}
        detail = get(c, "conversations/" + a["conversation_id"])
        assert [t["id"] for t in detail["turns"]] == [
            r["turn_id"] for r in (a, follow, other)
        ]
        assert "П-22" in detail["turns"][-1]["answer"]["text"]


def test_pre_sova_owner_upgrade(tmp_path):
    cfg = personal(tmp_path / "legacy.db")
    # Pre-folder tables with a saved selection and its original optimistic lock.
    with closing(sqlite3.connect(cfg.db_path)) as db:
        db.executescript("""
            CREATE TABLE data_state(singleton INTEGER PRIMARY KEY,demo INTEGER,connected INTEGER,
              retention INTEGER,created TEXT NOT NULL);
            INSERT INTO data_state VALUES(1,0,1,90,'2026-01-01T00:00:00+00:00');
            CREATE TABLE data_dialog(sid TEXT PRIMARY KEY,dialog TEXT NOT NULL,rights TEXT NOT NULL,
              expires TEXT,blocked TEXT,selection TEXT,paused TEXT,restoring INTEGER DEFAULT 0,
              complete INTEGER DEFAULT 0,total INTEGER,last_sync TEXT,error TEXT);
            INSERT INTO data_dialog(sid,dialog,rights,expires,selection) VALUES
              ('old','{"id":"old","kind":"group","title":"Архив","topics":[],"allowed":true}',
               '{"index":true,"collect":true,"model":false,"deliver":false,"mcp":false,"authors":["1"],"basis":"fixture","expires_at":"2099-01-01T00:00:00Z"}',
               '2099-01-01T00:00:00Z','{"since":"2025-01-01","topic_ids":[],"context":"saved","label":""}');
            CREATE TABLE data_generation(sid TEXT PRIMARY KEY,token TEXT NOT NULL);
            INSERT INTO data_generation VALUES('','installation'),('old','original');
        """)
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))
        state = get(c, "state")
        assert not state["folders"] and not get(c, "conversations")
        assert versions(state) == {"old": "installation:original"}
        post(
            c,
            "folders",
            title="Архив",
            source_ids=["old"],
            selection_versions=versions(state),
        )
        (folder,) = get(c, "state")["folders"]
        approve(Store(cfg.db_path), "new")
        post(
            c,
            "sources/batch",
            selections=selections(c, ["new"]),
            folder_id=folder["id"],
            folder_version=folder["version"],
        )
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg, nonce="restart"))
        state = get(c, "state")
        (folder,) = state["folders"]
        assert set(folder["source_ids"]) == {"old", "new"}
        old = next(s for s in state["sources"] if s["id"] == "old")
        assert old["context"] == "saved" and not old["model_allowed"]
        assert old["selection_version"] == "installation:original"
