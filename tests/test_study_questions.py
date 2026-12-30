"""Follow-up, time and provenance tests with no model or network."""

import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import legacy_archive as study_sync
import pytest
from test_study_sync import example_facts
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers, conversations
from assistant import study as brain
from assistant.store import _iso


@pytest.fixture
def archive(study):
    repo, source, policy = study
    now = datetime.now(UTC)
    study_sync.refresh(
        repo, source, dict(policy, omit=[["соп"]]), enroll=True, **example_facts(source)
    )
    with repo.store._db(True) as db:
        db.execute("DELETE FROM study_fact")
    return repo, now


def card(
    repo,
    now,
    title,
    *,
    sid="news",
    ids=("1",),
    due=None,
    summary="",
    urgency="normal",
    age=0,
    kind="deadline",
    event=None,
):
    info = {
        "title": title,
        "summary": summary,
        "urgency": urgency,
        "kind": kind,
        "deadline_at": due,
        "event_at": event,
    }
    refs = [[sid, mid, repo.store.message(sid, mid)["version"]] for mid in ids]
    with repo.store._db(True) as db:
        db.execute(
            "INSERT INTO study_fact VALUES(?, 'review',?,?,?)",
            (
                uuid4().hex,
                _iso(now - timedelta(days=age)),
                json.dumps(info),
                json.dumps(refs),
            ),
        )


def test_archive_overview_understands_university_and_skips_muted_words_only(archive):
    repo, now = archive
    card(repo, now, "Сопровождение курсовой работы", due=_iso(now + timedelta(days=2)))
    card(repo, now, "Опрос СОП", due=_iso(now + timedelta(days=2)))
    for q in [
        "Что там по Вышке?",
        "Что нового в ВШЭ?",
        "Как у меня дела с учёбой?",
        "Дай сводку по учёбе",
        "Что нужно делать сейчас?",
        "/today",
    ]:
        reply = answers.ask(repo, q)
        assert "Сопровождение" in reply["text"] and "Опрос" not in reply["text"], q


def test_deadlines_order_uses_local_dates_and_never_promotes_peer_claims(archive):
    repo, now = archive
    now = now.astimezone(brain.MSK).replace(hour=22, minute=30, second=0)
    tomorrow = now + timedelta(days=1)
    card(
        repo,
        now,
        "Только догадка",
        sid="team",
        ids=("3",),
        due=_iso(now + timedelta(minutes=30)),
    )
    card(repo, now, "Сегодня до полуночи", due=now.date().isoformat())
    card(repo, now, "Встреча утром", due=_iso(tomorrow.replace(hour=1)))
    card(repo, now, "Ещё не скоро", due=_iso(now + timedelta(days=6)))
    txt, _ = brain.respond(repo, "Сроки сегодня", now=now)
    assert "Сегодня до полуночи" in txt and "Встреча" not in txt
    assert "догадка" in txt and "не подтвержд" in txt.lower()
    assert txt.index("Сегодня до полуночи") < txt.index("догадка")
    txt, _ = brain.respond(repo, "Какие дедлайны завтра?", now=now)
    assert "Встреча утром" in txt and "01:30 МСК" in txt
    assert "Сегодня до" not in txt and "Ещё не скоро" not in txt


def test_citation_numbers_are_consecutive_and_point_to_primary_sources(archive):
    repo, now = archive
    card(repo, now, "Заявление", ids=("1", "2"), due=_iso(now + timedelta(hours=1)))
    card(
        repo, now, "Куратор", sid="team", ids=("3",), due=_iso(now + timedelta(days=1))
    )
    a = answers.ask(repo, "Что по учёбе?")
    assert re.findall(r"\[\d+\]", a["text"]) == ["[1]", "[2]"]
    assert [r["id"] for r in a["sources"]] == ["1", "3", "2"]
    assert "Берём" in answers.ask(repo, "Покажи источник [2]")["text"]
    assert not answers.ask(repo, "Дай ссылку на источник 9")["sources"]


def test_multiple_cards_sharing_a_message_keep_one_dependency(archive):
    repo, now = archive
    card(repo, now, "Установочная встреча", due=_iso(now + timedelta(hours=1)))
    card(repo, now, "Курсовая работа", due=_iso(now + timedelta(days=1)))
    a = conversations.submit(repo, "Что по учёбе?", ["news"], None, str(uuid4()))
    assert a["text"].count("[1]") == 2
    assert len(a["sources"]) == 1
    assert (
        conversations.detail(repo, a["conversation_id"])["turns"][0]["answer"][
            "sources"
        ]
        == a["sources"]
    )


