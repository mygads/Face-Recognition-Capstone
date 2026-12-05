"""Disposable PostgreSQL/GPG restore drill with synthetic vectors and rotated keys.

Run on GNU/Linux Docker host. Never connects to an existing database, reads
a production credential, or mounts a school data directory.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SEED = """
from datetime import UTC, datetime
from uuid import uuid4
from dataclasses import replace
from presensi_api.biometric_crypto import FaceTemplateKeyring
from presensi_api.db.models import FaceTemplate, Student
from presensi_api.db.session import get_session_factory
from sqlalchemy import text

ring = FaceTemplateKeyring.from_environment()
with get_session_factory().begin() as db:
    assert db.scalar(text("SELECT current_database()")) == "qa_source"
    for i, key in enumerate(("legacy", "current")):
        student = Student(student_number=f"QA-{i}", full_name="Synthetic fixture")
        db.add(student)
        db.flush()
        template_id = uuid4()
        values = tuple(float(j == i) for j in range(128))
        enc = replace(ring, active_key_id=key).encrypt(
            values, template_id=template_id, student_id=student.id,
            model_name="synthetic", model_version="qa-v1")
        db.add(FaceTemplate(id=template_id, student_id=student.id,
            model_name="synthetic", model_version="qa-v1",
            embedding_ciphertext=enc.ciphertext, encryption_key_id=enc.key_id,
            embedding_dimension=enc.dimension, quality_metadata={}))
    db.flush()
    db.add(FaceTemplate(student_id=student.id, model_name="synthetic",
        model_version="qa-v1", revoked_at=datetime.now(UTC), quality_metadata={}))
