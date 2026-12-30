"""Render the same reference-style Markdown as the Mini App for Telegram."""

import html
import re

from markdown_it import MarkdownIt

from .links import message_link

_PARSER = MarkdownIt(
    "commonmark", {"html": False, "breaks": True, "maxNesting": 16}
).enable(["strikethrough", "table"])


class Formatted(str):
    """Readable plain text for non-Telegram callers, with two native renderings."""

    rich_html: str
    classic_html: str


def _links(tokens, sources, missing):
    # All links and images are inert except references to the authenticated
    # source list. Never forward a destination, title or image from the model.
    url = None
    suffix = ""
    for i, t in enumerate(tokens):
        if t.type == "image":
            t.type = "text"
        elif t.type == "link_open":
            ref = re.fullmatch(r"/source/([1-9]\d{0,2})", t.attrGet("href") or "")
            n = int(ref[1]) if ref else 0
            url = None
            suffix = ""
            if 1 <= n <= len(sources):
                url = message_link(sources[n - 1])
                label = tokens[i + 1]
                numeric = label.type == "text" and label.content == str(n)
                if numeric:
                    label.content = f"[{n}]"
                if not url:
                    missing.setdefault(n, None)
                    if not numeric:
                        suffix = f" [{n}]"
            if url:
                t.attrs = {"href": url}
            else:
                t.type, t.content = "text", ""
        elif t.type == "link_close" and not url:
            t.type, t.content = "text", suffix


def _classic(rich):
    # Only these fixed block tags can be emitted by the renderer. Literal
    # HTML in source text or code has already been escaped by markdown-it.
    text = re.sub(r"<br ?/>\n?", "\n", rich)
    text = re.sub(r"<h[1-6]>", "<b>", text)
    text = re.sub(r"</h[1-6]>", "</b>", text)
    text = re.sub(r"</t[hd]>\s*<t[hd][^>]*>", " · ", text)
    text = re.sub(r"<tr>\s*|\s*</tr>", "", text)
    text = re.sub(
        r"</?(?:table|td|th|ul|ol|li|p)(?: [^>]*)?>",
        "",
        text.replace("<li>", "• ").replace("</p>", "\n"),
    )
    return text.replace("<hr />", "—").strip()


def format_answer(body, sources, *, release=False, force=False):
    definitions = "\n".join(f"[{i}]: /source/{i}" for i in range(1, len(sources) + 1))
    tokens = _PARSER.parse(f"{body}\n\n{definitions}")
    missing = {}
    styled = False
    for token in tokens:
        if token.type == "inline":
            children = token.children or []
            styled |= any(
                t.type not in ("text", "softbreak", "link_open", "link_close")
                for t in children
            )
            _links(children, sources, missing)
        elif token.type not in ("paragraph_open", "paragraph_close"):
            styled = True
        if token.tag in ("thead", "tbody"):
            token.hidden = True
        if token.tag in ("td", "th"):
            token.attrs = {}
        if token.type == "fence" and not re.fullmatch(
            r"[a-zA-Z0-9_+-]{1,32}", token.info
        ):
            token.info = ""
    if not force and not styled and "][" not in body:
        return None  # Plain replies can keep their compact text_link entities.
    rich = _PARSER.renderer.render(tokens, _PARSER.options, {}).strip()
    if not rich:
        return None
    if missing:
        hint = (
            "Оригиналы без ссылок можно открыть в выпуске."
            if release
            else f"Для просмотра сообщения напиши «Источник {next(iter(missing))}»."
        )
        rich += f"\n<p>{hint}</p>"
    classic = _classic(rich)
    plain = html.unescape(re.sub(r"<[^>]*>", "", classic))
    result = Formatted(plain)
    result.rich_html = rich
    if len(plain.encode("utf-16-le")) > 8192:
        classic = (
            html.escape(plain[:1900]) + "…\n\nПолный текст и источники — в Mini App."
        )
    result.classic_html = classic
    return result
