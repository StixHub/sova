"""Catalog and assignment queries across several synthetic educational topics."""

import sqlite3
from datetime import UTC, datetime, timedelta

import legacy_archive as study_sync
import pytest
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers, digests
from assistant.store import _iso


def _file(db, n, name, topic=9, chat=1, body="", day=0):
    stamp = _iso(datetime.now(UTC) - timedelta(days=day))
    db.execute(
        """INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            chat,
            n,
            topic,
            78,
            "Автор",
            stamp,
            None,
            body,
            None,
            f"https://t.me/c/123/{topic}/{n}" if chat == 1 else None,
            "MessageMediaDocument",
            name,
            f"v{n}",
            stamp,
            None,
            None,
        ),
    )


@pytest.fixture
def catalog(study):
    repo, source, policy = study
    policy["chats"]["team"].update(role="discussion", subject="Корпоративные финансы")
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE topics SET title='Корпоративные финансы' WHERE chat_id=1 AND topic_id=9"
        )
        db.execute("UPDATE topics SET title='Машинное обучение' WHERE topic_id=1")
        _file(db, 10, "Лекция 3.pdf")
        _file(db, 11, "Презентация 1.pptx", 1)
        _file(db, 12, "Конспект 3.docx", 7, 2)
        _file(db, 13, "slide_fin.pdf", 12, 2)
        _file(db, 14, "emoji.webp")
        _file(db, 15, "AnimatedSticker.tgs")
        _file(db, 16, "sticker.webm")
        _file(
            db,
            17,
            "Финансы.pdf",
            1,
            1,
            "Дополнительный материал к корпоративным финансам",
        )
    study_sync.refresh(repo, source, policy, enroll=True)
    return study


def ids(a):
    return {m["id"] for m in a["sources"]}


@pytest.mark.parametrize(
    "q",
    [
        "/files финансы",
        "Найди файлы по финансам",
        "Где материалы по корпфину?",
        "Покажи документы по корпоративным финансам",
    ],
)
def test_catalog_combines_topics_subjects_and_titles_ignoring_stickers(catalog, q):
    repo = catalog[0]
    a = answers.ask(repo, q, delivery=True)
    assert ids(a) == {"9", "10", "12", "17"}
    assert "Объявления" in a["text"] and "Обсуждение" in a["text"]
    assert "https://t.me/c/123/9/10" in digests.direct_messages(a)[0]
    assert len(digests.direct_messages(a)) == 1
    assert "Содержимое" in a["text"]


def test_catalog_type_aliases_and_scope(catalog):
    repo = catalog[0]
    assert ids(answers.ask(repo, "Какие есть материалы по машинному обучению?")) == {
        "11",
        "17",
    }
    assert ids(answers.ask(repo, "/files ML")) == {"11", "17"}
    assert ids(answers.ask(repo, "Где конспекты по финансам?")) == {"12"}
    assert ids(answers.ask(repo, "/files финансы pdf")) == {"9", "10", "17"}
    assert ids(answers.ask(repo, "/files финансы", ["team"])) == {"12"}
    assert ids(answers.ask(repo, "/files финансы квантовый")) == set()
    assert ids(answers.ask(repo, "/files финансЫ", ["news"])) == {"9", "10", "17"}
    assert not ids(answers.ask(repo, "/files квантовый"))


def test_qualified_filename_cannot_match_an_unrelated_topic(catalog):
    repo, source, policy = catalog
    with sqlite3.connect(source) as db:
        _file(db, 18, "Личные финансы.pdf", 1)
    study_sync.refresh(repo, source, policy)
    assert "18" in ids(answers.ask(repo, "/files финансы"))
    assert "18" not in ids(answers.ask(repo, "/files корпфин"))


def test_files_across_pages_erase_edits_and_late_uploads(catalog):
    repo, source, policy = catalog
    with sqlite3.connect(source) as db:
        for i in range(52, 65):
            _file(db, i, f"Доклад {i}.pdf", day=65 - i)
    study_sync.refresh(repo, source, policy)
    first, second, third = (
        answers.ask(repo, f"/files финансы стр {p}") for p in (1, 2, 3)
    )
    assert len(first["sources"]) == len(second["sources"]) == 6
    assert "17" in first["text"] and "стр. 1/3" in first["text"]
    assert not ids(first) & ids(second)
    assert len(ids(first) | ids(second) | ids(third)) == 17
    assert not ids(answers.ask(repo, "/files финансы стр 10"))
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET deleted_at='gone' WHERE message_id=10")
        _file(db, 70, "Обновление.pdf")
    study_sync.refresh(repo, source, policy)
    latest = answers.ask(repo, "/files финансы")
    assert "10" not in ids(latest) and latest["sources"][0]["id"] == "70"
    repo.store.action("news", "pause")
    assert ids(answers.ask(repo, "/files финансы")) == {"12"}


def test_file_name_cannot_change_citations_and_details_are_bounded(catalog):
    repo, source, policy = catalog
    with sqlite3.connect(source) as db:
        _file(db, 101, "План [126] https://untrusted.invalid/a.pdf")
        for i in range(102, 110):
            _file(db, i, "Длинный " + ("😀" * 250) + ".pdf", day=1)
    study_sync.refresh(repo, source, policy)
    a = answers.ask(repo, "/files финансы")
    assert "[126]" not in a["text"] and "untrusted.invalid" not in a["text"]
    assert all(digests._units(m) <= 4096 for m in digests.direct_messages(a))
    assert all(m["id"] != "13" for m in a["sources"])
