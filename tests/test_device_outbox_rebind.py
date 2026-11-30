"""Exercise the production setup helper with disposable credentials and files."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HELPER = Path(__file__).resolve().parents[1] / "scripts" / "apply_device_setup.py"
OLD_ID = "9188ca03-26fc-4b85-ab40-8e30183d5f91"
NEW_ID = "ad4bf654-1717-44e5-a9e7-94f88c41301d"
OLD_TOKEN = "a" * 43  # Synthetic; never connected to a service.
NEW_TOKEN = "b" * 43


class DeviceOutboxRebindTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.config = root / "config" / "edge-agent.yaml"
        self.token = root / "private" / "device.token"
        self.state = root / "state"
        self.bundle = root / "bundle.json"
        self.outbox = self.state / "edge-events.sqlite3"

    def apply(
        self,
        device: str,
        token: str,
        *,
        replace_token: bool = True,
        core_origin: str = "https://example.invalid",
    ) -> subprocess.CompletedProcess[str]:
        self.bundle.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "deployment_profile": "AI_EDGE",
                    "device_id": device,
                    "token": token,
                    "core_api_url": core_origin,
                    "model_version": "smoke-v1",
                }
            ),
            encoding="utf-8",
        )
        return subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--bundle",
                str(self.bundle),
                "--config",
                str(self.config),
                "--token-file",
                str(self.token),
                "--state-dir",
                str(self.state),
                *(["--replace-token"] if replace_token else []),
            ],
            capture_output=True,
            check=False,
            text=True,
        )

    def install_old(self) -> None:
        result = self.apply(OLD_ID, OLD_TOKEN, replace_token=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def config_with_relative_outbox(self) -> Path:
        cfg = yaml.safe_load(self.config.read_bytes())
        cfg["runtime"]["outbox_path"] = "existing/other.sqlite3"
        cfg["device_id"] = OLD_ID.upper()
        self.config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
        outbox = self.config.parent / "existing" / "other.sqlite3"
        outbox.parent.mkdir()
        return outbox

    def assert_rebind_blocked(self, artifact: Path, contents: bytes) -> None:
        old_config, old_token = self.config.read_bytes(), self.token.read_bytes()
        artifact.write_bytes(contents)
        result = self.apply(NEW_ID, NEW_TOKEN)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("existing event outbox or SQLite sidecar", result.stderr)
        self.assertNotIn(OLD_TOKEN, result.stdout + result.stderr)
        self.assertNotIn(NEW_TOKEN, result.stdout + result.stderr)
        self.assertEqual(self.config.read_bytes(), old_config)
        self.assertEqual(self.token.read_bytes(), old_token)
        self.assertEqual(artifact.read_bytes(), contents)

    def test_blocks_rebinding_with_an_open_sqlite_pending_queue(self) -> None:
        self.install_old()
        old_config, old_token = self.config.read_bytes(), self.token.read_bytes()
        queue = sqlite3.connect(self.outbox)
        self.addCleanup(queue.close)
        queue.execute("PRAGMA journal_mode=WAL")
        queue.execute("CREATE TABLE test_events (event_id TEXT PRIMARY KEY)")
        queue.execute("INSERT INTO test_events VALUES ('fixture-pending')")
        queue.commit()
        sidecar = self.outbox.with_name(self.outbox.name + "-wal")
        self.assertTrue(sidecar.exists())
        before = {item: item.read_bytes() for item in self.state.iterdir()}

        denied = self.apply(NEW_ID, NEW_TOKEN)
        self.assertEqual(denied.returncode, 2, denied.stderr)
        self.assertIn("existing event outbox or SQLite sidecar", denied.stderr)
        self.assertEqual(self.config.read_bytes(), old_config)
        self.assertEqual(self.token.read_bytes(), old_token)
        self.assertEqual(
            {item: item.read_bytes() for item in self.state.iterdir()}, before
        )
        self.assertEqual(
            queue.execute("SELECT event_id FROM test_events").fetchall(),
            [("fixture-pending",)],
        )

    def test_blocks_rebinding_with_database_even_when_it_appears_empty(self) -> None:
        self.install_old()
        self.assert_rebind_blocked(self.outbox, b"")

    def test_blocks_rebinding_with_orphaned_sqlite_sidecars(self) -> None:
        self.install_old()
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = self.outbox.with_name(self.outbox.name + suffix)
                self.assert_rebind_blocked(sidecar, b"synthetic pending data")
                sidecar.unlink()
        self.assertFalse(self.outbox.exists())

    def test_blocks_relative_old_outbox_at_distinct_path(self) -> None:
        self.install_old()
        self.assert_rebind_blocked(
            self.config_with_relative_outbox(), b"synthetic pending data"
        )
        self.assertFalse(self.outbox.exists())

    def test_blocks_preexisting_destination_when_old_path_is_different(self) -> None:
        self.install_old()
        old_outbox = self.config_with_relative_outbox()
        self.assert_rebind_blocked(self.outbox, b"synthetic pending data")
        self.assertFalse(old_outbox.exists())

    def test_blocks_adoption_of_orphaned_state_without_prior_config(self) -> None:
        self.state.mkdir()
        self.outbox.write_bytes(b"synthetic unknown ownership")
        result = self.apply(NEW_ID, NEW_TOKEN)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("existing event outbox or SQLite sidecar", result.stderr)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.token.exists())
        self.assertEqual(self.outbox.read_bytes(), b"synthetic unknown ownership")

    def test_same_uuid_cannot_move_pending_outbox_to_different_core_origin(
        self,
    ) -> None:
        self.install_old()
        before_config, before_token = self.config.read_bytes(), self.token.read_bytes()
        sidecar = self.outbox.with_name(self.outbox.name + "-wal")
        sidecar.write_bytes(b"synthetic queued records")
        result = self.apply(OLD_ID, NEW_TOKEN, core_origin="https://other.invalid")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("existing event outbox or SQLite sidecar", result.stderr)
        self.assertEqual(self.config.read_bytes(), before_config)
        self.assertEqual(self.token.read_bytes(), before_token)
        self.assertEqual(sidecar.read_bytes(), b"synthetic queued records")

    def test_unknown_legacy_origin_cannot_assert_outbox_ownership(self) -> None:
        self.install_old()
        prior = yaml.safe_load(self.config.read_bytes())
        prior["api"].pop("base_url")
        self.config.write_text(yaml.safe_dump(prior), encoding="utf-8")
        before = self.config.read_bytes()
        self.outbox.write_bytes(b"synthetic queued records")
        result = self.apply(OLD_ID, NEW_TOKEN)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.token.read_text().strip(), OLD_TOKEN)
        self.assertEqual(self.outbox.read_bytes(), b"synthetic queued records")

    def test_spelling_only_origin_change_preserves_outbox(self) -> None:
        self.install_old()
        self.outbox.write_bytes(b"synthetic queued records")
        result = self.apply(
            OLD_ID, OLD_TOKEN, core_origin="https://EXAMPLE.invalid:443/"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outbox.read_bytes(), b"synthetic queued records")

    def test_different_origin_without_outbox_allows_rebind(self) -> None:
        self.install_old()
        result = self.apply(
            OLD_ID, NEW_TOKEN, core_origin="https://example.invalid:8443"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        configured = yaml.safe_load(self.config.read_bytes())
        self.assertEqual(configured["api"]["base_url"], "https://example.invalid:8443")
        self.assertEqual(self.token.read_text().strip(), NEW_TOKEN)

    def test_same_identity_same_token_never_repoints_custom_outbox(self) -> None:
        self.install_old()
        previous = self.config_with_relative_outbox()
        previous.write_bytes(b"synthetic pending data")
        token_mtime = self.token.stat().st_mtime_ns
        result = self.apply(OLD_ID, OLD_TOKEN, replace_token=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        configured = yaml.safe_load(self.config.read_bytes())["runtime"]["outbox_path"]
        self.assertEqual(Path(configured), previous.resolve())
        self.assertEqual(previous.read_bytes(), b"synthetic pending data")
        self.assertEqual(self.token.stat().st_mtime_ns, token_mtime)
        self.assertFalse(self.outbox.exists())

    def test_same_identity_token_still_needs_explicit_rotation_permission(self) -> None:
        self.install_old()
        self.outbox.write_bytes(b"synthetic queue")
        denied = self.apply(OLD_ID, NEW_TOKEN, replace_token=False)
        self.assertEqual(denied.returncode, 2, denied.stderr)
        self.assertEqual(self.token.read_text().strip(), OLD_TOKEN)
        allowed = self.apply(OLD_ID, NEW_TOKEN, replace_token=True)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(self.token.read_text().strip(), NEW_TOKEN)
        self.assertEqual(self.outbox.read_bytes(), b"synthetic queue")

    def test_clean_rebind_after_archive_is_allowed(self) -> None:
        self.install_old()
        previous = self.config_with_relative_outbox()
        previous.write_bytes(b"synthetic reviewed queue")
        archive = previous.with_suffix(".archived")
        previous.rename(archive)
        result = self.apply(NEW_ID, NEW_TOKEN)
        self.assertEqual(result.returncode, 0, result.stderr)
        configured = yaml.safe_load(self.config.read_bytes())
        self.assertEqual(configured["device_id"], NEW_ID)
        self.assertEqual(Path(configured["runtime"]["outbox_path"]), self.outbox)
        self.assertEqual(self.token.read_text().strip(), NEW_TOKEN)
        self.assertEqual(archive.read_bytes(), b"synthetic reviewed queue")
