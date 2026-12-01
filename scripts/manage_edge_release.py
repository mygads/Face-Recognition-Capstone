"""Opt-in versioned AI Edge launcher; never edits config, token or event outbox."""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    import yaml
    from apply_device_setup import _journal_path, _setup_lock, _stage_file, _sync_parent
except ModuleNotFoundError as error:
    if error.name != "yaml":
        raise
    print(
        "Edge release launcher needs PyYAML in its launcher venv. "
        "Prepare the separate tools venv from docs/windows-lab-pilot.md.",
        file=sys.stderr,
    )
    raise SystemExit(2) from None


def _ref(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ValueError("Pass an exact 40-character lowercase Git commit.")
    return value


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"Invalid metadata: {path.name}.") from exc
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise ValueError(f"Invalid metadata: {path.name}.")
    return value


def _write_json(path: Path, value: dict[str, object]) -> None:
    stage = _stage_file(
        path, (json.dumps(value, sort_keys=True) + "\n").encode(), mode=0o600
    )
    try:
        os.replace(stage, path)
        _sync_parent(path)
    finally:
        stage.unlink(missing_ok=True)


def _selected(root: Path, config: Path) -> tuple[str | None, str | None]:
    try:
        value = _read_json(root / "active.json")
    except FileNotFoundError:
        return None, None
    if set(value) != {"version", "active", "previous", "config"}:
        raise ValueError("Invalid activation pointer.")
    if value["config"] != os.path.normcase(str(config)):
        raise ValueError("This release store is bound to a different shared config.")
    try:
        active = _ref(value["active"])
        previous = _ref(value["previous"]) if value["previous"] is not None else None
    except ValueError as exc:
        raise ValueError("Invalid activation pointer.") from exc
    if previous == active:
        raise ValueError("Invalid activation pointer.")
    return active, previous


def _slot(root: Path, ref: str) -> Path:
    releases = root / "releases"
    target = releases / _ref(ref)
    if target.resolve() != target or releases.resolve() != releases:
        raise ValueError("Release paths cannot be redirected outside their slot.")
    return target


def _python(slot: Path) -> Path:
    env = slot / "venv"
    path = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    cfg = env / "pyvenv.cfg"
    # POSIX venv interpreter is commonly a symlink; verify the venv directory,
    # not the binary's ultimate OS runtime target.
    if (
        env.resolve() != env
        or not path.is_file()
        or cfg.is_symlink()
        or not cfg.is_file()
    ):
        raise ValueError("Release does not have its own prepared virtual environment.")
    system_site_settings = []
    for line in cfg.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip().lower() == "include-system-site-packages":
            system_site_settings.append(value.strip().lower())
    if system_site_settings != ["false"]:
        raise ValueError(
            "Release venv must explicitly disable system site-packages exactly once."
        )
    return path


