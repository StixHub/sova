"""Run a local image as a new owner. Uses private temporary projects and synthetic data."""

import argparse
import asyncio
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from check_standalone import ROOT, legacy, ports, run

from assistant import recovery


class Install:
    def __init__(self, path, launcher, image):
        self.home = path / "owner home"
        self.home.mkdir(exist_ok=True)
        self.project = "sova-check-" + uuid4().hex[:12]
        self.root = self.home / f".{self.project}-docker"
        self.launcher = launcher
        self.image = image
        self.setup, self.web = ports()
        self.env = os.environ | {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "DOCKER_CONFIG": os.environ.get(
                "DOCKER_CONFIG", str(Path.home() / ".docker")
            ),
            "SOVA_INSTANCE": self.project,
            "SOVA_NO_OPEN": "1",
            "SOVA_SETUP_PORT": self.setup,
            "SOVA_WEB_PORT": self.web,
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
            "POWERSHELL_UPDATECHECK": "Off",
        }

    def cli(self, action, *, image=None, restore=None, ok=True, installed=False):
        if self.launcher == "sh":
            cmd = ["sh", self.root / "sova" if installed else ROOT / "install.sh"]
            if image:
                cmd.extend(["--local", image])
            cmd += [action, *(restore or [])]
        else:
            cmd = [
                self.launcher,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                self.root / "sova.ps1" if installed else ROOT / "install.ps1",
                "-Action",
                action,
            ]
            if image:
                cmd.extend(["-LocalImage", image])
            if restore:
                cmd.extend(["-Archive", restore[0], "-RecoveryKey", restore[1]])
        output = run(cmd, env=self.env, expect=ok, timeout=220)
        if ok and action in {"start", "restore", "rollback", "update"}:
            for role, inside, outside in [
                ("setup", 8767, self.setup),
                ("web", 8768, self.web),
            ]:
                actual = self.compose("port", role, str(inside)).strip()
                assert actual == "127.0.0.1:" + outside, (role, actual, outside)
        return output

    @property
    def active(self):
        return (self.root / "active").read_text().strip()

    def compose(self, *args, overlay=None, data=None):
        config = self.root / self.active.split(":")[1] / "compose.yaml"
        command = [
            "docker",
            "compose",
            "--env-file",
            self.root / "ports.env",
            "-p",
            self.project,
            "-f",
            config,
        ]
        if overlay:
            command.extend(["-f", overlay])
        return run(
            [*command, *args],
            env=self.env | {"SOVA_IMAGE": "sova-local:" + self.active.split(":")[1]},
            data=data,
        )

    def verify_rows(self):
        self.compose(
            "exec",
            "-T",
            "jobs",
            "python",
            "-",
            data="""
import sqlite3
from assistant.enrollment import owner_id
from pathlib import Path
db = Path("/db/assistant.sqlite3")
assert owner_id(db) == 42
with sqlite3.connect("file:/db/assistant.sqlite3?mode=ro", uri=True) as c:
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("SELECT COUNT(*) FROM data_message").fetchone()[0] == 1
    assert c.execute("SELECT linked FROM account_state").fetchone()[0] == 0
""",
        )

    def destroy(self):
        run(
            [
                "docker",
                "compose",
                "--env-file",
                os.devnull,
                "-p",
                self.project,
                "-f",
                ROOT / "compose.yaml",
                "--profile",
                "*",
                "down",
                "-v",
                "--remove-orphans",
            ],
            env=self.env | {"SOVA_IMAGE": self.image},
        )
        for kind in ("container", "volume", "network"):
            assert not run(
                [
                    "docker",
                    kind,
                    "ls",
                    "-q",
                    "--filter",
                    "label=com.docker.compose.project=" + self.project,
                ],
                env=self.env,
            ).strip()


@contextmanager
def installation(path, launcher, image):
    target = Install(path, launcher, image)
    try:
        yield target
    finally:
        target.destroy()


