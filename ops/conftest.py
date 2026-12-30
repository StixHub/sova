"""Use the installed Compose CLI's representation of bind options."""

import json
import os
import subprocess

import pytest


@pytest.fixture(scope="session")
def no_create_bind():
    # Compose 2.38 omits create_host_path=false in normalized JSON, while
    # 5.8 omits true. Never accept an empty object without a negative control.
    config = subprocess.check_output(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            "sova-bind-check",
            "-f",
            "-",
            "config",
            "--format",
            "json",
        ],
        env={"PATH": os.environ["PATH"]},
        input=b"""
services:
  probe:
    image: sova:test
    volumes:
      - {type: bind, source: /run/a, target: /a, bind: {create_host_path: false}}
      - {type: bind, source: /run/b, target: /b, bind: {create_host_path: true}}
""",
    )
    volumes = json.loads(config)["services"]["probe"]["volumes"]
    options = {v["target"]: v["bind"] for v in volumes}
    assert options["/a"] != options["/b"]
    return options["/a"]
