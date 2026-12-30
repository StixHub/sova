from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from assistant import answers, conversations, demo
from assistant.api import create_app
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store


@pytest.fixture
def repo(tmp_path):
    store = Store(tmp_path / "demo", demo=True)
    demo.seed(store)
    store.select(
        {
            "dialog_id": "practice",
            "topic_ids": [],
            "since": "2020-01-01",
            "label": "",
            "context": "",
        }
    )
    for _ in range(5):
        demo.advance(store)
    return SettingsRepo(store, Config(store.path, True))


def client(repo):
    origin = "http://127.0.0.1:8765"
    c = TestClient(
        create_app(repo.config),
        base_url=origin,
        client=("127.0.0.1", 1),
        headers={"origin": origin},
    )
    assert c.post("/api/session", json={"init_data": ""}).is_success
    return c


def body(q="Срок П-21?", cid=None, ids=None):
    return {
        "question": q,
        "source_ids": ids or [],
        "conversation_id": cid,
        "request_id": str(uuid4()),
    }


def send(c, data):
    response = c.post("/api/ask", json=data)
    assert response.is_success, response.text
    return response.json()


LIST = "/api/conversations"


def test_restart_existing_context_and_failed_retry(repo, monkeypatch):
    assert answers.ask(repo, "Срок П-22?")["sources"]
    c = client(repo)
    data = body()

    def fail(*args, **kwargs):
        raise RuntimeError("private-text")

    with monkeypatch.context() as patch:
        patch.setattr(answers, "ask", fail)
        response = c.post("/api/ask", json=data)
        assert response.status_code == 500 and "private-text" not in response.text
    assert c.get(LIST).json() == []
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: send(c, data), range(4)))
    assert all(r == results[0] for r in results)
    assert c.get(LIST).json()[0]["turn_count"] == 1
    assert "П-22" in answers.ask(repo, "А во сколько?")["text"]
    assert c.post("/api/new", json={}).is_success
    assert not answers.ask(repo, "А во сколько?")["sources"]
    assert send(c, data) == results[0]


def test_model_opt_out_and_uncited_context(repo, monkeypatch):
    c = client(repo)
    rows = repo.store.search("", source_ids=["practice"], limit=2)

    def generate(repo, question, scope, *, thread):
        thread.model = True
        thread.cited = {1}
        return {"sources": rows, "mode": "ai", "text": "Ответ [1]", "partial": False}

    monkeypatch.setattr(answers, "ask", generate)
    data = body()
    a = send(c, data)
    repo.update_settings(
        repo.settings() | {"model_enabled": False, "semantic_enabled": False}
    )
    assert send(c, data) == a
    repo.store.ingest("practice", [{"id": rows[1]["id"], "deleted": True}])
    assert c.get(LIST).json() == []
    assert c.post("/api/ask", json=data).status_code == 409


def test_explicit_scope_without_evidence_and_unrelated_dialog(repo):
    c = client(repo)
    a = send(c, body("П-56?", ids=["practice"]))
    b = send(c, body("П-57?"))
    assert not a["sources"] and not b["sources"]
    repo.store.action("practice", "delete")
    assert [r["id"] for r in c.get(LIST).json()] == [b["conversation_id"]]
    assert c.post("/api/demo/reset", json={}).is_success
    assert c.get(LIST).json() == []


def test_competing_continuations(repo, monkeypatch):
    c = client(repo)
    cid = send(c, body())["conversation_id"]
    original = answers.ask
    late = body("А у другой?", cid)
    winner = body("А во сколько?", cid)
    # Avoid serializing these independent requests on the same retry lock.
    while hash(late["request_id"]) % 64 == hash(winner["request_id"]) % 64:
        winner = body("А во сколько?", cid)

    def race(*args, **kwargs):
        answer = original(*args, **kwargs)
        if args[1] == late["question"]:
            send(c, winner)
        return answer

    monkeypatch.setattr(answers, "ask", race)
    assert c.post("/api/ask", json=late).status_code == 409
    turns = c.get(f"{LIST}/{cid}").json()["turns"]
    assert len(turns) == 2 and turns[-1]["question"] == winner["question"]


def test_threads_restart_and_retry(repo):
    c = client(repo)
    data = body()
    a = send(c, data)
    b = send(c, body("Срок П-22?", ids=["practice"]))
    cid = a["conversation_id"]
    c = client(repo)
    more = send(c, body("А во сколько?", cid))
    assert "П-21" in more["text"] and "П-22" not in more["text"]
    assert send(c, data) == a
    first, second = c.get(LIST).json()
    assert first["id"] == cid and first["title"] == data["question"]
    assert first["turn_count"] == 2 and first["source_ids"] == []
    assert datetime.fromisoformat(first["updated_at"]).tzinfo
    assert second["id"] == b["conversation_id"]
    detail = c.get(f"{LIST}/{cid}").json()
    turns = detail.pop("turns")
    assert detail == first
    assert [t["id"] for t in turns] == [a["turn_id"], more["turn_id"]]
    assert a["created_at"] == turns[0]["created_at"] == send(c, data)["created_at"]
    assert datetime.fromisoformat(a["created_at"]).tzinfo
    assert more["created_at"] == turns[1]["created_at"] == first["updated_at"]
    assert turns[0]["answer"] == {
        k: v
        for k, v in a.items()
        if k not in ("turn_id", "conversation_id", "created_at")
    }
    assert c.post("/api/ask", json=data | {"question": "other"}).status_code == 409
    assert c.post("/api/ask", json=body(cid=cid, ids=["practice"])).status_code == 409
    assert c.post("/api/ask", json=body(ids=["unknown"])).status_code == 403
    assert c.post(f"{LIST}/{cid}/delete", json={}).json() == {"ok": True}
    assert c.post("/api/ask", json=data).status_code == 409
    assert c.get(f"{LIST}/{cid}").status_code == 404
    assert c.get(LIST).json() == [second]
    assert c.post(LIST + "/clear", json={}).json() == {"ok": True}
    assert c.get(LIST).json() == []


