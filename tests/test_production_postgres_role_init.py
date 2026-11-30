from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "infra/deployment/postgres/10-create-api-role.sh"
)


@pytest.mark.parametrize(
    ("api_role", "api_secret", "expected_error"),
    [
        ("owner-fixture", "app-fixture-password", "must use different usernames"),
        ("app-fixture", "owner-fixture-password", "must use different passwords"),
        ("app-fixture", "app-fixture-password", None),
    ],
)
def test_database_initialization_keeps_application_credentials_separate(
    tmp_path: Path, api_role: str, api_secret: str, expected_error: str | None
) -> None:
    shell = shutil.which("sh")
    if shell is None or os.name == "nt":
        pytest.skip("requires a POSIX shell")
    marker = tmp_path / "psql-called"
    psql = tmp_path / "psql"
    psql.write_text(
        '#!/bin/sh\nprintf called >"$PSQL_FIXTURE_CALLED"\n',
        encoding="utf-8",
    )
    psql.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "POSTGRES_USER": "owner-fixture",
        "POSTGRES_DB": "database-fixture",
        "POSTGRES_PASSWORD": "owner-fixture-password",
        "PRESENSI_APP_DB_USER": api_role,
        "PRESENSI_APP_DB_PASSWORD": api_secret,
        "PSQL_FIXTURE_CALLED": str(marker),
    }
    result = subprocess.run(
        [shell, str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    if expected_error is None:
        assert result.returncode == 0 and marker.is_file()
    else:
        assert result.returncode == 2
        assert expected_error in result.stderr
        assert not marker.exists()
        assert "fixture-password" not in result.stderr + result.stdout
