"""Restart must not infer ownership from a Docker volume name alone."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "restart-windows-edge.py"
SPEC = spec_from_file_location("windows_edge_restart", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
restart = module_from_spec(SPEC)
SPEC.loader.exec_module(restart)


@pytest.mark.parametrize(
    ("matching_projects", "expected"),
    [
        ({"presensi-local-dev"}, "presensi-local-dev"),
        ({"presensi-edge-abc"}, "presensi-edge-abc"),
        (set(), None),
        ({"presensi-edge-abc", "presensi-local-dev"}, None),
    ],
)
def test_restore_project_only_from_unambiguous_checkout(
    monkeypatch: pytest.MonkeyPatch,
    matching_projects: set[str],
    expected: str | None,
) -> None:
    def service_ids(project: str, service: str, env: dict[str, str]) -> list[str]:
        return [f"{project}:{service}"]

    def owns(container: str, env: dict[str, str]) -> bool:
        return container.split(":")[0] in matching_projects

    monkeypatch.setattr(restart, "local_service_ids", service_ids)
    monkeypatch.setattr(restart, "owns_container", owns)
    if expected is None:
        with pytest.raises(restart.StartupError, match="--compose-project"):
            restart.select_compose_project("presensi-edge-abc", {})
    else:
        assert restart.select_compose_project("presensi-edge-abc", {}) == expected


@pytest.mark.parametrize("db_count", [0, 2])
def test_partial_or_duplicate_container_evidence_is_not_enough(
    monkeypatch: pytest.MonkeyPatch, db_count: int
) -> None:
    def service_ids(project: str, service: str, env: dict[str, str]) -> list[str]:
        if project != "presensi-local-dev":
            return []
        return ["api"] if service == "api" else [f"db{i}" for i in range(db_count)]

    monkeypatch.setattr(restart, "local_service_ids", service_ids)
    monkeypatch.setattr(restart, "owns_container", lambda container, env: True)
    with pytest.raises(restart.StartupError, match="--compose-project"):
        restart.select_compose_project("presensi-edge-abc", {})


def test_only_binary_diagnostic_flag_may_be_inherited() -> None:
    restart.check_camera_env({"PRESENSI_EDGE_PERFORMANCE_LOGS": "1"})
    restart.check_camera_env({"PRESENSI_EDGE_PERFORMANCE_LOGS": "0"})
    for env in (
        {"PRESENSI_EDGE_PERFORMANCE_LOGS": "mystery"},
        {"PRESENSI_EDGE_PERFORMANCE_LOGS": "1", "PRESENSI_EDGE_MODE": "AI_CENTRAL"},
    ):
        with pytest.raises(restart.StartupError, match="Hapus override"):
            restart.check_camera_env(env)