def test_channels_and_validation(repo):
    c = client(repo)
    legacy = {"question": "Срок П-21?", "source_ids": []}
    for patch in (
        {"conversation_id": None},
        {"request_id": str(uuid4())},
        {"request_id": "bad", "conversation_id": None},
    ):
        assert c.post("/api/ask", json=legacy | patch).status_code == 422
    a = send(c, legacy)
    assert "conversation_id" not in a
    assert answers.ask(repo, "Срок П-22?", delivery=True)["sources"]
    answers.ask(repo, "итоги", messages=a["sources"])
    assert c.get(LIST).json() == []
    assert not send(c, body("А во сколько?"))["sources"]
    answers.reset_bot(repo)
    assert not answers.ask(repo, "А во сколько?", delivery=True)["sources"]
    assert "П-21" in send(c, legacy | {"question": "А во сколько?"})["text"]
    assert len(c.get(LIST).json()) == 1
    answers.reset(repo)
    assert not c.get(LIST).json()


@pytest.mark.parametrize(
    "event", ["edit", "delete", "withdraw", "erase", "expire", "pause"]
)
def test_archived_evidence_revokes_whole_dialog(repo, event):
    c = client(repo)
    data = body()
    a = send(c, data)
    send(c, body("А у другой?", a["conversation_id"]))
    m = a["sources"][0]
    store = repo.store
    if event == "edit":
        store.ingest(
            "practice",
            [
                m
                | {
                    "author_id": m["author"],
                    "text": "updated",
                    "edited_at": datetime.now(UTC).isoformat(),
                }
            ],
        )
    elif event == "delete":
        store.ingest("practice", [{"id": m["id"], "deleted": True}])
    elif event == "expire":
        with store._db(True) as db:
            db.execute(
                "UPDATE data_dialog SET expires=?",
                ((datetime.now(UTC) - timedelta(days=1)).isoformat(),),
            )
    elif event == "erase":
        store.erase()
    else:
        store.action("practice", "delete" if event == "withdraw" else "pause")
    assert c.get(LIST).json() == []
    assert c.get(f"{LIST}/{a['conversation_id']}").status_code == 404
    if event == "pause":
        store.action("practice", "resume")
        store.progress("practice", complete=True)
        assert send(c, data) == a
        assert c.get(LIST).json()[0]["turn_count"] == 2
        return
    assert c.post("/api/ask", json=data).status_code == 409
    with store._db() as db:
        assert not db.execute("SELECT 1 FROM conversation_turn").fetchone()


@pytest.mark.parametrize("event", ["delete", "clear", "change"])
def test_late_answer(repo, monkeypatch, event):
    c = client(repo)
    a = send(c, body())
    cid = a["conversation_id"]
    original = answers.ask

    def race(*args, **kwargs):
        result = original(*args, **kwargs)
        if event == "change":
            repo.store.action("practice", "pause")
        else:
            url = f"{LIST}/{cid}/delete" if event == "delete" else LIST + "/clear"
            assert c.post(url, json={}).is_success
        return result

    monkeypatch.setattr(answers, "ask", race)
    data = body("А у другой?", None if event == "clear" else cid)
    assert c.post("/api/ask", json=data).status_code == 409
    assert not c.get(LIST).json()
    if event == "clear":
        monkeypatch.setattr(answers, "ask", original)
        assert c.post("/api/ask", json=data).status_code == 409


def test_shorter_retention_and_stale_detail(repo, monkeypatch):
    c = client(repo)
    a = send(c, body("П-56?"))
    assert not a["sources"]
    repo.store.prune(5)
    assert c.get(LIST).json()
    monkeypatch.setattr(
        conversations, "_now", lambda: datetime.now(UTC) + timedelta(days=6)
    )
    assert c.get(f"{LIST}/{a['conversation_id']}").status_code == 404
    with repo.store._db() as db:
        assert not db.execute("SELECT title FROM conversation").fetchall()
    assert not c.get(LIST).json()


def test_limits(repo, monkeypatch):
    c = client(repo)
    monkeypatch.setattr(conversations, "MAX_THREADS", 2)
    monkeypatch.setattr(conversations, "MAX_TURNS", 2)
    first = send(c, body())["conversation_id"]
    second = send(c, body())["conversation_id"]
    more = body("А у другой?", first)
    send(c, more)
    assert c.post("/api/ask", json=body(cid=first)).status_code == 409
    send(c, more)
    send(c, body())
    assert c.get(f"{LIST}/{second}").status_code == 404
    assert len(c.get(LIST).json()) == 2
    monkeypatch.setattr(
        conversations, "_now", lambda: datetime.now(UTC) + timedelta(days=31)
    )
    assert c.get(LIST).json() == []
