from datetime import UTC, datetime, timedelta

import pytest

from assistant import digests
from assistant._db import database
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store

NOW = datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0)
DAY = timedelta(days=1)
SCHEDULE = {
    "title": "Итоги",
    "source_ids": ["a"],
    "days": list(range(1, 8)),
    "time": "11:00",
    "timezone": "Europe/Moscow",
    "prompt": "Что изменилось?",
    "delivery": "notice",
    "enabled": True,
}


def add(repo, sid, name, when, reviewed=True, *, link=None, topic="1"):
    repo.store.ingest(
        sid,
        [
            {
                "id": name,
                "author": "А",
                "author_id": "u",
                "text": name,
                "sent_at": when.isoformat(),
                "topic_id": topic,
                "link": link,
            }
        ],
    )
    if reviewed:
        m = repo.store.message(sid, name)
        repo.store.mark_reviewed(sid, name, m["version"], [{"fact": name}])
    repo.store.progress(sid, complete=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    cfg = Config(
        tmp_path / "personal.db",
        False,
        owner_id="42",
        model_name="stub",
        model_url="https://invalid.example",
    )
    store = Store(cfg.db_path)
    r = SettingsRepo(store, cfg)
    r.update_settings(r.settings() | {"model_enabled": True, "daily_budget_usd": 1})
    store.set_connected(True)
    for sid in ("a", "b"):
        store.register(
            {
                "id": sid,
                "title": sid,
                "kind": "group",
                "topics": [{"id": "1", "title": "1"}, {"id": "2", "title": "2"}],
                "allowed": True,
                "reason": None,
            },
            rights={
                "index": True,
                "collect": True,
                "model": True,
                "mcp": True,
                "deliver": True,
                "expires_at": "2099-01-01T00:00:00Z",
                "basis": "test",
                "authors": ["u"],
            },
        )
        store.select({"dialog_id": sid, "since": "2020-01-01", "topic_ids": []})
        add(r, sid, "private-" + sid, NOW - timedelta(hours=3))

    def ask(repo, question, source_ids, *, messages):
        assert len(messages) <= 12 and SCHEDULE["prompt"] in question
        return {
            "text": "summary " + " ".join(m["text"] for m in messages),
            "sources": messages,
            "partial": False,
            "mode": "ai",
        }

    monkeypatch.setattr(digests, "_ask", ask)
    return r


@pytest.mark.parametrize(
    "stage", ["before_scope", "same_scope", "removed", "after_read", "before_ask"]
)
def test_preview_rejects_replaced_selection_before_generation(repo, monkeypatch, stage):
    from dataclasses import replace

    from test_acceptance import client, launch, post

    cfg = replace(
        repo.config, bot_token="synthetic", webapp_url="https://sova.example.org"
    )
    selection = {"dialog_id": "a", "since": "2020-01-01", "topic_ids": ["1"]}
    original = repo.store.select(selection)
    add(repo, "a", "Topic one", NOW - DAY)
    data = SCHEDULE | {"selection_versions": {"a": original["selection_version"]}}
    calls = []

    def replace_source():
        repo.store.action("a", "delete")
        if stage == "removed":
            return
        if stage == "same_scope":
            repo.store.select(selection)
            add(repo, "a", "New topic one", NOW - DAY)
            return
        repo.store.select(selection | {"topic_ids": []})
        add(repo, "a", "Topic two", NOW - DAY, topic="2")

    def generate(repo, question, source_ids, *, messages):
        calls.append([m["text"] for m in messages])
        return {"text": "Result", "sources": messages, "partial": False, "mode": "ai"}

    monkeypatch.setattr(digests, "_ask", generate)
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))
        target, name = {
            "after_read": (Store, "page"),
            "before_ask": (digests, "_check"),
        }.get(stage, (digests, "_scope"))
        original_method = getattr(target, name)

        def race(*args, **kwargs):
            monkeypatch.setattr(target, name, original_method)
            if name == "_scope":
                replace_source()
            result = original_method(*args, **kwargs)
            if name != "_scope":
                replace_source()
            return result

        monkeypatch.setattr(target, name, race)
        response = c.post("/api/preview", json=data)
    assert response.status_code == 409
    assert calls == []
    if stage not in ("removed", "same_scope"):
        assert repo.store.message("a", "Topic two")["topic_id"] == "2"
    assert not repo.digests()


@pytest.mark.parametrize("versioned", [True, False])
def test_preview_preserves_options_and_personal_numbering(repo, monkeypatch, versioned):
    data = SCHEDULE | {
        "delivery": "text",
        "timezone": "Asia/Tokyo",
        "enabled": False,
        "prompt": "Only milestones",
        "source_ids": ["b", "a"],
    }
    if versioned:
        data["selection_versions"] = {
            s["id"]: s["selection_version"] for s in repo.store.sources()
        }

    def generate(repo, question, source_ids, *, messages):
        assert question.endswith("Only milestones")
        assert source_ids == ["b", "a"]
        return {
            "text": "Second [2]",
            "sources": messages,
            "partial": False,
            "mode": "ai",
        }

    monkeypatch.setattr(digests, "_ask", generate)
    answer = digests.preview(repo, data)
    assert answer["text"].endswith("Asia/Tokyo\n\nSecond [2]")
    assert len(answer["sources"]) == 2
    assert not repo.digests()


@pytest.mark.parametrize("withdraw", ["edit", "delete", "revoke"])
def test_state_tracks_release_creation_confirmation_and_withdrawal(
    repo, monkeypatch, withdraw
):
    from dataclasses import replace

    from test_acceptance import client, get, launch, post

    cfg = replace(
        repo.config, bot_token="synthetic", webapp_url="https://sova.example.org"
    )
    schedule = repo.save_digest(SCHEDULE)

    def unexpected(*args, **kwargs):
        pytest.fail("state poll expanded digest history")

    monkeypatch.setattr(digests, "history", unexpected)
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))

        def revision():
            return get(c, "state")["releases_version"]

        empty = revision()
        assert isinstance(empty, str) and empty
        with database(repo.store.path) as db:
            assert not db.execute(
                "SELECT name FROM sqlite_schema WHERE name LIKE 'digest_%'"
            ).fetchall()
        during = []
        digests.tick(repo, lambda _: during.append(revision()), now=NOW)
        (pending,) = during
        sent = revision()
        assert len({empty, pending, sent}) == 3
        with database(repo.store.path) as db:
            (key,) = db.execute("SELECT id FROM digest_release").fetchone()
        assert (
            key not in sent and "private-a" not in sent and schedule["id"] not in sent
        )
        add(repo, "b", "unrelated", NOW)
        with monkeypatch.context() as checks:
            checks.setattr(digests, "_init", unexpected)
            checks.setattr(digests, "_versions", unexpected)
            checks.setattr(Store, "evidence_valid", unexpected)
            assert revision() == sent
        if withdraw == "edit":
            add(repo, "a", "private-a", NOW)
        elif withdraw == "delete":
            repo.delete_digest(schedule["id"])
        else:
            repo.store.block("a", "Revoked")
        withdrawn = revision()
        assert withdrawn not in {empty, pending, sent}
        assert revision() == withdrawn


