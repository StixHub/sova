"""From the repository root, run .venv/bin/python web/e2e/run.py."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
ROOT = WEB.parent


def build(root, env, *, standalone=False):
    # Serve a private build through the actual API's relative web/dist mount.
    (root / "assistant").mkdir()
    for module in (ROOT / "assistant").glob("*.py"):
        shutil.copyfile(module, root / "assistant" / module.name)
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            (
                "import {build} from 'vite'; await build({mode:process.argv[2],configFile:false,envDir:false,"
                "build:{outDir:process.argv[1],emptyOutDir:false}})"
            ),
            root / "web/dist",
            "standalone" if standalone else "production",
        ],
        cwd=WEB,
        env=env,
        check=True,
    )


def main():
    browser = os.environ.get("NIT_E2E_BROWSER", "chrome")
    if browser not in {"chrome", "webkit"}:
        raise SystemExit("NIT_E2E_BROWSER must be chrome or webkit")
    with (
        tempfile.TemporaryDirectory(prefix="nit-demo-") as work,
        socket.socket() as sock,
    ):
        root = Path(work)
        env = {"PATH": os.environ["PATH"], "HOME": work}
        build(root, env)
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
        sock.listen()
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "assistant.api:create_app",
                "--factory",
                "--fd",
                str(sock.fileno()),
                "--no-access-log",
            ],
            pass_fds=(sock.fileno(),),
            cwd=root,
            env=dict(
                env,
                ASSISTANT_MODE="demo",
                ASSISTANT_DEMO_PORT=port,
                ASSISTANT_DB_PATH=str(root / "demo.sqlite3"),
            ),
        )
        sock.close()
        browser_env = dict(env, NIT_E2E_BROWSER=browser)
        if browser == "webkit":
            # Keep HOME disposable while locating the existing Playwright cache.
            cache = "Library/Caches" if sys.platform == "darwin" else ".cache"
            browser_env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ.get(
                "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / cache / "ms-playwright")
            )
        try:
            subprocess.run(
                ["node", WEB / "e2e/journey.mjs", "http://127.0.0.1:" + port],
                cwd=root,
                env=browser_env,
                check=True,
                timeout=150,
            )
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
