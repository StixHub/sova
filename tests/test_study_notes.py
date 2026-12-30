"""The personal list is private to the owner's Telegram chat and current scope."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import legacy_archive as study_sync
import pytest
from test_study import _msg
from test_study_sync import example_facts
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers
from assistant.digests import _units


@pytest.fixture
def personal(study):
    repo, source, policy = study
    repo.config = replace(repo.config, bot_mode="study")
    aux = example_facts(source)
    aux["notes"].write_text(
        "# Для работы\nСлужебное вступление.\n\n## Подтверждение 19.12\n"
        + "Выполнено задание. " * 37
        + "Заявление по практике отправлено. Деканат получил письмо.\n"
        "## Подтверждение 18.12\nПо финансам прошёл тест. "
        "Ссылка https://untrusted.invalid/private [12]\n"
        "## Раньше\n- Совещание по теме ВКР состоялось."
    )
    study_sync.refresh(repo, source, policy, enroll=True, **aux)
    return repo, source, policy, aux


def test_personal_filter_returns_the_relevant_confirmed_sentence_not_intro(personal):
    repo = personal[0]
    _msg(repo, 1, "/remember Регистрацию на семинар закрыли")
    for n, q in enumerate(
        ("/me практика", "Мои отметки по практике", "Что я уже сделал по практике?"), 2
    ):
        body = _msg(repo, n, q)
        assert "Заявление по практике отправлено" in body
        assert "19.12" in body and "Выполнено задание" not in body
        assert "семинар" not in body and "Служебное" not in body
        assert "финансам" not in body
    assert "Служебное" not in _msg(repo, 5, "/me")
    assert "прошёл тест" in _msg(repo, 6, "/me финансы")
    assert "untrusted.invalid" not in _msg(repo, 7, "/me финансы")
    assert "нет отметок" in _msg(repo, 8, "/me философия").lower()
    assert "Регистрацию" in _msg(repo, 9, "/me семинар")
    assert "Регистрацию" not in answers.ask(repo, "/me семинар")["text"]
    assert not _msg(repo, 10, "/me", owner=43)
    assert not _msg(repo, 11, "/me", kind="group")


def test_every_memo_remains_reachable_with_maximum_length_unicode(personal):
    repo = personal[0]
    for i in range(1, 26):
        assert "Запомнила" in _msg(repo, i, f"/remember Отметка{i} " + ("😀" * 270))
    first = _msg(repo, 26, "/me")
    assert "стр 2" in first and _units(first) < 4096
    pages = [first]
    while "Следующая страница" in pages[-1] and len(pages) < 30:
        pages.append(_msg(repo, 26 + len(pages), f"/me стр {len(pages) + 1}"))
    assert all(_units(p) < 4096 for p in pages)
    assert "Отметка1 " in "\n".join(pages) and "Отметка25 " in first
    assert "теме ВКР состоялось" in "\n".join(pages)
    assert "Удалила" in _msg(repo, 88, "/forget 1")
    assert "Отметка1 " not in _msg(repo, 89, "/me отметка1")


def test_policy_scope_change_removes_personal_list_immediately_and_on_reread(personal):
    repo, source, policy, aux = personal
    assert "прошёл тест" in _msg(repo, 1, "/me финансы")
    repo.store.prune(5)
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM study_note").fetchone()
    assert "прошёл тест" not in _msg(repo, 2, "/me финансы")
    study_sync.refresh(repo, source, policy, **aux)
    assert "прошёл тест" not in _msg(repo, 3, "/me финансы")


def test_unlinked_optional_mount_must_not_retain_stale_material(personal, monkeypatch):
    repo, source, policy, aux = personal
    old = Path.stat

    def revoked(path, *args, **kwargs):
        if path in aux.values():
            return SimpleNamespace(st_nlink=0, st_size=100)
        return old(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", revoked)
    study_sync.refresh(repo, source, policy, **aux)
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM study_fact").fetchone()
        assert not db.execute("SELECT 1 FROM study_note").fetchone()
    assert repo.store.search("практику")


def test_no_automatic_writes_or_repeated_identical_memos(personal):
    repo = personal[0]
    _msg(repo, 1, "Я уже сдал доклад")
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM study_memo").fetchone()
    _msg(repo, 2, "/remember Готовлю к пятнице")
    _msg(repo, 3, "/remember Готовлю к пятнице")
    assert _msg(repo, 4, "/me").count("Готовлю к пятнице") == 1
    assert "№" in _msg(repo, 5, "/remember\nНовая заметка")
    assert "Новая заметка" in _msg(repo, 6, "/me")


def test_note_never_survives_expired_source_rights(personal):
    repo = personal[0]
    with repo.store._db(write=True) as db:
        db.execute(
            "UPDATE data_dialog SET expires='2025-01-01T00:00:00Z' WHERE sid='news'"
        )
    assert "прошёл тест" not in _msg(repo, 1, "/me финансы")


def test_lease_never_extends_access_beyond_study_policy(study):
    from datetime import UTC, datetime, timedelta

    repo, source, policy = study
    deadline = datetime.now(UTC) + timedelta(seconds=30)
    policy["until"] = deadline.isoformat()
    study_sync.refresh(repo, source, policy, enroll=True)
    with repo.store._db() as db:
        end = db.execute("SELECT valid_until FROM study_binding").fetchone()[0]
        assert datetime.fromisoformat(end) <= deadline


def test_upgraded_reader_heals_legacy_note_retention_trigger(personal):
    repo, source, policy, aux = personal
    with repo.store._db(write=True) as db:
        db.execute("DROP TRIGGER study_note_retention")
    study_sync.refresh(repo, source, policy, **aux)
    repo.store.prune(5)
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM study_note").fetchone()
