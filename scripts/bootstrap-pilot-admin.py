#!/usr/bin/env python3
"""Create a single initial operator in the isolated, empty pilot database.

The one-time credential remains in a new mode-0600 local file, never stdout
or a command-line argument. Existing users are never changed.
"""

from __future__ import annotations

import os
import secrets
import subprocess
from pathlib import Path

CONTAINER = "presensi-web-central-api-1"
CREDENTIAL = Path.home() / "presensi-web-central" / "initial-admin.txt"
EMAIL = "admin@local.test"

CREATE = """
import os
import sys
from sqlalchemy import select
from presensi_api.api.security.passwords import hash_password
from presensi_api.db.models import AuditLog, Role, User, UserRole
from presensi_api.db.session import get_session_factory

if os.environ.get("APP_ENV") != "production" or os.environ.get(
    "PRESENSI_LOCAL_AI_PROFILE"
) != "web-central" or os.environ.get("PRESENSI_WEB_CAPTURE_APPROVED") != "false":
    raise SystemExit("Not an isolated fail-closed production pilot.")

password = sys.stdin.readline().rstrip("\\r\\n")
if len(password) < 24:
    raise SystemExit("Generated credential is invalid.")
with get_session_factory()() as session, session.begin():
    if session.scalar(select(User.id).limit(1)) is not None:
        raise SystemExit("Pilot already contains an account; no changes made.")
    role = session.scalar(select(Role).where(Role.code == "ADMIN"))
    if role is None:
        raise SystemExit("ADMIN role not seeded.")
    user = User(
        email="admin@local.test",
        full_name="Administrator Pilot",
        password_hash=hash_password(password),
        must_change_password=True,
    )
    session.add(user)
    session.flush()
    session.add(UserRole(user_id=user.id, role_id=role.id))
    session.add(AuditLog(
        action="account.created",
        entity_type="user",
        entity_id=user.id,
        after_state={"role":"ADMIN","must_change_password":True,"result":"success"},
    ))
print("Initial pilot admin created; password change required.")
"""


def main() -> int:
    label = subprocess.check_output(
        [
            "docker",
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project"}}',
            CONTAINER,
        ],
        text=True,
    ).strip()
    if label != "presensi-web-central":
        raise SystemExit("Wrong Docker project.")
    if CREDENTIAL.exists():
        raise SystemExit("Credential file already exists; no changes made.")
    password = secrets.token_urlsafe(32)
    fd = os.open(CREDENTIAL, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(f"username={EMAIL}\npassword={password}\n")
    result = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "python", "-c", CREATE],
        input=password + "\n",
        text=True,
        check=False,
    )
    if result.returncode != 0:
        CREDENTIAL.unlink()
        return result.returncode
    print("Credential saved locally in initial-admin.txt (0600); remove after change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
