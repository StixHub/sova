"""Answer owner questions from existing, verified study cards and source messages.

The local lookup path has no Telegram session. Optional synthesis is isolated.
"""

import json
import re
from datetime import datetime, timedelta

from . import account_catalog, study_notes
from .account_highlights import highlights
from .search import normalize
from .store import _iso, _now, _online, _permit
from .study_dates import calendar_query, mentions_period
from .study_materials import catalog, topic_names
from .study_text import MSK, ROLES, _hits, _terms, _time, clean, subjects
from .study_updates import Updates, excerpt

_FOLLOW = re.compile(
    r"^(?:а\s+)?(?:кто (?:это )?(?:написал|сказал|прислал)|откуда|(?:покажи |дай |где )?источник|дай ссылк|ссылк[ау]|какое сообщение|покажи оригинал|можно подробн|подробнее|уточни|где это|что там еще)"
)
_WHEN = re.compile(
    r"^(?:а |и )?(?:когда(?: это| именно| сдавать| сдача| сдать)?|во сколько|"
    r"к какому числу|к какой дате|какая дата|до какого числа|какой (?:там )?(?:срок|дедлайн))\s*[?!.]*$"
)
_DUE = re.compile(
    r"дедла[ий]н|срок|что (?:мне |нам |я )?(?:нужно |надо |успеть |должен )?сда[тв]|когда (?:нужно |надо )?сда|что горит|ближайш.+дат"
)
_FILES = re.compile(
    r"файл|материал|документ|конспект|слайд|презентаци|запис[ьи] (?:пар|занят|лекци)"
)
_LECTURE = re.compile(r"лекци[ияюей]")
_OVERVIEW = re.compile(
    r"что (?:у (?:меня|нас) |там )?(?:нов|важ|измен|с учеб|по учеб|делат|нужно|надо|сделат|мне|произош)|обзор|дайджест|план на|новости|как (?:у меня )?дела|обновлен|актуальн|сводк|вышк|вшэ"
)
_HISTORY = re.compile(r"семестр|архив|с начала|истори[ию]|раньше")
_AUTUMN = re.compile(r"сентябр|октябр|ноябр")
_THESIS = re.compile(r"вкр|диплом|практик|выпускн.+работ")
_SEARCH = re.compile(r"^найди|^поиск|найти сообщ|поищи|искать")


def _future(stamp, now):
    if not stamp:
        return False
    if len(stamp) == 10:
        return stamp >= now.astimezone(MSK).date().isoformat()
    return datetime.fromisoformat(stamp) >= now


def _scope(db, source_ids, *, delivery=False):
    if not _online(db) or not db.execute("SELECT 1 FROM study_binding").fetchone():
        raise PermissionError
    allowed = {}
    direct = {s for (s,) in db.execute("SELECT sid FROM account_peer WHERE managed")}
    for row in db.execute("SELECT * FROM data_dialog WHERE selection IS NOT NULL"):
        sid = row["sid"]
        if source_ids is not None and sid not in source_ids:
            continue
        rights = json.loads(row["rights"])
        if (
            rights.get("archive")
            and not row["paused"]
            and not row["restoring"]
            and _permit(row, "read")
            and (not delivery or _permit(row, "deliver"))
        ):
            allowed[sid] = rights | {"live": True} if sid in direct else rights
    return allowed


def _sources(repo, db, ids, versions):
    if not versions:
        return []
    rows = repo.store._read(
        db,
        source_ids=list(ids),
        where="m.version IN (SELECT value FROM json_each(?))",
        params=(json.dumps(versions),),
        limit=len(versions),
    )
    live = {r["version"]: r for r in rows}
    return [live[v] for v in versions] if live.keys() == set(versions) else []


