"""Synthetic-only owner site and real personal FastAPI, without SSH or Telegram."""

import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from run import ROOT, WEB, build

sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import legacy_archive as study_sync
from fastapi.testclient import TestClient
from telethon.password import check_prime_and_good
from test_account_sync import client as fake_client
from test_account_sync import msg, user
from test_desktop import example
from test_study_sync import create_snapshot

from assistant import api, browser_login
from assistant.account_catalog import Catalog
from assistant.account_login import matrix
from assistant.account_sync import inventory, read_page
from assistant.auth import Sessions
from assistant.config import Config
from assistant.settings import SettingsRepo
from assistant.store import Store
from connector import server as website
from connector.control import Site
from desktop.client import Dialog

ORIGIN = "https://portal.example.test"
DEVICE = ROOT / "connector/ui"


def compare_libraries(ui, env):
    from desktop.client import confirm

    sample = "Пример 42 · synthetic only"
    event = example()
    challenge = event["challenge"]
    challenge["p"] = next(
        bytes(v).hex()
        for v in check_prime_and_good.__code__.co_consts
        if isinstance(v, (tuple, bytes)) and len(v) == 256
    )
    random = os.urandom(256)
    with patch("os.urandom", return_value=random):
        expected = json.loads(confirm(event, sample))
    subprocess.run(
        ["node", WEB / "e2e/owner_vectors.mjs", ui],
        check=True,
        text=True,
        env=env,
        input=json.dumps(
            {
                "data": {"challenge": challenge, "value": sample},
                "random": random.hex(),
                "expected": expected,
            }
        ),
    )


def fixture(root, home):
    if home:
        from assistant.home_reader import home_catalog
        from connector.home import home_config

        config = home_config(root / "db", 42)
        return config, home_catalog(Store(config.db_path), 42)
    cfg = Config(
        root / "db", False, owner_id="42", bot_token="fixture-only", webapp_url=ORIGIN
    )
    store = Store(cfg.db_path)
    repo = SettingsRepo(store, cfg)
    path = root / "from.db"
    now = datetime.now(UTC)
    create_snapshot(path, now)
    policy = {
        "owner": "42",
        "since": (now.date() - timedelta(days=30)).isoformat(),
        "until": (now + timedelta(days=31)).isoformat(),
        "chats": {
            "news": {"peer": -1000000000123, "role": "official"},
            "team": {"peer": -456, "role": "group"},
        },
        "folder": "ВШЭ",
    }
    study_sync.refresh(repo, path, policy, enroll=True)
    catalog = Catalog(store, study_sync.Policy.model_validate(policy), 42)
    catalog.attach()
    return cfg, catalog


class Snapshot:
    def __init__(self, catalog):
        self.catalog = catalog
        self.responses = []
        self.completed = 0
        self.started = 0
        dialog = user(77, username="BlueTit")
        dialog.entity.first_name = "Проект Синица"
        self.telegram = fake_client(dialog, user(78, username="OtherChat"))
        self.peers = {}

    def sync_selection(self):
        # A saved choice triggers one page through the real reader path. Bind
        # this to the completed request to avoid race-prone test sleeps.
        sid = self.catalog.sid(77)
        assert self.catalog.jobs() == [sid]
        self.telegram.get_messages.assert_not_awaited()
        self.telegram.get_messages.return_value = [
            msg(7, "Согласовали альбом. В печать передадим в пятницу.")
        ]
        asyncio.run(read_page(self.catalog, self.telegram, self.peers[sid], sid))
        self.telegram.get_messages.assert_awaited_once()

    def open(self, start):
        owner = self
        self.started += int(start)

        class Pipe:
            def __init__(self):
                self.dialog = Dialog(start)
                self.polls = 0
                self.closed = False

            def poll(self):
                assert not self.closed
                self.polls += 1
                event = None
                if not start:
                    event = {"status": "connected" if owner.completed else "idle"}
                elif self.polls == 1:
                    event = {
                        "status": "qr",
                        "matrix": matrix("tg://login?token=simulated"),
                    }
                elif self.polls == 4:
                    event = {"status": "clear"}
                elif self.polls == 5 or self.dialog.status == "verifying":
                    if len(owner.responses) == 2:
                        owner.completed += 1
                        owner.peers = asyncio.run(
                            inventory(owner.catalog, owner.telegram)
                        )
                        owner.telegram.get_messages.assert_not_awaited()
                        event = {"status": "connected"}
                    else:
                        event = example()
                        event["retry"] = bool(self.dialog.attempts)
                        event["challenge"]["p"] = next(
                            bytes(v).hex()
                            for v in check_prime_and_good.__code__.co_consts
                            if isinstance(v, (tuple, bytes)) and len(v) == 256
                        )
                        event["challenge"]["B"] = (
                            "61" if event["retry"] else "31"
                        ) * 256
                if event:
                    self.dialog.accept(event)
                return event

            def write_proof(self, line):
                obj = json.loads(line)
                assert (
                    set(obj) == {"A", "M1"}
                    and len(obj["A"]) == 512
                    and len(obj["M1"]) == 64
                )
                assert not owner.responses or obj["A"] != owner.responses[-1]["A"]
                owner.responses.append(obj)
                self.dialog.status = "verifying"
                self.dialog.attempts += 1
                self.dialog.event = None

            def close(self):
                self.closed = True

        return Pipe()