@pytest.mark.parametrize("outcome", ["deleted", "rejected"])
def test_release_revision_remembers_short_lived_history_between_polls(repo, outcome):
    from dataclasses import replace

    from test_acceptance import client, get, launch, post

    cfg = replace(
        repo.config, bot_token="synthetic", webapp_url="https://sova.example.org"
    )
    repo.save_digest(SCHEDULE)
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))
        assert get(c, "history") == []
        before = get(c, "state")["releases_version"]
        observed = []

        def send(_):
            if outcome == "rejected":
                observed.extend(get(c, "history"))
                raise digests.Rejected()

        digests.tick(repo, send, now=NOW)
        if outcome == "deleted":
            observed.extend(get(c, "history"))
            repo.store.ingest("a", [{"id": "private-a", "deleted": True}])
        (receipt,) = observed
        assert receipt["status"] == ("uncertain" if outcome == "rejected" else "sent")
        assert get(c, "history") == []
        after = get(c, "state")["releases_version"]
        assert after != before
        assert get(c, "state")["releases_version"] == after
    restarted = SettingsRepo(Store(repo.store.path), repo.config)
    assert digests.history(restarted) == []
    assert digests.releases_version(restarted) == after


def test_release_revision_commits_with_receipts_and_survives_status_roundtrip(repo):
    repo.save_digest(SCHEDULE)
    digests.tick(repo, lambda _: None, now=NOW)
    before = digests.releases_version(repo)
    with (
        pytest.raises(RuntimeError, match="rollback"),
        database(repo.store.path, write=True) as db,
    ):
        db.execute("DELETE FROM digest_release")
        assert digests.releases_version(repo) == before
        raise RuntimeError("rollback")
    assert digests.releases_version(repo) == before
    with database(repo.store.path, write=True) as db:
        db.execute("UPDATE digest_release SET status='uncertain'")
        db.execute("UPDATE digest_release SET status='sent'")
    assert digests.releases_version(repo) != before
    assert digests.history(repo)[0]["status"] == "sent"


def test_release_revision_reads_only_bounded_receipt_metadata(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace

    path = tmp_path / "legacy.db"
    repo = SimpleNamespace(store=SimpleNamespace(path=path, demo=False))
    empty = digests.releases_version(repo)
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE old_installation (id TEXT)")
        assert digests.releases_version(repo) == empty
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [
            ("old_installation",)
        ]
        db.execute("CREATE TABLE digest_release (id TEXT, created TEXT, status TEXT)")
        db.executemany(
            "INSERT INTO digest_release VALUES (?,?,?)",
            [("first", "2026-01-01", "sent"), ("second", "2026-01-02", "sent")],
        )
        db.commit()
        monkeypatch.setattr(digests, "HISTORY_LIMIT", 1)
        latest = digests.releases_version(repo)
        assert latest != empty
        db.execute("DELETE FROM digest_release WHERE id='first'")
        db.commit()
        assert digests.releases_version(repo) == latest


def test_release_revision_upgrades_old_receipts_only_on_scheduler_init(repo):
    with database(repo.store.path, write=True) as db:
        db.execute("""CREATE TABLE digest_release (
            id TEXT PRIMARY KEY, schedule TEXT, scope TEXT, created TEXT, status TEXT,
            body TEXT, partial INTEGER, refs TEXT)""")
        db.execute("""INSERT INTO digest_release VALUES
            ('old', 's', 'scope', '2026-01-01', 'sent', 'private', 0, '[]')""")
    legacy = digests.releases_version(repo)
    with database(repo.store.path) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='digest_revision'"
        ).fetchone()
    digests._init(repo)
    assert digests.releases_version(repo) == legacy
    with database(repo.store.path, write=True) as db:
        db.execute("UPDATE digest_release SET status='uncertain'")
        db.execute("UPDATE digest_release SET status='sent'")
    assert digests.releases_version(repo) != legacy