def _choose(question):
    cmd, _, rest = question.strip().casefold().replace("ё", "е").partition(" ")
    cmd = cmd.split("@", 1)[0]
    if cmd.startswith("/"):
        return cmd[1:], rest
    text = question.strip().casefold().replace("ё", "е")
    for mode, pattern in (
        ("when", _WHEN),
        ("source", _FOLLOW),
        ("deadlines", _DUE),
        ("files", _FILES),
        ("files", _LECTURE),
        ("search", _SEARCH),
        ("archive", _HISTORY),
        ("archive", _AUTUMN),
        (
            "today",
            re.compile(
                r"что (?:там )?(?:нового|изменилось)|свежи[ех] (?:новости|изменения)"
            ),
        ),
        ("thesis", _THESIS),
        ("recent", re.compile(r"обсужда|что пишут|студент")),
        ("today", _OVERVIEW),
    ):
        if not pattern.search(text):
            continue
        # A dated lecture or a named day in autumn is an agenda request
        # unless the user explicitly asked for recordings, files or the archive.
        if pattern in (_LECTURE, _AUTUMN) and mentions_period(text):
            continue
        return mode, text
    return "topic", text


def needs_context(question):
    return _choose(question)[0] in ("source", "when")


def _day_msk(stamp):
    if len(stamp) == 10:
        return datetime.fromisoformat(stamp).date()
    return datetime.fromisoformat(stamp).astimezone(MSK).date()


def _muted(omit, text):
    hay = " " + normalize(text, False) + " "
    return any(
        rule and all(f" {normalize(part, False)} " in hay for part in rule)
        for rule in omit
    )


def _exclusions(db):
    omit = [json.loads(r[0]) for r in db.execute("SELECT rule FROM study_omit")]
    omit.extend(
        [r[0]] for r in db.execute("SELECT body FROM study_memo WHERE kind='done'")
    )
    return omit


def _messages(repo, db, scope, terms, mode, now, limit=4):
    if not scope or (not terms and mode != "recent"):
        return []
    ids = list(scope)
    if terms and mode in ("today", "recent", "topic"):
        hits = []
        for sid, rights in scope.items():
            if _hits(terms, subjects(rights["subject"])) == len(terms):
                hits.append([sid, None])
        for (sid, topic), title in topic_names(db, scope).items():
            if _hits(terms, subjects(title)) == len(terms):
                hits.append([sid, topic])
        if hits:
            rows = repo.store._read(
                db,
                source_ids=ids,
                operation="archive",
                where="""m.sent BETWEEN ? AND ? AND EXISTS(
                    SELECT 1 FROM json_each(?) j WHERE json_extract(j.value,'$[0]')=m.sid
                    AND (json_extract(j.value,'$[1]') IS NULL OR json_extract(j.value,'$[1]')=m.topic))""",
                params=(
                    _iso(now - timedelta(days=7)) if mode == "today" else "",
                    _iso(now),
                    json.dumps(hits),
                ),
                limit=100,
            )
            omit = _exclusions(db)
            usable = [
                m
                for m in rows
                if len(m["text"].strip()) >= 20
                and not m["text"].startswith("Файл · ")
                and not _muted(omit, m["text"])
            ]
            if mode != "recent":
                usable.sort(
                    key=lambda m: (
                        scope[m["source_id"]]["role"] in ("discussion", "group")
                    )
                )
            if usable:
                return usable[:limit]
    match = " AND ".join(
        '"' + term + '"' + ("*" if len(term) >= 4 else "") for term in terms
    )
    if mode == "today":
        rows = repo.store._read(
            db,
            source_ids=ids,
            operation="archive",
            match=match,
            limit=limit,
            where="m.sent BETWEEN ? AND ?",
            params=(_iso(now - timedelta(days=7)), _iso(now)),
        )
        omit = _exclusions(db)
        return [r for r in rows if not _muted(omit, r["text"])]
    return repo.store._read(
        db, source_ids=ids, operation="archive", match=match, limit=limit
    )


def _quote(row, rights, *, author=False):
    text = row["text"]
    who = (
        clean(row["author"], 60)
        if author
        else ROLES[rights["role"]] + " · " + clean(row["source_title"], 50)
    )
    return f"{who} · {_time(row['sent_at'])}\n«{clean(text, 440 if author else 250)}»"


