"""Optional Telegram Mini App. Trusted HTTPS termination over a private Unix socket.

Only the opt-in Compose profile receives the bot credential for signed launches.
The local setup site, account session and browser approval socket are not mounted.
"""

import asyncio
import os
import re
import socket
from contextlib import contextmanager, suppress
from pathlib import Path

from .config import Config
from .local_settings import ROOT

SOCKET = Path("/site/miniapp.sock")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN = re.compile(rf"(?:{LABEL}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]")


def binding(options, address):
    host = address.removesuffix("/").removeprefix("https://")
    if (
        not options.ready
        or not options.bot
        or not address.startswith("https://")
        or len(host) > 253
        or not DOMAIN.fullmatch(host)
    ):
        raise ValueError
    return f"{options.bot.id} https://{host}"


def origin(options):
    raw = os.getenv("SOVA_MINIAPP", "")
    if options and raw:
        address = raw.partition(" ")[2]
        with suppress(ValueError):
            if raw == binding(options, address):
                return address
    return ""


def configuration(path, owner, options, token):
    url = origin(options)
    if not url or not token.startswith(str(options.bot.id) + ":"):
        raise ValueError
    return Config(
        path,
        False,
        owner_id=str(owner),
        bot_token=token,
        webapp_url=url,
        installation=options,
        study_proxy=options.model.url if options.model else "",
    )


@contextmanager
def listen(path=SOCKET):
    directory = path.parent.stat()
    if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise PermissionError
    if path.is_symlink() or (path.exists() and not path.is_socket()):
        raise FileExistsError
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as sock:
        # At startup before accepting requests. Bind private from the first
        # instant, including on Docker Desktop mounts without chmod for sockets.
        mask = os.umask(0o177)
        try:
            sock.bind(str(path))
        finally:
            os.umask(mask)
        created = path.lstat()
        inode = created.st_ino
        try:
            if created.st_mode & 0o777 != 0o600 or created.st_uid != os.getuid():
                raise PermissionError
            sock.listen()
            yield sock
        finally:
            if path.is_socket() and path.lstat().st_ino == inode:
                path.unlink()


def serve(options, owner):
    import uvicorn

    from .api import create_app
    from .standalone import DB

    token = (ROOT / "bot" / options.bot.secret).read_text()
    cfg = configuration(DB, owner, options, token)
    app = create_app(cfg)
    # The only transport is the UID-restricted Unix socket below. The proxy
    # supplies the original HTTPS scheme. FastAPI also checks Host and Origin.
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            proxy_headers=True,
            forwarded_allow_ips="*",
            access_log=False,
            server_header=False,
            log_level="critical",
            ws="none",
        )
    )
    with listen() as sock:
        asyncio.run(server.serve(sockets=[sock]))
