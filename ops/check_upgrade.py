"""Offline upgrade gate for two trusted local Sova images."""

import argparse
import asyncio
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from check_standalone import image_fixture, install, legacy, run


def fixture(image, dest):
    kit = image_fixture(image, dest)
    return (
        kit,
        (kit / "ARCH").read_text().strip(),
        (kit / "ops/standalone.version").read_text().strip(),
    )


def message(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        (row,) = db.execute("SELECT sid, mid, body FROM data_message")
        return row


def verify(local, version, original):
    active = (local.state / "active").read_text().strip()
    image = "sha256:" + active.removeprefix("sova-local:")
    ids = run(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            "label=com.docker.compose.project=" + local.project,
        ]
    ).split()
    assert ids, "No running containers"
    details = run(
        [
            "docker",
            "container",
            "inspect",
            "--format",
            (
                '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}} '
                '{{index .Config.Labels "org.opencontainers.image.version"}}'
            ),
            *ids,
        ]
    )
    roles = set()
    for line in details.splitlines():
        role, actual, release = line.split()
        assert (actual, release) == (image, version), f"Unexpected image for {role}"
        roles.add(role)
    assert {"setup", "reader", "web", "jobs"} <= roles
    assert "Целостность архива проверена" in local.cli("doctor")
    local.verify_rows()
    assert message(local.db) == original, "Synthetic message changed"
    print(f"Verified {version} {image}, doctor and archive", flush=True)
    return active


def check(tmp, old, new, previous, current):
    legacy_root = tmp / "legacy"
    legacy_db = asyncio.run(legacy(legacy_root))
    original = message(legacy_db)
    with install(tmp, old) as source:
        source.cli("migrate", legacy_root)
        first = verify(source, previous, original)
        source.cli("stop")
        source.kit = new
        source.cli("update")
        second = verify(source, current, original)
        assert second != first
        assert (source.state / "previous").read_text().strip() == first
        source.cli("stop")
        source.cli("start")
        assert verify(source, current, original) == second

        copies = source.state / "copies"
        before = set(copies.glob("*.age"))
        assert len(before) == 1, "Missing pre-upgrade backup"
        source.cli("backup")
        (backup,) = set(copies.glob("*.age")) - before
        with backup.open("rb") as stream:
            assert stream.readline() == b"age-encryption.org/v1\n"
        key = source.keyroot / "sova" / source.project / "owner.agekey"
        assert key.is_file()
        with install(tmp / "restore", new) as target:
            target.cli("restore", backup, key)
            assert verify(target, current, original) == second
        print("Fresh restore passed", flush=True)

        source.cli("rollback")
        assert verify(source, previous, original) == first
        assert (source.state / "previous").read_text().strip() == second
        source.cli("update")
        assert verify(source, current, original) == second
        assert (source.state / "previous").read_text().strip() == first
        assert message(legacy_db) == original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous")
    parser.add_argument("current")
    args = parser.parse_args()
    if not __debug__:
        parser.error("This check requires Python assertions")
    with tempfile.TemporaryDirectory(prefix="sova-upgrade-") as directory:
        tmp = Path(directory).resolve()
        try:
            old, arch, previous = fixture(args.previous, tmp / "old")
            new, target, current = fixture(args.current, tmp / "new")
        except (OSError, ValueError) as error:
            parser.error(str(error))
        if arch != target:
            parser.error("Both images must use the same architecture")
        if previous == current:
            parser.error("Use two different versions")
        check(tmp, old, new, previous, current)
    print(f"Upgrade, rollback and re-upgrade passed on {arch}. Synthetic data only.")


if __name__ == "__main__":
    main()
