import json

import httpx
import pytest

from assistant.demo import _CHATS
from scripts.local_model_check import main


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("No network in model checker tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject)


@pytest.fixture
def local(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ASSISTANT_MODEL_URL", "https://ignored.invalid")
    monkeypatch.setenv("ASSISTANT_MODEL_KEY", "ignored")
    monkeypatch.setenv("ASSISTANT_DB_PATH", str(tmp_path / "ignored"))

    def run(task, handler):
        def respond(self, request):
            path = "embeddings" if task == "embedding" else "chat/completions"
            assert str(request.url) == f"http://127.0.0.1:8123/v1/{path}"
            assert "authorization" not in request.headers
            data = json.loads(request.content)
            assert data["model"] == "fixture"
            return handler(data)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
        main(["--task", task, "--port", "8123", "--model", "fixture"])
        assert not (tmp_path / "ignored").exists()
        return json.loads(capsys.readouterr().out)

    return run


@pytest.mark.parametrize("port", ["0", "65536", "1/remote"])
def test_invalid_port(port):
    with pytest.raises(SystemExit):
        main(["--task", "chat", "--port", port, "--model", "fixture"])


def test_chat(local):
    calls = []

    def reply(data):
        prompt = json.loads(data["messages"][-1]["content"])
        calls.append(prompt)
        if len(calls) == 1:
            assert [m["text"] for m in prompt["messages"]] == [
                row[-1] for row in _CHATS["practice"][3]
            ]
            value = {"flags": [1] * 6}
        elif len(calls) == 2:
            index = next(
                m["number"] for m in prompt["messages"] if "23 декабря" in m["text"]
            )
            value = {"quotes": [index]}
        elif len(calls) == 3:
            return httpx.Response(503)
        else:
            value = {"claims": []}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(value)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    result = local("chat", reply)
    assert result["после"]["reviewed"] == 6
    assert len(calls) == 7 and calls[-1]["digest"]
    assert "Что изменилось и какие вопросы остались открытыми?" in calls[-1]["question"]
    first, second, *rest = result["ответы"]
    assert first["тип"] == "цитаты" and first["ссылки"] == ["5"]
    assert first["совпадения"] == {"5": True}
    assert second["режим"] == "search" and second["тип"] == "поиск"
    assert rest[-1]["тип"] == "нет вывода"
    assert result["токены"]["chat"]["вход"] == 40
    assert result["токены"]["chat"]["без замера"] == 1


def test_unavailable_review(local):
    result = local("chat", lambda data: httpx.Response(503))
    assert result["после"]["reviewed"] == 0
    assert all(r["partial"] for r in result["ответы"])
    assert all(r["тип"] != "вывод" for r in result["ответы"])
    assert result["токены"]["review"]["вход"] is None


def test_embedding(local):
    def reply(data):
        vectors = []
        for i, text in enumerate(data["input"]):
            if "подпись" in text or "роспись" in text:
                v = [1, 0, 0, 0]
            elif "договоре" in text or "соглашения" in text:
                v = [0, 1, 0, 0]
            elif len(data["input"]) == 1:
                v = [0, 0, 1, 0]
            else:
                v = [0, 0, 0, 1]
            vectors.append({"index": i, "embedding": v})
        return httpx.Response(200, json={"data": vectors})

    result = local("embedding", reply)
    assert result["после открытия"] == 6 and result["после удаления"] == 0
    assert [r["найдено"] for r in result["запросы"]] == [["4"], ["2"], []]
    assert all(r["совпало"] for r in result["запросы"])
    assert result["токены"]["embedding_index"]["запросы"] == 1
    assert result["токены"]["embedding_query"]["без замера"] == 3


def test_no_false_negative_control(local):
    result = local("embedding", lambda data: httpx.Response(503))
    assert result["после открытия"] == 0
    assert not result["запросы"][-1]["совпало"]