def test_release_revision_and_history_use_retention_order_for_ties(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    repo.save_digest(SCHEDULE | {"source_ids": ["b"]})
    digests.tick(repo, lambda _: None, now=NOW)
    with database(repo.store.path) as db:
        first, second = db.execute(
            "SELECT id, created FROM digest_release ORDER BY rowid"
        ).fetchall()
    assert first[1] == second[1]
    monkeypatch.setattr(digests, "HISTORY_LIMIT", 1)
    (latest,) = digests.history(repo)
    assert latest["id"] == second[0]
    version = digests.releases_version(repo)
    with database(repo.store.path, write=True) as db:
        db.execute("DELETE FROM digest_release WHERE id=?", (first[0],))
    # Every committed receipt deletion advances the marker, even outside the limit.
    assert digests.releases_version(repo) != version
    assert digests.history(repo) == [latest]


def test_demo_release_revision_is_constant(tmp_path):
    from fastapi.testclient import TestClient

    from assistant.api import create_app

    cfg = Config(tmp_path / "demo.db", True, demo_port=19123)
    origin = "http://127.0.0.1:19123"
    with TestClient(
        create_app(cfg),
        base_url=origin,
        headers={"origin": origin},
        client=("127.0.0.1", 1),
    ) as c:
        assert c.post("/api/session", json={"init_data": ""}).is_success
        initial = c.get("/api/state").json()["releases_version"]
        assert isinstance(initial, str) and initial
        store = Store(cfg.db_path, demo=True)
        store.select({"dialog_id": "practice", "since": "2020-01-01", "topic_ids": []})
        SettingsRepo(store, cfg).save_digest(SCHEDULE | {"source_ids": ["practice"]})
        for _ in range(3):
            assert c.get("/api/state").json()["releases_version"] == initial


def test_two_schedules_first_period_late_and_restart(repo):
    sent = []
    add(repo, "a", "ancient", NOW - 2 * DAY)
    repo.save_digest(SCHEDULE)
    repo.save_digest(SCHEDULE | {"source_ids": ["b"], "delivery": "text"})
    digests.tick(repo, sent.append, now=NOW - timedelta(minutes=1))
    assert not sent
    digests.tick(repo, sent.append, now=NOW)
    digests.tick(SettingsRepo(repo.store, repo.config), sent.append, now=NOW)
    assert len(sent) == 2
    assert sum("private-b" in s for s in sent) == 1
    assert all(
        "private-a" not in s and "Итоги" not in s for s in sent if "private-b" not in s
    )
    assert {
        tuple(m["id"] for m in h["answer"]["sources"]) for h in digests.history(repo)
    } == {("private-a",), ("private-b",)}
    add(repo, "a", "late", NOW - timedelta(hours=8), False)
    digests.tick(repo, sent.append, now=NOW + DAY)
    assert len(sent) == 2
    m = repo.store.message("a", "late")
    repo.store.mark_reviewed("a", "late", m["version"], [{"fact": "late"}])
    digests.tick(repo, sent.append, now=NOW + DAY + timedelta(minutes=1))
    assert len(sent) == 3
    assert [m["id"] for m in digests.history(repo)[0]["answer"]["sources"]] == ["late"]


def test_budget_missed_and_uncertain(repo):
    repo.save_digest(SCHEDULE)
    original = repo.settings()
    repo.update_settings(original | {"daily_budget_usd": 0})
    calls = []
    digests.tick(repo, calls.append, now=NOW)
    assert not calls
    add(repo, "a", "later", NOW + DAY)
    repo.update_settings(original)

    def timeout(text):
        calls.append(text)
        raise TimeoutError

    for _ in range(2):
        digests.tick(repo, timeout, now=NOW + 3 * DAY)
    assert len(calls) == 1
    (release,) = digests.history(repo)
    assert release["status"] == "uncertain"
    assert len(release["answer"]["sources"]) == 2
    assert (NOW - DAY).date().isoformat() in release["answer"]["text"]


def test_revocation_during_model_call(repo, monkeypatch):
    repo.save_digest(SCHEDULE | {"source_ids": ["a", "b"]})
    generate = digests._ask

    def revoke(*args, **kwargs):
        result = generate(*args, **kwargs)
        repo.store.block("b", "Отзыв")
        return result

    monkeypatch.setattr(digests, "_ask", revoke)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert not sent and not digests.history(repo)


@pytest.mark.parametrize("change", ["pause", "delete", "narrow", "retain", "edit"])
def test_mixed_history(repo, change):
    repo.save_digest(SCHEDULE | {"source_ids": ["a", "b"]})
    digests.tick(repo, lambda text: None, now=NOW)
    assert len(digests.history(repo)) == 1
    if change == "narrow":
        repo.store.select({"dialog_id": "b", "since": "2020-01-01", "topic_ids": ["1"]})
    elif change == "retain":
        repo.store.prune(1)
        # Simulate the retention sweep as time advances.
        from unittest.mock import patch

        with patch("assistant.store._now", return_value=NOW + 2 * DAY):
            repo.store.sources()
        with database(repo.store.path) as db:
            assert "summary" not in str(list(db.iterdump()))
    elif change == "edit":
        add(repo, "b", "private-b", NOW)
    else:
        repo.store.action("b", change)
    assert not digests.history(repo)


def test_demo_history_keeps_each_saved_scope_separate(tmp_path):
    from assistant import demo

    cfg = Config(tmp_path / "demo.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    for sid in ("practice", "course", "office"):
        store.select({"dialog_id": sid, "since": "2020-01-01", "topic_ids": []})
    for _ in range(5):
        demo.advance(store)
    schedules = {
        repo.save_digest(SCHEDULE | {"source_ids": [sid], "title": sid})["id"]: sid
        for sid in ("practice", "course")
    }
    releases = digests.history(repo)
    assert len(releases) == 2
    assert {r["digest_id"] for r in releases} == schedules.keys()
    for release in releases:
        sid = schedules[release["digest_id"]]
        assert release["title"] == sid
        assert {m["source_id"] for m in release["answer"]["sources"]} == {sid}


@pytest.mark.parametrize("delivery", ["notice", "text"])
def test_release_button_and_private_links(repo, delivery):
    import json
    from dataclasses import replace

    import httpx

    from assistant.bot import Telegram

    cfg = replace(
        repo.config,
        bot_token="fake-token",
        webapp_url="https://invalid.example/path/app/",
    )
    payloads = []

    def request(req):
        payloads.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 12}})

    add(repo, "a", "42", NOW - timedelta(hours=1), link="https://t.me/c/123/42")
    repo.save_digest(SCHEDULE | {"delivery": delivery})
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        digests.tick(repo, Telegram(cfg, client).send_release, now=NOW)
    (payload,) = payloads
    assert payload["reply_markup"]["inline_keyboard"] == [
        [
            {
                "text": "Открыть выпуски",
                "web_app": {"url": "https://invalid.example/path/app/?view=history"},
            }
        ]
    ]
    assert ("https://t.me/c/123/42" in payload["text"]) == (delivery == "text")
    assert "reply_parameters" not in payload
    assert digests.history(repo)[0]["status"] == "sent"


def test_only_message_links_are_used_as_references():
    rows = [
        {
            "source_title": "A",
            "sent_at": "2026-01-01",
            "id": "42",
            "topic_id": "8",
            "link": link,
        }
        for link in (
            "https://t.me/c/123/42",
            "https://t.me/c/123/8/42",
            "https://t.me/c/0/42",
            "https://t.me.evil.example/c/123/42",
            "https://t.me/+invite",
        )
    ]
    answer = {"sources": rows, "text": "Итоги", "partial": False}
    for body in (
        digests.telegram_text(answer),
        "".join(digests.direct_messages(answer)),
    ):
        assert "https://t.me/c/123/42" in body
        assert "https://t.me/c/123/8/42" in body
        assert "evil" not in body and "+invite" not in body and body.count("№42") == 3


@pytest.mark.parametrize(
    "fields",
    [
        {"link": "https://t.me/c/123/43/92"},
        {"link": "https://t.me/c/123/42/93"},
        {"link": "https://t.me/c/123/42/92", "topic_id": None},
        {"link": "https://t.me/c/123/42/92", "id": None},
        {"link": "https://t.me/c/123/92", "topic_id": "42", "id": "93"},
        {"link": "https://t.me/example/42/92"},
        {"link": ["https://t.me/c/123/92"]},
        {},
    ],
)
def test_release_falls_back_to_excerpt_for_unverified_reference(fields):
    row = {
        "source_title": "A",
        "sent_at": "2026-01-01",
        "id": "92",
        "topic_id": "42",
        "text": "Отрывок",
    } | fields
    answer = {"sources": [row], "text": "Ответ [1]", "partial": False}
    for body in (
        digests.telegram_text(answer),
        "".join(digests.direct_messages(answer)),
    ):
        assert "https://" not in body and "Отрывок" in body


def test_partial_citation_keeps_excerpt_without_topic_or_metadata():
    row = {"id": "92", "text": "Отрывок", "link": "https://t.me/c/123/42/92"}
    answer = {"sources": [row], "text": "Ответ [1]", "partial": False}
    assert digests.telegram_text(answer).endswith("[1] №92 · Отрывок")


