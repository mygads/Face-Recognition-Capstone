"""Guard local startup without quietly loosening model or release checks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required")


@pytest.mark.parametrize(
    ("entrypoint", "has_bad_file", "response_status", "ci", "expected_exit"),
    [
        ("predev", False, 503, False, 0),
        ("predev", False, 503, True, 1),
        ("predev", True, 503, False, 1),
        ("predev", False, 200, False, 1),
        ("prebuild", False, 503, False, 1),
    ],
)
def test_model_download_gate(
    tmp_path: Path,
    entrypoint: str,
    has_bad_file: bool,
    response_status: int,
    ci: bool,
    expected_exit: int,
) -> None:
    web = ROOT / "apps" / "web"
    manifest: dict[str, Any] = json.loads((web / "package.json").read_text())
    command: list[str] = manifest["scripts"][entrypoint].split()
    assert command[0] == "node"
    script = tmp_path / command[1]
    script.parent.mkdir()
    shutil.copyfile(web / command[1], script)
    model = tmp_path / "public" / "models" / "face_landmarker.task"
    if has_bad_file:
        model.parent.mkdir(parents=True)
        model.write_bytes(b"synthetic invalid fixture")
    preload = tmp_path / "fixture.mjs"
    preload.write_text(
        "const fixtureTimeout = AbortSignal.timeout;\n"
        "AbortSignal.timeout = (ms) => { console.log('fixture timeout ' + ms); "
        "return fixtureTimeout.call(AbortSignal, ms); };\n"
        'globalThis.fetch = async () => new Response("synthetic payload", '
        f"{{status: {response_status}}});\n",
        encoding="utf-8",
    )
    assert NODE is not None
    environment = {
        key: val for key, val in os.environ.items() if key not in {"CI", "NODE_OPTIONS"}
    }
    if ci:
        environment["CI"] = "true"
    result = subprocess.run(
        [NODE, "--import", preload.resolve().as_uri(), *command[1:]],
        cwd=tmp_path,
        env=environment,
        check=False,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == expected_exit, result.stderr
    expected_timeout = (
        10_000 if entrypoint == "predev" and not has_bad_file and not ci else 90_000
    )
    assert f"fixture timeout {expected_timeout}" in result.stdout
    if expected_exit == 0:
        assert "overlay mesh" in result.stderr
    elif response_status == 200:
        assert "checksum" in result.stderr
    else:
        assert "503" in result.stderr
    if has_bad_file:
        assert model.read_bytes() == b"synthetic invalid fixture"
    else:
        assert not model.exists()
