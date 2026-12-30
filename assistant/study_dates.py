"""Resolve explicit agenda dates in Moscow without deriving dates from raw posts."""

import re
from datetime import date, timedelta

from .study_text import MSK

_MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
_WEEKDAYS = (
    "понедельник",
    "вторник",
    "сред",
    "четверг",
    "пятниц",
    "суббот",
    "воскресень",
)
_PERIOD = re.compile(
    r"(?<!\w)(?:(?P<relative>сегодня и завтра|сегодня|завтра|послезавтра)"
    r"|(?P<week>(?:этой|эту|текущей|текущую|следующей|следующую) недел[ею])"
    r"|(?P<weekday>(?:понедельник|вторник|четверг)[ау]?|(?:сред|пятниц|суббот)[ауые]|воскресень[еюя])"
    r"|(?P<day>\d{1,2})(?:\s+(?P<name>"
    + "|".join(_MONTHS)
    + r")|[./](?P<month>\d{1,2}))"
    r"(?:(?:[./]|\s+)(?P<year>\d{4}|\d{2}))?)\b"
)
_NON_AGENDA = re.compile(r"новост|нового|сообщени|писал|опубликов|обсужд|изменил")
_FILLER = re.compile(
    r"\b(?:планы?|событи[яей]|запланировано|назначено|намечено|предстоит|встречи и сроки|требуется|каковы|сдавать|сдать|успеть|период|года?)\b"
)


def _select(match, today):
    if relative := match["relative"]:
        return {
            "сегодня и завтра": {today, today + timedelta(days=1)},
            "сегодня": {today},
            "завтра": {today + timedelta(days=1)},
            "послезавтра": {today + timedelta(days=2)},
        }[relative]
    if week := match["week"]:
        monday = 7 - today.weekday()
        days = (
            range(monday, monday + 7) if week.startswith("следующ") else range(monday)
        )
        return {today + timedelta(days=i) for i in days}
    if weekday := match["weekday"]:
        index = next(i for i, stem in enumerate(_WEEKDAYS) if weekday.startswith(stem))
        return {today + timedelta(days=(index - today.weekday()) % 7)}
    day = int(match["day"])
    month = int(match["month"]) if match["month"] else _MONTHS.index(match["name"]) + 1
    year = (
        int(match["year"])
        if match["year"]
        else today.year + int((month, day) < (today.month, today.day))
    )
    if match["year"] and len(match["year"]) == 2:
        year += 2000
    return {date(year, month, day)}


def mentions_period(text):
    return not _NON_AGENDA.search(text) and bool(_PERIOD.search(text))


def calendar_query(text, now):
    """Return a date filter and the remaining topic, or ask for one clear period."""
    if _NON_AGENDA.search(text):
        return None, text
    match = _PERIOD.search(text)
    if not match:
        return None, text
    if _PERIOD.search(text, match.end()):
        return set(), text
    today = now.astimezone(MSK).date()
    try:
        selected = _select(match, today)
    except ValueError:
        return set(), text
    before = text[: match.start()]
    if re.search(r"\b(?:до|по|к)\s*$", before) and len(selected) == 1:
        last = next(iter(selected))
        if last > today:
            if (last - today).days > 366:
                return set(), text
            selected = {
                today + timedelta(days=n) for n in range((last - today).days + 1)
            }
    topic = _FILLER.sub(" ", before + " " + text[match.end() :])
    return selected, topic
