"""Study synthesis and transport. Full search planning is covered in test_message_answers."""

import asyncio
import json
import tempfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from test_study_questions import archive as archive  # noqa: PLC0414
from test_study_questions import card
from test_study_sync import study as study  # noqa: PLC0414

from assistant import answers, conversations, digests, study_lookup
from assistant import study as archive_service
from assistant import study_writer as writer
from assistant.study_text import MSK

PROXY = "https://llm.example.org/v1"


def result(text="Экзамен пройдёт завтра.", refs=(1,)):
    return writer.Output(items=[writer.Item(text=text, refs=list(refs))])


@pytest.fixture
def ready(archive, monkeypatch):
    # Isolate synthesis from the separate question-only synonym lookup.
    monkeypatch.setattr(study_lookup, "plan", lambda *_: writer.Output(items=[]))
    repo, now = archive
    repo.config = replace(repo.config, study_proxy=PROXY)
    next_day = (now.astimezone(MSK) + timedelta(days=1)).date().isoformat()
    card(
        repo,
        now,
        "Corporate finance exam",
        event=next_day,
        kind="schedule",
        summary="Exam tomorrow. Bring a calculator.",
    )
    card(repo, now, "Непроверенные слухи", sid="team", ids=("3",))
    calls = []

    def respond(payload):
        calls.append(payload)
        n = next(i for i, f in enumerate(payload.facts, 1) if "Corporate" in f.title)
        return result(
            "Завтра экзамен по корпоративным финансам. Возьми калькулятор.", [n]
        )

    monkeypatch.setattr(writer, "request", respond)
    return repo, now, calls


def test_free_question_has_moscow_time_citation_and_no_unrelated_chat_text(
    ready,
):
    repo, now, calls = ready
    a = answers.ask(repo, "Мне брать что-нибудь на экзамен?", ["news"], delivery=True)
    assert a["engine"] == "gpt-6.3-astra" and a["mode"] == "archive"
    assert a["text"].startswith("Завтра экзамен") and a["text"].endswith(
        "калькулятор. [1]"
    )
    assert [r["id"] for r in a["sources"]] == ["1"]
    assert len(calls) == 1 and calls[0].task == "answer"
    assert calls[0].now.endswith("+03:00")
    assert (
        calls[0].facts[0].event_at
        == (now.astimezone(MSK).date() + timedelta(days=1)).isoformat()
    )
    body = calls[0].model_dump_json()
    assert "Corporate" in body and "Непроверенные" not in body
    assert a["sources"][0]["text"] in body
    for secret in [
        a["sources"][0]["author"],
        "source_title",
        "t.me/",
        "sender_id",
        "source_id",
        "version",
    ]:
        if secret:
            assert secret not in body
    assert not repo.store.allowed("news", "model")
    assert not repo.store.allowed("news", "mcp")
    assert not repo.settings()["model_enabled"]
    assert "gpt-6.3-astra" not in archive_service.control(repo, "/status")


def test_bot_and_miniapp_keep_previous_evidence_separate(ready):
    repo, _now, calls = ready
    a = answers.ask(repo, "Как мне подготовиться?", ["news"], delivery=True)
    assert not calls[-1].facts[0].previous
    answers.ask(repo, "И что взять с собой?", ["news"], delivery=True)
    assert calls[-1].facts[0].previous
    cid = conversations.submit(repo, "Что завтра?", ["news"], None, str(uuid4()))[
        "conversation_id"
    ]
    assert not calls[-1].facts[0].previous
    request = str(uuid4())
    follow = conversations.submit(repo, "Про что ты?", ["news"], cid, request)
    assert calls[-1].facts[0].previous and calls[-1].previous_question == "Что завтра?"
    assert (
        conversations.submit(repo, "Про что ты?", ["news"], cid, request) == follow
        and len(calls) == 4
    )
    answers.reset_bot(repo)
    answers.ask(repo, "И что взять?", ["news"], delivery=True)
    assert not calls[-1].facts[0].previous
    assert a["sources"]


def test_no_writer_for_local_commands_and_explicit_quotes(ready):
    repo, _, calls = ready
    for command in ["/search диплом", "/files", "/recent", "Дай ссылку на источник 1"]:
        answers.ask(repo, command, delivery=True)
    assert not calls
    assert archive_service.control(repo, "/me")
    assert not calls


