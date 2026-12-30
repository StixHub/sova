"""Short-lived, networkless maintenance for the Docker-volume installation."""

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import maintenance, recovery
from .local_settings import ROOT


def restore(database, settings, inputs):
    # The input directory is a private, read-only host staging area. NTFS
    # permissions need not look like POSIX permissions inside Docker Desktop.
    if (settings / "public" / "settings.json").exists() or database.exists():
        raise FileExistsError
    archive = inputs / "archive.age"
    key = inputs / "key"
    if key.is_symlink() or not key.is_file() or key.stat().st_size > 1024:
        raise recovery.Invalid()
    with tempfile.TemporaryDirectory() as work:
        local = Path(work) / "owner.agekey"
        with local.open("xb") as target:
            local.chmod(0o600)
            target.write(key.read_bytes())
        recovery.restore(archive, local, database)


def run(action):
    if action in ("doctor", "check"):
        maintenance.run(action)
    elif action in ("backup", "before-update"):
        if not maintenance.preflight():
            if action == "before-update":
                print("empty")
                return
            raise SystemExit("Finish Telegram setup before creating a backup.")
        archive = recovery.backup(
            maintenance.DB,
            Path("/copies"),
            Path("/recovery/owner.agekey"),
            staging=Path("/scratch"),
        )
        print(archive.name)
    elif action == "restore":
        restore(maintenance.DB, ROOT, Path("/input"))
    else:
        raise SystemExit("Use check, doctor, backup, before-update or restore.")


def main():
    os.umask(0o077)
    try:
        run(sys.argv[1] if len(sys.argv) == 2 else "")
    except FileExistsError:
        raise SystemExit(
            "Restore requires a new installation with an empty archive."
        ) from None
    except recovery.NotEnoughSpace:
        raise SystemExit("Free more disk space before continuing.") from None
    except (OSError, ValueError, sqlite3.Error, recovery.Invalid, PermissionError):
        raise SystemExit("Check storage, archive format and recovery key.") from None


if __name__ == "__main__":
    main()
