from datetime import UTC, datetime, timedelta

import pytest

from assistant import answers, demo, digests
from assistant.auth import Sessions
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store


def test_personal_isolation(tmp_path):
    store = Store(tmp_path / "db")
    demo.seed(store)
    demo.advance(store)
    assert not store.catalog() and not store.connected()
    with pytest.raises(PermissionError):
        Store(store.path, demo=True)


def test_demo_progress(tmp_path):
    store = Store(tmp_path / "db", demo=True)
    demo.seed(store)
    demo.seed(store)
    assert not store.sources()
    assert {d["id"] for d in store.catalog()} == SCHOOL | set(STUDIO)
    since = (datetime.now(UTC) - timedelta(days=7)).date().isoformat()
    for dialog in store.catalog():
        store.select(
            {
                "dialog_id": dialog["id"],
                "topic_ids": [],
                "since": since,
                "label": "",
                "context": "",
            }
        )
    demo.advance(store)
    assert store.search("") and store.sources()[0]["status"] == "loading"
    store = Store(store.path, demo=True)
    for _ in range(4):
        demo.advance(store)
    assert all(s["status"] == "ready" and s["reviewed"] for s in store.sources())
    assert all(m["link"] is None for m in store.search(""))
    assert any("23 декабря" in m["text"] for m in store.search("дедлайн П-21"))
    assert any("20 декабря" in m["text"] for m in store.search("П-22"))
    assert store.search("подпись")
    store.erase()
    assert not store.catalog() and not store.search("")


def test_deadline_search_returns_correct_group_first(tmp_path):
    store = Store(tmp_path / "demo", demo=True)
    demo.seed(store)
    store.select(
        {"dialog_id": "practice", "topic_ids": ["reports"], "since": "2020-01-01"}
    )
    for _ in range(3):
        demo.advance(store)
    assert "23 декабря" in store.search("срок П-21")[0]["text"]
    assert "20 декабря" in store.search("срок П-22")[0]["text"]
    assert not store.search("подпись")


def test_demo_retention_changes_denominator(tmp_path):
    store = Store(tmp_path / "demo", demo=True)
    demo.seed(store)
    store.select({"dialog_id": "practice", "topic_ids": [], "since": "2020-01-01"})
    for _ in range(3):
        demo.advance(store)
    store.prune(1)
    demo.advance(store)
    source = store.sources()[0]
    assert source["status"] == "ready"
    assert source["total"] == source["loaded"] == source["review_total"] == 3
    assert source["semantic_total"] is None


SCHOOL = {"practice", "office", "lab", "project", "library", "course"}
STUDIO = {
    "studio-orders": ("заказ", "Какой тираж согласовал клиент?", "800 открыток"),
    "studio-team": ("команда", "Когда встреча с заказчиком?", "14:30 МСК"),
    "studio-budget": ("бюджет", "Какой лимит на рекламу?", "35 000 ₽"),
}


def schedule(ids):
    return {
        "title": "Итоги",
        "source_ids": ids,
        "days": [1],
        "time": "10:00",
        "timezone": "Europe/Moscow",
        "prompt": "",
        "delivery": "notice",
        "enabled": True,
    }


@pytest.fixture
def studio(tmp_path):
    cfg = Config(tmp_path / "demo", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    for dialog in store.catalog():
        store.select(
            {"dialog_id": dialog["id"], "topic_ids": [], "since": "2020-01-01"}
        )
    for _ in range(4):
        demo.advance(store)
    return repo


@pytest.mark.parametrize("sid", STUDIO)
def test_studio_question_within_chat_and_folder(studio, sid):
    title, question, fact = STUDIO[sid]
    catalog = {d["id"]: d for d in studio.store.catalog()}
    assert sid in catalog
    dialog = catalog[sid]
    assert dialog["title"].startswith("Студия") and title in dialog["title"].lower()
    assert dialog["kind"] == "group" and not dialog["topics"]
    for scope in ([sid], list(STUDIO)):
        result = answers.ask(studio, question, scope)
        assert fact in result["text"]
        assert {m["source_id"] for m in result["sources"]} == {sid}
        assert fact in result["sources"][0]["text"]


def test_separate_digest_evidence(studio):
    assert set(STUDIO) <= {s["id"] for s in studio.store.sources()}
    business = digests.preview(studio, schedule(list(STUDIO)))
    school = digests.preview(studio, schedule(sorted(SCHOOL)))
    assert {m["source_id"] for m in business["sources"]} == set(STUDIO)
    assert business["text"].split("\n\n")[1:] == [
        f"{m['text']} [{i}]" for i, m in enumerate(business["sources"], 1)
    ]
    assert {m["source_id"] for m in school["sources"]} <= SCHOOL
    assert "П-21" in school["text"] and "П-21" not in business["text"]
    for _, _, fact in STUDIO.values():
        assert fact in business["text"] and fact not in school["text"]


@pytest.mark.parametrize("connected", [True, False])
def test_upgrade_only_adds_missing_chats(tmp_path, connected):
    cfg = Config(tmp_path / "demo", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    with store._db(True) as db:
        db.execute("DELETE FROM data_dialog WHERE sid LIKE 'studio-%'")
    store.select(
        {"dialog_id": "practice", "topic_ids": ["reports"], "since": "2020-01-01"}
    )
    for _ in range(4):
        demo.advance(store)
    repo.save_digest(schedule(["practice"]))
    repo.grant(
        {
            "label": "Local",
            "scopes": [{"source_id": "practice", "topic_ids": ["reports"]}],
        }
    )
    Sessions(cfg).login("")
    if not connected:
        store.set_connected(False)

    def snapshot():
        with store._db() as db:
            return [
                db.execute(
                    "SELECT * FROM data_dialog WHERE sid NOT LIKE 'studio-%' ORDER BY sid"
                ).fetchall(),
                *(
                    db.execute(f"SELECT * FROM {table}").fetchall()
                    for table in (
                        "data_state",
                        "data_message",
                        "mini_items",
                        "mini_sessions",
                    )
                ),
                db.execute(
                    "SELECT * FROM data_generation WHERE sid NOT LIKE 'studio-%' ORDER BY sid"
                ).fetchall(),
            ]

    before = snapshot()
    demo.seed(Store(store.path, demo=True))
    assert {d["id"] for d in store.catalog()} == SCHOOL | set(STUDIO)
    assert store.connected() is connected
    assert snapshot() == before


def test_old_installation_gets_recent_studio_messages(tmp_path):
    store = Store(tmp_path / "demo", demo=True)
    demo.seed(store)
    old = (datetime.now(UTC) - timedelta(days=90)).isoformat()
    with store._db(True) as db:
        db.execute("DELETE FROM data_dialog WHERE sid LIKE 'studio-%'")
        db.execute("UPDATE data_state SET created=?", (old,))
    demo.seed(store)
    since = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    for sid in STUDIO:
        store.select({"dialog_id": sid, "topic_ids": [], "since": since})
    demo.advance(store)
    first = store.search("")
    assert {m["source_id"] for m in first} == set(STUDIO)
    demo.seed(store)
    for _ in range(3):
        demo.advance(store)
    for m in first:
        assert store.message(m["source_id"], m["id"])["sent_at"] == m["sent_at"]
