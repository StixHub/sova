"""Owner settings and schedules. Consumers must also check live rights for each read."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import lifecycle
from . import store as storage
from ._db import database
from .config import Config

Id = Annotated[str, Field(pattern=r"^[^/\s?#\x00-\x1f]{1,128}$")]
Ids = Annotated[list[Id], Field(max_length=500)]
Title = Annotated[str, Field(min_length=1, max_length=160)]


class Input(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )

    @field_validator("days", "topic_ids", "source_ids", check_fields=False)
    @classmethod
    def unique(cls, v):
        if len(set(v)) != len(v):
            raise ValueError
        return v


class Preferences(Input):
    model_enabled: bool
    semantic_enabled: bool
    model_name: str
    retention_days: int = Field(ge=1, le=36500)
    daily_budget_usd: float = Field(ge=0, le=1_000_000)


class ScopedInput(Input):
    # This precondition belongs to the request, never to a stored schedule.
    selection_versions: (
        dict[Id, Annotated[str, Field(min_length=1, max_length=128)]] | None
    ) = Field(default=None, max_length=500, exclude=True)

    @field_validator("selection_versions", mode="before")
    @classmethod
    def explicit_versions(cls, value):
        # Omission is the legacy contract. Never treat a supplied null as omission
        # or collapse different JSON keys via Input's whitespace normalization.
        if not isinstance(value, dict) or any(
            not isinstance(k, str) or k != k.strip() for k in value
        ):
            raise ValueError
        return value


def check_selection_versions(db, source_ids, versions):
    if versions is None:
        return
    if versions.keys() != set(source_ids):
        raise ValueError
    for sid in source_ids:
        lifecycle.check_generation(db, sid, versions[sid])


class DigestInput(ScopedInput):
    title: Title
    source_ids: Ids = Field(min_length=1)
    days: list[Annotated[int, Field(ge=1, le=7)]] = Field(min_length=1, max_length=7)
    time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    timezone: str = Field(max_length=100)
    prompt: str = Field(max_length=4000)
    delivery: Literal["notice", "text", "local"]
    enabled: bool

    @field_validator("timezone")
    @classmethod
    def iana(cls, v):
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, OSError):
            raise ValueError from None
        return v


class Scope(Input):
    source_id: Id
    topic_ids: Ids


class GrantInput(Input):
    label: Title
    scopes: list[Scope] = Field(min_length=1, max_length=100)


class SettingsChanged(ValueError):
    """A newer owner form has committed since this form opened."""


class ProviderChanged(ValueError):
    """The owner must review the currently installed provider before saving."""


class DigestPermissionError(PermissionError):
    """Safe explanation of a permanent schedule restriction."""


class SettingsRepo:
    def __init__(self, store, config: Config, *, authoritative: bool = False):
        self._authoritative = authoritative
        self.model_config_version = None
        if authoritative and not config.demo:
            config.api_origin()
        if (
            store.demo != config.demo
            or Path(store.path).resolve() != Path(config.db_path).resolve()
        ):
            raise PermissionError
        # Bind through the collector's public database adapter even if the API
        # starts first. No Telegram feed, user session or credentials are loaded.
        self._collector = None
        if not config.demo:
            from .collector import Collector

            self._collector = Collector(store, None, {})
            self._collector.bind_owner(config.owner_id)
        self.store, self.config = store, config
        self._model = "Демо" if config.demo else config.model_name
        self._provider = hashlib.sha256(
            json.dumps(
                [
                    self._model,
                    config.embedding_model or self._model,
                    config.model_url,
                    config.input_usd_per_million,
                    config.output_usd_per_million,
                ]
            ).encode()
        ).hexdigest()
        with database(store.path, write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS mini_install (id INTEGER PRIMARY KEY,mode TEXT,owner TEXT)"
            )
            identity = (config.mode, config.owner_id)
            db.execute("INSERT OR IGNORE INTO mini_install VALUES (1,?,?)", identity)
            if (
                db.execute("SELECT mode,owner FROM mini_install WHERE id=1").fetchone()
                != identity
            ):
                raise PermissionError
            if db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='conversation'"
            ).fetchone():
                from .conversations import install_lifecycle

                install_lifecycle(db)
            db.execute(
                "CREATE TABLE IF NOT EXISTS mini_items (kind TEXT,id TEXT,data TEXT, PRIMARY KEY(kind,id))"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS mini_settings_revision(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), version TEXT NOT NULL)""")
            db.execute(
                "INSERT OR IGNORE INTO mini_settings_revision VALUES(1,lower(hex(randomblob(16))))"
            )
            if not config.demo:
                from .embeddings import initialize

                # Schema setup is safe for provider-less consumers. Only the API
                # is authoritative for removal or after it has claimed a database.
                initialize(db, None)
                db.execute("""CREATE TABLE IF NOT EXISTS mini_provider(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    provider TEXT NOT NULL, version TEXT NOT NULL, authoritative INTEGER NOT NULL)""")
                if authoritative or config.provider_configured:
                    self._bind_provider(db)
        if getattr(config, "installation", None):
            from .home_schedule import configure

            configure(self)

    def _bind_provider(self, db):
        current = db.execute(
            "SELECT provider,version,authoritative FROM mini_provider WHERE singleton=1"
        ).fetchone()
        if current and current[2] and not self._authoritative:
            if current[0] == self._provider:
                self.model_config_version = current[1]
            return
        if current and current[0] != self._provider:
            self._rotate_settings(db)
        # A fresh opaque generation also invalidates old approvals after A -> B -> A.
        version = (
            current[1] if current and current[0] == self._provider else uuid4().hex
        )
        db.execute(
            "INSERT OR REPLACE INTO mini_provider VALUES (1,?,?,?)",
            (self._provider, version, self._authoritative),
        )
        if self.config.provider_configured:
            self.model_config_version = version
            db.execute("DELETE FROM ai_vector WHERE provider<>?", (self._provider,))
        else:
            db.execute("DELETE FROM ai_vector")
        db.execute(
            """
            UPDATE mini_items SET data=json_set(data,
                '$.provider', ?, '$.model_name', ?,
                '$.model_enabled', json('false'),
                '$.semantic_enabled', json('false'))
            WHERE kind='settings' AND id='1'
            AND (json_extract(data, '$.provider') IS NOT ? OR NOT ?)
        """,
            (
                self._provider,
                self._model,
                self._provider,
                self.config.provider_configured,
            ),
        )

    @property
    def provider_id(self):
        return self._provider

    def _items(self, kind):
        with database(self.store.path) as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM mini_items WHERE kind=? ORDER BY rowid", (kind,)
                )
            ]

    def _save(self, db, kind, data, existing=None):
        value = data | {"id": existing or uuid4().hex}
        if existing is None:
            db.execute(
                "INSERT INTO mini_items VALUES (?,?,?)",
                (kind, value["id"], json.dumps(value)),
            )
        elif not db.execute(
            "UPDATE mini_items SET data=? WHERE kind=? AND id=?",
            (json.dumps(value), kind, existing),
        ).rowcount:
            raise KeyError
        return value

    def _delete(self, kind, item_id):
        with database(self.store.path, write=True) as db:
            if not db.execute(
                "DELETE FROM mini_items WHERE kind=? AND id=?", (kind, item_id)
            ).rowcount:
                raise KeyError

    @staticmethod
    def _rotate_settings(db):
        db.execute(
            "UPDATE mini_settings_revision SET version=lower(hex(randomblob(16))) WHERE singleton=1"
        )

    def settings(self):
        return self.settings_snapshot()[0]

    def prune(self):
        # A writer can wait behind enrollment or a settings save. Reading the
        # interval first would let it delete history using a superseded limit.
        with self.store._db(write=True) as db:
            row = db.execute(
                "SELECT data FROM mini_items WHERE kind='settings' AND id='1'"
            ).fetchone()
            self.store._prune(db, json.loads(row[0])["retention_days"] if row else 90)

    def settings_snapshot(self) -> tuple[dict, str]:
        # A single statement pairs the form values with the version they describe.
        with database(self.store.path) as db:
            raw, version = db.execute("""
                SELECT i.data, r.version FROM mini_settings_revision r
                LEFT JOIN mini_items i ON i.kind='settings' AND i.id='1'
                WHERE r.singleton=1
            """).fetchone()
        if raw is None:
            return {
                "model_enabled": self.config.demo,
                "semantic_enabled": self.config.demo,
                "model_name": self._model,
                "retention_days": 90,
                "daily_budget_usd": 0.0,
            }, version
        data = json.loads(raw)
        if data.pop("provider") != self._provider:
            data.update(
                model_enabled=False, semantic_enabled=False, model_name=self._model
            )
        return data, version

    def _require_settings_writer(self, db):
        if self.config.demo:
            return None
        current = db.execute(
            "SELECT provider,version,authoritative FROM mini_provider WHERE singleton=1"
        ).fetchone()
        if (
            not current
            or (current[2] and not self._authoritative)
            or (not self._authoritative and not self.config.provider_configured)
        ):
            raise PermissionError
        if current[0] != self._provider:
            raise ProviderChanged
        return current[1]

    def update_settings(
        self,
        data,
        *,
        model_config_version: str | None = None,
        settings_version: str | None = None,
    ):
        value = Preferences.model_validate(data)
        with self.store._db(write=True) as db:
            version = self._require_settings_writer(db)
            if (self._authoritative or settings_version is not None) and not db.execute(
                "SELECT 1 FROM mini_settings_revision WHERE singleton=1 AND version=?",
                (settings_version,),
            ).fetchone():
                raise SettingsChanged
            if value.model_enabled and not self.config.demo:
                if self._authoritative and (
                    model_config_version != version
                    or version != self.model_config_version
                ):
                    raise ProviderChanged
                if not self.config.provider_configured:
                    raise PermissionError
            if value.model_name != self._model or (
                value.semantic_enabled and not value.model_enabled
            ):
                raise ValueError
            self._rotate_settings(db)
            self.store._prune(db, value.retention_days)
            if not self.config.demo:
                if not value.semantic_enabled:
                    db.execute("DELETE FROM ai_vector")
                else:
                    db.execute(
                        "DELETE FROM ai_vector WHERE provider<>?", (self._provider,)
                    )
            db.execute(
                "INSERT OR REPLACE INTO mini_items VALUES ('settings','1',?)",
                (json.dumps(value.model_dump() | {"provider": self._provider}),),
            )
        return value.model_dump()

    def digests(self):
        with self.store._db() as db:
            sources = {
                sid
                for (sid,) in db.execute(
                    "SELECT sid FROM data_dialog WHERE selection IS NOT NULL"
                )
            }
            items = [
                json.loads(raw)
                for (raw,) in db.execute(
                    "SELECT data FROM mini_items WHERE kind='digest' ORDER BY rowid"
                )
            ]
        result = []
        for item in items:
            if sources.issuperset(item["source_ids"]):
                result.append(item)
            else:
                # A mixed schedule must never silently become a subset.
                with database(self.store.path, write=True) as db:
                    db.execute(
                        """DELETE FROM mini_items WHERE kind='digest' AND id=? AND json(data)=json(?)
                            AND EXISTS (SELECT 1 FROM json_each(data,'$.source_ids') x WHERE NOT EXISTS (
                               SELECT 1 FROM data_dialog WHERE sid=x.value AND selection IS NOT NULL))""",
                        (item["id"], json.dumps(item, ensure_ascii=False)),
                    )
        return result

    @staticmethod
    def _source(db, sid, operation):
        # Reuse Store's permission predicate on the caller's transaction.
        # Public Store reads can themselves take a writer lock for expiry cleanup.
        try:
            entry = storage._get(db, sid)
        except KeyError:
            return None
        if storage._online(db) and storage._permit(entry, operation):
            return entry
        return None

    def state_sources(self):
        """One snapshot for loaded counts, access and the standalone work queue."""
        with self.store._db() as db:
            sources = self._permissions(db, self.store._sources(db))
            if options := getattr(self.config, "installation", None):
                from . import archive_review

                archive_review.progress(db, sources, options.model)
            return sources

    def source_permissions(self, sources: list[dict]) -> list[dict]:
        """Expose durable permissions, independent of temporary pause and budget."""
        with self.store._db() as db:
            return self._permissions(db, sources)

    def _permissions(self, db, sources):
        result = []
        direct = {
            s for (s,) in db.execute("SELECT sid FROM account_peer WHERE managed")
        }
        for source in sources:
            entry = self._source(db, source["id"], "read")
            rights = json.loads(entry["rights"]) if entry else {}
            result.append(
                source
                | {
                    "model_allowed": rights.get("model") is True,
                    "delivery_allowed": rights.get("deliver") is True,
                }
                | ({"archive": True} if rights.get("archive") else {})
                | ({"live": True} if rights and source["id"] in direct else {})
            )
        return result

    def _validate_digest(self, db, data, *, preview=False):
        value = DigestInput.model_validate(data)
        options = getattr(self.config, "installation", None)
        if options:
            from .home_schedule import bound

            if not bound(db, self) and value.delivery != "local":
                raise ValueError("Подключите бота или выберите выпуск только в Сове")
        elif value.delivery == "local":
            raise ValueError
        check_selection_versions(db, value.source_ids, value.selection_versions)
        archive = bool(db.execute("SELECT 1 FROM study_binding").fetchone())
        for sid in value.source_ids:
            entry = self._source(db, sid, "read")
            if entry is None:
                raise PermissionError
            # Actual execution still checks live model/delivery permission.
            rights = json.loads(entry["rights"])
            if archive != (rights.get("archive") is True):
                raise DigestPermissionError(
                    "Нельзя смешивать архив и источники модели."
                )
            if (
                not archive
                and (preview or value.enabled)
                and rights.get("model") is not True
            ):
                raise DigestPermissionError(
                    "Для одного из источников запрещена обработка моделью. Исключите его из дайджеста."
                )
            if value.delivery == "text" and rights.get("deliver") is not True:
                raise DigestPermissionError(
                    "Для одного из источников запрещена доставка текста. Выберите уведомление."
                )
        return value.model_dump()

    def validate_digest(self, data):
        with self.store._db() as db:
            return self._validate_digest(db, data, preview=True)

    def save_digest(self, data, digest_id=None):
        with self.store._db(write=True) as db:
            result = self._save(
                db, "digest", self._validate_digest(db, data), digest_id
            )
            if getattr(self.config, "installation", None):
                from .home_schedule import arm

                arm(db, result)
            return result

    def delete_digest(self, digest_id):
        self._delete("digest", digest_id)

    def _scopes(self, db, scopes, *, creating):
        result = []
        for scope in scopes:
            sid = scope["source_id"]
            entry = self._source(db, sid, "mcp")
            if entry is None:
                if creating:
                    raise PermissionError
                continue
            current = json.loads(entry["selection"])["topic_ids"]
            known = storage._topics(json.loads(entry["dialog"]))
            requested = scope["topic_ids"] or current
            allowed = [
                t for t in requested if t in known and storage._permit(entry, "mcp", t)
            ]
            if creating and requested != allowed:
                raise PermissionError
            if allowed or not requested:
                result.append({"source_id": sid, "topic_ids": allowed})
        return result

    def configured_grants(self) -> list[dict]:
        """Owner view. Suspended clients must still be visible and revocable."""
        return self._items("grant")

    def grants(self) -> list[dict]:
        """Effective MCP access only. Store lifecycle owns durable invalidation."""
        result = []
        with self.store._db() as db:
            for row in db.execute(
                "SELECT data FROM mini_items WHERE kind='grant' ORDER BY rowid"
            ):
                item = json.loads(row[0])
                scopes = self._scopes(db, item["scopes"], creating=False)
                if scopes:
                    result.append(item | {"scopes": scopes})
        return result

    def grant(self, data):
        value = GrantInput.model_validate(data).model_dump()
        if len({s["source_id"] for s in value["scopes"]}) != len(value["scopes"]):
            raise ValueError
        with self.store._db(write=True) as db:
            value["scopes"] = self._scopes(db, value["scopes"], creating=True)
            return self._save(db, "grant", value)

    def revoke(self, grant_id):
        self._delete("grant", grant_id)

    def cleanup_cursors(self):
        if self._collector is not None:
            self._collector.cleanup()

    def erase(self):
        with database(self.store.path, write=True) as db:
            # An authenticated owner can still erase after provider replacement.
            if not self._authoritative:
                self._require_settings_writer(db)
            if not self.config.demo:
                db.execute("DELETE FROM ai_vector")
            self._rotate_settings(db)
            db.execute("DELETE FROM mini_items")