def _candidates(
    db,
    scope,
    mode,
    terms,
    now,
    since=None,
    seen=(),
    *,
    dates=None,
    prior=(),
    reminded=(),
):
    ranked = []
    names = topic_names(db, scope)
    metadata = {}
    omit = _exclusions(db)
    for row in db.execute("SELECT * FROM study_fact ORDER BY updated DESC,id"):
        refs = json.loads(row["refs"])
        if not refs or any(sid not in scope for sid, _, _ in refs):
            continue
        if row["origin"] == "map" and mode != "archive":
            continue
        if mode == "when" and not any(v in prior for _, _, v in refs):
            continue
        info = json.loads(row["info"])
        rights = scope[refs[0][0]]
        role = rights["role"]
        text = info["title"] + " " + info["summary"]
        if mode in ("today", "briefing", "deadlines", "agenda", "thesis") and _muted(
            omit, text
        ):
            continue
        for sid, mid, version in refs:
            if version not in metadata:
                metadata[version] = db.execute(
                    "SELECT topic, sent, edited FROM data_message WHERE sid=? AND mid=? AND version=?",
                    (sid, mid, version),
                ).fetchone()
        if not all(metadata[v] for _, _, v in refs):
            continue
        activity = max(metadata[v]["edited"] or metadata[v]["sent"] for _, _, v in refs)
        hint = subjects(
            " ".join(
                {
                    rights["subject"],
                    *(names.get((s, metadata[v]["topic"]), "") for s, _, v in refs),
                }
            )
        )
        if mode == "thesis" and not (
            _THESIS.search((text + " " + hint).lower()) or role == "thesis"
        ):
            continue
        overlap = _hits(terms, subjects(text))
        if terms and not overlap and not _hits(terms, hint):
            continue
        deadline = info["deadline_at"]
        event = info["event_at"]
        # A registration deadline and the event itself can be different
        # days. Keep the matching one and its original meaning.
        if (
            mode == "agenda"
            and deadline
            and (_day_msk(deadline) not in dates or not _future(deadline, now))
        ):
            deadline = info["deadline_at"] = None
        stamp = deadline or event
        upcoming = _future(stamp, now)
        if mode in ("when", "agenda") and not upcoming:
            continue
        if mode == "deadlines" and (not deadline or not upcoming):
            continue
        if dates and (not stamp or _day_msk(stamp) not in dates):
            continue
        if mode in ("today", "briefing", "thesis") and stamp and not upcoming:
            continue
        if mode in ("today", "briefing"):
            if not upcoming and activity < _iso(now - timedelta(days=7)):
                continue
            if row["updated"] > _iso(now):
                continue
        if mode == "briefing":
            alert = (
                upcoming
                and _day_msk(stamp) <= now.astimezone(MSK).date() + timedelta(days=2)
                and role not in ("discussion", "group")
                and info["kind"] != "opportunity"
                and not all(v in reminded for _, _, v in refs)
            )
            if not alert and (
                activity < _iso(since) or all(v in seen for _, _, v in refs)
            ):
                continue
        # Always separate discussion from authoritative channels. A group post
        # alone never asserts that an obligation applies to this owner.
        score = (
            12 * overlap
            + 4 * _hits(terms, hint)
            + 5 * (role in ("official", "seminar", "thesis"))
            + 8 * (upcoming and bool(deadline))
            + 3 * upcoming
            + 3 * (info["urgency"] == "high")
            + 2 * (info["kind"] in {"task", "decision", "schedule"})
            + 10 * (row["origin"] == "map")
        )
        priority = (
            role in ("discussion", "group"),
            _day_msk(stamp) if stamp else None,
            stamp or "",
        )
        ranked.append((score, priority, row, info, refs, activity))
    if mode in ("deadlines", "when", "agenda"):
        ranked.sort(key=lambda t: (t[1], -t[0]))
    else:
        ranked.sort(key=lambda t: t[5], reverse=True)
        ranked.sort(key=lambda t: -t[0])
    return ranked


