"""Build and validate a local multi-platform OCI layout. Never push to a registry."""

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
import tempfile
from email.parser import Parser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("linux/amd64", "linux/arm64")
REGISTRY = "ghcr.io/stixhub/sova"
SOURCE = "https://github.com/StixHub/sova"
LICENSE = "AGPL-3.0-only"


def source_url(revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("A full Git revision is required for the source link")
    return f"{SOURCE}/tree/{revision}"


def digest(file):
    with file.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def blob(layout, descriptor):
    expected = descriptor["digest"]
    if not re.fullmatch("sha256:[0-9a-f]{64}", expected):
        raise ValueError("Invalid OCI descriptor")
    file = layout / "blobs" / "sha256" / expected.split(":")[1]
    if file.stat().st_size != descriptor["size"] or digest(file) != expected:
        raise ValueError("OCI blob does not match its descriptor")
    return file


def verify_platform(layout, descriptor, tree, version, revision):
    platform = descriptor["platform"]
    name = f"{platform['os']}/{platform['architecture']}"
    manifest = json.loads(blob(layout, descriptor).read_bytes())
    config = json.loads(blob(layout, manifest["config"]).read_bytes())
    labels = config["config"]["Labels"]
    expected = {
        "org.opencontainers.image.revision": revision,
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.licenses": LICENSE,
        "org.opencontainers.image.source": SOURCE,
        "am.sova.storage": "1",
    }
    if (
        name not in PLATFORMS
        or f"{config['os']}/{config['architecture']}" != name
        or config["config"]["User"] != "10001:10001"
        or f"SOVA_SOURCE_URL={source_url(revision)}" not in config["config"]["Env"]
        or any(labels.get(k) != v for k, v in expected.items())
    ):
        raise ValueError(f"Image labels, user or architecture do not match {name}")
    files = {
        "app/LICENSE": "LICENSE",
        "app/THIRD_PARTY_NOTICES.txt": "THIRD_PARTY_NOTICES.txt",
        "app/VERSION": "ops/standalone.version",
        "opt/sova/compose.yaml": "compose.yaml",
        "opt/sova/install.sh": "install.sh",
        "opt/sova/install.ps1": "install.ps1",
    }
    seen = set()
    missing_links = {"app/web/dist/", "app/connector/ui/dist/"}
    dpkg = ""
    packages = {}
    for layer in manifest["layers"]:
        with tarfile.open(blob(layout, layer)) as tar:
            for part in tar:
                if not part.isfile():
                    continue
                path = part.name.removeprefix("./")
                if path in files:
                    if (
                        tar.extractfile(part).read()
                        != (tree / files[path]).read_bytes()
                    ):
                        raise ValueError(f"Unexpected content in {path}")
                    seen.add(path)
                elif path == "var/lib/dpkg/status":
                    dpkg = tar.extractfile(part).read().decode()
                elif path.endswith(".js") and path.startswith(tuple(missing_links)):
                    if source_url(revision).encode() in tar.extractfile(part).read():
                        missing_links = {
                            d for d in missing_links if not path.startswith(d)
                        }
                elif re.fullmatch(
                    r"app/\.venv/lib/python3\.13/site-packages/[^/]+\.dist-info/METADATA",
                    path,
                ):
                    pkg = Parser().parsestr(
                        tar.extractfile(part).read().decode(), headersonly=True
                    )
                    packages[pkg["Name"]] = pkg["Version"]
                elif path.startswith(
                    ("app/assistant/", "app/connector/", "app/web/", "opt/sova/")
                ) and path.endswith(
                    (
                        ".age",
                        ".session",
                        ".sqlite",
                        ".sqlite3",
                        ".pem",
                        ".key",
                        ".env",
                        ".map",
                    )
                ):
                    raise ValueError(f"Unexpected application file: {path}")
    if seen != set(files) or not packages or not dpkg:
        raise ValueError(f"Incomplete files in {name}")
    if missing_links:
        raise ValueError(
            f"Missing release source link in {name}: {sorted(missing_links)}"
        )
    debian = {}
    for entry in dpkg.split("\n\n"):
        item = Parser().parsestr(entry, headersonly=True)
        if item.get("Status") == "install ok installed":
            source, _, value = item.get("Source", item["Package"]).partition(" ")
            debian[item["Package"]] = {
                "version": item["Version"],
                "source": source,
                "source_version": value.strip("()") or item["Version"],
            }
    return name, {
        "manifest": descriptor["digest"],
        "config": manifest["config"]["digest"],
        "debian": debian,
        "python": packages,
    }


def verify(layout, tree, version, revision):
    (index,) = json.loads((layout / "index.json").read_bytes())["manifests"]
    payload = json.loads(blob(layout, index).read_bytes())
    result = {}
    for descriptor in payload["manifests"]:
        name, summary = verify_platform(layout, descriptor, tree, version, revision)
        if name in result:
            raise ValueError(f"Repeated platform: {name}")
        result[name] = summary
    if set(result) != set(PLATFORMS):
        raise ValueError("Incomplete multi-platform index")
    return {
        "image": f"{REGISTRY}:{version}",
        "source": SOURCE,
        "source_url": source_url(revision),
        "license": LICENSE,
        "revision": revision,
        "index": index["digest"],
        "platforms": result,
        "installers": {
            n: digest(tree / n) for n in ("install.sh", "install.ps1", "compose.yaml")
        },
    }


def build(dest):
    if dest.is_relative_to(ROOT) or "," in str(dest):
        raise ValueError("Choose a destination outside the checkout without commas.")
    if dest.exists() and any(dest.iterdir()):
        raise ValueError("Use a new empty directory.")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    layout = dest / "oci"
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, text=True
    ).strip()
    with tempfile.TemporaryDirectory(prefix="sova-oci-") as work:
        tree = Path(work)
        raw = subprocess.check_output(["git", "archive", revision], cwd=ROOT)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            if not all(p.isreg() or p.isdir() for p in archive):
                raise ValueError("Unexpected links in the committed source tree.")
            archive.extractall(tree, filter="data")
        version = (tree / "ops/standalone.version").read_text().strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.\d+)?", version):
            raise ValueError("Unexpected version")
        subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                "--platform",
                ",".join(PLATFORMS),
                "--provenance=false",
                "--output",
                f"type=oci,tar=false,dest={layout}",
                "--build-arg",
                f"SOVA_VERSION={version}",
                "--build-arg",
                f"SOVA_REVISION={revision}",
                "--build-arg",
                f"SOVA_SOURCE_URL={source_url(revision)}",
                "--tag",
                f"{REGISTRY}:{version}",
                ".",
            ],
            cwd=tree,
            check=True,
        )
        metadata = verify(layout, tree, version, revision)
    (dest / "image.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n"
    )
    print(f"Local OCI index {metadata['index']}. Verified both Linux platforms.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args().output.resolve())
