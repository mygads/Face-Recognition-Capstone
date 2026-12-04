from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_TEMPLATES = {
    "AI_EDGE": ROOT / "apps" / "edge-agent" / "config" / "edge-agent.example.yaml",
    "STB_GATEWAY": ROOT / "apps" / "edge-agent" / "config" / "stb-gateway.example.yaml",
}


def _url(value: object, field: str, *, required: bool) -> str | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"{field} is required in the device setup bundle.")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a URL string.")
    try:
        parsed = urlsplit(value.strip())
        # Accessing port validates malformed and out-of-range authorities.
        if parsed.port == 0:
            raise ValueError("port zero is not an origin")
    except ValueError as exc:
        raise ValueError(
            f"{field} must be an HTTP(S) origin with a valid port."
        ) from exc
    is_loopback = parsed.hostname in {"localhost", "::1"}
    if parsed.hostname:
        try:
            is_loopback = (
                is_loopback or ipaddress.ip_address(parsed.hostname).is_loopback
            )
        except ValueError:
            pass
    if (
        parsed.scheme not in {"http", "https"}
        or (parsed.scheme == "http" and not is_loopback)
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            f"{field} must be an HTTP(S) origin, such as https://server.school.edu."
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def _read_bundle(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Could not read the device setup bundle JSON.") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("Unsupported device setup bundle format.")
    try:
        value["device_id"] = str(uuid.UUID(str(value.get("device_id"))))
    except ValueError as exc:
        raise ValueError("The bundle does not contain a valid device UUID.") from exc
    if value.get("deployment_profile") not in CONFIG_TEMPLATES:
        raise ValueError(
            "The bundle deployment profile must be AI_EDGE or STB_GATEWAY."
        )
    token = value.get("token")
    if not isinstance(token, str) or len(token) < 40 or not token.isascii():
        raise ValueError("The bundle does not contain a valid device credential.")
    value["core_api_url"] = _url(
        value.get("core_api_url"), "core_api_url", required=True
    )
    value["central_ai_url"] = _url(
        value.get("central_ai_url"),
        "central_ai_url",
        required=value["deployment_profile"] == "STB_GATEWAY",
    )
    return value


def _read_if_present(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _token_update(path: Path, token: str, *, replace: bool) -> bytes | None:
    current = _read_if_present(path)
    if current is not None:
        if current.decode("ascii").strip() == token:
            return None
        if not replace:
            raise FileExistsError(
                "A different token file already exists. Confirm replacement "
                "before retrying."
            )
    return (token + "\n").encode("ascii")


def _stage_file(path: Path, data: bytes, *, mode: int | None = None) -> Path:
    """Write a complete copy on the same volume as its target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            if mode is not None:
                os.chmod(staged, mode)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        with suppress(OSError):
            staged.unlink()
        raise
    return staged


def _journal_path(config: Path) -> Path:
    return config.with_name(f".{config.name}.setup-journal.json")


@contextmanager
def _setup_lock(target: Path) -> Iterator[None]:
    path = target.with_name(f".{target.name}.setup-lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never unlink a lock file while another process may already have it open.
    with path.open("a+b") as handle:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise OSError(
                    "Another device setup or recovery is in progress."
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise OSError(
                    "Another device setup or recovery is in progress."
                ) from exc
        yield
        # Closing the handle also releases the lock on abrupt process exit.


def _sync_parent(path: Path) -> None:
    if os.name == "nt":
        # Python's directory handles cannot portably be fsync'd on Windows.
        return
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _staged_paths(config: Path, token: Path, key: str) -> tuple[Path, Path, Path]:
    return (
        config.with_name(f".{config.name}.setup-new-{key}"),
        token.with_name(f".{token.name}.setup-new-{key}"),
        token.with_name(f".{config.name}.setup-backup-{key}"),
    )


def _write_staged(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as output:
        if sys.platform != "win32":
            os.fchmod(output.fileno(), mode)
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    _sync_parent(path)


def _recover_files(config: Path, token: Path) -> str | None:
    journal = _journal_path(config)
    data = _read_if_present(journal)
    if data is None:
        return None
    try:
        meta = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(
            "Invalid setup journal; keep the files and contact the operator."
        ) from exc
    if (
        not isinstance(meta, dict)
        or meta.get("version") != 1
        or meta.get("token_path") != os.path.normcase(str(token))
        or not isinstance(key := meta.get("id"), str)
        or re.fullmatch(r"[0-9a-f]{32}", key) is None
    ):
        raise ValueError(
            "Setup journal does not match this configuration and token path."
        )
    keys = ("old_config", "new_config", "old_token", "new_token")
    if (
        any(
            k not in meta
            or (
                meta[k] is not None
                and (
                    not isinstance(meta[k], str)
                    or re.fullmatch(r"[0-9a-f]{64}", meta[k]) is None
                )
            )
            for k in keys
        )
        or meta["new_config"] is None
    ):
        raise ValueError("Setup journal contains invalid file digests.")

    archive_flag = meta.get("archive_queue")
    if archive_flag is not None and archive_flag is not True:
        raise ValueError("Invalid replacement archive metadata.")
    archive = token.parent / f"state-archive-{key}" if archive_flag else None
    state_name = meta.get("state_name", "state")
    if state_name not in ("state", "camera-state"):
        raise ValueError("Invalid replacement state directory metadata.")

    staged_config, staged_token, backup = _staged_paths(config, token, key)
    config_digest = _digest(_read_if_present(config))
    token_digest = _digest(_read_if_present(token))
    if config_digest == meta["new_config"] and token_digest == meta["new_token"]:
        if archive is not None:
            _ordinary_directory_chain(archive)
        result = "kept the completed activation"
    elif token_digest == meta["old_token"] and config_digest in (
        meta["old_config"],
        meta["new_config"],
    ):
        if config_digest != meta["old_config"]:
            if meta["old_config"] is None:
                config.unlink()
            else:
                old = _read_if_present(backup)
                mode = meta.get("config_mode")
                if old is None or _digest(old) != meta["old_config"]:
                    raise ValueError(
                        "Setup backup does not match its journal; "
                        "files were left unchanged."
                    )
                if type(mode) is not int or not 0 <= mode <= 0o777:
                    raise ValueError("Invalid config mode in setup journal.")
                # Backup may be on another volume; restore via a same-volume file.
                staged_config.unlink(missing_ok=True)
                _write_staged(staged_config, old, mode=mode)
                os.replace(staged_config, config)
            _sync_parent(config)
        if archive is not None:
            state = token.parent / state_name
            if os.path.lexists(archive):
                _ordinary_directory_chain(archive)
                if os.path.lexists(state):
                    raise ValueError(
                        f"Old queue preserved at {archive}, but another state "
                        "directory exists. Keep the agent stopped for recovery."
                    )
                archive.rename(state)
                _sync_parent(state)
            else:
                _ordinary_directory_chain(state)
        result = "restored the previous activation"
    else:
        raise ValueError(
            "Setup files changed outside the interrupted activation. "
            "Recovery stopped without overwriting any live file."
        )
    for path in (staged_config, staged_token, backup):
        path.unlink(missing_ok=True)
        if path.parent.exists():
            _sync_parent(path)
    journal.unlink()
    _sync_parent(journal)
    return result


def _apply_files(
    config_path: Path,
    config_bytes: bytes,
    previous_config: bytes | None,
    token_path: Path,
    token_bytes: bytes | None,
    *,
    replace_queue: tuple[Path, ...] | None = None,
    reviewed_queue: QueueSnapshot | None = None,
    replacement_state_name: str = "state",
) -> None:
    """Make config + token recoverable without keeping a copy of the old token."""
    change_config = config_bytes != previous_config
    if not change_config and token_bytes is None:
        return
    previous_token = _read_if_present(token_path)
    mode = (
        stat.S_IMODE(config_path.stat().st_mode) & 0o777
        if previous_config is not None and os.name != "nt"
        else 0o600
    )
    key = uuid.uuid4().hex
    journal = _journal_path(config_path)
    config_new, token_new, backup = _staged_paths(config_path, token_path, key)
    meta: dict[str, Any] = {
        "version": 1,
        "id": key,
        "token_path": os.path.normcase(str(token_path)),
        "config_mode": mode,
        "old_config": _digest(previous_config),
        "new_config": _digest(config_bytes),
        "old_token": _digest(previous_token),
        "new_token": _digest(previous_token if token_bytes is None else token_bytes),
    }
    if replacement_state_name not in ("state", "camera-state"):
        raise ValueError("Invalid replacement state directory.")
    if replace_queue:
        meta["archive_queue"] = True
        meta["state_name"] = replacement_state_name
    marker = _stage_file(journal, json.dumps(meta).encode("ascii"), mode=0o600)
    try:
        os.replace(marker, journal)
        _sync_parent(journal)
    finally:
        marker.unlink(missing_ok=True)
    archive = token_path.parent / f"state-archive-{key}"
    try:
        if replace_queue is not None:
            state = token_path.parent / replacement_state_name
            _archive_queue(state, replace_queue, archive)
            if reviewed_queue is not None:
                moved = tuple(archive / path.name for path in replace_queue)
                if _snapshot_queue(moved, token_path.parent) != reviewed_queue:
                    raise ValueError(
                        "The queue changed or could not be checked after confirmation. "
                        "Review the queue again before retrying."
                    )
            # A legacy process might not honor the setup journal. Fail before
            # writing the new binding if it restarted or made another queue.
            _verify_windows_outbox_idle(())
            if _outbox_exists(state / "edge-events.sqlite3"):
                raise ValueError(
                    "The old agent recreated its queue. Keep it stopped for recovery."
                )
        if change_config:
            if previous_config is not None:
                _write_staged(backup, previous_config)
            _write_staged(config_new, config_bytes, mode=mode)
        if token_bytes is not None:
            _write_staged(token_new, token_bytes)
        if change_config:
            os.replace(config_new, config_path)
            _sync_parent(config_path)
        if token_bytes is not None:
            os.replace(token_new, token_path)
            _sync_parent(token_path)
    except (OSError, ValueError):
        _recover_files(config_path, token_path)
        raise
    _recover_files(config_path, token_path)
    if replace_queue:
        print(
            f"Old state preserved at {archive}. "
            "Pending events will not be sent by the new device.",
            flush=True,
        )


def _existing_config(data: bytes | None) -> dict[str, Any]:
    if data is None:
        return {}
    try:
        parsed = yaml.safe_load(data)
    except yaml.YAMLError as exc:
        raise ValueError("The existing edge-agent config could not be read.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("The existing edge-agent config is invalid.")
    return parsed


def _bound_device(config: dict[str, Any]) -> str | None:
    configured = config.get("device_id")
    if configured in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(configured)))
    except ValueError as exc:
        raise ValueError("The existing device UUID is invalid.") from exc


def _configured_outbox(config: dict[str, Any], config_path: Path) -> Path:
    runtime = config.get("runtime", {})
    if runtime is None:
        runtime = {}
    if not isinstance(runtime, dict):
        raise ValueError("The existing runtime config is invalid.")
    path = runtime.get("outbox_path")
    if path in (None, ""):
        path = "data/camera-queue/edge-events.sqlite3"
    if not isinstance(path, str):
        raise ValueError("The existing runtime.outbox_path is invalid.")
    return config_path.parent / Path(path).expanduser()


def _outbox_exists(path: Path) -> bool:
    """Check without reading, opening, or mutating an old database."""
    try:
        candidates = {path, path.resolve()}
    except RuntimeError as exc:
        raise ValueError("The existing outbox path cannot be resolved.") from exc
    for candidate in candidates:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                Path(f"{candidate}{suffix}").lstat()
            except FileNotFoundError:
                continue
            return True
    return False


def _core_origin(value: object) -> tuple[str, str, int] | None:
    try:
        origin = _url(value, "Core API URL", required=False)
    except ValueError:
        # A legacy/manual config that does not identify a trustworthy origin
        # must never prove ownership of an existing outbox.
        return None
    if origin is None:
        return None
    parsed = urlsplit(origin)
    if parsed.hostname is None:
        return None
    return (
        parsed.scheme,
        parsed.hostname,
        parsed.port or (443 if parsed.scheme == "https" else 80),
    )


def _setup_outbox(
    bundle: dict[str, Any],
    current: dict[str, Any],
    config_path: Path,
    state_dir: Path,
) -> tuple[Path, bool]:
    expected = state_dir / "edge-events.sqlite3"
    previous = _configured_outbox(current, config_path)
    old_api = current.get("api")
    old_origin = (
        _core_origin(old_api.get("base_url")) if isinstance(old_api, dict) else None
    )
    new_origin = _core_origin(bundle["core_api_url"])
    same_binding = (
        _bound_device(current) == bundle["device_id"]
        and current.get("mode", "AI_EDGE") == bundle["deployment_profile"]
        and new_origin is not None
        and old_origin == new_origin
    )
    if same_binding:
        # A same-device setup/rotation must not orphan a configured custom queue.
        try:
            return previous.resolve(), True
        except RuntimeError as exc:
            raise ValueError("The existing outbox path cannot be resolved.") from exc
    if _outbox_exists(previous) or _outbox_exists(expected):
        raise ValueError(
            "Cannot change device binding or Core API origin while an existing "
            "event outbox or SQLite sidecar is present. Stop the old agent, reconcile "
            "unsent events with its old credentials, then archive the old state or "
            "use a separate installation. "
            "Do not delete or copy the old outbox into the new device state."
        )
    return expected.resolve(), False


def _ordinary_path(path: Path, *, directory: bool = False) -> None:
    attrs = path.lstat()
    correct_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not correct_type(attrs.st_mode)
        or getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or (not directory and attrs.st_nlink != 1)
    ):
        raise ValueError(
            "Replacement refuses symlinks, reparse points, hardlinks, "
            "and unexpected file types."
        )


def _ordinary_directory_chain(path: Path) -> None:
    for component in reversed((path, *path.parents)):
        _ordinary_path(component, directory=True)


_WINDOWS_OUTBOX_IDLE_CHECK = r"""
$ErrorActionPreference = 'Stop'
$running = Get-CimInstance -ClassName Win32_Process | Where-Object {
    $_.Name -ieq 'presensi-edge-agent.exe' -or
    ($_.Name -match '^(py|python(w)?([0-9.]+)?)\.exe$' -and
     $_.CommandLine -match 'presensi_edge_agent|presensi-edge-agent')
}
if ($running) { exit 11 }
if (-not $env:PRESENSI_OLD_OUTBOX_CHECK_FILE) { exit 0 }
try {
    $stream = [IO.File]::Open(
        $env:PRESENSI_OLD_OUTBOX_CHECK_FILE,
        [IO.FileMode]::Open,
        [IO.FileAccess]::ReadWrite,
        [IO.FileShare]::None
    )
    $stream.Dispose()
    exit 0
} catch { exit 12 }
"""


def _verify_windows_outbox_idle(files: tuple[Path, ...]) -> None:
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise ValueError("Cannot verify the Windows agent is stopped.")
    powershell = (
        Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    for path in files or (None,):
        env = os.environ.copy()
        env["PRESENSI_OLD_OUTBOX_CHECK_FILE"] = str(path) if path else ""
        try:
            result = subprocess.run(
                [
                    str(powershell),
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _WINDOWS_OUTBOX_IDLE_CHECK,
                ],
                env=env,
                capture_output=True,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Cannot verify the old agent/outbox is idle.") from exc
        if result.returncode != 0:
            raise ValueError(
                "Stop the old agent and disable its automatic restart, then close "
                "anything using the old SQLite queue before retrying."
            )


_SQLITE_QUEUE_NAME = "edge-events.sqlite3"
_SQLITE_SNAPSHOT_LIMIT_BYTES = 64 * 1024 * 1024

_WINDOWS_COPY_QUEUE = r"""
$ErrorActionPreference = 'Stop'
$names = @($env:PRESENSI_COUNT_NAMES -split '\|')
$opened = @{}
$ident = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
# Construct the exact protected DACL on this empty disposable directory.
# Windows Python 3.12 may inherit different ACLs from newer Python releases.
# Replacing the DACL (rather than editing inherited and explicit ACEs via
# icacls in multiple calls) avoids partial/ambiguous permissions.
try {
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $section = [Security.AccessControl.AccessControlSections]::Access
    $sddl = "D:P(A;OICI;FA;;;$ident)(A;OICI;FA;;;SY)"
    $acl.SetSecurityDescriptorSddlForm($sddl, $section)
    [IO.Directory]::SetAccessControl($env:PRESENSI_COUNT_DESTINATION, $acl)
    $acl = [IO.Directory]::GetAccessControl($env:PRESENSI_COUNT_DESTINATION, $section)
    $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    $allow = [Security.AccessControl.AccessControlType]::Allow
    $granted = @($rules | Where-Object { $_.AccessControlType -eq $allow } |
        ForEach-Object { $_.IdentityReference.Value } | Select-Object -Unique)
    $extra = @($granted | Where-Object { $_ -notin @($ident, 'S-1-5-18') })
    if (-not $acl.AreAccessRulesProtected -or
        $ident -notin $granted -or 'S-1-5-18' -notin $granted -or
        $extra.Count) { exit 21 }
} catch { exit 21 }
$stage = 22
try {
    foreach ($name in $names) {
        $path = Join-Path $env:PRESENSI_COUNT_SOURCE $name
        $opened[$name] = [IO.File]::Open(
            $path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::None
        )
    }
    # Hold every coordinated file open without sharing until every copy is done.
    $sqliteNames = @('', '-wal', '-shm', '-journal') | ForEach-Object {
        'edge-events.sqlite3' + $_
    }
    $actual = @([IO.Directory]::EnumerateFiles($env:PRESENSI_COUNT_SOURCE) |
        ForEach-Object { [IO.Path]::GetFileName($_) } |
        Where-Object { $_ -cin $sqliteNames })
    if (Compare-Object @($names | Sort-Object) @($actual | Sort-Object)) { exit 23 }
    [long]$size = 0
    foreach ($stream in $opened.Values) { $size += $stream.Length }
    if ($size -gt [long]$env:PRESENSI_COUNT_SIZE_LIMIT) { exit 24 }
    $stage = 25
    foreach ($name in $names) {
        $destination = Join-Path $env:PRESENSI_COUNT_DESTINATION $name
        $output = [IO.File]::Open(
            $destination, [IO.FileMode]::CreateNew,
            [IO.FileAccess]::Write, [IO.FileShare]::None
        )
        try { $opened[$name].CopyTo($output) } finally { $output.Dispose() }
    }
} catch { exit $stage } finally {
    foreach ($stream in $opened.Values) { $stream.Dispose() }
}
"""


class QueueSnapshot(NamedTuple):
    pending: int
    dead_letter: int
    fingerprint: str


def _windows_copy_queue(files: tuple[Path, ...], copy: Path) -> None:
    source = files[0].parent
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise ValueError("Windows runtime unavailable.")
    powershell = (
        Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    env = {
        **os.environ,
        "PRESENSI_COUNT_NAMES": "|".join(path.name for path in files),
        "PRESENSI_COUNT_SOURCE": str(source),
        "PRESENSI_COUNT_DESTINATION": str(copy),
        "PRESENSI_COUNT_SIZE_LIMIT": str(_SQLITE_SNAPSHOT_LIMIT_BYTES),
    }
    result = subprocess.run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _WINDOWS_COPY_QUEUE,
        ],
        env=env,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        reason = {
            21: "private copy permissions",
            22: "exclusive source access",
            23: "source inventory changed",
            24: "copy size limit",
            25: "copy write",
        }.get(result.returncode, "Windows copy process")
        raise ValueError(f"A stable queue snapshot could not be made: {reason}.")


def _count_queue_copy(db: Path) -> tuple[int, int]:
    # This opens only the disposable copy. Write mode permits SQLite to
    # recover the copy if it has a hot rollback journal, never the source.
    target_uri = f"{db.as_uri()}?mode=rw"
    with closing(sqlite3.connect(target_uri, uri=True, timeout=2)) as conn:
        deadline = time.monotonic() + 5
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 5000)
        conn.execute("PRAGMA trusted_schema=OFF")
        # Reading sqlite_schema opens the disposable copy and lets older SQLite
        # releases recover its WAL before enabling query-only mode.
        kind = conn.execute(
            "SELECT type FROM sqlite_schema WHERE name = 'edge_event_outbox'"
        ).fetchone()
        if kind != ("table",):
            raise ValueError("Unrecognized queue schema.")
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            """SELECT
                coalesce(sum(status COLLATE BINARY = 'pending'), 0),
                coalesce(sum(status COLLATE BINARY = 'dead_letter'), 0),
                count(*)
            FROM edge_event_outbox"""
        ).fetchone()
        if (
            rows is None
            or any(type(item) is not int or item < 0 for item in rows)
            or rows[0] + rows[1] != rows[2]
        ):
            raise ValueError("Unknown queue statuses.")
        return int(rows[0]), int(rows[1])


def _snapshot_queue(
    files: tuple[Path, ...], private_root: Path, *, diagnose: bool = False
) -> QueueSnapshot | None:
    names = {_SQLITE_QUEUE_NAME + suffix for suffix in ("", "-wal", "-shm", "-journal")}
    source = tuple(sorted(path for path in files if path.name in names))
    if not source:
        # The caller verified empty/absent queue inventory under setup locks.
        return QueueSnapshot(0, 0, hashlib.sha256(b"").hexdigest())
    if _SQLITE_QUEUE_NAME not in {path.name for path in source}:
        return None
    try:
        for path in source:
            _ordinary_path(path)
        with tempfile.TemporaryDirectory(
            prefix=".queue-count-", dir=private_root
        ) as temp:
            copy = Path(temp)
            _windows_copy_queue(source, copy)
            digest = hashlib.sha256()
            for path in source:
                digest.update(path.name.encode("ascii") + b"\x00")
                with (copy / path.name).open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
            # The copied WAL index is transient. Rebuild it only in the
            # disposable copy using the actual preserved WAL, if any.
            (copy / f"{_SQLITE_QUEUE_NAME}-shm").unlink(missing_ok=True)
            pending, dead_letter = _count_queue_copy(copy / _SQLITE_QUEUE_NAME)
            return QueueSnapshot(pending, dead_letter, digest.hexdigest())
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError) as exc:
        if diagnose:
            raise ValueError(
                f"Queue snapshot diagnostic: {type(exc).__name__}"
            ) from exc
        return None


def _review_replacement_outbox(
    files: tuple[Path, ...], private_root: Path
) -> QueueSnapshot | None:
    _verify_windows_outbox_idle(files)
    snapshot = _snapshot_queue(files, private_root)
    if snapshot is None:
        print(
            "Queue counts unavailable; assume old events may still exist.",
            flush=True,
        )
        expected = "ARCHIVE ANYWAY"
    else:
        print(
            f"Old queue: {snapshot.pending} pending, "
            f"{snapshot.dead_letter} dead-letter.",
            flush=True,
        )
        expected = "ARCHIVE"
    print(
        "To send old events first, cancel and reconcile with the old binding. "
        "An archived queue is not replayed by the replacement device.",
        flush=True,
    )
    try:
        confirmation = input(f"Type {expected} to proceed, or press Enter to cancel: ")
    except EOFError as exc:
        raise ValueError("Interactive archive confirmation was not received.") from exc
    if confirmation != expected:
        raise ValueError("Replacement cancelled; no queue was archived.")
    return snapshot


def _replacement_preflight(
    *,
    current: dict[str, Any],
    bundle: dict[str, Any],
    config_path: Path,
    token_path: Path,
    state_dir: Path,
    expected_old_id: str,
    expected_origin: str,
    local_appdata: Path,
    local_kind: str | None = None,
) -> tuple[Path, ...]:
    try:
        old_id = str(uuid.UUID(expected_old_id))
    except ValueError as exc:
        raise ValueError("Type the full old device UUID.") from exc
    if old_id != expected_old_id or old_id != _bound_device(current):
        raise ValueError("Typed UUID does not match the current device binding.")
    if bundle["device_id"] == old_id:
        raise ValueError("Replacement requires a new device UUID, not token rotation.")
    if current.get("mode") != "AI_EDGE" or bundle["deployment_profile"] != "AI_EDGE":
        raise ValueError("Replacement is limited to an installed Windows AI Edge.")
    api = current.get("api")
    approved = _core_origin(expected_origin)
    if local_kind not in (None, "docker", "native"):
        raise ValueError("Unknown replacement installation kind.")
    approved_local = (
        local_kind is not None
        and approved is not None
        and approved[0:2] == ("http", "127.0.0.1")
        and 1024 <= approved[2] <= 65535
    )
    if (
        not isinstance(api, dict)
        or approved is None
        or not (approved_local if local_kind else approved[0] == "https")
        or approved != _core_origin(api.get("base_url"))
        or approved != _core_origin(bundle["core_api_url"])
    ):
        raise ValueError(
            "Current and replacement device must use the approved loopback Core."
            if local_kind
            else "Current and replacement device must use the approved HTTPS Core."
        )
    allowed_root = local_appdata / "Presensi"
    if not local_appdata.is_absolute() or local_appdata.drive.startswith("\\"):
        raise ValueError(
            "Replacement requires a local Windows application-data directory."
        )
    expected_config = ROOT / "apps" / "edge-agent" / "config" / "edge-agent.yaml"
    state_name = "state"
    if local_kind == "docker":
        key = hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:16]
        allowed_root = local_appdata / "PresensiLocalDev" / key
        expected_config = allowed_root / "edge-agent.yaml"
    elif local_kind == "native":
        key = hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()[:20]
        allowed_root = local_appdata / "PresensiNativeEdge" / key
        expected_config = allowed_root / "edge-agent.yaml"
        state_name = "camera-state"
    expected_queue = allowed_root / state_name / "edge-events.sqlite3"
    if (
        config_path != expected_config
        or token_path != allowed_root / "device.token"
        or state_dir != expected_queue.parent
        or not isinstance(api.get("token_file"), str)
        or Path(api["token_file"]) != token_path
        or _configured_outbox(current, config_path) != expected_queue
    ):
        raise ValueError(
            "Replacement refuses custom queue, config or credential paths."
        )
    _ordinary_directory_chain(config_path.parent)
    _ordinary_directory_chain(allowed_root)
    _ordinary_path(config_path)
    _ordinary_path(token_path)
    try:
        _ordinary_path(state_dir, directory=True)
    except FileNotFoundError:
        return ()
    names = {
        expected_queue.name + suffix for suffix in ("", "-wal", "-shm", "-journal")
    }
    # This file is produced by the running agent next to the SQLite outbox.
    # Preserve only the verified old device's cache with its queue.
    names.add(f"managed-config-{old_id}.json")
    files = tuple(sorted(state_dir.iterdir()))
    for path in files:
        if path.name not in names:
            raise ValueError(
                "State directory contains other data; nothing was archived."
            )
        _ordinary_path(path)
    return files


def _archive_queue(state_dir: Path, files: tuple[Path, ...], destination: Path) -> None:
    _verify_windows_outbox_idle(files)
    # This is a same-directory atomic rename of the complete SQLite group,
    # not a copy/delete of individual database and WAL files.
    actual: tuple[Path, ...] = ()
    if os.path.lexists(state_dir):
        _ordinary_directory_chain(state_dir)
        actual = tuple(sorted(state_dir.iterdir()))
    if actual != files:
        raise ValueError("Old queue files changed; stop the agent before retrying.")
    if not files:
        return
    for path in files:
        _ordinary_path(path)
    if os.path.lexists(destination):
        raise ValueError("Replacement archive already exists; no files were moved.")
    state_dir.rename(destination)
    _sync_parent(destination)


def _build_config(
    bundle: dict[str, Any],
    current: dict[str, Any],
    same_binding: bool,
    token_path: Path,
    outbox_path: Path,
    *,
    local_preview_web_port: int | None = None,
) -> bytes:
    profile = bundle["deployment_profile"]
    template_path = CONFIG_TEMPLATES[profile]
    try:
        config = yaml.safe_load(template_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(
            "Could not load the checked-in edge-agent config template."
        ) from exc
    if not isinstance(config, dict):
        raise ValueError("The edge-agent config template is invalid.")

    config["mode"] = profile
    config["device_id"] = bundle["device_id"]
    api = config.setdefault("api", {})
    api["base_url"] = bundle["core_api_url"]
    api["token_file"] = str(token_path.resolve())
    runtime = config.setdefault("runtime", {})
    runtime["outbox_path"] = str(outbox_path)

    camera = config.setdefault("camera", {})
    camera["backend"] = "auto" if os.name == "nt" else "v4l2"
    if os.name == "nt" and local_preview_web_port is not None and not same_binding:
        # DirectShow worked in the Windows local-device commissioning check.
        camera["backend"] = "dshow"
    if same_binding:
        current_camera = current.get("camera", {})
        if not isinstance(current_camera, dict):
            raise ValueError("The existing camera config is invalid.")
        camera.update(current_camera)

    if profile == "AI_EDGE":
        models = config.setdefault("models", {})
        models["yunet_path"] = str(
            (
                ROOT / "models" / "weights" / "face_detection_yunet_2023mar.onnx"
            ).resolve()
        )
        models["sface_path"] = str(
            (
                ROOT / "models" / "weights" / "face_recognition_sface_2021dec.onnx"
            ).resolve()
        )
        requested_model_version = bundle.get("model_version")
        if requested_model_version:
            if (
                not isinstance(requested_model_version, str)
                or len(requested_model_version) > 128
            ):
                raise ValueError("model_version in the setup bundle is invalid.")
            models["version"] = requested_model_version
    else:
        central_ai = config.setdefault("central_ai", {})
        central_ai["base_url"] = bundle["central_ai_url"]
        central_ai["token_file"] = str(token_path.resolve())

    if local_preview_web_port is not None:
        preview = config.setdefault("preview", {})
        preview["allowed_origins"] = [
            f"http://127.0.0.1:{local_preview_web_port}",
            f"http://localhost:{local_preview_web_port}",
        ]

    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True).encode("utf-8")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _verify_local_replacement_credential(bundle: dict[str, Any]) -> None:
    origin = _core_origin(bundle["core_api_url"])
    if origin is None or origin[:2] != ("http", "127.0.0.1"):
        raise ValueError("Local replacement requires loopback Core.")
    device = bundle["device_id"]
    request = Request(
        f"http://127.0.0.1:{origin[2]}/api/v1/devices/{device}/device-status",
        headers={"Authorization": f"Bearer {bundle['token']}", "X-Device-ID": device},
    )
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=15) as response:
            status = json.loads(response.read(65536))
        if (
            not isinstance(status, dict)
            or status.get("device_id") != device
            or status.get("deployment_profile") != "AI_EDGE"
        ):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError(
            "New credential was not verified with the local Core; old state retained."
        ) from None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply a one-time Presensi device setup bundle."
    )
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--recover-only", action="store_true")
    parser.add_argument("--replace-token", action="store_true")
    parser.add_argument("--replace-revoked-device", metavar="TYPED_OLD_UUID")
    parser.add_argument("--expected-old-core-origin")
    parser.add_argument("--review-replacement-queue", action="store_true")
    parser.add_argument("--local-preview-web-port", type=int)
    parser.add_argument("--local-replacement-kind", choices=("docker", "native"))
    args = parser.parse_args()

    if not args.recover_only and (args.bundle is None or args.state_dir is None):
        parser.error("--bundle and --state-dir are required for activation.")
    if (args.replace_revoked_device is None) != (args.expected_old_core_origin is None):
        parser.error(
            "Replacement requires both the typed old UUID and Core HTTPS origin."
        )
    if args.review_replacement_queue and args.replace_revoked_device is None:
        parser.error("Queue review requires explicit Windows device replacement.")
    if args.local_replacement_kind and (
        not args.replace_revoked_device
        or args.local_preview_web_port is None
        or not args.review_replacement_queue
    ):
        parser.error(
            "Local replacement requires explicit archive review and preview port."
        )
    if args.replace_revoked_device is not None and (
        sys.platform != "win32"
        or args.recover_only
        or not args.replace_token
        or (args.local_preview_web_port is not None and not args.local_replacement_kind)
    ):
        parser.error("Replacement is available only during Windows AI Edge setup.")
    try:
        if args.config.name not in {"edge-agent.yaml", "stb-gateway.yaml"}:
            raise ValueError(
                "Use the installed edge-agent.yaml or stb-gateway.yaml config name."
            )
        if args.replace_revoked_device is not None:
            _ordinary_directory_chain(args.config.parent)
            _ordinary_path(args.config)
            _ordinary_directory_chain(args.token_file.parent)
            _ordinary_path(args.token_file)
        config_path = args.config.expanduser().resolve()
        token_path = args.token_file.expanduser().resolve()
        if config_path == token_path:
            raise ValueError("Config and token must use different files.")
        with _setup_lock(config_path), _setup_lock(token_path):
            if args.replace_revoked_device is not None and os.path.lexists(
                _journal_path(config_path)
            ):
                raise ValueError(
                    "Recover the interrupted setup before replacing a device."
                )
            recovered = _recover_files(config_path, token_path)
            if recovered is not None:
                print(f"Setup recovery: {recovered}.")
            if args.recover_only:
                return 0
            bundle = _read_bundle(args.bundle.expanduser().resolve())
            profile = bundle["deployment_profile"]
            if args.local_preview_web_port is not None and (
                profile != "AI_EDGE"
                or not 1024 <= args.local_preview_web_port <= 65535
                or not bundle["core_api_url"].startswith("http://127.0.0.1:")
            ):
                raise ValueError(
                    "Local preview port requires a loopback AI_EDGE setup."
                )
            expected_config_name = (
                "edge-agent.yaml" if profile == "AI_EDGE" else "stb-gateway.yaml"
            )
            if args.config.name != expected_config_name:
                raise ValueError(
                    f"{profile} setup expects config file {expected_config_name}."
                )
            state_dir = args.state_dir.expanduser().resolve()
            previous_config = _read_if_present(config_path)
            current = _existing_config(previous_config)
            files: tuple[Path, ...] = ()
            if args.replace_revoked_device is not None:
                files = _replacement_preflight(
                    current=current,
                    bundle=bundle,
                    config_path=config_path,
                    token_path=token_path,
                    state_dir=state_dir,
                    expected_old_id=args.replace_revoked_device,
                    expected_origin=args.expected_old_core_origin,
                    local_appdata=Path(os.environ.get("LOCALAPPDATA", ".")),
                    local_kind=args.local_replacement_kind,
                )
                if args.local_replacement_kind:
                    _verify_local_replacement_credential(bundle)
                outbox_path = state_dir / "edge-events.sqlite3"
                same_binding = False
            else:
                outbox_path, same_binding = _setup_outbox(
                    bundle, current, config_path, state_dir
                )
            config_bytes = _build_config(
                bundle,
                current,
                same_binding,
                token_path,
                outbox_path,
                local_preview_web_port=args.local_preview_web_port,
            )
            token_bytes = _token_update(
                token_path, bundle["token"], replace=args.replace_token
            )
            if args.replace_revoked_device is None:
                state_dir.mkdir(parents=True, exist_ok=True)
            elif token_bytes is None:
                raise ValueError(
                    "Replacement requires a newly issued device credential."
                )
            reviewed = (
                _review_replacement_outbox(files, token_path.parent)
                if args.review_replacement_queue
                else None
            )
            _apply_files(
                config_path,
                config_bytes,
                previous_config,
                token_path,
                token_bytes,
                replace_queue=(
                    files if args.replace_revoked_device is not None else None
                ),
                reviewed_queue=reviewed,
                replacement_state_name=(
                    "camera-state"
                    if args.local_replacement_kind == "native"
                    else "state"
                ),
            )
    except (FileExistsError, OSError, ValueError) as exc:
        print(f"Device setup failed: {exc}", file=sys.stderr)
        return 2

    print(
        f"Configured device {bundle['device_id']} for {bundle['deployment_profile']}."
    )
    print(f"Core API: {bundle['core_api_url']}")
    if profile == "STB_GATEWAY":
        print(f"Central AI: {bundle['central_ai_url']}")
    if profile == "AI_EDGE":
        print(
            "AI_EDGE still requires local YuNet/SFace files and calibrated "
            "recognition thresholds."
        )
    print(
        "The setup bundle contains a device secret. Remove it from Downloads "
        "after setup."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