def _card_text(info, role, origin, updated):
    prefix = ROLES[role]
    if info["kind"] == "opportunity":
        prefix += " · необязательно"
    stamp = info["deadline_at"] or info["event_at"]
    if origin == "map":
        prefix = "Архив на " + _time(updated)[:10]
    elif stamp:
        if role in ("discussion", "group"):
            prefix += " · не подтверждено · "
        else:
            prefix += " · срок " if info["deadline_at"] else " · "
        prefix += _time(stamp)
    else:
        prefix += " · " + _time(updated)[:5]
    title = info["title"]
    summary = info["summary"]
    if summary.startswith(title):
        title = summary
    elif summary:
        title = title.rstrip(".") + " — " + summary
    return prefix + "\n" + clean(title, 270)


def _render(blocks):
    """Keep citation numbers contiguous, then append unquoted dependencies."""
    primary = {}
    sources = {}
    lines = []
    for text, rows in blocks:
        version = rows[0]["version"]
        number = primary.setdefault(version, len(primary) + 1)
        sources.update((m["version"], m) for m in rows)
        lines.append(f"{text} [{number}]")
    ordered = [sources.pop(v) for v in primary]
    return "\n\n".join(lines), [*ordered, *sources.values()]


def respond(
    repo,
    question,
    source_ids=None,
    *,
    delivery=False,
    previous=(),
    now=None,
    since=None,
    seen=(),
    reminded=(),
):
    """Return formatted text and the live, ordered evidence behind it."""
    now = now or _now()
    mode, text = _choose(question)
    dates = None
    if mode == "deadlines" or (
        not question.strip().startswith("/") and mode in ("today", "topic", "thesis")
    ):
        dates, text = calendar_query(text, now)
        if dates is not None:
            if not dates:
                return (
                    "Уточните дату или один период, например «на следующей неделе».",
                    [],
                )
            if mode != "deadlines":
                mode = "agenda"
    if mode not in {
        "today",
        "recent",
        "deadlines",
        "agenda",
        "files",
        "thesis",
        "source",
        "when",
        "archive",
        "search",
        "topic",
        "briefing",
    }:
        return "Уточните тему или напишите «Что по учёбе?» для обзора.", []
    terms = _terms(subjects(text))
    if mode == "search" and question.startswith("/"):
        terms = normalize(text, False).split()[:12]
    if mode == "topic" and not terms:
        return "Уточните тему или напишите «Что по учёбе?» для обзора.", []
    if mode == "thesis" and text and not terms:
        terms = ["вкр", "диплом", "практик"]
    if mode == "briefing" and since is None:
        raise ValueError
    blocks = []
    dependencies = set()
    confirmed = False
    with repo.store._db() as db:
        scope = _scope(db, source_ids, delivery=delivery)
        prior = []
        if mode in ("source", "when"):
            prior = _sources(repo, db, scope, [m["version"] for m in previous])
            index = re.search(
                r"(?:\[\s*|(?:источник|номер|ссылку|сообщение|№)\s+)(\d{1,4})", text
            )
            if index:
                i = int(index[1]) - 1
                if i < 0 or i >= len(prior):
                    return "В предыдущем ответе нет такого источника.", []
                prior = prior[i : i + 1]
            terms = []
        if mode == "source":
            quotes = prior[:6]
            if not quotes:
                return (
                    "Сначала задайте вопрос или уточните тему, по которой нужен источник.",
                    [],
                )
        elif mode == "files":
            return catalog(repo, db, scope, text)
        elif mode in ("search", "recent"):
            if mode == "recent" and "студент" in text:
                scope = {s: r for s, r in scope.items() if r["role"] == "discussion"}
            quotes = _messages(repo, db, scope, terms, mode, now)
        else:
            quotes = []
            seen_titles = set()
            updates = None
            if mode in (
                "today",
                "briefing",
                "deadlines",
                "agenda",
                "when",
                "thesis",
                "topic",
            ):
                omit = _exclusions(db)
                updates = Updates(
                    repo,
                    db,
                    scope,
                    terms,
                    now,
                    since,
                    seen,
                    lambda text: _muted(omit, text),
                )
            for _, _, row, info, refs, activity in _candidates(
                db,
                scope,
                mode,
                terms,
                now,
                since,
                seen,
                dates=dates,
                prior={m["version"] for m in prior},
                reminded=reminded,
            ):
                title = normalize(info["title"], False)
                if title in seen_titles:
                    continue
                if updates and (corrections := updates.corrections(refs)):
                    for m in corrections:
                        if (
                            m["version"] in dependencies
                            or m["version"] in seen
                            or _muted(omit, m["text"])
                        ):
                            continue
                        blocks.append(excerpt(m, scope))
                        dependencies.add(m["version"])
                        if len(blocks) >= 5:
                            break
                    if len(blocks) >= 5:
                        break
                    continue
                evidence = _sources(repo, db, scope, [v for _, _, v in refs])
                versions = {m["version"] for m in evidence}
                if not evidence or len(versions | dependencies) > 90:
                    continue
                # Put a stable, openable primary reference first. Keep other
                # inputs in history so edits invalidate the whole answer.
                evidence.sort(
                    key=lambda m: (
                        not m["link"],
                        -_hits(_terms(info["title"]), m["text"]),
                    )
                )
                line = _card_text(
                    info,
                    scope[evidence[0]["source_id"]]["role"],
                    row["origin"],
                    row["updated"] if row["origin"] == "map" else activity,
                )
                blocks.append((line, evidence))
                confirmed |= (
                    scope[evidence[0]["source_id"]]["role"]
                    not in ("discussion", "group")
                    and info["kind"] != "opportunity"
                )
                dependencies.update(versions)
                seen_titles.add(title)
                if len(blocks) >= 5:
                    break
            if updates and mode in ("today", "briefing"):
                fresh = updates.fresh(dependencies)[:2]
                blocks = ([excerpt(m, scope) for m in fresh] + blocks)[:5]
            if mode in ("today", "briefing"):
                live = highlights(
                    repo,
                    db,
                    scope,
                    text,
                    now,
                    since,
                    seen,
                    scheduled=mode == "briefing",
                )
                if live:
                    # Preserve the primary verified updates in a mixed folder.
                    take = min(2, len(blocks))
                    blocks = (blocks[:take] + live + blocks[take:])[:5]
                elif (
                    mode == "briefing"
                    and scope
                    and all(r.get("live") for r in scope.values())
                ):
                    return (
                        "За этот период нет новых сообщений по выбранным темам."
                        if terms
                        else "За этот период нет новых сообщений.",
                        [],
                    )
            if not blocks and mode not in ("deadlines", "agenda", "briefing", "when"):
                quotes = _messages(
                    repo,
                    db,
                    scope,
                    terms or (["вкр"] if mode == "thesis" else []),
                    mode,
                    now,
                )
        for row in quotes:
            blocks.append(
                (_quote(row, scope[row["source_id"]], author=mode == "source"), [row])
            )
    if blocks:
        body, evidence = _render(blocks)
        if mode == "agenda" and not confirmed:
            body = "В объявлениях нет подтверждённых дат на этот период.\n\n" + body
        if mode in ("deadlines", "when") and not confirmed:
            body = "Подтверждённых ближайших сроков в объявлениях не нашла.\n\n" + body
        return body, evidence
    if mode == "when":
        return (
            "Для предыдущих сообщений нет подтверждённой будущей даты. Уточните предмет или задайте вопрос о сроках.",
            [],
        )
    if mode == "agenda":
        return (
            "На этот период не нашла предстоящих событий или сроков в разборах чатов. Проверьте расписание вуза.",
            [],
        )
    if mode == "deadlines":
        return (
            "В проверенных сводках нет подходящих будущих сроков. Это не исключает изменений в чатах.",
            [],
        )
    if mode == "briefing":
        return "В проверенных сводках нет новых важных пунктов за этот период.", []
    if mode == "today" and terms:
        return (
            "За последние 7 дней нет свежих результатов по запросу. Для более ранних сообщений напишите /recent и название предмета.",
            [],
        )
    if mode == "search" and not terms:
        return "Укажите слова для поиска после /search.", []
    return (
        "Не нашла подтверждения в доступных чатах. Попробуйте указать предмет или часть сообщения.",
        [],
    )


