from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import stat
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
        if os.name != "nt":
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

    staged_config, staged_token, backup = _staged_paths(config, token, key)
    config_digest = _digest(_read_if_present(config))
    token_digest = _digest(_read_if_present(token))
    if config_digest == meta["new_config"] and token_digest == meta["new_token"]:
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
    meta = {
        "version": 1,
        "id": key,
        "token_path": os.path.normcase(str(token_path)),
        "config_mode": mode,
        "old_config": _digest(previous_config),
        "new_config": _digest(config_bytes),
        "old_token": _digest(previous_token),
        "new_token": _digest(previous_token if token_bytes is None else token_bytes),
    }
    marker = _stage_file(journal, json.dumps(meta).encode("ascii"), mode=0o600)
    try:
        os.replace(marker, journal)
        _sync_parent(journal)
    finally:
        marker.unlink(missing_ok=True)
    try:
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
    except OSError:
        _recover_files(config_path, token_path)
        raise
    _recover_files(config_path, token_path)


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
    parser.add_argument("--local-preview-web-port", type=int)
    args = parser.parse_args()

    if not args.recover_only and (args.bundle is None or args.state_dir is None):
        parser.error("--bundle and --state-dir are required for activation.")
    try:
        if args.config.name not in {"edge-agent.yaml", "stb-gateway.yaml"}:
            raise ValueError(
                "Use the installed edge-agent.yaml or stb-gateway.yaml config name."
            )
        config_path = args.config.expanduser().resolve()
        token_path = args.token_file.expanduser().resolve()
        if config_path == token_path:
            raise ValueError("Config and token must use different files.")
        with _setup_lock(config_path), _setup_lock(token_path):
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
            state_dir.mkdir(parents=True, exist_ok=True)
            _apply_files(
                config_path, config_bytes, previous_config, token_path, token_bytes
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
