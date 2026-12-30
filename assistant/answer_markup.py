"""Insert verified references without modifying a Markdown literal or table."""

import re

# The writer only supplies plain anchor labels. A match in a code span must
# remain literal even when the same phrase also appears in the prose.
_LITERAL = re.compile(
    r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?^ {0,3}\1[ \t]*(?=\n|\Z)"
    r"|(?<!`)(`{1,2})(?!`)[^\n]*?\2(?!`)"
)
_FENCE = re.compile(r"(?m)^ {0,3}(?:`{3,}|~{3,})")
_TASK = re.compile(r"(?m)^(\s*[-+*] )\[[ xX]\] ")
_BAD_LABEL = re.compile(r"[\[\]<>\\|`\n\r*_~]")


def prose(text):
    return _TASK.sub(r"\1", _LITERAL.sub("", text))


def supported(text):
    plain = prose(text)
    return not _FENCE.search(plain) and not re.search(
        r"[\[\]]|</?[a-zA-Z][^>]*>", plain
    )


def cite(text, refs):
    """Use Markdown reference links. Retain a number if no exact label fits."""
    skip = [match.span() for match in _LITERAL.finditer(text)]
    insert = []
    fallback = []
    for number, label in refs:
        if label and not _BAD_LABEL.search(label):
            places = [
                match.span()
                for match in re.finditer(re.escape(label), text)
                if not any(match.start() < b and match.end() > a for a, b in skip)
            ]
            # Do not silently link the wrong occurrence of a repeated word.
            if len(places) == 1:
                a, b = places[0]
                if (a == 0 or text[a - 1] not in "!\\") and (
                    b == len(text) or text[b] not in "[("
                ):
                    insert.append((a, b, number))
                    skip.append((a, b))
                    continue
        fallback.append(f"[{number}]")
    for a, b, n in sorted(insert, reverse=True):
        text = f"{text[:a]}[{text[a:b]}][{n}]{text[b:]}"
    if fallback:
        last = text.splitlines()[-1].strip()
        sep = "\n\n" if last.startswith(("```", "~~~")) or "|" in last else " "
        text += sep + " ".join(fallback)
    return text


def numbers(text):
    """Reference IDs in first-use order, excluding code and numeric link labels."""
    return dict.fromkeys(
        int(n) for n in re.findall(r"\[([1-9][0-9]{0,2})\](?!\[)", prose(text))
    )