COMMAND_HELP = (
    "/today — главное\n/deadlines — ближайшие сроки\n/thesis — ВКР и практика\n"
    "/files предмет — файлы\n/search слова — точный поиск\n/recent — последние сообщения\n"
    "/me — личные отметки\n/remember текст — сохранить заметку\n"
    "/done фраза — убрать из напоминаний пункты с этой фразой\n"
    "/forget номер — удалить отметку\n/new — сбросить контекст\n/status — свежесть и расписание"
)

_HELP = (
    "Сова · учёба\n\n"
    "Напишите «Что нового по учёбе?», «Какие сроки по ВКР?» или «Найди файлы по финансам». "
    "После ответа можно спросить «Кто написал?» или «Откуда информация?».\n\n"
    + COMMAND_HELP
    + "\n\nРаботаю с архивом и готовыми разборами. Ссылки ведут к сообщениям. "
    "Обсуждения могут расходиться с требованиями преподавателя."
)


def _personal(repo, command, argument):
    with repo.store._db(write=True) as db:
        _scope(db, None, delivery=True)
        if command == "/me":
            return study_notes.lookup(db, argument)
        if command == "/forget":
            if not re.fullmatch(r"[1-9]\d{0,14}", argument):
                return "После /forget укажите номер отметки из /me."
            if db.execute(
                "DELETE FROM study_memo WHERE id=?", (int(argument),)
            ).rowcount:
                return "Удалила отметку."
            return "Такой отметки нет."
        if not normalize(argument, False) or len(argument) > 300:
            return f"После {command} напишите от 1 до 300 символов."
        if command == "/done" and len(normalize(argument, False)) < 3:
            return "Уточните фразу для отключения напоминания."
        existing = db.execute(
            "SELECT id FROM study_memo WHERE kind=? AND body=? LIMIT 1",
            (command[1:], argument),
        ).fetchone()
        if existing:
            return f"Уже есть в личных отметках · №{existing[0]}. Удалить — /forget {existing[0]}."
        if db.execute("SELECT count(*) FROM study_memo").fetchone()[0] >= 25:
            return "Сохранено 25 отметок. Сначала удалите ненужную через /forget."
        number = db.execute(
            "INSERT INTO study_memo(kind,body,created) VALUES(?,?,?)",
            (command[1:], argument, _iso(_now())),
        ).lastrowid
        if command == "/done":
            return f"Не буду напоминать о пунктах с этой фразой. Вернуть их можно через /forget {number}."
        return f"Запомнила в личных отметках · №{number}. Посмотреть — /me."