def test_demo_numbers_only_facts_during_initial_load(tmp_path):
    from assistant import demo

    cfg = Config(tmp_path / "demo.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    store.select({"dialog_id": "practice", "since": "2020-01-01", "topic_ids": []})
    data = SCHEDULE | {"source_ids": ["practice"]}
    repo.save_digest(data)
    empty = digests.preview(repo, data)
    assert not empty["sources"] and "[" not in empty["text"]
    assert not digests.history(repo)
    demo.advance(store)
    for answer in (digests.preview(repo, data), digests.history(repo)[0]["answer"]):
        assert answer["partial"] and answer["sources"]
        period, warning, *facts = answer["text"].split("\n\n")
        assert warning.startswith("Данные неполные.") and "[" not in period + warning
        assert len(facts) == len(answer["sources"])
        for i, fact in enumerate(facts, 1):
            assert fact.endswith(f" [{i}]")


def test_demo_preview_and_example(tmp_path):
    from assistant import demo

    cfg = Config(tmp_path / "demo.db", True)
    store = Store(cfg.db_path, demo=True)
    repo = SettingsRepo(store, cfg)
    demo.seed(store)
    store.select({"dialog_id": "practice", "since": "2020-01-01", "topic_ids": []})
    for _ in range(4):
        demo.advance(store)
    data = SCHEDULE | {"source_ids": ["practice"]}
    repo.save_digest(data)
    answer = digests.preview(repo, data)
    assert {m["id"] for m in answer["sources"]} == {"4", "5", "6"}
    assert "П-21" in answer["text"] and "23 декабря" in answer["text"]
    assert "П-22" in answer["text"] and "без изменений" in answer["text"]
    assert "подпис" in answer["text"] and "25 декабря" not in answer["text"]
    assert "Москва" in answer["text"] and "UTC" not in answer["text"]
    (release,) = digests.history(repo)
    assert release["status"] == "demo" and release["title"] == data["title"]
    assert release["answer"]["text"] == answer["text"]
    for result in (answer, release["answer"]):
        period, *paragraphs = result["text"].split("\n\n")
        assert "[" not in period
        assert len(paragraphs) == len(result["sources"]) == 3
        for i, (paragraph, source) in enumerate(
            zip(paragraphs, result["sources"], strict=True), 1
        ):
            assert paragraph.endswith(f" [{i}]")
            fact = {"4": "подпис", "5": "П-21", "6": "П-22"}[source["id"]]
            assert fact in paragraph and fact in source["text"]
    store.select(
        {"dialog_id": "practice", "since": "2020-01-01", "topic_ids": ["documents"]}
    )
    for _ in range(4):
        demo.advance(store)
    narrow = digests.preview(repo, data)
    assert "П-21" not in narrow["text"] and "подпис" in narrow["text"]
    assert all(m["topic_id"] == "documents" for m in narrow["sources"])
    store.select({"dialog_id": "course", "since": "2020-01-01", "topic_ids": ["exam"]})
    for _ in range(4):
        demo.advance(store)
    exam = digests.preview(repo, data | {"source_ids": ["course"]})
    assert "зачёт" in exam["text"] and "подпис" not in exam["text"]
    digests.tick(repo, lambda text: pytest.fail("demo send"), now=NOW)


def test_model_disabled_partial_then_rejection_and_pause(repo, monkeypatch):
    calls = []

    def ask(repo, question, source_ids, *, messages):
        calls.append(question)
        return {"text": "Обзор [1]", "sources": messages, "mode": "ai", "partial": True}

    monkeypatch.setattr(digests, "_ask", ask)
    d = repo.save_digest(SCHEDULE | {"prompt": "я" * 4000})
    repo.store.progress("a", complete=False)
    initial = repo.settings()
    repo.update_settings(initial | {"model_enabled": False})
    sends = []
    digests.tick(repo, sends.append, now=NOW)
    assert not calls and not sends
    repo.update_settings(initial)

    def reject(text):
        raise digests.Rejected()

    digests.tick(repo, reject, now=NOW)
    assert len(calls) == 1 and not digests.history(repo)
    repo.save_digest(SCHEDULE | {"prompt": d["prompt"], "enabled": False}, d["id"])
    digests.tick(repo, sends.append, now=NOW + timedelta(minutes=6))
    assert not sends
    repo.save_digest(SCHEDULE | {"prompt": d["prompt"]}, d["id"])
    digests.tick(repo, sends.append, now=NOW + timedelta(minutes=7))
    assert len(sends) == 1 and digests.history(repo)[0]["answer"]["partial"]
    repo.delete_digest(d["id"])
    assert not digests.history(repo)


def test_mixed_schedule_change_cannot_restore_old_release(repo):
    d = repo.save_digest(SCHEDULE | {"source_ids": ["a", "b"]})
    digests.tick(repo, lambda text: None, now=NOW)
    repo.save_digest(SCHEDULE, d["id"])
    assert not digests.history(repo)
    repo.save_digest(SCHEDULE | {"source_ids": ["a", "b"]}, d["id"])
    assert not digests.history(repo)


def test_dst_nonexistent_slot_skipped():
    d = SCHEDULE | {"timezone": "Europe/Berlin", "days": [7], "time": "02:30"}
    at = datetime(2026, 3, 29, 5, tzinfo=UTC)
    assert digests._previous(d, at) == datetime(2026, 3, 22, 1, 30, tzinfo=UTC)


def test_late_before_initial_window(repo):
    repo.save_digest(SCHEDULE)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    add(repo, "a", "delayed", NOW - 3 * DAY)
    digests.tick(repo, sent.append, now=NOW + DAY)
    assert len(sent) == 2
    assert "delayed" in digests.history(repo)[0]["answer"]["text"]


def test_budget_disabled_during_generation(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    ask = digests._ask

    def pause(*args, **kwargs):
        answer = ask(*args, **kwargs)
        repo.update_settings(repo.settings() | {"daily_budget_usd": 0})
        return answer

    monkeypatch.setattr(digests, "_ask", pause)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert not sent and not digests.history(repo)
    assert "неизвестен" not in digests.status(repo)
    monkeypatch.setattr(digests, "_ask", lambda *a, **kw: pytest.fail("charged twice"))
    repo.update_settings(repo.settings() | {"daily_budget_usd": 2})
    for i in [1, 350]:
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sent.append,
            now=NOW + timedelta(minutes=i),
        )
    assert len(sent) == 1 and len(digests.history(repo)) == 1


def test_small_history_keeps_dedup(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    monkeypatch.setattr(digests, "HISTORY_LIMIT", 1)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    add(repo, "a", "fresh", NOW + DAY)
    digests.tick(repo, sent.append, now=NOW + DAY)
    digests.tick(repo, sent.append, now=NOW + 2 * DAY)
    assert len(sent) == 2
    (release,) = digests.history(repo)
    assert (
        "fresh" in release["answer"]["text"]
        and "private-a" not in release["answer"]["text"]
    )


def test_batch_citations_preserve_order(repo, monkeypatch):
    for i in range(12):
        add(repo, "a", f"msg-{i}", NOW - timedelta(minutes=12 - i))

    def choose(repo, question, source_ids, *, messages):
        return {
            "text": "Изменение [1]",
            "mode": "ai",
            "sources": messages[::-1],
            "partial": False,
        }

    monkeypatch.setattr(digests, "_ask", choose)
    repo.save_digest(SCHEDULE)
    digests.tick(repo, lambda text: None, now=NOW)
    answer = digests.history(repo)[0]["answer"]
    assert answer["sources"][0]["id"] == "msg-11"
    assert len(answer["sources"]) == 12 and count(repo, "digest_seen") == 13
    assert answer["text"].count("Изменение [1]") == 1


def test_real_answer_adapter_scoped_stateless(repo, monkeypatch):
    from assistant import answers, provider

    monkeypatch.setattr(digests, "_ask", answers.ask)

    def chat(repo, rows, question, *, delivery, previous, digest):
        assert digest and not previous and SCHEDULE["prompt"] in question
        assert {m["source_id"] for m in rows} == {"a"}
        assert all("items" not in m for m in rows)
        return "Изменение [1]"

    monkeypatch.setattr(provider, "chat", chat)
    answer = digests.preview(repo, SCHEDULE)
    assert "Изменение [1]" in answer["text"]
    assert all("items" not in m for m in answer["sources"])


def burst(repo, n, when, tag="burst"):
    import json

    rows = [
        {
            "id": f"{tag}-{i}",
            "author": "A",
            "author_id": "u",
            "topic_id": "1",
            "sent_at": when.isoformat(),
            "text": ("срочно " if i == 0 else "") + f"Вопрос {i}",
            "link": None,
        }
        for i in range(n)
    ]
    repo.store.ingest("a", rows)
    with database(repo.store.path, write=True) as db:
        db.executemany(
            "UPDATE data_message SET review=? WHERE sid='a' AND mid=?",
            [(json.dumps([{"text": r["text"]}]), r["id"]) for r in rows],
        )
    repo.store.progress("a", complete=True)


def count(repo, table):
    with database(repo.store.path) as db:
        return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_burst_restart_budget_and_fairness(repo, monkeypatch):
    burst(repo, 550, NOW - timedelta(hours=2))
    repo.save_digest(SCHEDULE | {"prompt": "срочно"})
    repo.save_digest(SCHEDULE | {"source_ids": ["b"]})
    attempts = []

    def synth(repo, question, source_ids, *, messages):
        attempts.append(source_ids[0])
        assert len(messages) <= 12
        if attempts.count("a") == 1 and source_ids == ["a"]:
            return {"mode": "search", "text": "budget", "sources": [], "partial": True}
        return {
            "mode": "ai",
            "text": "Сводка [1]",
            "sources": messages,
            "partial": False,
        }

    monkeypatch.setattr(digests, "_ask", synth)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert attempts == ["b"] and len(sent) == 1
    assert 0 < scored(repo) < 551
    repo = SettingsRepo(Store(repo.store.path), repo.config)
    for i in range(1, 10):
        digests.tick(repo, sent.append, now=NOW + timedelta(seconds=i))
        if "a" in attempts:
            break
    assert attempts == ["b", "a"] and scored(repo) == 551 and len(sent) == 1
    burst(repo, 350, NOW + timedelta(hours=1), "next")
    for i in range(10):
        digests.tick(repo, sent.append, now=NOW + DAY + timedelta(minutes=i))
    assert attempts == ["b", "a", "a"] and len(sent) == 2
    assert count(repo, "digest_seen") == 902 and count(repo, "digest_queue") == 0
    release = digests.history(repo)[0]
    assert (
        len(release["answer"]["sources"]) <= 12 and len(release["answer"]["text"]) < 500
    )
    assert "burst-0" in {m["id"] for m in release["answer"]["sources"]}
    # A non-highlighted input still belongs to the release.
    repo.store.ingest("a", [{"id": "burst-22", "deleted": True}])
    assert len(digests.history(repo)) == 1


def scored(repo):
    with database(repo.store.path) as db:
        return db.execute("SELECT count(score) FROM digest_queue").fetchone()[0]


def test_edit_and_revoke_queued(repo):
    burst(repo, 350, NOW)
    repo.save_digest(SCHEDULE)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert not sent and scored(repo) > 0
    old = repo.store.message("a", "burst-0")["version"]
    add(repo, "a", "burst-0", NOW - timedelta(seconds=1))
    digests.tick(repo, sent.append, now=NOW)
    with database(repo.store.path) as db:
        assert not db.execute(
            "SELECT 1 FROM digest_queue WHERE version=?", (old,)
        ).fetchone()
    repo.store.block("a", "Отзыв")
    assert count(repo, "digest_queue") == 0
    digests.tick(repo, sent.append, now=NOW)
    assert not sent and not digests.history(repo)


def test_empty_window_once(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    repo.store.ingest("a", [{"id": "private-a", "deleted": True}])
    reads = []
    original = repo.store._read

    def read(*a, **kw):
        reads.append(1)
        return original(*a, **kw)

    monkeypatch.setattr(repo.store, "_read", read)
    sources = repo.store.sources

    def scan():
        reads.append(1)
        return sources()

    monkeypatch.setattr(repo.store, "sources", scan)
    sent = []
    for i in range(12):
        digests.tick(repo, sent.append, now=NOW + timedelta(seconds=10 * i))
    assert not sent and len(reads) <= 1
    add(repo, "a", "arrived", NOW - timedelta(minutes=2))
    digests.tick(repo, sent.append, now=NOW + timedelta(minutes=3))
    assert len(sent) == 1


def test_changed_time_resets_window(repo):
    d = repo.save_digest(SCHEDULE)
    sent = []
    digests.tick(repo, sent.append, now=NOW - timedelta(minutes=10))
    repo.save_digest(SCHEDULE | {"time": "10:00"}, d["id"])
    digests.tick(repo, sent.append, now=NOW)
    assert not sent
    digests.tick(repo, sent.append, now=NOW + DAY - timedelta(hours=1))
    assert len(sent) == 1


def test_fold_is_single_slot(repo):
    d = SCHEDULE | {"timezone": "Europe/Berlin", "time": "02:30", "days": [7]}
    assert digests._previous(d, datetime(2026, 10, 25, 1, 45, tzinfo=UTC)) == datetime(
        2026, 10, 25, 0, 30, tzinfo=UTC
    )


def test_rejection_does_not_repeat_review_or_model(repo, monkeypatch):
    repo.save_digest(SCHEDULE)

    def reject(text):
        raise digests.Rejected()

    digests.tick(repo, reject, now=NOW)

    def fail(*args, **kwargs):
        pytest.fail("completed work repeated")

    monkeypatch.setattr(digests, "_rank", fail)
    monkeypatch.setattr(digests, "_ask", fail)
    sent = []
    digests.tick(repo, sent.append, now=NOW + timedelta(minutes=6))
    assert len(sent) == 1


def test_review_no_facts(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    with database(repo.store.path, write=True) as db:
        db.execute("UPDATE data_message SET review='[]'")
    monkeypatch.setattr(digests, "_ask", lambda *a, **kw: pytest.fail("empty"))
    digests.tick(repo, lambda text: pytest.fail("empty"), now=NOW)
    assert count(repo, "digest_seen") == 1 and not digests.history(repo)


def test_long_messages_keep_all_selected_dependencies(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    for i in range(12):
        add(repo, "a", "Русский текст " * 120 + str(i), NOW - timedelta(seconds=i))

    def ask(repo, question, source_ids, *, messages):
        assert len(messages) == 12
        return {
            "text": "Важное [1]",
            "mode": "ai",
            "sources": messages,
            "partial": False,
        }

    monkeypatch.setattr(digests, "_ask", ask)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert len(sent) == 1 and count(repo, "digest_seen") == 13


def test_more_schedules_than_per_tick_budget(repo):
    for i in range(5):
        repo.save_digest(SCHEDULE | {"title": str(i)})
    sent = []
    for i in range(3):
        digests.tick(SettingsRepo(repo.store, repo.config), sent.append, now=NOW)
        assert len(sent) == min(5, (i + 1) * 2)


@pytest.mark.parametrize("delete", [True, False])
def test_rejection_with_revision_change(repo, delete):
    add(repo, "a", "unchanged", NOW)
    repo.save_digest(SCHEDULE)

    def reject(text):
        if delete:
            repo.store.ingest("a", [{"id": "private-a", "deleted": True}])
        else:
            replace(repo, "private-a", "corrected")
        raise digests.Rejected()

    digests.tick(repo, reject, now=NOW)
    assert not digests.history(repo) and count(repo, "digest_seen") == 0
    sent = []
    for i in [6, 7, 8]:
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sent.append,
            now=NOW + timedelta(minutes=i),
        )
    assert len(sent) == 1
    answer = digests.history(repo)[0]["answer"]
    assert "private-a" not in answer["text"] and "unchanged" in answer["text"]
    assert ("corrected" in answer["text"]) != delete


def replace(repo, mid, text):
    repo.store.ingest(
        "a",
        [
            {
                "id": mid,
                "author": "А",
                "author_id": "u",
                "topic_id": "1",
                "sent_at": NOW.isoformat(),
                "text": text,
                "link": None,
            }
        ],
    )
    m = repo.store.message("a", mid)
    repo.store.mark_reviewed("a", mid, m["version"], [{"text": text}])


def test_metadata_rotations_erase_evidence_without_replay(repo):
    repo.save_digest(SCHEDULE)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    for i, changes in enumerate(
        [{"label": "Новое имя"}, {"context": "Новый контекст"}], 1
    ):
        repo.store.select(
            {"dialog_id": "a", "since": "2020-01-01", "topic_ids": [], **changes}
        )
        assert not digests.history(repo)
        row = repo.store.message("a", "private-a")
        repo.store.mark_reviewed(
            "a", row["id"], row["version"], [{"text": row["text"]}]
        )
        repo.store.progress("a", complete=True)
        digests.tick(repo, sent.append, now=NOW + i * DAY)
        assert len(sent) == 1
    replace(repo, "private-a", "Изменение")
    for day in [3, 4]:
        digests.tick(repo, sent.append, now=NOW + day * DAY)
    assert len(sent) == 2 and "Изменение" in digests.history(repo)[0]["answer"]["text"]
    repo.store.ingest("a", [{"id": "private-a", "deleted": True}])
    assert count(repo, "digest_seen") == 0 and not digests.history(repo)


@pytest.mark.parametrize(
    "exception,definite",
    [
        ("ConnectError", True),
        ("ConnectTimeout", True),
        ("PoolTimeout", True),
        ("ReadTimeout", False),
        ("WriteError", False),
    ],
)
def test_mock_send_network_failure_restart(repo, monkeypatch, exception, definite):
    from dataclasses import replace

    import httpx

    from assistant.bot import Telegram

    cfg = replace(
        repo.config, bot_token="fake-token", webapp_url="https://invalid.example/app"
    )
    calls = []

    def request(req):
        calls.append(1)
        if len(calls) == 1:
            raise getattr(httpx, exception)("redacted")
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 12}})

    repo.save_digest(SCHEDULE)
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        api = Telegram(cfg, client)
        digests.tick(repo, api.send_release, now=NOW)
        monkeypatch.setattr(
            digests, "_ask", lambda *a, **kw: pytest.fail("charged twice")
        )
        for i in [6, 10]:
            digests.tick(
                SettingsRepo(repo.store, cfg),
                api.send_release,
                now=NOW + timedelta(minutes=i),
            )
    (release,) = digests.history(repo)
    assert len(calls) == (2 if definite else 1)
    assert release["status"] == ("sent" if definite else "uncertain")


def test_search_only_never_advances_even_with_safe_rows(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    costs = []

    def invalid(repo, question, source_ids, *, messages):
        costs.append(1)
        return {
            "mode": "search",
            "reason": "invalid_evidence",
            "sources": messages,
            "partial": False,
            "text": "invented [30]",
        }

    monkeypatch.setattr(digests, "_ask", invalid)
    sends = []
    for i in range(8):
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sends.append,
            now=NOW + timedelta(minutes=i),
        )
    assert len(costs) == 1 and not sends and not digests.history(repo)
    assert count(repo, "digest_seen") == 0
    assert "подтвердить" in digests.status(repo) and "private-a" not in digests.status(
        repo
    )


def test_provider_failure_backoff_restart_and_correction(repo, monkeypatch):
    d = repo.save_digest(SCHEDULE)
    repo.save_digest(SCHEDULE | {"source_ids": ["b"]})
    attempts = []
    ask = digests._ask

    def unstable(repo, question, source_ids, *, messages):
        if source_ids == ["a"]:
            attempts.append(1)
            return {
                "mode": "search",
                "reason": "unavailable",
                "sources": messages,
                "text": "secret",
                "partial": True,
            }
        return ask(repo, question, source_ids, messages=messages)

    monkeypatch.setattr(digests, "_ask", unstable)
    sent = []
    for i in [0, 1, 2, 3, 4, 5, 6, 10, 20, 40, 120, 180]:
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sent.append,
            now=NOW + timedelta(minutes=i),
        )
    assert len(attempts) == 3 and len(sent) == 1
    status = digests.status(repo)
    assert (
        "недоступ" in status.lower()
        and "secret" not in status
        and "Итоги" not in status
    )
    repo.save_digest(SCHEDULE | {"prompt": "Что изменилось? Исправлено"}, d["id"])
    monkeypatch.setattr(digests, "_ask", ask)
    digests.tick(repo, sent.append, now=NOW + timedelta(hours=4))
    assert len(sent) == 2


