"""Fictional faculty and print studio chats. No Telegram identifiers or external links."""

from datetime import UTC, datetime, timedelta

from .store import Store, _iso

# Hours before the demo was initialized, topic, speaker, message.
_CHATS = {
    "practice": (
        "Производственная практика",
        "group",
        {"reports": "Сроки и отчёты", "documents": "Договоры и подписи"},
        [
            (
                147,
                "reports",
                "Вера Ланская",
                "П-21 и П-22, загрузите отчёты по практике до 20 декабря, 18:00 МСК. В дневнике нужны даты всех выходов.",
            ),
            (
                96,
                "documents",
                "Ника Горина",
                "В договоре указываем полное название организации. Образец лежит в разделе «Практика» в личном кабинете.",
            ),
            (
                51,
                "reports",
                "Миша Ветров",
                "Слышал, что всем продлят срок до 25 декабря. Это пока слух, кто-нибудь уточнял?",
            ),
            (
                19,
                "documents",
                "Лена Барсова",
                "Подойдёт электронная подпись руководителя на последней странице дневника или нужен оригинал?",
            ),
            (
                4,
                "reports",
                "Вера Ланская",
                "Уточнение от кафедры. Для П-21 срок сдачи отчёта по практике перенесли с 20 декабря на 23 декабря 18:00 МСК. Формат прежний — один PDF.",
            ),
            (
                2,
                "reports",
                "Вера Ланская",
                "Для П-22 срок сдачи отчёта по практике без изменений — 20 декабря, 18:00 МСК.",
            ),
        ],
    ),
    "office": (
        "Деканат · Прикладная информатика",
        "channel",
        {},
        [
            (
                121,
                None,
                "Учебный офис",
                "Справки об обучении теперь выдаём в кабинете 204. Возьмите студенческий билет.",
            ),
            (
                37,
                None,
                "Учебный офис",
                "В пятницу приём до 15:00. Заказанные справки можно получить у секретаря.",
            ),
            (
                5,
                None,
                "Учебный офис",
                "Расписание зимней сессии опубликовано в личном кабинете. Проверьте номер своей подгруппы.",
            ),
        ],
    ),
    "lab": (
        "Лаборатория данных",
        "group",
        {"data": "Данные", "seminar": "Семинар"},
        [
            (
                94,
                "data",
                "Саша Речкин",
                "Добавил в папку новый набор измерений. Время в таблице московское.",
            ),
            (
                26,
                "seminar",
                "Ася Вишнёва",
                "В четверг разбираем пропуски в данных. Принесите по примеру из своего проекта.",
            ),
            (
                6,
                "data",
                "Саша Речкин",
                "В третьем столбце поправил единицы измерения, теперь везде секунды.",
            ),
        ],
    ),
    "project": (
        "Команда «Маяк»",
        "group",
        {"design": "Макеты", "demo": "Защита проекта"},
        [
            (
                76,
                "design",
                "Ника Горина",
                "Набросала два варианта карты кампуса. Во втором входы заметнее.",
            ),
            (
                17,
                "design",
                "Тимур Орлов",
                "Берём второй вариант, легенду перенесу под карту.",
            ),
            (
                3,
                "demo",
                "Ника Горина",
                "Репетиция защиты завтра в 16:30, аудитория 312. Кто сможет принести переходник?",
            ),
        ],
    ),
    "library": (
        "Библиотека факультета",
        "channel",
        {},
        [
            (
                111,
                None,
                "Читальный зал",
                "На втором этаже открылись две комнаты для командной работы. Запись у стойки.",
            ),
            (
                15,
                None,
                "Читальный зал",
                "По субботам работаем с 10:00 до 17:00. Учебники можно вернуть через автомат у входа.",
            ),
        ],
    ),
    "course": (
        "Алгоритмы · П-21",
        "group",
        {"work": "Задачи", "exam": "Зачёт"},
        [
            (
                85,
                "work",
                "Лев Соколов",
                "В шестой задаче разрешено использовать очередь с приоритетом.",
            ),
            (
                21,
                "exam",
                "Лев Соколов",
                "Для допуска к зачёту достаточно пяти принятых задач из семи.",
            ),
            (
                1,
                "work",
                "Лена Барсова",
                "Проверила шестую на пустом графе. Не забудьте добавить такой тест.",
            ),
        ],
    ),
}

