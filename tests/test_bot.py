import json
import logging
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from assistant import bot
from assistant.config import Config


def update(n, text, sender=42, chat=42, kind="private"):
    return {
        "update_id": n,
        "message": {
            "from": {"id": sender},
            "chat": {"id": chat, "type": kind},
            "text": text,
        },
    }


@pytest.fixture
def repo(tmp_path):
    cfg = Config(
        tmp_path / "p.db",
        False,
        owner_id="42",
        bot_token="fake-token",
        webapp_url="https://invalid.example/app",
    )
    store = SimpleNamespace(
        path=cfg.db_path, evidence_valid=lambda rows, op: op == "deliver"
    )
    return SimpleNamespace(config=cfg, store=store)


def test_owner_commands_replay_follow_up(repo, monkeypatch):
    context = []

    def answer(repo, question, source_ids=None, *, delivery):
        assert delivery
        context.append(question)
        return {
            "text": " ".join(context),
            "sources": [
                {
                    "source_title": "Курс",
                    "id": "7",
                    "sent_at": "2026-01-03T00:00:00Z",
                    "link": None,
                }
            ],
            "partial": True,
            "mode": "ai",
        }

    monkeypatch.setattr(bot, "_ask", answer)
    monkeypatch.setattr(bot, "_reset", lambda repo: context.clear())
    sent = []
    updates = [
        update(1, "/start", sender=9),
        update(2, "/help", kind="group"),
        update(3, "?", chat=9),
        update(4, "/start"),
        update(5, "/help"),
        update(6, "Когда?"),
        update(7, "А кто?"),
        update(8, "/new"),
    ]
    for _ in range(2):
        for u in updates:
            bot.handle(repo, u, sent.append)
    assert len(sent) == 5 and not context
    assert (
        "Telegram" in sent[0]
        and "Когда? А кто?" in sent[3]
        and "Курс" in sent[3]
        and "7" in sent[3]
    )
    assert bot.offset(repo) == 9
    repo.store.evidence_valid = lambda *a: False
    bot.handle(repo, update(9, "secret"), sent.append)
    assert "secret" not in sent[-1]


