"""Bounded searches over original messages. The writer never receives SQL or an index."""

import json
import re
from datetime import datetime, timedelta

from . import study, study_writer
from .search import normalize
from .store import _iso
from .study_text import MSK, _hits, _terms, clean, subjects


# Keep the owner-provided query separate from retrieved content. The planner
# can propose plain words and dates only. It cannot change the approved scope.
def plan(question, previous, now):
    try:
        result = study_writer.request(
            study_writer.Request(
                task="lookup",
                now=now,
                question=question,
                previous_question=previous[:700],
                facts=[],
            )
        )
        if not result.items and not result.clarification:
            return result
    except (study_writer.Unavailable, ValueError):
        pass
    return study_writer.Output(items=[])


def date_range(plan, now, since):
    start = _iso(since) if since else ""
    end = _iso(now)
    if not since and plan.start_day and plan.end_day:
        try:
            a = datetime.strptime(plan.start_day, "%Y-%m-%d").replace(tzinfo=MSK)
            b = datetime.strptime(plan.end_day, "%Y-%m-%d").replace(tzinfo=MSK)
            if a <= b and a <= now:
                start = _iso(a)
                end = min(end, _iso(b + timedelta(days=1, microseconds=-1)))
        except (ValueError, OverflowError):
            pass
    return start, end


def _variants(question, plan):
    # The planner may suggest a synonym or abbreviation. Keep both that and
    # the user's literal wording. normalize() yields only alphanumeric tokens.
    result = []
    for query in [question, *plan.searches]:
        words = _terms(subjects(query))
        if query != question and not words:
            words = normalize(query, False).split()
        group = [t[:56] for t in words if len(t) >= 2 or t.isdigit()][:8]
        if group and group not in result:
            result.append(group)
    return result


def _expression(words, join):
    return join.join(
        '"' + word + '"' + ("*" if len(word) >= 4 else "") for word in words
    )


def _window(text, terms):
    if len(text) > 1200:
        hay = text.casefold().replace("ё", "е")
        points = [hay.find(t) for t in terms if len(t) > 2 and t in hay]
        if points:
            # Preserve a specific answer towards the end of a long post.
            pos = max(points, key=lambda n: sum(abs(p - n) < 500 for p in points))
            start = max(0, min(len(text) - 1190, pos - 420))
            if start:
                text = "…" + text[start:]
    return clean(text, 1200)


