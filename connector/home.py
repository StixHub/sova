"""Local installation. One private UI for login, a separate origin for the archive."""

import os
import secrets
import socket
import threading
from pathlib import Path

import uvicorn

from assistant import browser_login
from assistant.api import create_app
from assistant.auth import Sessions
from assistant.config import Config
from desktop.client import OwnerChannel

from .control import Site
from .server import ROOT, Bookmark, server


def home_config(path, owner, *, writer_url=""):
    return Config(
        path,
        False,
        owner_id=str(owner),
        home_key=secrets.token_hex(32),
        study_proxy=writer_url,
    )


class HomePipe(OwnerChannel):
    """Fixed local reader socket. No shell, container control or SSH client."""

    def __init__(self, start, path="/socket/account/owner.sock"):
        super().__init__(start)
        self.link = socket.socket(socket.AF_UNIX)
        try:
            self.link.settimeout(4)
            self.link.connect(str(path))
            self.link.sendall(b"start\n" if start else b"status\n")
            self.link.setblocking(False)
        except OSError:
            self.close()
            raise

    def _read(self):
        try:
            return self.link.recv(16384)
        except BlockingIOError:
            return None

    def _write(self, data):
        self.link.sendall(data)

    def close(self):
        self.link.close()


def main():
    os.umask(0o077)
    config = home_config(
        "/db/assistant.sqlite3",
        int(os.environ["ASSISTANT_OWNER_ID"]),
        writer_url=os.getenv("ASSISTANT_STUDY_PROXY", ""),
    )
    app = create_app(config)
    sessions = Sessions(config)

    def approve(challenge):
        try:
            browser_login.approve(sessions, challenge)
            return True
        except (ValueError, PermissionError):
            return False

    site = Site(HomePipe, authorize=approve)
    launch = Path("/launch/Сова.html")
    with server(ROOT / "connector/ui/dist", 8767, site, home=True, docker=True) as http:
        # A stopped container may have left an expired single-use invitation.
        # This directory is dedicated to launch files and owned by this user.
        if (
            launch.parent.stat().st_uid != os.getuid()
            or launch.parent.stat().st_mode & 0o077
        ):
            raise PermissionError
        if (
            launch.exists()
            and not launch.is_symlink()
            and launch.is_file()
            and launch.stat().st_uid == os.getuid()
        ):
            launch.unlink()
        with Bookmark(site, http.origin, launch) as link:
            http.bookmark = link
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                uvicorn.run(
                    app,
                    host="0.0.0.0",
                    port=8768,
                    proxy_headers=False,
                    access_log=False,
                    log_level="critical",
                    server_header=False,
                )
            finally:
                http.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