def test_digest_and_preview_are_russian_with_unified_evidence(ready):
    repo, now, calls = ready
    d = {"title": "Утро", "prompt": "", "source_ids": ["news"], "delivery": "text"}
    digests._init(repo)
    for preview in (True, False):
        a = archive_service.briefing(
            repo, d, "archive:test", False, now, preview=preview
        )
        assert calls[-1].task == "digest"
        assert a["text"].startswith("Утро") and "Возьми калькулятор. [1]" in a["text"]
        assert "Corporate" not in a["text"]
        assert a["engine"] == writer.MODEL
    assert len(calls) == 2


def test_invalid_or_unavailable_output_is_never_passed_off_as_ai(ready, monkeypatch):
    repo, _now, _calls = ready

    def missing(p):
        raise writer.Unavailable

    for fn in [
        missing,
        lambda _: result("Сдавай завтра.", [999]),
        lambda _: result("Report review and scoring confirmed."),
        lambda _: result("Ссылка https://example.net"),
        lambda _: result("Завтра в 15:43 будет экзамен."),
        lambda _: result("Подмена [3]"),
    ]:
        monkeypatch.setattr(writer, "request", fn)
        answer = answers.ask(repo, "Где будет экзамен?", ["news"])
        assert "engine" not in answer and "ИИ" in answer["text"]
        assert all(
            w not in answer["text"]
            for w in [
                "example.net",
                "завтра.",
                "15:43",
                "Report review",
                "Corporate",
                "[3]",
            ]
        )


def test_revoking_before_or_during_generation_cannot_publish(ready, monkeypatch):
    repo, _now, _calls = ready

    def mutate(payload):
        repo.store.action("news", "pause")
        return result()

    monkeypatch.setattr(writer, "request", mutate)
    with pytest.raises(PermissionError):
        answers.ask(repo, "Что взять?", ["news"], thread=conversations.Context([]))


@pytest.mark.asyncio
async def test_real_private_socket_has_fixed_model_low_and_only_one_proxy(monkeypatch):
    calls = []

    async def transport(req):
        calls.append(req)
        assert str(req.url) == PROXY + "/chat/completions"
        body = json.loads(req.content)
        assert body["model"] == "gpt-6.3-astra" and body["reasoning_effort"] == "low"
        assert body["response_format"] == {"type": "json_object"}
        assert req.headers["authorization"] == "Bearer synthetic"
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.3-astra",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": result().model_dump_json()},
                    }
                ],
            },
        )

    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = Path(tmp) / "s"
        monkeypatch.setattr(writer, "SOCKET", str(path))
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
            service = writer.Service(PROXY, "synthetic", http)
            async with await asyncio.start_unix_server(
                service.handle, path=path, limit=131072
            ):
                payload = writer.Request(
                    task="answer",
                    question="Что завтра?",
                    now="2026-03-03T17:03+03:00",
                    facts=[
                        writer.Fact(
                            title="Экзамен завтра",
                            role="official",
                            activity="2026-03-03",
                        )
                    ],
                )
                assert await asyncio.to_thread(writer.request, payload) == result()
                r, w = await asyncio.open_unix_connection(path)
                w.write(
                    json.dumps(
                        payload.model_dump() | {"url": "https://untrusted.invalid"}
                    ).encode()
                    + b"\n"
                )
                await w.drain()
                assert b"synthetic" not in await r.readline()
                w.close()
    assert len(calls) == 1


def test_inline_telegram_entities_link_the_right_message_and_never_come_from_model(
    ready,
):
    from assistant import bot

    repo, _, _ = ready
    a = answers.ask(repo, "Что взять?", ["news"], delivery=True)
    a["text"] = "📚 " + a["text"]
    a["sources"][0]["link"] = "https://t.me/class/1"

    def capture(r):
        p = json.loads(r.content)
        assert not p.get("parse_mode") and "https://" not in p["text"]
        assert p["text"] == a["text"]
        (entity,) = p["entities"]
        assert entity["type"] == "text_link" and entity["url"] == "https://t.me/class/1"
        assert (
            p["text"]
            .encode("utf-16-le")[entity["offset"] * 2 :][: entity["length"] * 2]
            .decode("utf-16-le")
            == "[1]"
        )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 111}})

    with httpx.Client(transport=httpx.MockTransport(capture)) as http:
        tg = bot.Telegram(repo.config, http)
        tg.send(digests.direct_messages(a)[0], reply_to=8)
        tg.send_release(digests.telegram_text(a))
    a["sources"][0]["link"] = "https://t.me/class/2"
    assert not hasattr(digests.direct_messages(a)[0], "entities")
    assert "https://t.me/class/2" not in digests.telegram_text(a)


