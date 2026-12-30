from datetime import UTC, datetime
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest
from telethon import functions as fn
from telethon import types as t
from telethon import utils

from assistant.collector.telegram import Feed

NOW = datetime.now(UTC)
OWNER = 11
CHANNEL = "-1000000000007"


def rule(*authors):
    return {
        "authors": list(map(str, authors)),
        "collect": True,
        "basis": "test",
        "expires_at": "2099-01-01T00:00:00Z",
        "since": "2020-01-01",
    }


def chat():
    return t.Chat(7, "test", t.ChatPhotoEmpty(), 2, NOW, 1)


def user(uid=12):
    return t.User(uid, first_name="test", access_hash=42)


def channel():
    return t.Channel(
        7, "test", t.ChatPhotoEmpty(), NOW, access_hash=42, megagroup=True, forum=True
    )


def dialog(entity):
    return Obj(
        entity=entity,
        input_entity=utils.get_input_peer(entity),
        date=NOW,
        message=Obj(id=77),
    )


class Transport:
    def __init__(self):
        self.dialogs = [[dialog(chat()), dialog(user()), dialog(channel())]]
        self.requests = []
        self.history = t.messages.Messages([], [], [], [])
        self.members = [11, 12]

    async def get_dialogs(self, limit, **kwargs):
        assert limit == 100
        if kwargs:
            assert kwargs["offset_id"] == 77 and kwargs["ignore_pinned"]
        return self.dialogs.pop(0)

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, fn.messages.GetFullChatRequest):
            parts = t.ChatParticipants(
                7, [t.ChatParticipant(i, 11, NOW) for i in self.members], 1
            )
            return t.messages.ChatFull(
                t.ChatFull(7, "", parts, t.PeerNotifySettings()), [chat()], []
            )
        if isinstance(request, fn.users.GetUsersRequest):
            return [user()]
        if isinstance(request, fn.messages.GetForumTopicsRequest):
            start = request.offset_topic + 1
            topics = [
                t.ForumTopic(
                    i,
                    NOW,
                    t.PeerChannel(7),
                    str(i),
                    1,
                    i + 100,
                    0,
                    0,
                    0,
                    0,
                    0,
                    0,
                    t.PeerUser(11),
                    t.PeerNotifySettings(),
                )
                for i in range(start, min(102, start + 100))
            ]
            return t.messages.ForumTopics(
                101, topics, [], [], [], 0, order_by_create_date=True
            )
        assert isinstance(request, fn.messages.GetHistoryRequest)
        return self.history


def adapter():
    transport = Transport()
    feed = Feed(transport, OWNER)
    feed.throttle = AsyncMock()
    return feed, transport


@pytest.mark.asyncio
async def test_personal_and_small_chat():
    feed, transport = adapter()
    catalog = await feed.catalog({"12": rule(11, 12), "-7": rule(11, 12)})
    assert catalog["12"]["kind"] == "private" and catalog["-7"]["kind"] == "group"
    for sid, peer in [("12", t.PeerUser(12)), ("-7", t.PeerChat(7))]:
        assert await feed.roster(sid) == {"11", "12"}
        transport.history = t.messages.Messages(
            [
                t.Message(
                    7,
                    peer,
                    date=NOW,
                    message="test",
                    out=True,
                    from_id=None if sid == "12" else t.PeerUser(11),
                )
            ],
            [],
            [],
            [],
        )
        (row,) = await feed.page(sid, 0, 0)
        assert (
            row["link"] is None and row["topic_id"] is None and row["author_id"] == "11"
        )
    transport.members = [12]
    with pytest.raises(PermissionError):
        await feed.roster("-7")


@pytest.mark.asyncio
async def test_private_explicit_members():
    feed, _ = adapter()
    assert not await feed.catalog({"12": rule(12), "-7": rule(12)})


