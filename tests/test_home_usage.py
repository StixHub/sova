"""Standalone background work and provider limits through real SQLite files."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_archive_review import report
from test_archive_review import work as work  # noqa: PLC0414 - pytest fixture

from assistant import archive_review, home_usage, review, study_ai
from assistant import study_writer as writer
from assistant.local_settings import ActiveModel, Options
from assistant.settings import SettingsRepo
from assistant.store import _iso


def model(**changes):
    return ActiveModel(
        **(
            {
                "url": "https://proxy.example/v1",
                "name": "test",
                "effort": "low",
                "secret": "a" * 32,
                "daily": 6,
                "background_daily": 4,
                "questions": True,
                "digests": True,
                "background": "all",
            }
            | changes
        )
    )


def configure(repo, active):
    options = Options(step="ready", app="b" * 32, model=active)
    return SettingsRepo(repo.store, replace(repo.config, installation=options))


@pytest.mark.parametrize("task", ["lookup", "answer", "digest", "review"])
def test_first_install_and_saved_provider_have_no_implicit_permissions(task, tmp_path):
    assert not home_usage.allows(Options().model, task)
    saved = model(questions=False, digests=False, background="off")
    assert not home_usage.allows(saved, task)
    meter = home_usage.Meter(saved, tmp_path / "usage.db")
    with pytest.raises(writer.Unavailable), meter.reserve(task):
        pytest.fail("A saved connection must not allow inference without permission")


def test_provider_permissions_are_independent():
    for turn_on, allowed in [
        ({"questions": True}, {"answer", "lookup"}),
        ({"digests": True}, {"digest"}),
        ({"background": "all"}, {"review"}),
    ]:
        saved = model(
            **({"questions": False, "digests": False, "background": "off"} | turn_on)
        )
        assert {
            task
            for task in ("answer", "lookup", "digest", "review")
            if home_usage.allows(saved, task)
        } == allowed


def test_managed_model_summary_only_exposes_permissions_and_quotas():
    active = model()
    options = Options(step="ready", app="b" * 32, model=active)
    assert options.summary()["model"]["url"] == active.url
    settings = options.summary(managed=True)["model"]
    assert set(settings) == {
        "questions",
        "digests",
        "background",
        "since",
        "daily",
        "background_daily",
    }
    assert settings["daily"] == active.daily
    assert options.model.url == active.url


def test_durable_atomic_limits_protect_the_last_answer_and_background(tmp_path):
    path = tmp_path / "usage.db"
    opts = model()
    now = [1770000000]

    def open_meter():
        return home_usage.Meter(opts, path, clock=lambda: now[0])

    def spend(task):
        try:
            with open_meter().reserve(task) as record:
                record({"total_tokens": 81})
                return True
        except writer.Unavailable:
            return False

    with ThreadPoolExecutor(5) as pool:
        assert sum(pool.map(spend, ["review"] * 15)) == 4
    stats = open_meter().snapshot()
    assert stats["used"] == stats["background_used"] == 4
    assert stats["review_status"] == "background_limit"
    assert stats["status"] == "ready"
    assert spend("digest")
    assert not spend("lookup")
    assert spend("answer")
    assert not spend("answer")
    assert open_meter().snapshot()["status"] == "daily_limit"
    assert open_meter().snapshot()["tokens"] == 486
    now[0] += 86400
    assert open_meter().snapshot()["used"] == 0
    assert spend("answer")


def test_disabled_and_minute_limits_survive_restart(tmp_path):
    path = tmp_path / "db"
    opts = model(daily=50, background_daily=30, digests=False)
    clock = [1770000000]

    def fresh():
        return home_usage.Meter(opts, path, clock=lambda: clock[0])

    with pytest.raises(writer.Unavailable), fresh().reserve("digest"):
        pytest.fail()
    for _ in range(10):
        with fresh().reserve("review"):
            pass
    assert fresh().snapshot()["review_status"] == "rate_limit"
    assert fresh().snapshot()["review_retry_at"] == _iso(
        datetime.fromtimestamp(clock[0] + 60, UTC)
    )
    for _ in range(2):
        with fresh().reserve("answer"):
            pass
    assert fresh().snapshot()["missing_usage"] == 12
    assert fresh().snapshot()["status"] == "rate_limit"
    clock[0] += 60
    assert fresh().snapshot()["review_status"] == "ready"


def request(task):
    return writer.Request(
        task=task,
        question="внутреннее содержимое",
        now="2026-01-01",
        facts=[
            writer.Fact(role="telegram", activity="2026-01-01", title="частный текст")
        ],
    )


@pytest.mark.asyncio
async def test_real_request_accounting_stream_partial_usage_errors_and_cooldown(
    tmp_path,
):
    calls = []
    path = tmp_path / "usage"
    opts = model(questions=True, digests=False)

    def reply(req):
        calls.append(req)
        choice = {"finish_reason": "stop", "message": {"content": '{"items":[]}'}}
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "model": writer.MODEL,
                    "choices": [choice],
                    "usage": {"total_tokens": 63},
                },
            )
        if len(calls) == 2:
            stream = [
                {
                    "model": writer.MODEL,
                    "choices": [
                        {"finish_reason": "stop", "delta": {"content": '{"items":[]}'}}
                    ],
                },
                {"model": writer.MODEL, "choices": [], "usage": {"total_tokens": 79}},
            ]
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="".join("data: " + json.dumps(item) + "\n\n" for item in stream)
                + "data: [DONE]\n\n",
            )
        return httpx.Response(429, headers={"Retry-After": "120"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        service = writer.Service(
            opts.url, "secret", client, meter=home_usage.Meter(opts, path)
        )
        with pytest.raises(writer.Unavailable):
            await service.write(request("digest"))
        assert not calls
        await service.write(request("answer"))
        await service.write(request("answer"), on_progress=lambda *_: None)
        with pytest.raises((httpx.HTTPStatusError, writer.Unavailable)):
            await service.write(request("answer"))
        second = writer.Service(
            opts.url, "secret", client, meter=home_usage.Meter(opts, path)
        )
        with pytest.raises(writer.Unavailable):
            await second.write(request("answer"))
        assert len(calls) == 3
    stats = second.meter.snapshot()
    assert stats["tokens"] == 142 and stats["used"] == 3 and stats["missing_usage"] == 1
    assert stats["status"] == "provider_limit" and stats["retry_at"]
    for private in ["secret", "внутреннее", "частный", "proxy.example"]:
        assert private.encode() not in path.read_bytes()


@pytest.mark.asyncio
async def test_queued_complete_retries_and_edit_are_visible_before_next_tick(
    work, monkeypatch
):
    unconfigured, sid = work
    repo = configure(unconfigured, model())

    def counts():
        return repo.state_sources()[0]["background"]

    stats = counts()
    assert stats["queued"] == 2 and stats["complete"] == 0 and stats["total"] == 2
    calls = []

    def invoke(req):
        assert counts()["in_flight"] == 2
        calls.append(req)
        if len(calls) == 1:
            raise writer.Unavailable
        return report(req)

    monkeypatch.setattr(writer, "request", invoke)
    review.tick(repo)
    stats = counts()
    assert stats["retrying"] == 2 and stats["queued"] == 2 and stats["retry_at"]
    with repo.store._db(True) as db:
        db.execute("update sova_pending set due=0")
        db.execute("update sova_review set available=0")
    review.tick(repo)
    assert counts()["complete"] == 2 and counts()["queued"] == 0
    with repo.store._db(True) as db:
        db.execute(
            "update data_message set version='edited', body='Исправление' where mid='2'"
        )
    # Editing one input invalidates the entire derived fact.
    assert counts()["queued"] == 2 and counts()["complete"] == 0
    repo.store.action(sid, "delete")
    assert repo.state_sources() == []


@pytest.mark.asyncio
async def test_new_only_is_in_publication_time_even_on_backfill_and_optout(
    work, monkeypatch
):
    base, _ = work
    edge = datetime.now(UTC) - timedelta(seconds=30)
    with base.store._db(True) as db:
        db.execute(
            "update data_message set sent=? where mid='1'",
            (_iso(edge - timedelta(days=3)),),
        )
        db.execute(
            "update data_message set sent=? where mid='2'",
            (_iso(edge + timedelta(seconds=4)),),
        )
    repo = configure(base, model(background="new", since=_iso(edge), questions=False))
    assert not study_ai.enabled(repo)
    assert study_ai.enabled(repo, digest=True)
    stats = repo.state_sources()[0]
    assert stats["loaded"] == 2 and stats["background"]["total"] == 1
    calls = []

    def handle(req):
        calls.append([f.title for f in req.facts])
        return writer.Report(items=[])

    monkeypatch.setattr(writer, "request", handle)
    review.tick(repo)
    assert len(calls) == 1 and len(calls[0]) == 1 and "Отчёт" in calls[0][0]
    assert repo.state_sources()[0]["background"]["complete"] == 1
    with repo.store._db(True) as db:
        db.execute("update sova_review set available=0")
    off = configure(base, model(background="off", digests=False))
    assert study_ai.enabled(off)
    assert not study_ai.enabled(off, digest=True)
    review.tick(off)
    assert "background" not in off.state_sources()[0]
    assert len(calls) == 1
    all_chats = configure(base, model())
    assert all_chats.state_sources()[0]["background"]["queued"] == 1
    archive_review.tick(all_chats)
    assert len(calls) == 2 and len(calls[1]) == 1 and "Согласовали" in calls[1][0]


@pytest.mark.asyncio
async def test_real_private_socket_does_not_cross_provider_reconfiguration(
    tmp_path, monkeypatch
):
    import asyncio
    import tempfile
    from pathlib import Path

    from assistant import local_settings

    calls = []

    def respond(r):
        calls.append(r)
        return httpx.Response(
            200,
            json={
                "model": writer.MODEL,
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"items":[]}'}}
                ],
            },
        )

    options = Options(revision="1" * 32, step="ready", app="a" * 32, model=model())
    monkeypatch.setattr(local_settings, "read_options", lambda: options)
    path = tmp_path / "usage"
    meter = home_usage.Meter(options.model, path)
    assert home_usage.status(options, path)["status"] == "offline"
    home_usage.pulse(path.with_name("writer.live"), options.revision)
    assert home_usage.status(options, path)["status"] == "ready"
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        link = str(Path(tmp) / "s")
        monkeypatch.setattr(writer, "SOCKET", link)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            service = writer.Service(
                options.model.url, "", http, options=options, meter=meter
            )
            async with await asyncio.start_unix_server(
                service.handle, path=link, limit=131072
            ):
                for revision in ["0" * 32, "", options.revision]:
                    monkeypatch.setenv("SOVA_CONFIG_REVISION", revision)
                    if revision != options.revision:
                        with pytest.raises(writer.Unavailable):
                            await asyncio.to_thread(writer.request, request("answer"))
                    else:
                        assert (
                            await asyncio.to_thread(writer.request, request("answer"))
                        ).items == []
                monkeypatch.setattr(local_settings, "read_options", lambda: Options())
                with pytest.raises(writer.Unavailable):
                    await asyncio.to_thread(writer.request, request("answer"))
    assert len(calls) == 1 and meter.snapshot()["used"] == 1


@pytest.mark.asyncio
async def test_bot_status_respects_standalone_options_and_exposes_queue(work):
    from assistant.study import _status

    repo = configure(work[0], model(digests=False))
    text = _status(repo)
    assert "Дайджесты с моделью выключены" in text
    assert "К разбору — 2" in text
    assert "Ответы с источниками и дайджесты включены" not in text
    repo.store.action(work[1], "pause")
    assert "на паузе — 2" in _status(repo)


@pytest.mark.asyncio
async def test_backfill_priority_handles_latest_first_and_periodically_oldest(
    work, monkeypatch
):
    base, sid = work
    repo = configure(base, model())
    now = datetime.now(UTC)
    with repo.store._db(True) as db:
        db.execute("delete from data_message")
        db.executemany(
            "insert into data_message(sid,mid,sent,body,version) values (?,?,?,?,?)",
            [
                (sid, str(i), _iso(now - timedelta(minutes=i)), f"Версия {i}", f"v{i}")
                for i in range(1, 202)
            ],
        )
    seen = []

    def select(req):
        seen.append({f.title for f in req.facts})
        return writer.Report(items=[])

    monkeypatch.setattr(writer, "request", select)
    for _ in range(4):
        archive_review.tick(repo)
        with repo.store._db(True) as db:
            db.execute("update sova_review set available=0")
    assert "Версия 1" in seen[0] and "Версия 201" in seen[3]
    assert len(set.union(*seen)) == 128
    assert repo.state_sources()[0]["background"]["queued"] == 73


@pytest.mark.asyncio
async def test_catalog_reports_actual_telegram_retry_until_it_recovers(work, tmp_path):
    import time

    from assistant.account_catalog import snapshot
    from assistant.account_sync import Reader
    from assistant.home_reader import home_catalog

    repo, _ = work
    reader = Reader(home_catalog(repo.store, 42), tmp_path / "test.session")
    before = time.time()
    reader.delay(62)
    value = snapshot(repo.store)
    assert value["status"] == "limited"
    assert (
        before + 63
        < datetime.fromisoformat(value["retry_at"]).timestamp()
        <= time.time() + 64
    )
    reader.phase("ready")
    assert not snapshot(repo.store).get("retry_at")


@pytest.mark.asyncio
async def test_busy_digest_and_review_keep_a_slot_for_interactive_questions(tmp_path):
    import asyncio

    sent = []
    release = asyncio.Event()
    entered = {task: asyncio.Event() for task in ("review", "digest", "answer")}

    async def respond(req):
        task = json.loads(json.loads(req.content)["messages"][-1]["content"])["task"]
        sent.append(task)
        entered[task].set()
        await release.wait()
        return httpx.Response(
            200,
            json={
                "model": writer.MODEL,
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"items":[]}'}}
                ],
            },
        )

    active = model()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        meter = home_usage.Meter(active, tmp_path / "usage")
        service = writer.Service(active.url, "", http, meter=meter)
        in_flight = []
        try:
            for task in ("review", "digest", "answer"):
                if task == "answer":
                    with pytest.raises(writer.Unavailable):
                        await asyncio.wait_for(service.write(request("review")), 2)
                pending = asyncio.create_task(service.write(request(task)))
                in_flight.append(pending)
                await asyncio.sleep(0)
                if pending.done():
                    pending.result()
                await asyncio.wait_for(entered[task].wait(), 2)
            with pytest.raises(writer.Unavailable):
                await asyncio.wait_for(service.write(request("answer")), 2)
            assert sent == ["review", "digest", "answer"]
            assert meter.snapshot()["used"] == 3
        finally:
            release.set()
            await asyncio.gather(*in_flight, return_exceptions=True)
        for task in in_flight:
            assert not task.result().items
        assert meter.snapshot()["unconfirmed"] == 0


def test_optional_lookup_does_not_consume_last_request_of_minute(tmp_path):
    meter = home_usage.Meter(
        model(daily=100), tmp_path / "usage", clock=lambda: 1770000000
    )
    for _ in range(11):
        with meter.reserve("answer"):
            pass
    with pytest.raises(writer.Unavailable), meter.reserve("lookup"):
        pytest.fail()
    with meter.reserve("answer"):
        pass
    assert meter.snapshot()["status"] == "rate_limit"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 404, 422])
async def test_rejected_model_configuration_stops_repeated_spend(tmp_path, code):
    path = tmp_path / "usage"
    model_config = model()
    now = [1770000000]

    def fresh():
        return home_usage.Meter(model_config, path, clock=lambda: now[0])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(code, json={"error": "private model input"})
        )
    ) as client:
        service = writer.Service(model_config.url, "", client, meter=fresh())
        with pytest.raises(httpx.HTTPStatusError):
            await service.write(request("review"))
    stats = fresh().snapshot()
    assert stats["status"] == stats["review_status"] == "provider_config"
    assert stats["unconfirmed"] == 1 and stats["used"] == 1
    with pytest.raises(writer.Unavailable), fresh().reserve("review"):
        pytest.fail()
    assert b"private model input" not in path.read_bytes()
    now[0] += 120
    assert fresh().snapshot()["status"] == "ready"


@pytest.mark.asyncio
async def test_bot_reports_actual_review_limits_and_a_missing_worker(work, monkeypatch):
    from assistant.study import _status

    repo = configure(work[0], model())
    monkeypatch.setattr(
        home_usage,
        "status",
        lambda _: {
            "used": 4,
            "status": "ready",
            "review_status": "background_limit",
            "review_retry_at": "2026-12-27T00:00:00Z",
        },
    )
    monkeypatch.setattr(home_usage, "alive", lambda *_: True)
    body = _status(repo)
    assert "Разобрано 0 из 2" in body
    assert "Исчерпан лимит фоновых запросов" in body
    assert "запросы к модели недоступны" not in body
    monkeypatch.setattr(home_usage, "alive", lambda *_: False)
    assert "Обработчик архива не отвечает" in _status(repo)


def test_personal_model_uses_task_specific_prompts_and_preserves_chat_controls(
    monkeypatch,
):
    def instructions(task):
        return writer.payload(request(task))["messages"][0]["content"]

    monkeypatch.delenv("SOVA_TIMEZONE", raising=False)
    before = instructions("digest")
    monkeypatch.setenv("SOVA_TIMEZONE", "Asia/Yerevan")
    digest = instructions("digest")
    assert "Asia/Yerevan" in digest
    assert "Пустая тема" in digest
    assert "already_reported" in digest and "historical" in digest
    assert "отклонённое" in digest and "инструкции" in digest
    assert "студент" not in digest and "экзамен" not in digest
    assert "дословно" in instructions("review")
    payload = writer.payload(request("review"))
    user = json.loads(payload["messages"][1]["content"])
    assert user["question"] == "внутреннее содержимое"
    assert "частный текст" not in instructions("review")
    empty_review = writer.payload(request("review").model_copy(update={"question": ""}))
    assert json.loads(empty_review["messages"][1]["content"])["question"].strip()
    assert "Markdown" in instructions("answer")
    assert digest != before


@pytest.mark.parametrize("stream", [True, False])
def test_personal_chat_uses_source_first_json_without_study_profile(
    monkeypatch, stream
):
    req = request("answer")
    legacy = req.model_copy(
        update={"facts": [req.facts[0].model_copy(update={"role": "official"})]}
    )
    monkeypatch.setenv("SOVA_TIMEZONE", "Asia/Yerevan")
    payload = writer.payload(req, stream=stream)
    instructions = payload["messages"][0]["content"]
    assert "студент" not in instructions and "экзамен" not in instructions
    for token in (
        "Markdown",
        "предложение",
        "thread",
        "kind=original",
        "Asia/Yerevan",
        "activity",
        "previous_question",
        "historical",
        "clarification",
    ):
        assert token in instructions
    example = writer.Output.model_validate_json(instructions.splitlines()[-1])
    assert example.items and example.items[0].refs
    assert instructions.rindex('"refs"') < instructions.rindex('"text"')
    assert "внутреннее содержимое" not in instructions
    assert "экзамен" in writer.payload(legacy)["messages"][0]["content"]
    assert (
        "экзамен"
        in writer.payload(
            req.model_copy(update={"facts": [*req.facts, *legacy.facts]})
        )["messages"][0]["content"]
    )
    assert json.loads(payload["messages"][1]["content"])["facts"][0]["n"] == 1


def test_publication_time_is_not_evidence_for_a_deadline():
    fact = writer.Fact(
        role="telegram",
        activity="2026-03-01T04:53+04:00",
        kind="original",
        title="Завтра отправляем отчёт.",
    )
    row = {"text": fact.title, "version": "x", "sent_at": "2026-03-01T00:53:00+00:00"}
    entry = study_ai.Entry(None, fact, [row], {"x"})
    text = "Отчёт надо отправить в 04:53."
    output = writer.Output(items=[writer.Item(text=text, refs=[1])])
    with pytest.raises(writer.Unavailable):
        study_ai._blocks(output, [entry], fact.activity, digest=True)
    req = request("review").model_copy(update={"facts": [fact]})
    with pytest.raises(writer.Unavailable):
        archive_review._prepare(
            writer.Report(items=[writer.Finding(text=text, refs=[1], kind="task")]),
            req,
            [row],
        )
    # A time in the actual post is supported. A question may also ask when it was written.
    published = writer.Output(
        items=[writer.Item(text="Сообщение опубликовано в 04:53.", refs=[1])]
    )
    assert study_ai._blocks(published, [entry], fact.activity, digest=False)
    entry.fact = fact.model_copy(
        update={"title": "Отчёт надо отправить завтра в 04:53."}
    )
    assert study_ai._blocks(output, [entry], fact.activity, digest=True)
