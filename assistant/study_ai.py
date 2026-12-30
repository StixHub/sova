"""Ground Russian answers in cited analyses and permitted original messages.

The query planner only sees the owner's question. All original excerpts go
through the same source, date and topic scope as the local search.
"""

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import answer_markup, lifecycle, study, study_lookup, study_notes
from . import study_writer as writer
from .links import message_link
from .store import _iso, _now
from .study_dates import calendar_query
from .study_materials import topic_names
from .study_text import MSK, _hits, _terms, _time, clean, subjects
from .study_updates import Updates

# Rank English-language reports alongside Russian ones, including changes to
# exams and previous announcements. These terms never determine an answer.
_TERMS = (
    (r"экзам|зач[её]т", "exam examination test"),
    (r"подготов|готовить", "preparation prepare practice"),
    (r"балл|оцен|результат", "grade scoring score marks results"),
    (r"расписан|время|когда", "time schedule"),
    (r"посещ", "attendance"),
    (r"практик|стажиров", "internship practice"),
    (r"диплом|вкр|защит", "thesis defense"),
    (r"формат|правил", "format rules"),
    (r"дедлайн|срок|сда[чтв]", "deadline submission due"),
    (r"проект", "project"),
    (r"задан|домашк", "assignment homework"),
)
_EXACT = re.compile(
    r"^(?:а |и )?(?:кто (?:это )?(?:написал|сказал|прислал)|откуда|(?:покажи |дай |где )?источник|дай ссылк|ссылк[ау]|какое сообщение|покажи оригинал)"
)
_UNSAFE = re.compile(
    r"(?i)(?:[a-z]+://|(?:t|telegram)\.me/|@\w|[\x00-\x08\x0b-\x1f\u202a-\u202e\u2066-\u2069])"
)
_ENGLISH = re.compile(r"(?i)\b[a-z]{2,}(?:[ ,.:;-]+[a-z]{2,}){3,}\b")
_DISPUTED = re.compile(
    r"расход|расхожд|противореч|разн\w* дат|дат\w* не совпад|conflict|disagree|disput"
)
_COMMANDS = {
    "/today": "Что сейчас важно по учёбе?",
    "/deadlines": "Какие у меня ближайшие сроки сдачи?",
    "/thesis": "Что нужно сделать по ВКР и практике?",
    "/archive": "Что известно по учебному архиву?",
}


def enabled(repo, *, digest=False):
    options = getattr(repo.config, "installation", None)
    if options and (
        not options.model
        or not (options.model.digests if digest else options.model.questions)
    ):
        return False
    return bool(getattr(repo.config, "study_proxy", "") and repo.store.study_archive())


def natural(question):
    text = question.lower().strip()
    if text.startswith("/"):
        return text.split()[0].split("@")[0] in _COMMANDS
    if study_notes.personal_question(text) is not None or _EXACT.search(text):
        return False
    return not (
        study._choose(text)[0] == "files"
        and re.search(
            r"найди|покажи|пришли|скинь|дай |список|какие (?:есть )?(?:файл|материал)|^(?:файлы|материалы|лекции)",
            text,
        )
    )


def _local(stamp):
    if not stamp or len(stamp) == 10:
        return stamp
    return datetime.fromisoformat(stamp).astimezone(MSK).isoformat(timespec="minutes")


@dataclass
class Entry:
    fid: str | None
    fact: writer.Fact
    evidence: list
    dependencies: set
    generation: str | None = None


class Evidence(list):
    """Keep revocation metadata out of the list of messages shown to the owner."""

    def __init__(self, rows, records):
        super().__init__(rows)
        self.analysis_inputs = set().union(*(e.dependencies for e in records))