@pytest.mark.asyncio
async def test_paged_catalog_general_and_service():
    feed, transport = adapter()
    transport.dialogs.insert(0, [dialog(user(i)) for i in range(100, 200)])
    catalog = await feed.catalog({CHANNEL: rule(11, 12)})
    assert len(catalog[CHANNEL]["topics"]) == 101
    assert feed.throttle.await_count == 4
    peer = t.PeerChannel(7)
    transport.history = t.messages.Messages(
        [
            t.MessageService(100, peer, date=NOW, action=t.MessageActionHistoryClear()),
            t.Message(99, peer, date=NOW, message="general", from_id=t.PeerUser(11)),
            t.Message(
                98,
                peer,
                date=NOW,
                message="reply",
                from_id=t.PeerUser(11),
                reply_to=t.MessageReplyHeader(
                    forum_topic=True, reply_to_msg_id=55, reply_to_top_id=42
                ),
            ),
        ],
        [],
        [],
        [],
    )
    service, general, reply = await feed.page(CHANNEL, 0, 0)
    assert service["id"] == "100" and service["service"] and service["topic_id"] is None
    assert general["topic_id"] == "1" and reply["topic_id"] == "42"


@pytest.mark.asyncio
async def test_incomplete_pages_never_claim_success():
    feed, transport = adapter()
    await feed.catalog({"12": rule(11, 12)})
    for history in [
        t.messages.MessagesSlice(100, [], [], [], [], inexact=True),
        t.messages.Messages([t.MessageEmpty(23, t.PeerUser(12))], [], [], []),
    ]:
        transport.history = history
        with pytest.raises(ValueError):
            await feed.page("12", 0, 0)


@pytest.mark.asyncio
async def test_dialog_pagination_no_progress():
    feed, transport = adapter()
    transport.dialogs = [[dialog(user(i)) for i in range(100, 200)]] * 2
    with pytest.raises(PermissionError):
        await feed.catalog({"12": rule(11, 12)})


@pytest.mark.asyncio
async def test_forum_pagination_no_progress():
    feed, transport = adapter()

    async def stalled(request):
        return t.messages.ForumTopics(200, [], [], [], [], 0)

    feed.client = AsyncMock(side_effect=stalled)
    feed.client.get_dialogs = transport.get_dialogs
    with pytest.raises(PermissionError):
        await feed.catalog({CHANNEL: rule(11, 12)})


@pytest.mark.asyncio
async def test_channel_participants_count_must_agree():
    feed, transport = adapter()
    c = channel()
    c.participants_count = 3
    transport.dialogs = [[dialog(c)]]
    await feed.catalog({CHANNEL: rule(11, 12)})
    feed.client = AsyncMock(
        return_value=t.channels.ChannelParticipants(
            2, [t.ChannelParticipant(i, NOW) for i in [11, 12]], [], []
        )
    )
    with pytest.raises(PermissionError):
        await feed.roster(CHANNEL)
    assert isinstance(
        feed.client.await_args.args[0], fn.channels.GetParticipantsRequest
    )


@pytest.mark.asyncio
async def test_hidden_participants():
    feed, _ = adapter()
    await feed.catalog({"-7": rule(11, 12)})
    feed.client = AsyncMock(
        return_value=t.messages.ChatFull(
            t.ChatFull(7, "", t.ChatParticipantsForbidden(7), t.PeerNotifySettings()),
            [chat()],
            [],
        )
    )
    with pytest.raises(PermissionError):
        await feed.roster("-7")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count,size,want",
    [(21, 22, 22), (38, 39, 39), (0, 1, 1), (100, 101, 101), (100, 100, 100)],
)
async def test_forum_count_can_exclude_general_even_on_page_boundary(count, size, want):
    feed, transport = adapter()

    async def actual(request):
        page = await transport(request)
        page.count = count
        page.topics = [t for t in page.topics if t.id <= size]
        return page

    feed.client = actual
    result = await feed.topics(utils.get_input_peer(channel()))
    assert len(result) == want and result[0]["id"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("start,size", [(2, 22), (1, 23)])
async def test_forum_surplus_needs_exactly_one_verified_general(start, size):
    feed, transport = adapter()

    async def wrong(request):
        page = await transport(request)
        page.count = 21
        page.topics = page.topics[start - 1 : start - 1 + size]
        return page

    feed.client = wrong
    with pytest.raises(PermissionError):
        await feed.topics(utils.get_input_peer(channel()))