print("PASS seeded two active synthetic templates and one revoked")
"""


def command(
    *args: str,
    env: dict[str, str] | None = None,
    data: bytes | None = None,
    expected: int = 0,
) -> bytes:
    result = subprocess.run(args, env=env, input=data, capture_output=True, timeout=120)
    if result.returncode != expected:
        # Do not print raw output from commands that process credentials or vectors.
        raise RuntimeError(
            f"{args[0]} {args[1]} exited {result.returncode}; expected {expected}"
        )
    return result.stdout


def drill(image: str, helper: Path, guard: Path) -> None:
    if sys.platform != "linux":
        raise ValueError("Run on GNU/Linux")
    if not re.fullmatch(r"presensi-core-api:[0-9a-f]{8,40}", image):
        raise ValueError("Use an explicit local Core release image")
    command("docker", "image", "inspect", image)
    command("docker", "image", "inspect", "postgres:16")
    suffix = secrets.token_hex(5)
    network, db = f"presensi-restore-net-{suffix}", f"presensi-restore-db-{suffix}"
    password, limited = secrets.token_hex(24), secrets.token_hex(24)
    keys = {
        name: base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        for name in ("legacy", "current")
    }
    env = os.environ.copy()
    env["POSTGRES_PASSWORD"] = password
    net_created = db_created = False

    def sql(database: str, query: str) -> str:
        return (
            command(
                "docker",
                "exec",
                "-i",
                db,
                "psql",
                "-XqAt",
                "-U",
                "postgres",
                "-d",
                database,
                "-v",
                "ON_ERROR_STOP=1",
                data=query.encode(),
            )
            .decode()
            .strip()
        )

    def app(
        database: str,
        *args: str,
        role: str = "postgres",
        available_keys: dict[str, str] | None = None,
        expected: int = 0,
    ) -> bytes:
        settings = os.environ.copy()
        credential = password if role == "postgres" else limited
        settings.update(
            {
                "DATABASE_URL": f"postgresql+psycopg://{role}:{credential}@{db}/{database}",
                "APP_ENV": "test",
                "PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID": "current",
                "PRESENSI_FACE_TEMPLATE_KEYS": json.dumps(
                    keys if available_keys is None else available_keys
                ),
            }
        )
        return command(
            "docker",
            "run",
            "--rm",
            "--network",
            network,
            "--cpus",
            "0.5",
            "--memory",
            "768m",
            "--memory-swap",
            "768m",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "-e",
            "DATABASE_URL",
            "-e",
            "APP_ENV",
            "-e",
            "PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID",
            "-e",
            "PRESENSI_FACE_TEMPLATE_KEYS",
            image,
            *args,
            env=settings,
            expected=expected,
        )

    try:
        command("docker", "network", "create", "--internal", network)
        net_created = True
        command(
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            db,
            "--network",
            network,
            "--cpus",
            "0.5",
            "--memory",
            "768m",
            "--memory-swap",
            "768m",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_DB=qa_source",
            "postgres:16",
            env=env,
        )
        db_created = True
        for _ in range(60):
            try:
                # TCP readiness excludes the temporary init-only socket server.
                command(
                    "docker",
                    "exec",
                    db,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "postgres",
                    "-d",
                    "qa_source",
                )
                break
            except RuntimeError:
                time.sleep(1)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready")
        app("qa_source", "python", "-m", "alembic", "upgrade", "head")
        app("qa_source", "python", "-c", SEED)
        revision = sql("qa_source", "SELECT version_num FROM alembic_version;")
        assert re.fullmatch(r"[a-z0-9]+", revision)
        assert sql("qa_source", "SELECT count(*) FROM face_templates;") == "3"

        with tempfile.TemporaryDirectory(prefix="presensi-synthetic-restore-") as tmp:
            root = Path(tmp)
            gnupg = root / "gnupg"
            gnupg.mkdir(mode=0o700)
            credential_path = root / "passphrase"
            fd = os.open(credential_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_urlsafe(48) + "\n")
            gpg_env = os.environ.copy()
            gpg_env.update(
                {
                    "GNUPGHOME": str(gnupg),
                    "PRESENSI_BACKUP_PASSPHRASE_FILE": str(credential_path),
                }
            )
            archive = root / "synthetic.dump.gpg"
            dump = command(
                "docker",
                "exec",
                db,
                "pg_dump",
                "-U",
                "postgres",
                "-d",
                "qa_source",
                "--format=custom",
                "--no-owner",
                "--no-privileges",
            )
            command(
                sys.executable,
                str(helper),
                "encrypt",
                str(archive),
                env=gpg_env,
                data=dump,
            )
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            restored = command(
                sys.executable, str(helper), "decrypt", str(archive), env=gpg_env
            )
            assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
            assert restored == dump
            print("PASS GPG encrypted dump, integrity and plaintext parity", flush=True)
            command(
                "docker",
                "exec",
                db,
                "createdb",
                "-U",
                "postgres",
                "-T",
                "template0",
                "qa_restore",
            )
            check = (
                command(
                    "docker",
                    "exec",
                    "-i",
                    db,
                    "psql",
                    "-XqAt",
                    "-U",
                    "postgres",
                    "-d",
                    "qa_restore",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-v",
                    "expected_database=qa_restore",
                    data=guard.read_bytes(),
                )
                .decode()
                .strip()
            )
            assert check == "t"
            command(
                "docker",
                "exec",
                "-i",
                db,
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                "qa_restore",
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                data=restored,
            )
            assert sql("qa_restore", "SELECT count(*) FROM face_templates;") == "3"
            sql(
                "qa_restore",
                f"CREATE ROLE qa_reader LOGIN PASSWORD '{limited}';"
                "REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
                "GRANT CONNECT ON DATABASE qa_restore TO qa_reader;"
                "GRANT USAGE ON SCHEMA public TO qa_reader;"
                "GRANT SELECT ON alembic_version, face_templates TO qa_reader;",
            )
            verify = (
                "python",
                "-m",
                "presensi_api.verify_restore",
                "--expected-db",
                "qa_restore",
                "--expected-revision",
                revision,
                "--expected-app-role",
                "qa_reader",
                "--expected-active-templates",
                "2",
            )
            cases = (
                ("complete", keys, 0, 2),
                ("missing historical key", {"current": keys["current"]}, 1, 1),
                (
                    "wrong historical key",
                    {
                        "current": keys["current"],
                        "legacy": base64.b64encode(secrets.token_bytes(32)).decode(
                            "ascii"
                        ),
                    },
                    1,
                    1,
                ),
            )
            for label, keyset, status, decryptable in cases:
                result = json.loads(
                    app(
                        "qa_restore",
                        *verify,
                        role="qa_reader",
                        available_keys=keyset,
                        expected=status,
                    )
                )
                assert result["verified"] == (status == 0)
                assert result["active_templates"] == 2
                assert result["decryptable_templates"] == decryptable
                print(f"PASS {label}: {decryptable}/2 decryptable", flush=True)
            assert sql("qa_source", "SELECT count(*) FROM face_templates;") == "3"
        print("PASS isolated restore drill; no live database accessed", flush=True)
    finally:
        if db_created:
            command("docker", "rm", "-fv", db)
        if net_created:
            command("docker", "network", "rm", network)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    drill(args.image, root / "core_backup_gpg.py", root / "check_restore_target.sql")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