def test_archive_scope_changes_between_retrieval_and_request_do_not_reach_writer(ready):
    from assistant import study_ai

    repo, _now, calls = ready

    def changed():
        repo.store.action("news", "pause")

    with pytest.raises(PermissionError):
        study_ai.compose(
            repo, "Где экзамен?", ["news"], delivery=False, check_scope=changed
        )
    assert not calls


def test_setup_and_demo_cannot_turn_writer_on(tmp_path):
    from assistant.config import Config

    for extra in [
        {"demo": True},
        {"owner_id": "42", "bot_mode": "setup", "bot_token": "test"},
    ]:
        with pytest.raises(ValueError):
            Config(tmp_path / "db", **({"demo": False} | extra), study_proxy=PROXY)
    for endpoint in [
        "http://example.org/v1",
        "https://user@example.org/v1",
        "https://app.test/v1?password",
        "https://app.test",
        "https://user:pass@app.test/v1",
    ]:
        with pytest.raises(ValueError):
            Config(tmp_path / "db", False, owner_id="42", study_proxy=endpoint)


def test_numbered_advice_and_two_disciplines_keep_independent_references(
    ready, monkeypatch
):
    repo, now, _ = ready
    card(repo, now, "Согласуй тему диплома", ids=("2",))

    def compose(req):
        exam = next(n for n, v in enumerate(req.facts, 1) if "Corporate" in v.title)
        thesis = next(n for n, v in enumerate(req.facts, 1) if "диплома" in v.title)
        return writer.Output(
            items=[
                writer.Item(text="Сначала реши два вопроса.", refs=[exam, thesis]),
                writer.Item(text="1. Подготовь калькулятор.", refs=[exam]),
                writer.Item(text="2) Согласуй тему диплома.", refs=[thesis]),
            ]
        )

    monkeypatch.setattr(writer, "request", compose)
    q = "С чего мне начать подготовку?"
    answer = answers.ask(repo, q, ["news"])
    assert answer["engine"] == writer.MODEL
    assert "1. Подготовь калькулятор. [1]" in answer["text"]
    assert "2) Согласуй тему диплома. [2]" in answer["text"]
    assert [r["id"] for r in answer["sources"]] == ["1", "2"]
    monkeypatch.setattr(
        writer, "request", lambda _: result("1. Подготовь 467 калькуляторов.")
    )
    assert not answers.ask(repo, q, ["news"]).get("engine")


def test_actor_in_telegram_uses_model_and_original_post_id_only(ready):
    from test_bot import update

    from assistant import bot

    repo, _, calls = ready
    repo.config = replace(repo.config, bot_mode="study_app")
    sent = []

    def record(text, **kwargs):
        sent.append((text, kwargs))

    msg = update(132, "Как мне подготовиться к экзамену?")
    msg["message"]["message_id"] = 57
    bot.handle(repo, msg, record)
    bot.handle(repo, msg, record)
    assert len(calls) == len(sent) == 1
    assert "калькулятор" in sent[0][0]
    assert sent[0][1] == {"reply_to": 57}
    assert "gpt-6.3-astra" not in archive_service.control(repo, "/help")


def test_owner_api_reports_separate_writer_and_reuses_real_turn(ready):
    from fastapi.testclient import TestClient
    from test_auth import TOKEN, launch, signed

    from assistant import api

    repo, _, calls = ready
    cfg = replace(repo.config, bot_token=TOKEN)
    with TestClient(
        api.create_app(cfg),
        base_url=cfg.api_origin(),
        headers={"origin": cfg.api_origin()},
    ) as c:
        assert launch(c, signed()).status_code == 200
        state = c.get("/api/state").json()
        assert state["study_writer"] == {
            "model": "gpt-6.3-astra",
            "effort": "low",
            "origin": "https://llm.example.org",
        }
        assert not state["settings"]["model_enabled"]
        src = next(s for s in state["sources"] if s["id"] == "news")
        data = {
            "question": "Что мне понадобится?",
            "conversation_id": None,
            "request_id": str(uuid4()),
            "source_ids": ["news"],
            "selection_versions": {"news": src["selection_version"]},
        }
        r = c.post("/api/ask", json=data)
        assert r.status_code == 200 and r.json()["engine"] == writer.MODEL
        assert r.json() == c.post("/api/ask", json=data).json()
        assert len(calls) == 1


