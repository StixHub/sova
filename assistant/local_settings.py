"""Versioned, per-role settings for a one-owner installation.

Only setup has write access. Other processes see the public manifest and at
most their own secret directory. A single atomic rename commits an update.
"""

import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .study_writer import endpoint, model_options

ROOT = Path("/settings")
Version = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class AppInput(Strict):
    api_id: str = Field(pattern=r"^[1-9][0-9]{0,9}$")
    api_hash: str = Field(pattern="^[0-9a-fA-F]{32}$", repr=False)
    timezone: str = Field(max_length=80)

    @model_validator(mode="after")
    def check(self):
        if int(self.api_id) >= 2**31:
            raise ValueError
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError from None
        return self


class Model(Strict):
    url: str = Field(max_length=300)
    name: str
    effort: str
    questions: bool
    digests: bool
    background: Literal["off", "new", "all"]
    daily: int = Field(ge=1, le=10000)
    background_daily: int = Field(ge=1, le=10000)

    @model_validator(mode="after")
    def check(self):
        model_options(
            {"ASSISTANT_STUDY_MODEL": self.name, "ASSISTANT_STUDY_EFFORT": self.effort}
        )
        if endpoint(self.url) != self.url or not self.url.isascii():
            raise ValueError
        if self.background != "off" and self.background_daily > self.daily:
            raise ValueError
        return self


class ModelInput(Model):
    key: str = Field(max_length=768, repr=False)
    reuse_key: bool = False

    @model_validator(mode="after")
    def validate_key(self):
        if self.reuse_key and self.key:
            raise ValueError
        if self.key and not re.fullmatch(r"[!-~]+", self.key):
            raise ValueError
        if (
            not self.key
            and not self.reuse_key
            and not self.url.startswith("http://host.docker.internal:")
        ):
            raise ValueError
        return self


class ActiveModel(Model):
    secret: Version
    # The moment the owner opted into future messages. Source message time
    # rather than arrival order prevents a historical backfill being sent.
    since: str | None = None


class Bot(Strict):
    id: int = Field(ge=1, lt=10**16)
    username: str = Field(pattern=r"^[a-zA-Z0-9_]{3,32}$")
    secret: Version


class Options(Strict):
    version: Literal[1] = 1
    revision: Version = "0" * 32
    app: Version | None = None
    timezone: str = "UTC"
    step: Literal["telegram", "model", "bot", "ready"] = "telegram"
    model: ActiveModel | None = None
    bot: Bot | None = None

    @property
    def ready(self):
        return self.step == "ready" and self.app is not None

    def summary(self, *, managed: bool = False):
        # A hosted user needs the permissions and quotas, never routing details.
        model = None
        if self.model:
            model = (
                self.model.model_dump(
                    include={
                        "questions",
                        "digests",
                        "background",
                        "since",
                        "daily",
                        "background_daily",
                    }
                )
                if managed
                else self.model.model_dump(exclude={"secret"})
            )
        return {
            "revision": self.revision,
            "step": self.step,
            "telegram": bool(self.app),
            "timezone": self.timezone,
            "model": model,
            "bot": {"username": self.bot.username} if self.bot else None,
        }


def read_options(root=ROOT) -> Options:
    try:
        return Options.model_validate_json(
            (root / "public" / "settings.json").read_bytes()
        )
    except FileNotFoundError:
        return Options()


def atomic(path: Path, data: str):
    """Flush before replacing a live manifest. Do not follow a target symlink."""
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        finally:
            temp.unlink(missing_ok=True)


class Installation:
    """Single writer, serialised by the private site's lock."""

    def __init__(self, root=ROOT):
        self.root = root
        for role in ("telegram", "writer", "bot", "public"):
            path = root / role
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            if (
                path.is_symlink()
                or path.stat().st_mode & 0o077
                or path.stat().st_uid != os.getuid()
            ):
                raise PermissionError
        self.clean(self.current)

    @property
    def current(self):
        return read_options(self.root)

    def clean(self, state):
        for role, keep in (
            ("telegram", state.app),
            ("writer", state.model and state.model.secret),
            ("bot", state.bot and state.bot.secret),
        ):
            for child in (self.root / role).iterdir():
                if child.name != keep and re.fullmatch("[a-f0-9]{32}", child.name):
                    child.unlink(missing_ok=True)

    def save(self, state, *, secret=None, **changes):
        old = self.current
        if old != state:
            raise ValueError
        new = Options.model_validate(
            {**old.model_dump(), **changes, "revision": uuid4().hex}
        )
        try:
            if secret:
                role, name, data = secret
                atomic(self.root / role / name, data)
            atomic(self.root / "public" / "settings.json", new.model_dump_json())
        finally:
            self.clean(self.current)
        return new
