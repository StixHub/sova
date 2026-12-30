"""Fresh owner setup without any real external calls or credentials."""

import json

import httpx
import pytest

from assistant.local_settings import Installation, read_options
from connector.setup import SetupSite

KEY = "a" * 64
APP = {"api_id": "32123", "api_hash": "f" * 32, "timezone": "Asia/Yerevan"}
TOKEN = "7654321:" + "t" * 36
MODEL = {
    "url": "https://provider.invalid/v1",
    "name": "demo-model",
    "key": "fake-model-key",
    "effort": "none",
    "questions": True,
    "digests": True,
    "background": "off",
    "daily": 200,
    "background_daily": 40,
}


def ok(request):
    if request.url.host == "provider.invalid":
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer fake-model-key"
        body = json.loads(request.content)
        assert body["model"] == "demo-model"
        assert "reasoning_effort" not in body
        assert body["messages"][-1]["content"] == "Проверка подключения"
        return httpx.Response(
            200,
            json={
                "model": "demo-model",
                "choices": [
                    {"message": {"content": '{"items":[]}'}, "finish_reason": "stop"}
                ],
            },
        )
    assert request.url.host == "api.telegram.org"
    assert request.url.path.split("/")[-1] in ("getMe", "getWebhookInfo")
    me = {"id": 7654321, "username": "ExampleBot", "is_bot": True}
    return httpx.Response(
        200,
        json={
            "ok": True,
            "result": me if request.url.path.endswith("getMe") else {"url": ""},
        },
    )


@pytest.fixture()
def wizard(tmp_path):
    with httpx.Client(transport=httpx.MockTransport(ok)) as client:
        installation = Installation(tmp_path)
        site = SetupSite(
            installation, client, channel=lambda start: None, authorize=lambda c: True
        )
        grant = site.new_launch()
        assert site.call(KEY, "claim", {"grant": grant})[0] == 200
        yield site


def post(site, action, **data):
    rev = site.call(KEY, "setup", {})[1]["revision"]
    return site.call(KEY, action, {"revision": rev, **data})


def linked(site):
    assert post(site, "telegram", **APP)[0] == 200
    site.result = {"status": "connected"}


def test_only_current_owner_tab_can_change_integrations(wizard, tmp_path):
    assert wizard.call("b" * 64, "setup", {})[0] == 401
    assert post(wizard, "model", **MODEL)[0] == 409
    assert post(wizard, "bot", skip=True)[0] == 409
    for invalid in [
        {"api_hash": "1"},
        {"api_id": "0"},
        {"api_id": "1" * 18},
        {"timezone": "???event"},
    ]:
        assert post(wizard, "telegram", **(APP | invalid))[0] == 400
    assert read_options(tmp_path).app is None
    original = wizard.call(KEY, "setup", {})[1]
    linked(wizard)
    assert (
        wizard.call(KEY, "telegram", {"revision": original["revision"], **APP})[0]
        == 409
    )
    assert post(wizard, "telegram", **APP)[0] == 409
    assert post(wizard, "bot", skip=True)[0] == 409
    grant = wizard.new_launch()
    assert wizard.call("b" * 64, "claim", {"grant": grant})[0] == 200
    assert wizard.call(KEY, "setup", {})[0] == 401
    assert (
        wizard.call(
            "b" * 64, "model", {"revision": read_options(tmp_path).revision, **MODEL}
        )[0]
        == 409
    )


def test_both_integrations_can_be_skipped_and_enabled_later(wizard, tmp_path):
    linked(wizard)
    assert post(wizard, "model", skip=True)[1]["step"] == "bot"
    assert post(wizard, "bot", skip=True)[1]["step"] == "ready"
    state = read_options(tmp_path)
    assert state.ready and state.model is None and state.bot is None
    assert wizard.call(KEY, "authorize", {"challenge": "3" * 64})[0] == 200
    assert post(wizard, "model", **MODEL)[0] == 200
    status, summary = post(wizard, "bot", token=TOKEN)
    assert status == 200 and summary["bot"]["username"] == "ExampleBot"
    assert summary["model"]["background"] == "off"
    assert summary["timezone"] == "Asia/Yerevan"
    raw = json.dumps(summary) + (tmp_path / "public" / "settings.json").read_text()
    assert all(value not in raw for value in [TOKEN, MODEL["key"], APP["api_hash"]])
    state = read_options(tmp_path)
    assert state.ready and state.model and state.bot
    for directory, key, value in [
        ("bot", state.bot.secret, TOKEN),
        ("writer", state.model.secret, MODEL["key"]),
        ("telegram", state.app, APP["api_hash"]),
    ]:
        path = tmp_path / directory / key
        assert value in path.read_text()
        assert path.stat().st_mode & 0o077 == 0
    assert post(wizard, "model", skip=True)[0] == 200
    assert not list((tmp_path / "writer").iterdir())
    assert read_options(tmp_path).bot
    assert post(wizard, "bot", skip=True)[0] == 200
    assert not list((tmp_path / "bot").iterdir())


def test_initial_enabled_path_and_rejected_updates_keep_verified_settings(
    wizard, tmp_path
):
    linked(wizard)
    assert wizard.call(KEY, "authorize", {"challenge": "3" * 64})[0] == 409
    for bad in [
        {"name": "bad name"},
        {"url": "http://example.org/v1"},
        {"background": "silent"},
        {"daily": -1},
        {"key": "bearer key"},
    ]:
        assert post(wizard, "model", **(MODEL | bad))[0] == 400
    assert post(wizard, "model", **MODEL)[1]["step"] == "bot"
    assert post(wizard, "bot", token=TOKEN)[1]["step"] == "ready"
    before = read_options(tmp_path)
    for reason, status in (("credentials", 401), ("limited", 429), ("offline", 503)):
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda r, status=status: httpx.Response(status, text=MODEL["key"])
            )
        ) as client:
            wizard.client = client
            result = post(wizard, "model", **MODEL)
            assert result == (422, {"status": reason})
            assert post(wizard, "bot", token=TOKEN) == result
            assert read_options(tmp_path) == before
    assert len(list((tmp_path / "writer").iterdir())) == 1
    assert len(list((tmp_path / "bot").iterdir())) == 1


def test_webhook_or_wrong_bot_cannot_be_enabled(wizard, tmp_path):
    linked(wizard)
    post(wizard, "model", skip=True)
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: (
                ok(r)
                if r.url.path.endswith("/getMe")
                else httpx.Response(
                    200, json={"ok": True, "result": {"url": "https://other.invalid"}}
                )
            )
        )
    ) as client:
        wizard.client = client
        assert post(wizard, "bot", token=TOKEN) == (422, {"status": "webhook"})
        assert post(wizard, "bot", token=TOKEN.replace("7654", "7653"))[0] == 422
    assert not read_options(tmp_path).bot
