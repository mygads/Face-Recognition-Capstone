"""Retain an existing operator authorization only for identical runtime artifacts."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def _manifest(root: Path) -> dict[str, str]:
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Invalid artifact directory")
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError("Unexpected artifact symlink")
        if path.is_dir():
            result[relative] = "directory"
        elif path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            result[relative] = "file:" + digest.hexdigest()
        else:
            raise ValueError("Unexpected artifact type")
    if not result:
        raise ValueError("Empty artifact directory")
    return result


def retained_approval(
    previous: str,
    old_api: str,
    new_api: str,
    old_ai: str,
    new_ai: str,
    old_web: Path,
    new_web: Path,
    old_deploy: Path,
    new_deploy: Path,
) -> bool:
    if previous != "true" or not old_api or not old_ai:
        return False
    if old_api != new_api or old_ai != new_ai:
        return False
    try:
        return _manifest(old_web) == _manifest(new_web) and _manifest(
            old_deploy
        ) == _manifest(new_deploy)
    except (OSError, ValueError):
        return False


def main() -> None:
    previous, old_api, new_api, old_ai, new_ai, *paths = sys.argv[1:]
    old_web, new_web, old_deploy, new_deploy = map(Path, paths)
    print(
        str(
            retained_approval(
                previous,
                old_api,
                new_api,
                old_ai,
                new_ai,
                old_web,
                new_web,
                old_deploy,
                new_deploy,
            )
        ).lower()
    )


if __name__ == "__main__":
    main()
