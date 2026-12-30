"""Explicit installation identity for hosted, demo and local services."""

import math
import os
import re
from dataclasses import dataclass, field
from ipaddress import IPv6Address
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .local_settings import Options


@dataclass(frozen=True)
class Config:
    db_path: str | Path
    demo: bool
    owner_id: str = ""
    bot_token: str = field(default="", repr=False)
    webapp_url: str = ""
    model_name: str = ""
    model_url: str = field(default="", repr=False)
    model_key: str = field(default="", repr=False)
    input_usd_per_million: float = 0
    output_usd_per_million: float = 0
    demo_docker: bool = False
    demo_port: int = 8765
    embedding_model: str = ""
    bot_mode: str = "normal"
    study_proxy: str = ""
    # Only the standalone process creates this key, never Config.from_env.
    home_key: str = field(default="", repr=False)

    home_port: int = 8768
    setup_port: int = 0
    installation: "Options | None" = None

    def __post_init__(self):
        if self.setup_port and (
            not self.home_key
            or self.setup_port == self.home_port
            or not 1024 <= self.setup_port <= 65535
            or not 1024 <= self.home_port <= 65535
        ):
            raise ValueError("Проверьте порты установки")
        if self.study_proxy:
            from .study_writer import endpoint

            if self.demo or self.bot_mode == "setup":
                raise ValueError(
                    "Обработка переписки доступна только в личной установке"
                )
            endpoint(self.study_proxy)
        if self.home_key and (
            self.demo
            or self.bot_token
            or self.webapp_url
            or self.bot_mode != "normal"
            or self.model_name
            or self.embedding_model
            or self.model_url
            or self.model_key
            or not re.fullmatch(r"[a-f0-9]{64}", self.home_key)
        ):
            raise ValueError(
                "Локальный кабинет не должен получать ключи бота и моделей"
            )
        if self.bot_mode not in ("normal", "setup", "study", "study_app", "home") or (
            self.demo and self.bot_mode != "normal"
        ):
            raise ValueError("Проверьте режим бота")
        if self.bot_mode == "home" and (not self.bot_token or self.webapp_url):
            raise ValueError("Локальная доставка работает без адреса Mini App")
        if type(self.demo) is not bool or type(self.demo_docker) is not bool:
            raise ValueError("Укажите режим работы")
        if type(self.demo_port) is not int or not 1 <= self.demo_port <= 65535:
            raise ValueError("Проверьте порт демо")
        if self.demo:
            if any(
                (
                    self.owner_id,
                    self.bot_token,
                    self.webapp_url,
                    self.model_url,
                    self.model_key,
                    self.model_name,
                    self.embedding_model,
                    self.input_usd_per_million,
                    self.output_usd_per_million,
                )
            ):
                raise ValueError(
                    "Демо не принимает настройки личного аккаунта или модели"
                )
        else:
            if self.demo_docker or not re.fullmatch(
                r"[1-9][0-9]{0,15}", str(self.owner_id)
            ):
                raise ValueError("Укажите владельца установки")
            object.__setattr__(self, "owner_id", str(self.owner_id))
        for cost in (self.input_usd_per_million, self.output_usd_per_million):
            if not math.isfinite(cost) or cost < 0:
                raise ValueError("Проверьте тариф модели")

    @property
    def mode(self):
        return "demo" if self.demo else "personal"

    @property
    def model_origin(self) -> str | None:
        """Return only a validated HTTP(S) destination, never the configured URL."""
        if not self.model_url or re.search(r"[\\\s\x00-\x1f\x7f]", self.model_url):
            return None
        try:
            url = urlsplit(self.model_url)
            host, port = url.hostname, url.port
            if not host or port == 0 or url.scheme not in ("http", "https"):
                return None
            if url.scheme == "http" and host not in (
                "localhost",
                "127.0.0.1",
                "::1",
                "host.docker.internal",
            ):
                return None
            if ":" in host:
                if "%" in host:
                    return None
                host = f"[{IPv6Address(host)}]"
            elif len(host) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                return None
            authority = url.netloc.rsplit("@", 1)[-1].lower()
            if authority != host + (f":{port}" if port is not None else ""):
                return None
            default = 443 if url.scheme == "https" else 80
            suffix = f":{port}" if port and port != default else ""
            return f"{url.scheme}://{host}{suffix}"
        except ValueError:
            return None

    @property
    def provider_configured(self) -> bool:
        if not self.model_name.strip() or not self.model_origin:
            return False
        url = urlsplit(self.model_url)
        return url.username is None and not url.query and not url.fragment

    def api_origin(self):
        if self.home_key:
            return f"http://127.0.0.1:{self.home_port}"
        url = urlsplit(self.webapp_url)
        if (
            not self.bot_token.strip()
            or url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or not url.netloc.isascii()
            or re.search(r"[\s\\%]", self.webapp_url)
        ):
            raise ValueError("Для Mini App нужны токен бота и HTTPS-адрес")
        port = f":{url.port}" if url.port and url.port != 443 else ""
        return f"https://{url.hostname}{port}"

    @classmethod
    def from_env(cls):
        def env(name, default=""):
            return os.getenv("ASSISTANT_" + name, default).strip()

        mode = env("MODE")
        if mode == "demo" and any(
            env(k) for k in ("API_ID", "API_HASH", "SESSION_DIR", "APPROVALS")
        ):
            raise ValueError("Для демо отключите сборщик")
        if mode not in ("demo", "personal") or env("DEMO_DOCKER", "0") not in (
            "0",
            "1",
        ):
            raise ValueError("Укажите ASSISTANT_MODE: demo или personal")
        port = env("DEMO_PORT", "8765")
        if not re.fullmatch("[1-9][0-9]{0,4}", port):
            raise ValueError("Проверьте ASSISTANT_DEMO_PORT")
        return cls(
            demo_port=int(port),
            db_path=env("DB_PATH") or f"data/{mode}/assistant.sqlite3",
            demo=mode == "demo",
            demo_docker=env("DEMO_DOCKER") == "1",
            owner_id=env("OWNER_ID"),
            bot_token=env("BOT_TOKEN"),
            bot_mode=env("BOT_MODE", "normal"),
            webapp_url=env("WEBAPP_URL"),
            # The same Compose stack can start an unpaired setup bot.
            study_proxy="" if env("BOT_MODE") == "setup" else env("STUDY_PROXY"),
            model_name=env("MODEL_NAME"),
            embedding_model=env("EMBEDDING_MODEL"),
            model_key=env("MODEL_KEY"),
            model_url=env("MODEL_URL"),
            input_usd_per_million=float(env("INPUT_USD_PER_MILLION", "0")),
            output_usd_per_million=float(env("OUTPUT_USD_PER_MILLION", "0")),
        )
