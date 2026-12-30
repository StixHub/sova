"""Standalone web client for the owner. Never install on a public HTTP listener."""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import webbrowser
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
from pathlib import Path

from desktop.client import APPROVAL, SSH

from .control import Site

ROOT = Path(__file__).resolve().parents[1]
CSP = (
    "default-src 'none'; script-src 'self'; worker-src 'self'; "
    "connect-src 'self'; img-src 'self'; style-src 'self'; "
    "frame-ancestors 'none'; object-src 'none'; form-action 'none'; base-uri 'none'"
)
TYPES = {
    "html": "text/html; charset=utf-8",
    "css": "text/css",
    "js": "text/javascript",
    "wasm": "application/wasm",
    "jpg": "image/jpeg",
}


def authorize(challenge):
    """Fixed command and target. Only a public browser challenge crosses this pipe."""
    if not SSH or not APPROVAL:
        return False
    try:
        proc = subprocess.run(
            [*SSH[:-1], APPROVAL],
            input=challenge.encode("ascii"),
            capture_output=True,
            timeout=12,
            check=True,
        )
        return proc.stdout == b"ok\n"
    except (OSError, subprocess.SubprocessError):
        return False


def _unique(items):
    if len(dict(items)) != len(items):
        raise ValueError
    return dict(items)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, status, reply=None, mime="application/json", worker=False):
        if not isinstance(reply, bytes):
            reply = json.dumps(reply or {"status": "denied"}, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            (
                "default-src 'none'; connect-src 'self'; script-src 'self' 'wasm-unsafe-eval'"
                if worker
                else CSP
            ),
        )
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def serve(self):
        h = self.headers
        addr = self.server.origin
        peer = ip_address(self.client_address[0])
        if (
            h.get_all("Host") != [addr[7:]]
            or h.get_all("Origin", []) not in ([], [addr])
            or "Transfer-Encoding" in h
            or any(k.lower().startswith(("forwarded", "x-forwarded-")) for k in h)
            or not (
                peer.is_loopback
                or (
                    self.server.docker
                    and any(
                        peer in ip_network(net)
                        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
                    )
                )
            )
        ):
            return self._reply(403)
        if self.command == "GET":
            if self.path in {"/", "/connect"}:
                path = self.server.dist / "index.html"
            elif self.path == "/sova.jpg":
                path = ROOT / "web/public/sova.jpg"
                if self.server.home:
                    path = ROOT / "web/dist/sova.jpg"
            elif re.fullmatch(r"/assets/[\w.-]+\.(?:js|css|wasm)", self.path, re.ASCII):
                path = (self.server.dist / self.path[1:]).resolve()
                if not path.is_relative_to(self.server.dist / "assets"):
                    return self._reply(404)
            else:
                return self._reply(404)
            if not path.is_file():
                return self._reply(404)
            content = path.read_bytes()
            if self.server.home and path.name == "index.html":
                marker = b'<html lang="ru" data-home="true"'
                if self.server.portal:
                    marker += f' data-portal="{self.server.portal}"'.encode()
                content = content.replace(b'<html lang="ru">', marker + b">")
            return self._reply(
                200,
                content,
                TYPES[path.suffix[1:]],
                path.name.startswith("proof.worker-"),
            )
        if not re.fullmatch(
            r"/private/(?:claim|check|status|begin|poll|confirm|cancel|logout|authorize)",
            self.path,
        ) and not (
            self.server.portal
            and self.path.startswith("/private/")
            and self.path[9:] in self.server.site.actions
        ):
            return self._reply(404)
        key = h.get("X-Sova-Tab", "")
        if (
            h.get_all("Origin") != [addr]
            or h.get_all("X-Sova-Tab") != [key]
            or not re.fullmatch("[a-f0-9]{64}", key)
            or h.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"])
        ):
            return self._reply(403)
        if h.get_all("Content-Type") != ["application/json"]:
            return self._reply(415)
        sizes = h.get_all("Content-Length", [])
        if (
            len(sizes) != 1
            or not re.fullmatch("[0-9]{1,4}", sizes[0])
            or int(sizes[0]) > 2048
        ):
            return self._reply(413)
        try:
            body = json.loads(
                self.rfile.read(int(sizes[0])).decode(), object_pairs_hook=_unique
            )
        except (ValueError, RecursionError):
            return self._reply(400)
        return self._reply(*self.server.site.call(key, self.path[9:], body))

    do_GET = serve
    do_POST = serve


