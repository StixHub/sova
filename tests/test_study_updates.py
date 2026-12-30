"""Synthetic tests for changes missing from the latest published study cards."""

import sqlite3
from datetime import timedelta

import legacy_archive as study_sync
from test_study_questions import archive as archive  # noqa: PLC0414
from test_study_questions import card
from test_study_sync import study as study  # noqa: PLC0414

from assistant import digests
from assistant import study as brain
from assistant.store import _iso


def _post(archive, study, body, *, n=60, reply=None, days=0, chat=1, topic=1):
    repo, now = archive
    _, source, policy = study
    stamp = _iso(now - timedelta(days=days, minutes=1))
    with sqlite3.connect(source) as db:
        db.execute(
            """INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                chat,
                n,
                topic,
                88,
                "Автор",
                stamp,
                None,
                body,
                reply,
                f"https://t.me/c/123/{n}",
                None,
                None,
                str(n),
                stamp,
                None,
                None,
            ),
        )
    study_sync.refresh(repo, source, dict(policy, omit=[["соп"]]))


def test_new_post_quoted_before_review_does_not_invent_absolute_date_or_repeat(
    archive, study
):
    repo, now = archive
    _post(archive, study, "Внимание! Приём заявок на стажировку до завтра, 18:00. [88]")
    _post(archive, study, "Спасибо за ссылку!", n=61)
    _post(archive, study, "Новый дедлайн на завтра", n=62, chat=2, topic=7)
    _post(archive, study, "Срок подачи на практику до 12:00", n=63, days=8)
    _post(archive, study, "Последний срок опроса СОП завтра в 12:00", n=64)
    txt, rows = brain.respond(
        repo, "/briefing", now=now, since=now - timedelta(hours=12)
    )
    assert "завтра, 18:00" in txt and "без разбора" in txt
    assert "[88]" not in txt and "[1]" in txt
    assert [r["id"] for r in rows] == ["60"]
    assert brain._time(rows[0]["sent_at"]) in txt
    assert not brain.respond(
        repo,
        "/briefing",
        now=now,
        since=now - timedelta(hours=12),
        seen={rows[0]["version"]},
    )[1]
    assert not brain.respond(repo, "/briefing", now=now, since=now)[1]
    assert not brain.respond(
        repo, "/briefing ВКР", now=now, since=now - timedelta(hours=12)
    )[1]
    assert not brain.respond(repo, "/today", ["team"], now=now)[1]
    assert not brain.respond(repo, "/deadlines", now=now)[1]


def test_explicit_correction_to_prior_announcement_overrides_derived_fact(
    archive, study
):
    repo, now = archive
    _post(
        archive,
        study,
        "Уточнение. Сдачу отменили, новую дату сообщим позднее.",
        reply=1,
    )
    card(repo, now, "Старый срок отчёта", due=_iso(now + timedelta(days=2)))
    card(repo, now, "Независимая запись", ids=("2",), due=_iso(now + timedelta(days=3)))
    for q in ("Какие ближайшие сроки?", "/today", "/briefing"):
        txt, rows = brain.respond(repo, q, now=now, since=now - timedelta(days=2))
        assert "Старый срок" not in txt and "отменили" in txt
        assert "Независимая запись" in txt
        assert {m["id"] for m in rows} == {"2", "60"}
    assert (
        "Старый срок"
        not in brain.respond(repo, "/today", now=now + timedelta(days=1, hours=12))[0]
    )


def test_unrelated_chatter_and_other_topics_cannot_cancel_deadline(archive, study):
    repo, now = archive
    _post(archive, study, "Сдачу отменили", reply=1, topic=9)
    _post(archive, study, "А сдачу отменили?", reply=1, n=61)
    card(repo, now, "Обязательное задание", due=_iso(now + timedelta(days=1)))
    txt, rows = brain.respond(repo, "/deadlines", now=now)
    assert "Обязательное задание" in txt and [m["id"] for m in rows] == ["1"]


def test_review_publication_time_is_not_the_age_of_its_source(archive):
    repo, now = archive
    card(repo, now, "Старое решение", kind="decision")
    txt, rows = brain.respond(
        repo, "/briefing", now=now, since=now - timedelta(hours=2)
    )
    assert "нет новых" in txt and not rows


def test_peer_opportunity_not_promoted_to_official_or_repeated(archive):
    repo, now = archive
    card(
        repo,
        now,
        "Возможность стажировки",
        kind="opportunity",
        sid="team",
        ids=("3",),
        due=_iso(now + timedelta(days=1)),
    )
    txt, rows = brain.respond(repo, "/deadlines", now=now)
    assert "необязательно" in txt and "не подтверждено" in txt
    assert "подтверждённых" in txt.lower()
    assert not brain.respond(
        repo,
        "/briefing",
        now=now,
        since=now - timedelta(hours=10),
        seen={rows[0]["version"]},
    )[1]


def test_late_update_is_visible_in_preview_and_an_edit_removes_old_release(
    archive, study
):
    repo, now = archive
    _post(archive, study, "Срок сдачи работы перенесли на завтра, до 16:00")
    schedule = {
        "title": "Утро",
        "source_ids": ["news"],
        "days": list(range(1, 8)),
        "time": "09:00",
        "timezone": "Europe/Moscow",
        "delivery": "text",
        "prompt": "",
        "enabled": True,
    }
    preview = digests.preview(repo, schedule)
    assert "перенесли" in preview["text"]
    assert [m["id"] for m in preview["sources"]] == ["60"]
    repo.save_digest(schedule)
    sent = []
    due = now.replace(hour=6, minute=0, second=0, microsecond=0) + timedelta(
        days=int(now.hour >= 6)
    )
    digests.tick(repo, sent.append, now=due - timedelta(minutes=1))
    digests.tick(repo, sent.append, now=due)
    assert (
        len(sent) == 1 and "https://t.me/c/123/60" in sent[0] and digests.history(repo)
    )
    with sqlite3.connect(study[1]) as db:
        db.execute(
            "UPDATE messages SET text='Это была ошибка',content_hash='b' WHERE message_id=60"
        )
    study_sync.refresh(repo, study[1], dict(study[2], omit=[["соп"]]))
    assert not digests.history(repo)


def test_late_post_without_fact_can_answer_a_course_query_by_forum_topic(
    archive, study
):
    repo, now = archive
    with sqlite3.connect(study[1]) as db:
        db.execute(
            "UPDATE topics SET title='Машинное обучение' WHERE topic_id=9 AND chat_id=1"
        )
    _post(
        archive,
        study,
        "К защите подготовьте пример классификации и таблицу метрик.",
        topic=9,
    )
    _post(archive, study, "Спасибо", topic=9, n=61)
    _post(archive, study, "Совершенно другое объявление", topic=1, n=62)
    for q in ["Что нового по машинному обучению?", "Что нового по ML?", "/recent мл"]:
        txt, rows = brain.respond(repo, q, now=now)
        assert any(m["id"] == "60" for m in rows)
        assert "Совершенно другое" not in txt
        assert "классификации" in txt and "Объявления" in txt
    assert not brain.respond(repo, "Что нового по ML?", ["team"], now=now)[1]
    assert not brain.respond(repo, "Что нового по ML?", now=now + timedelta(days=10))[1]
    assert not brain.respond(repo, "Что нового по квантовой механике?", now=now)[1]


def test_superseded_dates_do_not_return_after_the_short_observation_window(
    archive, study
):
    repo, now = archive
    _post(archive, study, "Уточнение. Сдачу отменили.", reply=1)
    card(repo, now, "Обязательное задание", due=_iso(now + timedelta(days=20)))
    txt, rows = brain.respond(repo, "/deadlines", now=now + timedelta(days=10))
    assert "Обязательное задание" not in txt
    assert "отменили" in txt and [m["id"] for m in rows] == ["60"]


def test_reminders_are_not_repeated_in_the_evening_without_new_information(archive):
    repo, now = archive
    morning = now.astimezone(brain.MSK).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    if morning < now:
        morning += timedelta(days=1)
    stamp = _iso(morning + timedelta(hours=36))
    card(repo, now, "Обязательное задание", due=stamp)
    d = {
        "title": "Выпуск",
        "source_ids": ["news"],
        "days": list(range(1, 8)),
        "time": "09:00",
        "timezone": "Europe/Moscow",
        "delivery": "text",
        "prompt": "",
        "enabled": True,
    }
    repo.save_digest(d)
    repo.save_digest(d | {"time": "19:00", "title": "Вечер"})
    sent = []
    morning = morning.astimezone(now.tzinfo)
    for delta in (-1, 0, 1, 600, 601, 1440, 1441):
        digests.tick(repo, sent.append, now=morning + timedelta(minutes=delta))
    assert len(sent) == 3
    assert "Обязательное задание" in sent[0] and "Обязательное задание" in sent[2]
    assert "нет новых" in sent[1] and "Обязательное задание" not in sent[1]


def test_existing_readers_migrate_reply_index_during_refresh(study):
    repo, source, policy = study
    study_sync.refresh(repo, source, policy, enroll=True)
    with repo.store._db(True) as db:
        db.execute("DROP INDEX IF EXISTS study_replies")
    study_sync.refresh(repo, source, policy)
    with repo.store._db() as db:
        assert [r["name"] for r in db.execute("PRAGMA index_info(study_replies)")] == [
            "sid",
            "reply",
        ]


def test_history_is_available_when_the_subject_has_been_quiet_for_weeks(archive):
    repo, now = archive
    later = now + timedelta(days=12)
    text, rows = brain.respond(repo, "Что нового по практике?", now=later)
    assert "нет свежих" in text.lower() and not rows
    text, rows = brain.respond(repo, "/recent практика", now=later)
    assert "Форма заявления" in text and rows


def test_archive_rebuild_never_relies_on_temp_files(study, monkeypatch):

    repo, source, policy = study
    original = study_sync.refresh_facts

    def verify(db, source_db, *args, **kwargs):
        assert db.execute("PRAGMA temp_store").fetchone()[0] == 2
        assert source_db.execute("PRAGMA temp_store").fetchone()[0] == 2
        return original(db, source_db, *args, **kwargs)

    monkeypatch.setattr(study_sync, "refresh_facts", verify)
    study_sync.refresh(repo, source, policy, enroll=True)
    study_sync.refresh(repo, source, policy)