def _status(repo):
    if not repo.store.study_archive() or not repo.store.connected():
        return "Архив не подключён или давно не обновлялся. Доступ временно закрыт."
    options = getattr(repo.config, "installation", None)
    rows = repo.state_sources() if options else repo.store.sources()
    good = sum(s["status"] == "ready" for s in rows)
    oldest = min((s["last_sync"] for s in rows if s["last_sync"]), default=None)
    parts = [
        f"Сова · на связи\nОбновлено чатов — {good} из {len(rows)}.",
        f"Сообщений в поиске — {sum(s['indexed'] for s in rows if s['status'] != 'blocked')}.",
    ]
    if options:
        from .home_usage import alive, status

        if not options.model:
            parts.append("Модель не подключена. Доступен локальный поиск.")
        else:
            model = options.model
            parts.extend(
                [
                    "Ответы с моделью "
                    + ("включены." if model.questions else "выключены."),
                    "Дайджесты с моделью "
                    + ("включены." if model.digests else "выключены."),
                ]
            )
            meter = status(options)
            if "used" in meter:
                parts.append(f"Запросов за сутки — {meter['used']} из {model.daily}.")
            if meter["status"] != "ready":
                parts.append(
                    {
                        "provider_auth": "Проверьте ключ модели.",
                        "provider_config": "Проверьте адрес API и модель.",
                        "provider_limit": "Провайдер ограничил частоту запросов.",
                        "daily_limit": "Дневной лимит модели исчерпан.",
                        "offline": "Нет связи со службой модели.",
                    }.get(meter["status"], "Сейчас запросы к модели недоступны.")
                    + (
                        " Пауза до " + _time(meter["retry_at"]) + "."
                        if meter.get("retry_at")
                        else ""
                    )
                )
            if model.background != "off":
                queued = sum(s.get("background", {}).get("queued", 0) for s in rows)
                held = sum(
                    s.get("background", {}).get("queued", 0)
                    for s in rows
                    if s["status"] in ("paused", "blocked")
                )
                complete = sum(s.get("background", {}).get("complete", 0) for s in rows)
                parts.append(
                    f"Разобрано {complete} из {complete + queued}. К разбору — {queued}, из них на паузе — {held}."
                )
                if queued > held and not alive(
                    repo.store.path.with_name("review.live"), options.revision
                ):
                    parts.append(
                        "Обработчик архива не отвечает. Проверьте запуск Совы."
                    )
                elif (
                    queued > held
                    and meter["status"] == "ready"
                    and meter.get("review_status") != "ready"
                ):
                    why = {
                        "background_limit": "Исчерпан лимит фоновых запросов",
                        "priority": "Последний запрос оставлен для чата",
                        "rate_limit": "Пауза между фоновыми запросами",
                    }.get(meter.get("review_status"), "Фоновый разбор приостановлен")
                    retry = meter.get("review_retry_at")
                    parts.append(why + (" · до " + _time(retry) if retry else "") + ".")
    elif getattr(repo.config, "study_proxy", ""):
        parts.append("Ответы с источниками и дайджесты включены.")
    if oldest and all(s["last_sync"] for s in rows):
        parts.append("Последняя общая сверка · " + _time(oldest))
    if good < len(rows):
        parts.append("Не все чаты свежие. Результаты могут быть неполными.")
    for d in repo.digests()[:10]:
        if d["enabled"]:
            zone = "МСК" if d["timezone"] == "Europe/Moscow" else d["timezone"]
            parts.append(f"{clean(d['title'], 80)} · {d['time']} {zone}")
    if not repo.digests():
        parts.append("Расписания пока не настроены.")
    account = account_catalog.snapshot(repo.store)
    if account:
        if account["status"] == "ready":
            parts.append(
                f"В списке Telegram — {account['count']}. История загружается только после выбора."
            )
        elif account["status"] == "loading":
            parts.append(f"Загружаю список Telegram. Уже найдено — {account['count']}.")
        elif account.get("retry_at"):
            parts.append(
                "Telegram ограничил запросы до " + _time(account["retry_at"]) + "."
            )
        elif account["linked"]:
            parts.append(
                "Telegram временно недоступен. Повторю подключение автоматически."
            )
        else:
            parts.append(
                "Личный Telegram не подключён. Откройте /connect для инструкции."
            )
        parts.append(
            "Читаю выбранные чаты через отдельный сеанс Совы. Из личного аккаунта ничего не отправляю."
        )
    else:
        parts.append(
            "Читаю копию учебного архива. Из личного аккаунта ничего не отправляю."
        )
    return "\n".join(parts)


