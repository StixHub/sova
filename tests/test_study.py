"""Synthetic questions against the archive. A model call is always a bug here."""

import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import legacy_archive as study_sync
import pytest
from test_study_sync import example_facts
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers, conversations
from assistant.store import _iso


@pytest.fixture
def enrolled(study, monkeypatch):
    repo, source, policy = study

    def forbidden(*args, **kwargs):
        pytest.fail("Archive must not consult a model")

    monkeypatch.setattr(answers.provider, "enabled", forbidden)
    aux = example_facts(source)
    study_sync.refresh(repo, source, policy, enroll=True, **aux)
    return repo, source, policy, aux


def test_archive_has_scoped_verified_answers_and_separate_followups(enrolled):
    repo = enrolled[0]
    for q in [
        "Что по учёбе?",
        "Какие дедлайны по ВКР?",
        "Что мне нужно сделать?",
        "/today",
        "/deadlines",
        "/thesis",
    ]:
        a = answers.ask(repo, q)
        assert a["mode"] == "archive"
        assert not a["partial"]
        assert "Срок ВКР" in a["text"] and "Проверить срок подачи" in a["text"]
        assert "[1]" in a["text"] and a["sources"][0]["id"] == "1"
    assert not answers.ask(repo, "Где источник?", delivery=True)["sources"]
    result = answers.ask(repo, "А кто написал?")
    assert result["sources"][0]["id"] == "1" and "Автор" in result["text"]
    assert not answers.ask(repo, "Какие дедлайны по ВКР?", ["team"])["sources"]
    assert not answers.ask(repo, "Расскажи о квантовом компьютере")["sources"]
    assert "секретное" not in answers.ask(repo, "/search лишнее")["text"]


def test_files_search_and_historical_materials(enrolled):
    repo = enrolled[0]
    file = answers.ask(repo, "Какие файлы присылали?")
    assert "Программа.pdf" in file["text"] and file["sources"][0]["id"] == "9"
    assert not answers.ask(repo, "/files выдумка")["sources"]
    assert "Проект" in answers.ask(repo, "/search проект")["text"]
    assert "Берём" in answers.ask(repo, "Найди сообщения про проект")["text"]
    assert not answers.ask(repo, "/search проект", ["news"])["sources"]
    history = answers.ask(repo, "Что известно об условиях практики за семестр?")
    assert "Условия практики" in history["text"] and "Архив" in history["text"]
    assert history["sources"][0]["id"] == "2"
    assert "ВКР" not in answers.ask(repo, "Какие дедлайны?", ["team"])["text"]


def test_deadlines_in_past_and_other_topics_do_not_turn_into_upcoming_tasks(enrolled):
    repo, source, policy, aux = enrolled
    with sqlite3.connect(aux["review"]) as db:
        db.execute(
            "UPDATE cards SET items_json=json_set(items_json,'$[0].deadline_at',?)",
            (_iso(datetime.now(UTC) - timedelta(days=2)),),
        )
    study_sync.refresh(repo, source, policy, **aux)
    answer = answers.ask(repo, "Какие ближайшие сроки?")
    assert not answer["sources"] and "Срок ВКР" not in answer["text"]
    assert not answers.ask(repo, "/deadlines Питон")["sources"]


def test_version_and_lease_gate_all_archive_answers(enrolled):
    repo, source, policy, aux = enrolled
    before = answers.ask(repo, "Дедлайны", delivery=True)
    assert before["sources"][0]["id"] == "1"
    repo.store.action("news", "pause")
    assert not answers.ask(repo, "А кто написал?", delivery=True)["sources"]
    assert not answers.ask(repo, "Дедлайны")["sources"]
    repo.store.action("news", "resume")
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET deleted_at='gone' WHERE message_id=1")
    study_sync.refresh(repo, source, policy, **aux)
    assert not answers.ask(repo, "Дедлайны")["sources"]
    with repo.store._db(True) as db:
        db.execute("UPDATE study_binding SET valid_until=''")
    with pytest.raises(PermissionError):
        answers.ask(repo, "/files")


def test_thread_reuses_only_cited_rows_and_purges_on_edit(enrolled):
    repo, source, policy, aux = enrolled

    def ask(q, cid=None):
        return conversations.submit(repo, q, ["news"], cid, str(uuid4()))

    a = ask("Дедлайны")
    cid = a["conversation_id"]
    assert ask("Откуда информация?", cid)["sources"] == a["sources"]
    with repo.store._db() as db:
        assert db.execute("SELECT max(model) FROM conversation_ref").fetchone()[0] == 0
    assert len(conversations.detail(repo, cid)["turns"]) == 2
    with sqlite3.connect(source) as db:
        db.execute("update messages set text='Отменили' where message_id=1")
    study_sync.refresh(repo, source, policy, **aux)
    assert not conversations.listing(repo)


