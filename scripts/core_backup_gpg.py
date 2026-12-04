"""Use a private credential file for noninteractive Core database backups."""

from __future__ import annotations

import os
import stat
import sys

_ENV_PATH = "PRESENSI_BACKUP_PASSPHRASE_FILE"
_MAX_CREDENTIAL_BYTES = 16_384


class BackupCredentialError(ValueError):
    """Indicate a protected credential could not be read or validated."""


def _open_credential(path: str) -> int:
    if sys.platform != "linux":
        raise BackupCredentialError("The protected backup helper requires GNU/Linux.")
    if not os.path.isabs(path):
        raise BackupCredentialError("Provide an absolute backup credential file path.")
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise BackupCredentialError("Backup credential must be a regular file.")

    # Recheck the descriptor, not the path. NOFOLLOW rejects symlink races;
    # NONBLOCK avoids hanging if an unexpected FIFO replaced the file.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077
            or info.st_size > _MAX_CREDENTIAL_BYTES
        ):
            raise BackupCredentialError(
                "Backup credential must be private and owned by the job user."
            )
        with open(fd, "rb", closefd=False) as credential:
            secret = credential.read(_MAX_CREDENTIAL_BYTES + 1)
            value = secret.removesuffix(b"\n")
            if (
                not value
                or len(secret) > _MAX_CREDENTIAL_BYTES
                or any(char in value for char in (b"\r", b"\n", b"\x00"))
            ):
                raise BackupCredentialError(
                    "Backup credential must contain exactly one nonempty line (LF)."
                )
            credential.seek(0)
        return fd
    except (OSError, ValueError):
        os.close(fd)
        raise


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in {"encrypt", "decrypt"}:
        print(
            "Usage: core_backup_gpg.py {encrypt|decrypt} archive-path", file=sys.stderr
        )
        return 2
    action, archive = sys.argv[1:]
    try:
        fd = _open_credential(os.environ.get(_ENV_PATH, ""))
    except BackupCredentialError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Could not open the private backup credential file.", file=sys.stderr)
        return 2

    command = [
        "gpg",
        "--no-options",
        "--batch",
        "--no-tty",
        "--pinentry-mode",
        "loopback",
        "--no-symkey-cache",
        "--passphrase-fd",
        str(fd),
    ]
    if action == "encrypt":
        command += ["--symmetric", "--cipher-algo", "AES256", "--output", archive]
    else:
        command += ["--decrypt", "--", archive]

    try:
        os.set_inheritable(fd, True)
        os.execvp(command[0], command)
    except OSError:
        print("Could not start the GPG backup process.", file=sys.stderr)
    finally:
        os.close(fd)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