def backend(client, data):
    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def serve(self):
            size = int(self.headers.get("Content-Length", 0))
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower()
                in (
                    "cookie",
                    "content-type",
                    "origin",
                    "sec-fetch-site",
                    "x-sova-browser",
                )
            }
            # No shared client jar between browsers.
            client.cookies.clear()
            r = client.request(
                self.command,
                self.path,
                headers=headers,
                content=self.rfile.read(size),
                follow_redirects=False,
            )
            if (
                self.path == "/api/sources/batch"
                and self.command == "POST"
                and r.status_code == 200
            ):
                data.sync_selection()
            self.send_response(r.status_code)
            for k, v in r.headers.items():
                if k.lower() not in (
                    "content-length",
                    "content-encoding",
                    "transfer-encoding",
                ):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(r.content)))
            self.end_headers()
            self.wfile.write(r.content)

        do_GET = serve
        do_POST = serve

    return ThreadingHTTPServer(("127.0.0.1", 0), Gateway)


def run():
    with tempfile.TemporaryDirectory(prefix="sova-website-") as work:
        root = Path(work)
        env = {
            "PATH": os.environ["PATH"],
            "HOME": work,
            "VITE_SOVA_PAIRING_ORIGIN": ORIGIN,
            "PLAYWRIGHT_BROWSERS_PATH": str(
                Path.home() / "Library/Caches/ms-playwright"
            ),
            "NIT_E2E_BROWSER": os.environ.get("NIT_E2E_BROWSER", "chrome"),
        }
        build(root, env)
        subprocess.run(
            ["npm", "run", "build", "--", "--outDir", root / "ui"],
            cwd=DEVICE,
            env=env,
            check=True,
        )
        compare_libraries(root / "ui", env)
        home = "--home" in sys.argv
        cfg, catalog = fixture(root, home)
        env["SOVA_E2E_HOME"] = "1" if home else "0"
        data = Snapshot(catalog)
        with patch.object(api, "__file__", str(root / "assistant/api.py")):
            app = api.create_app(cfg)

        def grant(value):
            browser_login.approve(Sessions(cfg), value)
            return True

        site = Site(data.open, authorize=grant)

        async def avatar_rpc(action, batch):
            # Public test art, never a Telegram photo. The real API still checks
            # the signed-in session and the just-published catalog revision.
            assert action == "avatars" and batch["small"] is True
            return {
                sid: base64.b64encode((WEB / "public/sova.jpg").read_bytes()).decode()
                for sid in batch["source_ids"]
                if sid in (catalog.sid(77), "profile/self")
            }

        with (
            patch.object(api.account_api, "rpc", avatar_rpc),
            TestClient(
                app, base_url=cfg.api_origin(), client=("127.0.0.1", 17502)
            ) as client,
            backend(client, data) as remote,
            website.server(root / "ui", 0, site, home=home) as local,
            website.Bookmark(
                site,
                "http://127.0.0.1:8767",
                root / "sova-client-test" / "Вход в Сову.html",
            ) as bookmark,
        ):
            entry = (
                bookmark.path
                if home
                else website.shortcut(bookmark.path, root / "Сова")
            )
            local.origin = "http://127.0.0.1:8767"
            servers = [remote, local]
            for srv in servers:
                threading.Thread(
                    target=srv.serve_forever, args=(0.05,), daemon=True
                ).start()
            try:
                subprocess.run(
                    [
                        "node",
                        WEB / "e2e/owner.mjs",
                        str(local.server_port),
                        str(remote.server_port),
                    ],
                    input=entry.as_uri(),
                    text=True,
                    timeout=90,
                    env=env,
                    check=True,
                    cwd=root,
                )
                assert data.completed == 1 and len(data.responses) == 2
                assert data.started == 2  # one cancellation and one real attempt
                assert data.telegram.get_messages.await_count == int(home)
            finally:
                for srv in servers:
                    srv.shutdown()
                site.close()


if __name__ == "__main__":
    run()
