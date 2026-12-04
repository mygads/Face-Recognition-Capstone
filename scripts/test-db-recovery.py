"""Rehearse PostgreSQL backup/restore and restart using disposable synthetic data."""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import time


def run(image: str) -> None:
    suffix = secrets.token_hex(4)
    network = "presensi-restore-qa-" + suffix
    container = network + "-db"
    env = os.environ.copy()
    env["POSTGRES_PASSWORD"] = secrets.token_urlsafe(32)
    env["DATABASE_PASSWORD"] = env["POSTGRES_PASSWORD"]

    def docker(*args: str) -> str:
        return subprocess.check_output(["docker", *args], env=env, text=True).strip()

    def sql(database: str, query: str) -> str:
        return docker(
            "exec",
            container,
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "presensi_test",
            "-d",
            database,
            "-Atc",
            query,
        )

    def ready() -> None:
        for _ in range(60):
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "pg_isready",
                        "-U",
                        "presensi_test",
                        "-d",
                        "presensi_test",
                    ],
                    capture_output=True,
                ).returncode
                == 0
            ):
                time.sleep(1)
                return
            time.sleep(0.5)
        raise RuntimeError("Disposable PostgreSQL did not become ready")

    docker("image", "inspect", image)
    docker("network", "create", "--internal", network)
    try:
        docker(
            "run",
            "-d",
            "--name",
            container,
            "--network",
            network,
            "--network-alias",
            "db",
            "--cpus",
            "1",
            "--memory",
            "768m",
            "-e",
            "POSTGRES_USER=presensi_test",
            "-e",
            "POSTGRES_DB=presensi_test",
            "-e",
            "POSTGRES_PASSWORD",
            "postgres:16",
        )
        ready()
        base = (
            "run",
            "--rm",
            "--network",
            network,
            "-e",
            "DATABASE_HOST=db",
            "-e",
            "DATABASE_PORT=5432",
            "-e",
            "DATABASE_NAME=presensi_test",
            "-e",
            "DATABASE_USER=presensi_test",
            "-e",
            "DATABASE_PASSWORD",
            image,
        )
        print(docker(*base, "alembic", "upgrade", "head"), flush=True)
        print(docker(*base, "python", "-m", "presensi_api.db.seed_roles"), flush=True)
        sql(
            "presensi_test",
            """
            INSERT INTO laboratories (id, code, name)
            VALUES ('00000000-0000-0000-0000-000000000001', 'QA-LAB', 'Synthetic Lab')
        """,
        )
        query = """SELECT (SELECT version_num FROM alembic_version),
            (SELECT count(*) FROM roles),
            (SELECT count(*) FROM laboratories WHERE code = 'QA-LAB'),
            (SELECT count(*) FROM users),
            (SELECT count(*) FROM attendance_records)"""
        expected = sql("presensi_test", query)
        assert expected.endswith("|3|1|0|0"), expected
        started = time.perf_counter()
        docker(
            "exec",
            container,
            "pg_dump",
            "-U",
            "presensi_test",
            "-Fc",
            "-f",
            "/tmp/qa.dump",
            "presensi_test",
        )
        dump_ms = round((time.perf_counter() - started) * 1000)
        docker("exec", container, "createdb", "-U", "presensi_test", "presensi_restore")
        started = time.perf_counter()
        docker(
            "exec",
            container,
            "pg_restore",
            "-U",
            "presensi_test",
            "-d",
            "presensi_restore",
            "--exit-on-error",
            "/tmp/qa.dump",
        )
        restore_ms = round((time.perf_counter() - started) * 1000)
        assert sql("presensi_restore", query) == expected
        print(
            "PASS restored schema revision and row counts; "
            f"dump={dump_ms}ms restore={restore_ms}ms",
            flush=True,
        )
        started = time.perf_counter()
        docker("restart", container)
        ready()
        assert sql("presensi_test", query) == expected
        assert sql("presensi_restore", query) == expected
        print(
            "PASS restart persisted both databases in "
            f"{round(time.perf_counter() - started, 2)}s",
            flush=True,
        )
    finally:
        subprocess.run(
            ["docker", "rm", "-fv", container], capture_output=True, check=False
        )
        subprocess.run(
            ["docker", "network", "rm", network], capture_output=True, check=False
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-image", required=True)
    run(parser.parse_args().api_image)
