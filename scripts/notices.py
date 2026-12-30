"""Generate offline attribution from the locked, installed production dependencies."""

import argparse
import json
import os
import subprocess
import tomllib
from collections import defaultdict
from importlib.metadata import distribution
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "THIRD_PARTY_NOTICES.txt"
HEADER = """Sova · Third-party software

This file lists dependencies of the browser and the Linux CPython runtime.
Some packages are types or optional code removed by the bundler. Each component
retains its own terms. Build tools and development dependencies are excluded.
The lockfiles identify the exact upstream downloads and their integrity values.

The Linux image also includes CPython and Debian packages. See their licenses
under /usr/local/lib/python*/LICENSE.txt, /usr/share/doc/*/copyright and
/usr/share/common-licenses/ in the image. Installed Python packages retain
their additional license files and upstream SBOMs in /app/.venv. The local OCI
inventory records the Debian source package names and versions. See
https://sources.debian.org/ and https://snapshot.debian.org/ for archives.
"""


def javascript():
    for part in ("web", "connector/ui"):
        root = ROOT / part
        lock = json.loads((root / "package-lock.json").read_text())
        for path, meta in sorted(lock["packages"].items()):
            if not path or meta.get("dev"):
                continue
            folder = root / path
            pkg = json.loads((folder / "package.json").read_text())
            if pkg["version"] != meta["version"]:
                raise ValueError(f"{path} differs from the lockfile")
            names = [
                p
                for p in sorted(folder.iterdir())
                if p.is_file()
                and p.name.lower().startswith(
                    ("license", "licence", "notice", "copying", "copyright")
                )
            ]
            if not names:
                raise ValueError(f"Missing attribution for {path}")
            yield f"{part} · {pkg['name']} {pkg['version']}", meta["resolved"], names


def python_packages():
    locked = tomllib.loads((ROOT / "uv.lock").read_text())
    sources = {
        (p["name"], p["version"]): p["sdist"]["url"]
        for p in locked["package"]
        if "sdist" in p
    }
    lines = subprocess.check_output(
        [
            os.getenv("UV", "uv"),
            "export",
            "--offline",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--no-annotate",
            "--no-header",
        ],
        cwd=ROOT,
        text=True,
    )
    for line in lines.splitlines():
        if not line.strip():
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate(
            {
                "sys_platform": "linux",
                "implementation_name": "cpython",
                "platform_python_implementation": "CPython",
                "python_version": "3.13",
                "python_full_version": "3.13.0",
            }
        ):
            continue
        pkg = distribution(req.name)
        if pkg.version not in req.specifier:
            raise ValueError(f"Wrong installed version for {req.name}")
        names = [
            p.locate()
            for p in sorted(pkg.files or [], key=str)
            if p.name.lower().startswith(
                ("license", "licence", "notice", "copying", "copyright")
            )
            and ".dist-info/" in str(p)
        ]
        if not names:
            raise ValueError(f"Missing attribution for {req.name}")
        yield (
            f"Python · {req.name} {pkg.version}",
            sources[req.name, pkg.version],
            names,
        )


def render():
    groups = defaultdict(list)
    for name, url, files in (*javascript(), *python_packages()):
        body = "\n\n".join(f.read_text(encoding="utf-8-sig").strip() for f in files)
        body = "\n".join(line.rstrip() for line in body.splitlines())
        groups[body].append(f"{name}\n  {url}")
    sections = [HEADER.rstrip()]
    for body, packages in groups.items():
        sections.append("\n".join(packages) + "\n\n" + body)
    return ("\n\n" + "=" * 76 + "\n\n").join(sections) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            raise SystemExit(
                "Run python scripts/notices.py after installing the locked dependencies."
            )
    else:
        OUT.write_text(text)
    print(f"{OUT.name} matches the installed lockfile versions.")
