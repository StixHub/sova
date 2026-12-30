"""Local installation wizard. Only the owner connector serves these operations."""

import json
import re
from uuid import uuid4

import httpx

from assistant.completion_stream import matches_model
from assistant.local_settings import ActiveModel, AppInput, Bot, ModelInput
from assistant.store import _iso, _now

from .control import DENIED, Site


class ProbeError(Exception):
    pass


def probe(client, url, **kwargs):
    try:
        with client.stream("POST", url, follow_redirects=False, **kwargs) as response:
            if response.status_code in (401, 403, 404):
                raise ProbeError("credentials")
            if response.status_code == 429:
                raise ProbeError("limited")
            if response.status_code >= 500:
                raise ProbeError("offline")
            if response.status_code != 200:
                raise ProbeError("incompatible")
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > 65536:
                    raise ProbeError("incompatible")
                data.extend(chunk)
            value = json.loads(data)
            if not isinstance(value, dict):
                raise ProbeError("incompatible")
            return value
    except (httpx.HTTPError, OSError):
        raise ProbeError("offline") from None
    except (ValueError, RecursionError):
        raise ProbeError("incompatible") from None


def verify_model(client, model, key):
    # Use the same response mode, endpoint and effort as ordinary inference.
    result = probe(
        client,
        model.url + "/chat/completions",
        headers={"Authorization": "Bearer " + key} if key else {},
        json={
            "model": model.name,
            **({"reasoning_effort": model.effort} if model.effort != "none" else {}),
            "messages": [
                {
                    "role": "system",
                    "content": 'Ответь только JSON-объектом {"items":[]}',
                },
                {"role": "user", "content": "Проверка подключения"},
            ],
            "max_completion_tokens": 256,
            "response_format": {"type": "json_object"},
        },
    )
    try:
        choice = result["choices"][0]
        if (
            matches_model(result["model"], model.name)
            and choice["finish_reason"] == "stop"
            and json.loads(choice["message"]["content"]) == {"items": []}
        ):
            return
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        pass
    raise ProbeError("incompatible")


def verify_bot(client, token):
    if not isinstance(token, str) or not re.fullmatch(
        r"[1-9][0-9]{4,15}:[A-Za-z0-9_-]{30,128}", token
    ):
        raise ValueError
    endpoint = "https://api.telegram.org/bot" + token + "/"
    me = probe(client, endpoint + "getMe")
    user = me.get("result")
    if (
        me.get("ok") is not True
        or not isinstance(user, dict)
        or user.get("is_bot") is not True
        or user.get("id") != int(token.split(":")[0])
    ):
        raise ProbeError("credentials")
    hook = probe(client, endpoint + "getWebhookInfo")
    if (
        hook.get("ok") is not True
        or not isinstance(hook.get("result"), dict)
        or hook["result"].get("url") != ""
    ):
        raise ProbeError("webhook")
    return Bot(id=user["id"], username=user.get("username"), secret=uuid4().hex)


class SetupSite(Site):
    actions = frozenset({"setup", "telegram", "model", "bot", "accept"})

    def __init__(self, installation, client, **kwargs):
        super().__init__(**kwargs)
        self.installation = installation
        self.client = client

    def extra(self, action, body):
        state = self.installation.current
        if action == "authorize" and not state.ready:
            return 409, DENIED
        if action in ("begin", "status") and not state.app:
            return 409, DENIED
        if action not in self.actions:
            return None
        if action == "setup":
            return (400, DENIED) if body else (200, state.summary())
        connected = self.result == {"status": "connected"}
        if action == "accept":
            if (
                not self.pipe
                or self.pipe.dialog.status != "profile"
                or not self.flow
                or body != {"flow": self.flow}
            ):
                return 409, DENIED
            self.pipe.accept_profile()
            return 200, {"status": "starting"}
        data = body.copy()
        if self.pipe or data.pop("revision", None) != state.revision:
            return 409, DENIED
        try:
            if action == "telegram":
                if connected or state.step != "telegram":
                    return 409, DENIED
                values = AppInput.model_validate(data)
                name = uuid4().hex
                new = self.installation.save(
                    state,
                    app=name,
                    timezone=values.timezone,
                    secret=("telegram", name, values.api_id + " " + values.api_hash),
                )
            elif not connected or not state.app:
                return 409, DENIED
            elif action == "model":
                new = self.set_model(state, data)
            else:
                if state.step not in ("bot", "ready"):
                    return 409, DENIED
                if data == {"skip": True} and data["skip"] is True:
                    new = self.installation.save(state, bot=None, step="ready")
                else:
                    if set(data) != {"token"}:
                        raise ValueError
                    bot = verify_bot(self.client, data["token"])
                    new = self.installation.save(
                        state,
                        bot=bot,
                        step="ready",
                        secret=("bot", bot.secret, data["token"]),
                    )
            return 200, new.summary()
        except (ValueError, TypeError):
            return 400, {"status": "invalid"}
        except ProbeError as error:
            return 422, {"status": str(error)}
        except OSError:
            return 503, {"status": "storage"}

    def set_model(self, state, data):
        step = "ready" if state.ready else "bot"
        if data == {"skip": True} and data["skip"] is True:
            return self.installation.save(state, model=None, step=step)
        model = ModelInput.model_validate(data)
        key = model.key
        if model.reuse_key:
            if not state.model or state.model.url != model.url:
                raise ValueError
            key = (self.installation.root / "writer" / state.model.secret).read_text()
        previous = state.model
        same = (
            model.reuse_key
            and previous
            and previous.name == model.name
            and previous.effort == model.effort
        )
        if not same:
            verify_model(self.client, model, key)
        since = None
        if model.background == "new":
            since = (
                previous.since
                if same and previous.background == "new"
                else _iso(_now())
            )
        name = uuid4().hex
        active = ActiveModel(
            **model.model_dump(exclude={"key", "reuse_key"}), secret=name, since=since
        )
        return self.installation.save(
            state, model=active, step=step, secret=("writer", name, key)
        )
