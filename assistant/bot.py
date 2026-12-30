"""One owner, one private Bot API conversation. No user-session credentials."""

import logging
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from threading import Event, Thread
from urllib.parse import urlsplit

import httpx

from . import digests
from ._db import database
from .config import Config
from .settings import SettingsRepo
from .store import Store
from .telegram_markup import Formatted

logger = logging.getLogger(__name__)
TYPING_INTERVAL = 4
HELP = (
    "Сова (Sova)\n\n"
    "Аккаунт подключается отдельно по QR на доверенном устройстве. "
    "Не присылайте QR, коды, пароли и файлы сессии.\n\n"
    "Откройте Mini App кнопкой «Открыть Сову» и выберите источники. "
    "Задайте вопрос прямо здесь и уточняйте его следующими сообщениями. "
    "Переписка остаётся в Telegram. У Mini App отдельная история диалогов и поиск по словам.\n\n"
    "По умолчанию сюда придёт только уведомление о дайджесте. "
    "Выпуск откроется в Mini App по кнопке «Открыть выпуски». "
    "Для текста в чате выберите его в расписании. Нужны права на доставку.\n\n"
    "/new — начать новый диалог только в боте\n/status — состояние дайджестов\n/help — помощь"
)
START = (
    HELP
    + "\n\nПопробовать Сову без доступа к переписке можно в отдельной локальной демоверсии."
)


def _ask(*args, **kwargs):
    from .answers import ask

    return ask(*args, **kwargs)


def _reset(repo):
    from .answers import reset_bot

    reset_bot(repo)


def offset(repo):
    with database(repo.store.path, write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS bot_offset (id INTEGER PRIMARY KEY, next_update INTEGER)"
        )
        db.execute("INSERT OR IGNORE INTO bot_offset VALUES(1,0)")
        return db.execute("SELECT next_update FROM bot_offset").fetchone()[0]


def _claim(repo, n):
    if type(n) is not int or not 0 <= n < 2**63 - 1 or n < offset(repo):
        return False
    with database(repo.store.path, write=True) as db:
        if getattr(repo.config, "installation", None):
            from .home_schedule import bound

            try:
                if not bound(db, repo):
                    return False
            except PermissionError:
                return False
        return bool(
            db.execute(
                "UPDATE bot_offset SET next_update=? WHERE id=1 AND next_update<=?",
                (n + 1, n),
            ).rowcount
        )


