"""The offline installation is loopback-only and contains no operator inputs."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run(root, *args, **variables):
    return subprocess.run(
        [str(ROOT / "sova"), *args],
        check=False,
        cwd=root,
        text=True,
        capture_output=True,
        env={
            "HOME": str(root),
            "PATH": os.environ["PATH"],
            "SOVA_ROOT": str(root / "state"),
            **variables,
        },
        timeout=20,
    )


def test_standalone_entry_and_guidance(tmp_path):
    result = run(tmp_path, "help")
    assert result.returncode == 0
    for cmd in (
        "start",
        "open",
        "doctor",
        "backup",
        "restore",
        "update",
        "rollback",
        "stop",
    ):
        assert cmd in result.stdout
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize(
    "platform,configured,expected",
    [("Darwin", False, "desktop"), ("Darwin", True, "custom"), ("Linux", False, "")],
)
def test_finder_launcher_finds_user_docker_without_a_shell_profile(
    tmp_path, platform, configured, expected
):
    # No shell startup files, developer tools, or real Docker commands.
    commands = tmp_path / "commands"
    commands.mkdir()
    for name in ("dirname", "cat"):
        (commands / name).symlink_to(shutil.which(name))

    def script(path, body):
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    script(commands / "uname", f"echo {platform}")
    script(commands / "id", "echo 501")
    docker = tmp_path / ".docker/bin/docker"
    docker.parent.mkdir(parents=True)
    script(docker, 'echo desktop > "$HOME/used"; exit 1')
    if configured:
        script(commands / "docker", 'echo custom > "$HOME/used"; exit 1')
    result = subprocess.run(
        [str(ROOT / "Сова.command")],
        check=False,
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": str(commands), "SOVA_NO_OPEN": "1"},
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode != 0
    used = tmp_path / "used"
    if expected:
        assert used.exists(), result.stderr
        assert used.read_text().strip() == expected
    else:
        assert not used.exists()
        assert "Установите Docker" in result.stderr
    assert not (tmp_path / ".sova").exists()


@pytest.mark.parametrize("invalid", ("../state", "/", "", "collision", "link", "owned"))
def test_root_must_be_private_and_dedicated(tmp_path, invalid):
    before = tmp_path / "untouched"
    before.mkdir(mode=0o755)
    (before / "keep").touch()
    (tmp_path / "alias").symlink_to(before)
    value = {
        "collision": str(before),
        "link": str(tmp_path / "alias"),
        "owned": str(tmp_path),
    }.get(invalid, invalid)
    result = run(tmp_path, "start", SOVA_ROOT=value, DOCKER_HOST="tcp://localhost:2233")
    assert result.returncode
    assert list(before.iterdir()) == [before / "keep"]


@pytest.mark.parametrize(
    "port", ("0", "800", "-9", "65536", "127.0.0.1:8080", "8778", "09000", "foo")
)
def test_ports_are_high_distinct_decimal_before_start(tmp_path, port):
    result = run(
        tmp_path, "start", SOVA_SETUP_PORT=port, DOCKER_HOST="tcp://localhost:2233"
    )
    assert result.returncode
    assert "порт" in result.stderr.lower()
    assert not (tmp_path / "state").exists()


def test_standalone_runtime_boundaries(tmp_path, no_create_bind):
    env = dict(
        os.environ,
        SOVA_IMAGE="sova-standalone:test",
        SOVA_ROOT=str(tmp_path),
        SOVA_UID="501",
        SOVA_GID="20",
        SOVA_WEB_PORT="28778",
        SOVA_SETUP_PORT="28777",
    )
    data = json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                "sova-check",
                "-f",
                "ops/standalone.yaml",
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=env,
        )
    )
    apps = data["services"]
    assert set(apps) == {"setup", "web", "reader", "bot", "writer", "jobs"}
    assert apps["jobs"]["network_mode"] == "none"
    ports = {role: s["ports"] for role, s in apps.items() if s.get("ports")}
    assert {
        role: [(p["host_ip"], p["published"]) for p in ps] for role, ps in ports.items()
    } == {"web": [("127.0.0.1", "28778")], "setup": [("127.0.0.1", "28777")]}
    for role, service in apps.items():
        assert service["image"] == "sova-standalone:test" and "build" not in service
        assert service["read_only"] and service["cap_drop"] == ["ALL"]
        assert service["restart"] == "unless-stopped" and service["healthcheck"]
        assert service["user"] == "501:20" and service["logging"]["driver"] == "none"
        assert not service.get("privileged") and "docker.sock" not in str(service)
        assert not set(service.get("environment", {})) - {
            "SOVA_SETUP_PORT",
            "SOVA_WEB_PORT",
            "SOVA_MINIAPP",
        }
        mounts = {m["target"]: m for m in service.get("volumes", [])}
        for target in (
            "/account",
            "/settings/telegram",
            "/settings/bot",
            "/settings/writer",
            "/settings",
            "/launch",
            "/db",
        ):
            assert (target in mounts) is (
                role
                in {
                    "/account": ["reader"],
                    "/settings/telegram": ["reader"],
                    "/settings/bot": ["bot"],
                    "/settings/writer": ["writer"],
                    "/settings": ["setup"],
                    "/launch": ["setup"],
                    "/db": ["reader", "bot", "jobs", "web"],
                }[target]
            )
        for path, mount in mounts.items():
            if path.startswith("/settings/"):
                assert mount["read_only"]
            if mount["type"] == "bind":
                assert mount["source"].startswith(str(tmp_path) + "/")
                assert mount["bind"] == no_create_bind
        assert ("/owner" in mounts) is (role in ("setup", "reader"))
        assert ("/gate" in mounts) is (role in ("setup", "web"))
        assert ("/socket/account" in mounts) is (role == "web")


def test_miniapp_profile_is_explicit_local_socket_only_and_isolated(
    tmp_path, no_create_bind
):
    env = dict(
        os.environ,
        SOVA_IMAGE="sova-standalone:test",
        SOVA_ROOT=str(tmp_path),
        SOVA_UID="501",
        SOVA_GID="20",
        SOVA_WEB_PORT="28778",
        SOVA_SETUP_PORT="28777",
        SOVA_MINIAPP="1234567 https://sova.example.org",
    )
    data = json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                "sova-check",
                "-f",
                "ops/standalone.yaml",
                "--profile",
                "miniapp",
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=env,
        )
    )
    apps = data["services"]
    web = apps["miniapp"]
    assert web["profiles"] == ["miniapp"]
    assert web["network_mode"] == "none"
    assert not web.get("ports")
    assert set(web["environment"]) == {"SOVA_MINIAPP"}
    assert web["environment"]["SOVA_MINIAPP"] == env["SOVA_MINIAPP"]
    assert {
        name
        for name, service in apps.items()
        if service.get("environment", {}).get("SOVA_MINIAPP")
    } == {"bot", "miniapp"}
    mounts = {m["target"]: m for m in web["volumes"]}
    assert set(mounts) == {
        "/db",
        "/meter",
        "/settings/bot",
        "/settings/public",
        "/site",
        "/socket/writer",
        "/socket/account",
    }
    for m in mounts.values():
        if m["type"] == "bind":
            assert m["bind"] == no_create_bind
        assert m["target"] in ("/db", "/site") or m["read_only"]
    assert "miniapp" in run(tmp_path, "help").stdout


CURRENT = "sova-local:" + "a" * 64
PREVIOUS = "sova-local:" + "b" * 64


@pytest.fixture
def installed(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "installation").write_text("sova-0123456789abcdef 8777 8778\n")
    (state / "active").write_text(CURRENT + "\n")
    (state / "previous").write_text(PREVIOUS + "\n")
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
set -eu
case "$*" in
  'context inspect '*) echo unix:///tmp/docker.sock ;;
  'info '*) echo 'linux/amd64 28.1' ;;
  'compose version '*) echo 2.24 ;;
  'image inspect '*)
    for tag do :; done
    [ ! -f "$HOME/$tag" ] || exit 1
    echo "sha256:${tag#sova-local:} linux/amd64 1 test" ;;
  'compose '*' config -q') ;;
  'compose '*' stop') rm -f "$HOME/running" ;;
  'compose '*' up '*)
    cat "$SOVA_ROOT/active" >> "$HOME/at-start"
    [ "$SOVA_IMAGE" != "${FAIL_START:-}" ] || exit 1
    echo "$SOVA_IMAGE" > "$HOME/running" ;;
  'compose '*' ps '*) printf '%s\\n' "${SERVICES:-}" ;;
  'run '*' assistant.maintenance check') ;;
  'run '*' assistant.maintenance before-update')
    echo "$SOVA_IMAGE" >> "$HOME/backups"
    if [ -n "${DISAPPEAR:-}" ]; then touch "$HOME/$DISAPPEAR"; fi ;;
  'run '*' assistant.maintenance doctor') exit "${DOCTOR_RESULT:-0}" ;;
  *) echo "Unexpected command: $*" >&2; exit 99 ;;
esac
"""
    )
    docker.chmod(0o700)

    def cli(command, **env):
        return run(tmp_path, command, PATH=f"{tmp_path}:{os.environ['PATH']}", **env)

    return cli