def _rank(candidate, scope, terms, dates, prior, now):
    base, _, row, info, refs, activity = candidate
    title = subjects(info["title"])
    text = subjects(info["summary"])
    subject = subjects(scope[refs[0][0]]["subject"])
    score = (
        base
        + 20 * _hits(terms, title)
        + 12 * _hits(terms, text)
        + 18 * _hits(terms, subject)
    )
    if any(v in prior for _, _, v in refs):
        score += 65
    for stamp in (info["event_at"], info["deadline_at"]):
        if not stamp:
            continue
        day = study._day_msk(stamp)
        if dates and day in dates:
            score += 65
        if study._future(stamp, now) and day <= now.astimezone(MSK).date() + timedelta(
            days=3
        ):
            score += 18
    if row["origin"] == "map":
        score -= 20
    age = max(0, (now - datetime.fromisoformat(activity)).days)
    return score + max(0, 14 - age * 2), activity


def _section(rights, topic, courses):
    # Use topic text only locally. The proxy can see a generic section type
    # and the operator's approved course labels, never Telegram topic names.
    label = rights.get("subject", "") if rights["role"] != "telegram" else ""
    text = subjects(topic)
    if "объявлен" in text:
        return "notice", label
    if re.search(r"вопрос[\s–—-]+ответ", text):
        return "qa", label
    for course in courses:
        terms = _terms(subjects(course))
        if terms and _hits(terms, text) == len(terms):
            return "subject", course
    return "chat", label


def _earlier_announcements(db, eligible, terms, options, now, reminded):
    """Keep conditions from a notice when a later chat paraphrases a due date."""
    if not reminded or not options:
        return []

    def date(info):
        stamp = info["deadline_at"] or info["event_at"]
        return study._day_msk(stamp) if stamp else None

    dates = {date(c[3]) for c in options[:16]} - {None}
    if not dates:
        return []
    current = {c[2]["id"] for c in options}
    previous = study._candidates(
        db, eligible, "briefing", terms, now, now - timedelta(days=7)
    )
    return [
        c
        for c in previous
        if c[2]["id"] not in current
        and date(c[3]) in dates
        and eligible[c[4][0][0]]["role"] not in ("discussion", "group")
        and all(v in reminded for _, _, v in c[4])
    ][:4]


def _disputed_dates(db, eligible, options, now, digest):
    """Include relevant documented conflicts even outside the news window."""
    events = []
    for candidate in options[:16]:
        info = candidate[3]
        stamp = info["event_at"] or info["deadline_at"]
        if stamp and study._future(stamp, now):
            events.append(subjects(info["title"] + " " + info["summary"]))
    if not events:
        return []
    history = study._candidates(db, eligible, "archive", [], now) if digest else options
    result = []
    for candidate in history:
        row, info = candidate[2:4]
        title = subjects(info["title"])
        if row["origin"] != "map" or not _DISPUTED.search(title):
            continue
        # A coinciding date or the word "exam" alone is not a subject match.
        terms = [
            t
            for t in _terms(title)
            if len(t) >= 4 and not t.startswith(("дат", "срок", "разн", "расход"))
        ]
        if any(_hits(terms, event) >= 2 for event in events):
            result.append(candidate)
        if len(result) == 2:
            break
    return result


