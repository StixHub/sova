"""Cited excerpts from explicitly selected dialogs, without a model or network."""

import re
from datetime import timedelta

from .search import normalize
from .store import _iso
from .study_text import _hits, _terms, _time, clean, subjects

_STUDY = re.compile(
    r"\b(?:уч[её]б[а-яё]*|вшэ|вышк[аиуе]|университет[а-яё]*)\b", re.IGNORECASE
)
_SIGNAL = re.compile(
    r"\b(?:согласова|договорил|решил|срок|изменени|перенос|перенес|отмен|задач|"
    r"оплат|запуск|отч[её]т|заказ|дедлайн|релиз|созвон|встреч|план|нужно|прошу|"
    r"важно|approved|deadline|release|scheduled|meeting|update|action)\w*|\bдо \d|\d{1,2}[:.]\d\d\b",
    re.IGNORECASE,
)
_IGNORE = {"Сообщение без текста", "Фотография", "Опрос", "Документ"}


def highlights(repo, db, scope, query, now, since, seen, *, scheduled):
    ids = [sid for sid, rights in scope.items() if rights.get("live")]
    if not ids or (not scheduled and _STUDY.search(query)):
        return []
    # In a free-form question, introductory words should not suppress the matches.
    terms = _terms(subjects(query))
    if not scheduled:
        terms = [
            t
            for t in terms
            if t
            not in {
                "новости",
                "новых",
                "свежие",
                "последние",
                "обзор",
                "обновления",
                "главное",
            }
        ]
    lower = since or now - timedelta(days=7)
    candidates = repo.store._read(
        db,
        source_ids=ids,
        operation="archive",
        limit=500,
        where="coalesce(m.edited,m.sent) BETWEEN ? AND ?",
        params=(_iso(lower), _iso(now)),
        order="coalesce(m.edited,m.sent) DESC,m.seq DESC",
    )
    # Keep one representative per chat before allowing a busy room to fill the rest.
    ranked = []
    for row in candidates:
        body = row["text"].strip()
        if row["version"] in seen or not body or body in _IGNORE:
            continue
        if terms and not _hits(terms, subjects(row["source_title"] + " " + body)):
            continue
        text = clean(body, 220)
        if not text or not normalize(text, False):
            continue
        score = 2 * bool(_SIGNAL.search(body)) + int(len(text) >= 24)
        ranked.append((score, row, text))
    ranked.sort(key=lambda t: -t[0])
    featured = set()
    emitted = set()
    first, rest = [], []
    for _, row, text in ranked:
        sid = row["source_id"]
        key = (sid, text.casefold())
        if key in emitted:
            continue
        emitted.add(key)
        line = f"{clean(row['source_title'], 48)} · {_time(row['sent_at'])}\n«{text}»"
        (rest if sid in featured else first).append((line, [row]))
        featured.add(sid)
        if len(first) >= 5:
            break
    return (first + rest)[:5]
