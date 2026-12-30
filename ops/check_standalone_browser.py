"""Run the shipped containers with disposable, process-local Telegram/HTTP doubles."""

import argparse
import os
import shutil
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from check_standalone import ROOT, image_fixture, install, run


def exercise(tmp, kit, mode, *, local_model=None, port=None):
    with install(tmp, kit) as source:
        source.cli("start")
        # No integration credentials exist yet. Use a throwaway overlay only
        # on this unique installation and never edit a published configuration.
        fixtures = tmp / "fixtures"
        fixtures.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "ops/offline_services.py", fixtures / "sitecustomize.py")
        overlay = tmp / "overlay.yaml"
        # An explicit local smoke test keeps the Telegram client isolated,
        # but uses the shipped setup probe and writer without HTTP doubles.
        doubles = (
            ""
            if local_model
            else """
  setup: *test
  writer:
    <<: *test
    network_mode: none
"""
        )
        overlay.write_text(f"""
x-test: &test
  volumes:
    - "{fixtures}:/sandbox:ro"
  environment:
    PYTHONPATH: /sandbox
    SOVA_SYNTHETIC: "1"
services:{doubles}
  reader:
    <<: *test
    network_mode: none
  bot:
    <<: *test
    network_mode: none
""")
        command = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            source.project,
            "-f",
            kit / "ops/standalone.yaml",
            "-f",
            overlay,
        ]
        compose_env = source.env | {
            "SOVA_UID": str(os.getuid()),
            "SOVA_GID": str(os.getgid()),
            "SOVA_IMAGE": (source.state / "active").read_text().strip(),
        }
        run(
            [
                *command,
                "up",
                "--no-build",
                "--pull",
                "never",
                "-d",
                "--wait",
                "--wait-timeout",
                "40",
            ],
            env=compose_env,
        )
        signal = tmp / "edition"
        env = {
            "HOME": str(tmp),
            "PATH": os.environ["PATH"],
            "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
                "PLAYWRIGHT_BROWSERS_PATH",
                str(Path.home() / "Library/Caches/ms-playwright"),
            ),
            "NIT_E2E_BROWSER": os.getenv("NIT_E2E_BROWSER", "chrome"),
            "SOVA_INSTALL_TEST": "1",
            "SOVA_TEST_BUNDLED_CHROMIUM": os.getenv("SOVA_TEST_BUNDLED_CHROMIUM", "0"),
            "SOVA_TEST_SIGNAL": str(signal),
        }
        if local_model:
            env.update(SOVA_TEST_MODEL=local_model, SOVA_TEST_PORT=str(port))
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                run,
                [
                    "node",
                    ROOT / "web/e2e/setup.mjs",
                    mode,
                    "http://127.0.0.1:" + source.setup,
                    "http://127.0.0.1:" + source.web,
                ],
                data=source.page.as_uri(),
                env=env,
            )
            if mode == "model":
                while not result.done() and not signal.with_suffix(".closed").exists():
                    time.sleep(0.1)
                if not result.done():
                    # Inspect the live SQLite WAL inside Docker, where all
                    # database users share a filesystem and locking protocol.
                    run(
                        [*command, "exec", "-T", "jobs", "python", "-"],
                        env=compose_env,
                        data="""
import sqlite3, time
with sqlite3.connect("file:/db/assistant.sqlite3?mode=ro", uri=True) as db:
    for _ in range(180):
        rows = db.execute("SELECT status FROM digest_release").fetchall()
        if rows:
            break
        time.sleep(0.25)
    assert rows == [('local',)], rows
    assert not db.execute("SELECT 1 FROM home_outbox").fetchone()
""",
                    )
                    signal.with_suffix(".ready").touch()
            print(result.result(), end="", flush=True)
        report = source.cli("doctor")
        assert "Целостность архива проверена" in report
        assert "сообщений на диске 0" in report
        assert all(
            v not in report
            for v in (
                "demo-model",
                "provider.invalid",
                "ExampleBot",
                "Алексей",
                "fake-model-key",
            )
        )
        source.cli("stop")
        if mode in ("enable", "model"):
            with closing(sqlite3.connect(source.state / "meter/usage.sqlite3")) as db:
                rows = db.execute("SELECT task,success FROM calls").fetchall()
                assert {r[0] for r in rows} >= {"review", "answer"}
                assert all(r[1] for r in rows), rows
                if mode == "model":
                    assert sum(row[0] == "digest" for row in rows) == 1
        else:
            assert not (source.state / "meter/usage.sqlite3").exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    modes = ("enable", "skip", "model", "bot")
    parser.add_argument("--mode", choices=(*modes, "both", "all"), default="all")
    parser.add_argument(
        "--local-model",
        help="Opt in to synthetic prompts on the named keyless local model. Requires --mode model and --port.",
    )
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.local_model is not None or args.port is not None:
        if not (
            args.mode == "model"
            and args.local_model
            and args.port
            and 1024 <= args.port <= 65535
        ):
            parser.error(
                "Use --mode model --local-model NAME --port PORT for an explicit local model test"
            )
        from assistant.study_writer import model_options

        model_options({"ASSISTANT_STUDY_MODEL": args.local_model})
    with tempfile.TemporaryDirectory(prefix="sova-journey-") as work:
        root = Path(work).resolve()
        kit = image_fixture(args.image, root / "fixture")
        cases = {"both": modes[:2], "all": modes}.get(args.mode, (args.mode,))
        for mode in cases:
            exercise(root, kit, mode, local_model=args.local_model, port=args.port)
    print(
        "Container wizard passed with the local model and synthetic Telegram."
        if args.local_model
        else "Container wizard passed with isolated providers."
    )


if __name__ == "__main__":
    main()