def find(repo, db, scope, question, now, previous, since, seen, plan, *, limit):
    """Rank across the retained index first, then fetch verified context.

    Each candidate, including the parent of a reply and adjacent posts, is
    filtered through the Store's scope, topic, retention and date predicates.
    """
    if not scope:
        return []
    ids = list(scope)
    start, end = date_range(plan, now, since)
    omit = study._exclusions(db)
    groups = _variants(question, plan)
    terms = list(dict.fromkeys(t for g in groups for t in g))
    recent = not groups or plan.recent
    skip = set(seen)
    prior = {m["version"] for m in previous if m["source_id"] in scope}

    def read(*, where="1", params=(), **kw):
        return repo.store._read(
            db,
            source_ids=ids,
            operation="archive",
            where=f"m.sent BETWEEN ? AND ? AND ({where})",
            params=(start, end, *params),
            **kw,
        )

    def usable(m):
        return (
            m["version"] not in skip
            and m["text"].strip()
            and not study._muted(omit, m["text"])
        )

    candidates = {}

    def offer(rows, bonus):
        for i, m in enumerate(rows):
            key = m["version"]
            if not usable(m):
                continue
            weight = bonus + 1 / (1 + i / 5)
            if key not in candidates or candidates[key][0] < weight:
                candidates[key] = (weight, m)

    if prior and not since:
        offer(
            read(
                where="m.version IN (SELECT value FROM json_each(?))",
                params=(json.dumps(sorted(prior)),),
                limit=8,
            ),
            3,
        )
    for words in groups:
        match = _expression(words, " AND ")
        offer(
            read(match=match, order="rank,m.sent DESC,m.seq DESC", limit=18),
            4 if len(words) > 1 else 2,
        )
        offer(read(match=match, limit=8), 3 if len(words) > 1 else 1.8)
    if len(terms) > 1:
        offer(
            read(
                match=_expression(terms, " OR "),
                order="rank,m.sent DESC,m.seq DESC",
                limit=70,
            ),
            1,
        )
    if recent or (since and not candidates):
        # Even with a noisy chat, keep a place for each quieter source.
        offer(
            read(
                balanced=True,
                limit=min(500, max(120, len(ids))),
            ),
            1.5 if recent else 0,
        )
    if not candidates:
        return []

    def score(candidate):
        base, m = candidate
        age = max(
            0, (now - datetime.fromisoformat(m["sent_at"])).total_seconds() / 86400
        )
        n = _hits(terms, subjects(m["text"])) if terms else 0
        body = m["text"]
        importance = 0
        if recent or since:
            importance = min(len(body), 160) / 320
            if re.search(
                r"срок|встреч|решил|важно|договор|перен|отмен|до \d|экзамен|сдать|дедлайн",
                body,
                re.IGNORECASE,
            ):
                importance += 1.2
        return (
            base + min(5, n) * 1.25 + importance + 1.6 / (1 + age / 7),
            m["sent_at"],
            m["seq"],
        )

    hits = sorted(candidates.values(), key=score, reverse=True)
    distinct = set()
    rows = []

    def add(m):
        key = (m["source_id"], m["topic_id"], m["text"].strip())
        if key not in distinct and usable(m):
            distinct.add(key)
            rows.append(m)

    for _, m in hits:
        add(m)
        if len(rows) >= limit:
            break
    if not since and rows:
        # Use exact parent/child relations even when the answer arrived days
        # later. Also retain nearby replies without Telegram's Reply metadata.
        roots = rows[: min(5, max(1, limit // 3))]
        keys = json.dumps([[m["source_id"], m["id"]] for m in roots])
        context = read(
            where="""m.seq IN (
                SELECT item.seq FROM (
                    SELECT r.sid,r.mid FROM json_each(?) j JOIN study_row r
                    ON r.sid=json_extract(j.value,'$[0]') AND r.reply=json_extract(j.value,'$[1]')
                    UNION ALL
                    SELECT r.sid,r.reply FROM json_each(?) j JOIN study_row r
                    ON r.sid=json_extract(j.value,'$[0]') AND r.mid=json_extract(j.value,'$[1]')
                ) k CROSS JOIN data_message item ON item.sid=k.sid AND item.mid=k.mid
            )""",
            params=(keys, keys),
            limit=12,
        )
        topics = {(m["source_id"], m["topic_id"]) for m in roots}
        top = rows[: min(4, max(1, limit // 2))]
        for m in context:
            if (m["source_id"], m["topic_id"]) in topics:
                top.append(m)
        for pivot in roots[:2]:
            sid, topic, stamp, seq = (
                pivot[k] for k in ("source_id", "topic_id", "sent_at", "seq")
            )
            when = datetime.fromisoformat(stamp)
            for op, direction in ((">", "ASC"), ("<", "DESC")):
                top.extend(
                    read(
                        where=f"""m.sid=? AND m.topic IS ? AND m.sent BETWEEN ? AND ?
                    AND (m.sent,m.seq){op}(?,?)""",
                        params=(
                            sid,
                            topic,
                            stamp if op == ">" else _iso(when - timedelta(minutes=40)),
                            stamp if op == "<" else _iso(when + timedelta(minutes=40)),
                            stamp,
                            seq,
                        ),
                        order=f"m.sent {direction},m.seq {direction}",
                        limit=2,
                    )
                )
        ordered = top + rows
        rows = []
        distinct.clear()
        for row in ordered:
            add(row)
            if len(rows) >= limit:
                break
    return [(m, _window(m["text"], terms)) for m in rows]
