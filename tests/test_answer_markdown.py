"""Rich answers, real Markdown syntax, bound message links and delivery fallback."""

import json
from types import SimpleNamespace

import httpx
import pytest

from assistant import bot, digests, study_ai
from assistant import study_writer as writer
from assistant.config import Config

LINK = "https://t.me/c/123/42/92"
NOW = "2026-12-20T10:00+03:00"


def rows():
    return [
        {
            "id": "92",
            "topic_id": "42",
            "source_id": "a",
            "source_title": "Встреча",
            "text": "Сдача отчёта в среду.",
            "link": LINK,
            "version": "aa",
        },
        {
            "id": "93",
            "topic_id": "42",
            "source_id": "a",
            "source_title": "Встреча",
            "text": "Заседание во вторник.",
            "link": "https://t.me/c/123/42/93",
            "version": "ab",
        },
    ]


def render(items):
    records = [
        SimpleNamespace(
            fact=writer.Fact(
                title=row["text"], role="group", kind="original", activity=NOW
            ),
            evidence=[row],
        )
        for row in rows()
    ]
    return study_ai._render(study_ai._blocks(writer.Output(items=items), records, NOW))


def sample():
    text, sources = render(
        [
            writer.Item(
                text="## План\n\n**Сдача отчёта** в среду, а заседание во вторник.\n\n| Дело | День |\n| --- | --- |\n| Отчёт | *Среда* |\n\n- Взять `PDF`\n\n> Подсказка\n\n```python\nprint(data[1])\n```",
                refs=[1, 2],
                anchors=["Сдача отчёта", "заседание"],
            )
        ]
    )
    return {
        "text": text,
        "engine": writer.MODEL,
        "mode": "archive",
        "sources": sources,
        "partial": False,
    }


def test_named_links_are_assigned_by_server_and_never_inside_code():
    a = sample()
    assert "**[Сдача отчёта][1]**" in a["text"] and "[заседание][2]" in a["text"]
    assert a["text"].endswith("print(data[1])\n```")
    assert [r["id"] for r in a["sources"]] == ["92", "93"]
    for raw in [
        "Подделка [1]",
        "[Ловушка](https://bad.example)",
        "<b>Подмена</b>",
        "Подмена **12:30**",
        "Сдавай **467** листов",
    ]:
        with pytest.raises(writer.Unavailable):
            render([writer.Item(text=raw, refs=[1])])


def test_table_and_fence_keep_fallback_markers_outside_blocks():
    for body in (
        "Данные\n\n```\nответ\n```",
        "| Тема | День |\n|---|---|\n| Отчёт | среда |",
    ):
        text, _ = render(
            [writer.Item(text=body, refs=[1], anchors=["выдуманная фраза"])]
        )
        assert text == body + "\n\n[1]"


def telegram(tmp_path, transport):
    cfg = Config(
        tmp_path / "db",
        False,
        owner_id="42",
        bot_token="synthetic",
        bot_mode="study_app",
        webapp_url="https://example.test/",
    )
    return bot.Telegram(cfg, httpx.Client(transport=httpx.MockTransport(transport)))


def ok():
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})


def test_native_rich_answer_and_digest_use_verified_urls_and_preserve_controls(
    tmp_path,
):
    payloads = []

    def record(req):
        assert req.url.path.endswith("/sendRichMessage")
        body = json.loads(req.content)
        payloads.append(body)
        rich = body["rich_message"]
        assert rich["skip_entity_detection"] is True
        html = rich["html"]
        assert '<a href="' + LINK + '">Сдача отчёта</a>' in html
        assert "<strong>" in html and "<table" in html and "<th>" in html
        assert "<pre>" in html and "print(data[1])" in html and "<blockquote>" in html
        assert "https://t.me/c/123/42/93" in html
        assert "link_preview_options" not in body and "entities" not in body
        return ok()

    client = telegram(tmp_path, record)
    client.send(digests.direct_messages(sample())[0], reply_to=8)
    client.send_release(digests.telegram_text(sample()))
    assert payloads[0]["reply_parameters"]["message_id"] == 8
    assert (
        "view=history"
        in payloads[1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
    )


def test_rejected_format_falls_back_once_but_uncertain_send_is_not_duplicated(tmp_path):
    calls = []

    def reject(req):
        calls.append(req.url.path.split("/")[-1])
        if len(calls) == 1:
            return httpx.Response(
                400,
                json={
                    "ok": False,
                    "description": "Bad Request: can't parse rich message",
                },
            )
        body = json.loads(req.content)
        assert "Сдача отчёта" in body["text"] and "**" not in body["text"]
        assert LINK in req.content.decode()
        return ok()

    client = telegram(tmp_path, reject)
    client.send(digests.direct_messages(sample())[0])
    assert calls == ["sendRichMessage", "sendMessage"]

    def ambiguous(req):
        calls.append(req.url.path.split("/")[-1])
        raise httpx.ReadTimeout("no confirmation")

    with pytest.raises(RuntimeError):
        telegram(tmp_path, ambiguous).send(digests.direct_messages(sample())[0])
    assert calls == ["sendRichMessage", "sendMessage", "sendRichMessage"]


def test_anchor_does_not_control_destination_and_numbers_stay_in_order():
    text, refs = render(
        [
            writer.Item(text="Сначала заседание.", refs=[2], anchors=["заседание"]),
            writer.Item(text="Затем отчёт.", refs=[1], anchors=["отчёт"]),
        ]
    )
    assert text == "Сначала [заседание][1].\n\nЗатем [отчёт][2]."
    assert [s["id"] for s in refs] == ["93", "92"]


def test_wrong_topic_and_a_model_supplied_link_never_reach_the_transport(tmp_path):
    a = sample()
    a["sources"][1]["topic_id"] = "41"
    a["text"] += (
        "\n\n[картинка](https://bad.example) ![alt](https://bad.example/a) <b>текст</b>"
    )
    captured = []

    def record(req):
        captured.append(json.loads(req.content)["rich_message"]["html"])
        return ok()

    telegram(tmp_path, record).send(digests.direct_messages(a)[0])
    html = captured[0]
    assert LINK in html and "https://t.me/c/123/42/93" not in html
    assert "bad.example" not in html and "<b>текст" not in html
    assert "Источник 2" in html and "[2]" in html


def test_a_thread_number_is_not_evidence_for_a_quantity():
    record = SimpleNamespace(
        fact=writer.Fact(
            title="Встреча в среду",
            thread=17,
            role="group",
            kind="original",
            activity=NOW,
        )
    )
    with pytest.raises(writer.Unavailable):
        study_ai._validate("Приходи с 17 листами.", [record], NOW)


def test_numbers_in_code_and_numeric_link_labels_are_not_citation_destinations():
    from assistant.mcp_server import _references

    text = "Встреча в [2][1] часа.\n\n~~~python\nprint(data[2])\n~~~"
    refs = _references(text, rows(), demo=False)
    assert [r["message_id"] for r in refs] == ["92"]
    sources = list(digests._references({"text": text, "sources": rows()}))
    assert len(sources) == 1 and LINK in sources[0]
