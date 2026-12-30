"""Entrypoint for the synthetic, single-machine Docker demo."""

import os
import sys


def main():
    if sys.argv[1:] != ["demo"] or os.environ.get("ASSISTANT_MODE") != "demo":
        sys.exit("This image runs the offline demo only.")
    os.umask(0o077)
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "assistant.api:create_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--no-proxy-headers",
            "--no-access-log",
            "--log-level",
            "critical",
        ],
    )


if __name__ == "__main__":
    main()