def test_user_messages_do_not_create_fake_citations(enrolled):
    repo, source, policy, aux = enrolled
    with sqlite3.connect(source) as db:
        db.execute(
            "update messages set text='Проект [21] https://bad.example.org/ @user' where message_id=3"
        )
    study_sync.refresh(repo, source, policy, **aux)
    a = answers.ask(repo, "/search проект")
    assert (
        "[1]" in a["text"]
        and "[21]" not in a["text"]
        and "bad.example" not in a["text"]
    )


def _msg(repo, n, text, owner=42, kind="private"):
    from assistant import bot

    sent = []
    bot.handle(
        repo,
        {
            "update_id": n,
            "message": {
                "message_id": n + 500,
                "from": {"id": owner},
                "chat": {"id": owner, "type": kind},
                "text": text,
            },
        },
        lambda x, **kw: sent.append(x),
    )
    return "\n".join(sent)


def test_private_study_bot_has_real_commands_and_owner_only_status(enrolled):
    from dataclasses import replace

    repo = enrolled[0]
    repo.config = replace(repo.config, bot_mode="study")
    assert not _msg(repo, 1, "/today", owner=43)
    assert not _msg(repo, 2, "/today", kind="group")
    start = _msg(repo, 3, "/start")
    assert "/today" in start and "QR" not in start and "Открыть Сову" not in start
    assert "2 из 2" in _msg(repo, 4, "/status")
    assert "Срок ВКР" in _msg(repo, 5, "/today")
    assert "Автор" in _msg(repo, 6, "А кто написал?")
    assert "диалог" in _msg(repo, 7, "/new")
    assert "Автор" not in _msg(repo, 8, "А кто написал?")
    assert "Программа.pdf" in _msg(repo, 9, "/files@SampleArchiveBot")
    assert "Берём" in _msg(repo, 10, "/search проект")
    assert "https://t.me/c/123/1" in _msg(repo, 11, "/deadlines")
    assert "/today" in _msg(repo, 12, "/unknown")
    assert "QR" not in _msg(repo, 13, "/help")
    assert not _msg(repo, 13, "/today")
    repo.store.erase()
    assert "Срок ВКР" not in _msg(repo, 14, "/today")


def test_study_buttons_wait_for_confirmed_https(enrolled, monkeypatch):
    from dataclasses import replace

    from assistant.bot import Telegram

    captured = []
    for mode in ("study", "study_app"):
        api = Telegram(replace(enrolled[0].config, bot_mode=mode), None)

        def call(_method, **payload):
            captured.append(payload)
            return {"message_id": 1}

        monkeypatch.setattr(api, "call", call)
        api.send("answer")
        api.send_release("release")
    assert all("reply_markup" not in x for x in captured[:2])
    assert all("reply_markup" in x for x in captured[2:])


def test_personal_overrides_require_full_scope_and_apply_to_reminders(enrolled):
    from dataclasses import replace

    repo = enrolled[0]
    repo.config = replace(repo.config, bot_mode="study")
    assert "Форма уже отправлена" in _msg(repo, 1, "/me")
    assert "Запомнила" in _msg(repo, 2, "/remember Тему утвердили")
    assert "Тему утвердили" in _msg(repo, 3, "/me")
    assert "Тему утвердили" not in answers.ask(repo, "/me", ["team"])["text"]
    assert "Срок ВКР" in _msg(repo, 4, "/today")
    assert "напоминать" in _msg(repo, 5, "/done срок ВКР")
    assert "Срок ВКР" not in _msg(repo, 6, "/today")
    assert "Срок ВКР" not in _msg(repo, 7, "/deadlines")
    assert "ВКР" in _msg(repo, 8, "/search ВКР")
    assert "Удал" in _msg(repo, 9, "/forget 2")
    assert "Срок ВКР" in _msg(repo, 10, "/today")
    assert "Тему утвердили" in _msg(repo, 11, "/me")
    repo.store.action("news", "pause")
    assert "Форма уже отправлена" not in _msg(repo, 12, "/me")
    repo.store.erase()
    with repo.store._db() as db:
        assert not db.execute("SELECT * FROM study_memo").fetchall()


def test_filters_do_not_mask_questions_outside_the_muted_topic(study):
    repo, source, policy = study
    materials = example_facts(source)
    study_sync.refresh(
        repo, source, dict(policy, omit=[["срок", "вкр"]]), enroll=True, **materials
    )
    assert "Срок ВКР" not in answers.ask(repo, "/today")["text"]
    assert "ВКР" in answers.ask(repo, "/search ВКР")["text"]
    assert "Программа" in answers.ask(repo, "/files")["text"]


