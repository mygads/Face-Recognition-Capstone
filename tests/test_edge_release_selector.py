from __future__ import annotations

import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import venv
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "manage_edge_release.py"
A = "a" * 40
B = "b" * 40
C = "c" * 40


def test_stock_python_gets_actionable_launcher_dependency_error() -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert "PyYAML" in result.stderr
    assert "launcher venv" in result.stderr
    assert "Traceback" not in result.stderr


def invoke(root: Path, config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(root),
            "--config",
            str(config),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def state(root: Path) -> dict[str, object]:
    return json.loads((root / "active.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("native_probe_passes", [True, False])
def test_new_stage_gates_ready_marker_on_slot_native_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native_probe_passes: bool
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    launcher = runpy.run_path(str(SCRIPT))
    root = tmp_path / "releases-root"
    root.mkdir()
    source = tmp_path / "source"
    (source / ".git").mkdir(parents=True)
    pointer = root / "active.json"
    before = json.dumps({"version": 1, "active": A, "previous": None})
    pointer.write_text(before, encoding="utf-8")
    slot = root / "releases" / B
    ready = slot / "ready.json"
    slot_python = (
        slot / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    events: list[str] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert not ready.exists()
        stdout = ""
        if argv[:2] == ["git", "clone"]:
            for name in ("apps/edge-agent", "libs/recognition-core"):
                (slot / "source" / name).mkdir(parents=True)
        elif argv[0] == "git":
            if argv[3] == "rev-parse":
                stdout = B + "\n"
        elif argv[1:3] == ["-m", "venv"]:
            slot_python.parent.mkdir(parents=True)
            slot_python.touch()
            (slot / "venv" / "pyvenv.cfg").write_text(
                "include-system-site-packages = false\n", encoding="utf-8"
            )
        else:
            assert argv[0] == str(slot_python)
            if argv[1:4] == ["-I", "-m", "pip"]:
                events.append("install")
            elif argv[1:] == ["-I", "-B", "-m", "presensi_edge_agent", "--help"]:
                events.append("help")
            else:
                assert argv[1:4] == ["-I", "-B", "-c"]
                assert kwargs == {"check": True, "timeout": 30}
                assert "import numpy" in argv[4] and "from cv2 import" in argv[4]
                assert "VideoCapture" not in argv[4]
                events.append("native")
                if not native_probe_passes:
                    raise subprocess.CalledProcessError(1, argv)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    if native_probe_passes:
        launcher["_stage"](root, B, source)
        assert json.loads(ready.read_text(encoding="utf-8")) == {"version": 1, "ref": B}
    else:
        with pytest.raises(ValueError, match="could not load NumPy and the OpenCV"):
            launcher["_stage"](root, B, source)
        assert not ready.exists()
    assert events == ["install", "help", "native"]
    assert pointer.read_text(encoding="utf-8") == before


@pytest.fixture
def staging(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "release-root"
    config = tmp_path / "edge-agent.yaml"
    config.write_text("mode: AI_EDGE\n", encoding="utf-8")
    return root, config


def make_slot(root: Path, commit: str, *, passes: bool) -> None:
    target = root / "releases" / commit
    source = target / "source"
    source.mkdir(parents=True)
    (target / "ready.json").write_text(
        json.dumps({"version": 1, "ref": commit}), encoding="utf-8"
    )
    executable = (
        target / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    executable.parent.mkdir(parents=True)
    executable.touch()
    (executable.parent.parent / "pyvenv.cfg").write_text(
        "include-system-site-packages = false\n", encoding="utf-8"
    )
    (target / ("pass" if passes else "fail")).touch()


def fake_run() -> str:
    return """
import json, runpy, subprocess, sys
from pathlib import Path
script, *args = sys.argv[1:]
original_run = subprocess.run
def run(argv, **kwargs):
    if argv[0] == 'git':
        if argv[3] == 'rev-parse':
            commit = Path(argv[2]).parent.name + '\\n'
            return subprocess.CompletedProcess(argv,0,commit,'')
        return subprocess.CompletedProcess(argv,0,'','')
    root = Path(argv[0]).parents[2]
    passed = (root / 'pass').is_file()
    if argv[-1] == 'health':
        return subprocess.CompletedProcess(argv,0 if passed else 1,json.dumps({
            'service':'presensi-edge-agent','profile':'AI_EDGE',
            'api_reachable':passed,'runtime_ready':passed,
            'device_id_configured':passed,'api_token_configured':passed,
        }),'')
    if argv[1:4] == ['-I', '-B', '-c']:
        return subprocess.CompletedProcess(argv,0,'synthetic run dispatched','')
    return original_run(argv, **kwargs)
subprocess.run = run
sys.path.insert(0, str(Path(script).parent))
sys.argv = [script, *args]
runpy.run_path(script, run_name='__main__')
"""


def synthetic_cli(
    root: Path, config: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-c",
            fake_run(),
            str(SCRIPT),
            "--root",
            str(root),
            "--config",
            str(config),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_bad_release_preserves_previous_and_explicit_rollback(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    make_slot(root, B, passes=False)
    make_slot(root, C, passes=True)

    first = synthetic_cli(root, config, "activate", A)
    assert first.returncode == 0, first.stderr
    prior = state(root)
    assert prior["active"] == A

    rejected = synthetic_cli(root, config, "activate", B)
    assert rejected.returncode == 2
    assert state(root) == prior

    assert synthetic_cli(root, config, "activate", C).returncode == 0
    assert state(root) == {
        "version": 1,
        "active": C,
        "previous": A,
        "config": os.path.normcase(str(config)),
    }
    assert synthetic_cli(root, config, "rollback").returncode == 0
    assert state(root) == {
        "version": 1,
        "active": A,
        "previous": C,
        "config": os.path.normcase(str(config)),
    }


def test_rollback_expected_previous_matches_before_slot_checks_and_swap(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    for ref in (A, B):
        make_slot(root, ref, passes=True)
        assert synthetic_cli(root, config, "activate", ref).returncode == 0

    pointer = root / "active.json"
    before = pointer.read_bytes()
    # Mismatch must be rejected before slot validation or pointer mutation.
    checkout = root / "releases" / A / "source"
    hidden_checkout = checkout.with_name("source-not-yet-verified")
    checkout.rename(hidden_checkout)
    rejected = synthetic_cli(root, config, "rollback", "--expected-previous", C)
    assert rejected.returncode == 2
    assert "Previous release does not match the expected commit." in rejected.stderr
    assert pointer.read_bytes() == before
    hidden_checkout.rename(checkout)

    switched = synthetic_cli(root, config, "rollback", "--expected-previous", A)
    assert switched.returncode == 0, switched.stderr
    assert state(root)["active"] == A
    assert state(root)["previous"] == B


def test_rollback_refuses_system_site_packages_and_keeps_selection(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    for ref in (A, B):
        make_slot(root, ref, passes=True)
        assert synthetic_cli(root, config, "activate", ref).returncode == 0

    prior_venv = root / "releases" / A / "venv"
    shutil.rmtree(prior_venv)
    venv.create(prior_venv, with_pip=False, system_site_packages=True)
    old_pointer = state(root)

    rejected = synthetic_cli(root, config, "rollback")
    assert rejected.returncode == 2
    assert "system site-packages" in rejected.stderr
    assert state(root) == old_pointer


@pytest.mark.parametrize(
    "body",
    [
        "",
        "include-system-site-packages = false\ninclude-system-site-packages = true\n",
        "include-system-site-packages = false\ninclude-system-site-packages = false\n",
    ],
)
def test_activate_refuses_ambiguous_venv_config(
    staging: tuple[Path, Path],
    body: str,
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    venv_cfg = root / "releases" / A / "venv" / "pyvenv.cfg"
    venv_cfg.write_text(body, encoding="utf-8")

    rejected = synthetic_cli(root, config, "activate", A)
    assert rejected.returncode == 2
    assert "system site-packages" in rejected.stderr
    assert not (root / "active.json").exists()


def test_activate_refuses_redirected_venv_config(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    venv_cfg = root / "releases" / A / "venv" / "pyvenv.cfg"
    external = config.parent / "other-pyvenv.cfg"
    venv_cfg.rename(external)
    try:
        venv_cfg.symlink_to(external)
    except OSError:
        pytest.skip("requires file symlink support")

    rejected = synthetic_cli(root, config, "activate", A)
    assert rejected.returncode == 2
    assert not (root / "active.json").exists()


def test_activate_accepts_valid_stock_venv(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    env = root / "releases" / A / "venv"
    shutil.rmtree(env)
    venv.create(env, with_pip=False, symlinks=os.name != "nt")
    if os.name != "nt":
        assert (env / "bin" / "python").is_symlink()

    result = synthetic_cli(root, config, "activate", A)
    assert result.returncode == 0, result.stderr
    assert state(root)["active"] == A


def test_no_implicit_fallback_on_corrupt_pointer(staging: tuple[Path, Path]) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    (root / "active.json").write_text('{"active":"../../elsewhere"}', encoding="utf-8")
    result = invoke(root, config, "inspect")
    assert result.returncode == 2
    assert "invalid" in result.stderr.lower()
    assert not result.stdout


@pytest.mark.parametrize("cut", ["before", "after"])
def test_interrupted_pointer_keeps_whole_old_or_new_release(
    staging: tuple[Path, Path], cut: str
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    make_slot(root, B, passes=True)
    assert synthetic_cli(root, config, "activate", A).returncode == 0
    before = state(root)

    injection = """
import os
import shutil
original_replace = os.replace
def replace(src, dst):
    if Path(dst).name == "active.json":
        if cut == "before":
            os._exit(81)
        original_replace(src, dst)
        os._exit(81)
    return original_replace(src, dst)
os.replace = replace
"""
    body = fake_run().replace(
        "runpy.run_path(script, run_name='__main__')",
        f"cut = {cut!r}\n{injection}\nrunpy.run_path(script, run_name='__main__')",
    )
    crashed = subprocess.run(
        [
            sys.executable,
            "-c",
            body,
            str(SCRIPT),
            "--root",
            str(root),
            "--config",
            str(config),
            "activate",
            B,
        ],
        check=False,
    )
    assert crashed.returncode == 81
    inspected = invoke(root, config, "inspect")
    assert inspected.returncode == 0, inspected.stderr
    if cut == "before":
        assert state(root) == before
    else:
        assert state(root)["active"] == B
        assert state(root)["previous"] == A


def test_other_config_and_interrupted_setup_are_not_accepted(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    marker = config.with_name(f".{config.name}.setup-journal.json")
    marker.touch()
    blocked = synthetic_cli(root, config, "activate", A)
    assert blocked.returncode == 2 and "recovery first" in blocked.stderr
    assert not (root / "active.json").exists()
    marker.unlink()
    assert synthetic_cli(root, config, "activate", A).returncode == 0
    other = config.with_name("other.yaml")
    other.write_bytes(config.read_bytes())
    blocked = invoke(root, other, "inspect")
    assert blocked.returncode == 2 and "different shared config" in blocked.stderr


def test_run_refuses_a_second_process_holding_the_same_store_lock(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    assert synthetic_cli(root, config, "activate", A).returncode == 0
    starter = """
import runpy, sys
from pathlib import Path
script, *args = sys.argv[1:]
sys.path.insert(0, str(Path(script).parent))
from apply_device_setup import _setup_lock
import subprocess
with _setup_lock(Path(args[1]) / "active.json"):
    raise SystemExit(subprocess.call([sys.executable, script, *args]))
"""
    denied = subprocess.run(
        [
            sys.executable,
            "-c",
            starter,
            str(SCRIPT),
            "--root",
            str(root),
            "--config",
            str(config),
            "run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert denied.returncode == 2
    assert "setup or recovery is in progress" in denied.stderr


def test_native_child_keeps_release_locked_after_launcher_is_killed(
    staging: tuple[Path, Path],
) -> None:
    import time

    if shutil.which("git") is None:
        pytest.skip("requires git")
    root, config = staging
    ready = config.parent / "agent-started"
    done = config.parent / "agent-stopped"
    stop = config.parent / "agent-stop"

    def real_slot(tag: str) -> str:
        repo = config.parent / ("source-" + tag)
        repo.mkdir()
        for args in (
            ["init", "-q"],
            [
                "-c",
                "user.name=Test",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-qm",
                tag,
            ],
        ):
            subprocess.run(
                ["git", "-C", str(repo), *args], check=True, capture_output=True
            )
        ref = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        slot = root / "releases" / ref
        slot.mkdir(parents=True)
        repo.rename(slot / "source")
        env = slot / "venv"
        venv.create(env, with_pip=False)
        python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        purelib = Path(
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-c",
                    "import sysconfig; print(sysconfig.get_path('purelib'))",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        assert yaml.__file__ is not None
        shutil.copytree(Path(yaml.__file__).parent, purelib / "yaml")
        pkg = purelib / "presensi_edge_agent"
        pkg.mkdir()
        (pkg / "__init__.py").touch()
        (pkg / "__main__.py").write_text(
            "import json, sys, time\nfrom pathlib import Path\n"
            "if sys.argv[-1] == 'health':\n"
            "    print(json.dumps(dict(service='presensi-edge-agent', "
            "profile='AI_EDGE', "
            "api_reachable=True, runtime_ready=True, device_id_configured=True, "
            "api_token_configured=True)))\n    raise SystemExit(0)\n"
            f"Path({str(ready)!r}).write_text('ready', encoding='ascii')\n"
            "try:\n"
            "    for _ in range(400):\n"
            f"        if Path({str(stop)!r}).is_file(): break\n"
            "        time.sleep(0.05)\n"
            "finally:\n"
            f"    Path({str(done)!r}).touch()\n",
            encoding="utf-8",
        )
        (slot / "ready.json").write_text(
            json.dumps({"version": 1, "ref": ref}), encoding="utf-8"
        )
        return ref

    def await_marker(marker: Path) -> None:
        deadline = time.monotonic() + 9
        while not marker.is_file() and time.monotonic() < deadline:
            time.sleep(0.025)
        assert marker.is_file(), marker.name

    old, new = real_slot("old"), real_slot("new")
    assert invoke(root, config, "activate", old).returncode == 0
    original = state(root)
    launcher = subprocess.Popen(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(root),
            "--config",
            str(config),
            "run",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        await_marker(ready)
        launcher.kill()
        launcher.wait(timeout=5)
        assert not done.exists()
        # Do not rely on "process disappeared" from the killed launcher.
        denied = invoke(root, config, "activate", new)
        assert denied.returncode == 2, denied.stderr
        assert state(root) == original
        assert invoke(root, config, "run").returncode == 2
    finally:
        stop.touch()
        if launcher.poll() is None:
            launcher.wait(timeout=10)
        if ready.exists():
            await_marker(done)
    # The child writes its done marker immediately before exiting its guard.
    for _ in range(50):
        if invoke(root, config, "activate", new).returncode == 0:
            break
        time.sleep(0.04)
    assert state(root)["active"] == new
    late = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--lease-child",
            str(root),
            str(config),
            old,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert late.returncode == 2
    assert "changed before" in late.stderr
    assert invoke(root, config, "rollback").returncode == 0
    assert state(root)["active"] == old


@pytest.mark.parametrize("action", ["activate", "rollback", "run"])
def test_release_commands_keep_slot_local_outbox_unmodified(
    staging: tuple[Path, Path], action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Give the slot synthetic state without starting any physical camera or
    # deleting anything. Active and previous remain explicit choices.
    root, config = staging
    make_slot(root, A, passes=True)
    make_slot(root, B, passes=True)
    monkeypatch.setenv("PRESENSI_EDGE_MODE", "AI_EDGE")
    for ref in (A, B):
        activated = synthetic_cli(root, config, "activate", ref)
        assert activated.returncode == 0, activated.stderr
    original = state(root)
    queue = root / "releases" / A / "data" / "queue.sqlite3"
    queue.parent.mkdir()
    with sqlite3.connect(queue) as db:
        db.execute("CREATE TABLE synthetic_queue (canary TEXT)")
        db.execute("INSERT INTO synthetic_queue VALUES ('retained')")
    db.close()
    data = queue.read_bytes()
    payload = {
        "mode": "AI_EDGE",
        "runtime": {"outbox_path": str(queue.relative_to(config.parent))},
    }
    config.write_text(yaml.safe_dump(payload), encoding="utf-8")
    command = ("activate", A) if action == "activate" else (action,)
    result = synthetic_cli(root, config, *command)

    assert result.returncode == 2
    assert "runtime.outbox_path" in result.stderr
    assert state(root) == original
    assert queue.read_bytes() == data
    assert yaml.safe_load(config.read_text(encoding="utf-8")) == payload


def test_release_honors_external_queue_and_keeps_data_on_rollback(
    staging: tuple[Path, Path],
) -> None:
    root, config = staging
    queue = config.parent / "shared-state" / "queue.sqlite3"
    queue.parent.mkdir()
    with sqlite3.connect(queue) as db:
        db.execute("CREATE TABLE synthetic_queue (canary TEXT)")
        db.execute("INSERT INTO synthetic_queue VALUES ('retained')")
    db.close()
    data = queue.read_bytes()
    payload = {
        "mode": "AI_EDGE",
        "runtime": {"outbox_path": str(queue)},
    }
    config.write_text(yaml.safe_dump(payload), encoding="utf-8")
    for ref in (A, B):
        make_slot(root, ref, passes=True)
        activated = synthetic_cli(root, config, "activate", ref)
        assert activated.returncode == 0, activated.stderr

    rollback = synthetic_cli(root, config, "rollback")
    assert rollback.returncode == 0, rollback.stderr
    assert state(root)["active"] == A
    assert yaml.safe_load(config.read_text(encoding="utf-8")) == payload
    assert queue.read_bytes() == data


@pytest.mark.parametrize("target_in_store", [True, False])
def test_release_resolves_queue_symlink_before_switching(
    staging: tuple[Path, Path], target_in_store: bool
) -> None:
    root, config = staging
    make_slot(root, A, passes=True)
    slot_path = root / "releases" / A / "queue.sqlite3"
    shared_path = config.parent / "shared-queue.sqlite3"
    queue, link = (
        (slot_path, shared_path) if target_in_store else (shared_path, slot_path)
    )
    queue.touch()
    try:
        link.symlink_to(queue)
    except OSError:
        pytest.skip("requires file symlink support")
    payload = {"mode": "AI_EDGE", "runtime": {"outbox_path": str(link)}}
    config.write_text(yaml.safe_dump(payload), encoding="utf-8")

    rejected = synthetic_cli(root, config, "activate", A)
    assert rejected.returncode == 2
    assert "runtime.outbox_path" in rejected.stderr
    assert not (root / "active.json").exists()
