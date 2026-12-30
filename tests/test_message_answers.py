"""Full-history retrieval for the private answer socket, using fictional messages."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import legacy_archive as study_sync
import pytest
from test_account_sync import choose, client, msg, user
from test_study_sync import study as study  # noqa: PLC0414

from assistant import (
    account_catalog,
    account_sync,
    answers,
    conversations,
    digests,
    study_ai,
)
from assistant import study as study_service
from assistant import study_writer as writer
from assistant.settings import SettingsRepo


@pytest.fixture
def messages(study):
    original, source, policy = study
    cfg = replace(original.config, study_proxy="https://llm.example.org/v1")
    repo = SettingsRepo(original.store, cfg, authoritative=True)
    study_sync.refresh(repo, source, policy, enroll=True)
    cat = account_catalog.Catalog(
        repo.store, study_sync.Policy.model_validate(policy), 42
    )
    cat.attach()
    tg = client(user(77, username="DesignOffice"))
    peers = asyncio.run(account_sync.inventory(cat, tg))
    sid = choose(cat)
    now = datetime.now(UTC)
    rows = []
    for i, body in enumerate(
        [
            "Эскиз для Нептуна привезём на Заречную, в павильон Лютик. https://private.test @login",
            "Нет, новый адрес — павильон Василёк.",
            *["Обед в кафе, всем хорошего дня!"] * 660,
            "Кодовый цвет осенней коллекции — янтарь.",
        ],
        1,
    ):
        m = msg(i, body)
        m.date = now - timedelta(days=5 if i < 3 else 1, seconds=1000 - i)
        row = account_sync.record(m, peers[sid])
        if i == 2:
            row["reply_to_message_id"] = 1
        rows.append(row)
    for pos in range(len(rows), 0, -100):
        cat.apply(
            sid,
            77,
            cat.plan(sid),
            list(reversed(rows[max(0, pos - 100) : pos])),
            pos <= 100,
        )
    assert repo.store.message(sid, "1")
    return repo, sid


def provider(
    monkeypatch,
    term="нептун",
    answer="Эскиз лучше везти в павильон Василёк.",
    match="Василёк",
):
    calls = []

    def request(req):
        calls.append(req)
        if req.task == "lookup":
            assert not req.facts
            return writer.Output(items=[], searches=[term])
        n = next(n for n, fact in enumerate(req.facts, 1) if match in fact.title)
        return writer.Output(items=[writer.Item(text=answer, refs=[n])])

    monkeypatch.setattr(writer, "request", request)
    return calls


def test_old_original_reply_and_validated_source_without_review(messages, monkeypatch):
    repo, sid = messages
    calls = provider(monkeypatch)
    response = answers.ask(repo, "Куда везти макет для морского проекта?", [sid])
    assert [r.task for r in calls] == ["lookup", "answer"]
    body = calls[1].model_dump_json()
    assert "Заречную" in body and "Василёк" in body
    for private in [
        sid,
        "DesignOffice",
        "Чат 77",
        "private.test",
        "@login",
        "Деканат",
        "Группа. Берём проект",
    ]:
        assert private not in body
    assert len(calls[1].facts) <= 32
    assert response["engine"] == writer.MODEL and "Василёк" in response["text"]
    assert [(s["source_id"], s["id"]) for s in response["sources"]] == [(sid, "2")]


def test_scope_and_previous_turn_never_expand_across_folders(messages, monkeypatch):
    repo, sid = messages
    calls = provider(monkeypatch, "ВКР", "ВКР сдаём на этой неделе.", "ВКР")
    first = conversations.submit(repo, "Что с дипломом?", ["news"], None, str(uuid4()))
    assert first["sources"][0]["id"] == "1"
    conversations.submit(
        repo, "А когда?", ["news"], first["conversation_id"], str(uuid4())
    )
    assert calls[-1].previous_question == "Что с дипломом?" and any(
        f.previous for f in calls[-1].facts
    )
    assert all(
        "Берём проект" not in req.model_dump_json()
        and "павильон" not in req.model_dump_json()
        for req in calls
    )
    repo.store.action("team", "pause")
    calls = provider(monkeypatch, "осенняя коллекция", "Цвет — янтарь.", "янтарь")
    a = answers.ask(repo, "Что за цвет коллекции?", None, delivery=True)
    assert a["sources"][0]["source_id"] == sid
    assert all("Берём проект" not in r.model_dump_json() for r in calls)


def test_no_writer_without_private_proxy(messages, monkeypatch):
    repo, sid = messages
    repo.config = replace(repo.config, study_proxy="")
    calls = provider(monkeypatch)
    answers.ask(repo, "Нептун?", [sid])
    assert not calls and not repo.store.allowed(sid, "model")


def test_raw_revoke_or_regrant_during_inference_cancels_publication(
    messages, monkeypatch
):
    repo, sid = messages

    def cancel(req):
        if req.task == "lookup":
            return writer.Output(items=[], searches=["проект"])
        repo.store.action(sid, "pause")
        return writer.Output(items=[writer.Item(text="Старый адрес.", refs=[1])])

    monkeypatch.setattr(writer, "request", cancel)
    with pytest.raises(PermissionError):
        answers.ask(repo, "Нептун?", [sid], thread=conversations.Context([]))


def test_unseen_originals_form_a_digest_and_do_not_escape_window(messages, monkeypatch):
    repo, sid = messages
    calls = provider(
        monkeypatch, "коллекция", "У коллекции выбран цвет — янтарь.", "янтарь"
    )
    now = datetime.now(UTC)
    output = study_ai.compose(
        repo, "коллекция", [sid], now=now, since=now - timedelta(days=2), delivery=True
    )
    assert output and output[2] == writer.MODEL and output[1][0]["source_id"] == sid
    assert [r.task for r in calls] == ["digest"]
    assert "Нептун" not in calls[0].model_dump_json()
    assert len(calls[0].facts) <= 16
    digests._init(repo)
    d = {
        "title": "Студия",
        "prompt": "коллекция",
        "source_ids": [sid],
        "delivery": "text",
    }
    assert (
        "янтарь"
        in study_service.briefing(repo, d, "archive:test", False, now, preview=True)[
            "text"
        ]
    )


def test_extra_message_dependency_erases_an_answer_after_edit(messages, monkeypatch):
    repo, sid = messages
    provider(monkeypatch)
    res = conversations.submit(repo, "Нептун?", [sid], None, str(uuid4()))
    assert res["sources"][0]["id"] == "2"
    assert conversations.listing(repo)
    with repo.store._db(True) as db:
        db.execute("DELETE FROM data_message WHERE sid=? AND mid='1'", (sid,))
    assert not conversations.listing(repo)


def test_pause_between_search_plan_and_retrieval_cannot_send_originals(
    messages, monkeypatch
):
    repo, sid = messages
    calls = []

    def pause(req):
        calls.append(req)
        repo.store.action(sid, "pause")
        return writer.Output(items=[], searches=["проект"])

    monkeypatch.setattr(writer, "request", pause)
    with pytest.raises(PermissionError):
        answers.ask(repo, "Что с Нептуном?", [sid])
    assert len(calls) == 1 and calls[0].task == "lookup" and not calls[0].facts


def test_free_form_search_in_topic_and_day_ignores_outside_messages(
    messages, monkeypatch
):
    repo, sid = messages
    stamp = repo.store.message(sid, "1")["sent_at"]
    from assistant.study_text import MSK

    day = datetime.fromisoformat(stamp).astimezone(MSK).date().isoformat()

    def request(req):
        if req.task == "lookup":
            return writer.Output(
                items=[], searches=[], recent=True, start_day=day, end_day=day
            )
        assert req.task == "answer"
        assert "Василёк" in req.model_dump_json()
        assert "янтарь" not in req.model_dump_json()
        assert "Обед в кафе" not in req.model_dump_json()
        return writer.Output(items=[writer.Item(text="Обсуждался адрес.", refs=[1])])

    monkeypatch.setattr(writer, "request", request)
    assert (
        answers.ask(repo, "Что писали пять дней назад?", [sid])["engine"]
        == writer.MODEL
    )


def test_selected_topic_is_fenced_for_both_hits_and_neighbor_search(
    messages, monkeypatch
):
    repo, _ = messages
    item = next(s for s in repo.store.sources() if s["id"] == "news")
    repo.store.select(
        {"dialog_id": "news", "topic_ids": ["1"], "since": item["since"]},
        generation=item["selection_version"],
    )
    calls = provider(monkeypatch, "ВКР", "ВКР сдаём на этой неделе.", "ВКР")
    res = answers.ask(repo, "Что с ВКР и практикой?", ["news"])
    assert res["engine"] == writer.MODEL
    assert "заявления" not in calls[-1].model_dump_json()
    assert all(m["topic_id"] == "1" for m in res["sources"])


def test_overview_keeps_quiet_chats_without_sorting_the_whole_archive(messages):
    """A general question must fit the same small tmpfs as the normal API."""
    from assistant import study_lookup

    repo, sid = messages
    now = datetime.now(UTC)
    with repo.store._db(True) as db:
        db.execute(
            """WITH RECURSIVE n(i) AS (VALUES(1000) UNION ALL SELECT i+1 FROM n WHERE i<12000)
        INSERT INTO data_message(sid,mid,sent,body,version)
        SELECT ?,i,strftime('%Y-%m-%dT%H:%M:%f000Z',?,printf('-%d seconds',(12000-i)/5)),
               'Обсуждение '||i, 'message-'||i FROM n""",
            (sid, (now - timedelta(hours=1)).isoformat()),
        )
        scope = study_service._scope(db, [sid, "news"])
        steps = 0

        def count():
            nonlocal steps
            steps += 1000
            return 0

        db.set_progress_handler(count, 1000)
        rows = study_lookup.find(
            repo,
            db,
            scope,
            "",
            now,
            [],
            None,
            (),
            writer.Output(items=[], recent=True),
            limit=32,
        )
        db.set_progress_handler(None, 0)
        assert {m["source_id"] for m, _ in rows} == {sid, "news"}
        assert steps < 250000
