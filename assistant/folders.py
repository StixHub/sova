"""Owner-only chat organization. Membership never confers access to content."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI
from pydantic import Field

from . import lifecycle
from ._db import database
from .settings import Id, Ids, Input, SettingsRepo

Title = Annotated[str, Field(min_length=1, max_length=64)]
Version = Annotated[str, Field(min_length=1, max_length=128)]


class Membership(Input):
    title: Title
    source_ids: Ids
    selection_versions: dict[Id, Version] = Field(max_length=500)


class Edit(Membership):
    version: Version


class Delete(Input):
    version: Version


def snapshot(repo: SettingsRepo) -> list[dict]:
    with database(repo.store.path) as db:
        # A settings-only database can exist before Store installs the schema.
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='data_folder'"
        ).fetchone():
            return []
        folders = {}
        for fid, title, version, sid in db.execute(
            """SELECT f.id,f.title,f.version,m.sid FROM data_folder f
               LEFT JOIN data_member m ON f.id=m.folder_id
               ORDER BY f.rowid,m.rowid"""
        ):
            if fid not in folders:
                folders[fid] = {
                    "id": fid,
                    "title": title,
                    "version": version,
                    "source_ids": [],
                }
            if sid is not None:
                folders[fid]["source_ids"].append(sid)
        return list(folders.values())


def _check(db, fid, version):
    row = db.execute("SELECT version FROM data_folder WHERE id=?", (fid,)).fetchone()
    if not row or row[0] != version:
        raise lifecycle.StaleCollection


def _create(db, title):
    fid = uuid4().hex
    db.execute(
        "INSERT INTO data_folder(id,title,version) VALUES(?,?,?)",
        (fid, title, uuid4().hex),
    )
    return fid


def _append(db, fid, ids):
    size = db.execute(
        "SELECT count(*) FROM data_member WHERE folder_id=?", (fid,)
    ).fetchone()[0]
    if size + len(ids) > 500:
        raise ValueError
    db.executemany(
        "INSERT INTO data_member(folder_id,sid) VALUES(?,?)",
        ((fid, sid) for sid in ids),
    )
    db.execute("UPDATE data_folder SET version=? WHERE id=?", (uuid4().hex, fid))


def _validate_members(db, data):
    if set(data.source_ids) != data.selection_versions.keys():
        raise lifecycle.StaleCollection
    for sid in data.source_ids:
        lifecycle.check_generation(db, sid, data.selection_versions[sid])
        if not db.execute(
            "SELECT 1 FROM data_dialog WHERE sid=? AND selection IS NOT NULL", (sid,)
        ).fetchone():
            raise lifecycle.StaleCollection


def mount(app: FastAPI, repo: SettingsRepo):
    from .api import Selection

    class BatchSelection(Selection):
        topic_ids: Ids = Field(default_factory=list)
        since: str = Field(default="", min_length=1)
        label: str = Field(default="", max_length=160)
        context: str = Field(default="", max_length=4000)

    class Batch(Input):
        selections: list[BatchSelection] = Field(min_length=1, max_length=500)
        folder_id: Id | None = None
        folder_version: Version | None = None
        folder_title: Title | None = None

    store = repo.store

    @app.post("/api/sources/batch")
    def batch(data: Batch):
        ids = [row.dialog_id for row in data.selections]
        if (
            len(set(ids)) != len(ids)
            or bool(data.folder_id) != bool(data.folder_version)
            or (data.folder_title and data.folder_id)
        ):
            raise ValueError
        with store._db(write=True) as db:
            fid = data.folder_id
            if fid:
                _check(db, fid, data.folder_version)
            elif data.folder_title:
                fid = _create(db, data.folder_title)
            default = (datetime.now(UTC).date() - timedelta(days=30)).isoformat()
            for row in data.selections:
                fields = row.model_dump(exclude={"selection_version"})
                if "since" not in row.model_fields_set:
                    del fields["since"]
                store._select(
                    db,
                    fields,
                    generation=row.viewed_version(),
                    new_only=True,
                    default_since=default,
                )
            if fid:
                _append(db, fid, ids)
        return {"ok": True}

    @app.post("/api/folders")
    def create(data: Membership):
        with store._db(write=True) as db:
            _validate_members(db, data)
            _append(db, _create(db, data.title), data.source_ids)
        return {"ok": True}

    @app.post("/api/folders/{folder_id}")
    def edit(folder_id: Id, data: Edit):
        with store._db(write=True) as db:
            _check(db, folder_id, data.version)
            _validate_members(db, data)
            db.execute(
                "UPDATE data_folder SET title=? WHERE id=?", (data.title, folder_id)
            )
            db.execute("DELETE FROM data_member WHERE folder_id=?", (folder_id,))
            _append(db, folder_id, data.source_ids)
        return {"ok": True}

    @app.post("/api/folders/{folder_id}/delete")
    def delete(folder_id: Id, data: Delete):
        with store._db(write=True) as db:
            _check(db, folder_id, data.version)
            db.execute("DELETE FROM data_folder WHERE id=?", (folder_id,))
        return {"ok": True}
