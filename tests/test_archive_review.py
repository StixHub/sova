"""Owner-native synthesis, with no monitor, bot session, or network."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from test_account_sync import choose, client, msg, user

from assistant import review, study_ai
from assistant import study_writer as writer
from assistant.account_sync import inventory, read_page
from assistant.config import Config
from assistant.home_reader import home_catalog
from assistant.settings import SettingsRepo
from assistant.store import Store
from assistant.study_text import MSK


@pytest_asyncio.fixture
async def work(tmp_path):
    cfg = Config(
        tmp_path / "personal.db",
        False,
        owner_id="42",
        bot_token="test",
        webapp_url="https://app.example/",
        study_proxy="https://proxy.example/v1",
    )
    store = Store(cfg.db_path)
    catalog = home_catalog(store, 42)
    repo = SettingsRepo(store, cfg, authoritative=True)
    tg = client(user(77, username="DesignOffice"), user(78, username="OtherChat"))
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    tg.get_messages.return_value = [
        msg(2, "Отчёт сдаём завтра в 18:00. Нужен PDF.", 0),
        msg(1, "Согласовали документы на встрече.", 1),
    ]
    await read_page(catalog, tg, peers[sid], sid)
    return repo, sid


def report(req):
    assert req.task == "review"
    i = next(i for i, f in enumerate(req.facts, 1) if "Отчёт" in f.title)
    return writer.Report(
        items=[
            writer.Finding(
                text="Отчёт нужно сдать в 18:00 в PDF.",
                kind="task",
                when="завтра",
                clock="18:00",
                refs=[i],
            )
        ]
    )


@pytest.mark.asyncio
async def test_first_party_review_and_search_retains_provenance_after_restart(
    work, monkeypatch
):
    repo, sid = work
    calls = []

    def on_request(req):
        calls.append(req)
        assert not any(
            term in req.model_dump_json()
            for term in (sid, "DesignOffice", "правила из чата")
        )
        assert (
            "Выдели из одной переписки" in writer.payload(req)["messages"][0]["content"]
        )
        return report(req)

    monkeypatch.setattr(writer, "request", on_request)
    review.tick(repo)
    review.tick(SettingsRepo(Store(repo.store.path), repo.config))
    assert len(calls) == 1
    with repo.store._db() as db:
        item = db.execute("select * from study_fact").fetchone()
        assert item["origin"] == "sova"
        when = datetime.fromisoformat(
            json.loads(item["info"])["deadline_at"]
        ).astimezone(MSK)
        assert when.date() == datetime.now(MSK).date() + timedelta(days=1)
        assert (when.hour, when.minute) == (18, 0)
        assert json.loads(item["refs"])[0][:2] == [sid, "2"]
        assert db.execute("select count(*) from study_dependency").fetchone()[0] == 2
        from assistant import study

        results, _ = study_ai._collect(
            repo,
            db,
            study._scope(db, None),
            "Что делать с отчётом?",
            datetime.now(UTC),
            [],
            None,
            [],
            [],
        )
        assert any(e.fid == item["id"] for e in results)
    with repo.store._db(True) as db:
        db.execute("delete from data_message where mid='1'")
        assert not db.execute("select 1 from study_fact").fetchone()
    assert repo.store.search("отчёт")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["removed", "paused", "bad_ref", "wrong_number", "unavailable"]
)
async def test_untrusted_or_changed_inputs_never_publish(work, monkeypatch, reason):
    repo, sid = work

    calls = []

    def writer_call(req):
        calls.append(req)
        if reason in ("removed", "paused"):
            repo.store.action(sid, "delete" if reason == "removed" else "pause")
        if reason == "unavailable":
            raise writer.Unavailable
        r = report(req)
        if reason == "bad_ref":
            r.items[0].refs = [9]
        if reason == "wrong_number":
            r.items[0].text = "Загрузка в 23:59"
        return r

    monkeypatch.setattr(writer, "request", writer_call)
    review.tick(repo)
    assert len(calls) == 1
    with repo.store._db() as db:
        assert not db.execute("select 1 from study_fact").fetchone()
        if reason == "removed":
            assert not db.execute("select 1 from sova_pending").fetchone()
        elif reason == "unavailable":
            assert db.execute(
                "select min(due)>unixepoch() from sova_pending"
            ).fetchone()[0]


@pytest.mark.asyncio
async def test_wrong_date_is_not_promoted_to_calendar(work, monkeypatch):
    repo, _ = work

    def model(req):
        r = report(req)
        r.items[0].when = "27 декабря"
        return r

    monkeypatch.setattr(writer, "request", model)
    review.tick(repo)
    with repo.store._db() as db:
        assert db.execute("select 1 from study_fact").fetchone()
        assert not db.execute(
            """select 1 from study_fact where json_extract(info,'$.deadline_at') is not null"""
        ).fetchone()


@pytest.mark.asyncio
async def test_paused_or_local_only_does_no_work(work, monkeypatch):
    from dataclasses import replace

    repo, sid = work
    monkeypatch.setattr(
        writer, "request", lambda req: pytest.fail("Unexpected LLM call")
    )
    review.tick(SettingsRepo(repo.store, replace(repo.config, study_proxy="")))
    repo.store.action(sid, "pause")
    review.tick(repo)


@pytest.mark.asyncio
async def test_native_facts_get_rechecked_if_a_non_cited_input_disappears(
    work, monkeypatch
):
    repo, _ = work
    calls = []

    def record(req):
        calls.append([f.title for f in req.facts])
        return report(req)

    monkeypatch.setattr(writer, "request", record)
    review.tick(repo)
    with repo.store._db(True) as db:
        db.execute("delete from data_message where mid='1'")
        assert not db.execute("select 1 from study_fact").fetchone()
        db.execute("update sova_review set available=0")
    review.tick(repo)
    assert [len(c) for c in calls] == [2, 1]
    assert calls[0][0].startswith("Согласовали")
    with repo.store._db() as db:
        assert db.execute("select count(*) from study_fact").fetchone()[0] == 1
        assert db.execute("select count(*) from study_dependency").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_background_budget_and_retry_survive_restart(work, monkeypatch):
    from assistant import archive_review

    repo, _ = work
    calls = []

    def busy(req):
        calls.append(req)
        raise writer.Unavailable

    monkeypatch.setattr(writer, "request", busy)
    review.tick(repo)
    reopened = SettingsRepo(Store(repo.store.path), repo.config)
    with repo.store._db(True) as db:
        db.execute("update sova_review set available=0")
    review.tick(reopened)
    with repo.store._db(True) as db:
        db.execute("update sova_pending set due=0")
        db.execute("update sova_review set attempts=?", (archive_review.DAILY,))
    review.tick(reopened)
    assert len(calls) == 1
    with repo.store._db(True) as db:
        db.execute("update sova_review set day=day-1")
    review.tick(reopened)
    assert len(calls) == 2
