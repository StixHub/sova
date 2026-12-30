"""Check the public documentation, Docker clients and source tree."""

import hashlib
import json
import re
import subprocess
import tomllib
from pathlib import Path

from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]


def test_documentation_links_and_images_are_shipped():
    files = [
        *ROOT.glob("*.md"),
        *(ROOT / "docs").glob("*.md"),
        ROOT / "web/e2e/README.md",
    ]
    for doc in files:
        text = doc.read_text()
        links = re.findall(r"\]\(([^ )]+)", text)
        links.extend(re.findall(r'(?:src|href)="([^"]+)"', text))
        for url in links:
            local = url.partition("#")[0]
            if local and not local.startswith(("https://", "http://")):
                target = (doc.parent / local).resolve()
                assert target.is_relative_to(ROOT) and target.is_file(), (doc, url)


def test_license_is_available_before_installation_and_versions_agree(tmp_path):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    license_text = (ROOT / "LICENSE").read_text()
    assert "Version 3, 19 November 2007" in license_text
    assert "13. Remote Network Interaction" in license_text
    # Verbatim https://www.gnu.org/licenses/agpl-3.0.txt
    assert hashlib.sha256(license_text.encode()).hexdigest() == (
        "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
    )
    assert project["license"] == "AGPL-3.0-only"
    for doc in ("README.md", "README.ru.md", "CONTRIBUTING.md"):
        assert project["license"] in (ROOT / doc).read_text()
    for dockerfile in ("Dockerfile", "ops/Demo.Dockerfile"):
        assert (
            f'org.opencontainers.image.licenses="{project["license"]}"'
            in (ROOT / dockerfile).read_text()
        )
    for folder in ("web", "connector/ui"):
        lock = json.loads((ROOT / folder / "package-lock.json").read_text())
        assert lock["packages"][""]["license"] == project["license"]
        assert (
            json.loads((ROOT / folder / "package.json").read_text())["license"]
            == project["license"]
        )
    assert (
        subprocess.check_output([ROOT / "sova", "license"], cwd=tmp_path, text=True)
        == license_text
    )
    version = subprocess.check_output(
        [ROOT / "sova", "version"], cwd=tmp_path, text=True
    ).strip()
    assert Version(version) == Version(project["version"])
    assert version in (ROOT / "docs/verification.md").read_text()
    for path in (
        "LICENSE",
        "THIRD_PARTY_NOTICES.txt",
        "docs/self-hosted.en.md",
        "install.sh",
        "install.ps1",
        "README.ru.md",
        "compose.yaml",
    ):
        assert (ROOT / path).is_file()
    assert not list(tmp_path.iterdir())
    for name in (
        "README.md",
        "README.ru.md",
        "docs/self-hosted.md",
        "docs/self-hosted.en.md",
    ):
        contents = (ROOT / name).read_text()
        assert "compose.demo.yaml" in contents or "Docker Compose" in contents
        assert "releases/download/" not in contents and ".tar.gz" not in contents
