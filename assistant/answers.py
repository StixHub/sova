"""Answers use live Store messages. Legacy and bot contexts contain references only."""

import json
import re
from datetime import UTC, datetime, timedelta

from . import answer_markup, embeddings, provider, study
from ._db import database
from .search import normalize
from .settings import check_selection_versions

_CONTEXT = """CREATE TABLE IF NOT EXISTS ai_context(
    owner TEXT PRIMARY KEY, refs TEXT NOT NULL)"""


def _context(db):
    db.execute(_CONTEXT)
    db.execute("""CREATE TABLE IF NOT EXISTS ai_reset(
        owner TEXT PRIMARY KEY, token TEXT NOT NULL)""")
    for event, action in (("deleted", "DELETE"), ("rotated", "UPDATE OF version")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS ai_context_{event}
            AFTER {action} ON data_message
            BEGIN DELETE FROM ai_context WHERE EXISTS (
                SELECT 1 FROM json_each(ai_context.refs) r
                WHERE json_extract(r.value,'$[2]')=old.version
            ); END""")
    # Also purge orphaned references from databases predating the triggers.
    db.execute("""DELETE FROM ai_context WHERE EXISTS (
        SELECT 1 FROM json_each(ai_context.refs) r WHERE NOT EXISTS (
          SELECT 1 FROM data_message m WHERE m.version=json_extract(r.value,'$[2]')
        ))""")


def reset_bot(repo):
    _reset(repo, [repo.config.owner_id + ":telegram"])


def reset_legacy(repo):
    _reset(repo, [repo.config.owner_id])


def reset(repo):
    _reset(repo, [repo.config.owner_id, repo.config.owner_id + ":telegram"], full=True)


def _reset(repo, owners, *, full=False):
    with database(repo.store.path, write=True) as db:
        _context(db)
        db.executemany("DELETE FROM ai_context WHERE owner=?", [(o,) for o in owners])
        db.executemany(
            "INSERT OR REPLACE INTO ai_reset VALUES(?,lower(hex(randomblob(16))))",
            [(o,) for o in owners],
        )
        if full:
            from .conversations import clear_installed

            clear_installed(db)


def _token(db, owner):
    row = db.execute("SELECT token FROM ai_reset WHERE owner=?", (owner,)).fetchone()
    return row[0] if row else ""


def _remember(
    repo, rows, delivery, cited=None, *, token=None, anchors=(), operation="model"
):
    refs = [
        [m["source_id"], m["id"], m["version"], cited is None or n in cited]
        for n, m in enumerate(rows, 1)
    ]
    if rows:
        refs.extend([m["source_id"], m["id"], m["version"], False] for m in anchors)
    with repo.store._db(write=True) as db:
        _context(db)
        owner = repo.config.owner_id + (":telegram" if delivery else "")
        if token is not None and token != _token(db, owner):
            return False
        # A concurrent deletion can commit between provider validation and
        # acquiring this lock. Do not resurrect its identifiers or serve it.
        try:
            for m in (*rows, *anchors):
                for op in (operation, "deliver") if delivery else (operation,):
                    current = repo.store._one(db, m["source_id"], m["id"], op)
                    if any(m.get(k) != v for k, v in current.items() if k != "seq"):
                        return False
        except KeyError:
            return False
        db.execute(
            "INSERT OR REPLACE INTO ai_context VALUES (?,?)",
            (owner, json.dumps(refs)),
        )
        return True


def _previous(repo, scope, delivery, *, operation="model"):
    with database(repo.store.path, write=True) as db:
        _context(db)
        record = db.execute(
            "SELECT refs FROM ai_context WHERE owner=?",
            (repo.config.owner_id + (":telegram" if delivery else ""),),
        ).fetchone()
    if not record:
        return []
    rows = []
    selected = []
    for sid, mid, version, *flags in json.loads(record[0]):
        if scope is not None and sid not in scope:
            return []
        try:
            m = repo.store.message(sid, mid)
        except (KeyError, PermissionError):
            return []
        if m["version"] != version:
            return []
        rows.append(m)
        if not flags or flags[0]:
            selected.append(m)
    return selected if _valid(repo, rows, operation, delivery) else []


def _valid(repo, rows, operation, delivery):
    return repo.store.evidence_valid(rows, operation) and (
        not delivery or repo.store.evidence_valid(rows, "deliver")
    )


def _allowed(repo, rows, operation, delivery):
    return repo.store.permitted_rows(rows, operation, delivery=delivery)


def _unique(rows):
    return list({m["version"]: m for m in rows}.values())


def _scope(repo, scope, delivery, model=False):
    return repo.store.permitted_sources(scope, delivery=delivery, model=model)


@provider.operation()
def search(
    repo,
    q,
    *,
    source_ids=None,
    topic_id=None,
    since=None,
    until=None,
    limit=30,
    delivery=False,
):
    filters = {
        "source_ids": _scope(repo, source_ids, delivery),
        "topic_id": topic_id,
        "since": since,
        "until": until,
    }
    rows, _ = _lookup(repo, q, filters, limit, delivery)
    return rows


def _lookup(repo, q, filters, limit, delivery, selection_versions=None):
    exact = repo.store.search(q, **filters, limit=limit)
    degraded = False
    if q.strip() and repo.settings()["semantic_enabled"] and not repo.store.demo:
        if provider.enabled(repo, semantic=True):
            try:
                similar = embeddings.nearest(
                    repo,
                    q,
                    filters,
                    limit,
                    delivery,
                    selection_versions=selection_versions,
                )
                exact = _unique(exact + similar)[:limit]
                degraded = embeddings.incomplete(repo, filters, delivery)
            except provider.Unavailable:
                degraded = True
        else:
            degraded = True
    return (exact if _valid(repo, exact, "read", delivery) else []), degraded


_SUBJECT = re.compile(r"\b[а-яa-z]+[-‑–]\d+\b", re.IGNORECASE)
_FORMAT = re.compile(r"\bформат(?:е|а|у|ом|ы|ах|ов)?\b", re.IGNORECASE)
_FILE_TYPE = re.compile(
    r"\b(?:pdf|docx?|xlsx?|pptx?|csv|json|xml|png|jpe?g|svg|tiff?|psd|eps|zip|wav|mp[34]|[aа][0-6])\b",
    re.IGNORECASE,
)
_FORMAT_VALUE = re.compile(
    r"\b(?:в формате\s+\w+|формат\b[^.!?\n]{0,60}(?:\s+[-—–]\s+|:\s*)\w+)",
    re.IGNORECASE,
)
_OTHER = re.compile(
    r"(?:(?:а|и)\s+)?(?:(?:какой срок|когда)\s+)?"
    r"(?:(?:у|для|по|с)\s+)?другой(?:\s+групп[ые])?(?:\s+(?:какой срок|когда))?[?!. ]*",
    re.IGNORECASE,
)
_JOINT = re.compile(
    rf"{_SUBJECT.pattern}(?:\s+и\s+|\s*,\s*|\s*/\s*){_SUBJECT.pattern}",
    re.IGNORECASE,
)
_SKIP = {
    "когда",
    "как",
    "что",
    "для",
    "где",
    "кто",
    "сколько",
    "какой",
    "какие",
    "или",
    "это",
    "какая",
    "всем",
}


def _interleave(pages, limit=12):
    return [page[i] for i in range(limit) for page in pages if len(page) > i][:limit]


def _lexical(store, q, ids, subjects, topic=None):
    """Keep specific matches ahead of a burst of recent same-label chatter."""
    if not ids:
        return [], [], 0
    terms = list(
        dict.fromkeys(
            w
            for w in re.findall(r"\b\w{3,}\b", _SUBJECT.sub(" ", q.casefold()))
            if w not in _SKIP
        )
    )[:8]

    def search(term, limit=12):
        return store.search(term, source_ids=ids, topic_id=topic, limit=limit)

    exact = search(q)
    if not subjects and exact:
        return exact, [], 100
    strength = 100 if exact else 0
    pages = []
    fresh = []
    for label in subjects or [""]:
        if label:
            recent = search(label, limit=64)
            if provider.deadline_related(q):
                # Corrections can use a different verb than the question.
                recent.sort(key=lambda m: not provider.deadline_related(m["text"]))
            fresh.append(recent)
        hits = {}
        scores = {}
        for word in terms:
            for m in search(f"{label} {word}".strip()):
                key = m["version"]
                hits[key] = m
                scores[key] = scores.get(key, 0) + 1
                strength = max(strength, scores[key])
        pages.append(
            sorted(
                hits.values(),
                key=lambda m: (scores[m["version"]], m["sent_at"], m["seq"]),
                reverse=True,
            )
        )
    # A query containing multiple group names can match an old joint notice.
    # Give each group a turn before including the joint announcement.
    ranked = _interleave(pages)
    specific = ranked + exact if len(subjects) > 1 else exact + ranked
    return _unique(specific), _interleave(fresh), strength


def _retrieve(repo, question, scope, delivery, prior=(), *, selection_versions=None):
    q = " ".join(question.split()[:48])[:800]
    explicit = _SUBJECT.findall(q)
    subjects = list(
        dict.fromkeys(
            explicit or [g for m in prior for g in _SUBJECT.findall(m["text"])]
        )
    )[:6]
    origins = {(m["source_id"], m["topic_id"]) for m in prior}
    inherited = not explicit and bool(subjects) and len(origins) == 1
    topic = None
    if inherited:
        ((sid, topic),) = origins
        scope = [sid] if scope is None or sid in scope else []
    readable = _scope(repo, scope, delivery)
    active = (
        _scope(repo, readable, delivery, model=True) if provider.enabled(repo) else []
    )
    specific, fresh, strength = _lexical(
        repo.store, q, active or readable, subjects, topic
    )
    if active and strength < 100 and active != readable:
        restricted = [sid for sid in readable if sid not in active]
        local, local_fresh, local_strength = _lexical(
            repo.store, q, restricted, subjects
        )
        if local_strength > strength or (not specific and local_fresh and not fresh):
            return _allowed(repo, _unique(local + local_fresh), "read", delivery)[
                :12
            ], False
    similar = []
    degraded = False
    if repo.settings()["semantic_enabled"] and not repo.store.demo:
        if active:
            similar, degraded = _lookup(
                repo,
                q,
                {"source_ids": active, "topic_id": topic},
                12,
                delivery,
                selection_versions,
            )
            if subjects:
                labels = {g.casefold() for g in subjects}
                similar = [
                    m
                    for m in similar
                    if not labels.isdisjoint(
                        s.casefold() for s in _SUBJECT.findall(m["text"])
                    )
                ]
        elif not provider.enabled(repo, semantic=True):
            degraded = True
    # Reserve room for newer corrections even if all specific hits are older.
    rows = _unique(
        specific[:5] + similar[:2] + fresh[:4] + specific[5:] + similar[2:] + fresh[4:]
    )
    if inherited:
        rows = [m for m in rows if m["topic_id"] == topic]
    return _allowed(repo, rows[:12], "read", delivery), degraded


def _labels(text):
    return {s.casefold() for s in _SUBJECT.findall(text)}


def _other_group(repo, prior, delivery):
    """Resolve a short comparison only inside a single cited chat and topic."""
    origins = {(m["source_id"], m["topic_id"]) for m in prior}
    labels = {s for m in prior for s in _labels(m["text"])}
    if len(origins) != 1 or len(labels) != 1:
        return None
    ((sid, topic),) = origins
    (original,) = labels

    def matching(label):
        if len(label) > 128:
            return []
        rows = repo.store.search(label, source_ids=[sid], topic_id=topic, limit=500)
        # A truncated page could conceal another candidate. A null topic in
        # Store.search means all topics, so check exact membership here too.
        if len(rows) == 500:
            return []
        return [
            m for m in rows if m["topic_id"] == topic and label in _labels(m["text"])
        ]

    candidates = {}
    for m in matching(original):
        text = m["text"]
        if not _JOINT.search(text) or not provider.confirmed_notice(text):
            continue
        for label in _SUBJECT.findall(text):
            if label.casefold() != original:
                candidates.setdefault(label.casefold(), (label, m))
    if len(candidates) != 1:
        return None
    target, notice = next(iter(candidates.values()))
    hits = matching(target.casefold())
    dedicated = [
        m
        for m in hits
        if _labels(m["text"]) == {target.casefold()}
        and provider.confirmed_notice(m["text"])
    ]
    if not dedicated or notice not in hits:
        return None
    # Keep corrections and the joint notice in evidence, even when uncited.
    # Avoid deciding from an arbitrary subset of a large or ambiguous history.
    rows = _unique(dedicated + hits)
    if len(rows) > 12 or not _valid(repo, prior + rows, "model", delivery):
        return None
    return target, rows


def _format_only(question):
    """Leave overviews, questions about decisions and compound requests alone."""
    q = question.casefold().strip().rstrip("?.! ")
    if not _FORMAT.search(q) or re.search(
        r"[?;]|\b(?:когда|где|кто|почему|зачем|сколько|срок\w*|дедлайн\w*|"
        r"дат[ауые]|до какого|во сколько|куда|кому|и что|и как)\b",
        q,
    ):
        return False
    return bool(
        re.search(r"\b(?:в каком формате|какой формат|каков формат)\b", q)
        or re.fullmatch(r"(?:а )?(?:что по формату|формат(?: (?:для )?[\w‑–-]+)?)", q)
        and not q.endswith(("ли", "лся", "ется"))
    )


def _same_order(row, prior):
    """A recent message in the same chat may belong to a different order."""
    if row in prior:
        return True

    def names(text):
        return set(
            re.findall(r'«[^»]+»|"[^"]+"|(?:№\s*|\bзаказ\w*\s+)\d+\b', text.casefold())
        )

    identifiers = names(row["text"])
    return any(
        row["source_id"] == old["source_id"]
        and row["topic_id"] == old["topic_id"]
        and identifiers
        and identifiers == names(old["text"])
        for old in prior
    )


def _format_excerpt(question, rows, prior, *, selected=None):
    """Keep the original sentence and citation. A matching group alone is insufficient."""
    groups = _labels(question) or {g for m in prior for g in _labels(m["text"])}
    terms = {
        w
        for w in normalize(_SUBJECT.sub(" ", question), False).split()
        if len(w) > 2
        and w not in _SKIP | {"быть", "должен", "должна", "должно"}
        and not w.startswith(
            ("формат", "как", "сда", "загруз", "нуж", "присла", "отправ", "подготов")
        )
    }
    if len(groups) > 1:
        return None
    for i, m in sorted(enumerate(rows, 1), key=lambda p: p[1]["sent_at"], reverse=True):
        text = m["text"].strip()
        if _labels(text) != groups or not terms.issubset(
            normalize(text, False).split()
        ):
            continue
        if not groups and not terms:
            if prior and not _same_order(m, prior):
                continue
            # With no subject or history, don't guess from recent chatter.
            if not prior and selected != {i}:
                continue
        if (
            len(text) > 400
            or provider.has_link(text)
            or not provider.confirmed_notice(text)
        ):
            continue
        if provider.superseded(text.casefold(), m, rows):
            continue
        sentences = [
            s
            for s in re.split(r"(?<=[.!?])\s+|\n+", text)
            if _FORMAT_VALUE.search(s) or _FILE_TYPE.search(s)
        ]
        if len(sentences) == 1:
            return sentences[0], i
    return None


def _quotes(question, rows, prior, *, target=None):
    """Use only short verbatim evidence. Never splice dates into a new sentence."""
    subjects = {s.casefold() for s in _SUBJECT.findall(question)}
    if not subjects:
        subjects = {s.casefold() for m in prior for s in _SUBJECT.findall(m["text"])}
    words = [
        w for w in re.findall(r"\b\w{3,}\b", question.casefold()) if w not in _SKIP
    ]
    numbers = set(re.findall(r"\d+", question))
    lines = []
    covered = set()
    deadline = provider.deadline_related(question) and any(
        provider.deadline_related(m["text"]) for m in rows
    )
    for i, m in sorted(enumerate(rows, 1), key=lambda p: p[1]["sent_at"], reverse=True):
        text = m["text"].strip()
        folded = text.casefold()
        groups = {s.casefold() for s in _SUBJECT.findall(text)}
        if target and (
            groups != {target.casefold()} or not provider.confirmed_notice(text)
        ):
            continue
        if subjects and deadline and not provider.deadline_related(text):
            continue
        if subjects and not (groups & (subjects - covered)):
            continue
        if not subjects and not (
            numbers.intersection(re.findall(r"\d+", text))
            or any(w[:4] in folded for w in words)
        ):
            continue
        if not text or len(text) > 400 or provider.has_link(text):
            continue
        if provider.superseded(folded, m, rows):
            continue
        if groups and groups <= covered:
            continue
        lines.append(f"«{text}» [{i}]")
        covered.update(groups)
        if len(lines) >= 4:
            break
    return "\n".join(lines)


def _recent(repo, scope, delivery, day=None, topic_name=None):
    # Interleave sources so a burst in one chat does not hide another.
    ids = [
        s["id"]
        for s in repo.store.sources()
        if (scope is None or s["id"] in scope)
        and repo.store.allowed(s["id"], "model")
        and (not delivery or repo.store.allowed(s["id"], "deliver"))
    ]
    targets = [(sid, None) for sid in ids]
    if topic_name:
        targets = [
            (dialog["id"], topic["id"])
            for dialog in repo.store.catalog()
            if dialog["id"] in ids
            for topic in dialog["topics"]
            if topic["title"].casefold().replace("ё", "е") == topic_name
        ]
    pages = [
        repo.store.search(
            "", source_ids=[sid], topic_id=topic, limit=12, since=day, until=day
        )
        for sid, topic in targets[:12]
    ]
    return [page[i] for i in range(12) for page in pages if len(page) > i][:12]


def _demo(repo, question, scope, prior, delivery, provided):
    q = question.strip().casefold().replace("ё", "е")
    if provided is not None:
        return "\n".join(f"«{m['text']}»" for m in provided), provided

    if overview := re.fullmatch(
        r"(?:а\s+)?(?:что\s+(?:нового|решили|изменилось|произошло)|новости|краткий обзор|итоги)"
        r'(?:\s+в теме\s+[«"]?([^»"?!]+?)[»"]?)?(?:\s+(?:за\s+)?(сегодня|вчера|\d{4}-\d{2}-\d{2}))?[?!. ]*',
        q,
    ):
        from .digest_demo import summarize

        day = None
        if term := overview[2]:
            if term in ("сегодня", "вчера"):
                day = (
                    datetime.now(UTC).date() - timedelta(days=int(term == "вчера"))
                ).isoformat()
            else:
                try:
                    day = datetime.strptime(term, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    return "Проверьте дату.", []
        rows = _recent(repo, scope, delivery, day, overview[1])
        lines, selected = summarize(list(reversed(rows)))
        if lines:
            return "Последние сообщения\n" + "\n".join(
                f"• {line} [{i}]" for i, line in enumerate(lines, 1)
            ), selected
        return "", []

    def find(term):
        return _allowed(
            repo, repo.store.search(term, source_ids=scope, limit=24), "model", delivery
        )

    if _format_only(question):
        hits = _retrieve(repo, question, scope, delivery, prior)[0]
        rows = _allowed(repo, _unique(hits + prior), "model", delivery)
        if match := _format_excerpt(question, rows, prior):
            sentence, index = match
            return f"«{sentence}» [1]", [rows[index - 1]]
        return "", []

    if "договор" in q and "подпис" not in q:
        rows = find("договор")[:2]
        return "\n".join(f"«{m['text']}»" for m in rows), rows
    if re.search("подпис|автограф|оригинал", q):
        rows = [m for m in find("подпись") if "?" in m["text"]]
        if rows:
            return "Вопрос о подписи задали, но подтверждённого ответа пока нет.", rows[
                :1
            ]
    if not _SUBJECT.search(q) and re.search(r"\b\d{1,2}\b|слух|правда ли.*всем", q):
        for m in find("слух"):
            date = re.search(r"\b\d{1,2}\s+[а-я]+", m["text"].casefold())
            if date and (date[0] in q or "слух" in q or "правда ли" in q):
                return (
                    f"Перенос на {date[0]} не подтверждён. В чате это назвали слухом.",
                    [m],
                )
    if re.search(
        r"срок|практик|дедлайн|сда|отч[её]т|измен|перен|групп|п[-‑– ]?\d+|\bдат[ауые]\b|\bдругой\b",
        q,
    ):
        groups = _SUBJECT.findall(re.sub(r"\bп ?(\d+)\b", r"п-\1", q))
        previous = {g for m in prior for g in _labels(m["text"])}
        if not groups and len(previous) == 1 and "групп" not in q:
            groups = list(previous)
        messages = find("срок")
        latest = {}
        for m in messages:
            text = m["text"]
            labels = _labels(text)
            if len(labels) != 1 or not provider.confirmed_notice(text):
                continue
            (label,) = labels
            if f"для {label} " in text.casefold() and not provider.superseded(
                text.casefold(), m, messages
            ):
                latest.setdefault(label, m)
        requested = dict.fromkeys(groups or sorted(latest))
        rows = [latest[g] for g in requested if g in latest]
        if rows:
            text = "\n".join(
                m["text"].removeprefix("Уточнение от кафедры. ") for m in rows
            )
            if len(rows) < len(requested):
                text += "\nПо другой группе подтверждения пока нет."
            return text, rows
    else:
        rows = _allowed(
            repo,
            _retrieve(repo, question, scope, delivery, prior)[0],
            "model",
            delivery,
        )[:2]
        if rows:
            if prior and not _SUBJECT.search(question):
                cited = {g for m in prior for g in _labels(m["text"])}
                if cited:
                    rows = [m for m in rows if _labels(m["text"]) == cited]
            return "\n".join(f"«{m['text']}»" for m in rows), rows
        if prior and re.fullmatch(
            r"(?:а\s+)?(?:во сколько|когда|кто (?:сказал|написал)|уточни|для них)[?!. ]*",
            q,
        ):
            return "\n".join(f"«{m['text']}»" for m in prior), prior
    return "", []


@provider.operation()
def ask(
    repo,
    question,
    source_ids=None,
    *,
    delivery=False,
    messages=None,
    thread=None,
    selection_versions=None,
    on_progress=None,
):
    if thread is not None and (delivery or messages is not None):
        raise ValueError
    if (
        not isinstance(question, str)
        or not question.strip()
        or len(question) > (4200 if messages is not None else 4000)
    ):
        raise ValueError("Проверьте вопрос")
    store = repo.store
    if messages is None and thread is None:
        with database(store.path, write=True) as db:
            _context(db)
            token = _token(db, repo.config.owner_id + (":telegram" if delivery else ""))
    settings = repo.settings()
    partial = any(
        s["status"] != "ready"
        for s in store.sources()
        if (source_ids is None or s["id"] in source_ids)
        and store.allowed(s["id"], "read")
        and (not delivery or store.allowed(s["id"], "deliver"))
    )
    archive = messages is None and store.study_archive()
    prior = []
    degraded = False
    if messages is not None:
        if len(messages) > 12:
            raise ValueError("За один раз можно разобрать до 12 сообщений")
        if any(
            source_ids is not None and m["source_id"] not in source_ids
            for m in messages
        ):
            raise PermissionError
        if messages and not _valid(repo, messages, "model", delivery):
            raise PermissionError
    elif not archive and (
        _OTHER.fullmatch(question.strip())
        or re.match(
            r"^(а\b|и\b|уточни|во сколько|почему|для них|у другой|кто (сказал|написал)|что ещё|какая дата\??$|когда\??$)",
            question.strip(),
            re.IGNORECASE,
        )
    ):
        prior = (
            thread.previous
            if thread is not None
            else _previous(repo, source_ids, delivery)
        )

    anchors = []

    def check_scope():
        if selection_versions is not None:
            with store._db() as db:
                check_selection_versions(db, source_ids or [], selection_versions)

    def answer(mode, text, rows, *, quoted=False):
        check_scope()
        if rows and not _valid(
            repo,
            rows,
            "read" if mode in ("search", "archive") and not quoted else "model",
            delivery,
        ):
            if thread is not None:
                raise PermissionError
            return {
                "text": "Доступ или сообщения изменились. Повторите вопрос.",
                "sources": [],
                "partial": True,
                "mode": "search",
            }
        if messages is None:
            cited = (
                set(answer_markup.numbers(text))
                if mode in ("ai", "archive") or quoted
                else None
            )
            if thread is not None:
                thread.model = mode not in ("search", "archive") or quoted
                thread.cited = cited
            elif not _remember(
                repo,
                rows if mode != "search" or quoted else [],
                delivery,
                cited,
                token=token,
                anchors=anchors,
                operation="read" if mode == "archive" else "model",
            ):
                return {
                    "text": "Доступ или сообщения изменились. Повторите вопрос.",
                    "sources": [],
                    "partial": True,
                    "mode": "search",
                }
        if mode == "ai" and messages is not None and text == "":
            return {
                "mode": "ai",
                "text": "",
                "sources": rows,
                "partial": partial,
                "no_findings": True,
            }
        if degraded:
            text += "\nПоиск по смыслу недоступен или охватывает только часть истории."
        elif partial:
            text += "\nИстория доступна не полностью."
        return {"text": text, "sources": rows, "partial": partial, "mode": mode}

    if archive:
        from . import study_ai

        check_scope()
        compose = study_ai.enabled(repo) and study_ai.natural(question)
        previous = []
        if compose or study.needs_context(question):
            previous = (
                thread.previous
                if thread is not None
                else _previous(repo, source_ids, delivery, operation="read")
            )
        if compose:
            output = study_ai.compose(
                repo,
                question,
                source_ids,
                delivery=delivery,
                previous=previous,
                previous_question=getattr(thread, "previous_question", ""),
                on_progress=on_progress,
                check_scope=check_scope,
            )
            if output is not None:
                rendered, evidence, engine = output
                reply = answer("archive", rendered, evidence)
                if engine and reply["mode"] == "archive":
                    reply["engine"] = engine
                return reply
        rendered, evidence = study.respond(
            repo, question, source_ids, delivery=delivery, previous=previous
        )
        return answer("archive", rendered, evidence)

    missing = "В доступных сообщениях нет подтверждённого ответа."
    format_only = messages is None and _format_only(question)

    def format_answer(mode, rows, rendered=""):
        # A grounded claim can still answer the wrong question. Return a
        # verbatim sentence and retain every model input for invalidation.
        selected = {int(n) for n in re.findall(r"\[(\d+)\]", rendered)}
        match = _format_excerpt(question, rows, prior, selected=selected)
        if not match:
            return answer(mode, missing, [])
        sentence, index = match
        return answer(mode, f"«{sentence}» [{index}]", rows, quoted=True)

    target = None
    if messages is None and _OTHER.fullmatch(question.strip()):
        resolved = _other_group(repo, prior, delivery)
        if not resolved:
            return answer(
                "demo" if store.demo else "search",
                "Уточните, о какой группе идёт речь.",
                [],
            )
        target, found = resolved
        question = f"{question} Ответь только для группы {target}."
        if any(provider.deadline_related(m["text"]) for m in prior):
            question += " Укажи актуальный срок."
        question += (
            " Для каждого вывода в citations укажи ровно один номер сообщения"
            " об этой группе. Не цитируй общее объявление."
        )
        # The previous citation anchors the inference but must not be sent
        # as an answer candidate for the other group. Mini App retains it in
        # the previous turn. Legacy and bot revalidate it in _remember.
        anchors, prior = prior, []
        if store.demo and settings["model_enabled"]:
            excerpts = _quotes(question, found, prior, target=target)
            return answer("demo", "Демо · " + (excerpts or missing), found, quoted=True)
    elif store.demo and settings["model_enabled"]:
        text, rows = _demo(repo, question, source_ids, prior, delivery, messages)
        return answer("demo", "Демо · " + (text or missing), rows)
    elif messages is None:
        found, degraded = _retrieve(
            repo,
            question,
            source_ids,
            delivery,
            prior,
            selection_versions=selection_versions,
        )
        partial |= degraded
    else:
        found = messages
    reason = (
        "Модель отключена."
        if not settings["model_enabled"]
        else "Модель недоступна или бюджет исчерпан."
    )
    if provider.enabled(repo):
        if messages is None and found and not _allowed(repo, found, "model", delivery):
            return answer(
                "search",
                "Для этих сообщений обработка моделью запрещена. Вот результаты обычного поиска.",
                found[:5],
            )
        subjects = _SUBJECT.findall(question)
        if not subjects:
            subjects = [s for m in prior for s in _SUBJECT.findall(m["text"])]
        if subjects:
            prior = [
                m
                for m in prior
                if any(s.casefold() in m["text"].casefold() for s in subjects)
            ]
        # A digest covers the exact supplied sequence or fails as a whole.
        rows = (
            list(messages)
            if messages is not None
            else _allowed(
                repo, _unique(found[:6] + prior + found[6:]), "model", delivery
            )[:12]
        )
        if (
            messages is None
            and not subjects
            and (
                not rows
                or prior
                or re.search(
                    "новост|измен|итог|важн|обзор|произош|решил", question.casefold()
                )
            )
        ):
            rows = _unique(rows + _recent(repo, source_ids, delivery))[:12]
        if rows and _valid(repo, rows, "model", delivery):
            # Retrieval may have observed a replacement selection. Never
            # hold the snapshot over inference, which can take seconds.
            check_scope()
            try:
                text = provider.chat(
                    repo,
                    rows,
                    question,
                    delivery=delivery,
                    previous=prior,
                    digest=messages is not None,
                )
                if format_only:
                    return format_answer("ai", rows, text)
                if target and (
                    not text
                    or _labels(text) - {target.casefold()}
                    or any(
                        _labels(rows[int(n) - 1]["text"]) != {target.casefold()}
                        for n in re.findall(r"\[(\d+)\]", text)
                    )
                ):
                    raise provider.InvalidEvidence("Уточните группу.")
                return answer(
                    "ai", text if messages is not None else (text or missing), rows
                )
            except provider.InvalidEvidence:
                if messages is not None:
                    return answer(
                        "search", "Не удалось подтвердить выводы по сообщениям.", rows
                    ) | {"reason": "invalid_evidence"}
                if format_only:
                    return format_answer("search", rows)
                excerpts = _quotes(question, rows, prior, target=target)
                return answer(
                    "search",
                    (
                        "Не удалось подтвердить выводы. Проверьте исходные сообщения.\n"
                        + excerpts
                    ).strip(),
                    rows,
                    quoted=bool(excerpts),
                )
            except provider.Unavailable as exc:
                if messages is not None and isinstance(exc, provider.BudgetExceeded):
                    return answer("search", str(exc), rows) | {"reason": "budget"}
                reason = str(exc)
        elif not found:
            return answer("ai", missing, [])
        else:
            reason = "Для этих сообщений обработка моделью запрещена."
    if (
        messages is not None
        and settings["model_enabled"]
        and settings["daily_budget_usd"] == 0
    ):
        return answer("search", "Дневной бюджет модели не задан.", found) | {
            "reason": "budget"
        }
    return answer(
        "search",
        reason
        + (
            " Вот результаты обычного поиска."
            if found
            else " Попробуйте поиск по другим словам."
        ),
        found[:5],
    )
