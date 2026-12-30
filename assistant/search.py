"""Small offline Russian lexical index. FTS receives only quoted word tokens."""

import re

_WORD = re.compile(r"[^\W_]+")
_END = re.compile(
    r"(иями|ами|ями|ого|ему|ому|ыми|ими|ах|ях|ов|ам|ям|ом|ем|ий|ый|ой|ая|ые|ие|ую|ия|ию|ии|а|я|ы|и|у|ю|е|о|ь)$"
)
# A fixed demo vocabulary for the practice scenario, never applied to personal data.
_DEMO = {
    "дедлайн": "срок",
    "сдач": "срок",
    "сдат": "срок",
    "перенесл": "перенос",
    "перенест": "перенос",
    "автограф": "подпис",
}


def normalize(text: str, demo: bool) -> str:
    words = []
    text = re.sub(r"\b([а-яёa-z]+)[-‑–](\d+)\b", r"\1\2", text.casefold())
    for token in _WORD.findall(text.replace("ё", "е")):
        stem = _END.sub("", token) if len(token) > 4 and token.isalpha() else token
        if len(stem) < 3:
            stem = token
        words.append(_DEMO.get(stem, stem) if demo else stem)
    return " ".join(words)


def expression(q: str, demo: bool) -> str:
    if not isinstance(q, str) or len(q) > 1024:
        raise ValueError("Слишком длинный запрос")
    terms = normalize(q, demo).split()
    if len(terms) > 64:
        raise ValueError("Слишком много слов")
    return " AND ".join(f'"{term}"' for term in terms)
