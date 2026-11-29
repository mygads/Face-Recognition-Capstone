from __future__ import annotations

import argparse
import ipaddress
import json
import os
import stat
import sys
import tempfile
import uuid
from contextlib import suppress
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
    parsed = urlsplit(value.strip())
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


def _apply_files(
    config_path: Path,
    config_bytes: bytes,
    previous_config: bytes | None,
    token_path: Path,
    token_bytes: bytes | None,
) -> None:
    """Stage all writes before changing live files; promote the token last."""
    staged: list[Path] = []

    def stage(path: Path, data: bytes, *, mode: int | None = None) -> Path:
        file = _stage_file(path, data, mode=mode)
        staged.append(file)
        return file

    try:
        config_mode = (
            stat.S_IMODE(config_path.stat().st_mode)
            if previous_config is not None and os.name != "nt"
            else None
        )
        new_config = (
            stage(config_path, config_bytes, mode=config_mode)
            if config_bytes != previous_config
            else None
        )
        new_token = stage(token_path, token_bytes) if token_bytes is not None else None
        backup = (
            stage(config_path, previous_config, mode=config_mode)
            if new_config is not None
            and new_token is not None
            and previous_config is not None
            else None
        )
        if new_config is not None:
            os.replace(new_config, config_path)
        if new_token is not None:
            try:
                os.replace(new_token, token_path)
            except OSError:
                try:
                    if backup is not None:
                        os.replace(backup, config_path)
                    elif new_config is not None:
                        config_path.unlink()
                except OSError as rollback_error:
                    if backup is not None:
                        staged.remove(backup)
                        recovery = f" Previous config retained at {backup}."
                    else:
                        recovery = " Remove the new config before retrying."
                    raise OSError(
                        f"Could not restore config after token update failed.{recovery}"
                    ) from rollback_error
                raise
    finally:
        for file in staged:
            with suppress(OSError):
                file.unlink()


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


def _setup_outbox(
    bundle: dict[str, Any],
    current: dict[str, Any],
    config_path: Path,
    state_dir: Path,
) -> tuple[Path, bool]:
    expected = state_dir / "edge-events.sqlite3"
    previous = _configured_outbox(current, config_path)
    same_binding = (
        _bound_device(current) == bundle["device_id"]
        and current.get("mode", "AI_EDGE") == bundle["deployment_profile"]
    )
    if same_binding:
        # A same-device setup/rotation must not orphan a configured custom queue.
        try:
            return previous.resolve(), True
        except RuntimeError as exc:
            raise ValueError("The existing outbox path cannot be resolved.") from exc
    if _outbox_exists(previous) or _outbox_exists(expected):
        raise ValueError(
            "Cannot bind this device while an existing event outbox or SQLite sidecar "
            "is present. Stop the old agent, reconcile unsent events with its old "
            "credentials, then archive the old state or use a separate installation. "
            "Do not delete or copy the old outbox into the new device state."
        )
    return expected.resolve(), False


def _build_config(
    bundle: dict[str, Any],
    current: dict[str, Any],
    same_binding: bool,
    token_path: Path,
    outbox_path: Path,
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

    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True).encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply a one-time Presensi device setup bundle."
    )
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--replace-token", action="store_true")
    args = parser.parse_args()

    try:
        bundle = _read_bundle(args.bundle.expanduser().resolve())
        profile = bundle["deployment_profile"]
        expected_config_name = (
            "edge-agent.yaml" if profile == "AI_EDGE" else "stb-gateway.yaml"
        )
        if args.config.name != expected_config_name:
            raise ValueError(
                f"{profile} setup expects config file {expected_config_name}."
            )
        config_path = args.config.expanduser().resolve()
        token_path = args.token_file.expanduser().resolve()
        state_dir = args.state_dir.expanduser().resolve()
        if config_path == token_path:
            raise ValueError("Config and token must use different files.")
        previous_config = _read_if_present(config_path)
        current = _existing_config(previous_config)
        outbox_path, same_binding = _setup_outbox(
            bundle, current, config_path, state_dir
        )
        config_bytes = _build_config(
            bundle, current, same_binding, token_path, outbox_path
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