def journey(tmp, launcher, image, mode):
    with installation(tmp, launcher, image) as target:
        target.cli("start", image=image)
        fixtures = tmp / "fixtures"
        fixtures.mkdir(mode=0o755, exist_ok=True)
        fixtures.chmod(0o755)
        fixture = fixtures / "sitecustomize.py"
        shutil.copyfile(ROOT / "ops/offline_services.py", fixture)
        fixture.chmod(0o644)
        overlay = tmp / "offline.yaml"
        overlay.write_text(f"""
x-test: &test
  volumes:
    - "{fixtures.as_posix()}:/sandbox:ro"
  environment:
    PYTHONPATH: /sandbox
    SOVA_SYNTHETIC: "1"
services:
  setup: *test
  reader:
    <<: *test
    network_mode: none
  bot:
    <<: *test
    network_mode: none
  writer:
    <<: *test
    network_mode: none
""")
        target.compose(
            "up", "--pull", "never", "--no-build", "--wait", "-d", overlay=overlay
        )
        target.cli("open", installed=True)
        grant = target.root / "Sova.html"
        assert grant.is_file() and not grant.is_symlink()
        cid = target.compose("ps", "-q", "setup").strip()
        env = target.env | {
            "SOVA_INSTALL_TEST": "1",
            "SOVA_TEST_SETUP_CONTAINER": cid,
            "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
                "PLAYWRIGHT_BROWSERS_PATH",
                str(Path.home() / "Library/Caches/ms-playwright"),
            ),
        }
        print(
            run(
                [
                    "node",
                    ROOT / "web/e2e/setup.mjs",
                    mode,
                    "http://127.0.0.1:" + target.setup,
                    "http://127.0.0.1:" + target.web,
                ],
                env=env,
                data=grant.as_uri(),
            ),
            flush=True,
        )
        report = target.cli("doctor", installed=True)
        assert "Целостность архива проверена" in report
        assert "provider.invalid" not in report and "fake-model-key" not in report
        target.cli("stop", installed=True)


def maintenance(tmp, launcher, image):
    source = tmp / "legacy"
    db = asyncio.run(legacy(source))
    migrated = tmp / "new.sqlite3"
    recovery.migrate(db, 42, migrated)
    key = tmp / "input.agekey"
    copy = recovery.backup(migrated, tmp, key)
    with installation(tmp, launcher, image) as original:
        original.cli("restore", image=image, restore=(copy, key))
        original.verify_rows()
        original.cli("restore", restore=(copy, key), ok=False)
        original.cli("backup", installed=True)
        (archive,) = (original.root / "copies").glob("*.age")
        keys = (
            original.home
            / (".config/sova-docker" if launcher == "sh" else ".sova-recovery")
            / original.project
        )
        exported = keys / (archive.name + ".key")
        assert archive.is_file() and exported.is_file()
        original.cli("stop", installed=True)
        original.cli("start", installed=True)
        original.verify_rows()
        base = original.active
        other = "sova-check:next-" + uuid4().hex[:12]
        run(
            ["docker", "build", "--network=none", "-t", other, "-"],
            data=f"FROM {image}\nLABEL am.sova.test={other}\n",
        )
        try:
            original.cli("update", image=other)
            assert original.active != base
            original.verify_rows()
            original.cli("rollback", installed=True)
            assert original.active == base
            original.verify_rows()
        finally:
            run(["docker", "image", "rm", other])
        original.cli("uninstall", installed=True)
        original.cli("start", installed=True)
        original.verify_rows()
        with installation(tmp, launcher, image) as recovered:
            invalid = tmp / "wrong.key"
            invalid.write_text("invalid\n")
            recovered.cli("restore", image=image, restore=(archive, invalid), ok=False)
            recovered.cli("restore", image=image, restore=(archive, exported))
            recovered.verify_rows()
        print(
            "Restore, backup, restart, image update, rollback and data retention passed.",
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument(
        "--launcher", default="sh", help="sh or a PowerShell executable"
    )
    parser.add_argument(
        "--mode", choices=("maintenance", "skip", "enable", "all"), default="all"
    )
    args = parser.parse_args()
    if args.image.startswith("-") or not args.image:
        parser.error("Pass a trusted local image tag")
    if os.name == "nt":
        parser.error(
            "Run this isolated harness on Linux or macOS. The Windows installer itself is native PowerShell."
        )
    for mode in (
        ("skip", "enable", "maintenance") if args.mode == "all" else (args.mode,)
    ):
        with tempfile.TemporaryDirectory(prefix="sova-portable-") as work:
            folder = Path(work).resolve()
            if mode == "maintenance":
                maintenance(folder, args.launcher, args.image)
            else:
                journey(folder, args.launcher, args.image, mode)


if __name__ == "__main__":
    main()
