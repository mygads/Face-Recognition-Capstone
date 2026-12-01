from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest import CaptureFixture, MonkeyPatch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "start-local.py"
SPEC = importlib.util.spec_from_file_location("presensi_start_local", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
start_local = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(start_local)


class InteractiveInput:
    def isatty(self) -> bool:
        return True


def test_first_start_prompts_and_persists_central_profile(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_example = tmp_path / ".env.example"
    env_example.write_text("POSTGRES_PASSWORD=\n", encoding="utf-8")
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local, "ENV_EXAMPLE", env_example)
    monkeypatch.setattr(start_local.sys, "stdin", InteractiveInput())
    monkeypatch.setattr("builtins.input", lambda _prompt: "2")

    assert start_local.choose_local_ai_profile(None) == "central"
    assert "POSTGRES_PASSWORD=\n" in env_file.read_text(encoding="utf-8")
    assert start_local.read_local_ai_profile() == "central"


def test_explicit_edge_profile_overwrites_saved_choice(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_PASSWORD=local-secret\nPRESENSI_LOCAL_AI_PROFILE=central\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)

    assert start_local.choose_local_ai_profile("edge") == "edge"
    saved_env = env_file.read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD=local-secret" in saved_env
    assert "PRESENSI_LOCAL_AI_PROFILE=edge" in saved_env
    assert "PRESENSI_LOCAL_AI_PROFILE=central" not in saved_env


def test_first_start_can_download_models_and_configures_central_paths(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_example = tmp_path / ".env.example"
    env_example.write_text(
        "PRESENSI_AI_YUNET_MODEL_PATH=\n"
        "PRESENSI_AI_SFACE_MODEL_PATH=\n"
        "PRESENSI_AI_MODEL_VERSION=\n"
        "PRESENSI_AI_MIN_TOP1_SIMILARITY=\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local, "ENV_EXAMPLE", env_example)
    monkeypatch.setattr(start_local, "local_models_are_verified", lambda: False)
    monkeypatch.setattr(start_local, "download_local_models", lambda: True)
    monkeypatch.setattr(start_local.sys, "stdin", InteractiveInput())
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")

    assert start_local.setup_local_models("central", None) is True
    saved_env = env_file.read_text(encoding="utf-8")
    assert "PRESENSI_LOCAL_MODEL_SETUP=downloaded" in saved_env
    assert (
        "PRESENSI_AI_YUNET_MODEL_PATH=/models/face_detection_yunet_2023mar.onnx"
        in saved_env
    )
    assert (
        "PRESENSI_AI_SFACE_MODEL_PATH=/models/face_recognition_sface_2021dec.onnx"
        in saved_env
    )
    assert "PRESENSI_AI_MODEL_VERSION=opencv-zoo-sface-2021dec" in saved_env
    assert "PRESENSI_AI_MIN_TOP1_SIMILARITY=" in saved_env


def test_skipping_model_download_is_persisted(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_example = tmp_path / ".env.example"
    env_example.write_text("PRESENSI_LOCAL_MODEL_SETUP=\n", encoding="utf-8")
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local, "ENV_EXAMPLE", env_example)
    monkeypatch.setattr(start_local, "local_models_are_verified", lambda: False)
    assert start_local.setup_local_models("edge", "skip") is False
    assert start_local.read_local_env_setting("PRESENSI_LOCAL_MODEL_SETUP") == "skipped"


@pytest.mark.parametrize("windows", [False, True])
def test_start_local_passes_project_and_prints_matching_stop_command(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture[str], windows: bool
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        start_local, "os", SimpleNamespace(name="nt" if windows else "posix")
    )
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "choose_local_ai_profile", lambda profile: profile)
    monkeypatch.setattr(start_local, "setup_local_models", lambda *_args: False)
    monkeypatch.setattr(start_local, "ensure_web_dependencies", lambda: True)
    monkeypatch.setattr(start_local, "run", lambda command: calls.append(command) or 0)
    monkeypatch.setattr(
        "sys.argv",
        [
            "scripts/start-local.py",
            "--profile",
            "central",
            "--compose-project",
            "lab-pilot",
        ],
    )

    assert start_local.main() == 0
    assert calls[0][1:] == [
        "scripts/dev.py",
        "dev-up",
        "--compose-project",
        "lab-pilot",
        "--central",
    ]
    assert calls[1] == start_local.npm_command("--prefix", "apps/web", "run", "dev")
    launcher = "py -3" if windows else "python3"
    output = capsys.readouterr().out
    assert f"{launcher} scripts/dev.py dev-down --compose-project lab-pilot" in output
    assert "only after it reports ready" in output


def test_start_local_bad_project_stops_before_host_checks(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        start_local.shutil, "which", lambda _name: pytest.fail("checked")
    )
    monkeypatch.setattr(
        "sys.argv", ["scripts/start-local.py", "--compose-project", "../bad"]
    )

    with pytest.raises(SystemExit, match="2"):
        start_local.main()


def test_start_local_failed_up_prints_named_cleanup(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "choose_local_ai_profile", lambda _profile: "edge")
    monkeypatch.setattr(start_local, "setup_local_models", lambda *_args: False)
    monkeypatch.setattr(start_local, "run", lambda _command: 1)
    monkeypatch.setattr(
        "sys.argv", ["scripts/start-local.py", "--compose-project=lab-pilot"]
    )

    assert start_local.main() == 1
    assert (
        "scripts/dev.py dev-down --compose-project lab-pilot" in capsys.readouterr().out
    )


@pytest.mark.parametrize("preexisting", [False, True])
def test_failed_replacement_never_publishes_partial_env(
    monkeypatch: MonkeyPatch, tmp_path: Path, preexisting: bool
) -> None:
    env_file = tmp_path / ".env"
    example = tmp_path / ".env.example"
    original = b"PRESENSI_LOCAL_AI_PROFILE=central\r\nKEEP=tail"
    example.write_bytes(original)
    if preexisting:
        env_file.write_bytes(original)
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local, "ENV_EXAMPLE", example)

    def interrupted(staged: Path, target: Path) -> Path:
        assert target == env_file
        assert staged.read_bytes() == b"PRESENSI_LOCAL_AI_PROFILE=edge\r\nKEEP=tail"
        raise OSError("synthetic interrupted replace")

    with monkeypatch.context() as interrupted_write:
        interrupted_write.setattr(Path, "replace", interrupted)
        with pytest.raises(OSError, match="synthetic interrupted replace"):
            start_local.choose_local_ai_profile("edge")

    assert env_file.exists() is preexisting
    if preexisting:
        assert env_file.read_bytes() == original
    assert example.read_bytes() == original
    assert not list(tmp_path.glob(".env.presensi-*"))

    assert start_local.choose_local_ai_profile("edge") == "edge"
    assert env_file.read_bytes() == b"PRESENSI_LOCAL_AI_PROFILE=edge\r\nKEEP=tail"


def test_same_profile_retry_does_not_replace_env(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    original = b"# managed by operator\r\nPRESENSI_LOCAL_AI_PROFILE=edge\r\nKEEP=tail"
    env_file.write_bytes(original)
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(Path, "replace", lambda *_: pytest.fail("replaced on retry"))

    assert start_local.choose_local_ai_profile("edge") == "edge"
    assert env_file.read_bytes() == original


def test_existing_env_link_and_referent_mode_survive_update(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    backing_file = tmp_path / "local-config"
    backing_file.write_bytes(b"KEEP=tail\r\n# final comment")
    backing_file.chmod(0o640)
    try:
        env_file.symlink_to(backing_file)
    except OSError:
        pytest.skip("creating local symlinks is not permitted")
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)

    assert start_local.choose_local_ai_profile("edge") == "edge"
    assert env_file.is_symlink()
    assert (
        backing_file.read_bytes()
        == b"KEEP=tail\r\n# final comment\r\nPRESENSI_LOCAL_AI_PROFILE=edge\r\n"
    )
    if start_local.os.name != "nt":
        assert backing_file.stat().st_mode & 0o777 == 0o640


def test_dotenv_storage_failure_stops_before_docker(
    monkeypatch: MonkeyPatch, tmp_path: Path, capsys: CaptureFixture[str]
) -> None:
    env_file = tmp_path / ".env"
    original = b"PRESENSI_LOCAL_AI_PROFILE=central\n"
    env_file.write_bytes(original)
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "run", lambda *_: pytest.fail("started a service"))
    monkeypatch.setattr("sys.argv", ["scripts/start-local.py", "--edge"])

    def failed_flush(_fd: int) -> None:
        raise OSError("synthetic storage failure")

    monkeypatch.setattr(start_local.os, "fsync", failed_flush)
    assert start_local.main() == 2
    assert "synthetic storage failure" in capsys.readouterr().err
    assert env_file.read_bytes() == original
    assert not list(tmp_path.glob(".env.presensi-*"))


def test_restart_respects_last_profile_in_operator_env(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_bytes(
        b"PRESENSI_LOCAL_AI_PROFILE=central\r\nPRESENSI_LOCAL_AI_PROFILE=edge\r\n"
    )
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    assert start_local.choose_local_ai_profile(None) == "edge"


def test_profile_switch_updates_effective_entry_without_touching_other_lines(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    prefix = b"PRESENSI_LOCAL_AI_PROFILE=edge\r\n# retained\r\nOTHER=kept\r\n"
    env_file.write_bytes(prefix + b"PRESENSI_LOCAL_AI_PROFILE=central")
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    assert start_local.choose_local_ai_profile("edge") == "edge"
    assert env_file.read_bytes() == prefix + b"PRESENSI_LOCAL_AI_PROFILE=edge"


def test_restart_rejects_nonfile_env_before_read(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(start_local, "ENV_FILE", tmp_path)
    with pytest.raises(ValueError, match="regular local file"):
        start_local.choose_local_ai_profile(None)


@pytest.mark.parametrize("interrupted", [False, True])
def test_vite_exit_preserves_status_and_reports_backend_state(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture[str], interrupted: bool
) -> None:
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "choose_local_ai_profile", lambda _profile: "edge")
    monkeypatch.setattr(start_local, "setup_local_models", lambda *_args: False)
    monkeypatch.setattr(start_local, "ensure_web_dependencies", lambda: True)
    monkeypatch.setattr(
        "sys.argv", ["start-local.py", "--compose-project", "synthetic-qa"]
    )

    def run(command: list[str]) -> int:
        if "scripts/dev.py" in command:
            return 0
        if interrupted:
            raise KeyboardInterrupt
        return 19

    monkeypatch.setattr(start_local, "run", run)

    assert start_local.main() == (0 if interrupted else 19)
    result = capsys.readouterr()
    assert "only after it reports ready" in result.out
    assert "http://127.0.0.1:5173" not in result.out
    if interrupted:
        assert "Vite stopped. PostgreSQL and API remain running." in result.out
        assert not result.err
    else:
        assert "Vite exited with an error" in result.err
        assert "dev-down --compose-project synthetic-qa" in result.err


@pytest.mark.parametrize(
    ("node", "npm", "accepted"),
    [
        ("v22.22.1", "10.0.0", False),
        ("v22.22.2", "10.0.0", True),
        ("v24.14.0", "10.0.0", False),
        ("v24.15.0", "10.0.0", True),
        ("v25.0.0", "10.0.0", False),
        ("v26.0.0", "10.0.0", True),
        ("v26.0.0", "9.9.9", False),
    ],
)
def test_manifest_tool_boundaries(
    monkeypatch: MonkeyPatch, tmp_path: Path, node: str, npm: str, accepted: bool
) -> None:
    (tmp_path / "package.json").write_text(
        '{"engines":{"node":"^22.22.2 || ^24.15.0 || >=26.0.0","npm":">=10"}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(start_local, "WEB_ROOT", tmp_path)

    def probe(command: list[str], **kwargs: object) -> SimpleNamespace:
        assert kwargs["timeout"] == 10
        assert command in (["node", "--version"], start_local.npm_command("--version"))
        return SimpleNamespace(stdout=node if command[0] == "node" else npm)

    monkeypatch.setattr(start_local.subprocess, "run", probe)
    if accepted:
        start_local.validate_web_tools()
    else:
        with pytest.raises(ValueError, match="does not meet"):
            start_local.validate_web_tools()


def test_unusable_node_preflight_does_not_touch_env_or_compose(
    monkeypatch: MonkeyPatch, tmp_path: Path, capsys: CaptureFixture[str]
) -> None:
    env_file = tmp_path / ".env"
    (tmp_path / "package.json").write_text(
        '{"engines":{"node":"^22.22.2","npm":">=10"}}', encoding="utf-8"
    )
    monkeypatch.setattr(start_local, "WEB_ROOT", tmp_path)
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr("sys.argv", ["start-local.py", "--edge"])
    monkeypatch.setattr(start_local, "run", lambda *_args: pytest.fail("startup ran"))
    monkeypatch.setattr(
        start_local.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(stdout="v22.0.0"),
    )
    assert start_local.main() == 2
    assert not env_file.exists()
    assert "node v22.0.0 does not meet ^22.22.2" in capsys.readouterr().err


def test_engine_check_does_not_ignore_unsupported_alternative() -> None:
    with pytest.raises(ValueError, match="Unsupported engine range"):
        start_local.engine_accepts((24, 15, 0), ">=24.0.0 || unsupported")


@pytest.mark.parametrize(
    ("failure_phase", "exit_code", "message"),
    [
        ("install", 1, "Could not prepare web dependencies"),
        ("vite", 1, "Could not start Vite"),
        ("interrupt", 130, "Web dependency installation interrupted."),
    ],
)
def test_web_setup_failure_reports_stopping_same_compose_project(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
    failure_phase: str,
    exit_code: int,
    message: str,
) -> None:
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "choose_local_ai_profile", lambda _profile: "edge")
    monkeypatch.setattr(start_local, "setup_local_models", lambda *_args: False)
    monkeypatch.setattr(
        "sys.argv", ["start-local.py", "--compose-project", "synthetic-qa"]
    )

    calls: list[list[str]] = []

    def run(command: list[str]) -> int:
        calls.append(command)
        if "scripts/dev.py" in command:
            return 0
        raise PermissionError("synthetic process error")

    def dependencies() -> bool:
        if failure_phase == "interrupt":
            raise KeyboardInterrupt
        if failure_phase == "install":
            raise FileNotFoundError("synthetic unavailable npm")
        return True

    monkeypatch.setattr(start_local, "run", run)
    monkeypatch.setattr(start_local, "ensure_web_dependencies", dependencies)

    assert start_local.main() == exit_code
    assert len(calls) == (2 if failure_phase == "vite" else 1)
    stderr = capsys.readouterr().err
    assert message in stderr
    assert "PostgreSQL and API may still be running" in stderr
    assert "dev-down --compose-project synthetic-qa" in stderr
    assert "synthetic" not in stderr.replace("synthetic-qa", "")


@pytest.mark.parametrize("existing", [None, "already-set-local-value"])
def test_windows_opt_in_bootstrap_password_is_saved_without_echo(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    capsys: CaptureFixture[str],
    existing: str | None,
) -> None:
    env_file = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text("KEEP=value\n", encoding="utf-8")
    if existing:
        env_file.write_text(
            f"PRESENSI_BOOTSTRAP_PASSWORD={existing}\n", encoding="utf-8"
        )
    monkeypatch.setattr(start_local, "ENV_FILE", env_file)
    monkeypatch.setattr(start_local, "ENV_EXAMPLE", example)
    generated = "synthetic-distinct-generated-password"
    monkeypatch.setattr(start_local.secrets, "token_urlsafe", lambda _length: generated)

    start_local.ensure_windows_bootstrap_password()

    expected = existing or generated
    assert f"PRESENSI_BOOTSTRAP_PASSWORD={expected}" in env_file.read_text()
    output = capsys.readouterr().out
    assert "PRESENSI_BOOTSTRAP_PASSWORD" in output
    assert expected not in output


def test_windows_opt_in_applies_same_custom_ports_to_vite_and_installer(
    monkeypatch: MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        start_local,
        "os",
        SimpleNamespace(name="nt", environ={"API_PORT": "55181"}),
    )
    monkeypatch.setattr(start_local, "read_local_env_setting", lambda _: None)
    monkeypatch.setattr(
        start_local, "local_edge_project_name", lambda: "isolated-local"
    )
    monkeypatch.setattr(start_local.shutil, "which", lambda name: name)
    monkeypatch.setattr(start_local, "validate_web_tools", lambda: None)
    monkeypatch.setattr(start_local, "require_local_windows_docker", lambda _: None)
    monkeypatch.setattr(start_local, "choose_local_ai_profile", lambda profile: profile)
    monkeypatch.setattr(start_local, "ensure_windows_bootstrap_password", lambda: None)
    monkeypatch.setattr(start_local, "setup_local_models", lambda *_args: False)
    monkeypatch.setattr(start_local, "ensure_web_dependencies", lambda: True)
    monkeypatch.setattr(
        start_local,
        "run",
        lambda command, *, env=None: calls.append((command, env)) or 0,
    )
    monkeypatch.setattr(
        start_local,
        "open_windows_edge_setup",
        lambda api, web: calls.append(("installer", api, web)),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["scripts/start-local.py", "--windows-edge-setup", "--web-port", "55182"],
    )

    assert start_local.main() == 0
    assert calls[0] == (
        [
            start_local.sys.executable,
            "scripts/dev.py",
            "dev-up",
            "--compose-project",
            "isolated-local",
        ],
        {
            "API_PORT": "55181",
            "API_PROXY_TARGET": "http://127.0.0.1:55181",
            "PRESENSI_LOCAL_AI_PROFILE": "edge",
        },
    )
    assert calls[1] == ("installer", 55181, 55182)
    assert calls[2][0] == start_local.npm_command(
        "--prefix", "apps/web", "run", "dev", "--", "--port", "55182"
    )
