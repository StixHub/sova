from datetime import UTC, datetime

import pytest
from telethon import types

from assistant.collector import normalize


def message(mid=92, reply=None):
    return types.Message(
        mid,
        types.PeerChannel(123),
        date=datetime.now(UTC),
        message="test",
        reply_to=reply,
    )


@pytest.mark.parametrize("top", [None, 42])
def test_forum_link_targets_thread_root_and_message(top):
    reply = types.MessageReplyHeader(
        forum_topic=True, reply_to_msg_id=48, reply_to_top_id=top
    )
    row = normalize(message(reply=reply), 123, forum=True)
    assert row["link"] == (
        "https://t.me/c/123/42/92" if top else "https://t.me/c/123/48/92"
    )


def test_general_topic_and_ordinary_replies():
    reply = types.MessageReplyHeader(reply_to_msg_id=48)
    assert (
        normalize(message(reply=reply), 123, forum=True)["link"]
        == "https://t.me/c/123/1/92"
    )
    assert normalize(message(reply=reply), 123)["link"] == "https://t.me/c/123/92"


@pytest.mark.parametrize(
    "bad", [None, 0, -100123, True, "0123", "12/3", "１２３", 10**20]
)
def test_no_malformed_link(bad):
    assert normalize(message(), bad)["link"] is None
    assert normalize(message(bad), 123)["link"] is None


@pytest.mark.parametrize("channel", [123, 123456789, 1234567890, 10000000001])
def test_native_links_use_resolved_channel_not_decimal_prefix(channel):
    from telethon import utils

    from assistant.archive_rows import _link

    peer = utils.get_peer_id(types.PeerChannel(channel))
    url = f"https://t.me/c/{channel}/42/92"
    row = {"id": "92", "topic_id": "42", "link": url}
    assert _link(row, peer) == url
    assert _link(row | {"link": "https://t.me/example/92"}, peer) == (
        f"https://t.me/c/{channel}/92"
    )
    assert _link(row, peer - 1) is None
    assert _link(row, -100123) is None  # basic group, not channel 123
    assert _link(row, channel) is None
    assert _link(row | {"topic_id": "43"}, peer) is None
    assert _link(row | {"id": "93"}, peer) is None