def test_time_followup_uses_prior_evidence_in_each_surface_and_keeps_scope(archive):
    repo, now = archive
    stamp = _iso(now + timedelta(hours=10))
    card(repo, now, "Диплом", due=stamp)
    card(
        repo,
        now,
        "Групповой проект",
        sid="team",
        ids=("3",),
        due=_iso(now + timedelta(days=5)),
    )
    answers.ask(repo, "Что по диплому?", delivery=True)
    a = conversations.submit(repo, "Что по проекту?", ["team"], None, str(uuid4()))
    follow = conversations.submit(
        repo, "А когда?", ["team"], a["conversation_id"], str(uuid4())
    )
    assert "Групповой проект" in follow["text"] and "Диплом" not in follow["text"]
    answer = answers.ask(repo, "А когда сдавать?", delivery=True)
    assert "Диплом" in answer["text"] and brain._time(stamp) in answer["text"]
    assert "проект" not in answer["text"]
    assert not answers.ask(repo, "А когда?", ["team"], delivery=True)["sources"]
    assert not answers.ask(repo, "А когда?")["sources"]


def test_new_query_skips_previous_rows_and_obeys_topic_in_catalog(archive, monkeypatch):
    repo, now = archive
    card(repo, now, "Консультация", ids=("2",), due=_iso(now + timedelta(hours=2)))
    answers.ask(repo, "Что по учёбе?")

    def forbidden(*args, **kwargs):
        pytest.fail("unrelated question loaded history")

    monkeypatch.setattr(answers, "_previous", forbidden)
    a = answers.ask(repo, "Какие сроки по ВКР?")
    assert "Консультация" in a["text"]
    assert not answers.ask(repo, "Какие сроки по финансам?")["sources"]
    assert (
        "Консультация" not in answers.ask(repo, "Какие сроки по ВКР?", ["team"])["text"]
    )


def test_a_day_question_includes_events_and_only_records_for_that_moscow_day(archive):
    repo, _ = archive
    now = datetime(2026, 12, 30, 20, 40, tzinfo=UTC)
    card(repo, now, "Опрос прямо сейчас", due="2026-12-30")
    card(
        repo,
        now,
        "Консультация по практике",
        kind="schedule",
        event="2026-12-30T21:15:00Z",
    )
    card(repo, now, "Отправка отчёта по финансам", ids=("2",), due="2026-12-31")
    card(repo, now, "Только обсуждение", sid="team", ids=("3",), event="2026-12-31")
    card(repo, now, "Новый семестр", due="2027-01-10")
    for question in (
        "Что на завтра?",
        "Что у меня завтра?",
        "А завтра?",
        "План на 31 декабря",
        "Что в четверг?",
        "Что у нас 31.12?",
        "Расписание на завтра",
    ):
        body, rows = brain.respond(repo, question, now=now)
        assert "Консультация" in body and "Отправка" in body, question
        assert "00:15 МСК" in body and "31.12.2026" in body
        assert "семестр" not in body and "сейчас" not in body and len(rows) == 3
        assert "обсуждение" in body and "не подтверждено" in body
        assert [int(t) for t in re.findall(r"\[(\d+)\]", body)] == [1, 2, 3]
    for question in (
        "Что мне нужно сдать завтра?",
        "Дедлайны в четверг",
        "/deadlines 31.12.2026",
    ):
        body, rows = brain.respond(repo, question, now=now)
        assert "Отправка" in body and "Консультация" not in body and len(rows) == 1
    body, rows = brain.respond(repo, "Что завтра по финансам?", now=now)
    assert "Отправка" in body and len(rows) == 1
    assert not brain.respond(repo, "Что завтра по финансам?", ["team"], now=now)[1]