def test_invalid_no_safe_excerpt_preview_and_status(repo, monkeypatch):
    replace(repo, "private-a", "https://invalid.example")
    repo.save_digest(SCHEDULE)
    attempts = []

    def invalid(*args, **kwargs):
        attempts.append(1)
        return {
            "mode": "search",
            "reason": "invalid_evidence",
            "sources": kwargs["messages"],
            "text": "invented [30]",
            "partial": True,
        }

    monkeypatch.setattr(digests, "_ask", invalid)
    preview = digests.preview(repo, SCHEDULE)
    assert "подтвердить" in preview["text"] and "недоступ" not in preview["text"]
    assert not preview["sources"] and "invented" not in preview["text"]
    for i in range(5):
        digests.tick(
            repo, lambda _: pytest.fail("unverified"), now=NOW + timedelta(minutes=i)
        )
    assert len(attempts) == 2
    assert "подтвердить" in digests.status(repo)


def test_no_replay_after_unsettled_generation(repo, monkeypatch):
    repo.save_digest(SCHEDULE)

    def interrupted(*a, **kw):
        raise SystemExit

    monkeypatch.setattr(digests, "_ask", interrupted)
    with pytest.raises(SystemExit):
        digests.tick(repo, lambda _: None, now=NOW)
    monkeypatch.setattr(
        digests, "_ask", lambda *a, **kw: pytest.fail("ambiguous charge")
    )
    digests.tick(
        SettingsRepo(repo.store, repo.config),
        lambda _: None,
        now=NOW + timedelta(hours=1),
    )


