"""Fresh install and return to settings on loopback. External transports are synthetic."""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn
from run import ROOT, WEB

sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_account_sync import client, user
from test_setup_site import ok

from assistant import browser_login
from assistant.account_login import matrix
from assistant.account_sync import inventory
from assistant.api import create_app
from assistant.auth import Sessions
from assistant.home_reader import home_catalog
from assistant.local_settings import Installation
from assistant.standalone import configuration
from assistant.store import Store
from connector.server import Bookmark, server
from connector.setup import SetupSite
from desktop.client import Dialog


class Demo:
    def __init__(self, path):
        self.database = path / "db"
        self.catalog = None
        self.install = Installation(path / "config")
        self.sessions = None
        self.portal = None
        self.thread = None
        self.ready = False

    def pipe(self, start):
        owner = self

        class Pipe:
            def __init__(self):
                self.dialog = Dialog(start)
                self.accepted = False
                self.count = 0

            def poll(self):
                self.count += 1
                if not start:
                    event = {"status": "connected" if owner.catalog else "idle"}
                elif self.count == 1:
                    event = {
                        "status": "qr",
                        "matrix": matrix("tg://login?token=simulated"),
                    }
                elif self.count == 4:
                    event = {"status": "profile", "name": "Алексей · @sample"}
                elif self.accepted:
                    event = {"status": "connected"}
                else:
                    return None
                self.dialog.accept(event)
                return event

            def accept_profile(self):
                assert self.dialog.status == "profile"
                owner.catalog = home_catalog(
                    Store(owner.database), 42, first_owner=True
                )
                tg = client(
                    user(77, username="StudioDemo"), user(78, username="OtherChat")
                )
                asyncio.run(inventory(owner.catalog, tg))
                self.accepted = True

            def close(self):
                pass

        return Pipe()

    def authorize(self, challenge):
        if (
            self.sessions is None
            or self.sessions.config.installation != self.install.current
        ):
            self.stop()
            config = configuration(self.database, 42, self.install.current)
            app = create_app(config)
            self.sessions = Sessions(config)
            self.portal = uvicorn.Server(
                uvicorn.Config(
                    app, host="127.0.0.1", port=config.home_port, log_level="critical"
                )
            )
            self.thread = threading.Thread(target=self.portal.run, daemon=True)
            self.thread.start()
        if not self.portal.started:
            return False
        browser_login.approve(self.sessions, challenge)
        return True

    def stop(self):
        if self.portal:
            self.portal.should_exit = True
            self.thread.join(4)
            assert not self.thread.is_alive()
            self.portal = None


@contextmanager
def run_site(root):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    fixture = Demo(root)
    with httpx.Client(transport=httpx.MockTransport(ok)) as provider:
        site = SetupSite(
            fixture.install, provider, channel=fixture.pipe, authorize=fixture.authorize
        )
        with (
            server(ROOT / "connector/ui/dist", 0, site, home=True, portal=port) as http,
            Bookmark(site, http.origin, root / "launch" / "Сова.html") as bookmark,
        ):
            os.environ["SOVA_SETUP_PORT"] = str(http.server_port)
            os.environ["SOVA_WEB_PORT"] = str(port)
            http.bookmark = bookmark
            task = threading.Thread(
                target=http.serve_forever, args=(0.05,), daemon=True
            )
            task.start()
            try:
                yield (
                    bookmark.path.as_uri(),
                    http.origin,
                    "http://127.0.0.1:" + str(port),
                )
            finally:
                http.shutdown()
                task.join()
                fixture.stop()


def main():
    for path in (WEB, ROOT / "connector/ui"):
        subprocess.run(["npm", "run", "build"], cwd=path, check=True)
    for mode in ("skip", "enable"):
        with (
            tempfile.TemporaryDirectory(prefix="sova-setup-") as work,
            run_site(Path(work)) as (link, origin, portal),
        ):
            env = {
                "PATH": os.environ["PATH"],
                "HOME": work,
                "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
                    "PLAYWRIGHT_BROWSERS_PATH",
                    str(Path.home() / "Library/Caches/ms-playwright"),
                ),
                "NIT_E2E_BROWSER": os.getenv("NIT_E2E_BROWSER", "chrome"),
            }
            subprocess.run(
                ["node", WEB / "e2e/setup.mjs", mode, origin, portal],
                input=link,
                text=True,
                env=env,
                check=True,
                timeout=80,
            )


if __name__ == "__main__":
    main()