def _git(source: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(source), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        raise ValueError("Release Git checkout could not be verified.")
    return result.stdout.strip()


def _clean_source(slot: Path, ref: str) -> None:
    repo = slot / "source"
    if repo.resolve() != repo or _git(repo, "rev-parse", "--verify", "HEAD") != ref:
        raise ValueError("Release source does not match its pinned commit.")
    if _git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Release source contains local changes.")


def _installed(root: Path, ref: str) -> Path:
    slot = _slot(root, ref)
    try:
        meta = _read_json(slot / "ready.json")
    except FileNotFoundError as exc:
        raise ValueError(
            "Release is not staged or its preparation did not finish."
        ) from exc
    if meta != {"version": 1, "ref": ref}:
        raise ValueError("Installed release metadata does not match the pinned commit.")
    _clean_source(slot, ref)
    return _python(slot)


def _stage(root: Path, ref: str, source: Path) -> None:
    if not source.is_dir() or not (source / ".git").exists():
        raise ValueError(
            "Stage needs a local Git checkout containing the approved commit."
        )
    slot = _slot(root, ref)
    if slot.exists():
        _installed(root, ref)
        return
    slot.mkdir(parents=True)
    repo = slot / "source"
    try:
        subprocess.run(
            [
                "git",
                "clone",
                "--no-checkout",
                "--no-local",
                "--",
                str(source),
                str(repo),
            ],
            check=True,
            timeout=180,
        )
        subprocess.run(
            ["git", "-C", str(repo), "checkout", "--detach", ref],
            check=True,
            timeout=180,
        )
        _clean_source(slot, ref)
        subprocess.run(
            [sys.executable, "-m", "venv", str(slot / "venv")],
            check=True,
            timeout=180,
        )
        executable = _python(slot)
        # Build isolated wheels from copies: pip's build artifacts must
        # not modify the verified release checkout.
        with tempfile.TemporaryDirectory(dir=slot, prefix="build-") as build:
            build_path = Path(build)
            agent = build_path / "edge-agent"
            core = build_path / "recognition-core"
            shutil.copytree(repo / "apps" / "edge-agent", agent)
            shutil.copytree(repo / "libs" / "recognition-core", core)
            subprocess.run(
                [
                    str(executable),
                    "-I",
                    "-m",
                    "pip",
                    "install",
                    str(agent) + "[camera]",
                    str(core) + "[opencv]",
                ],
                check=True,
                timeout=900,
            )
        subprocess.run(
            [str(executable), "-I", "-B", "-m", "presensi_edge_agent", "--help"],
            check=True,
            timeout=30,
        )
        # CLI help returns before the lazily imported native camera stack.
        try:
            subprocess.run(
                [
                    str(executable),
                    "-I",
                    "-B",
                    "-c",
                    (
                        "import numpy\n"
                        "from cv2 import FaceDetectorYN, FaceRecognizerSF\n"
                        "factories = (FaceDetectorYN.create, FaceRecognizerSF.create)\n"
                        "if not all(callable(f) for f in factories):\n"
                        "    raise RuntimeError('OpenCV face bindings unavailable')\n"
                    ),
                ],
                check=True,
                timeout=30,
            )
        except subprocess.SubprocessError as exc:
            raise ValueError(
                "Release slot could not load NumPy and the OpenCV camera bindings."
            ) from exc
        _clean_source(slot, ref)
        _write_json(slot / "ready.json", {"version": 1, "ref": ref})
    except Exception:
        # Preserve the incomplete slot for inspection. A killed or failed
        # stage never leaves an activatable ready marker or changes selection.
        print(
            "Stage did not complete; leave the active release unchanged.",
            file=sys.stderr,
        )
        raise


def _args(executable: Path, config: Path, action: str) -> list[str]:
    return [
        str(executable),
        "-I",
        "-B",
        "-m",
        "presensi_edge_agent",
        "--config",
        str(config),
        action,
    ]


def _require_config(root: Path, config: Path) -> None:
    if not config.is_file():
        raise ValueError("Pass the existing, shared AI Edge configuration file.")
    try:
        _journal_path(config).lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Interrupted device setup: run config/token recovery first.")
    try:
        data = yaml.safe_load(config.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError("Shared config is not valid YAML.") from exc
    if (
        not isinstance(data, dict)
        or data.get("mode", "AI_EDGE") != "AI_EDGE"
        or os.environ.get("PRESENSI_EDGE_MODE", "AI_EDGE") != "AI_EDGE"
    ):
        raise ValueError("This launcher is only for an AI_EDGE configuration.")

    runtime = data.get("runtime")
    if runtime is not None and not isinstance(runtime, dict):
        raise ValueError("runtime must be a mapping.")
    raw_outbox = runtime.get("outbox_path") if isinstance(runtime, dict) else None
    if raw_outbox is not None and not isinstance(raw_outbox, str):
        raise ValueError("runtime.outbox_path must be a path string.")
    # Match the agent's default and YAML-relative resolution. Do not open the
    # SQLite queue: preflight must not migrate, checkpoint, or move its data.
    try:
        outbox = (
            config.parent
            / Path(raw_outbox or "data/camera-queue/edge-events.sqlite3").expanduser()
        )
        configured_outbox = Path(os.path.abspath(outbox))
        resolved_outbox = outbox.resolve()
    except RuntimeError as exc:
        raise ValueError("Could not resolve runtime.outbox_path.") from exc
    if configured_outbox.is_relative_to(root) or resolved_outbox.is_relative_to(root):
        raise ValueError(
            "Keep runtime.outbox_path outside the release store. "
            "Preserve the existing SQLite/sidecars and resolve the state location "
            "before switching or starting a release."
        )


def _preflight(root: Path, executable: Path, config: Path) -> None:
    _require_config(root, config)
    health = subprocess.run(
        _args(executable, config, "health"),
        capture_output=True,
        text=True,
        check=False,
        timeout=25,
    )
    try:
        data = json.loads(health.stdout)
    except ValueError as exc:
        raise ValueError("Candidate did not return valid health data.") from exc
    if (
        health.returncode != 0
        or not isinstance(data, dict)
        or data.get("service") != "presensi-edge-agent"
        or data.get("profile") != "AI_EDGE"
        or any(
            data.get(field) is not True
            for field in (
                "api_reachable",
                "runtime_ready",
                "device_id_configured",
                "api_token_configured",
            )
        )
    ):
        raise ValueError("Candidate failed preflight; activation was not changed.")
    _require_config(root, config)


# Isolated Python omits the script directory from sys.path. Add only
# the trusted launcher directory long enough to load its lock helper.
_CHILD_BOOTSTRAP = (
    "import pathlib,runpy,sys;"
    "script=sys.argv.pop(1);"
    "sys.path.insert(0,str(pathlib.Path(script).parent));"
    "runpy.run_path(script,run_name='__main__')"
)


def _lease_child(root: Path, config: Path, expected: str) -> int:
    # The same Python process holds this lease and runs the agent. Do not
    # start a grandchild: even SIGKILL/TerminateProcess of the launcher
    # cannot release the lease while the actual agent is still running.
    with _setup_lock(config):
        active, _ = _selected(root, config)
        if active != _ref(expected):
            raise ValueError(
                "Release selection changed before the agent acquired its lease."
            )
        candidate = _installed(root, expected)
        if os.path.normcase(str(candidate)) != os.path.normcase(
            os.path.abspath(sys.executable)
        ):
            raise ValueError(
                "The agent was not started with the selected release interpreter."
            )
        _require_config(root, config)
        helpers = str(Path(__file__).resolve().parent)
        if helpers in sys.path:
            sys.path.remove(helpers)
        sys.argv[:] = ["presensi-edge-agent", "--config", str(config), "run"]
        runpy.run_module("presensi_edge_agent", run_name="__main__", alter_sys=True)
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="New, separate release store"
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Shared AI Edge YAML outside the release store",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    stage = actions.add_parser("stage")
    stage.add_argument("ref")
    stage.add_argument("--source", type=Path, required=True)
    activate = actions.add_parser("activate")
    activate.add_argument("ref")
    rollback = actions.add_parser("rollback")
    rollback.add_argument(
        "--expected-previous",
        metavar="SHA",
        help="Require the stored previous release to match this exact Git commit",
    )
    actions.add_parser("inspect")
    actions.add_parser("run")
    opts = parser.parse_args()
    root, config = opts.root.expanduser().resolve(), opts.config.expanduser().resolve()
    try:
        if config.is_relative_to(root):
            raise ValueError(
                "Keep shared config and device state outside the release directory."
            )
        root.mkdir(parents=True, exist_ok=True)
        with _setup_lock(root / "active.json"):
            active, previous = _selected(root, config)
            if opts.action == "inspect":
                print(json.dumps({"active": active, "previous": previous}))
                return 0
            if opts.action == "stage":
                _stage(root, _ref(opts.ref), opts.source.expanduser().resolve())
                return 0
            if opts.action == "run":
                if active is None:
                    raise ValueError("No active release.")
                executable = _installed(root, active)
                _require_config(root, config)
                # The launcher holds only the pointer lock. The runtime
                # obtains the config lease itself and rereads the pointer.
                return subprocess.run(
                    [
                        str(executable),
                        "-I",
                        "-B",
                        "-c",
                        _CHILD_BOOTSTRAP,
                        str(Path(__file__).resolve()),
                        "--lease-child",
                        str(root),
                        str(config),
                        active,
                    ],
                    check=False,
                ).returncode
            with _setup_lock(config):
                if (
                    opts.action == "rollback"
                    and opts.expected_previous is not None
                    and previous != _ref(opts.expected_previous)
                ):
                    raise ValueError(
                        "Previous release does not match the expected commit."
                    )
                ref = _ref(opts.ref) if opts.action == "activate" else previous
                if ref is None:
                    raise ValueError("No previous release to roll back to.")
                _preflight(root, _installed(root, ref), config)
                if ref != active:
                    _write_json(
                        root / "active.json",
                        {
                            "version": 1,
                            "active": ref,
                            "previous": active,
                            "config": os.path.normcase(str(config)),
                        },
                    )
                print(f"Selected release: {ref}")
                return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Edge release error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--lease-child":
        try:
            raise SystemExit(
                _lease_child(
                    Path(sys.argv[2]).resolve(),
                    Path(sys.argv[3]).resolve(),
                    sys.argv[4],
                )
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Edge release error: {exc}", file=sys.stderr)
            raise SystemExit(2) from None
    raise SystemExit(main())