def test_real_invalid_citation_charged_once_no_delivery(repo, monkeypatch):
    from dataclasses import replace

    import httpx

    from assistant import answers

    cfg = replace(repo.config, input_usd_per_million=1, output_usd_per_million=1)
    repo = SettingsRepo(repo.store, cfg)
    repo.update_settings(
        repo.settings() | {"model_enabled": True, "daily_budget_usd": 1}
    )
    replace_row = repo.store.message("a", "private-a")
    repo.store.mark_reviewed(
        "a", "private-a", replace_row["version"], [{"text": "private-a"}]
    )
    repo.save_digest(SCHEDULE)

    def invalid(self, url, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"claims":[{"text":"Недоказано","citations":[30]}]}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 42, "completion_tokens": 12},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", invalid)
    monkeypatch.setattr(digests, "_ask", answers.ask)
    sent = []

    def send(text):
        sent.append(text)
        if len(sent) == 1:
            raise digests.Rejected()

    for i in range(8):
        digests.tick(
            SettingsRepo(repo.store, cfg), send, now=NOW + timedelta(minutes=i)
        )
    with database(repo.store.path) as db:
        assert db.execute("SELECT kind,measured FROM ai_usage").fetchall() == [
            ("digest", 1)
        ]
    assert not sent and not digests.history(repo) and count(repo, "digest_seen") == 0
    assert "подтвердить" in digests.preview(repo, SCHEDULE)["text"]
    repo.store.action("a", "delete")
    assert count(repo, "digest_retry") == 0 and count(repo, "digest_attempt") == 0


