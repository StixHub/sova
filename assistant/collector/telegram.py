"""Bounded read adapter for approved personal, group and channel dialogs."""

import asyncio
import json
import re
import time
from datetime import date, datetime

from telethon import functions, types, utils

from . import IncompleteHistory, approved, normalize


def read_rules(path):
    rules = json.loads(path.read_text())
    if not isinstance(rules, dict) or len(rules) > 100:
        raise ValueError
    for sid, rule in rules.items():
        try:
            if not isinstance(rule, dict) or not re.fullmatch(r"-?[1-9][0-9]*", sid):
                raise ValueError
            if abs(int(sid)) >= 2**63:
                raise ValueError
            flags = {"collect", "index", "model", "deliver", "mcp"}
            if set(rule) != flags | {"since", "basis", "expires_at", "authors"}:
                raise ValueError
            for key in flags:
                if type(rule[key]) is not bool:
                    raise ValueError
            authors = rule["authors"]
            if (
                not isinstance(authors, list)
                or not 1 <= len(authors) <= 100
                or any(not re.fullmatch(r"[1-9][0-9]*", a) for a in authors)
                or len(set(authors)) != len(authors)
            ):
                raise ValueError
            if not isinstance(rule["basis"], str) or not rule["basis"].strip():
                raise ValueError
            if datetime.fromisoformat(rule["expires_at"]).tzinfo is None:
                raise ValueError
            date.fromisoformat(rule["since"])
        except (TypeError, KeyError) as exc:
            raise ValueError from exc
    return rules


