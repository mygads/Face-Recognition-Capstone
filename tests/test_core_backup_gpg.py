"""Noninteractive backup contract tests; only synthetic fixture bytes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("bash"),
    reason="Core backup helper targets GNU/Linux.",
)
ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "core_backup_gpg.py"
FIXTURE = b"synthetic-backup-credential\n"


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    path = tmp_path / "credential"
    path.write_bytes(FIXTURE)
    path.chmod(0o600)
    return path


@pytest.fixture
def fake_gpg(tmp_path: Path) -> dict[str, str]:
    binary = tmp_path / "gpg"
    binary.write_text(
        f"""#!{sys.executable}
import os
from pathlib import Path
import sys

args = sys.argv[1:]
fd_idx = args.index("--passphrase-fd")
assert all(flag in args for flag in ("--batch", "--no-tty", "--no-symkey-cache"))
assert args[args.index("--pinentry-mode") + 1] == "loopback"
fd = int(args[fd_idx + 1])
assert fd > 2
with open(fd, "rb") as reader:
    expected = {FIXTURE!r}
    assert reader.read() == expected, "unexpected test-only credential bytes"
assert all(expected.strip() not in arg.encode() for arg in args)
assert all(expected.strip() not in value.encode() for value in os.environ.values())
if "--symmetric" in args:
    assert args[args.index("--cipher-algo") + 1] == "AES256"
    archive = Path(args[args.index("--output") + 1])
    archive.write_bytes(b"synthetic:" + sys.stdin.buffer.read())
    if os.getenv("QA_GPG_FAIL") == "1":
        raise SystemExit(23)
elif "--decrypt" in args:
    data = Path(args[-1]).read_bytes()
    assert data.startswith(b"synthetic:")
    sys.stdout.buffer.write(data.removeprefix(b"synthetic:"))
else:
    raise SystemExit(9)
""",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    return {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}


def _invoke(
    action: str, archive: Path, secret: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(HELPER), action, str(archive)],
        env={
            **env,
            "PRESENSI_BACKUP_PASSPHRASE_FILE": str(secret),
        },
        input=b"fixture archive",
        capture_output=True,
        check=False,
        timeout=7,
    )


def test_keeps_dump_stdin_separate_from_credential_fd(
    tmp_path: Path, secret: Path, fake_gpg: dict[str, str]
) -> None:
    archive = tmp_path / "archive"
    assert _invoke("encrypt", archive, secret, fake_gpg).returncode == 0
    check = _invoke("decrypt", archive, secret, fake_gpg)
    assert check.returncode == 0
    assert check.stdout == b"fixture archive"
    assert not check.stderr


@pytest.mark.parametrize(
    "scenario",
    [
        "missing",
        "relative",
        "public",
        "symlink",
        "fifo",
        "directory",
        "empty",
        "crlf",
        "multiple-lines",
        "null-byte",
        "oversize",
    ],
)
def test_refuses_invalid_credential_before_gpg(
    tmp_path: Path, secret: Path, fake_gpg: dict[str, str], scenario: str
) -> None:
    credential = secret
    if scenario == "missing":
        credential = tmp_path / "missing"
    elif scenario == "relative":
        credential = Path("relative")
    elif scenario == "public":
        secret.chmod(0o640)
    elif scenario == "symlink":
        credential = tmp_path / "symlink"
        credential.symlink_to(secret)
    elif scenario == "fifo":
        credential = tmp_path / "fifo"
        os.mkfifo(credential, 0o600)
    elif scenario == "directory":
        credential = tmp_path
    else:
        bad_values = {
            "empty": b"",
            "crlf": b"synthetic\r\n",
            "multiple-lines": b"synthetic\nother\n",
            "null-byte": b"synthetic\x00",
            "oversize": b"a" * 16_385,
        }
        secret.write_bytes(bad_values[scenario])

    archive = tmp_path / "archive"
    result = _invoke("encrypt", archive, credential, fake_gpg)
    assert result.returncode == 2
    assert not archive.exists()
    assert not result.stdout
    assert FIXTURE.strip() not in result.stderr


@pytest.mark.parametrize("failure", ["none", "dump", "gpg"])
def test_documented_pipeline_publishes_only_after_every_command_succeeds(
    tmp_path: Path, secret: Path, fake_gpg: dict[str, str], failure: str
) -> None:
    sql_fixture = b"QA fixture" * 100_000
    fixture_path = tmp_path / "fixture"
    fixture_path.write_bytes(sql_fixture)
    tool = tmp_path / "pg_restore"
    tool.write_text("#!/usr/bin/env bash\n[[ $1 == --list ]] && head -c 5 >/dev/null\n")
    tool.chmod(0o700)
    docs = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    match = re.search(r"Backup GPG harian.*?```bash\n(.*?)```", docs, re.S)
    assert match
    shell = """\
dc() {
    cat "$QA_FIXTURE"
    if [[ $QA_DUMP_FAIL == 1 ]]; then return 14; fi
}
"""
    archives = tmp_path / "published"
    env = {
        **fake_gpg,
        "PRESENSI_BACKUP_PASSPHRASE_FILE": str(secret),
        "QA_DUMP_FAIL": "1" if failure == "dump" else "0",
        "QA_GPG_FAIL": "1" if failure == "gpg" else "0",
        "QA_FIXTURE": str(fixture_path),
        "BACKUP_DIR": str(archives),
    }
    result = subprocess.run(
        ["bash", "-c", shell + match.group(1)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert FIXTURE.strip() not in result.stdout + result.stderr
    if failure == "none":
        assert result.returncode == 0, result.stderr
        [complete] = list(archives.iterdir())
        assert complete.name.startswith("presensi-")
        assert (complete / "SHA256SUMS").is_file()
        assert (complete / "presensi.dump.gpg").stat().st_mode & 0o777 == 0o600
    else:
        assert result.returncode == (14 if failure == "dump" else 23)
        assert not list(archives.iterdir())


def test_documented_restore_rejects_connection_strings(tmp_path: Path) -> None:
    docs = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    match = re.search(r"pg_restore --clean.*?```bash\n(.*?)```", docs, re.S)
    assert match
    bad = "postgresql://example.invalid/another_database"
    output = subprocess.run(
        ["bash", "-c", match.group(1)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PGHOST": "127.0.0.1",
            "PGPORT": "5432",
            "PGUSER": "isolated",
            "RESTORE_DATABASE": bad,
        },
        capture_output=True,
        check=False,
        timeout=5,
    )
    assert output.returncode != 0
    # The name guard runs before trying to enter the archive directory.
    assert not output.stderr
