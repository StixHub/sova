"""Look for new notices while the separately published study summary catches up."""

import json
import re
from datetime import timedelta

from .store import _iso
from .study_materials import topic_names
from .study_text import ROLES, _hits, _time, clean, subjects

_CHANGE = re.compile(
    r"\b(?:отмен(?:или|[её]н[аы]?|яется|яем|ена|ены)|перен(?:если|есен[аоы]?|осим|осится)|"
    r"продл(?:или|ен[аоы]?|яем)|неактуальн\w*|утратил\w* силу|(?:нов\w*|изменил\w*) (?:дат\w*|срок\w*))\b"
)
_UNCERTAIN = re.compile(
    r"\?|(?:^|\s)(?:не|вроде|вероятно|возможно|наверное|если|хотят|предлагаю|могут|надеюсь)\s+(?:\w+ ){0,2}(?:отмен|перен|продл|измен)"
)
_SUBJECT = re.compile(
    r"срок|дедла[йи]н|сда[чвт]|заяв[кол]|регистрац|экзамен|семинар|пар[ыуе]\b|зачет|консультац|заняти|защит|вкр|практик|контрольн|расписани|прислат|загрузит"
)
_DATE = re.compile(
    r"(?:\bдо\s+\d|\b\d\d?[:./]\d\d?\b|\b\d\d? (?:январ|феврал|март|апрел|мая|июн|июл|август|сентябр|октябр|ноябр|декабр)|завтра|сегодня)"
)
_TRUSTED = {"official", "seminar", "thesis"}


class Updates:
    """One bounded, scope-checked snapshot. Never infer a new date from raw text."""

    def __init__(self, repo, db, scope, terms, now, since, seen, omit):
        self.by_parent = {}
        self.notices = []
        ids = [sid for sid, rights in scope.items() if rights["role"] in _TRUSTED]
        if not ids:
            return
        names = topic_names(db, scope)
        rows = repo.store._read(
            db,
            source_ids=ids,
            operation="archive",
            where="coalesce(m.edited,m.sent) BETWEEN ? AND ?",
            params=(_iso(now - timedelta(days=7)), _iso(now)),
            order="coalesce(m.edited,m.sent) DESC,m.seq DESC",
            limit=500,
        )
        # A reviewed fact can have many more context inputs than actual citations.
        # Only a cited notice has already been explained to the reader.
        reviewed = {
            v
            for r in db.execute("SELECT refs FROM study_fact WHERE origin='review'")
            for _, _, v in json.loads(r[0])
        }
        # A long-lived future deadline may have been withdrawn weeks ago.
        # Include replies to its citations even after the news window rolls on.
        if reviewed:
            replies = repo.store._read(
                db,
                source_ids=ids,
                operation="archive",
                where="""m.seq IN (
                    SELECT child.seq FROM data_message parent
                    JOIN study_row sr ON sr.sid=parent.sid AND sr.reply=parent.mid
                    JOIN data_message child ON child.sid=sr.sid AND child.mid=sr.mid
                    WHERE parent.version IN (SELECT value FROM json_each(?))
                    AND child.topic IS parent.topic AND coalesce(child.edited,child.sent)<=?)""",
                params=(json.dumps(list(reviewed)), _iso(now)),
                order="coalesce(m.edited,m.sent) DESC,m.seq DESC",
                limit=500,
            )
            rows = list({m["version"]: m for m in [*replies, *rows]}.values())
        lower = _iso(max(since or now - timedelta(days=1), now - timedelta(days=2)))
        for m in rows:
            text = " ".join(m["text"].lower().replace("ё", "е").split())
            if _UNCERTAIN.search(text):
                continue
            changed = _CHANGE.search(text)
            if not changed and not (_DATE.search(text) and _SUBJECT.search(text)):
                continue
            sid = m["source_id"]
            pair = db.execute(
                """SELECT r.reply, coalesce(m.edited,m.sent)
                FROM study_row r JOIN data_message m ON m.sid=r.sid AND m.mid=r.mid
                WHERE r.sid=? AND r.mid=?""",
                (sid, m["id"]),
            ).fetchone()
            if not pair:
                continue
            target, activity = pair
            if target and changed:
                # A cross-topic reply or a message ID in a different chat
                # is never enough to invalidate an announcement.
                before = db.execute(
                    """SELECT version FROM data_message
                    WHERE sid=? AND mid=? AND topic IS ? AND coalesce(edited,sent)<?""",
                    (sid, target, m["topic_id"], activity),
                ).fetchone()
                if before:
                    self.by_parent.setdefault(before[0], m)
            if (
                m["version"] in seen
                or m["version"] in reviewed
                or activity < lower
                or omit(text)
                or not _SUBJECT.search(text)
            ):
                continue
            hint = scope[sid]["subject"] + " " + names.get((sid, m["topic_id"]), "")
            if terms and not _hits(terms, subjects(text + " " + hint)):
                continue
            self.notices.append(m)

    def corrections(self, refs):
        return [self.by_parent[v] for _, _, v in refs if v in self.by_parent]

    def fresh(self, excluded):
        return [
            m
            for m in self.notices
            if m["version"] not in excluded and m["version"] not in self.by_parent
        ]


def excerpt(m, scope):
    label = ROLES[scope[m["source_id"]]["role"]]
    return (
        f"{label} · без разбора · {_time(m['sent_at'])}\n«{clean(m['text'], 200)}»",
        [m],
    )