def test_validated_adapter_excerpt_and_rejected_retry(repo, monkeypatch):
    repo.save_digest(SCHEDULE)

    def verified(*a, **kw):
        return {
            "mode": "ai",
            "text": "Проверенная цитата · «private-a» [1]",
            "sources": kw["messages"],
            "partial": True,
        }

    monkeypatch.setattr(digests, "_ask", verified)

    def reject(text):
        raise digests.Rejected()

    digests.tick(repo, reject, now=NOW)
    monkeypatch.setattr(digests, "_ask", lambda *a, **kw: pytest.fail("charged twice"))
    sent = []
    digests.tick(repo, sent.append, now=NOW + timedelta(minutes=6))
    assert len(sent) == 1 and "private-a" not in sent[0]
    (release,) = digests.history(repo)
    assert (
        "Проверенная цитата" in release["answer"]["text"]
        and release["answer"]["mode"] == "ai"
    )


def test_budget_reason_waits_for_reset_or_settings(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    attempts = []
    ask = digests._ask

    def budget(*a, **kw):
        attempts.append(1)
        if len(attempts) == 1:
            return {"mode": "search", "reason": "budget"}
        return ask(*a, **kw)

    monkeypatch.setattr(digests, "_ask", budget)
    sent = []
    for i in [0, 5, 120]:
        digests.tick(repo, sent.append, now=NOW + timedelta(minutes=i))
    assert not sent and len(attempts) == 1 and "бюджет" in digests.status(repo).lower()
    repo.update_settings(repo.settings() | {"daily_budget_usd": 2})
    digests.tick(repo, sent.append, now=NOW + timedelta(minutes=121))
    assert len(sent) == 1


@pytest.fixture
def real_adapter(repo, monkeypatch):
    import json
    from dataclasses import replace

    import httpx

    from assistant import answers

    cfg = replace(repo.config, input_usd_per_million=1, output_usd_per_million=1)
    repo = SettingsRepo(repo.store, cfg)
    repo.update_settings(
        repo.settings() | {"model_enabled": True, "daily_budget_usd": 1}
    )
    replace_row = repo.store.message("a", "private-a")
    repo.store.mark_reviewed(
        "a", "private-a", replace_row["version"], [{"text": "private-a"}]
    )
    monkeypatch.setattr(digests, "_ask", answers.ask)

    def install(callback):
        def post(self, url, **kw):
            payload = json.loads(kw["json"]["messages"][1]["content"])
            result = callback(payload["messages"])
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "choices": [{"message": {"content": json.dumps(result)}}],
                    "usage": {"prompt_tokens": 42, "completion_tokens": 12},
                },
            )

        monkeypatch.setattr(httpx.Client, "post", post)

    return repo, install


@pytest.mark.parametrize("event", ["budget", "schedule", "source"])
def test_weekly_inflight_changes_recover(real_adapter, event):
    repo, install = real_adapter
    weekly = SCHEDULE | {"days": [NOW.isoweekday()]}
    d = repo.save_digest(weekly)
    calls = []

    def respond(messages):
        if not calls:
            if event == "source":
                repo.store.action("a", "pause")
            elif event == "schedule":
                repo.save_digest(weekly | {"enabled": False}, d["id"])
            else:
                repo.update_settings(repo.settings() | {"daily_budget_usd": 2})
        calls.append(1)
        return {"quotes": [1]}

    install(respond)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert not sent and not count(repo, "digest_seen")
    assert "неизвестен" not in digests.status(repo)
    repo = SettingsRepo(Store(repo.store.path), repo.config)
    if event == "schedule":
        repo.save_digest(weekly, d["id"])
    if event == "source":
        repo.store.action("a", "resume")
        digests.tick(repo, sent.append, now=NOW + timedelta(minutes=6))
        assert not sent
        repo.store.progress("a", complete=True)
    for i in [7, 350]:
        digests.tick(repo, sent.append, now=NOW + timedelta(minutes=i))
    assert len(sent) == 1 and len(digests.history(repo)) == 1
    assert len(calls) == (2 if event == "source" else 1)


def test_no_findings_explicit_and_restart(repo, monkeypatch):
    repo.save_digest(SCHEDULE)

    def blank(*args, **kw):
        return {
            "mode": "ai",
            "text": "",
            "sources": kw["messages"],
            "partial": False,
            "no_findings": True,
        }

    monkeypatch.setattr(digests, "_ask", blank)
    assert "не найдено" in digests.preview(repo, SCHEDULE)["text"]
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    monkeypatch.setattr(digests, "_ask", lambda *a, **kw: pytest.fail("replayed empty"))
    digests.tick(SettingsRepo(repo.store, repo.config), sent.append, now=NOW + DAY)
    assert not sent and not digests.history(repo)
    assert count(repo, "digest_seen") == 1 and count(repo, "digest_retry") == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"no_findings": False},
        {"text": "something"},
        {"sources": []},
        {"mode": "search"},
    ],
)
def test_unconfirmed_empty_not_consumed(repo, monkeypatch, changes):
    repo.save_digest(SCHEDULE)

    def invalid(*a, **kw):
        return {
            "mode": "ai",
            "text": "",
            "sources": kw["messages"],
            "partial": True,
            "no_findings": True,
        } | changes

    monkeypatch.setattr(digests, "_ask", invalid)
    digests.tick(repo, lambda _: pytest.fail("sent"), now=NOW)
    assert not digests.history(repo) and not count(repo, "digest_seen")
    assert "неизвестен" not in digests.status(repo)


def test_real_split_empty_claims_no_release(real_adapter):
    repo, install = real_adapter
    replace(repo, "private-a", "я" * 4096)
    d = SCHEDULE | {"prompt": "п" * 4000}
    repo.save_digest(d)
    chunks = []

    def empty(messages):
        chunks.extend(m["text"] for m in messages)
        return {"claims": []}

    install(empty)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    digests.tick(
        SettingsRepo(repo.store, repo.config),
        sent.append,
        now=NOW + timedelta(minutes=350),
    )
    assert len(chunks) >= 2 and "".join(chunks) == "я" * 4096
    assert not sent and not digests.history(repo) and count(repo, "digest_seen") == 1
    with database(repo.store.path) as db:
        assert db.execute(
            "SELECT count(*),count(distinct operation_id) FROM ai_usage WHERE kind='digest'"
        ).fetchone() == (len(chunks), 1)
    assert "не найдено" in digests.preview(repo, d)["text"]


