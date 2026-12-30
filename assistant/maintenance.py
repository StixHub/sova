"""Networkless, short-lived operations performed by the local launcher.

The command receives only the operation name. Credentials, personal names,
URLs, message contents and upstream errors are excluded from diagnostics.
"""

import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from . import archive_review, home_usage, recovery
from .local_settings import read_options
from .store import _iso, _now

DB = Path("/db/assistant.sqlite3")
VERSION = Path("/app/VERSION")

STEPS = {
    "telegram": "завершите вход в Telegram",
    "model": "выберите модель или пропустите шаг",
    "bot": "добавьте бота или пропустите шаг",
    "ready": "завершена",
}

PHASES = {
    "offline": "нет связи, проверьте сеть и службу reader",
    "idle": "требуется вход",
    "ready": "на связи",
    "loading": "обновляется список чатов",
    "limited": "пауза по ограничению Telegram",
    "revoked": "доступ отозван, войдите заново",
    "pairing": "ожидается подтверждение входа",
}

MODEL = {
    "off": "выключен",
    "ready": "готов",
    "offline": "проверьте службу writer",
    "provider_auth": "проверьте ключ в настройках",
    "provider_config": "проверьте адрес API и модель",
    "provider_error": "проверьте провайдера и сеть",
    "priority": "последний запрос оставлен для чата",
    "rate_limit": "пауза между запросами",
    "daily_limit": "исчерпан лимит до 00:00 UTC",
    "background_limit": "исчерпан фоновый лимит до 00:00 UTC",
    "provider_limit": "провайдер ограничил частоту",
}


def preflight(path=DB):
    """Allow an unfinished, empty wizard but never adopt an unrelated DB."""
    if path.is_symlink():
        raise recovery.Incompatible()
    if not path.exists():
        return False
    with closing(recovery.readonly(path)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] not in (0, recovery.FORMAT):
            raise recovery.Incompatible()
        names = recovery.tables(db)
        if not names or (
            "local_owner" not in names
            and "home_installation" not in names
            and "data_state" in names
            and db.execute("SELECT demo, connected FROM data_state").fetchall()
            == [(0, 0)]
            and not db.execute("SELECT 1 FROM data_dialog LIMIT 1").fetchone()
            and not db.execute("SELECT 1 FROM study_binding").fetchone()
        ):
            return False
        recovery.validate(db)
    return True