def control(repo, text, *, unknown_command=None):
    """Only for the verified owner in a private Telegram chat."""
    words = text.split(maxsplit=1)
    if not words:
        return None
    command = words[0]
    arg = words[1] if len(words) > 1 else ""
    command = command.split("@", 1)[0].lower()
    if command in {"/help", "/start"}:
        notice = ""
        if getattr(repo.config, "study_proxy", ""):
            notice = "\n\nНажмите на ссылку в ответе, чтобы открыть исходное сообщение. Как используются данные, можно посмотреть в настройках Совы."
        account = account_catalog.snapshot(repo.store)
        if account:
            hint = (
                "Выбрать чаты можно в Сове. Откройте «Источники» → «Добавить источник»."
                if account["linked"]
                else "На компьютере откройте в браузере страницу подключения Совы и нажмите «Показать QR-код». Сканер в Telegram на телефоне находится в разделе «Устройства»."
            )
            return (
                "Сова · ваши чаты\n\n"
                + hint
                + "\n\nНапишите «Что нового?» или «Что по учёбе?». После ответа можно спросить «Кто написал?».\n\n"
                + COMMAND_HELP
                + "\n\nВопросы можно задавать прямо здесь. История диалогов в приложении ведётся отдельно."
                + notice
            )
        return _HELP + notice
    if command == "/status":
        return _status(repo)
    if not repo.store.study_archive() or not repo.store.connected():
        return "Архив временно недоступен. Проверьте /status."
    if command in {"/me", "/done", "/remember", "/forget"}:
        return _personal(repo, command, arg.strip())
    question = study_notes.personal_question(text.strip())
    if question is not None:
        return _personal(repo, "/me", question)
    if command.startswith("/") and command not in {
        "/today",
        "/recent",
        "/deadlines",
        "/files",
        "/search",
        "/thesis",
        "/archive",
    }:
        return unknown_command or _HELP
    return None


