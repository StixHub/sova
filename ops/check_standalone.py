"""Disposable, offline release gate. Operates only on fresh directories and projects."""

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from pyrage.x25519 import Identity

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_account_sync import choose, client, msg, user

from assistant.account_sync import inventory, read_page
from assistant.enrollment import owner_id
from assistant.home_reader import home_catalog
from assistant.store import Store


def run(cmd, *, env=None, data=None, expect=True, timeout=160):
    r = subprocess.run(
        cmd,
        env=env,
        text=True,
        input=data,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if expect != (r.returncode == 0):
        raise AssertionError((cmd[:2], r.stdout[-700:], r.stderr[-1200:]))
    return r.stdout if expect else r.stderr


def ports():
    with socket.socket() as a, socket.socket() as b:
        for sock in (a, b):
            sock.bind(("127.0.0.1", 0))
        return [str(sock.getsockname()[1]) for sock in (a, b)]


async def legacy(path):
    home = path / "db" / "assistant.sqlite3"
    catalog = home_catalog(Store(home), 42)
    tg = client(user(77, username="DesignOffice"))
    peers = await inventory(catalog, tg)
    sid = choose(catalog)
    tg.get_messages.return_value = [msg(7, "Афиша первой выставки")]
    await read_page(catalog, tg, peers[sid], sid)
    (path / "owner").write_text("42\n")
    return home


class Local:
    def __init__(self, tmp, kit):
        self.state = tmp / ("local " + uuid4().hex)
        self.keyroot = tmp / "keys"
        self.setup, self.web = ports()
        self.kit = kit
        self.env = os.environ | {
            "SOVA_ROOT": str(self.state),
            "SOVA_NO_OPEN": "1",
            "XDG_CONFIG_HOME": str(self.keyroot),
            "SOVA_SETUP_PORT": self.setup,
            "SOVA_WEB_PORT": self.web,
        }

    @property
    def project(self):
        return (self.state / "installation").read_text().split()[0]

    @property
    def db(self):
        return self.state / "db" / "assistant.sqlite3"

    @property
    def page(self):
        return self.state / "launch" / "Сова.html"

    def cli(self, *args, ok=True, kit=None):
        kit = kit or self.kit
        env = self.env | {"SOVA_LOCAL_IMAGE": (kit / "IMAGE").read_text().strip()}
        return run([kit / "sova", *args], env=env, expect=ok)

    def verify_rows(self):
        assert owner_id(self.db) == 42
        with closing(sqlite3.connect(self.db)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("SELECT COUNT(*) FROM data_message").fetchone() == (1,)
            assert not db.execute("SELECT 1 FROM account_access").fetchone()
            assert db.execute("SELECT linked FROM account_state").fetchone() == (0,)
        assert not Store(self.db).search("Афиша")

    def destroy(self):
        if not (self.state / "installation").exists():
            return
        run(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                self.project,
                "-f",
                self.kit / "ops/standalone.yaml",
                "--profile",
                "miniapp",
                "down",
                "-v",
                "--remove-orphans",
            ],
            env=self.env
            | {
                "SOVA_IMAGE": "sova-local:offline-check",
                "SOVA_UID": str(os.getuid()),
                "SOVA_GID": str(os.getgid()),
            },
        )
        for kind in ("container", "network", "volume"):
            assert not run(
                [
                    "docker",
                    kind,
                    "ls",
                    "-q",
                    "--filter",
                    "label=com.docker.compose.project=" + self.project,
                ]
            ).strip()


@contextmanager
def install(tmp, kit):
    obj = Local(tmp, kit)
    try:
        yield obj
    finally:
        obj.destroy()


@contextmanager
def alternate(tmp, kit, first):
    """A same-format, label-only rebuild, with a different immutable image ID."""
    test = tmp / "testkit"
    test.mkdir()
    for path in ("ops", "sova"):
        origin = kit / path
        if origin.is_dir():
            shutil.copytree(origin, test / path)
        else:
            shutil.copy(origin, test / path)
    tag = "sova-check:kit-" + uuid4().hex[:12]
    secondary = None
    run(
        ["docker", "build", "--network=none", "-t", tag, "-"],
        data=f"FROM {first}\nLABEL am.sova.test={tag}\n",
    )
    try:
        (test / "IMAGE").write_text(tag + "\n")
        secondary = (
            "sova-local:"
            + run(["docker", "image", "inspect", "--format", "{{.Id}}", tag])
            .strip()
            .split(":")[1]
        )
        yield test
    finally:
        if (
            secondary
            and secondary != first
            and run(["docker", "image", "ls", "-q", secondary]).strip()
        ):
            run(["docker", "image", "rm", secondary])
        run(["docker", "image", "rm", tag])


def check_payload(image, platform):
    """Inspect only the shipped application files inside the actual runtime image."""
    run(
        [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--network=none",
            "--platform",
            "linux/" + platform,
            "--read-only",
            "--entrypoint",
            "python",
            image,
            "-c",
            """
from pathlib import Path
import pyrage
from assistant import standalone, api, account_sync, maintenance, home_bot, study_writer
from connector import setup, server
from desktop import client
roots = ("web/dist", "connector", "desktop", "assistant")
forbidden = (b'app.sova.am', b'sova-alpha-api', b'sova-personal-reader', b'portal.example.test', b'/.ssh/')
paths = [p for d in roots for p in Path(d).rglob('*') if p.is_file()]
assert all(Path(d).is_dir() for d in roots) and len(paths) > 40
files = [str(p) for p in paths if any(w in p.read_bytes().lower() for w in forbidden)]
assert not files, files
assert not client.SSH
assert not any(p.suffix in (".sqlite", ".sqlite3", ".session", ".key", ".age", ".pem", ".env") for p in paths)
""",
        ]
    )


def check_site(target):
    """Only start the networkless profile. No bot, reader or real TLS service."""
    from assistant.local_settings import AppInput, Bot, Installation

    target.cli("stop")
    # The wizard normally creates these files. All values are synthetic.
    config = Installation(target.state / "settings")
    app = AppInput(api_id="12345", api_hash="a" * 32, timezone="UTC")
    bot = Bot(id=1234567, username="ExampleBot", secret="b" * 32)
    config.save(config.current, app="1" * 32, timezone=app.timezone, step="bot")
    target.cli("miniapp", "https://sova.example.org", ok=False)
    config.save(
        config.current,
        step="ready",
        bot=bot,
        secret=("bot", bot.secret, "1234567:" + "t" * 36),
    )
    target.cli("miniapp", "http://sova.example.org", ok=False)
    target.cli("miniapp", "https://sova.example.org/bad", ok=False)
    target.cli("miniapp", "https://sova.example.org")
    binding = (target.state / "miniapp").read_text().strip()
    assert binding == "1234567 https://sova.example.org"
    env = target.env | {
        "SOVA_UID": str(os.getuid()),
        "SOVA_GID": str(os.getgid()),
        "SOVA_IMAGE": (target.state / "active").read_text().strip(),
        "SOVA_MINIAPP": binding,
    }
    cli = [
        "docker",
        "compose",
        "--env-file",
        "/dev/null",
        "-p",
        target.project,
        "-f",
        target.kit / "ops/standalone.yaml",
        "--profile",
        "miniapp",
    ]
    run(
        [
            *cli,
            "up",
            "--pull",
            "never",
            "--no-build",
            "--wait",
            "--wait-timeout",
            "40",
            "--no-deps",
            "-d",
            "miniapp",
        ],
        env=env,
    )
    assert (
        run([*cli, "ps", "--status", "running", "--services"], env=env).strip()
        == "miniapp"
    )
    run(
        [*cli, "exec", "-T", "miniapp", "python", "-"],
        env=env,
        data="""
import httpx
import time, hmac, hashlib, json
from urllib.parse import urlencode

base = "https://sova.example.org"
with httpx.Client(transport=httpx.HTTPTransport(uds="/site/miniapp.sock"), base_url=base.replace("https:", "http:")) as app:
    assert app.get("/").status_code == 403
    app.headers.update({"Origin":base,"X-Forwarded-Proto":"https"})
    assert app.get("/").status_code == 200
    assert app.get("/connect").status_code == 404
    assert app.get("/api/state").status_code == 401
    fields = dict(user=json.dumps({"id":42,"first_name":"Sample"}),auth_date=str(int(time.time())))
    key = hmac.digest(b"WebAppData", b"1234567:"+b"t"*36, "sha256")
    body = chr(10).join(f"{k}={v}" for k,v in sorted(fields.items()))
    fake = urlencode(dict(fields, hash=hmac.new(key,body.encode(),hashlib.sha256).hexdigest()))
    response = app.post("/api/session",json={"init_data":fake})
    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]
""",
    )
    target.cli("miniapp", "off")
    assert not (target.state / "miniapp").exists()
    with closing(sqlite3.connect(target.db)) as db:
        assert not db.execute("SELECT 1 FROM mini_sessions").fetchone()
    print("optional Mini App, owner-only HTTPS socket and shutdown passed", flush=True)


def check(tmp, kit):
    old = tmp / "old"
    old_db = asyncio.run(legacy(old))
    with install(tmp, kit) as source:
        source.cli("migrate", old)
        check_payload(
            (source.state / "active").read_text().strip(),
            (kit / "ARCH").read_text().strip(),
        )
        assert not (source.state / "settings/public/settings.json").exists()
        assert "Целостность архива проверена" in source.cli("doctor")
        source.verify_rows()
        assert Store(old_db).search("Афиша")
        assert "Подключение" not in source.cli("open")
        assert source.page.stat().st_mode & 0o077 == 0
        assert f"127.0.0.1:{source.setup}/connect#" in source.page.read_text()
        print("import and doctor passed", flush=True)
        source.cli("stop")
        source.cli("doctor", ok=False)
        source.verify_rows()
        source.cli("start")
        source.cli("backup")
        (backup,) = list((source.state / "copies").glob("*.age"))
        key = source.keyroot / "sova" / source.project / "owner.agekey"
        assert key.is_file() and backup.read_bytes().startswith(b"age-encryption.org/")
        assert backup.name in source.cli("doctor")
        print("restart and backup passed", flush=True)
        with install(tmp, kit) as target:
            # A failed first run must not pin the busy port pair forever.
            target.env.update(SOVA_SETUP_PORT=source.setup, SOVA_WEB_PORT=source.web)
            assert "порт" in target.cli("start", ok=False)
            assert not (target.state / "active").exists()
            target.env.update(SOVA_SETUP_PORT=target.setup, SOVA_WEB_PORT=target.web)
            bad = tmp / "bad.age"
            bad.write_bytes(backup.read_bytes()[:512])
            wrong = tmp / "wrong.key"
            target.cli("restore", backup, wrong, ok=False)
            assert not target.db.exists()
            wrong.write_text(str(Identity.generate()))
            wrong.chmod(0o600)
            target.cli("restore", backup, wrong, ok=False)
            assert not target.db.exists()
            target.cli("restore", bad, key, ok=False)
            assert not target.db.exists()
            target.cli("restore", backup, key)
            target.verify_rows()
            target.cli("restore", backup, key, ok=False)
            target.verify_rows()
            check_site(target)
            target.cli("uninstall")
            assert target.db.exists()
        print(
            "fresh restore, damaged backup and protected existing data passed",
            flush=True,
        )
        first = (source.state / "active").read_text().strip()
        with alternate(tmp, kit, first) as updated:
            key.chmod(0o644)
            source.cli("update", kit=updated, ok=False)
            assert (source.state / "active").read_text().strip() == first
            assert len(list((source.state / "copies").glob("*.age"))) == 1
            key.chmod(0o600)
            source.cli("update", kit=updated)
            assert (source.state / "active").read_text().strip() != first
            source.verify_rows()
            source.cli("rollback")
            assert (source.state / "active").read_text().strip() == first
            assert len(list((source.state / "copies").glob("*.age"))) == 3
            source.verify_rows()
        # Simulate the old launcher interrupted after committing an unusable
        # target. Only edit our throwaway project, never remove a shared tag.
        source.cli("stop")
        (source.state / "previous").write_text(first + "\n")
        (source.state / "active").write_text("sova-local:" + "0" * 64 + "\n")
        source.cli("rollback")
        assert (source.state / "active").read_text().strip() == first
        assert len(list((source.state / "copies").glob("*.age"))) == 4
        source.verify_rows()
        source.cli("doctor")
        print(
            "aborted update, replacement, rollback and lost image recovery passed",
            flush=True,
        )


def image_fixture(image, target):
    """Use only the requested local image. No pull, build or registry access."""
    if not image or image.startswith("-"):
        raise ValueError("Supply a local Sova image tag")
    info = json.loads(run(["docker", "image", "inspect", image]))[0]
    labels = info["Config"]["Labels"]
    version = labels.get("org.opencontainers.image.version", "")
    if (
        not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?", version)
        or info["Os"] != "linux"
        or labels.get("am.sova.storage") != "1"
        or info["Architecture"] not in ("arm64", "amd64")
    ):
        raise ValueError("Expected a compatible Sova image")
    (target / "ops").mkdir(parents=True)
    for name in ("sova", "ops/standalone.yaml", "LICENSE"):
        shutil.copy(ROOT / name, target / name)
    (target / "IMAGE").write_text(info["Id"] + "\n")
    (target / "ARCH").write_text(info["Architecture"] + "\n")
    (target / "ops/standalone.version").write_text(version + "\n")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="sova-release-") as path:
        root = Path(path).resolve()
        kit = image_fixture(args.image, root / "fixture")
        check(root, kit)
    print("Release gate passed. Synthetic data only.", flush=True)


if __name__ == "__main__":
    main()
