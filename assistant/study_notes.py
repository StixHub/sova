"""Owner-only notes. Never attach these to a search hit or a model prompt."""

import re
from textwrap import wrap

from .search import normalize
from .store import _cutoff
from .study_text import _hits, _terms, clean, subjects

_LOOKUP = re.compile(
    r"^(?:(?:покажи |найди )?(?:мои |личные |мои личные )?(?:заметки|отметки|подтверждения)"
    r"|что я (?:уже )?(?:сделал[аи]?|отправил[аи]?|закрыл[аи]?|сдал[аи]?|подтвердил[аи]?|записал[аи]?))\b",
    re.IGNORECASE,
)
_PAGE = re.compile(
    r"(?:^|\s)стр(?:аниц[ауые]?)?\.?\s*(\d{1,5})\s*[?.!]?$", re.IGNORECASE
)
_IGNORE = set(normalize("личные отметки заметки уже", False).split())


def personal_question(text):
    """Free-form text can request a private lookup, never create a new rule."""
    hit = _LOOKUP.match(text)
    return text[hit.end() :].strip() if hit else None


def _matches(terms, value):
    if not terms:
        return True
    hay = subjects(value)
    words = normalize(hay, False).split()
    if any(any(c.isdigit() for c in t) and t not in words for t in terms):
        return False
    return _hits(terms, hay) == len(terms)


def _paragraphs(text, terms):
    dated = bool(re.search(r"^##\s", text, re.MULTILINE))
    section = ""
    active = not dated
    for raw in text.splitlines():
        if raw.startswith("#"):
            active = not dated or raw.startswith("##")
            section = clean(raw.lstrip("# "), 75)
            continue
        if not active or not raw.strip():
            continue
        value = raw.strip(" -")
        if terms:
            parts = re.split(r"(?<=[.!?])\s+", value)
            value = " ".join(p for p in parts if _matches(terms, section + " " + p))
            if not value:
                continue
        safe = clean(value, 65536)
        for part in wrap(safe, 600, break_on_hyphens=False):
            label = "Лист учёбы" + (" · " + section if section else "")
            yield label + "\n" + part


def current(db):
    # The personal sheet is not source-tagged. A narrowed date or topic is
    # enough to make it unavailable, including between two sync passes.
    if db.execute(
        """SELECT 1 FROM data_dialog WHERE
        selection IS NULL OR paused IS NOT NULL OR blocked IS NOT NULL OR restoring<>0
        OR json_extract(rights,'$.deliver') IS NOT 1
        OR json_array_length(selection,'$.topic_ids')<>0
        OR json_extract(selection,'$.since')<>json_extract(rights,'$.since')
        OR json_extract(selection,'$.since')<? LIMIT 1""",
        (_cutoff(db),),
    ).fetchone():
        return None
    row = db.execute("SELECT body FROM study_note").fetchone()
    return row[0] if row else None


def lookup(db, argument):
    page_match = _PAGE.search(argument)
    page = int(page_match[1]) if page_match else 1
    terms = [t for t in _terms(subjects(_PAGE.sub("", argument))) if t not in _IGNORE]
    lines = []
    for mid, kind, body in db.execute(
        "SELECT id,kind,body FROM study_memo ORDER BY id DESC LIMIT 25"
    ):
        if _matches(terms, body):
            label = "Не напоминать · " if kind == "done" else ""
            lines.append(f"{mid}. {label}{clean(body, 300)}")
    sheet = current(db)
    if sheet:
        lines.extend(_paragraphs(sheet, terms))
    if not lines:
        if terms:
            return "По этому запросу нет отметок. Посмотреть остальные — /me."
        return "Пока нет доступных личных отметок. Добавьте заметку через /remember."
    pages = [""]
    for line in lines:
        if len(pages[-1]) + len(line) > 1750:
            pages.append("")
        pages[-1] += "\n\n" + line
    if not 1 <= page <= len(pages):
        return "Такой страницы нет. Откройте /me."
    header = "Личные отметки"
    if len(pages) > 1:
        header += f" · стр. {page}/{len(pages)}"
    more = (
        f"\n\nСледующая страница — добавьте «стр {page + 1}» к запросу."
        if page < len(pages)
        else ""
    )
    return header + pages[page - 1] + more
