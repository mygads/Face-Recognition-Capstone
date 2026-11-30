"""Restore checks: snapshot guards and real encryption over synthetic data."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from presensi_api.biometric_crypto import FaceTemplateKeyring
from presensi_api.verify_restore import RestoreVerificationError, verify


def _template(keyring: FaceTemplateKeyring) -> SimpleNamespace:
    template_id, student_id = uuid4(), uuid4()
    model_name, model_version = "synthetic", "test-v1"
    encrypted = keyring.encrypt(
        (1.0, 0.0),
        template_id=template_id,
        student_id=student_id,
        model_name=model_name,
        model_version=model_version,
    )
    return SimpleNamespace(
        id=template_id,
        student_id=student_id,
        model_name=model_name,
        model_version=model_version,
        embedding_ciphertext=encrypted.ciphertext,
        encryption_key_id=encrypted.key_id,
        embedding_dimension=encrypted.dimension,
    )


def _engine(
    rows: list[SimpleNamespace],
    *,
    database: str = "isolated_restore",
    revisions: tuple[str, ...] = ("abc123",),
) -> tuple[MagicMock, MagicMock]:
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    db = engine.connect.return_value.__enter__.return_value
    db.scalar.return_value = database
    db.scalars.return_value = revisions
    db.execute.return_value.__enter__.return_value = iter(rows)
    return engine, db


def _verify(
    engine: Any, keyring: FaceTemplateKeyring, *, expected_count: int = 2
) -> bool:
    return verify(
        engine,
        keyring,
        expected_database="isolated_restore",
        expected_revision="abc123",
        expected_active_templates=expected_count,
    ).verified


@pytest.mark.parametrize(
    ("key_state", "expected_count", "expected_valid"),
    [
        ("complete", 2, True),
        ("missing_legacy", 2, False),
        ("incorrect_legacy_bytes", 2, False),
        ("complete", 1, False),
    ],
)
def test_uses_all_historical_keys_and_checks_snapshot_count(
    key_state: str, expected_count: int, expected_valid: bool
) -> None:
    writer = FaceTemplateKeyring("current", {"legacy": b"L" * 32, "current": b"C" * 32})
    rows = [_template(writer), _template(replace(writer, active_key_id="legacy"))]
    engine, db = _engine(rows)
    reader = writer
    if key_state == "missing_legacy":
        reader = replace(writer, keys={"current": b"C" * 32})
    elif key_state == "incorrect_legacy_bytes":
        reader = replace(writer, keys={**writer.keys, "legacy": b"X" * 32})

    assert _verify(engine, reader, expected_count=expected_count) is expected_valid
    db.exec_driver_sql.assert_called_once_with(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    )
    sql = str(db.execute.call_args.args[0])
    assert "face_templates.revoked_at IS NULL" in sql


@pytest.mark.parametrize(
    ("database", "revisions"),
    [
        ("unexpected_database", ("abc123",)),
        ("isolated_restore", ("previous",)),
        ("isolated_restore", ("abc123", "other_head")),
    ],
)
def test_blocks_unexpected_db_or_revision_before_reading_templates(
    database: str, revisions: tuple[str, ...]
) -> None:
    engine, db = _engine([], database=database, revisions=revisions)
    with pytest.raises(RestoreVerificationError):
        _verify(engine, FaceTemplateKeyring("current", {"current": b"C" * 32}))
    db.execute.assert_not_called()


def test_zero_is_allowed_only_for_an_explicitly_empty_snapshot() -> None:
    engine, _ = _engine([])
    keyring = FaceTemplateKeyring("current", {"current": b"C" * 32})
    assert _verify(engine, keyring, expected_count=0)
    assert not _verify(engine, keyring, expected_count=1)


@pytest.mark.parametrize(
    ("role_matches", "schema_create", "expected_error"),
    [
        (False, False, "role does not match"),
        (True, True, "must not create objects"),
        (True, None, "must not create objects"),
        (True, False, None),
    ],
)
def test_restored_app_role_must_match_and_not_create_schema_objects(
    role_matches: bool,
    schema_create: bool | None,
    expected_error: str | None,
) -> None:
    engine, db = _engine([])
    db.scalar.side_effect = ["isolated_restore", role_matches, schema_create]
    keyring = FaceTemplateKeyring("current", {"current": b"C" * 32})

    def verify_role() -> bool:
        return verify(
            engine,
            keyring,
            expected_database="isolated_restore",
            expected_revision="abc123",
            expected_active_templates=0,
            expected_app_role="restore_app",
        ).verified

    if expected_error:
        with pytest.raises(RestoreVerificationError, match=expected_error):
            verify_role()
        db.execute.assert_not_called()
    else:
        assert verify_role()
        role_query, bindings = db.scalar.call_args_list[1].args
        assert "current_user" in str(role_query) and "session_user" in str(role_query)
        assert bindings == {"role": "restore_app"}