class PrivateServer(ThreadingHTTPServer):
    bookmark = None

    def get_request(self):
        request, addr = super().get_request()
        request.settimeout(8)
        return request, addr

    def handle_error(self, *_):
        # No request data, session identifiers or remote exceptions in logs.
        pass

    def service_actions(self):
        self.site.sweep()
        if self.bookmark:
            self.bookmark.refresh()


def server(root, port, site, *, home=False, docker=False, portal=0, published=0):
    if (portal or published) and (
        not home
        or not 1024 <= portal <= 65535
        or (published and (not 1024 <= published <= 65535 or portal == published))
    ):
        raise ValueError
    if docker and (not home or port != 8767):
        raise ValueError
    http = PrivateServer(("0.0.0.0" if docker else "127.0.0.1", port), Handler)
    http.home = home
    http.docker = docker
    http.portal = portal
    http.origin = "http://127.0.0.1:" + str(published or http.server_port)
    http.dist = root.resolve()
    http.site = site
    return http


class Bookmark:
    """Local operator launch. Never put the grant on stdout or in argv."""

    def __init__(self, site, origin, path):
        self.site = site
        self.origin = origin
        self.path = path
        self.inode = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.parent.is_symlink() or self.path.parent.stat().st_mode & 0o077:
            raise PermissionError
        self.refresh()
        return self

    def refresh(self):
        if (
            self.inode
            and self.site.ticket
            and self.site.ticket_end - self.site.clock() > 30
        ):
            return
        if self.inode:
            if not self.path.exists() or self.path.lstat().st_ino != self.inode:
                return
        elif self.path.exists() or self.path.is_symlink():
            raise FileExistsError
        ticket = self.site.new_launch()
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.path.parent, delete=False
        ) as out:
            out.write(
                '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
                '<title>Вход в Сову</title><script>location.replace("'
                + self.origin
                + "/connect#"
                + ticket
                + '")</script>'
            )
        os.replace(out.name, self.path)
        self.inode = self.path.lstat().st_ino

    def __exit__(self, *_):
        self.site.close()
        with suppress(FileNotFoundError):
            if self.path.lstat().st_ino == self.inode:
                self.path.unlink()


def shortcut(target: Path, folder: Path) -> Path:
    """Keep only a link to the current private invitation, never a saved copy."""
    for path in (target.parent, target):
        info = path.lstat()
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError
    if not target.is_file() or not target.parent.name.startswith("sova-client-"):
        raise PermissionError
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError
    alias = folder / target.name
    if alias.is_symlink():
        old = alias.readlink()
        if old == target:
            return alias
        if (
            old.name != target.name
            or old.parent.parent != target.parent.parent
            or not old.parent.name.startswith("sova-client-")
            or old.exists()
        ):
            raise FileExistsError
        alias.unlink()
    alias.symlink_to(target)
    return alias


def open_page(path):
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(path)], check=True)
    elif not webbrowser.open(path.as_uri()):
        raise RuntimeError


def main():
    os.umask(0o077)
    root = ROOT / "connector/ui/dist"
    if not (root / "index.html").is_file():
        raise SystemExit("Сначала соберите веб-клиент.")
    site = Site(authorize=authorize)
    try:
        with (
            server(root, 8767, site) as http,
            tempfile.TemporaryDirectory(prefix="sova-client-") as work,
            Bookmark(site, http.origin, Path(work) / "Вход в Сову.html") as link,
        ):
            http.bookmark = link
            # The original private invitation still works on filesystems
            # without symlinks, or if the owner already uses that name.
            with suppress(OSError):
                shortcut(link.path, Path.home() / "Сова")
            loop = threading.Thread(target=http.serve_forever, daemon=True)
            loop.start()
            try:
                open_page(link.path)
                loop.join()
            finally:
                http.shutdown()
    except KeyboardInterrupt:
        pass
    finally:
        site.close()


if __name__ == "__main__":
    main()
