"""Fast local readiness checks. Never contact an external service or log a body."""

import json
import os
import socket
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path


def web(port, published, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "GET", path, headers={"Host": "127.0.0.1:" + os.environ[published]}
        )
        return conn.getresponse().status == 200
    finally:
        conn.close()


def recent(path, seconds, expected=None):
    f = Path(path)
    return 0 <= time.time() - f.stat().st_mtime < seconds and (
        expected is None or f.read_text() == expected
    )


def launch_file():
    return Path("/launch") / (
        "Sova.html" if os.environ.get("SOVA_PORTABLE") == "1" else "Сова.html"
    )


def healthy(role):
    if role == "setup":
        return launch_file().is_file() and web(8767, "SOVA_SETUP_PORT", "/connect")
    if not recent("/tmp/active", 30):
        return False
    current = Path("/tmp/active").read_text()
    try:
        data = json.loads(Path("/settings/public/settings.json").read_text())
    except FileNotFoundError:
        data = {}
    ready = data.get("step") == "ready" and data.get("app")
    if role == "miniapp":
        from .home_site import origin
        from .local_settings import Options

        target = origin(Options.model_validate(data)) and data["revision"]
    elif role == "reader":
        target = data.get("app")
    else:
        target = (
            ready
            and (role != "writer" or data.get("model"))
            and (role != "bot" or data.get("bot"))
            and data["revision"]
        )
    if not target:
        return current == "waiting"
    version, pid = current.split()
    if version != target:
        return False
    os.kill(int(pid), 0)
    if role == "miniapp":
        with socket.socket(socket.AF_UNIX) as link:
            link.settimeout(3)
            link.connect("/site/miniapp.sock")
            # TLS terminates outside Docker. A request without an explicit
            # HTTPS scheme must be refused even from this private socket.
            link.sendall(
                b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            )
            return link.makefile("rb").readline(100).startswith(b"HTTP/1.1 403 ")
    if role == "web":
        return Path("/gate/approve.sock").is_socket() and web(
            8768, "SOVA_WEB_PORT", "/"
        )
    if role == "reader":
        with socket.socket(socket.AF_UNIX) as link:
            link.settimeout(3)
            link.connect("/owner/owner.sock")
            link.sendall(b"status\n")
            return bool(link.recv(256))
    if role == "writer":
        return Path("/socket/writer/study.sock").is_socket() and recent(
            "/meter/writer.live", 45, target
        )
    if role == "jobs":
        return all(
            recent("/db/" + name + ".live", 45, target)
            for name in ("review", "scheduler")
        )
    # Connectivity to Telegram is separately visible in application state.
    return role == "bot"


if __name__ == "__main__":
    try:
        ok = healthy(sys.argv[1])
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        ok = False
    raise SystemExit(0 if ok else 1)