def test_mock_httpx_private_only_no_logs(repo, caplog):
    seen = []

    def request(req):
        seen.append(json.loads(req.content))
        if req.url.path.endswith("getUpdates"):
            return httpx.Response(
                200, json={"ok": True, "result": [update(10, "/start")]}
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 12}})

    with (
        caplog.at_level(logging.INFO),
        httpx.Client(transport=httpx.MockTransport(request)) as client,
    ):
        api = bot.Telegram(repo.config, client)
        bot.poll(repo, api)
    assert seen[0]["offset"] == 0 and str(seen[1]["chat_id"]) == "42"
    assert (
        seen[1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
        == repo.config.webapp_url
    )
    assert "fake-token" not in caplog.text and "https://" not in caplog.text
    assert seen[1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "Открыть Сову"
    assert "Сова" in seen[1]["text"] and "QR" in seen[1]["text"]
    assert "по умолчанию" in seen[1]["text"].lower()


def test_new_resets_only_telegram_context(repo, monkeypatch):
    from assistant import answers

    resets = []
    monkeypatch.setattr(answers, "reset_bot", resets.append)
    monkeypatch.setattr(answers, "reset", lambda _: pytest.fail("global reset"))
    sent = []
    bot.handle(repo, update(1, "/new"), sent.append)
    assert resets == [repo] and len(sent) == 1


def test_private_typing_repeats_until_answer_and_ignores_replay(repo, monkeypatch):
    monkeypatch.setattr(bot, "TYPING_INTERVAL", 0.01, raising=False)
    repeated = Event()
    actions, messages = [], []
    question = update(5, "Когда?")
    question["message"]["message_id"] = 123
    updates = [
        update(1, "?", sender=7),
        update(2, "?", kind="group"),
        update(3, "/help"),
        update(4, " "),
        question,
        question,
    ]

    def request(req):
        body = json.loads(req.content)
        if req.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": updates})
        if req.url.path.endswith("sendChatAction"):
            actions.append(body)
            if len(actions) == 1:
                raise httpx.ReadTimeout("typing failed")
            repeated.set()
            return httpx.Response(200, json={"ok": True, "result": True})
        messages.append(body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    def answer(*args, **kwargs):
        assert repeated.wait(1)
        return {"text": "Завтра", "mode": "ai", "partial": False, "sources": []}

    monkeypatch.setattr(bot, "_ask", answer)
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        bot.poll(repo, bot.Telegram(repo.config, client))
        count = len(actions)
        Event().wait(0.05)
        assert count >= 2 and len(actions) == count
    assert all(a == {"chat_id": "42", "action": "typing"} for a in actions)
    help_message, reply = messages
    assert "reply_parameters" not in help_message
    assert reply["reply_parameters"] == {
        "message_id": 123,
        "allow_sending_without_reply": True,
    }
    assert reply["text"] == "Завтра"
    assert (
        reply["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
        == repo.config.webapp_url
    )


def test_stalled_typing_does_not_block_answer_or_start_more_workers(repo, monkeypatch):
    started, release, finished = Event(), Event(), Event()
    actions, messages = [], []

    def request(req):
        if req.url.path.endswith("getUpdates"):
            return httpx.Response(
                200, json={"ok": True, "result": [update(1, "?"), update(2, "?")]}
            )
        if req.url.path.endswith("sendChatAction"):
            actions.append(req.extensions["timeout"]["read"])
            started.set()
            release.wait(3)
            finished.set()
            return httpx.Response(200, json={"ok": True, "result": True})
        messages.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    def answer(*args, **kwargs):
        assert started.wait(1)
        raise PermissionError

    monkeypatch.setattr(bot, "_ask", answer)
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        try:
            bot.poll(repo, bot.Telegram(repo.config, client))
            assert not finished.is_set()
            assert len(actions) == 1 and actions[0] <= 2
            assert len(messages) == 2
        finally:
            release.set()
            assert finished.wait(1)


def test_no_typing_for_denied_commands_or_replays(repo):
    def unexpected():
        pytest.fail("unexpected chat action")

    sent = []
    for u in [
        update(1, "?", sender=8),
        update(2, "?", kind="group"),
        update(3, "/start"),
        update(3, "?"),
        update(4, " "),
        update(5, "x" * 4001),
    ]:
        bot.handle(repo, u, sent.append, typing=unexpected)
    assert len(sent) == 2


@pytest.mark.parametrize(
    "code,payload,expected",
    [
        (200, {"ok": True, "result": False}, RuntimeError),
        (403, {"ok": False, "description": "private content"}, bot.digests.Rejected),
        (503, {"ok": False, "description": "private content"}, RuntimeError),
    ],
)
def test_delivery_requires_confirmation(repo, code, payload, expected):
    def request(req):
        return httpx.Response(code, json=payload)

    with (
        httpx.Client(transport=httpx.MockTransport(request)) as client,
        pytest.raises(expected) as exc,
    ):
        bot.Telegram(repo.config, client).send("private content")
    assert "private content" not in str(exc.value)


def test_failed_send_no_replay(repo):
    def fail(_):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        bot.handle(repo, update(20, "/start"), fail)
    bot.handle(repo, update(20, "/start"), lambda text: pytest.fail("replay"))


def test_poll_continues_during_digest(repo, monkeypatch):
    from threading import Event

    started, finish = Event(), Event()
    calls = []

    def tick(repo, send):
        started.set()
        assert finish.wait(3)

    def poll(repo, api):
        calls.append(1)
        if len(calls) > 1:
            assert started.wait(2)
            finish.set()
            raise StopIteration

    monkeypatch.setattr(bot.digests, "tick", tick)
    monkeypatch.setattr(bot, "poll", poll)
    with pytest.raises(StopIteration):
        bot.serve(repo, SimpleNamespace(send_release=lambda _: None))
    assert len(calls) == 2


@pytest.mark.parametrize(
    "path,valid",
    [("123/42/92", True), ("123/92", True), ("123/43/92", False), ("123/42/93", False)],
)
def test_bot_citation_matches_question_evidence(repo, monkeypatch, path, valid):
    link = f"https://t.me/c/{path}"
    row = {
        "id": "92",
        "topic_id": "42",
        "link": link,
        "text": "Отрывок",
        "source_title": "Группа",
        "sent_at": "2026-01-03T00:00:00Z",
    }
    answer = {"mode": "ai", "text": "Ответ [1]", "sources": [row], "partial": False}
    monkeypatch.setattr(bot, "_ask", lambda *args, **kwargs: answer)
    sent = []
    bot.handle(repo, update(1, "?"), sent.append)
    (body,) = sent
    assert (link in body) == valid
    assert ("№92 · Отрывок" in body) != valid


def test_long_direct_answer_complete_links_and_no_link_snippet(repo, monkeypatch):
    rows = [
        {
            "id": str(i),
            "text": f"excerpt-{i}",
            "link": f"https://t.me/abc/{i}",
            "source_title": "Группа",
            "sent_at": "2026-01-03T00:00:00Z",
        }
        for i in range(1, 13)
    ]
    rows[9]["link"] = None
    answer = {
        "mode": "ai",
        "text": "А" * 8100 + " конец [12] [10] [11] [9] [8] [7] [6] [5] [4] [3] [2]",
        "sources": rows,
        "partial": False,
    }
    monkeypatch.setattr(bot, "_ask", lambda *a, **kw: answer)
    sent = []
    bot.handle(repo, update(1, "?"), sent.append)
    body = "".join(sent)
    assert "конец" in body and "Mini App" not in body
    assert "[10] Группа" in body and "excerpt-10" in body
    assert len(sent) >= 3 and "[1] Группа" not in body
    for i in (12, 11, 9, 8, 7, 6, 5, 4, 3, 2):
        assert any(rows[i - 1]["link"] in chunk for chunk in sent)
    assert all(len(s.encode("utf-16-le")) <= 8192 for s in sent)
    answer["text"] = "Пример [12]"
    sent.clear()
    bot.handle(repo, update(2, "?"), sent.append)
    assert "[12] Группа" in sent[0] and "[1] Группа" not in sent[0]


def test_status_is_private(repo, monkeypatch):
    monkeypatch.setattr(bot.digests, "status", lambda repo: "Проверка")
    sent = []
    bot.handle(repo, update(1, "/status", sender=5), sent.append)
    bot.handle(repo, update(2, "/status"), sent.append)
    assert sent == ["Проверка"]


def test_private_setup_replies_without_links_codes_or_generation(repo, monkeypatch):
    monkeypatch.setenv("ASSISTANT_MODE", "personal")
    monkeypatch.setenv("ASSISTANT_OWNER_ID", "42")
    monkeypatch.setenv("ASSISTANT_BOT_TOKEN", "synthetic")
    monkeypatch.setenv("ASSISTANT_WEBAPP_URL", "https://sova.example.org")
    monkeypatch.setenv("ASSISTANT_BOT_MODE", "setup")
    repo.config = Config.from_env()
    seen = []
    calls = [
        update(1, "/start not-the-owner", sender=123),
        update(2, "/status", kind="group"),
        update(3, "/start secret-binding-code"),
        update(4, "/status"),
        update(5, "a private question"),
    ]

    def request(req):
        if req.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": calls})
        assert req.url.path.endswith("sendMessage")
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 11}})

    monkeypatch.setattr(bot, "_ask", lambda *a, **k: pytest.fail("unexpected model"))
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        for _ in range(2):
            bot.poll(repo, bot.Telegram(repo.config, client))
    assert len(seen) == 3
    assert "Сова" in seen[0]["text"] and "/status" in seen[0]["text"]
    assert "Mini App" in seen[1]["text"]
    for entry in seen:
        assert entry["chat_id"] == "42"
        assert "reply_markup" not in entry
        assert "secret-binding-code" not in entry["text"]
        assert "private question" not in entry["text"]


def test_setup_does_not_run_digest_scheduler(repo, monkeypatch):
    monkeypatch.setenv("ASSISTANT_MODE", "personal")
    monkeypatch.setenv("ASSISTANT_BOT_MODE", "setup")
    monkeypatch.setenv("ASSISTANT_OWNER_ID", "42")
    repo.config = Config.from_env()
    calls = []
    events = iter([None, KeyboardInterrupt()])

    def tick(*args):
        calls.append(True)

    def poll(*args):
        if error := next(events):
            raise error

    monkeypatch.setattr(bot, "poll", poll)
    monkeypatch.setattr(bot.digests, "tick", tick)
    with pytest.raises(KeyboardInterrupt):
        bot.serve(repo, SimpleNamespace(send_release=lambda _: None))
    assert not calls
    monkeypatch.setenv("ASSISTANT_BOT_MODE", "setpu")
    with pytest.raises(ValueError):
        Config.from_env()


def test_setup_confirmation_only_after_acknowledged_start(repo):
    from dataclasses import replace

    repo.config = replace(repo.config, bot_mode="setup")

    def rejected(_):
        raise bot.digests.Rejected()

    def confirmed():
        with bot.database(repo.store.path) as db:
            exists = (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_setup_ack'"
                ).fetchone()
                is not None
            )
            return exists and db.execute("SELECT id FROM bot_setup_ack").fetchall() == [
                (1,)
            ]

    with pytest.raises(bot.digests.Rejected):
        bot.handle(repo, update(1, "/start"), rejected)
    bot.handle(repo, update(2, "/status"), lambda _: None)
    bot.handle(repo, update(3, "/start", sender=123), lambda _: None)
    assert not confirmed()
    bot.handle(repo, update(4, "/start"), lambda _: None)
    assert confirmed()
