"""Offline compose contract. No containers or live credentials needed."""

import json
import subprocess


def project(file):
    return json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-f",
                file,
                "--profile",
                "*",
                "config",
                "--format",
                "json",
            ]
        )
    )


def test_demo(monkeypatch):
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    config = project("compose.demo.yaml")
    assert config["name"] == "sova-demo"
    assert config["name"] != project("compose.yaml")["name"]
    demo = config["services"]
    assert set(demo) == {"demo"}
    app = demo["demo"]
    env = app["environment"]
    assert env["ASSISTANT_MODE"] == "demo"
    assert env["ASSISTANT_DEMO_DOCKER"] == "1"
    (port,) = app["ports"]
    assert port["host_ip"] == "127.0.0.1"
    assert port["published"] == env["ASSISTANT_DEMO_PORT"]
    assert all(v["type"] == "volume" for v in app["volumes"])


def test_shipping_code_has_no_external_archive_runtime():
    from pathlib import Path

    from assistant import migrate_owner

    assert not Path("ops/study.yaml").exists()
    assert not Path("assistant/study_sync.py").exists()
    assert migrate_owner.Policy.__module__ == "assistant.migrate_owner"
    for file in Path("assistant").rglob("*.py"):
        text = file.read_text()
        assert "monitor.db" not in text and "telegram-monitor" not in text
        assert 'root / "review.db"' not in text and 'root / "map.json"' not in text