def test_agenda_week_rollover_no_guessing_or_unrelated_fallback(archive):
    repo, _ = archive
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    card(repo, now, "Сегодняшнее событие", event="2026-12-30T15:00:00Z")
    card(repo, now, "Вчерашняя лекция", event="2026-12-29")
    card(repo, now, "Неделя практики", ids=("2",), due="2027-01-04")
    card(repo, now, "Через месяц", due="2027-01-31")
    card(repo, now, "Нет даты")
    for question in (
        "Что на следующей неделе?",
        "Дедлайны на следующую неделю",
        "Что на 4 января?",
        "Что в понедельник?",
        "Сроки 04.01",
    ):
        body, rows = brain.respond(repo, question, now=now)
        assert "Неделя практики" in body and len(rows) == 1, question
        assert (
            "Сегодняшнее" not in body
            and "месяц" not in body
            and "Вчерашняя" not in body
        )
    for question in ("Что сегодня?", "План на эту неделю", "Что сегодня и завтра?"):
        body, rows = brain.respond(repo, question, now=now)
        assert "Сегодняшнее" in body and len(rows) == 1
        assert "Неделя практики" not in body and "даты" not in body
    for question in (
        "Что на послезавтра?",
        "Какие события на завтра?",
        "Что на 32 декабря?",
        "Какие сроки 31.02?",
        "Что будет 01.01.2026?",
    ):
        body, rows = brain.respond(repo, question, now=now)
        assert not rows and "Неделя практики" not in body, question
    assert not brain.respond(repo, "Что на сегодня?", now=now + timedelta(hours=5))[1]
    assert brain.respond(repo, "/search завтра", now=now)[1] == []


def test_identical_event_and_deadline_keep_correct_date_prefix(archive):
    repo, _ = archive
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    card(repo, now, "Защита проекта", due="2026-12-30", event="2027-01-04T06:00:00Z")
    body, _ = brain.respond(repo, "Что на 4 января?", now=now)
    assert "Защита" in body and "09:00 МСК" in body and "срок " not in body
    assert not brain.respond(repo, "Какие дедлайны на 4 января?", now=now)[1]
    assert "срок 30.12.2026" in brain.respond(repo, "Сроки сегодня", now=now)[0]


@pytest.mark.parametrize(
    "when",
    ["к пятнице", "до пятницы", "до 01.01.27", "по 1 января", "до 1 января 2027 года"],
)
def test_until_a_date_includes_earlier_results_without_altering_search(archive, when):
    repo, _ = archive
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    card(repo, now, "Ранний отчёт", due="2026-12-30")
    card(repo, now, "Крайний отчёт", ids=("2",), due="2027-01-01")
    card(repo, now, "Более поздний отчёт", due="2027-01-02")
    body, rows = brain.respond(repo, "Что сдать " + when + "?", now=now)
    assert "Ранний" in body and "Крайний" in body and "поздний" not in body
    assert len(rows) == 2


def test_a_malformed_day_never_expands_a_scope_or_shows_another_course(archive):
    repo, _ = archive
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    card(repo, now, "Консультация по практике", due="2026-12-31")
    card(repo, now, "Сдать отчёт по финансам", ids=("2",), due="2026-12-31")
    text, _ = brain.respond(repo, "Сроки по финансам на 31.12.26", now=now)
    assert "финансам" in text and "практике" not in text
    assert not brain.respond(repo, "Сроки 31.99", now=now)[1]
    assert not brain.respond(repo, "Сроки 01.01 и 31.12", now=now)[1]
    assert not brain.respond(repo, "Сроки 31.12.25", now=now)[1]
    assert "ВКР" in brain.respond(repo, "/search вкр", now=now)[0]


@pytest.mark.parametrize(
    "month,name", [(9, "сентября"), (10, "октября"), (11, "ноября")]
)
def test_autumn_dates_and_timed_lectures_distinct_from_archive_and_files(
    archive, month, name
):
    repo, _ = archive
    now = datetime(2026, month, 5, 12, tzinfo=UTC)
    card(repo, now, "Лекция по финансам", event=f"2026-{month:02}-06")
    card(repo, now, "Другая лекция", ids=("2",), event=f"2026-{month:02}-07")
    for query in (f"Что на 6 {name}?", "Какие лекции завтра?", f"Лекция 6 {name}"):
        text, rows = brain.respond(repo, query, now=now)
        assert "Лекция по финансам" in text and "Другая" not in text, query
        assert len(rows) == 1
    for query in (
        f"/archive 6 {name}",
        f"Файлы лекции 6 {name}",
        "Запись лекции завтра",
    ):
        assert "Лекция по финансам" not in brain.respond(repo, query, now=now)[0]
