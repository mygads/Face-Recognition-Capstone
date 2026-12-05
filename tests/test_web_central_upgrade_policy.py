import runpy
from pathlib import Path

import pytest

policy = runpy.run_path(
    str(
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "web_central_upgrade_policy.py"
    )
)
retained_approval = policy["retained_approval"]


@pytest.mark.parametrize(
    "previous,changed,expected",
    [
        ("true", None, True),
        ("false", None, False),
        ("invalid", None, False),
        ("true", "api", False),
        ("true", "ai", False),
        ("true", "web", False),
        ("true", "deployment", False),
        ("true", "missing", False),
    ],
)
def test_approval_is_retained_only_for_identical_artifacts(
    tmp_path: Path, previous: str, changed: str | None, expected: bool
) -> None:
    roots = [
        tmp_path / name for name in ("old-web", "new-web", "old-deploy", "new-deploy")
    ]
    for root in roots:
        root.mkdir()
        (root / "artifact").write_bytes(b"original")
    if changed == "web":
        (roots[1] / "artifact").write_bytes(b"modified")
    elif changed == "deployment":
        (roots[3] / "artifact").write_bytes(b"modified")
    elif changed == "missing":
        (roots[1] / "artifact").unlink()
    assert (
        retained_approval(
            previous,
            "api1",
            "api2" if changed == "api" else "api1",
            "ai1",
            "ai2" if changed == "ai" else "ai1",
            *roots,
        )
        is expected
    )