def handle(repo, update, send, *, typing=nullcontext, draft=None):
    if repo.config.demo or not _claim(repo, update.get("update_id")):
        return
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    owner = repo.config.owner_id
    if (
        chat.get("type") != "private"
        or str(chat.get("id")) != owner
        or str(sender.get("id")) != owner
        or sender.get("is_bot")
        or msg.get("business_connection_id")
    ):
        return
    if not isinstance(msg.get("text"), str):
        return
    text = msg["text"].strip()
    if not text:
        return
    command = text.split()[0].split("@")[0]
    home = repo.config.bot_mode == "home"
    local_help = None
    if home:
        from .home_bot import guide, local_command

        if local_command(repo, command, send):
            return
        local_help = guide(repo)
    if repo.config.bot_mode == "setup":
        if command == "/start":
            send(
                "Сова на связи 🦉\n\n"
                "Ваш аккаунт привязан. Mini App готовится к запуску. "
                "Чаты ещё не подключены.\n\n/status — проверить подключение"
            )
            # Keep a single receipt, without the update, chat ID or pairing code.
            with database(repo.store.path, write=True) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS bot_setup_ack "
                    "(id INTEGER PRIMARY KEY CHECK(id=1))"
                )
                db.execute("INSERT OR IGNORE INTO bot_setup_ack VALUES (1)")
        elif command == "/status":
            send(
                "Сова на связи. Аккаунт привязан.\n"
                "Mini App ожидает запуска.\nИсточники и дайджесты выключены."
            )
        else:
            send(
                "Сова пока в режиме настройки. Вопросы по чатам будут доступны "
                "после подключения источников.\n\n/status — проверить подключение"
            )
        return
    in_study = repo.config.bot_mode in ("study", "study_app")
    if in_study and (
        command == "/connect"
        or (command == "/start" and text.partition(" ")[2] == "connect")
    ):
        if msg.get("forward_origin") or msg.get("forward_date") or msg.get("via_bot"):
            return
        from .account_catalog import snapshot

        account = snapshot(repo.store)
        if not account or not repo.store.connected():
            send("Сейчас подключение недоступно. Проверьте /status.")
        elif account["linked"]:
            send(
                "Telegram уже подключён. В Сове откройте «Источники» → «Добавить источник». "
                "Можно выбрать несколько чатов сразу.",
                connect=True,
            )
        elif account["status"] == "pairing":
            send(
                "Подтвердите вход в Сову\n\n"
                "Сканируйте код только на своём экране, если сами начали подключение. "
                "Сова получит отдельный сеанс Telegram на сервере.\n\n"
                "Если кнопка не открыла сканер, в Telegram выберите "
                "Настройки → Устройства → Подключить устройство. "
                "Затем вернитесь в Сову и выберите чаты.",
                connect=True,
                scanner=True,
            )
        else:
            send(
                "Откройте в браузере на компьютере страницу подключения вашей Совы. "
                "Нажмите «Показать QR-код». Сканер на телефоне находится в Telegram в разделе «Устройства».\n\n"
                "Подключение даёт серверу доступ к аккаунту. В Сове появится список чатов. "
                "История загрузится только после выбора. Не пересылайте код.",
                connect=True,
            )
        return
    # Both installations read the same native archive. Web login and pairing
    # above are deliberately unavailable to the local notification bot.
    archive_bot = in_study or home
    if archive_bot and command != "/new":
        from .study import control

        try:
            response = control(repo, text, unknown_command=local_help)
        except (ValueError, KeyError, PermissionError):
            response = "Архив сейчас недоступен. Проверьте /status."
        if response is not None:
            send(response)
            return
    if command == "/new":
        _reset(repo)
        send("Начинаем новый диалог в боте. История Mini App не изменилась.")
    elif command == "/start":
        send(START)
    elif command == "/status":
        send(digests.status(repo))
    elif text.startswith("/") and not archive_bot:
        send(HELP)
    elif len(text) > 4000:
        send("Сократите вопрос до 4000 символов.")
    else:
        try:
            options = {}
            with typing(), ThreadPoolExecutor(max_workers=1) as pool:
                if draft and repo.config.study_proxy:
                    draft_id = 1 + secrets.randbelow(2**31 - 1)
                    last = None
                    after = 0

                    def progress(value):
                        nonlocal last, after
                        if time.monotonic() < after or (
                            last and (not last.done() or last.exception())
                        ):
                            return
                        # Only one draft call can be in flight. Drop intervening
                        # frames. Wait for it before sending the final answer.
                        if value["sources"] and not repo.store.evidence_valid(
                            value["sources"], "deliver"
                        ):
                            raise PermissionError
                        last = pool.submit(draft, draft_id, value)
                        after = time.monotonic() + 0.85

                    options["on_progress"] = progress
                answer = _ask(repo, text, source_ids=None, delivery=True, **options)
            rows = answer["sources"]
            if answer["mode"] == "demo" or (
                rows and not repo.store.evidence_valid(rows, "deliver")
            ):
                raise PermissionError
            responses = digests.direct_messages(answer)
        except (ValueError, KeyError, PermissionError):
            target = "Сове на компьютере" if home else "Mini App"
            send(
                f"Ответ недоступен. Проверьте разрешения и попробуйте поиск в {target}."
            )
            return
        message_id = msg.get("message_id")
        for i, response in enumerate(responses):
            if rows and not repo.store.evidence_valid(rows, "deliver"):
                return
            if i == 0 and type(message_id) is int and message_id > 0:
                send(response, reply_to=message_id)
            else:
                send(response)


class _UnsupportedFormat(digests.Rejected):
    """A definitive rejection of the format permits a single classic send."""


class _InvalidButton(digests.Rejected):
    """Only an explicit Bot API button rejection is safe to retry without it."""