class Feed:
    def __init__(self, client, owner):
        self.owner = str(owner)
        self.forums = set()
        self.counts = {}
        self.client = client
        self.peers = {}
        self.next_request = 0

    async def throttle(self):
        await asyncio.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 1

    async def dialogs(self, wanted):
        offsets = {}
        visited = set()
        for _ in range(20):
            await self.throttle()
            page = await self.client.get_dialogs(limit=100, **offsets)
            for dialog in page:
                entity = dialog.entity
                if isinstance(entity, (types.Chat, types.User, types.Channel)):
                    sid = str(utils.get_peer_id(entity))
                    if sid in wanted:
                        wanted.remove(sid)
                        yield sid, entity
                        if not wanted:
                            return
            if len(page) < 100:
                return
            tail = page[-1]
            if not tail.message or not tail.input_entity:
                break
            marker = (utils.get_peer_id(tail.entity), tail.message.id)
            if marker in visited or not tail.date:
                break
            visited.add(marker)
            offsets = {
                "offset_date": tail.date,
                "offset_id": tail.message.id,
                "offset_peer": tail.input_entity,
                "ignore_pinned": True,
            }
        raise PermissionError("Не удалось проверить весь список диалогов.")

    async def topics(self, peer):
        date_offset, mid, tid = None, 0, 0
        found = {}
        for _ in range(20):
            await self.throttle()
            page = await self.client(
                functions.messages.GetForumTopicsRequest(
                    peer, date_offset, mid, tid, 100
                )
            )
            old = len(found)
            for topic in page.topics:
                if not isinstance(
                    topic, types.ForumTopic
                ) or topic.peer != types.PeerChannel(peer.channel_id):
                    raise PermissionError("Не удалось подтвердить темы.")
                found[topic.id] = {"id": str(topic.id), "title": topic.title}
            # Some Telegram responses include General (id 1) in topics but
            # exclude it from count. A full page at the exact count can then
            # hide the final topic, so confirm the boundary on the next page.
            if len(found) == page.count + 1 and 1 in found:
                return list(found.values())
            if len(found) == page.count and (1 not in found or len(page.topics) < 100):
                return list(found.values())
            if old == len(found) or len(found) > page.count:
                break
            tail = page.topics[-1]
            mid, tid = tail.top_message, tail.id
            date_offset = (
                tail.date
                if page.order_by_create_date
                else next(
                    (
                        m.date
                        for m in page.messages
                        if m.id == mid
                        and isinstance(m, (types.Message, types.MessageService))
                    ),
                    None,
                )
            )
            if not date_offset:
                break
        raise PermissionError("Не удалось проверить весь список тем.")

    @staticmethod
    def personal(user):
        return (
            isinstance(user, types.User)
            and not user.bot
            and not user.deleted
            and not user.is_self
            and not user.min
            and user.access_hash is not None
        )

    async def catalog(self, rules):
        self.peers.clear()
        self.forums.clear()
        self.counts.clear()
        catalog = {}
        wanted = {
            sid
            for sid, rule in rules.items()
            if approved(rule) and self.owner in rule["authors"]
        }
        if not wanted:
            return catalog
        async for sid, entity in self.dialogs(wanted):
            if isinstance(entity, types.User):
                if (
                    not self.personal(entity)
                    or sid == self.owner
                    or set(rules[sid]["authors"]) != {sid, self.owner}
                ):
                    continue
                kind, title = "private", utils.get_display_name(entity) or sid
            elif isinstance(entity, types.Chat):
                if entity.left or entity.deactivated or entity.migrated_to:
                    continue
                kind, title = "group", entity.title
            else:
                if (
                    entity.left
                    or entity.username
                    or any(u.active for u in (entity.usernames or []))
                    or entity.access_hash is None
                    or entity.min
                    or not (entity.megagroup or entity.broadcast)
                ):
                    continue
                kind, title = ("group" if entity.megagroup else "channel"), entity.title
            peer = utils.get_input_peer(entity)
            topics = []
            if isinstance(entity, types.Channel) and entity.forum:
                topics = await self.topics(peer)
                self.forums.add(sid)
            self.peers[sid] = peer
            self.counts[sid] = getattr(entity, "participants_count", None)
            catalog[sid] = {
                "id": sid,
                "title": title,
                "kind": kind,
                "topics": topics,
                "allowed": True,
                "reason": None,
            }
        return catalog

    async def roster(self, sid):
        if sid not in self.peers:
            raise PermissionError
        peer = self.peers[sid]
        await self.throttle()
        if isinstance(peer, types.InputPeerUser):
            users = await self.client(
                functions.users.GetUsersRequest([utils.get_input_user(peer)])
            )
            if (
                len(users) != 1
                or not self.personal(users[0])
                or str(users[0].id) != sid
                or sid == self.owner
            ):
                raise PermissionError
            return {self.owner, sid}
        if isinstance(peer, types.InputPeerChat):
            result = await self.client(
                functions.messages.GetFullChatRequest(peer.chat_id)
            )
            chat = next(
                (
                    c
                    for c in result.chats
                    if isinstance(c, types.Chat) and c.id == peer.chat_id
                ),
                None,
            )
            if (
                not isinstance(result.full_chat, types.ChatFull)
                or result.full_chat.id != peer.chat_id
            ):
                raise PermissionError
            roster = result.full_chat.participants
            if (
                not chat
                or chat.left
                or chat.deactivated
                or chat.migrated_to
                or not isinstance(roster, types.ChatParticipants)
                or roster.chat_id != chat.id
            ):
                raise PermissionError
            participants, count = roster.participants, chat.participants_count
        else:
            result = await self.client(
                functions.channels.GetParticipantsRequest(
                    utils.get_input_channel(peer),
                    types.ChannelParticipantsRecent(),
                    0,
                    100,
                    0,
                )
            )
            if not isinstance(result, types.channels.ChannelParticipants):
                raise PermissionError
            participants, count = result.participants, result.count
        members = {str(getattr(p, "user_id", None)) for p in participants}
        if (
            "None" in members
            or len(members) != count
            or count != len(participants)
            or self.owner not in members
            or self.counts.get(sid) not in (None, count)
            or count > 100
        ):
            raise PermissionError
        return members

    async def page(self, sid, before, minimum):
        await self.throttle()
        peer = self.peers[sid]
        # Inspect the raw slice. High-level iterators discard MessageEmpty and
        # slice flags and can turn ambiguous gaps into apparent deletions.
        result = await self.client(
            functions.messages.GetHistoryRequest(
                peer, before, None, 0, 1 if before == minimum + 2 else 100, 0, 0, 0
            )
        )
        if (
            getattr(result, "inexact", False)
            or not hasattr(result, "messages")
            or (not before and not result.messages and getattr(result, "count", 0))
        ):
            raise IncompleteHistory("Неполная история.")
        rows = []
        users = {u.id: u for u in result.users if isinstance(u, types.User)}
        previous = before
        for message in result.messages:
            if message.id <= 0 or (previous and message.id >= previous):
                raise IncompleteHistory
            previous = message.id
            if isinstance(message, types.MessageEmpty) or not message.date:
                raise IncompleteHistory("Пропуск в истории.")
            if message.chat_id != int(sid):
                raise PermissionError
            if message.id <= minimum:
                break
            row = normalize(
                message, getattr(peer, "channel_id", None), forum=sid in self.forums
            )
            if isinstance(peer, types.InputPeerUser):
                expected = self.owner if message.out else sid
                if message.sender_id is not None and str(message.sender_id) != expected:
                    raise PermissionError
                row["author_id"] = expected
            author = (
                users.get(int(row["author_id"])) if row["author_id"].isdigit() else None
            )
            row["author"] = (utils.get_display_name(author) if author else "") or row[
                "author_id"
            ]
            rows.append(row)
        return rows