def test_rollback_with_missing_active_uses_previous_for_backup(tmp_path, installed):
    (tmp_path / CURRENT).touch()
    result = installed("rollback")
    assert result.returncode == 0, result.stderr
    for name in ("state/active", "running", "backups"):
        assert (tmp_path / name).read_text().strip() == PREVIOUS


@pytest.mark.parametrize("failure", ["DISAPPEAR", "FAIL_START"])
def test_failed_switch_keeps_current_bootable(tmp_path, installed, failure):
    result = installed("rollback", **{failure: PREVIOUS})
    assert result.returncode != 0
    assert (tmp_path / "state/active").read_text().strip() == CURRENT
    assert (tmp_path / "running").read_text().strip() == CURRENT
    assert set((tmp_path / "at-start").read_text().splitlines()) == {CURRENT}
    assert (tmp_path / "state/previous").read_text().strip() == PREVIOUS


def test_doctor_reports_missing_core_services_and_copy_on_failure(tmp_path, installed):
    copies = tmp_path / "state/copies"
    copies.mkdir()
    backup = copies / "sova-20261229-120000Z-abcdef01.age"
    backup.write_bytes(b"synthetic")
    (copies / "sova-private-message.age").touch()
    result = installed("doctor", SERVICES="setup running healthy", DOCTOR_RESULT="1")
    assert result.returncode != 0
    assert "./sova start" in result.stdout
    assert backup.name in result.stdout
    assert "private-message" not in result.stdout
    assert "ключ" in result.stdout.lower()


