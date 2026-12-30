"""Entrypoint for Sova's single-owner Docker services.

Each container supervises just its own role. No Docker socket, shell commands
from the browser, inherited provider key, or external coordinator is required.
"""

import asyncio
import os
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import httpx

from . import browser_login
from .auth import Sessions
from .config import Config
from .local_settings import ROOT, read_options

DB = Path("/db/assistant.sqlite3")
GATE = Path("/gate/approve.sock")
PAIR = Path("/owner/owner.sock")
ROLES = ("reader", "web", "writer", "bot", "jobs", "miniapp")


def configuration(path, owner, options):
    return Config(
        path,
        False,
        owner_id=str(owner),
        home_key=secrets.token_hex(32),
        study_proxy=options.model.url if options.model else "",
        home_port=int(os.environ.get("SOVA_WEB_PORT", "8778")),
        setup_port=int(os.environ.get("SOVA_SETUP_PORT", "8777")),
        installation=options,
    )


def grant(challenge, options, path=GATE):
    try:
        with socket.socket(socket.AF_UNIX) as link:
            link.settimeout(4)
            link.connect(str(path))
            link.sendall((options.revision + challenge + "\n").encode())
            return link.recv(2) == b"ok"
    except OSError:
        return False


@contextmanager
def serve_gate(sessions, options, path=GATE):
    class Approve(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(3)
            with suppress(ValueError, PermissionError, OSError):
                line = self.rfile.readline(98).decode("ascii")
                if (
                    len(line) == 97
                    and line.endswith("\n")
                    and line[:32] == options.revision
                ):
                    browser_login.approve(sessions, line[32:-1])
                    self.wfile.write(b"ok")

    if path.is_socket():
        path.unlink()
    with socketserver.UnixStreamServer(str(path), Approve) as gate:
        path.chmod(0o600)
        t = threading.Thread(target=gate.serve_forever, args=(0.1,), daemon=True)
        t.start()
        try:
            yield
        finally:
            gate.shutdown()
            t.join()
            path.unlink(missing_ok=True)


def setup():
    from connector.home import HomePipe
    from connector.server import ROOT as APP
    from connector.server import Bookmark, server
    from connector.setup import SetupSite

    from .local_settings import Installation
    from .standalone_health import launch_file

    install = Installation()
    launch = launch_file()
    if (
        launch.parent.stat().st_uid != os.getuid()
        or launch.parent.stat().st_mode & 0o077
    ):
        raise PermissionError
    if (
        launch.is_file()
        and not launch.is_symlink()
        and launch.stat().st_uid == os.getuid()
    ):
        launch.unlink()
    # Do not let a stale worker approve a new browser session during reconfiguration.
    with httpx.Client(trust_env=False, timeout=httpx.Timeout(10, connect=4)) as client:
        site = SetupSite(
            install,
            client,
            channel=lambda start: HomePipe(start, PAIR),
            authorize=lambda c: grant(c, install.current),
        )
        with (
            server(
                APP / "connector/ui/dist",
                8767,
                site,
                home=True,
                docker=True,
                portal=int(os.environ["SOVA_WEB_PORT"]),
                published=int(os.environ["SOVA_SETUP_PORT"]),
            ) as http,
            Bookmark(site, http.origin, launch) as link,
        ):
            http.bookmark = link
            http.serve_forever(0.3)


async def reader(path, options):
    from .account_sync import Reader
    from .enrollment import FirstOwner, owner_id
    from .home_reader import home_catalog, require_reauthentication
    from .store import Store

    store = Store(DB)
    owner = owner_id(DB)
    if owner is None:
        first = FirstOwner(store, path)
        async with await first.serve(PAIR):
            await first.complete.wait()
        owner = owner_id(DB)
    catalog = home_catalog(store, owner)
    require_reauthentication(catalog, path)
    await Reader(catalog, path).serve(
        Path("/link/reader.sock"), private_desktop=True, desktop_socket=PAIR
    )


def web(options, owner):
    import uvicorn

    from .api import create_app

    cfg = configuration(DB, owner, options)
    app = create_app(cfg)
    with serve_gate(Sessions(cfg), options):
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=8768,
            proxy_headers=False,
            access_log=False,
            log_level="critical",
            server_header=False,
        )