def _collect(repo, db, scope, question, now, previous, since, seen, reminded):
    digest = since is not None
    prior = {m["version"] for m in previous}
    text = subjects(question)
    dates, _ = calendar_query(text, now)
    terms = _terms(text)
    if not digest:
        for pattern, extra in _TERMS:
            if re.search(pattern, text):
                terms.extend(extra.split())
    omit = study._exclusions(db)
    eligible = scope
    if not eligible:
        return [], []
    names = topic_names(db, eligible)
    courses = sorted(
        {
            r["subject"]
            for r in eligible.values()
            if r.get("subject") and r["role"] in ("group", "seminar")
        }
    )
    changes = Updates(
        repo, db, eligible, terms, now, since, seen, lambda s: study._muted(omit, s)
    )
    options = study._candidates(
        db,
        eligible,
        "briefing" if digest else "archive",
        terms if digest else [],
        now,
        since,
        seen,
        reminded=reminded,
    )
    context = set()
    if digest:
        prior_notices = _earlier_announcements(
            db, eligible, terms, options, now, reminded
        )
        context = {c[2]["id"] for c in prior_notices}
        options[4:4] = prior_notices
    else:
        options.sort(
            key=lambda c: _rank(c, eligible, terms, dates, prior, now), reverse=True
        )
    if conflicts := _disputed_dates(db, eligible, options, now, digest):
        conflict_ids = {c[2]["id"] for c in conflicts}
        options = [c for c in options if c[2]["id"] not in conflict_ids]
        options[4:4] = conflicts
    records = []
    used = set()
    notices = {}
    size = 0
    for _, _, row, info, refs, activity in options:
        if (
            activity > _iso(now)
            or row["updated"] > _iso(now)
            or study._muted(omit, info["title"] + " " + info["summary"])
        ):
            continue
        # A summary can already cite both the original and the correcting reply.
        # Only a *later*, unincorporated change warrants a separate excerpt.
        versions = [v for _, _, v in refs]
        corrections = [
            m for m in changes.corrections(refs) if m["version"] not in versions
        ]
        if corrections:
            for m in corrections:
                if (
                    m["version"] not in seen
                    and not study._muted(omit, m["text"])
                    and (
                        digest
                        or _hits(terms, subjects(info["title"]))
                        or prior.intersection(v for _, _, v in refs)
                    )
                ):
                    notices[m["version"]] = m
            continue
        rights = eligible[refs[0][0]]
        dependencies = {
            v
            for (v,) in db.execute(
                "SELECT version FROM study_dependency WHERE fid=?", (row["id"],)
            )
        } | set(versions)
        if len(dependencies) > 500:
            continue
        rows = study._sources(repo, db, eligible, sorted(dependencies))
        if not rows:
            continue
        lookup = {m["version"]: m for m in rows}
        evidence = [lookup[v] for v in versions]
        evidence.sort(
            key=lambda m: (
                eligible[m["source_id"]]["role"] in ("discussion", "group"),
                not message_link(m),
                -_hits(_terms(info["title"]), m["text"]),
            )
        )
        first = lookup[versions[0]]
        section, label = _section(
            rights, names.get((first["source_id"], first["topic_id"]), ""), courses
        )
        fact = writer.Fact(
            section=section,
            title=clean(info["title"], 1200),
            summary=clean(info["summary"], 1200),
            role=rights["role"],
            subject=clean(label, 100),
            activity=_local(activity),
            historical=row["origin"] == "map",
            previous=bool(prior.intersection(versions)),
            already_reported=row["id"] in context,
            event_at=_local(info["event_at"]),
            deadline_at=_local(info["deadline_at"]),
            kind=info["kind"],
            urgency=info["urgency"],
            status=info.get("status"),
        )
        key = (fact.title, fact.summary, fact.subject)
        if key in used:
            continue
        length = len(fact.model_dump_json(exclude_defaults=True))
        if size + length > 17500:
            break
        records.append(Entry(row["id"], fact, evidence, dependencies))
        size += length
        used.add(key)
        if len(records) >= (16 if digest else 32):
            break
    if digest or study._choose(question)[0] == "today":
        for m in changes.fresh({m["version"] for e in records for m in e.evidence})[:2]:
            notices[m["version"]] = m
    return records, list(notices.values())[:4]


def _recheck(repo, source_ids, delivery, records, check_scope):
    if check_scope:
        check_scope()
    with repo.store._db() as db:
        scope = study._scope(db, source_ids, delivery=delivery)
        ids = {e.fid for e in records if e.fid is not None}
        for e in records:
            if e.fid is None:
                sid = e.evidence[0]["source_id"]
                if sid not in scope or lifecycle.generation(db, sid) != e.generation:
                    raise PermissionError
        # A fact ID binds the published fields and exact citation versions.
        if (
            len(ids)
            != db.execute(
                "SELECT count(*) FROM study_fact WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(ids)),),
            ).fetchone()[0]
        ):
            raise PermissionError
        versions = sorted(set().union(*(e.dependencies for e in records)))
        for start in range(0, len(versions), 500):
            if not study._sources(repo, db, scope, versions[start : start + 500]):
                raise PermissionError


def _russian(text):
    return bool(
        re.search("[а-яё]", text, re.IGNORECASE)
        and not _ENGLISH.search(answer_markup.prose(text))
        and answer_markup.supported(text)
        and not _UNSAFE.search(text)
    )