def test_scheduled_writer_fires_at_slot_with_current_links_only(ready):
    from test_study import _due, _schedule

    repo, _, calls = ready
    repo.save_digest(_schedule(source_ids=["news"]))
    sent = []
    due = _due()
    digests.tick(repo, sent.append, now=due - timedelta(minutes=2))
    assert not calls and not sent
    digests.tick(repo, sent.append, now=due)
    assert len(calls) == len(sent) == 1 and calls[0].task == "digest"
    assert "Возьми калькулятор. [1]" in sent[0]
    digests.tick(repo, sent.append, now=due + timedelta(seconds=30))
    assert len(calls) == len(sent) == 1
    history = digests.history(repo)
    assert len(history) == 1 and "калькулятор" in history[0]["answer"]["text"]


def test_mixed_basic_group_and_channel_keep_clickable_references(ready, monkeypatch):
    repo, now, _ = ready
    card(repo, now, "Практика", ids=("2",))

    def compose(req):
        exam = next(n for n, v in enumerate(req.facts, 1) if "Corporate" in v.title)
        thesis = next(n for n, v in enumerate(req.facts, 1) if v.title == "Практика")
        return writer.Output(
            items=[
                writer.Item(text="Возьми калькулятор.", refs=[exam]),
                writer.Item(
                    text="О практике есть отдельное объявление.", refs=[thesis]
                ),
            ]
        )

    monkeypatch.setattr(writer, "request", compose)
    answer = answers.ask(repo, "Какие новости?", ["news"], delivery=True)
    answer["sources"][0]["link"] = "https://t.me/class/1"
    answer["sources"][1]["link"] = None
    (direct,) = digests.direct_messages(answer)
    release = digests.telegram_text(answer)
    for body in direct, release:
        assert len(body.entities) == 1
        assert body.entities[0]["url"] == "https://t.me/class/1"
        assert "https://" not in body and body.count("[2]") == 2
    assert "Источник 2" in direct and "в выпуске" in release
    assert "Источник 2" not in release
    proof = answers.ask(repo, "Источник 2", ["news"], delivery=True)
    assert [r["id"] for r in proof["sources"]] == ["2"]


def test_only_printed_digest_paragraphs_can_advance_source_coverage():
    from assistant import study_ai

    body, sources = study_ai._render(
        [
            ("Первый", [[{"version": "a"}, {"version": "extra"}]]),
            ("Слишком длинный", [[{"version": "b"}]]),
        ],
        limit=12,
    )
    assert body == "Первый [1]"
    assert [m["version"] for m in sources] == ["a", "extra"]


def test_setup_bot_in_an_installed_stack_remains_local(monkeypatch):
    from assistant.config import Config

    for name, value in {
        "MODE": "personal",
        "OWNER_ID": "123",
        "BOT_MODE": "setup",
        "STUDY_PROXY": PROXY,
    }.items():
        monkeypatch.setenv("ASSISTANT_" + name, value)
    assert not Config.from_env().study_proxy
    monkeypatch.setenv("ASSISTANT_BOT_MODE", "study_app")
    assert Config.from_env().study_proxy == PROXY


