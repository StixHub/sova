"""Text shared by the read-only study archive and the materials catalog."""

import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from .search import normalize

MSK = ZoneInfo(os.getenv("SOVA_TIMEZONE", "Europe/Moscow"))
ZONE = "МСК" if MSK.key == "Europe/Moscow" else MSK.key
ROLES = {
    "telegram": "Telegram",
    "official": "Объявления",
    "thesis": "ВКР и практика",
    "seminar": "Семинар",
    "discussion": "Обсуждение",
    "group": "В группе",
}
_STOP = set(
    normalize(
        "какие какой какая как что зачем напомни пожалуйста подскажи расскажи мне мои мой про об по где "
        "сейчас кто там это нам все ли от для до после когда нужно должен будет последние последнее "
        "покажи дай было были есть ждёт меня могу надо сделать делать что-то учебе учёба нового нового "
        "новости изменилось сегодня завтра скоро горит важного известно актуально актуальные самое важных "
        "срочно ближайшие ближайший обновления обзор дела план дел сообщили пишут писали чат чатах "
        "присылали отправляли сообщении сообщения найди найди поиск ищи материалах файлы файл "
        "документы ссылки скинули посмотри на неделе неделю следующий текущие сроки срок сдавать "
        "сдать дедлайн дедлайны какие дата даты дате расписание история семестр сентябрь архив "
        "студенты обсуждают изменения спрашивают вшэ вышка вышке учебой "
        "университете сводку сводка важное учебный дайджест привет произошло "
        "текущая ситуация сейчас ближайшее время ближайшую ближайших ближайшем "
        "этому меня нас твоих актуальные важные будни посоветуй можешь есть ",
        False,
    ).split()
)


def clean(value, size=240):
    text = re.sub(
        r"(?:[a-z]+://|(?:t|telegram)\.me/|@)\S+", "↗", str(value), flags=re.IGNORECASE
    )
    text = re.sub(r"[\u202a-\u202e\u2066-\u2069]", "", text)
    text = re.sub(r"\[(\d+)\]", r"(\1)", " ".join(text.split()))
    if len(text) > size:
        text = text[: size - 1].rsplit(" ", 1)[0].rstrip(".,") + "…"
    return text


def _terms(text):
    return list(
        dict.fromkeys(
            t
            for t in normalize(text, False).split()
            if t not in _STOP
            and (
                len(t) > 2
                or t.isdigit()
                or t in {"ии", "мл", "ml", "аб", "ab", "дз", "кр"}
            )
        )
    )[:12]


def _hits(words, text):
    hay = normalize(text, False).split()
    return sum(
        any(t == s or (len(t) >= 4 and len(s) >= 4 and t[:5] == s[:5]) for s in hay)
        for t in words
    )


def _time(stamp):
    if len(stamp) == 10:
        return datetime.fromisoformat(stamp).strftime("%d.%m.%Y")
    return (
        datetime.fromisoformat(stamp).astimezone(MSK).strftime("%d.%m.%Y, %H:%M ")
        + ZONE
    )


def subjects(text):
    """Expand subject abbreviations used in questions and forum titles."""
    text = text.casefold().replace("ё", "е")
    for pattern, replacement in (
        (r"\b(?:ml|мл)\b", "машинное обучение"),
        (r"\bкорп[\s.-]*фин[а-я]*\b", "корпоративные финансы"),
        (r"\bстратан[а-я]*\b", "стратегия"),
        (r"\b(?:a[/\-]?b|а[/\-]?[бв])(?:[\s-]*тест[а-я]*)?\b", "абтест"),
        (r"\bпдф\b", "pdf"),
    ):
        text = re.sub(pattern, replacement, text)
    return text