class _UnsupportedNumber(writer.Unavailable):
    """The language is usable but a time or quantity does not have evidence."""


def _validate(text, entries, now, *, report=False):
    if not _russian(text):
        raise writer.Unavailable
    support = " ".join(
        e.fact.model_dump_json(
            exclude_defaults=True,
            # A publication timestamp can answer a chat question, but cannot
            # establish a deadline in a report about the message.
            exclude={"thread", "activity"}
            if report and e.fact.role == "telegram"
            else {"thread"},
        )
        for e in entries
    )
    for clock in re.findall(r"(?<!\d)([012]?\d:[0-5]\d)\b", text):
        if clock not in support:
            raise _UnsupportedNumber
    # Guard explicit quantities and dates, including hallucinated room numbers.
    numbers = {int(x) for x in re.findall(r"\d+", support + " " + now[:10])}
    # A leading list marker is formatting. Still check every number in the step.
    content = re.sub(r"(?m)^ {0,3}\d{1,2}[.)]\s+", "", answer_markup.prose(text))
    if any(int(x) not in numbers for x in re.findall(r"\d+", content)):
        raise _UnsupportedNumber


def _citation_words(text):
    text = subjects(text)
    text = re.sub(r"\bsmart\s*lms\b", "smartlms", text)
    text = re.sub(r"\bgoogle\b", "гугл", text)
    return re.sub(r"\bexcel\b", "эксель", text)


def _citation(text, entry):
    """Choose the relevant original within a cited analysis, entirely locally."""
    rows = entry.evidence
    if len(rows) == 1:
        return rows
    claim = _citation_words(text)
    words = {w for sentence in re.split(r"[.!?]", claim) for w in _terms(sentence)}
    prohibition = re.compile(r"\b(?:нельзя|запре\w+|не разреш\w+|не допуска\w+)\b")
    asks = re.search(r"спрашива|вопрос\w* (?:о|про)|интересова", claim)

    def score(row):
        body = _citation_words(clean(row["text"], 4096))
        shared = _hits(words, body)
        if not shared:
            return 0
        # A question can share more words with the answer than a short
        # correction or prohibition. Prefer the actual reply in that case.
        if prohibition.search(claim) and prohibition.search(body):
            shared += 4
        if "?" in body:
            shared += 1 if asks else -2
        return shared

    # A historical analysis may span many chats. Preserve the authoritative
    # source chosen during collection instead of promoting a student recap.
    candidates = [m for m in rows if m["source_id"] == rows[0]["source_id"]]
    best = max(candidates, key=score)
    if best is rows[0] or score(best) <= 0:
        return rows
    return [best, *(m for m in rows if m is not best)]


def _render(blocks, limit=None):
    """Assign one clickable primary message to each cited analysis, in text order."""
    from .digests import _units

    lines = []
    cited = {}
    sources = {}
    for text, groups, *extra in blocks:
        anchors = extra[0] if extra else []
        pending = cited.copy()
        nums = {}
        for i, rows in enumerate(groups):
            key = rows[0]["version"]
            n = pending.setdefault(key, len(pending) + 1)
            nums.setdefault(n, anchors[i] if i < len(anchors) else "")
        line = answer_markup.cite(text, nums.items())
        if limit is not None and _units("\n\n".join([*lines, line])) > limit:
            break
        cited = pending
        for rows in groups:
            sources.update((m["version"], m) for m in rows)
        lines.append(line)
    primary = [sources.pop(k) for k in cited]
    return "\n\n".join(lines), [*primary, *sources.values()]


def _blocks(result, records, now, *, digest=False):
    if result.clarification and result.items:
        raise writer.Unavailable
    blocks = []
    printed = set()
    for item in result.items:
        if max(item.refs) > len(records) or len(set(item.refs)) != len(item.refs):
            raise writer.Unavailable
        selected = [records[n - 1] for n in item.refs]
        if all(
            r.fact.already_reported or (digest and r.fact.historical) for r in selected
        ):
            continue
        _validate(item.text, selected, now, report=digest)
        if item.text not in printed:
            blocks.append(
                (item.text, [_citation(item.text, r) for r in selected], item.anchors)
            )
            printed.add(item.text)
    return blocks


