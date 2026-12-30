"""Synthetic telegram-monitor DB. No chat records, identifiers or tokens from the host."""

import sqlite3
from datetime import UTC, datetime, timedelta

import legacy_archive as study_sync
import pytest

from assistant import folders
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store, _iso


def create_snapshot(path, now):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE chats(id,telegram_chat_id,alias,title,enabled,topic_policy);
        INSERT INTO chats VALUES
            (1,-1000000000123,'news','Деканат',1,'all'),
            (2,-456,'team','Проект',1,'only'),
            (3,-789,'other','Чужие',1,'all');
        CREATE TABLE topics(chat_id,topic_id,title);
        INSERT INTO topics VALUES (1,1,'Общая'),(1,9,'ВКР'),(2,7,'Группа'),(2,12,'Закрытая');
        CREATE TABLE allowed_topics(chat_id,topic_key);
        INSERT INTO allowed_topics VALUES (2,7);
        CREATE TABLE ingestion_state(chat_id,initial_backfill_complete,last_success_at,last_error);
        CREATE TABLE messages(chat_id,message_id,topic_id,sender_id,sender_name,sent_at,edited_at,text,
            reply_to_message_id,permalink,media_kind,media_name,content_hash,ingested_at,deleted_at,policy_excluded_at);
        """)
        db.executemany(
            "INSERT INTO ingestion_state VALUES(?,1,?,NULL)",
            [(i, _iso(now)) for i in [1, 2, 3]],
        )
        for i, (chat, topic, body) in enumerate(
            [
                (1, 1, "Деканат. ВКР нужно сдать на этой неделе"),
                (1, 9, "Форма заявления на практику"),
                (2, 7, "Группа. Берём проект"),
                (2, 12, "Лишнее секретное"),
                (3, None, "Лишнее секретное"),
                (1, 1, "Лишнее удалённое"),
                (1, 1, "Лишнее исключённое"),
                (1, 1, "Лишнее раннее"),
                (1, 9, ""),
            ],
            1,
        ):
            sent = _iso(now - timedelta(days=60 if i == 8 else 1))
            link = f"https://t.me/c/123/{i}" if chat == 1 else None
            if i == 2:
                link = "https://t.me/c/999/2"
            db.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    chat,
                    i,
                    topic,
                    None if i == 1 else 77,
                    "Автор",
                    sent,
                    None,
                    body,
                    None,
                    link,
                    "MessageMediaDocument" if i == 9 else None,
                    "Программа.pdf" if i == 9 else None,
                    f"hash-{i}",
                    sent,
                    sent if i == 6 else None,
                    sent if i == 7 else None,
                ),
            )


@pytest.fixture
def study(tmp_path):
    now = datetime.now(UTC)
    source = tmp_path / "monitor.db"
    create_snapshot(source, now)
    config = Config(
        tmp_path / "sova.db",
        False,
        owner_id="42",
        bot_token="synthetic",
        webapp_url="https://app.example.org/",
    )
    repo = SettingsRepo(Store(config.db_path), config, authoritative=True)
    policy = {
        "owner": "42",
        "since": (now.date() - timedelta(days=30)).isoformat(),
        "until": _iso(now + timedelta(days=120)),
        "folder": "Учёба",
        "chats": {
            "news": {"peer": -1000000000123, "role": "official"},
            "team": {"peer": -456, "role": "group"},
        },
    }
    return repo, source, policy


def test_import_excludes_out_of_scope_and_is_never_an_ai_or_mcp_grant(study):
    repo, source, policy = study
    store = repo.store
    before = source.read_bytes()
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, policy)
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, dict(policy, owner="43"), enroll=True)
    assert not store.connected()
    study_sync.refresh(repo, source, policy, enroll=True)
    assert source.read_bytes() == before
    assert {s["id"]: s["loaded"] for s in store.sources()} == {"news": 3, "team": 1}
    assert [s["title"] for s in folders.snapshot(repo)] == ["Учёба"]
    assert set(folders.snapshot(repo)[0]["source_ids"]) == {"news", "team"}
    assert store.message("news", "1")["link"] == "https://t.me/c/123/1"
    assert store.message("news", "2")["link"] is None
    assert store.search("Программа")[0]["id"] == "9"
    assert not store.search("Лишнее")
    assert not store.allowed("news", "model") and not store.allowed("news", "mcp")
    assert store.allowed("news", "deliver")
    assert len(store.catalog()) == 2
    assert store.catalog()[1]["topics"] == [{"id": "7", "title": "Группа"}]
    assert not store.pending()
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, policy, enroll=True)


def test_refresh_is_incremental_revocable_and_preserves_owner_selections(study):
    repo, source, policy = study
    store = repo.store
    study_sync.refresh(repo, source, policy, enroll=True)
    first = store.sources()[0]
    target = store.message("news", "2")
    study_sync.refresh(repo, source, policy)
    assert store.message("news", "2") == target
    assert first["selection_version"] == store.sources()[0]["selection_version"]
    store.action("team", "pause")
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET deleted_at='gone' WHERE message_id=1")
        db.execute(
            "UPDATE messages SET text='Новая дата',content_hash='r2' WHERE message_id=2"
        )
        db.execute("UPDATE messages SET policy_excluded_at='gone' WHERE message_id=3")
        db.execute(
            "INSERT INTO messages SELECT chat_id,13,topic_id,sender_id,sender_name,sent_at,NULL,'Новое',NULL,NULL,NULL,NULL,'r3',ingested_at,NULL,NULL FROM messages WHERE message_id=3"
        )
    study_sync.refresh(repo, source, policy)
    assert not store.evidence_valid([target])
    assert not store.search("Группа") and not store.search("Новое")
    assert store.search("Новая")[0]["id"] == "2"
    assert first["evidence_version"] != store.sources()[0]["evidence_version"]
    assert first["selection_version"] == store.sources()[0]["selection_version"]
    store.action("team", "resume")
    store.select(
        {
            "dialog_id": "news",
            "topic_ids": ["9"],
            "since": policy["since"],
            "label": "Мой деканат",
        }
    )
    study_sync.refresh(repo, source, policy)
    assert store.search("Новое")[0]["id"] == "13"
    assert store.sources()[0]["label"] == "Мой деканат"
    store.action("news", "delete")
    study_sync.refresh(repo, source, policy)
    assert not store.search("Новая")
    assert [s["id"] for s in store.sources()] == ["team"]
    store.erase()
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, policy)
    assert not store.connected() and not store.catalog()


@pytest.mark.parametrize(
    "event",
    [
        "UPDATE chats SET enabled=0 WHERE id=1",
        "UPDATE chats SET telegram_chat_id=-1000000000124 WHERE id=1",
        "DELETE FROM chats WHERE id=1",
    ],
)
def test_upstream_withdrawal_purges_and_cannot_reselect(study, event):
    repo, source, policy = study
    study_sync.refresh(repo, source, policy, enroll=True)
    with sqlite3.connect(source) as db:
        db.execute(event)
    study_sync.refresh(repo, source, policy)
    assert repo.store.sources()[0]["status"] == "blocked"
    assert repo.store.sources()[0]["loaded"] == 0
    assert repo.store.search("Группа")
    assert not repo.store.search("ВКР")
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE chats SET enabled=1,telegram_chat_id=-1000000000123 WHERE id=1"
        )
    study_sync.refresh(repo, source, policy)
    assert not repo.store.allowed("news", "read")


def test_stopped_bridge_fails_closed_and_disconnect_is_durable(study):
    repo, source, policy = study
    study_sync.refresh(repo, source, policy, enroll=True)
    with repo.store._db(True) as db:
        db.execute("UPDATE study_binding SET valid_until=''")
    assert not repo.store.connected()
    assert not repo.store.search("практику")
    assert not repo.store.allowed("news", "deliver")
    study_sync.refresh(repo, source, policy)
    assert repo.store.connected()
    repo.store.set_connected(False)
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, policy)
    assert not repo.store.connected()
    with repo.store._db() as db:
        assert not db.execute("SELECT * FROM study_binding").fetchall()


def test_stale_snapshot_and_unknown_policy_fail_closed(study):
    import os

    repo, source, policy = study
    with pytest.raises((ValueError, PermissionError)):
        study_sync.refresh(repo, source, dict(policy, model=True), enroll=True)
    os.utime(source, (1000, 1000))
    with pytest.raises(PermissionError):
        study_sync.refresh(repo, source, policy, enroll=True)
    assert not repo.store.connected()


def example_facts(source):
    import json

    review = source.with_name("review.db")
    with sqlite3.connect(source) as incoming:
        incoming.row_factory = sqlite3.Row
        raw = dict(
            incoming.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
        )
        second = dict(
            incoming.execute("SELECT * FROM messages WHERE message_id=2").fetchone()
        )
    with sqlite3.connect(review) as db:
        db.execute(
            "CREATE TABLE cards(stream_key,updated_at,items_json,sources_json,current)"
        )
        db.execute("CREATE TABLE stream_state(stream_key,chat_id,chat_alias,topic_id)")
        db.execute("INSERT INTO stream_state VALUES('a',1,'news',1)")
        item = {
            "kind": "deadline",
            "title": "Срок ВКР",
            "summary": "Проверить срок подачи",
            "urgency": "high",
            "source_message_ids": [1],
            "deadline_at": _iso(datetime.now(UTC) + timedelta(days=1)),
        }
        db.execute(
            "INSERT INTO cards VALUES ('a',?,?,?,1)",
            (_iso(datetime.now(UTC)), json.dumps([item]), json.dumps([raw])),
        )
    archive = source.with_name("map.json")
    archive.write_text(
        json.dumps(
            {
                "freshness": {"valid_at": _iso(datetime.now(UTC) - timedelta(days=1))},
                "sections": [
                    {
                        "title": "Условия практики",
                        "summary": "Использовать форму",
                        "status": "confirmed",
                        "source_refs": ["news:2"],
                    }
                ],
                "source_ledger": [second | {"ref": "news:2", "chat_alias": "news"}],
            }
        )
    )
    note = source.with_name("status.md")
    note.write_text("## Подтверждения\nФорма уже отправлена. Не напоминать.")
    return {"review": review, "archive": archive, "notes": note}


def active_counts(repo):
    with repo.store._db() as db:
        return (
            db.execute("SELECT count(*) FROM study_fact").fetchone()[0],
            db.execute("SELECT count(*) FROM study_note").fetchone()[0],
        )


def test_notes_and_cards_follow_validated_inputs_and_erasure(study):
    repo, source, policy = study
    materials = example_facts(source)
    study_sync.refresh(repo, source, policy, enroll=True, **materials)
    assert active_counts(repo) == (2, 1)
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET content_hash='different' WHERE message_id=1")
    study_sync.refresh(repo, source, policy, **materials)
    assert active_counts(repo) == (1, 1)
    repo.store.action("news", "delete")
    assert active_counts(repo) == (0, 0)
    study_sync.refresh(repo, source, policy, **materials)
    assert active_counts(repo) == (0, 0)
    repo.store.erase()
    assert active_counts(repo) == (0, 0)


@pytest.mark.parametrize(
    "event",
    [
        "UPDATE messages SET sender_name='Другой' WHERE message_id=1",
        "UPDATE messages SET topic_id=9 WHERE message_id=1",
        "UPDATE messages SET text='другой текст' WHERE message_id=1",
        "UPDATE messages SET deleted_at='gone' WHERE message_id=1",
    ],
)
def test_review_never_keeps_a_revised_fact(study, event):
    repo, source, policy = study
    aux = example_facts(source)
    with sqlite3.connect(source) as db:
        db.execute(event)
    study_sync.refresh(repo, source, policy, enroll=True, **aux)
    assert active_counts(repo) == (1, 1)


def test_card_must_be_grounded_in_current_stream(study):
    repo, source, policy = study
    aux = example_facts(source)
    with sqlite3.connect(aux["review"]) as db:
        db.execute(
            "UPDATE cards SET items_json=json_set(items_json,'$[0].source_message_ids[0]',2)"
        )
    study_sync.refresh(repo, source, policy, enroll=True, **aux)
    assert active_counts(repo) == (1, 1)
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET deleted_at='gone' WHERE message_id=2")
    study_sync.refresh(repo, source, policy, **aux)
    assert active_counts(repo) == (0, 1)
    repo.store.set_connected(False)
    assert active_counts(repo) == (0, 0)


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        ("2027-01-02", "2027-01-02"),
        ("2027-01-02T18:00:00", "2027-01-02T15:00:00.000000Z"),
        ("2027-01-02T18:00:00+05:00", "2027-01-02T13:00:00.000000Z"),
    ],
)
def test_review_does_not_invent_hours_or_assume_utc(study, stamp, expected):
    repo, source, policy = study
    aux = example_facts(source)
    with sqlite3.connect(aux["review"]) as db:
        db.execute(
            "UPDATE cards SET items_json=json_set(items_json,'$[0].deadline_at',?)",
            (stamp,),
        )
    study_sync.refresh(repo, source, policy, enroll=True, **aux)
    with repo.store._db() as db:
        assert (
            db.execute(
                "select json_extract(info,'$.deadline_at') from study_fact where origin='review'"
            ).fetchone()[0]
            == expected
        )
        assert db.execute("pragma quick_check").fetchone()[0] == "ok"


def test_archive_links_use_pinned_id_for_public_group(study):
    repo, source, policy = study
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE messages SET permalink='https://t.me/old_name/1' WHERE message_id=1"
        )
        db.execute(
            "UPDATE messages SET permalink='https://t.me/old_name/77' WHERE message_id=2"
        )
    study_sync.refresh(repo, source, policy, enroll=True)
    assert repo.store.message("news", "1")["link"] == "https://t.me/c/123/1"
    assert repo.store.message("news", "2")["link"] is None


def test_operator_requires_enrollment_and_disconnect_cannot_self_reenroll(
    study, tmp_path
):
    import json

    repo, source, policy = study
    (tmp_path / "source").mkdir()
    source.rename(tmp_path / "source" / "monitor.db")
    (tmp_path / "policy.json").write_text(json.dumps(policy))
    with pytest.raises(PermissionError):
        study_sync.cycle(repo, tmp_path)
    study_sync.cycle(repo, tmp_path, enroll=True)
    study_sync.cycle(repo, tmp_path)
    assert repo.store.connected()
    assert not repo.digests()
    repo.store.erase()
    with pytest.raises(PermissionError):
        study_sync.cycle(repo, tmp_path)
    assert not repo.store.connected()


def test_archived_data_stays_unavailable_if_reconnected_without_binding(study):
    repo, source, policy = study
    study_sync.refresh(repo, source, policy, enroll=True)
    repo.store.set_connected(False)
    repo.store.set_connected(True)
    with repo.store._db(True) as db:
        db.execute("UPDATE data_dialog SET restoring=0")
    assert not repo.store.allowed("news", "read")
    assert not repo.store.search("практику")


def test_personal_readers_do_not_load_telegram_session_sdk(tmp_path):
    import subprocess
    import sys

    child = """
