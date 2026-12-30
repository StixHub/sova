"""Release source checks. The container gate verifies the assembled program."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_docker_first_readme_and_file_backed_migration_are_documented():
    readme = (ROOT / "README.md").read_text()
    guide = (ROOT / "docs/self-hosted.md").read_text()
    assert "https://sova.am/install" in readme[:1500]
    assert "Windows" in readme[:1500]
    for command in (
        "doctor",
        "backup",
        "migrate",
        "restore",
        "update",
        "rollback",
        "uninstall",
    ):
        assert f"./sova {command}" in guide
    for word in (
        "8777",
        "8778",
        "owner.agekey",
        "SOVA_ROOT",
        "my.telegram.org",
        "Пропустить",
    ):
        assert word in guide
    for word in ("ops/home.sh", "ops/alpha.yaml", "app.sova.am", ".tar.gz"):
        assert word not in guide.lower()


def test_version_and_contribution_guidance():
    version = (ROOT / "ops/standalone.version").read_text().strip()
    assert version in (ROOT / "CHANGELOG.md").read_text()
    assert (ROOT / "SECURITY.md").is_file()
    assert (ROOT / "CONTRIBUTING.md").is_file()


def test_repeatable_checks_do_not_publish_anything():
    text = (ROOT / ".github/workflows/self-hosted.yml").read_text()
    for part in (
        "contents: read",
        "pytest",
        "npm test",
        "ruff check",
        "docker build",
        "ops/check_portable.py",
        "ops/check_standalone.py",
        "ops/check_standalone_browser.py",
        "NIT_E2E_BROWSER=webkit",
    ):
        assert part in text
    assert not any(
        word in text
        for word in (
            "docker push",
            "secrets.",
            "upload-artifact",
            "pull_request_target",
        )
    )