def diagnostic(path=DB, *, options=None):
    ready = preflight(path)
    options = options or read_options()
    print(f"Свободно на диске {recovery.free_space(path.parent) / 1024**3:.1f} ГиБ")
    print("Настройка —", STEPS[options.step])
    if not ready:
        print("Архив ещё не создан")
        if options.ready:
            raise recovery.Incompatible()
        return
    # A heartbeat can remain fresh for nearly a minute after Compose stops.
    # Older launchers do not provide a container health snapshot.
    healthy = os.getenv("SOVA_HEALTHY_SERVICES")

    def available(role):
        return healthy is None or role in healthy.split()

    recovery.check(path, thorough=True)
    print("Целостность архива проверена")
    with closing(recovery.readonly(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        account = db.execute("SELECT * FROM account_state").fetchone()
        status = "idle"
        if account:
            from datetime import timedelta

            expired = account["heartbeat"] < _iso(_now() - timedelta(seconds=45))
            status = "offline" if expired else account["status"]
            if (
                status == "ready"
                and not db.execute(
                    "SELECT 1 FROM account_access WHERE valid_until>?", (_iso(_now()),)
                ).fetchone()
            ):
                status = "offline"
        if options.app and not available("reader"):
            status = "offline"
        print("Telegram —", PHASES.get(status, "проверьте доступ"))
        if status == "limited" and (
            retry := db.execute("SELECT retry_at FROM account_wait").fetchone()
        ):
            print("Следующая попытка", retry[0])
        if (
            "home_recovery" in recovery.tables(db)
            and db.execute("SELECT 1 FROM home_recovery").fetchone()
        ):
            print("Восстановление — ожидается проверка аккаунта")
        sources = [
            {"id": s, "loaded": n}
            for s, n in db.execute(
                """SELECT d.sid,count(m.seq) FROM data_dialog d LEFT JOIN data_message m ON m.sid=d.sid
               WHERE d.selection IS NOT NULL GROUP BY d.sid"""
            )
        ]
        print(
            f"Выбрано чатов {len(sources)}, сообщений на диске {sum(s['loaded'] for s in sources)}"
        )
        if options.bot:
            bot = db.execute(
                "SELECT started,observed FROM home_bot WHERE bot=?", (options.bot.id,)
            ).fetchone()
            status = (
                "нет связи, проверьте настройки"
                if not available("bot") or not bot or not 0 <= time.time() - bot[1] < 60
                else ("на связи" if bot[0] else "отправьте боту /start")
            )
            print("Бот —", status)
        else:
            print("Бот — не подключён")
        if options.ready:
            scheduler = available("jobs") and home_usage.alive(
                path.with_name("scheduler.live"), options.revision
            )
            print("Планировщик —", "работает" if scheduler else "проверьте службу jobs")
        if options.model:
            stats = home_usage.status(options)
            if not available("writer"):
                stats.update(status="offline", review_status="offline")
            print(
                "Доступ к модели —", MODEL.get(stats["status"], "проверьте настройки")
            )
            if "used" in stats:
                print(f"Запросов за сутки по UTC {stats['used']} из {stats['limit']}")
            archive_review.progress(db, sources, options.model)
            n = sum(s.get("background", {}).get("queued", 0) for s in sources)
            state = MODEL.get(stats["review_status"], "проверьте настройки")
            if not home_usage.allows(options.model, "review"):
                state = MODEL["off"]
            elif not options.ready:
                state = "завершите настройку"
            elif not available("jobs") or not home_usage.alive(
                path.with_name("review.live"), options.revision
            ):
                state = "проверьте службу jobs"
            print(f"Фоновый разбор — {state}, в очереди {n}")
        else:
            print("Модель — не подключена, доступен локальный поиск")


def run(command):
    if command == "check":
        recovery.space(DB.parent, 0)
        bound = preflight()
        if read_options().ready and not bound:
            raise recovery.Incompatible()
    elif command == "miniapp":
        from .home_site import binding

        try:
            print(binding(read_options(), os.environ.get("SOVA_MINIAPP_URL", "")))
        except ValueError:
            raise SystemExit(
                "Сначала подключите бота. Укажите адрес вида https://mini.example.org без пути и порта."
            ) from None
    elif command == "expire-mobile":
        if preflight():
            with closing(sqlite3.connect(DB)) as db, db:
                if {"browser_sessions", "mini_sessions"} <= recovery.tables(db):
                    db.execute(
                        "DELETE FROM mini_sessions WHERE digest NOT IN (SELECT digest FROM browser_sessions)"
                    )
    elif command == "doctor":
        print("Сова", VERSION.read_text().strip())
        diagnostic()
        if os.getenv("SOVA_MINIAPP"):
            from .home_site import origin

            print(
                "Mini App —",
                "настроено, проверьте HTTPS отдельно"
                if origin(read_options())
                else "бот изменился, повторите настройку",
            )
    elif command in ("backup", "before-update"):
        if not preflight():
            if command == "before-update":
                print("Установка пока без архива")
                return
            raise SystemExit("Архив ещё не создан. Завершите вход в Telegram.")
        path = recovery.backup(
            DB,
            Path("/copies"),
            Path("/recovery/owner.agekey"),
            staging=Path("/scratch"),
        )
        print("Сохранена копия", path.name)
    elif command == "restore":
        recovery.restore(Path("/input/archive.age"), Path("/input/key"), DB)
    elif command == "migrate":
        owner = Path("/legacy/owner").read_text().strip()
        if not owner.isdecimal() or len(owner) > 16:
            raise recovery.Invalid()
        recovery.migrate(Path("/legacy/db/assistant.sqlite3"), int(owner), DB)
    else:
        raise ValueError


def main():
    os.umask(0o077)
    try:
        run(sys.argv[1])
        return 0
    except recovery.NotEnoughSpace:
        print(
            "Недостаточно места для безопасной записи. Освободите место и повторите.",
            file=sys.stderr,
        )
    except recovery.Incompatible:
        print(
            "Проверьте версию архива и соответствие установки. Нужен совместимый выпуск Совы.",
            file=sys.stderr,
        )
    except FileExistsError:
        print(
            "Уже есть данные. Выберите новый отдельный каталог SOVA_ROOT.",
            file=sys.stderr,
        )
    except recovery.Invalid:
        print(
            "Нужны архив владельца и его ключ с правами 600. Проверьте копию.",
            file=sys.stderr,
        )
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError):
        print(
            "Не удалось проверить данные. Проверьте свободное место, права и состояние файлов.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
