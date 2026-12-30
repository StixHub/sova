"""Upgrade an owner-selected installation, then run without any input files."""

import json
from uuid import uuid4

import legacy_archive as study_sync
import pytest
from test_study_sync import study as study  # noqa: PLC0414

from assistant import conversations, folders
from assistant.account_catalog import Catalog
from assistant.home_reader import home_catalog
from assistant.store import Store

TOPICS = {"news": "all", "team": ["7"]}


@pytest.fixture
def old_install(study):
    repo, path, policy = study
    study_sync.refresh(repo, path, policy, enroll=True)
    old = Catalog(repo.store, study_sync.Policy.model_validate(policy), 42)
    old.attach()
    items = {
        c["peer"]: (
            {"title": "Проект", "kind": "group"},
            {
                "forum": True,
                "saved": False,
                "archived": False,
                "username": "",
                "bot": False,
            },
            None,
        )
        for c in policy["chats"].values()
    }
    items[4455] = (
        {"title": "Не выбран", "kind": "private"},
        {
            "forum": False,
            "saved": False,
            "archived": False,
            "username": "",
            "bot": False,
        },
        None,
    )
    old.publish(items)
    repo.store.select(
        {"dialog_id": "team", "topic_ids": ["7"], "since": policy["since"]}
    )
    path.unlink()
    return repo, policy, items


def originals(repo, sid):
    with repo.store._db() as db:
        return [
            {
                "message_id": int(r["mid"]),
                "sender_name": "Имя из Telegram",
                "topic_id": int(r["topic"]),
                "sent_at": r["sent"],
                "edited_at": r["edited"],
                "text": r["body"].split("Файл · ")[0],
                "media_kind": r["media"],
                "media_name": r["filename"] or "",
                "reply_to_message_id": r["reply"],
                "skip": False,
                "permalink": "https://t.me/c/123/" + r["topic"] + "/" + r["mid"],
            }
            for r in db.execute(
                "SELECT * FROM data_message JOIN study_row USING(sid,mid) WHERE sid=? ORDER BY cast(mid as integer) DESC",
                (sid,),
            )
        ]


def test_upgrade_preserves_citations_folders_and_identities_without_a_snapshot(
    old_install,
):
    from assistant.migrate_owner import transfer

    repo, policy, items = old_install
    r = conversations.submit(
        repo, "Что известно про ВКР?", ["news"], None, str(uuid4())
    )
    assert r["sources"]
    mid = r["sources"][0]["id"]
    version = repo.store.message("news", mid)["version"]
    before = folders.snapshot(repo)[0]
    assert transfer(repo.store, 42, policy, TOPICS) == 2
    new = home_catalog(Store(repo.store.path), 42)
    assert new.sid(-1000000000123) == "news" and new.sid(-456) == "team"
    new.publish(items)
    assert len(new.store.catalog()) == 3 and set(new.jobs()) == {"news", "team"}
    assert all(s["live"] for s in repo.source_permissions(new.store.sources()))
    assert sorted(folders.snapshot(repo)[0]["source_ids"]) == sorted(
        before["source_ids"]
    )
    assert new.plan("news")[-1] == 9
    for sid, peer in (("news", -1000000000123), ("team", -456)):
        rows = originals(repo, sid)
        assert rows
        new.apply(sid, peer, new.plan(sid), rows, True)
    with repo.store._db() as db:
        assert (
            db.execute("select valid_until from study_binding")
            .fetchone()[0]
            .startswith("9999")
        )
        assert db.execute("select count(*) from conversation_turn").fetchone()[0] == 1
        assert (
            db.execute(
                "select count(*) from study_row where typeof(fingerprint)='blob'"
            ).fetchone()[0]
            == 0
        )
        assert db.execute("select count(*) from data_fts").fetchone()[0] == 4
        assert (
            db.execute(
                "select count(*) from data_message where sid='team' and topic<>'7'"
            ).fetchone()[0]
            == 0
        )
    assert repo.store.message("news", mid)["version"] == version
    rows = originals(repo, "news")
    next(item for item in rows if str(item["message_id"]) == mid)["text"] = (
        "Теперь новая версия"
    )
    new.apply("news", -1000000000123, new.plan("news"), rows, True)
    assert repo.store.message("news", mid)["version"] != version
    with repo.store._db() as db:
        assert db.execute("select count(*) from conversation_turn").fetchone()[0] == 0
    assert repo.store.search("новая")
    new.detach()
    assert not repo.store.search("новая")
    with repo.store._db() as db:
        assert db.execute("select count(*) from account_alias").fetchone()[0] == 0


@pytest.mark.parametrize(
    "reason",
    ["owner", "missing", "topics", "changed", "disconnected", "unapproved", "stale"],
)
def test_failed_transfer_is_atomic_and_never_extends_access(old_install, reason):
    from assistant.migrate_owner import transfer

    repo, policy, _items = old_install
    owner = 42
    confirmed = TOPICS
    if reason == "owner":
        owner = 43
    elif reason == "missing":
        confirmed = {"news": "all"}
    elif reason == "topics":
        confirmed = {"news": "all", "team": ["12"]}
    elif reason == "changed":
        policy["chats"]["news"]["peer"] = -999
    elif reason == "disconnected":
        with repo.store._db(True) as db:
            db.execute("update account_state set linked=0")
    elif reason == "unapproved":
        with repo.store._db(True) as db:
            db.execute("delete from account_peer where sid='team'")
    elif reason == "stale":
        with repo.store._db(True) as db:
            db.execute("delete from account_access")

    def fingerprint():
        with repo.store._db() as db:
            return [
                list(map(tuple, db.execute("select * from " + table)))
                for table in (
                    "account_peer",
                    "data_generation",
                    "data_dialog",
                    "study_binding",
                    "account_state",
                    "data_message",
                )
            ]

    before = fingerprint()
    with pytest.raises(PermissionError):
        transfer(repo.store, owner, policy, confirmed)
    assert before == fingerprint()
    with pytest.raises(PermissionError):
        home_catalog(repo.store, 42)