import sys
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store
from assistant import answers, bot, study_ai
config=Config(sys.argv[1],False,owner_id="42")
repo=SettingsRepo(Store(config.db_path),config)
repo.cleanup_cursors()
assert "telethon" not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", child, str(tmp_path / "memory.db")], check=True
    )


def test_pruning_waiting_on_enrollment_must_not_apply_a_superseded_period(
    study, monkeypatch
):
    from contextlib import contextmanager

    from assistant import review

    repo, source, policy = study
    now = datetime.now(UTC)
    policy.update(
        since=(now.date() - timedelta(days=120)).isoformat(), retention_days=365
    )
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE messages SET sent_at=? WHERE message_id=1",
            (_iso(now - timedelta(days=103)),),
        )
    original = repo.store._db
    pending = True

    @contextmanager
    def raced(write=False):
        nonlocal pending
        if write and pending:
            pending = False
            study_sync.refresh(repo, source, policy, enroll=True)
            assert repo.store.message("news", "1")
        with original(write) as db:
            yield db

    monkeypatch.setattr(repo.store, "_db", raced)
    review.tick(repo)
    assert not pending
    assert repo.settings()["retention_days"] == 365
    with original() as db:
        assert db.execute("SELECT retention FROM data_state").fetchone()[0] == 365
    assert repo.store.message("news", "1")
