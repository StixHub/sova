"""Sova's transactional Telegram message, attachment and FTS index."""

from uuid import uuid4

from .links import message_link
from .search import normalize
from .store import _stamp


def install_rows(db):
    """Local archive metadata used by both import and direct account reads."""
    db.execute("""CREATE TABLE IF NOT EXISTS study_row(
        sid TEXT, mid TEXT, fingerprint BLOB NOT NULL, media TEXT, filename TEXT,
        reply TEXT, PRIMARY KEY(sid,mid)) WITHOUT ROWID""")
    db.execute("""CREATE INDEX IF NOT EXISTS study_row_range
                  ON study_row(sid, CAST(mid AS INTEGER))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS study_remove AFTER DELETE ON data_message
        BEGIN DELETE FROM study_row WHERE sid=old.sid AND mid=old.mid; END""")


def _link(message, peer):
    from telethon import types, utils

    url = message_link(message)
    if not url:
        return None
    # Telethon marks a channel by an arithmetic offset. Treating "-100"
    # as a string prefix loses small IDs and mistakes some chats for channels.
    channel, kind = utils.resolve_id(peer)
    if kind is not types.PeerChannel:
        return None
    prefix = f"https://t.me/c/{channel}/"
    if not url.startswith("https://t.me/c/"):
        # A public username can change hands. The pinned numeric peer cannot.
        return message_link(message | {"link": prefix + message["id"]})
    return url if url.startswith(prefix) else None


def refresh_link(db, sid, peer, raw):
    """Upgrade the permalink only after confirming the source and message."""
    mid = str(raw["message_id"])
    topic = str(raw["topic_id"]) if raw["topic_id"] is not None else None
    link = _link({"link": raw["permalink"], "id": mid, "topic_id": topic}, peer)
    if link:
        db.execute(
            "UPDATE data_message SET link=? WHERE sid=? AND mid=? AND link IS NOT ?",
            (link, sid, mid, link),
        )


def _body(raw):
    body = (raw["text"] or "").strip()
    if raw["media_name"]:
        body = (body + "\nФайл · " + raw["media_name"][:300]).strip()
    elif not body:
        body = {
            "MessageMediaPhoto": "Фотография",
            "MessageMediaDocument": "Документ",
            "MessageMediaPoll": "Опрос",
        }.get(raw["media_kind"], "Сообщение без текста")
    return body


def adopt(db, sid, peer, raw, fingerprint):
    """Match the first direct read to imported content, never just the ID.

    The legacy fingerprint included a display name, an optional content hash and
    a different representation of the URL. A Telegram name or a more precise
    forum link must not invalidate an otherwise identical cited message.
    """
    mid = str(raw["message_id"])
    row = db.execute(
        """SELECT topic,sent,edited,body,media,filename,reply
                      FROM data_message JOIN study_row USING(sid,mid)
                      WHERE sid=? AND mid=?""",
        (sid, mid),
    ).fetchone()
    topic = str(raw["topic_id"]) if raw["topic_id"] is not None else None
    if not row or (
        row["topic"] != topic
        or row["sent"] != _stamp(raw["sent_at"])
        or row["edited"] != (_stamp(raw["edited_at"]) if raw["edited_at"] else None)
        or row["body"] != _body(raw)
        or row["media"] != raw["media_kind"]
        or (row["filename"] or "") != (raw["media_name"] or "")
        or (row["reply"] or "") != str(raw["reply_to_message_id"] or "")
    ):
        return False
    refresh_link(db, sid, peer, raw)
    db.execute(
        "UPDATE study_row SET fingerprint=? WHERE sid=? AND mid=?",
        (fingerprint, sid, mid),
    )
    return True


def insert(db, sid, peer, raw, fingerprint):
    mid = str(raw["message_id"])
    topic = str(raw["topic_id"]) if raw["topic_id"] is not None else None
    link = _link({"link": raw["permalink"], "id": mid, "topic_id": topic}, peer)
    body = _body(raw)
    seq = db.execute(
        """INSERT INTO data_message(sid,mid,topic,sent,edited,author,body,link,version)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            sid,
            mid,
            topic,
            _stamp(raw["sent_at"]),
            _stamp(raw["edited_at"]) if raw["edited_at"] else None,
            (raw["sender_name"] or "Автор не указан")[:160],
            body,
            link,
            uuid4().hex,
        ),
    ).lastrowid
    db.execute(
        "INSERT INTO data_fts(rowid,words) VALUES(?,?)", (seq, normalize(body, False))
    )
    db.execute(
        "INSERT INTO study_row VALUES(?,?,?,?,?,?)",
        (
            sid,
            mid,
            fingerprint,
            raw["media_kind"],
            raw["media_name"],
            raw["reply_to_message_id"],
        ),
    )