def test_archive_replacement_by_direct_data_does_not_restore_deleted_content(
    old_install,
):
    from assistant.migrate_owner import transfer

    repo, policy, _items = old_install
    transfer(repo.store, 42, policy, TOPICS)
    reader = home_catalog(repo.store, 42)
    rows = originals(repo, "news")
    rows[0]["skip"] = True
    rows[1]["text"] = "Другая запись"
    reader.apply("news", -1000000000123, reader.plan("news"), rows[:2], True)
    with repo.store._db() as db:
        assert [
            r[0] for r in db.execute("select mid from data_message where sid='news'")
        ] == ["2"]
        assert (
            json.loads(
                db.execute(
                    "select rights from data_dialog where sid='news'"
                ).fetchone()[0]
            )["role"]
            == "official"
        )
    assert not repo.store.search("ВКР")
    assert repo.store.search("Другая")


def test_still_present_empty_service_marker_does_not_invalidate_old_evidence(
    old_install,
):
    from datetime import datetime
    from types import SimpleNamespace

    from telethon import types

    from assistant.account_sync import Peer, record
    from assistant.migrate_owner import transfer

    repo, policy, items = old_install
    sid = "news"
    peer = Peer(-1000000000123, None, True)
    with repo.store._db(True) as db:
        db.execute(
            "update data_message set body='Сообщение без текста' where sid='news' and mid='1'"
        )
    transfer(repo.store, 42, policy, TOPICS)
    cat = home_catalog(Store(repo.store.path), 42)
    cat.publish(items)
    version = repo.store.message(sid, "1")["version"]
    rows = originals(repo, sid)
    event = SimpleNamespace(
        peer_id=types.PeerChannel(123),
        date=datetime.fromisoformat(rows[-1]["sent_at"]),
        action=types.MessageActionPinMessage(),
        ttl_period=None,
        noforwards=False,
        media=None,
        reply_to=None,
        id=1,
        message=None,
        edit_date=None,
        sender=None,
    )
    rows[-1] = record(event, peer)
    rows.insert(0, rows[-1] | {"message_id": 10})
    assert rows[-1]["skip"]
    for _ in range(2):
        cat.apply(sid, -1000000000123, cat.plan(sid), rows, True)
        assert repo.store.message(sid, "1")["version"] == version
        with repo.store._db() as db:
            assert not db.execute(
                "select 1 from data_message where mid='10'"
            ).fetchone()
    event.noforwards = True
    rows[-1] = record(event, peer)
    cat.apply(sid, -1000000000123, cat.plan(sid), rows, True)
    with repo.store._db() as db:
        assert not db.execute(
            "select 1 from data_message where sid='news' and mid='1'"
        ).fetchone()


def test_topic_creator_is_its_own_root_and_preserves_verified_dependencies(old_install):
    from datetime import datetime

    from telethon import types

    from assistant.account_sync import Peer, record
    from assistant.migrate_owner import transfer

    repo, policy, items = old_install
    sid = "news"
    peer = Peer(-1000000000123, None, True)
    with repo.store._db(True) as db:
        db.execute(
            "UPDATE data_message SET body='Сообщение без текста',edited=NULL WHERE sid='news' AND mid='9'"
        )
        db.execute(
            "UPDATE study_row SET media=NULL,filename=NULL,reply=NULL WHERE sid='news' AND mid='9'"
        )
    transfer(repo.store, 42, policy, TOPICS)
    cat = home_catalog(Store(repo.store.path), 42)
    cat.publish(items)
    version = repo.store.message(sid, "9")["version"]
    answer = conversations.submit(
        repo, "Что известно про ВКР?", [sid], None, str(uuid4())
    )
    with repo.store._db(True) as db:
        db.execute(
            "insert into conversation_ref values(?,NULL,?,?,0,0)",
            (answer["conversation_id"], sid, version),
        )
    rows = originals(repo, sid)
    assert rows[0]["message_id"] == 9
    event = types.MessageService(
        id=9,
        peer_id=types.PeerChannel(123),
        date=datetime.fromisoformat(rows[0]["sent_at"]),
        action=types.MessageActionTopicCreate(title="ВКР", icon_color=0),
    )
    rows[0] = record(event, peer)
    assert rows[0]["skip"] and rows[0].get("empty_event")
    assert rows[0]["topic_id"] == 9
    for _ in range(2):
        cat.apply(sid, -1000000000123, cat.plan(sid), rows, True)
        assert repo.store.message(sid, "9")["version"] == version
        assert conversations.detail(repo, answer["conversation_id"])["turn_count"] == 1
    cat.apply(sid, -1000000000123, cat.plan(sid), rows[1:], True)
    assert not conversations.listing(repo)
