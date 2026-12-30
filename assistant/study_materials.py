"""Discover publications with files, without reading or fetching file bodies."""

import json
import re

from .search import normalize
from .study_text import ROLES, _hits, _terms, _time, clean, subjects

_PAGE = re.compile(r"(?:^|\s)стр(?:аниц[ауые]?)?\.?\s*(\d{1,5})\s*[?.!]?$")
_SKIP = set(
    normalize(
        "скачать пришли пришлите можешь можно скинь найти подборку прикрепляли увидеть "
        "учёбы доступные список подборка вышка вшэ материалы получить хочу нужны скинуть",
        False,
    ).split()
)
_SIZE = 6
_BATCH = 500
_LIMIT = 10000


def topic_names(db, scope):
    names = {}
    for sid, raw in db.execute("SELECT sid,dialog FROM data_dialog"):
        if sid not in scope:
            continue
        for topic in json.loads(raw)["topics"]:
            names[sid, topic["id"]] = topic["title"]
    return names


def _match(terms, body):
    # Explicit file extensions are whole tokens and never prefixes of other formats.
    formats = {
        "doc",
        "xls",
        "ppt",
        "zip",
        "csv",
        "pdf",
        "py",
        "pptx",
        "rtf",
        "docx",
        "xlsx",
    }
    if any(
        t in formats and not re.search(r"\." + t + r"\b", body, re.IGNORECASE)
        for t in terms
    ):
        return False
    return _hits(terms, subjects(body)) == len(terms)


def _records(repo, db, scope):
    # All results go through the same date, topic and permission predicate as search.
    # Scan file rows, not chats. An unchanged transaction keeps pages contiguous.
    cursor = None
    while True:
        where = """EXISTS (SELECT 1 FROM study_row sr WHERE m.sid=sr.sid AND m.mid=sr.mid
            AND (sr.filename IS NOT NULL OR sr.media='MessageMediaDocument'))"""
        params = ()
        if cursor:
            where += " AND (m.sent,m.seq)<(?,?)"
            params = cursor
        batch = repo.store._read(
            db,
            source_ids=list(scope),
            operation="archive",
            where=where,
            params=params,
            limit=_BATCH,
        )
        if not batch:
            break
        yield from batch
        if len(batch) < _BATCH:
            break
        cursor = batch[-1]["sent_at"], batch[-1]["seq"]


def catalog(repo, db, scope, text):
    page_match = _PAGE.search(text)
    page = int(page_match[1]) if page_match else 1
    text = _PAGE.sub("", text).strip()
    if not page:
        return "Номер страницы начинается с 1.", []
    terms = [t for t in _terms(subjects(text)) if t not in _SKIP]
    names = topic_names(db, scope)
    count = 0
    selected = []
    details = []
    capped = False
    start = (page - 1) * _SIZE
    hints = {}
    for n, r in enumerate(_records(repo, db, scope)):
        if n >= _LIMIT:
            capped = True
            break
        key = r["source_id"], r["topic_id"]
        if key not in hints:
            hints[key] = " ".join((scope[key[0]]["subject"], names.get(key, "")))
        body = r["text"]
        _, marker, filename = body.rpartition("Файл · ")
        if (
            marker
            and filename.lower().endswith((".webp", ".tgs", ".webm", ".gif"))
            and body.startswith("Файл · ")
            and not any(t in terms for t in ("webp", "tgs", "webm", "gif"))
        ):
            continue
        if terms and not _match(terms, hints[key] + " " + body):
            continue
        if start <= count < start + _SIZE:
            selected.append(r)
            role = ROLES[scope[key[0]]["role"]]
            topic = names.get(key) or scope[key[0]]["subject"] or r["source_title"]
            date = _time(r["sent_at"])[:10]
            title = clean(filename if marker else body, 120)
            details.append(
                f"{role} · {clean(topic, 42)} · {date}\n{title} [{len(selected)}]"
            )
        count += 1
    more = "\nПросмотрены 10 000 последних вложений." if capped else ""
    if not selected:
        return (
            "Страница пуста. Проверьте номер после «стр»."
            if count
            else "Подходящих файлов в выбранных чатах не нашлось."
        ) + more, []
    pages = (count + _SIZE - 1) // _SIZE
    info = f"Сообщений с файлами — {count}"
    if pages > 1:
        info += f" · стр. {page}/{pages}"
    info += "\nСодержимое файлов не проверялось." + more
    if page < pages:
        info += f"\nСледующая страница — добавьте «стр {page + 1}» к запросу."
    return "\n\n".join([info, *details]), selected
