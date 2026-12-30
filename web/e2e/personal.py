"""Isolated personal-mode smoke test. Pass --study for synthetic archive flows."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path


def fixture():
    # Executed only by the temporary Uvicorn process.
    from assistant.api import create_app
    from assistant.config import Config
    from assistant.store import Store

    cfg = Config(
        db_path="personal.sqlite3",
        demo=False,
        owner_id="42",
        bot_token="fixture-only",
        webapp_url=os.environ["TEST_ORIGIN"],
    )
    if os.environ.get("TEST_STREAM") == "1":
        from stream_fixture import stream_app

        return stream_app(cfg)
    store = Store(cfg.db_path)
    if os.environ.get("TEST_STUDY") == "1":
        from datetime import UTC, datetime, timedelta

        from legacy_archive import Policy, refresh
        from study_fixture import create_snapshot, example_facts

        from assistant.account_catalog import Catalog
        from assistant.settings import SettingsRepo

        app = create_app(cfg)
        repo = SettingsRepo(store, cfg)
        path = Path("monitor.db")
        now = datetime.now(UTC)
        create_snapshot(path, now)
        policy = {
            "owner": "42",
            "since": (now.date() - timedelta(days=30)).isoformat(),
            "until": (now + timedelta(days=30)).isoformat(),
            "chats": {
                "news": {"peer": -1000000000123, "role": "official"},
                "team": {"peer": -456, "role": "group"},
            },
            "folder": "ВШЭ",
            "briefings": True,
        }
        refresh(
            repo,
            path,
            policy,
            enroll=True,
            **example_facts(path),
        )
        # The Mac journey also tests the upgrade from an archive-only instance.
        if os.environ.get("TEST_ACCOUNT") == "1":
            Catalog(store, Policy.model_validate(policy), 42).attach()
        return app
    store.set_connected(True)
    store.register(
        {
            "id": "club",
            "title": "Учебный кружок",
            "kind": "group",
            "topics": [],
            "allowed": True,
            "reason": None,
        },
        rights={
            "collect": True,
            "index": True,
            "model": False,
            "mcp": False,
            "deliver": False,
            "authors": ["u"],
            "basis": "fixture",
            "expires_at": "2099-01-01T00:00:00Z",
        },
    )
    app = create_app(cfg)

    # Stand in for a collector only after the user has selected this chat.
    @app.middleware("http")
    async def collect(request, call_next):
        from datetime import UTC, datetime

        response = await call_next(request)
        if request.url.path == "/api/sources/batch" and response.status_code == 200:
            store.ingest(
                "club",
                [
                    {
                        "id": "92",
                        "topic_id": None,
                        "author": "Анна",
                        "author_id": "u",
                        "sent_at": datetime.now(UTC).isoformat(),
                        "text": "Занятие в четверг",
                        "link": "https://t.me/c/123/92",
                    }
                ],
            )
        return response

    return app


def main():
    from run import WEB, build

    with (
        tempfile.TemporaryDirectory(prefix="nit-tls-") as work,
        socket.socket() as sock,
    ):
        root = Path(work)
        env = {"PATH": os.environ["PATH"], "HOME": work}
        if sys.argv[1:] == ["--study"]:
            env["TEST_STUDY"] = "1"
            shutil.copyfile(
                WEB.parent / "tests/legacy_archive.py", root / "legacy_archive.py"
            )
            env["TEST_ACCOUNT"] = "1"
            shutil.copyfile(
                WEB.parent / "tests/test_study_sync.py", root / "study_fixture.py"
            )
        elif sys.argv[1:] in (["--stream"], ["--site"]):
            env["TEST_STREAM"] = "1"
            if sys.argv[1:] == ["--site"]:
                env["TEST_SITE"] = "1"
            shutil.copyfile(WEB / "e2e/stream_fixture.py", root / "stream_fixture.py")
            if os.environ.get("NIT_E2E_BROWSER") == "webkit":
                env["NIT_E2E_BROWSER"] = "webkit"
                cache = "Library/Caches" if sys.platform == "darwin" else ".cache"
                env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ.get(
                    "PLAYWRIGHT_BROWSERS_PATH",
                    str(Path.home() / cache / "ms-playwright"),
                )
        elif sys.argv[1:]:
            raise SystemExit("Use personal.py [--study|--stream|--site]")
        build(root, env, standalone=env.get("TEST_SITE") == "1")
        shutil.copytree(
            WEB.parent / "assistant/collector",
            root / "assistant/collector",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copyfile(__file__, root / "fixture_app.py")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-keyout",
                "key.pem",
                "-out",
                "cert.pem",
            ],
            cwd=root,
            env=env,
            check=True,
            stderr=subprocess.PIPE,
        )
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "fixture_app:fixture",
                "--factory",
                "--fd",
                str(sock.fileno()),
                "--ssl-keyfile",
                "key.pem",
                "--ssl-certfile",
                "cert.pem",
                "--no-access-log",
            ],
            pass_fds=(sock.fileno(),),
            cwd=root,
            env=dict(env, TEST_ORIGIN=origin),
        )
        sock.close()
        try:
            result = subprocess.run(
                ["node", WEB / "e2e/personal.mjs", origin],
                cwd=root,
                env=env,
                timeout=90,
                check=False,
            )
            sys.exit(result.returncode)
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