def briefing(repo, d, scope, partial, now, *, preview=False, check_scope=None):
    """The two daily windows share coverage, but other topics stay independent."""
    from .digests import _units

    recent = {}
    if not preview:
        with repo.store._db() as db:
            for body, created, refs in db.execute(
                """SELECT i.data,r.created,r.refs FROM digest_release r
                JOIN mini_items i ON i.kind='digest' AND i.id=r.schedule
                WHERE r.scope=? AND r.created<=? ORDER BY r.created DESC,r.rowid DESC""",
                (scope, now.isoformat()),
            ):
                if json.loads(body)["prompt"] != d["prompt"]:
                    continue
                recent.setdefault(created, set()).update(
                    v for _, _, v in json.loads(refs)
                )
    since = (
        datetime.fromisoformat(next(iter(recent)))
        if recent
        else now - timedelta(days=7)
    )
    seen = set().union(*recent.values())
    from . import study_ai

    options = {
        "delivery": d["delivery"] == "text",
        "now": now,
        "since": since,
        "seen": seen,
        "reminded": {
            v
            for t, versions in recent.items()
            if _day_msk(t) == now.astimezone(MSK).date()
            for v in versions
        },
    }
    title = clean(d["title"], 64)
    from zoneinfo import ZoneInfo

    zone = (
        ZoneInfo(d["timezone"])
        if getattr(repo.config, "installation", None) and d.get("timezone")
        else MSK
    )
    label = "МСК" if zone.key == "Europe/Moscow" else zone.key
    header = f"{title} · {now.astimezone(zone):%d.%m, %H:%M} {label}"
    if not preview and not recent:
        header += "\nПервый обзор за неделю и ближайшие даты."
    if partial:
        header += "\nЧасть чатов обновлена не полностью."
    output = None
    engine = None
    if study_ai.enabled(repo, digest=True):
        output = study_ai.compose(
            repo,
            d["prompt"],
            d["source_ids"],
            check_scope=check_scope,
            max_units=2020 - _units(header) - 2,
            **options,
        )
    if output is not None:
        text, sources, engine = output
    else:
        if getattr(repo.config, "installation", None):
            header += "\nЛокальная подборка · Без модели"
        text, sources = respond(
            repo, "/briefing " + d["prompt"], d["source_ids"], **options
        )
    # Never split an item or detach a numbered citation from the paragraph.
    parts = [header]
    for block in text.split("\n\n"):
        if _units("\n\n".join([*parts, block])) > 2020:
            break
        parts.append(block)
    output = "\n\n".join(parts)
    answer = {"text": output, "mode": "archive", "sources": sources, "partial": partial}
    if engine:
        answer["engine"] = engine
    return answer