@pytest.mark.asyncio
async def test_writer_limits_and_model_mismatch_are_fail_closed(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(writer, "time", SimpleNamespace(monotonic=lambda: now[0]))
    calls = []

    async def transport(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "90"})
        return httpx.Response(
            200,
            json={
                "model": "unexpected-model",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": result().model_dump_json()},
                    }
                ],
            },
        )

    payload = writer.Request(
        task="answer",
        question="Экзамен?",
        now="2026-03-03T17:03+03:00",
        facts=[
            writer.Fact(title="Экзамен завтра", role="official", activity="2026-03-03")
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        service = writer.Service(PROXY, "synthetic", http)
        with pytest.raises(httpx.HTTPStatusError):
            await service.write(payload)
        now[0] += 89
        with pytest.raises(writer.Unavailable):
            await service.write(payload)
        assert len(calls) == 1
        now[0] += 1
        for _ in range(13):
            with pytest.raises(writer.Unavailable):
                await service.write(payload)
        assert len(calls) == 13
        service.calls.extend([now[0]] * (300 - len(service.calls)))
        now[0] += 61
        with pytest.raises(writer.Unavailable):
            await service.write(payload)
        assert len(calls) == 13
        now[0] += 86400
        with pytest.raises(writer.Unavailable):
            await service.write(payload)
        assert len(calls) == 14


def test_digest_checks_new_retellings_against_delivered_notice_on_same_day(
    archive, monkeypatch
):
    from assistant import study_ai

    repo, now = archive
    repo.config = replace(repo.config, study_proxy=PROXY)
    due = (now.astimezone(MSK) + timedelta(days=1)).date().isoformat()
    card(
        repo,
        now,
        "Исправление посещаемости",
        due=due,
        summary="Заполняйте форму только при ошибке.",
    )
    card(repo, now, "Заполнить форму", sid="team", ids=("3",), due=due)
    other_due = (now.astimezone(MSK) + timedelta(days=2)).date().isoformat()
    card(repo, now, "Коллоквиум", ids=("2",), due=other_due)
    old = {repo.store.message("news", mid)["version"] for mid in ("1", "2")}
    calls = []

    def synthesize(req):
        calls.append(req)
        assert [
            (r.title, r.already_reported) for r in req.facts if r.kind != "original"
        ] == [
            ("Заполнить форму", False),
            ("Исправление посещаемости", True),
        ]
        return writer.Output(
            items=[
                writer.Item(text="Повтор старого объявления.", refs=[2]),
                writer.Item(
                    text="Заполни форму, только если нашёл ошибку.", refs=[2, 1]
                ),
            ]
        )

    monkeypatch.setattr(writer, "request", synthesize)
    args = {
        "delivery": True,
        "now": now,
        "since": now - timedelta(days=2),
        "seen": old,
        "reminded": old,
    }
    text, evidence, engine = study_ai.compose(repo, "", ["news", "team"], **args)
    assert text == "Заполни форму, только если нашёл ошибку. [1] [2]"
    assert [r["id"] for r in evidence] == ["1", "3"]
    assert engine == writer.MODEL
    # The unreviewed file is now eligible too. Only a fully seen chat is empty.
    old.add(repo.store.message("news", "9")["version"])
    assert study_ai.compose(repo, "", ["news"], **args) is None
    assert len(calls) == 1


def test_unquoted_input_invalidates_history_without_becoming_a_citation(ready):
    from test_study import _due, _schedule

    repo, _now, _ = ready
    hidden = repo.store.message("news", "2")
    with repo.store._db(True) as db:
        db.execute(
            "INSERT INTO study_dependency(version, fid) SELECT ?, id FROM study_fact WHERE info LIKE '%Corporate%'",
            (hidden["version"],),
        )
    turn = conversations.submit(repo, "Что взять?", ["news"], None, str(uuid4()))
    cid = turn["conversation_id"]
    assert [r["id"] for r in turn["sources"]] == ["1"]
    follow = conversations.submit(repo, "Почему?", ["news"], cid, str(uuid4()))
    assert [r["id"] for r in follow["sources"]] == ["1"]
    assert all(
        len(t["answer"]["sources"]) == 1
        for t in conversations.detail(repo, cid)["turns"]
    )
    repo.save_digest(_schedule(source_ids=["news"]))
    sent = []
    due = _due()
    digests.tick(repo, sent.append, now=due - timedelta(minutes=2))
    digests.tick(repo, sent.append, now=due)
    assert len(sent) == 1
    assert [r["id"] for r in digests.history(repo)[0]["answer"]["sources"]] == ["1"]
    with repo.store._db(True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM conversation_ref WHERE cid=? AND turn IS NULL",
                (cid,),
            ).fetchone()[0]
            == 1
        )
        db.execute("DELETE FROM data_message WHERE version=?", (hidden["version"],))
    assert not conversations.listing(repo) and not digests.history(repo)


def test_update_already_in_analysis_does_not_duplicate_a_local_excerpt(
    ready, monkeypatch
):
    from assistant import study_ai

    repo, _, _ = ready
    original = repo.store.message("news", "1")
    correction = repo.store.message("news", "2")
    monkeypatch.setattr(study_ai.Updates, "corrections", lambda self, refs: [original])
    answer = answers.ask(repo, "Что взять на экзамен?", ["news"])
    assert answer["engine"] == writer.MODEL and "Уточнение от" not in answer["text"]
    monkeypatch.setattr(
        study_ai.Updates, "corrections", lambda self, refs: [correction]
    )

    def corrected(req):
        assert all(f.kind == "original" for f in req.facts)
        assert any("заявления" in f.title for f in req.facts)
        return writer.Output(items=[], clarification="Не нашла подтверждения.")

    monkeypatch.setattr(writer, "request", corrected)
    answer = answers.ask(repo, "Что взять на экзамен?", ["news"])
    assert "калькулятор" not in answer["text"] and "подтверждения" in answer["text"]


def test_digest_includes_matching_date_dispute_as_context_only(archive, monkeypatch):
    from assistant import study_ai

    repo, now = archive
    repo.config = replace(repo.config, study_proxy=PROXY)
    due = (now.astimezone(MSK) + timedelta(days=1)).date().isoformat()
    card(
        repo,
        now,
        "Корпоративные финансы: дата экзамена расходится в сообщениях",
        summary="Есть более раннее объявление.",
        ids=("1",),
    )
    card(repo, now, "Биология: дата экзамена расходится в сообщениях", ids=("2",))
    with repo.store._db(True) as db:
        db.execute("UPDATE study_fact SET origin='map'")
    card(
        repo,
        now,
        "Экзамен по корпоративным финансам",
        sid="team",
        ids=("3",),
        event=due,
    )
    calls = []

    def synthesize(req):
        calls.append(req)
        assert (
            len([r for r in req.facts if r.kind != "original"]) == 2
            and not req.facts[0].historical
        )
        assert req.facts[1].historical and "Корпоративные" in req.facts[1].title
        return writer.Output(
            items=[
                writer.Item(text="Старое объявление не новость.", refs=[2]),
                writer.Item(
                    text="Дата в вопросе расходится с объявлением.", refs=[2, 1]
                ),
            ]
        )

    monkeypatch.setattr(writer, "request", synthesize)
    args = {"delivery": True, "now": now, "since": now - timedelta(days=2)}
    text, evidence, engine = study_ai.compose(repo, "", ["news", "team"], **args)
    assert text == "Дата в вопросе расходится с объявлением. [1] [2]"
    assert [r["id"] for r in evidence] == ["1", "3"]
    assert engine == writer.MODEL
    # There is no fresh event when the originals have also been covered.
    args["seen"] = {
        repo.store.message("news", mid)["version"] for mid in ("1", "2", "9")
    }
    assert study_ai.compose(repo, "", ["news"], **args) is None
    assert len(calls) == 1


def test_study_shortcuts_expand_to_the_requested_russian_topic(ready):
    repo, _, calls = ready
    for cmd, word in (
        ("/today", "учёбе"),
        ("/deadlines", "сроки"),
        ("/thesis", "ВКР"),
        ("/archive", "архиву"),
    ):
        answers.ask(repo, cmd + " экономика", ["news"], delivery=True)
        assert word in calls[-1].question
        assert calls[-1].question.endswith("экономика")
        assert cmd not in calls[-1].question


def test_each_paragraph_can_link_to_a_different_message_of_the_same_analysis():
    from assistant import study_ai

    questions = [
        {
            "id": "11",
            "source_id": "course",
            "version": "q",
            "text": "А можно пользоваться гугл таблицей вместо экселя на экзамене?",
            "link": "https://t.me/course/11",
        },
        {
            "id": "12",
            "source_id": "course",
            "version": "reply",
            "text": "Гугл таблицы нельзя",
            "link": "https://t.me/course/12",
        },
        {
            "id": "13",
            "source_id": "course",
            "version": "date",
            "text": "Когда экзамен 24.12, сколько будет тестов?",
            "link": "https://t.me/course/13",
        },
        {
            "id": "14",
            "source_id": "course",
            "version": "website",
            "text": "Преподаватель напишет в SmartLMS.",
            "link": "https://t.me/course/14",
        },
    ]
    record = study_ai.Entry(
        "id",
        writer.Fact(
            title="Spreadsheet software",
            summary="Exam on 24 December, Google Sheets are not allowed. Instructor will post details in Smart LMS.",
            role="official",
            activity="2026-12-23",
        ),
        questions,
        set(),
    )
    output = writer.Output(
        items=[
            writer.Item(
                text="Пользоваться Google Таблицами вместо Excel нельзя.", refs=[1]
            ),
            writer.Item(
                text="Студенты спрашивали о формате экзамена 24 декабря.", refs=[1]
            ),
            writer.Item(
                text="Формат преподаватель обещал уточнить в Smart LMS.", refs=[1]
            ),
        ]
    )
    text, evidence = study_ai._render(study_ai._blocks(output, [record], "2026-12-23"))
    assert [r["version"] for r in evidence] == ["reply", "date", "website", "q"]
    assert text.endswith("[3]")
    sent = digests.telegram_text(
        {"engine": writer.MODEL, "text": text, "partial": False, "sources": evidence}
    )
    assert [x["url"] for x in sent.entities] == [r["link"] for r in evidence[:3]]
    assert questions[0]["id"] == "11"


def test_unverified_countdown_gets_one_grounded_rewrite_without_changing_scope(
    ready, monkeypatch
):
    repo, _, _ = ready
    calls = []

    def request(req):
        calls.append(req)
        if len(calls) == 1:
            return result("До экзамена осталось 758 минут.", [1])
        return result("На экзамен возьми калькулятор.", [1])

    monkeypatch.setattr(writer, "request", request)
    a = answers.ask(
        repo, "Что взять на экзамен?", ["news"], thread=conversations.Context([])
    )
    assert a.get("engine") and "калькулятор" in a["text"] and "758" not in a["text"]
    assert len(calls) == 2 and calls[0].facts == calls[1].facts
    assert "758" not in calls[1].model_dump_json()
    assert (
        writer.payload(calls[0])["messages"][0]
        != writer.payload(calls[1])["messages"][0]
    )
    calls.clear()

    def bad(req):
        calls.append(req)
        return result("До экзамена осталось 758 минут.", [1])

    monkeypatch.setattr(writer, "request", bad)
    a = answers.ask(
        repo, "Что взять на экзамен?", ["news"], thread=conversations.Context([])
    )
    assert not a.get("engine") and "758" not in a["text"] and len(calls) == 2


def test_recheck_before_rewriting_an_unsupported_number(ready, monkeypatch):
    repo, _, _ = ready
    calls = []

    def request(req):
        calls.append(req)
        repo.store.action("news", "pause")
        return result("До экзамена осталось 758 минут.", [1])

    monkeypatch.setattr(writer, "request", request)
    with pytest.raises(PermissionError):
        answers.ask(
            repo, "Что взять на экзамен?", ["news"], thread=conversations.Context([])
        )
    assert len(calls) == 1


def test_explicit_posting_window_filters_analyses_and_does_not_restore_old_reviews(
    ready, monkeypatch
):
    repo, _, calls = ready
    monkeypatch.setattr(
        study_lookup,
        "plan",
        lambda *_: writer.Output(
            items=[], recent=True, start_day="2018-03-14", end_day="2018-03-14"
        ),
    )
    a = answers.ask(
        repo,
        "Про что писали 14 марта 2018 года?",
        ["news"],
        thread=conversations.Context([]),
    )
    assert not calls and not a["sources"] and "калькулятор" not in a["text"]


def test_code_subscripts_are_not_sources_in_the_next_question(ready, monkeypatch):
    repo, _, _ = ready

    def request(req):
        return result(
            "Сверь с объявлением. Пример кода\n\n```python\nprint(lesson[17])\n```", [1]
        )

    monkeypatch.setattr(writer, "request", request)
    ctx = conversations.Context([])
    a = answers.ask(repo, "Как проверить экзамен?", ["news"], thread=ctx)
    assert a.get("engine") and "lesson[17]" in a["text"]
    assert ctx.cited == {1}


def test_slow_initial_result_does_not_start_a_rewrite_past_the_http_deadline(
    ready, monkeypatch
):
    from assistant import study_ai

    repo, _, _ = ready
    calls = []

    def request(req):
        calls.append(req)
        return result("До экзамена осталось 758 минут.", [1])

    times = iter([10.0, 29.0])
    monkeypatch.setattr(
        study_ai, "time", SimpleNamespace(monotonic=lambda: next(times))
    )
    monkeypatch.setattr(writer, "request", request)
    a = answers.ask(
        repo, "Что взять на экзамен?", ["news"], thread=conversations.Context([])
    )
    assert not a.get("engine") and len(calls) == 1 and "758" not in a["text"]
