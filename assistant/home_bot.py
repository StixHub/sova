"""Optional owner bot. No account login exchange or Telegram session mount."""

import os
import re
import time
from functools import lru_cache
from pathlib import Path

import httpx

from . import bot
from .config import Config
from .home_reader import check_installation
from .settings import SettingsRepo
from .store import Store
from .study import COMMAND_HELP

GUIDE = (
    "Откройте на своём компьютере Сова.html в браузере. "
    "Там можно подключить аккаунт, выбрать чаты, настроить расписание и читать выпуски. "
    "Никому не пересылайте пароль, коды и QR.\n\n"
    "В этом чате можно задавать вопросы по выбранным источникам. "
    "История на компьютере ведётся отдельно.\n\n"
    + COMMAND_HELP
    + "\n/source — исходный код и лицензия"
)


def repository(path, owner, token, *, writer_url="", installation=None):
    if not re.fullmatch(r"[1-9][0-9]{4,15}:[A-Za-z0-9_-]{30,128}", token):
        raise ValueError
    store = Store(path)
    check_installation(store, owner)
    cfg = Config(
        path,
        False,
        owner_id=str(owner),
        bot_token=token,
        bot_mode="home",
        study_proxy=writer_url,
        installation=installation,
    )
    return SettingsRepo(store, cfg)


def availability(store):
    with store._db() as db:
        row = db.execute(
            "SELECT started FROM home_bot WHERE observed BETWEEN ? AND ?",
            (int(time.time()) - 60, int(time.time()) + 1),
        ).fetchone()
        return ("ready" if row[0] else "start") if row else "off"


def guide(repo):
    options = repo.config.installation
    if not options:
        return GUIDE
    from .home_site import origin

    return _menu(bool(origin(options)), bool(options.model and options.model.questions))


@lru_cache(maxsize=4)
def _menu(has_app, questions):
    from .telegram_markup import format_answer

    entry = (
        "Нажмите «Открыть Сову», чтобы выбрать чаты, настроить дайджесты и читать выпуски."
        if has_app
        else "Выбрать чаты и читать выпуски можно в браузере. Запустите скрипт Совы с командой open."
    )
    model = (
        "Задайте вопрос прямо здесь. Например, «О чём мы договорились вчера?»"
        if questions
        else "Поиск по словам уже доступен. Для ответов на вопросы подключите модель и разрешите ответы в настройках."
    )
    return format_answer(
        f"🦉 **Моя Сова**\n\n{entry}\n\n{model}\n\n"
        "🔎 **Поиск по чатам**\n/search слова — найти сообщения\n"
        "/recent — последние сообщения\n/files тема — найти файлы\n\n"
        "📝 **Личные отметки**\n/me — мои отметки\n"
        "/remember текст — сохранить заметку\n/done фраза — отметить выполненное\n"
        "/forget номер — удалить отметку\n\n"
        "/new — начать диалог заново\n/status — подключение и расписание\n"
        "/source — исходный код и лицензия\n\n"
        "_История в приложении ведётся отдельно. Для входа и смены ключей откройте Сову на компьютере. Никому не пересылайте пароль, коды и QR._",
        [],
        force=True,
    )


def local_command(repo, command, send):
    if command == "/start":
        with repo.store._db(True) as db:
            db.execute(
                "UPDATE home_bot SET started=1 WHERE bot=?",
                (int(repo.config.bot_token.split(":")[0]),),
            )
    if command in ("/start", "/connect", "/help"):
        send(guide(repo))
    elif command == "/source":
        source = os.getenv("SOVA_SOURCE_URL") or "https://github.com/StixHub/sova"
        send(
            f"Исходный код Совы\n{source}\n\n"
            "© 2026 Stix и авторы Совы. Программу можно изменять и распространять "
            "на условиях GNU AGPLv3. Сова поставляется без гарантий.\n"
            "https://www.gnu.org/licenses/agpl-3.0.txt"
        )
    elif command == "/new":
        bot._reset(repo)
        send("Начинаем новый диалог в боте. История в приложении сохранена.")
    else:
        return False
    return True


class Notifications(bot.Telegram):
    def call(self, method, **payload):
        if options := getattr(self._config, "installation", None):
            from .local_settings import read_options

            if (
                not options.bot
                or options.bot.id != self.identity
                or os.getenv("SOVA_CONFIG_REVISION")
                and read_options() != options
            ):
                raise PermissionError
        result = super().call(method, **payload)
        if method == "getUpdates":
            with self.store._db(True) as db:
                if not db.execute(
                    "UPDATE home_bot SET observed=? WHERE bot=?",
                    (int(time.time()), self.identity),
                ).rowcount:
                    raise PermissionError
        return result

    def send_release(self, text):
        if availability(self.store) != "ready":
            raise bot.digests.Rejected()
        if text == "Готов новый дайджест. Откройте Mini App.":
            text = "Готов новый дайджест. Откройте «Историю выпусков» в Сове."
        if text.endswith("Полный выпуск и источники — в Mini App."):
            text = text.removesuffix("в Mini App.") + "в Сове."
        return self.send(text, history=True)


def connect(repo, client):
    api = Notifications(repo.config, client)
    api.store = repo.store
    api.identity = int(repo.config.bot_token.split(":")[0])
    me = api.call("getMe")
    hook = api.call("getWebhookInfo")
    if (
        me.get("is_bot") is not True
        or me.get("id") != api.identity
        or hook.get("url") != ""
    ):
        raise PermissionError
    with api.store._db(True) as db:
        old = db.execute("SELECT bot FROM home_bot").fetchone()
        if old and old[0] != api.identity:
            raise PermissionError
        db.execute(
            """INSERT INTO home_bot(id,bot,observed) VALUES(1,?,?)
                  ON CONFLICT(id) DO UPDATE SET observed=excluded.observed""",
            (api.identity, int(time.time())),
        )
    return api


def main():
    try:
        os.umask(0o077)
        repo = repository(
            "/db/assistant.sqlite3",
            int(os.environ["ASSISTANT_OWNER_ID"]),
            Path("/bot-key").read_text().strip(),
            writer_url=os.getenv("ASSISTANT_STUDY_PROXY", ""),
        )
        with httpx.Client(trust_env=False) as client:
            service = connect(repo, client)
            bot.serve(repo, service)
    except (Exception, KeyboardInterrupt):  # noqa: BLE001
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