def test_doctor_only_requires_core_and_warns_about_key_permissions(tmp_path, installed):
    services = "\n".join(
        f"{name} running healthy" for name in ("setup", "web", "reader", "jobs")
    )
    copies = tmp_path / "state/copies"
    copies.mkdir()
    (copies / "sova-20261229-120000Z-abcdef01.age").write_bytes(b"synthetic")
    key = tmp_path / ".config/sova/sova-0123456789abcdef/owner.agekey"
    key.parent.mkdir(parents=True)
    key.write_text("private-key")
    key.chmod(0o644)
    result = installed("doctor", SERVICES=services + "\nbot exited unhealthy")
    assert result.returncode == 0, result.stderr
    assert "600" in result.stdout and "private-key" not in result.stdout
    key.chmod(0o600)
    result = installed(
        "doctor",
        SERVICES=services.replace("jobs running healthy", "jobs running unhealthy"),
    )
    assert result.returncode != 0
    assert "600" not in result.stdout and "./sova start" in result.stdout


def test_rollback_success_swaps_images_after_start(tmp_path, installed):
    result = installed("rollback")
    assert result.returncode == 0, result.stderr
    for name in ("state/active", "running"):
        assert (tmp_path / name).read_text().strip() == PREVIOUS
    assert set((tmp_path / "at-start").read_text().splitlines()) == {CURRENT}
    for name in ("state/previous", "backups"):
        assert (tmp_path / name).read_text().strip() == CURRENT
