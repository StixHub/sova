"""Explicit local inference check using only the six fictional practice messages."""

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from assistant import answers, demo, digests, embeddings, provider, review
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store

SID = "practice"
PROMPT = "Что изменилось и какие вопросы остались открытыми?"
QUESTIONS = [
    ("Когда П-21 сдаёт отчёт по практике?", "5"),
    ("А П-22?", "6"),
    ("Всем продлили до 25 декабря?", "3"),
    ("Подойдёт электронная подпись руководителя?", "4"),
    ("Как изменился срок сдачи отчёта по практике для П-21 и П-22?", "56"),
]
# These are lexical markers for manual inspection, not a truth score.
MARKERS = {
    "5": (r"п[-‑– ]21", r"23 декабря"),
    "6": (r"п[-‑– ]22", r"20 декабря"),
    "3": (r"25 декабря", r"слух|не подтверж|неподтверж"),
    "4": (r"подпис", r"\?|нет ответ|нет подтверж|не реш|открыт|неясн|неизвест"),
}


def seed(repo, semantic):
    repo.update_settings(
        repo.settings()
        | {
            "model_enabled": True,
            "semantic_enabled": semantic,
            "daily_budget_usd": 1.0,
        }
    )
    now = datetime.now(UTC)
    title, kind, topics, messages = demo._CHATS[SID]
    if len(messages) != 6:
        raise ValueError("Ожидалось шесть сообщений практики")
    rows = [
        {
            "id": str(i),
            "topic_id": topic,
            "author": author,
            "author_id": author,
            "text": text,
            "sent_at": (now - timedelta(hours=age)).isoformat(),
            "link": None,
        }
        for i, (age, topic, author, text) in enumerate(messages, 1)
    ]
    store = repo.store
    store.set_connected(True)
    store.register(
        {
            "id": SID,
            "title": title,
            "kind": kind,
            "allowed": True,
            "topics": [{"id": k, "title": v} for k, v in topics.items()],
        },
        rights={
            "collect": True,
            "index": True,
            "model": True,
            "mcp": False,
            "deliver": False,
            "authors": sorted({m["author"] for m in rows}),
            "basis": "fiction",
            "expires_at": (now + timedelta(days=1)).isoformat(),
        },
    )
    store.select(
        {
            "dialog_id": SID,
            "topic_ids": [],
            "since": rows[0]["sent_at"][:10],
            "label": "",
            "context": "",
        }
    )
    if store.ingest(SID, rows) != 6:
        raise RuntimeError("Неполный набор сообщений")
    store.progress(SID, complete=True, total=6)


def usage(store):
    with store._db() as db:
        return {
            kind: {"запросы": n, "вход": i, "выход": o, "без замера": unknown}
            for kind, n, i, o, unknown in db.execute("""
                    SELECT kind,count(*),sum(inputs) FILTER (WHERE measured=1),
                    sum(outputs) FILTER (WHERE measured=1),sum(measured=0)
                    FROM ai_usage GROUP BY kind ORDER BY kind
                """)
        }


def elapsed(start):
    return round(perf_counter() - start, 4)


def inspect_answer(store, answer, expected):
    text, sources = answer["text"], answer["sources"]
    lines = []
    for line in text.splitlines():
        for ref in re.findall(r"\[(\d+)\]", line):
            index = int(ref) - 1
            mid = sources[index]["id"] if 0 <= index < len(sources) else None
            lines.append((mid, line.casefold()))
    if answer["mode"] == "search":
        kind = "поиск"
    elif not lines:
        kind = "нет вывода"
    elif "Цитаты из сообщений" in text:
        kind = "цитаты"
    else:
        kind = "вывод"
    valid = (
        bool(lines)
        and all(mid for mid, _ in lines)
        and store.evidence_valid(sources, "model")
    )
    return {
        "режим": answer["mode"],
        "тип": kind,
        "partial": answer["partial"],
        "текст": text,
        "ссылки": [mid for mid, _ in lines],
        "ссылки проверены": valid,
        "совпадения": {
            key: valid
            and any(
                mid == key and all(re.search(p, line) for p in MARKERS[key])
                for mid, line in lines
            )
            for key in expected
        },
    }


def progress(store):
    (source,) = store.sources()
    return {k: source[k] for k in ("status", "loaded", "indexed", "reviewed")}


def chat(repo):
    result = {"до": progress(repo.store), "ответы": []}
    start = perf_counter()
    review.tick(repo)
    result["обзор, с"] = elapsed(start)
    result["после"] = progress(repo.store)
    for question, expected in [*QUESTIONS, (PROMPT, "564")]:
        start = perf_counter()
        if question == PROMPT:
            answer = digests.preview(
                repo,
                {
                    "title": "Практика",
                    "source_ids": [SID],
                    "days": [1],
                    "time": "09:00",
                    "timezone": "Europe/Moscow",
                    "delivery": "notice",
                    "enabled": True,
                    "prompt": PROMPT,
                },
            )
        else:
            answer = answers.ask(repo, question)
        result["ответы"].append(
            {
                "вопрос": question,
                "секунды": elapsed(start),
                **inspect_answer(repo.store, answer, expected),
            }
        )
    return result


def vectors(store):
    with store._db() as db:
        return db.execute("SELECT count(vector) FROM ai_vector").fetchone()[0]


def embedding(repo):
    start = perf_counter()
    count = embeddings.advance(repo)
    result = {"записано": count, "индекс, с": elapsed(start), "запросы": []}
    repo = SettingsRepo(Store(repo.store.path), repo.config)
    result["после открытия"] = vectors(repo.store)
    for query, target in [
        ("цифровая роспись", "4"),
        ("образец соглашения", "2"),
        ("орбита спутника Юпитера", None),
    ]:
        start = perf_counter()
        ids = None
        if result["после открытия"] == 6:
            try:
                rows = embeddings.nearest(repo, query, {"source_ids": [SID]}, 6)
                ids = [row["id"] for row in rows]
            except provider.Unavailable:
                pass
        result["запросы"].append(
            {
                "запрос": query,
                "секунды": elapsed(start),
                "ожидание": target,
                "найдено": ids,
                "совпало": ids == []
                if target is None
                else bool(ids and ids[0] == target),
            }
        )
    repo.store.action(SID, "delete")
    result["после удаления"] = vectors(repo.store)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--task", choices=["chat", "embedding"], required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or not args.model.strip():
        parser.error("Нужны порт 1–65535 и имя модели")
    with TemporaryDirectory() as root:
        cfg = Config(
            Path(root) / "check.db",
            demo=False,
            owner_id="1",
            model_url=f"http://127.0.0.1:{args.port}/v1",
            model_name=args.model,
        )
        repo = SettingsRepo(Store(cfg.db_path), cfg)
        seed(repo, args.task == "embedding")
        result = chat(repo) if args.task == "chat" else embedding(repo)
        result.update(
            {"задача": args.task, "модель": args.model, "токены": usage(repo.store)}
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("после удаления"):
            raise SystemExit("Векторы не удалены")


if __name__ == "__main__":
    main()