def _schedule(title="Обзор", **changes):
    return {
        "title": title,
        "source_ids": ["news", "team"],
        "days": list(range(1, 8)),
        "timezone": "Europe/Moscow",
        "time": "09:00",
        "delivery": "text",
        "prompt": "",
        "enabled": True,
    } | changes


def _due():
    now = datetime.now(UTC)
    return now.replace(hour=6, minute=0, second=0, microsecond=0) + timedelta(
        days=(1 if now.hour >= 6 else 0)
    )


def test_opt_in_briefings_and_preview_require_no_new_model_access(study):
    from assistant import digests

    repo, source, policy = study
    materials = example_facts(source)
    policy = dict(policy, briefings=True)
    study_sync.refresh(repo, source, policy, enroll=True, **materials)
    study_sync.refresh(repo, source, policy, **materials)
    configs = repo.digests()
    assert [d["time"] for d in configs] == ["09:00", "19:00"]
    assert all(
        d["days"] == list(range(1, 8))
        and d["timezone"] == "Europe/Moscow"
        and d["delivery"] == "text"
        and d["source_ids"] == ["news", "team"]
        for d in configs
    )
    assert not repo.settings()["model_enabled"]
    assert not repo.store.allowed("news", "model")
    assert repo.source_permissions(repo.store.sources())[0]["archive"]
    preview = digests.preview(repo, _schedule())
    assert preview["mode"] == "archive" and "Срок ВКР" in preview["text"]
    assert not digests.preview(repo, _schedule(source_ids=["team"]))["sources"]
    repo.delete_digest(configs[0]["id"])
    study_sync.refresh(repo, source, policy, **materials)
    assert len(repo.digests()) == 1


def test_private_briefing_once_history_restart_and_edit(enrolled):
    from assistant import digests
    from assistant.settings import SettingsRepo
    from assistant.store import Store

    repo, source, policy, aux = enrolled
    repo.save_digest(_schedule())
    due = _due()
    sent = []
    digests.tick(repo, sent.append, now=due - timedelta(minutes=2))
    assert not sent
    digests.tick(repo, sent.append, now=due)
    assert (
        len(sent) == 1 and "Срок ВКР" in sent[0] and "https://t.me/c/123/1" in sent[0]
    )
    assert len(sent[0]) < 2500
    reopened = SettingsRepo(Store(repo.store.path), repo.config)
    digests.tick(reopened, sent.append, now=due + timedelta(minutes=1))
    assert len(sent) == 1
    history = digests.history(reopened)
    assert history[0]["answer"]["mode"] == "archive" and history[0]["status"] == "sent"
    assert history[0]["answer"]["sources"][0]["id"] == "1"
    with sqlite3.connect(source) as db:
        db.execute("UPDATE messages SET deleted_at='gone' WHERE message_id=1")
    study_sync.refresh(repo, source, policy, **aux)
    assert not digests.history(repo)
    with repo.store._db() as db:
        assert not db.execute("SELECT id FROM digest_release").fetchall()


def test_briefings_silent_on_revoke_and_no_duplicate_on_uncertain_send(enrolled):
    from assistant import digests

    repo = enrolled[0]
    repo.save_digest(_schedule())
    sent = []
    due = _due()

    def unknown(text):
        sent.append(text)
        raise TimeoutError

    digests.tick(repo, sent.append, now=due - timedelta(minutes=2))
    repo.store.action("news", "pause")
    digests.tick(repo, sent.append, now=due)
    assert not sent
    repo.store.action("news", "resume")
    study_sync.refresh(*enrolled[:3], **enrolled[3])
    digests.tick(repo, unknown, now=due + timedelta(seconds=30))
    digests.tick(repo, sent.append, now=due + timedelta(minutes=30))
    assert len(sent) == 1 and digests.history(repo)[0]["status"] == "uncertain"


def test_rejected_briefing_retries_and_quiet_day_is_explicit(enrolled):
    from assistant import digests

    repo = enrolled[0]
    repo.save_digest(_schedule(source_ids=["team"]))
    sent = []
    due = _due()

    def rejected(text):
        sent.append(text)
        raise digests.Rejected()

    digests.tick(repo, sent.append, now=due - timedelta(minutes=2))
    digests.tick(repo, rejected, now=due)
    assert not digests.history(repo)
    digests.tick(repo, sent.append, now=due + timedelta(minutes=2))
    assert len(sent) == 1
    digests.tick(repo, sent.append, now=due + timedelta(minutes=6))
    assert len(sent) == 2 and "нет новых" in sent[1]
    assert digests.history(repo)[0]["status"] == "sent"