@pytest.mark.parametrize("preview", [False, True])
def test_correction_survives_highlight_packing(real_adapter, preview):
    repo, install = real_adapter
    burst(repo, 11, NOW - timedelta(hours=4))
    old = "Для П-21 срок сдачи отчёта 20 декабря."
    new = (
        "Уточнение для П-21: срок сдачи отчёта перенесён с 20 декабря на 23 декабря. "
        + "я" * 3800
    )
    meeting = "Регламент заседания учёного совета. " + "б" * 3500
    for i, text in enumerate([old, new, meeting]):
        row = {
            "id": str(i),
            "text": text,
            "author": "А",
            "author_id": "u",
            "topic_id": "1",
            "sent_at": (NOW - timedelta(minutes=10 - i)).isoformat(),
            "link": None,
        }
        repo.store.ingest("a", [row])
        m = repo.store.message("a", str(i))
        repo.store.mark_reviewed("a", str(i), m["version"], [{"text": text}])
    data = SCHEDULE | {"prompt": "Регламент заседания учёного совета и срок сдачи"}
    repo.save_digest(data)
    batches = []

    def select(messages):
        batches.append([m["text"] for m in messages])
        ids = [m["number"] for m in messages if "23 декабря" in m["text"]]
        if ids:
            return {
                "claims": [
                    {
                        "text": "Для П-21 срок сдачи отчёта перенесён с 20 декабря на 23 декабря.",
                        "citations": ids,
                    }
                ]
            }
        return {"claims": []}

    install(select)
    if preview:
        answer = digests.preview(repo, data)
    else:
        sent = []
        digests.tick(repo, sent.append, now=NOW)
        assert len(sent) == 1 and count(repo, "digest_seen") == 15
        answer = digests.history(repo)[0]["answer"]
    assert len(batches) > 1 and len(answer["sources"]) == 12
    assert "23 декабря" in answer["text"] and old not in answer["text"]
    assert {m["text"] for m in answer["sources"]} >= {old, new, meeting}


@pytest.mark.parametrize("length,prompt_length", [(416, 80), (4096, 4000)])
def test_billed_long_release_and_restart(real_adapter, length, prompt_length):
    repo, install = real_adapter
    first = "Для П-21 срок перенесли с 20 декабря на 23 декабря, 18:00 МСК."
    original = first + " " + "я" * (length - len(first) - 1)
    replace(repo, "private-a", original)
    repo.save_digest(SCHEDULE | {"prompt": "п" * prompt_length})
    calls = []

    def quote(messages):
        calls.extend(m["text"] for m in messages)
        return {"quotes": [1]}

    install(quote)
    sent = []

    def reject(text):
        raise digests.Rejected()

    digests.tick(repo, reject, now=NOW)
    for i in [6, 30, 150, 350]:
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sent.append,
            now=NOW + timedelta(minutes=i),
        )
    assert len(sent) == 1 and "".join(calls) == original
    assert len(calls) == (1 if length == 416 else 2)
    (release,) = digests.history(repo)
    answer = release["answer"]
    assert first in answer["text"] and answer["text"].count("[1]") == 1
    assert len(answer["sources"]) == 1 and answer["sources"][0]["text"] == original
    with database(repo.store.path) as db:
        assert db.execute(
            "SELECT count(*),sum(measured),count(distinct operation_id) FROM ai_usage WHERE kind='digest'"
        ).fetchone() == (len(calls), len(calls), 1)


@pytest.mark.parametrize(
    "old_kind,new_kind",
    [
        ("quote", "empty"),
        ("claim", "empty"),
        ("quote", "claim"),
        ("claim", "quote"),
        ("claim", "claim"),
        ("quote", "quote"),
        ("bogus", "quote"),
        ("quote", "bogus"),
    ],
)
def test_split_correction_selection(real_adapter, old_kind, new_kind):
    repo, install = real_adapter
    burst(repo, 11, NOW - timedelta(hours=4))
    old = "Для П-21 срок сдачи отчёта 20 декабря."
    new = (
        "Уточнение для П-21: срок сдачи отчёта перенесён с 20 декабря на 23 декабря. "
        + "я" * 3800
    )
    for i, text in enumerate(
        [old, "Регламент заседания учёного совета. " + "б" * 3500, new]
    ):
        row = {
            "id": str(i),
            "text": text,
            "author": "А",
            "author_id": "u",
            "topic_id": "1",
            "sent_at": (NOW - timedelta(minutes=10 - i)).isoformat(),
            "link": None,
        }
        repo.store.ingest("a", [row])
        m = repo.store.message("a", str(i))
        repo.store.mark_reviewed("a", str(i), m["version"], [{"text": text}])
    repo.save_digest(
        SCHEDULE | {"prompt": "Регламент заседания учёного совета и срок сдачи"}
    )
    batches = []

    def stale(messages):
        batches.append([m["text"] for m in messages])
        for m in messages:
            if m["text"] not in (old, new):
                continue
            kind = old_kind if m["text"] == old else new_kind
            if kind == "quote":
                return {"quotes": [m["number"]]}
            if kind == "empty":
                return {"claims": []}
            text = (
                old
                if m["text"] == old
                else "Для П-21 срок сдачи отчёта перенесён на 23 декабря."
            )
            if kind == "bogus":
                text = "Для П-21 срок сдачи отчёта 28 декабря."
            return {"claims": [{"text": text, "citations": [m["number"]]}]}
        return {"claims": []}

    install(stale)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    expected = 1 if old_kind == "bogus" else 2
    assert old in batches[0] and len(batches) == expected
    if expected == 2:
        assert new in batches[-1]
    with database(repo.store.path) as db:
        assert db.execute(
            "SELECT count(*),sum(measured),count(distinct operation_id) FROM ai_usage WHERE kind='digest'"
        ).fetchone() == (expected, expected, 1)
    if new_kind in {"empty", "bogus"} or old_kind == "bogus":
        assert not sent and not digests.history(repo) and not count(repo, "digest_seen")
        assert "подтвердить" in digests.status(repo)
    else:
        assert len(sent) == 1
        (release,) = digests.history(repo)
        answer = release["answer"]
        assert old not in answer["text"] and "23 декабря" in answer["text"]
        assert "[12]" in answer["text"] and answer["sources"][11]["text"] == new
        assert count(repo, "digest_seen") and not count(repo, "digest_retry")


def test_unsplittable_prompt_not_billed(real_adapter):
    repo, install = real_adapter
    repo.save_digest(SCHEDULE | {"prompt": "📝" * 4000})
    install(lambda messages: pytest.fail("oversized request"))
    sent = []
    for i in [0, 30, 150, 350]:
        digests.tick(
            SettingsRepo(repo.store, repo.config),
            sent.append,
            now=NOW + timedelta(minutes=i),
        )
    assert not sent and not digests.history(repo) and not count(repo, "digest_seen")
    with database(repo.store.path) as db:
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='ai_usage'").fetchone():
            assert db.execute("SELECT count(*) FROM ai_usage").fetchone() == (0,)


def test_observed_generation_error_is_settled(repo, monkeypatch):
    repo.save_digest(SCHEDULE)
    ask = digests._ask

    def failure(*args, **kwargs):
        raise RuntimeError("never log")

    monkeypatch.setattr(digests, "_ask", failure)
    sent = []
    digests.tick(repo, sent.append, now=NOW)
    assert "недоступ" in digests.status(
        repo
    ).lower() and "неизвестен" not in digests.status(repo)
    monkeypatch.setattr(digests, "_ask", ask)
    digests.tick(
        SettingsRepo(repo.store, repo.config),
        sent.append,
        now=NOW + timedelta(minutes=6),
    )
    assert len(sent) == 1
