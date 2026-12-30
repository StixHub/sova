"""The install path uses one Linux image. CI needs no registry login."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.build_image import PLATFORMS, REGISTRY, blob, source_url

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / "ops/standalone.version").read_text().strip()


def services(**env):
    data = subprocess.check_output(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-p",
            "sova-check",
            "-f",
            ROOT / "compose.yaml",
            "--profile",
            "*",
            "config",
            "--format",
            "json",
        ],
        env={"PATH": os.environ["PATH"], "HOME": str(Path.home()), **env},
    )
    return json.loads(data)["services"]


def test_single_image_and_private_service_mounts():
    apps = services()
    assert set(apps) == {"setup", "reader", "web", "bot", "writer", "jobs", "tools"}
    assert {app["image"] for app in apps.values()} == {f"{REGISTRY}:{VERSION}"}
    assert set(PLATFORMS) == {"linux/arm64", "linux/amd64"}
    assert apps["tools"]["profiles"] == ["maintenance"]
    assert apps["tools"]["restart"] == "no"
    exposed = {}
    mounted = {}
    for role, app in apps.items():
        assert "build" not in app and not app.get("privileged")
        assert app["user"] == "10001:10001" and app["read_only"]
        assert app["cap_drop"] == ["ALL"] and app["logging"]["driver"] == "none"
        assert not app.get("devices") and "docker.sock" not in str(app)
        if role in {"tools", "jobs"}:
            assert app["network_mode"] == "none"
        if role != "tools":
            assert app["healthcheck"] and app["restart"] == "unless-stopped"
        if app.get("ports"):
            (port,) = app["ports"]
            assert port["host_ip"] == "127.0.0.1"
            exposed[role] = port["published"]
        for mount in app["volumes"]:
            assert mount["type"] == "volume"
            resource = mount["source"]
            mounted.setdefault(resource, set()).add(role)
            if (
                resource in {"preferences", "model_key", "bot_key", "telegram_key"}
                and role != "setup"
            ):
                assert mount["read_only"]
    assert exposed == {"setup": "8777", "web": "8778"}
    assert mounted["session"] == {"reader"}
    assert mounted["bot_key"] == {"setup", "bot"}
    assert mounted["model_key"] == {"setup", "writer"}
    assert mounted["telegram_key"] == {"setup", "reader"}
    assert mounted["launch"] == {"setup"}
    assert mounted["copies"] == mounted["recovery"] == {"tools"}
    assert "db" not in {v["source"] for v in apps["setup"]["volumes"]}


def test_explicit_ports_reach_the_browser_and_health_checks():
    apps = services(SOVA_SETUP_PORT="19071", SOVA_WEB_PORT="19072")
    for role, port in (("web", "19072"), ("setup", "19071")):
        app = apps[role]
        assert app["ports"][0]["published"] == port
        assert app["environment"]["SOVA_SETUP_PORT"] == "19071"
        assert app["environment"]["SOVA_WEB_PORT"] == "19072"
    assert apps["setup"]["environment"]["SOVA_PORTABLE"] == "1"


def test_release_numbers_and_local_command_contract():
    for path in ["install.sh", "install.ps1", "Dockerfile", "compose.yaml"]:
        text = (ROOT / path).read_text()
        assert VERSION in text, path
        if path.startswith("install"):
            assert REGISTRY in text
            assert "--privileged" not in text and "docker.sock:" not in text
    assert (ROOT / "install.ps1").read_bytes().isascii()


def test_readmes_link_to_the_image_without_pinning_a_release():
    for path in ["README.md", "README.ru.md"]:
        text = (ROOT / path).read_text()
        assert REGISTRY in text and f"{REGISTRY}:" not in text
        assert VERSION not in text
        assert "https://github.com/StixHub/sova/pkgs/container/sova" in text
        assert "https://sova.am/install | sh" in text
        assert "https://sova.am/install.ps1" in text
        assert "docker compose -f compose.demo.yaml up\n" in text
        assert "http://127.0.0.1:8765/" in text
        assert ".tar.gz" not in text and "releases/download" not in text


def test_english_setup_is_readable_without_russian_ui_labels():
    english = (ROOT / "README.md").read_text()
    switch = '<a href="README.ru.md">Русский</a>'
    assert switch in english
    assert 'href="README.md"' in (ROOT / "README.ru.md").read_text()
    guide = (ROOT / "docs/self-hosted.en.md").read_text()
    assert not re.search("[А-Яа-яЁё]", english.replace(switch, "") + guide)


@pytest.mark.parametrize("kind", ["sh", "pwsh"])
def test_docker_launcher_rejects_remote_context_before_writing_files(tmp_path, kind):
    cmd = shutil.which(kind)
    if cmd is None:
        pytest.skip(f"{kind} is not available")
    if kind == "sh":
        launch = [cmd, ROOT / "install.sh"]
    else:
        launch = [
            cmd,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            ROOT / "install.ps1",
        ]
    result = subprocess.run(
        launch,
        check=False,
        text=True,
        capture_output=True,
        timeout=20,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "DOCKER_HOST": "tcp://invalid.example:2375",
            "SOVA_NO_OPEN": "1",
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
            "POWERSHELL_UPDATECHECK": "Off",
        },
    )
    assert result.returncode
    assert "local Docker" in result.stderr or (kind == "sh" and os.getuid() == 0)
    assert not (tmp_path / ".sova-docker").exists()


def test_oci_manifest_checks_size_and_digest(tmp_path):
    payload = b"standalone"
    code = hashlib.sha256(payload).hexdigest()
    d = {"digest": "sha256:" + code, "size": len(payload)}
    p = tmp_path / "blobs" / "sha256" / code
    p.parent.mkdir(parents=True)
    p.write_bytes(payload)
    assert blob(tmp_path, d) == p
    p.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError):
        blob(tmp_path, d)
    with pytest.raises(ValueError):
        blob(tmp_path, d | {"digest": "other"})


def test_release_source_links_are_pinned_to_the_build_revision():
    revision = "a" * 40
    assert source_url(revision) == "https://github.com/StixHub/sova/tree/" + revision
    for bad in ("main", "HEAD", "v" + VERSION, revision[:12], revision + "/foo"):
        with pytest.raises(ValueError):
            source_url(bad)
