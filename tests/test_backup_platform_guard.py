"""Protected Linux backup helper fails closed on unsupported platforms."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

import pytest


def test_backup_helper_rejects_unsupported_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "core_backup_gpg.py")
    )
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(helper["BackupCredentialError"], match="requires GNU/Linux"):
        helper["_open_credential"]("")