class Telegram:
    def __init__(self, config, client):
        if config.demo or not config.bot_token or config.home_key:
            raise PermissionError
        if config.bot_mode != "home":
            config.api_origin()
        self._config = config
        self._client = client
        self._typing_thread = None
        self._clock_after = 0.0
        # HTTPX info records include the request URL, which contains a bot token.
        logging.getLogger("httpx").addFilter(_redact)

    def call(self, method, **payload):
        try:
            response = self._client.post(
                f"https://api.telegram.org/bot{self._config.bot_token}/{method}",
                json=payload,
                timeout=1
                if method in ("sendChatAction", "sendRichMessageDraft")
                else 25,
                follow_redirects=False,
            )
            result = response.json()
            if response.is_success and result["ok"] is True:
                if method == "getUpdates" and time.monotonic() >= self._clock_after:
                    from .auth import record_telegram_clock

                    record_telegram_clock(
                        self._config.db_path, response.headers.get("date")
                    )
                    self._clock_after = time.monotonic() + 30
                return result["result"]
            if (
                method == "sendMessage"
                and result.get("ok") is False
                and response.status_code == 400
                and "BUTTON_URL_INVALID" in str(result.get("description", ""))
            ):
                raise _InvalidButton
            if (
                method == "sendRichMessage"
                and result.get("ok") is False
                and response.status_code in (400, 404)
            ):
                raise _UnsupportedFormat
            if result.get("ok") is False and response.status_code in (
                400,
                401,
                403,
                429,
            ):
                raise digests.Rejected()
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise digests.Rejected() from None
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ):
            pass
        raise RuntimeError("Не удалось подтвердить ответ Telegram")

    @contextmanager
    def typing(self):
        # Polling is serial. Skip a new indicator if the previous HTTP call is still in flight.
        if self._typing_thread is not None and self._typing_thread.is_alive():
            yield
            return
        stop = Event()

        def pulse():
            while not stop.is_set():
                try:
                    self.call(
                        "sendChatAction", chat_id=self._config.owner_id, action="typing"
                    )
                except (RuntimeError, digests.Rejected):
                    pass
                if stop.wait(TYPING_INTERVAL):
                    break

        thread = Thread(target=pulse, daemon=True)
        self._typing_thread = thread
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=0.1)

    def draft(self, draft_id, answer):
        from .telegram_markup import format_answer

        message = format_answer(answer["text"], answer["sources"], force=True)
        if message:
            self.call(
                "sendRichMessageDraft",
                chat_id=self._config.owner_id,
                draft_id=draft_id,
                rich_message={"html": message.rich_html, "skip_entity_detection": True},
            )

    def send_release(self, text):
        self.send(text, history=True)

    def send(self, text, *, history=False, reply_to=None, connect=False, scanner=False):
        destination = self._config.webapp_url
        if self._config.bot_mode == "home":
            from .home_site import origin

            destination = origin(self._config.installation)
        has_app = bool(destination)
        url = urlsplit(destination)
        name = "Открыть Сову"
        if history:
            name, destination = (
                "Открыть выпуски",
                url._replace(query="view=history").geturl(),
            )
        elif connect:
            name, destination = (
                "Открыть источники",
                url._replace(query="view=connect").geturl(),
            )
        extra = {}
        if isinstance(text, digests.LinkedText):
            extra["entities"] = text.entities
        keys = []
        if scanner:
            keys.append(
                [
                    {
                        "text": "Открыть сканер Telegram",
                        "url": "tg://settings/devices/link-desktop",
                    }
                ]
            )
        if self._config.bot_mode in ("normal", "study_app") or (
            self._config.bot_mode == "home" and has_app
        ):
            button = {"text": name, "web_app": {"url": destination}}
            if self._config.bot_mode == "home":
                icon = "🗞" if history else "💬" if connect else "🦉"
                button.update(style="primary", text=f"{icon}  {name}")
            keys.append([button])
        if keys:
            extra["reply_markup"] = {"inline_keyboard": keys}
        if reply_to is not None:
            extra["reply_parameters"] = {
                "message_id": reply_to,
                "allow_sending_without_reply": True,
            }
        payload = dict(
            chat_id=self._config.owner_id,
            text=text,
            link_preview_options={"is_disabled": True},
            **extra,
        )
        try:
            if isinstance(text, Formatted):
                try:
                    result = self.call(
                        "sendRichMessage",
                        chat_id=self._config.owner_id,
                        rich_message={
                            "html": text.rich_html,
                            "skip_entity_detection": True,
                        },
                        **extra,
                    )
                except _UnsupportedFormat:
                    result = self.call(
                        "sendMessage",
                        **{**payload, "text": text.classic_html, "parse_mode": "HTML"},
                    )
            else:
                result = self.call("sendMessage", **payload)
        except _InvalidButton:
            if not scanner:
                raise
            if keys[1:]:
                payload["reply_markup"] = {"inline_keyboard": keys[1:]}
            else:
                del payload["reply_markup"]
            result = self.call("sendMessage", **payload)
        if not isinstance(result, dict) or type(result.get("message_id")) is not int:
            raise RuntimeError("Telegram не подтвердил отправку")


def _redact(record):
    return "api.telegram.org" not in record.getMessage()


def poll(repo, api):
    updates = api.call(
        "getUpdates", offset=offset(repo), timeout=10, allowed_updates=["message"]
    )
    for update in updates:
        handle(
            repo, update, api.send, typing=api.typing, draft=getattr(api, "draft", None)
        )


def main():
    config = Config.from_env()
    config.api_origin()
    repo = SettingsRepo(Store(config.db_path), config)
    with httpx.Client(trust_env=False) as client:
        api = Telegram(config, client)
        serve(repo, api)


def serve(repo, api):
    """One bounded scheduler task at a time, independent of long polling."""
    with ThreadPoolExecutor(max_workers=1) as executor:
        active = None
        while True:
            try:
                poll(repo, api)
            except (
                RuntimeError,
                digests.Rejected,
                sqlite3.Error,
                ValueError,
                PermissionError,
            ):
                logger.warning("Не удалось обработать обновление Telegram")
                time.sleep(5)
            if repo.config.bot_mode == "setup":
                continue
            if repo.config.bot_mode == "home":
                from .home_bot import availability

                if availability(repo.store) != "ready":
                    continue
            if active is not None and not active.done():
                continue
            try:
                if active is not None:
                    active.result()
            except (RuntimeError, sqlite3.Error, ValueError):
                logger.warning("Не удалось проверить расписания")
            if getattr(repo.config, "installation", None):
                from .home_schedule import flush

                active = executor.submit(flush, repo, api.send_release)
            else:
                active = executor.submit(digests.tick, repo, api.send_release)


if __name__ == "__main__":
    main()
