"""The on-disk owner policy, independent of the Telegram reader runtime."""

from pydantic import BaseModel


class HomeArchive(BaseModel, frozen=True):
    """The owner chooses every source. There are no pre-authorised chats."""

    owner: str
    kind: str = "local-owner-v1"
    until: str = "9999-12-31T00:00:00+00:00"

    @property
    def chats(self):
        return {}