def _merge(records, originals, scope, versions, previous, digest):
    """Preserve direct matches alongside earlier notices and conflicting dates."""
    prior = {m["version"] for m in previous}
    chats = {}
    raw = []
    for row, text in originals:
        sid = row["source_id"]
        key = (sid, row["topic_id"])
        role = scope[sid]["role"]
        fact = writer.Fact(
            activity=_local(row["sent_at"]),
            role=role,
            kind="original",
            title=text,
            thread=chats.setdefault(key, len(chats) + 1),
            previous=row["version"] in prior,
            subject=clean(scope[sid].get("subject", ""), 100)
            if role != "telegram"
            else "",
        )
        raw.append(Entry(None, fact, [row], {row["version"]}, versions[sid]))
    budget = 17500
    limit = 16 if digest else 32
    result = []
    for entry in records[:4] + raw[: limit // 2] + records[4:] + raw[limit // 2 :]:
        amount = len(entry.fact.model_dump_json(exclude_defaults=True))
        if amount > budget:
            continue
        result.append(entry)
        budget -= amount
        if len(result) >= limit:
            break
    return result


def compose(
    repo,
    question,
    source_ids,
    *,
    delivery,
    previous=(),
    previous_question="",
    now=None,
    since=None,
    seen=(),
    reminded=(),
    check_scope=None,
    max_units=None,
    on_progress=None,
):
    """Keep lookup and synthesis outside database transactions."""
    started = time.monotonic()
    now = now or _now()
    if not since and question.strip().startswith("/"):
        command, *args = question.strip().split(maxsplit=1)
        commands = _COMMANDS
        if getattr(repo.config, "installation", None):
            commands = _COMMANDS | {
                "/today": "Что сейчас важно в моих чатах?",
                "/archive": "Что известно по моему архиву?",
                "/deadlines": "Какие у меня ближайшие сроки?",
            }
        if prompt := commands.get(command.casefold().split("@")[0]):
            question = " ".join([prompt, *args])[:4000]
    with repo.store._db() as db:
        scope = study._scope(db, source_ids, delivery=delivery)
        versions = {s: lifecycle.generation(db, s) for s in scope}
    if not scope:
        return None
    if check_scope:
        check_scope()
    plan = (
        writer.Output(items=[])
        if since
        else study_lookup.plan(
            question, previous_question if previous else "", _local(_iso(now))
        )
    )
    with repo.store._db() as db:
        scope = study._scope(db, source_ids, delivery=delivery)
        if versions != {s: lifecycle.generation(db, s) for s in scope}:
            raise PermissionError
        records, corrections = _collect(
            repo, db, scope, question, now, previous, since, seen, reminded
        )
        start, end = study_lookup.date_range(plan, now, since)
        if start and not since:
            # Publication windows constrain both direct hits and the primary
            # messages underlying any review included alongside them.
            records = [
                e
                for e in records
                if all(start <= m["sent_at"] <= end for m in e.evidence)
            ]
            corrections = [m for m in corrections if start <= m["sent_at"] <= end]
        originals = study_lookup.find(
            repo,
            db,
            scope,
            question,
            now,
            previous,
            since,
            seen,
            plan,
            limit=16 if since else 32,
        )
        # Corrections and the sources behind the best analyses are also
        # primary evidence. Supply their actual words, not just a forecast.
        support = corrections + [
            m
            for e in records[:4]
            for m in e.evidence[:2]
            if not since or (m["sent_at"] >= _iso(since) and m["version"] not in seen)
        ]
        omit = study._exclusions(db)
        excerpts = {
            m["version"]: (m, clean(m["text"], 1200))
            for m in support
            if m["sent_at"] <= _iso(now) and not study._muted(omit, m["text"])
        }
        # Keep the query-centred excerpt if an original is long.
        excerpts.update({m["version"]: (m, text) for m, text in originals})
        first = {m["version"] for m in corrections}
        direct = {m["version"] for m, _ in originals[:8]}
        indexed = [*excerpts.values()]
        indexed.sort(
            key=lambda pair: (
                pair[0]["version"] not in first,
                pair[0]["version"] not in direct,
            )
        )
        records = _merge(records, indexed[:32], scope, versions, previous, bool(since))
    fresh = [
        r
        for r in records
        if not (r.fact.already_reported or (since and r.fact.historical))
    ]
    if not fresh:
        if start and not since:
            return (
                "За этот период в выбранных чатах не нашла подходящих сообщений.",
                Evidence([], []),
                None,
            )
        return None
    req = writer.Request(
        task="digest" if since else "answer",
        question=question,
        now=_local(_iso(now)),
        since=_local(_iso(since)) if since else None,
        previous_question=previous_question[:700]
        if any(e.fact.previous for e in records)
        else "",
        facts=[e.fact for e in records],
    )
    _recheck(repo, source_ids, delivery, records, check_scope)
    engine = writer.MODEL
    last = ""

    def preview(value, unfinished):
        nonlocal last
        try:
            parts = _blocks(value, records, req.now)
        except (writer.Unavailable, ValueError):
            return
        if not parts:
            return
        # Avoid an unclosed emphasis marker or half a table in the bubble.
        tail = parts[-1][0]
        if unfinished and (
            "|" in tail
            or any(tail.count(mark) % 2 for mark in ("**", "*", "_", "`", "~~"))
        ):
            return
        plain = "\n\n".join(block[0] for block in parts)
        if plain == last:
            return
        _recheck(repo, source_ids, delivery, records, check_scope)
        # Web previews are plain Markdown. Links are attached when the turn
        # commits. Telegram can already render links for completed paragraphs.
        text, sources = _render(parts[:-1] if unfinished else parts)
        if unfinished:
            text = "\n\n".join(filter(None, (text, tail)))
        on_progress(
            {
                "plain": plain,
                "text": text,
                "sources": sources,
                "mode": "archive",
                "partial": False,
                "engine": engine,
            }
        )
        last = plain

    def write(data):
        if on_progress and not since:
            return writer.request(data, on_progress=preview)
        return writer.request(data)

    try:
        result = write(req)
        try:
            blocks = _blocks(result, records, req.now, digest=bool(since))
        except _UnsupportedNumber:
            # Leave room for one full writer deadline and the HTTP response
            # within the Mini App's 60-second timeout. Never resend bad output.
            if time.monotonic() - started > 16:
                raise
            _recheck(repo, source_ids, delivery, records, check_scope)
            result = write(req.model_copy(update={"literal_numbers": True}))
            blocks = _blocks(result, records, req.now, digest=bool(since))
        if not blocks and not since:
            if (
                result.clarification
                and _russian(result.clarification)
                and not re.search(r"\d", result.clarification)
            ):
                missing = result.clarification
            else:
                missing = "В выбранных чатах не нашла подтверждения. Уточни предмет или дату, и я проверю ещё раз."
        else:
            missing = "Важных обновлений за этот период не нашла."
    except (writer.Unavailable, ValueError):
        if on_progress and not since and not delivery:
            # Leave the request ID reusable. A provider interruption must
            # never create a turn or become the context of a follow-up.
            raise writer.Unavailable from None
        engine = None
        missing = "Не удалось проверить ответ ИИ. Попробуй ещё раз или открой поиск по сообщениям."
        blocks = []
        if since:
            for e in fresh[:4]:
                text = e.fact.title if _russian(e.fact.title) else "Новое сообщение"
                stamp = e.fact.deadline_at or e.fact.event_at
                if stamp:
                    text += " · " + _time(stamp)
                blocks.append((text, [e.evidence]))
    _recheck(repo, source_ids, delivery, records, check_scope)
    inputs = records if engine else []
    if not blocks:
        return missing, Evidence([], inputs), engine
    prefix = "" if engine else "ИИ недоступен. Показываю источники без пересказа.\n\n"
    # A release records listed sources as already covered. Do not mark the
    # sources of a paragraph that did not fit in the Telegram message.
    body, evidence = _render(
        blocks, max_units - len(prefix) if max_units is not None else None
    )
    return prefix + body, Evidence(evidence, inputs), engine