def jobs(options, owner):
    from concurrent.futures import ThreadPoolExecutor

    from . import archive_review, home_schedule, home_usage
    from .settings import SettingsRepo
    from .store import Store

    repo = SettingsRepo(Store(DB), configuration(DB, owner, options))
    # A slow provider request for an older chat must not suspend scheduled work.
    with ThreadPoolExecutor(max_workers=2) as pool:
        review_task = scheduler = None
        prune_after = 0
        while True:
            if time.monotonic() >= prune_after:
                repo.prune()
                prune_after = time.monotonic() + 300
            for active in (review_task, scheduler):
                if active and active.done():
                    active.result()
            if not review_task or review_task.done():
                home_usage.pulse(DB.with_name("review.live"), options.revision)
                if (
                    home_usage.allows(options.model, "review")
                    and home_usage.status(options)["review_status"] == "ready"
                ):
                    review_task = pool.submit(archive_review.tick, repo)
            if not scheduler or scheduler.done():
                scheduler = pool.submit(home_schedule.tick, repo)
            home_usage.pulse(DB.with_name("scheduler.live"), options.revision)
            time.sleep(3)


def notifications(options, owner):
    from . import bot, home_bot

    token = (ROOT / "bot" / options.bot.secret).read_text()
    repo = home_bot.repository(
        DB,
        owner,
        token,
        writer_url=options.model.url if options.model else "",
        installation=options,
    )
    with httpx.Client(trust_env=False) as client:
        bot.serve(repo, home_bot.connect(repo, client))


def enabled(role, options):
    if role == "reader":
        return bool(options.app)
    if role == "miniapp":
        from .home_site import origin

        return bool(origin(options))
    return bool(
        options.ready
        and (
            role in ("web", "jobs")
            or (role == "writer" and options.model)
            or (role == "bot" and options.bot)
        )
    )


def run(role, options):
    if role == "reader":
        from .account_login import locked_session

        os.environ["SOVA_APP_FILE"] = str(ROOT / "telegram" / options.app)
        os.environ["SOVA_HOME_READER"] = "1"
        with locked_session() as path:
            asyncio.run(reader(path, options))
        return
    if role == "writer":
        from .study_writer import serve

        key = (ROOT / "writer" / options.model.secret).read_text()
        asyncio.run(serve(key=key, options=options))
        return
    from .enrollment import owner_id
    from .home_reader import check_installation
    from .store import Store

    owner = owner_id(DB)
    if not owner:
        raise PermissionError
    check_installation(Store(DB), owner)
    from . import home_site

    {"web": web, "jobs": jobs, "bot": notifications, "miniapp": home_site.serve}[role](
        options, owner
    )


def supervise(role):
    # Reconfigure without giving any process control over other containers.
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    child = None
    current = None
    last_status = None
    try:
        while not stop.is_set():
            options = read_options()
            target = None
            if enabled(role, options):
                target = options.app if role == "reader" else options.revision
            if child and (target != current or child.poll() is not None):
                halt(child)
                child = None
                if current == target and stop.wait(5):
                    break
            if target and child is None:
                env = os.environ.copy()
                env.update(
                    SOVA_TIMEZONE=options.timezone,
                    SOVA_CONFIG_REVISION=options.revision,
                )
                if options.model and role != "reader":
                    env.update(
                        ASSISTANT_STUDY_PROXY=options.model.url,
                        ASSISTANT_STUDY_MODEL=options.model.name,
                        ASSISTANT_STUDY_EFFORT=options.model.effort,
                    )
                current = target
                child = subprocess.Popen(
                    [sys.executable, "-m", "assistant.standalone", role, current],
                    env=env,
                )
            status = f"{current} {child.pid}" if child else "waiting"
            pulse = Path("/tmp/active")
            if status != last_status:
                fresh = pulse.with_suffix(".new")
                fresh.write_text(status)
                os.replace(fresh, pulse)
                last_status = status
            elif time.time() - pulse.stat().st_mtime > 8:
                pulse.touch()
            stop.wait(0.7)
    finally:
        if child:
            halt(child)


def halt(child):
    child.terminate()
    try:
        child.wait(timeout=4)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def main():
    os.umask(0o077)
    if len(sys.argv) == 1 or sys.argv[1] in ("help", "--help", "-h"):
        print("Sova uses Docker Compose to separate the archive and Telegram session.")
        print(
            "Quick start and platform guides: https://github.com/StixHub/sova#quick-start"
        )
        print("Use the compose command to print the bundled Compose file.")
        return
    if sys.argv[1:] == ["compose"]:
        sys.stdout.write(Path("/opt/sova/compose.yaml").read_text())
        return
    role, *args = sys.argv[1:]
    if role == "setup":
        setup()
    elif role not in ROLES:
        raise ValueError
    elif args:
        options = read_options()
        if enabled(role, options) and args == [
            options.app if role == "reader" else options.revision
        ]:
            run(role, options)
    else:
        supervise(role)


if __name__ == "__main__":
    main()