_STUDIO = {
    "studio-orders": (
        "Студия · Заказы",
        "group",
        {},
        [
            (
                12,
                None,
                "Мила Зорина",
                "Для ярмарки «Север» печатаем серию с маяками на матовой бумаге.",
            ),
            (
                3,
                None,
                "Мила Зорина",
                "Клиент согласовал тираж для «Севера» — 800 открыток, по 200 каждого вида.",
            ),
        ],
    ),
    "studio-team": (
        "Студия · Команда",
        "group",
        {},
        [
            (
                10,
                None,
                "Рома Белкин",
                "Заберу в типографии четыре цветопробы и привезу их в переговорную.",
            ),
            (
                2,
                None,
                "Мила Зорина",
                "Встреча с заказчиком в четверг в 14:30 МСК, в переговорной покажем цветопробы.",
            ),
        ],
    ),
    "studio-budget": (
        "Студия · Бюджет",
        "group",
        {},
        [
            (
                8,
                None,
                "Инга Рощина",
                "На пробную печать потратили 2 400 ₽ из производственного бюджета.",
            ),
            (
                1,
                None,
                "Инга Рощина",
                "Лимит на рекламу ярмарки — 35 000 ₽, из них 10 000 ₽ на городские афиши.",
            ),
        ],
    ),
}
_CHATS.update(_STUDIO)


def seed(store: Store) -> None:
    if not store.demo:
        return
    existing = {dialog["id"] for dialog in store.catalog()}
    # An older installation can predate the selected window. Pin the studio
    # timeline once, independently of the original faculty messages.
    with store._db(True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS demo_studio (id INTEGER PRIMARY KEY, created TEXT)"
        )
        db.execute("""CREATE TRIGGER IF NOT EXISTS demo_studio_reset
            AFTER UPDATE OF created ON data_state BEGIN DELETE FROM demo_studio; END""")
        db.execute(
            "INSERT OR IGNORE INTO demo_studio VALUES(1, ?)", (_iso(datetime.now(UTC)),)
        )
    if not existing:
        store.set_connected(True)
    for sid, (title, kind, topics, _) in (_STUDIO if existing else _CHATS).items():
        if sid in existing:
            continue
        dialog = {
            "id": sid,
            "title": title,
            "kind": kind,
            "topics": [{"id": k, "title": v} for k, v in topics.items()],
            "allowed": True,
            "reason": None,
        }
        store.register(
            dialog,
            rights={
                "collect": True,
                "index": True,
                "model": True,
                "mcp": True,
                "deliver": True,
                "expires_at": "2099-01-01T00:00:00Z",
                "basis": "Вымышленные сообщения",
                "authors": [],
            },
        )


def advance(store: Store) -> None:
    if not store.demo or not store.connected():
        return
    with store._db() as db:
        faculty_base = datetime.fromisoformat(
            db.execute("SELECT created FROM data_state").fetchone()[0]
        )
        studio = db.execute("SELECT created FROM demo_studio").fetchone()
        if studio is None:  # Erased after the connection check.
            return
        studio_base = datetime.fromisoformat(studio[0])
    for source in store.sources():
        sid = source["id"]
        if sid not in _CHATS or source["status"] in ("paused", "blocked", "ready"):
            continue
        base = studio_base if sid in _STUDIO else faculty_base
        rows = []
        for i, (hours, topic, name, text) in enumerate(_CHATS[sid][3], 1):
            sent = _iso(base - timedelta(hours=hours))
            if sent < max(source["since"], source.get("retention_since") or "") or (
                source["topic_ids"] and topic not in source["topic_ids"]
            ):
                continue
            rows.append(
                {
                    "id": str(i),
                    "topic_id": topic,
                    "author": name,
                    "author_id": name,
                    "text": text,
                    "sent_at": sent,
                    "link": None,
                }
            )
        # Persist an unknown total until the first batch. Replays use stable IDs and timestamps.
        first = source["total"] is None
        try:
            if source["status"] == "loading":
                store.ingest(sid, rows[: max(1, len(rows) // 2)] if first else rows)
            store.progress(sid, complete=not first, total=len(rows))
            if source["status"] == "reviewing":
                for msg in store.page(source_ids=[sid], operation="model"):
                    store.mark_reviewed(sid, msg["id"], msg["version"], [])
        except (KeyError, PermissionError):
            # Another tab may have removed or paused this source.
            continue
