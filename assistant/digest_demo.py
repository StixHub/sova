"""Offline editorial rules for the fictional demo only. Never fetch extra rows."""

import re

MONTHS = [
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


def period(start, end, zone):
    left, right = start.astimezone(zone), end.astimezone(zone)
    label = "Москва" if zone.key == "Europe/Moscow" else zone.key

    def date(t):
        return f"{t.day} {MONTHS[t.month - 1]}"

    if left.date() == right.date():
        span = date(left)
    elif left.year != right.year:
        span = f"{date(left)} {left.year} — {date(right)} {right.year}"
    elif left.month != right.month:
        span = f"{date(left)} — {date(right)}"
    else:
        span = f"{left.day}–{date(right)}"
    return f"{span} · {label}"


def summarize(rows):
    lines = []
    questions = []
    secondary = []
    for row in reversed(rows):
        text = row["text"]
        if "слух" in text.casefold():
            continue
        moved = re.search(
            r"Для (П-\d+) срок сдачи отчёта по практике перенесли с .+? на (.+? МСК)",
            text,
        )
        same = re.search(
            r"Для (П-\d+) срок сдачи отчёта по практике без изменений — (.+? МСК)", text
        )
        if moved:
            lines.insert(
                0, (f"{moved[1]} · Срок сдачи отчёта перенесли на {moved[2]}.", row)
            )
        elif same:
            lines.append(
                (f"{same[1]} · Срок сдачи отчёта без изменений — {same[2]}.", row)
            )
        elif text.startswith("Подойдёт электронная подпись руководителя"):
            questions.append(
                (
                    "Пока нет ответа, подойдёт ли электронная подпись руководителя или нужен оригинал.",
                    row,
                )
            )
        elif text.startswith("П-21 и П-22, загрузите отчёты"):
            secondary.append(
                (
                    "В первом объявлении приводились сроки для обеих групп. Проверьте, есть ли уточнения.",
                    row,
                )
            )
        elif text.startswith("В договоре указываем"):
            secondary.append((text.partition(". ")[0] + ".", row))
        elif text.startswith("Набросала два варианта"):
            secondary.append((text, row))
        else:
            first, separator, _ = text.partition(". ")
            lines.append((first + "." if separator and "?" not in text else text, row))
    if not lines:
        lines = secondary
    pairs = lines[:6] + questions[:2]
    return [s for s, _ in pairs], [m for _, m in pairs]
