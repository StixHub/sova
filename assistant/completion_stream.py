"""Bounded OpenAI-compatible SSE. Only decode the model's public JSON content."""

import json
import re
import time
from datetime import date

_OBJECT = re.compile(r'^\s*\{\s*"items"\s*:\s*\[\s*')
_DECODER = json.JSONDecoder()
_MAX_EVENT = 128 * 1024


def matches_model(actual, requested):
    """Some providers resolve a model alias to a dated snapshot."""
    if actual == requested:
        return True
    if not isinstance(actual, str) or not actual.startswith(requested + "-"):
        return False
    suffix = actual[len(requested) + 1 :]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", suffix):
        return False
    try:
        date.fromisoformat(suffix)
    except ValueError:
        return False
    return True


async def events(response):
    """Read fragmented CRLF or LF events without accumulating arbitrary lines."""
    tail = bytearray()
    lines = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > 2 * 1024 * 1024:
            raise ValueError
        tail.extend(chunk)
        offset = 0
        while (end := tail.find(b"\n", offset)) >= 0:
            line = bytes(tail[offset:end]).removesuffix(b"\r")
            offset = end + 1
            if len(line) > _MAX_EVENT:
                raise ValueError
            if line.startswith(b"data:"):
                lines.append(line[5:].lstrip(b" "))
            elif not line and lines:
                content = b"\n".join(lines)
                lines.clear()
                if content == b"[DONE]":
                    return
                yield json.loads(content)
        del tail[:offset]
        if len(tail) + sum(map(len, lines)) > _MAX_EVENT or len(lines) > 1024:
            raise ValueError
    if tail or lines:
        raise ValueError


def _prefix(content):
    """Never infer incomplete references. Only text after closed refs can grow.

    Models returning text first still stream one whole item at a time. Cut the
    open JSON string at a word boundary so escape sequences, clocks, numbers
    and URLs are checked as units by the evidence layer.
    """
    match = _OBJECT.match(content)
    if not match:
        return [], False
    rest = content[match.end() :]
    items = []
    while rest and len(items) < 7:
        try:
            item, pos = _DECODER.raw_decode(rest)
        except ValueError:
            end = rest.rfind(" ")
            if end > 0 and '"text"' in rest:
                try:
                    candidate = json.loads(rest[:end] + '"}')
                except ValueError:
                    break
                if (
                    isinstance(candidate, dict)
                    and "refs" in candidate
                    and list(candidate)[-1] == "text"
                ):
                    return [*items, candidate], True
            break
        if not isinstance(item, dict):
            break
        items.append(item)
        rest = rest[pos:].lstrip()
        if not rest.startswith(","):
            break
        rest = rest[1:].lstrip()
    return items, False


async def consume(response, model, notify, limit, *, usage=None):
    content = ""
    size = 0
    stopped = False
    last = None
    next_flush = 0.0
    previews = 0
    resolved = None
    async for event in events(response):
        if "error" in event:
            raise ValueError
        if "model" in event:
            if resolved is None and matches_model(event["model"], model):
                resolved = event["model"]
            if resolved is None or event["model"] != resolved:
                raise ValueError
        if usage and "usage" in event:
            usage(event["usage"])
        choices = event["choices"]
        if not choices and "usage" in event:
            continue
        if stopped or len(choices) != 1 or "model" not in event:
            raise ValueError
        choice = choices[0]
        if choice.get("index", 0) != 0 or choice.get("finish_reason") not in (
            None,
            "stop",
        ):
            raise ValueError
        stopped = choice.get("finish_reason") == "stop"
        piece = choice.get("delta", {}).get("content")
        if not piece:
            continue
        if not isinstance(piece, str):
            raise TypeError
        size += len(piece.encode())
        if size > limit:
            raise ValueError
        content += piece
        if not notify or (
            "}" not in piece
            and (" " not in piece or previews >= 60 or time.monotonic() < next_flush)
        ):
            continue
        items, unfinished = _prefix(content)
        if not items or items == last or (unfinished and previews >= 60):
            continue
        if unfinished:
            next_flush = time.monotonic() + 0.12
            previews += 1
        await notify(items, unfinished)
        last = items
    if not stopped:
        raise ValueError
    return content
