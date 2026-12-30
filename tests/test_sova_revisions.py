"""An explicit chat list must refer to the selections shown to its owner."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_acceptance import client, get, launch, post, select
from test_settings import DIGEST
from test_sova_acceptance import approve, personal, selections, versions

from assistant import answers, conversations, digests
from assistant.config import Config
from assistant.settings import DigestInput, SettingsRepo
from assistant.store import Store


@pytest.fixture(params=["demo", "personal"])
def owner(request, tmp_path):
    cfg = (
        Config(tmp_path / "demo.db", True)
        if request.param == "demo"
        else personal(tmp_path / "owner.db")
    )
    with client(cfg) as c:
        post(c, "session", init_data="" if cfg.demo else launch(cfg))
        store = Store(cfg.db_path, demo=cfg.demo)
        store.set_connected(True)
        approve(store, "a")
        select(c, "a")
        yield c, store


def scoped(c):
    return {"source_ids": ["a"], "selection_versions": versions(get(c, "state"))}


def thread():
    return {"conversation_id": None, "request_id": str(uuid4())}


@pytest.mark.parametrize("transition", ["remove", "replace", "edit"])
def test_obsolete_form_cannot_widen_or_overwrite(owner, transition, monkeypatch):
    c, store = owner
    old = scoped(c)
    if transition == "edit":
        store.select(
            {
                "dialog_id": "a",
                "topic_ids": [],
                "since": "2020-01-01",
                "context": "changed",
            }
        )
    else:
        store.action("a", "delete")
        if transition == "replace":
            select(c, "a")
    approve(store, "b")
    select(c, "b")
    saved = post(c, "digests", **(DIGEST | {"source_ids": ["b"]}))

    def unexpected(*args, **kwargs):
        pytest.fail("stale form reached generation")

    monkeypatch.setattr(answers, "ask", unexpected)
    monkeypatch.setattr(digests, "preview", unexpected)
    for route in ["digests", "digests/" + saved["id"], "preview"]:
        assert c.post("/api/" + route, json=DIGEST | old).status_code == 409
    for extra in [{}, thread()]:
        assert (
            c.post("/api/ask", json={"question": "Q"} | old | extra).status_code == 409
        )
    assert get(c, "state")["digests"] == [saved]
    assert get(c, "conversations") == []


def test_current_selection_survives_folder_edit_without_persisting_versions(owner):
    c, _ = owner
    form = scoped(c)
    post(c, "folders", title="Group", **form)
    (folder,) = get(c, "state")["folders"]
    post(
        c,
        "folders/" + folder["id"],
        title="Other",
        version=folder["version"],
        source_ids=[],
        selection_versions={},
    )
    saved = post(c, "digests", **(DIGEST | form))
    assert saved == DIGEST | {"id": saved["id"]}
    changed = post(
        c, "digests/" + saved["id"], **(DIGEST | form | {"title": "Updated"})
    )
    assert changed == saved | {"title": "Updated"}
    assert get(c, "state")["digests"] == [changed]
    assert "sources" in post(c, "preview", **(DIGEST | form))
    for extra in [{}, thread()]:
        assert "sources" in post(c, "ask", question="Q", **form, **extra)
    assert "sources" in post(c, "ask", question="Q", source_ids=["a"])
    assert "sources" in post(c, "preview", **DIGEST)
    assert post(c, "digests", **DIGEST)["source_ids"] == ["a"]


def test_versions_must_cover_exactly_the_selected_ids(owner):
    c, _ = owner
    form = scoped(c)
    for wrong in [None, {}, form["selection_versions"] | {"extra": "v"}]:
        bad = form | {"selection_versions": wrong}
        for path, fields in [
            ("digests", DIGEST),
            ("preview", DIGEST),
            ("ask", {"question": "Q"} | thread()),
        ]:
            assert c.post("/api/" + path, json=fields | bad).status_code == 422
    assert not get(c, "state")["digests"]


def test_legacy_digest_round_trip(owner):
    c, _ = owner
    fields = DigestInput.model_validate(DIGEST).model_dump()
    assert fields == DIGEST
    assert post(c, "digests", **fields)["source_ids"] == ["a"]


def test_five_hundred_scoped_chats(tmp_path):
    cfg = personal(tmp_path / "large.db")
    with client(cfg) as c:
        post(c, "session", init_data=launch(cfg))
        store = Store(cfg.db_path)
        store.set_connected(True)
        ids = [f"-100123456{i:04d}" for i in range(500)]
        for sid in ids:
            approve(store, sid)
        post(c, "sources/batch", selections=selections(c, ids))
        form = {"source_ids": ids, "selection_versions": versions(get(c, "state"))}
        saved = post(c, "digests", **(DIGEST | form))
        assert saved["source_ids"] == ids
        assert post(c, "digests/" + saved["id"], **(DIGEST | form)) == saved
        assert "sources" in post(c, "preview", **(DIGEST | form))
        assert "sources" in post(c, "ask", question="Q", **form, **thread())


def version(c):
    value = get(c, "state")["conversations_version"]
    assert isinstance(value, str) and value
    return value


def test_parent_conflict_precedes_generation_but_not_retry(owner, monkeypatch):
    c, _ = owner
    first = post(c, "ask", question="First", source_ids=[], **thread())
    cid = first["conversation_id"]
    second_body = thread() | {
        "question": "Follow-up",
        "source_ids": [],
        "conversation_id": cid,
        "parent_turn_id": first["turn_id"],
    }
    second = post(c, "ask", **second_body)
    post(
        c,
        "ask",
        question="Another window",
        source_ids=[],
        conversation_id=cid,
        request_id=str(uuid4()),
    )

    def unexpected(*args, **kwargs):
        pytest.fail("stale follow-up reached generation")

    monkeypatch.setattr(answers, "ask", unexpected)
    assert post(c, "ask", **second_body) == second
    for parent in (first["turn_id"], None, "unknown"):
        stale = second_body | {"parent_turn_id": parent, "request_id": str(uuid4())}
        assert c.post("/api/ask", json=stale).status_code == 409
    assert len(get(c, "conversations/" + cid)["turns"]) == 3


def test_revision_tracks_turns_delete_clear_expiry_and_not_progress(owner, monkeypatch):
    c, store = owner
    empty = version(c)
    a = post(c, "ask", question="Q", source_ids=["a"], **thread())
    first = version(c)
    assert first != empty
    store.progress("a", total=10, complete=False)
    assert version(c) == first
    cid = a["conversation_id"]
    post(
        c,
        "ask",
        question="Next",
        source_ids=["a"],
        conversation_id=cid,
        request_id=str(uuid4()),
    )
    latest = version(c)
    assert latest != first
    post(c, "conversations/" + cid + "/delete")
    deleted = version(c)
    assert deleted not in (latest, empty)
    post(c, "ask", question="Again", source_ids=[], **thread())
    created = version(c)
    assert created != deleted
    post(c, "conversations/clear")
    cleared = version(c)
    assert cleared not in (created, deleted)
    post(c, "ask", question="Expires", source_ids=[], **thread())
    before_expiry = version(c)
    assert before_expiry != cleared
    monkeypatch.setattr(
        conversations, "_now", lambda: datetime.now(UTC) + timedelta(days=31)
    )
    assert version(c) != before_expiry
    assert not get(c, "conversations")


@pytest.mark.parametrize("event", ["delete", "clear"])
def test_revision_remembers_deletion_between_polls_after_restart(tmp_path, event):
    cfg = Config(tmp_path / "missed.db", True)
    with client(cfg) as c:
        post(c, "session", init_data="")
        post(c, "ask", question="Keep", source_ids=[], **thread())
        before = version(c)
        if event == "clear":
            post(c, "conversations/clear")
            before = version(c)
        new = post(c, "ask", question="Transient", source_ids=[], **thread())
        post(
            c,
            "conversations/clear"
            if event == "clear"
            else "conversations/" + new["conversation_id"] + "/delete",
        )
        after = version(c)
        assert after != before
    with client(cfg) as reopened:
        post(reopened, "session", init_data="")
        assert version(reopened) == after


def test_revision_hides_and_restores_model_history_then_revokes_on_edit(tmp_path):
    cfg = Config(tmp_path / "history.db", True)
    with client(cfg) as c:
        post(c, "session", init_data="")
        select(c, "practice")
        for _ in range(5):
            empty = version(c)
        store = Store(cfg.db_path, demo=True)
        answer = post(c, "ask", question="Срок П-21?", source_ids=[], **thread())
        m = answer["sources"][0]
        visible = version(c)
        assert visible != empty
        store.action("practice", "pause")
        assert version(c) == empty
        assert not get(c, "conversations")
        store.action("practice", "resume")
        store.progress("practice", complete=True)
        assert version(c) == visible
        store.ingest(
            "practice",
            [
                m
                | {
                    "author_id": m["author"],
                    "edited_at": datetime.now(UTC).isoformat(),
                    "text": "replaced",
                }
            ],
        )
        assert version(c) not in (visible, empty)
        assert not get(c, "conversations")


@pytest.mark.parametrize("legacy", [False, True])
def test_expired_threads_stay_expired_on_retention_increase(tmp_path, legacy):
    cfg = Config(tmp_path / "expiry.db", True)
    store = Store(cfg.db_path, demo=True)
    store.set_connected(True)
    repo = SettingsRepo(store, cfg)
    repo.update_settings(repo.settings() | {"retention_days": 1})
    old = conversations.submit(repo, "Expired", [], None, str(uuid4()))
    fresh = conversations.submit(repo, "Current", [], None, str(uuid4()))
    with store._db(write=True) as db:
        db.execute(
            "UPDATE conversation SET created=? WHERE id=?",
            (
                (datetime.now(UTC) - timedelta(days=2)).isoformat(),
                old["conversation_id"],
            ),
        )
        if legacy:
            db.execute("DROP TRIGGER IF EXISTS conversation_deleted")
            db.execute("DROP TABLE IF EXISTS conversation_revision")
            db.execute("DROP TRIGGER IF EXISTS conversation_retention")
            db.execute("DROP TRIGGER IF EXISTS conversation_shorten")
            db.execute("""CREATE TRIGGER conversation_shorten AFTER UPDATE OF retention ON data_state BEGIN
                DELETE FROM conversation WHERE julianday(created)<=julianday('now')-min(new.retention,30);
            END""")
    if legacy:
        repo = SettingsRepo(Store(cfg.db_path, demo=True), cfg)
    repo.update_settings(repo.settings() | {"retention_days": 30})
    assert [r["id"] for r in conversations.listing(repo)] == [fresh["conversation_id"]]
