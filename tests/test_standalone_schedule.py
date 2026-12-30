"""Local editions are durable independently of the optional notification bot."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_archive_review import work as work  # noqa: PLC0414
from test_home_usage import model

from assistant import bot, digests, home_schedule
from assistant import study_writer as writer
from assistant.local_settings import Bot, Options
from assistant.settings import SettingsRepo
from assistant.store import Store

NOW = datetime.min.replace(tzinfo=UTC)


@pytest.fixture(autouse=True)
def future_slot(monkeypatch):
    # The full suite can take longer than the three-minute lead on a small
    # machine. Pick the next slot at test setup, never at module collection.
    current = datetime.now(UTC).replace(second=0, microsecond=0)
    monkeypatch.setitem(globals(), "NOW", current + timedelta(minutes=3))


def configured(repo, identity=None, *, ai=False):
    opts = Options(
        app="a" * 32,
        step="ready",
        model=model() if ai else None,
        bot=Bot(id=identity, username="LocalSovaBot", secret="c" * 32)
        if identity
        else None,
    )
    return SettingsRepo(
        Store(repo.store.path),
        replace(
            repo.config,
            study_proxy="https://proxy.example/v1" if ai else "",
            installation=opts,
        ),
    )


def save(repo, sid, delivery="local", **changes):
    return repo.save_digest(
        {
            "title": "Проект",
            "source_ids": [sid],
            "time": NOW.strftime("%H:%M"),
            "timezone": "UTC",
            "days": [1, 2, 3, 4, 5, 6, 7],
            "prompt": "",
            "delivery": delivery,
            "enabled": True,
        }
        | changes
    )


def start(repo, sid, delivery="local"):
    d = save(repo, sid, delivery)
    home_schedule.tick(repo, now=NOW - timedelta(minutes=2))
    assert digests.history(repo) == []
    return d


def ready(repo):
    with repo.store._db(True) as db:
        db.execute("UPDATE home_bot SET observed=unixepoch(),started=1")


@pytest.mark.asyncio
async def test_missed_slot_without_bot_is_saved_once_after_restart(work):
    base, sid = work
    repo = configured(base)
    d = start(repo, sid)
    home_schedule.tick(configured(repo), now=NOW + timedelta(minutes=48))
    home_schedule.tick(repo, now=NOW + timedelta(minutes=51))
    history = digests.history(repo)
    assert len(history) == 1 and history[0]["status"] == "local"
    assert history[0]["digest_id"] == d["id"]
    assert "Без модели" in history[0]["answer"]["text"]
    assert history[0]["answer"]["sources"]
    sent = []
    with_bot = configured(repo, 12345)
    ready(with_bot)
    home_schedule.flush(with_bot, sent.append, now=NOW + timedelta(minutes=53))
    assert not sent
    assert with_bot.digests()[0]["delivery"] == "local"


@pytest.mark.asyncio
async def test_ai_editions_without_notifications_use_the_writer_once(work, monkeypatch):
    repo = configured(work[0], ai=True)
    calls = []

    def summarize(req):
        calls.append(req.task)
        i = next(i for i, f in enumerate(req.facts, 1) if "Отчёт" in f.title)
        return writer.Output(items=[writer.Item(text="Отчёт нужен в PDF.", refs=[i])])

    monkeypatch.setattr(writer, "request", summarize)
    start(repo, work[1])
    home_schedule.tick(repo, now=NOW)
    home_schedule.tick(repo, now=NOW + timedelta(minutes=1))
    row = digests.history(repo)[0]
    assert calls == ["digest"] and row["status"] == "local"
    assert "Отчёт нужен в PDF. [1]" in row["answer"]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["notice", "text"])
async def test_bot_is_an_outbox_consumer_never_a_second_scheduler(work, delivery):
    repo = configured(work[0], 12345)
    start(repo, work[1], delivery)
    sent = []
    home_schedule.tick(repo, now=NOW)
    home_schedule.flush(repo, sent.append, now=NOW)
    assert not sent and digests.history(repo)[0]["status"] == "pending"
    ready(repo)
    second = configured(repo, 12345)

    def accept(text):
        home_schedule.flush(second, sent.append, now=NOW)
        sent.append(text)

    home_schedule.flush(repo, accept, now=NOW)
    home_schedule.flush(second, sent.append, now=NOW + timedelta(minutes=1))
    assert len(sent) == 1 and ("Отчёт" in sent[0]) == (delivery == "text")
    assert digests.history(repo)[0]["status"] == "sent"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    ["erase", "replaced", "disabled", "mode", "paused", "expired", "edit", "removed"],
)
async def test_revocation_or_expiry_cancels_pending_delivery(work, event):
    repo = configured(work[0], 12345)
    sid = work[1]
    d = start(repo, sid, "text")
    home_schedule.tick(repo, now=NOW)
    assert digests.history(repo)[0]["status"] == "pending"
    ready(repo)
    when = NOW
    if event == "replaced":
        repo = configured(repo, 56789)
        ready(repo)
        assert repo.digests()[0]["delivery"] == "local"
    elif event == "disabled" or event == "mode":
        changes = {"enabled": False} if event == "disabled" else {"delivery": "notice"}
        repo.save_digest({k: v for k, v in d.items() if k != "id"} | changes, d["id"])
    elif event == "erase":
        repo.store.erase()
    elif event == "paused":
        repo.store.action(sid, "pause")
    elif event == "expired":
        when += timedelta(days=2)
    elif event == "edit":
        with repo.store._db(True) as db:
            db.execute("delete from data_message where sid=?", (sid,))
    else:
        repo.delete_digest(d["id"])
    sent = []
    home_schedule.flush(repo, sent.append, now=when)
    assert not sent
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM home_outbox").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [digests.Rejected, TimeoutError])
async def test_only_confirmed_rejections_may_retry_and_never_rerun_synthesis(
    work, failure
):
    repo = configured(work[0], 12345)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    ready(repo)
    calls = []

    def fail(text):
        calls.append(text)
        raise failure

    home_schedule.flush(repo, fail, now=NOW)
    home_schedule.flush(repo, fail, now=NOW + timedelta(seconds=5))
    assert len(calls) == 1
    for i in [3, 20, 45, 87]:
        home_schedule.flush(repo, fail, now=NOW + timedelta(minutes=i))
    receipts = digests.history(repo)
    assert len(receipts) == 1
    if failure == TimeoutError:
        assert len(calls) == 1 and receipts[0]["status"] == "uncertain"
    else:
        assert len(calls) == 3 and receipts[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_switching_bots_resets_conversation_and_offsets_and_blocks_own_chat(work):
    from test_account_sync import client, user

    from assistant.account_sync import inventory
    from assistant.home_reader import home_catalog

    base, _ = work
    repo = configured(base, 12345)
    catalog = home_catalog(repo.store, 42)
    await inventory(
        catalog,
        client(
            user(77, username="DesignOffice"),
            user(56789, bot=True, username="Sova2Bot"),
        ),
    )
    sid = catalog.sid(56789)
    assert next(t for t in repo.store.catalog() if t["id"] == sid)["allowed"]
    assert bot._claim(repo, 555)
    ready(repo)
    changed = configured(repo, 56789)
    assert bot.offset(changed) == 0
    assert not bot._claim(repo, 888)
    assert bot._claim(changed, 2)
    with changed.store._db() as db:
        assert not db.execute("SELECT started FROM home_bot").fetchone()[0]
    assert not any(t["allowed"] for t in changed.store.catalog() if t["id"] == sid)
    assert bot.offset(configured(changed, 12345)) == 556


@pytest.mark.asyncio
async def test_local_delivery_validation_is_installation_specific(work):
    repo, sid = work
    with pytest.raises(ValueError):
        save(repo, sid)
    with pytest.raises(ValueError):
        save(configured(repo), sid, "text")


@pytest.mark.asyncio
async def test_edited_scope_between_generation_and_commit_is_not_published(
    work, monkeypatch
):
    repo = configured(work[0], 12345)
    d = start(repo, work[1], "text")
    original = digests._commit

    def before_commit(*args, **kwargs):
        repo.store.action(work[1], "pause")
        return original(*args, **kwargs)

    monkeypatch.setattr(digests, "_commit", before_commit)
    home_schedule.tick(repo, now=NOW)
    with repo.store._db() as db:
        assert (
            db.execute(
                "select 1 from digest_release where schedule=?", (d["id"],)
            ).fetchone()
            is None
        )
        assert not db.execute("select 1 from home_outbox").fetchone()


@pytest.mark.asyncio
async def test_window_arms_at_save_even_if_scheduler_did_not_see_it_before_shutdown(
    work,
):
    repo = configured(work[0])
    save(repo, work[1])
    home_schedule.tick(configured(repo), now=NOW + timedelta(minutes=11))
    assert len(digests.history(repo)) == 1


@pytest.mark.asyncio
async def test_only_one_generation_on_concurrent_due_tick(work, monkeypatch):
    repo = configured(work[0], ai=True)
    calls = []

    def nested(req):
        calls.append(req.task)
        if len(calls) == 1:
            home_schedule.tick(repo, now=NOW)
        return writer.Output(items=[])

    monkeypatch.setattr(writer, "request", nested)
    start(repo, work[1])
    home_schedule.tick(repo, now=NOW)
    assert calls == ["digest"]
    assert len(digests.history(repo)) == 1


@pytest.mark.asyncio
async def test_status_changes_when_a_release_is_waiting_on_an_unstarted_bot(work):
    repo = configured(work[0], 12345)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    assert home_schedule.summary(repo)["waiting"] == 1
    ready(repo)
    sent = []
    home_schedule.flush(repo, sent.append, now=NOW)
    assert len(sent) == 1 and not home_schedule.summary(repo)["waiting"]


@pytest.mark.asyncio
async def test_quiet_checks_have_their_own_limit_and_retain_pending_text(work):
    repo = configured(work[0], 12345)
    original = start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    assert home_schedule.summary(repo)["waiting"] == 1
    for i in range(digests.HISTORY_LIMIT + 1):
        save(repo, work[1], title=f"Проверка {i}")
    for _ in range(digests.HISTORY_LIMIT + 1):
        home_schedule.tick(repo, now=NOW + timedelta(seconds=2))
    reloaded = configured(repo, 12345)
    assert home_schedule.summary(reloaded)["waiting"] == 1
    history = digests.history(reloaded)
    assert len(history) == digests.HISTORY_LIMIT + 1
    assert history[-1]["digest_id"] == original["id"]
    assert history[-1]["status"] == "pending"
    assert all(r["status"] == "checked" for r in history[:-1])
    ready(reloaded)
    sent = []
    for _ in range(2):
        home_schedule.flush(reloaded, sent.append, now=NOW + timedelta(minutes=12))
    assert len(sent) == 1 and "Отчёт" in sent[0]
    assert digests.history(repo)[-1]["status"] == "sent"


@pytest.mark.asyncio
@pytest.mark.parametrize("during", [False, True])
async def test_delivery_survives_history_pressure_before_and_during_send(
    work, monkeypatch, during
):
    repo = configured(work[0], 12345)
    monkeypatch.setattr(digests, "HISTORY_LIMIT", 1)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    ready(repo)
    sent = []

    def newer_edition():
        save(repo, work[1], title="Новый выпуск", prompt="Отчёт")
        home_schedule.tick(repo, now=NOW + timedelta(seconds=10))
        assert digests.history(repo)[0]["status"] == "local"

    def decline(body):
        if during:
            newer_edition()
        raise digests.Rejected()

    if not during:
        newer_edition()
    home_schedule.flush(repo, decline, now=NOW + timedelta(seconds=10))
    assert home_schedule.summary(repo)["waiting"] == 1
    home_schedule.flush(repo, sent.append, now=NOW + timedelta(minutes=3))
    home_schedule.flush(repo, sent.append, now=NOW + timedelta(minutes=4))
    assert len(sent) == 1 and "Отчёт" in sent[0]
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM home_outbox").fetchone()
        assert db.execute("SELECT COUNT(*) FROM digest_release").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_abandoned_send_is_not_replayed_or_counted_as_waiting(work):
    repo = configured(work[0], 12345)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    ready(repo)

    def power_loss(body):
        raise SystemExit()

    with pytest.raises(SystemExit):
        home_schedule.flush(repo, power_loss, now=NOW)
    restarted = configured(repo, 12345)
    sent = []
    assert home_schedule.summary(restarted)["waiting"] == 0
    for offset in (10, 25 * 60):
        home_schedule.flush(restarted, sent.append, now=NOW + timedelta(minutes=offset))
        assert not sent
        assert digests.history(restarted)[0]["status"] == "uncertain"
    with repo.store._db() as db:
        assert not db.execute("SELECT 1 FROM home_outbox").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["local", "notice", "text"])
async def test_quiet_check_is_visible_without_an_empty_notification(
    work, monkeypatch, delivery
):
    from fastapi.testclient import TestClient
    from test_home_account import CHALLENGE, VERIFIER

    from assistant import browser_login
    from assistant.api import create_app
    from assistant.auth import Sessions
    from assistant.home_reader import home_catalog
    from assistant.standalone import configuration

    repo = configured(work[0], 12345, ai=True)
    spec = configuration(repo.store.path, 42, repo.config.installation)
    catalog = home_catalog(repo.store, 42)
    monkeypatch.setattr(writer, "request", lambda req: writer.Output(items=[]))
    start(repo, work[1], delivery)
    ready(repo)
    sent = []
    with TestClient(
        create_app(spec),
        base_url=spec.api_origin(),
        headers={"Origin": spec.api_origin()},
        client=("127.0.0.1", 3333),
    ) as api:
        browser_login.approve(Sessions(spec), CHALLENGE)
        session = api.post("/api/browser/login", json={"verifier": VERIFIER})
        api.headers.update({"X-Sova-Browser": session.json()["session"]})
        before = api.get("/api/state").json()["releases_version"]
        home_schedule.tick(repo, now=NOW)
        home_schedule.flush(repo, sent.append, now=NOW)
        assert not sent
        with repo.store._db() as db:
            assert not db.execute("SELECT 1 FROM home_outbox").fetchone()
        assert api.get("/api/state").json()["releases_version"] != before
        (receipt,) = api.get("/api/history").json()
        assert receipt["status"] == "checked"
        assert not receipt["answer"]["sources"]
        assert "новых пунктов" in receipt["answer"]["text"].lower()
        catalog.store.action(work[1], "delete")
        assert api.get("/api/history").json() == []


@pytest.mark.asyncio
async def test_remote_delivery_cannot_ack_an_earlier_attempt_or_bypass_retry_after(
    work,
):
    repo = configured(work[0], 12345)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    ready(repo)
    first = home_schedule.reserve_delivery(repo, now=NOW)
    assert first["attempt"] == 0
    assert home_schedule.reserve_delivery(repo, now=NOW) is None
    assert home_schedule.settle_delivery(
        repo, first["release"], 0, "failed", now=NOW, retry_after=400
    )
    assert (
        home_schedule.reserve_delivery(repo, now=NOW + timedelta(seconds=398)) is None
    )
    second = home_schedule.reserve_delivery(repo, now=NOW + timedelta(seconds=401))
    assert second["attempt"] == 1 and second["release"] == first["release"]
    assert not home_schedule.settle_delivery(repo, first["release"], 0, "sent", now=NOW)
    assert home_schedule.settle_delivery(repo, second["release"], 1, "sent", now=NOW)
    assert not home_schedule.settle_delivery(
        repo, second["release"], 1, "sent", now=NOW
    )
    assert digests.history(repo)[0]["status"] == "sent"


@pytest.mark.asyncio
async def test_lost_confirmation_never_requeues_delivery(work):
    repo = configured(work[0], 12345)
    start(repo, work[1], "text")
    home_schedule.tick(repo, now=NOW)
    ready(repo)
    delivery = home_schedule.reserve_delivery(repo, now=NOW)
    assert home_schedule.settle_delivery(
        repo, delivery["release"], 0, "uncertain", now=NOW
    )
    assert home_schedule.reserve_delivery(repo, now=NOW + timedelta(minutes=55)) is None
    assert digests.history(repo)[0]["status"] == "uncertain"
