"""Telegram citation links shared by private replies, releases and MCP."""

import re


def message_link(row):
    link = row.get("link")
    if not isinstance(link, str):
        return None
    match = re.fullmatch(
        r"https://t\.me/(?:c/[1-9][0-9]{0,19}(?:/([1-9][0-9]{0,19}))?|[a-zA-Z0-9_]{1,32})"
        r"/([1-9][0-9]{0,19})",
        link,
    )
    if not match or match[2] != row.get("id"):
        return None
    # Legacy links have no topic segment, even for messages in a forum.
    if match[1] is not None and match[1] != row.get("topic_id"):
        return None
    return link
