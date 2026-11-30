"""Verify active face templates in an explicitly named PostgreSQL restore."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass

from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError

from presensi_api.biometric_crypto import (
    BiometricCryptographyError,
    FaceTemplateKeyring,
)
from presensi_api.db.config import DatabaseConfigurationError, get_database_url
from presensi_api.db.models import FaceTemplate


class RestoreVerificationError(ValueError):
    """Target or revision did not match the isolated restore drill."""


@dataclass(frozen=True, slots=True)
class RestoreResult:
    expected_active_templates: int
    active_templates: int
    decryptable_templates: int
    unreadable_templates: int

    @property
    def verified(self) -> bool:
        return (
            self.active_templates == self.expected_active_templates
            and self.unreadable_templates == 0
        )


def verify(
    engine: Engine,
    keyring: FaceTemplateKeyring,
    *,
    expected_database: str,
    expected_revision: str,
    expected_active_templates: int,
    expected_app_role: str | None = None,
) -> RestoreResult:
    if engine.dialect.name != "postgresql":
        raise RestoreVerificationError("Use an isolated PostgreSQL restore.")
    if expected_active_templates < 0:
        raise RestoreVerificationError("Expected active count cannot be negative.")

    active = 0
    unreadable = 0
    with engine.connect() as db, db.begin():
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if db.scalar(text("SELECT current_database()")) != expected_database:
            raise RestoreVerificationError("Connected database name does not match.")
        if expected_app_role is not None:
            # Verify the actual login as well as the effective role: SET ROLE
            # from the owner does not prove the application login works.
            role_matches = db.scalar(
                text("SELECT current_user = :role AND session_user = :role"),
                {"role": expected_app_role},
            )
            if role_matches is not True:
                raise RestoreVerificationError(
                    "Connected application role does not match."
                )
            may_create = db.scalar(
                text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
            )
            if may_create is not False:
                raise RestoreVerificationError(
                    "Application role must not create objects in the public schema."
                )
        revisions = tuple(db.scalars(text("SELECT version_num FROM alembic_version")))
        if revisions != (expected_revision,):
            raise RestoreVerificationError("Restored Alembic revision does not match.")

        stmt = select(
            FaceTemplate.id,
            FaceTemplate.student_id,
            FaceTemplate.model_name,
            FaceTemplate.model_version,
            FaceTemplate.embedding_ciphertext,
            FaceTemplate.encryption_key_id,
            FaceTemplate.embedding_dimension,
        ).where(FaceTemplate.revoked_at.is_(None))
        with db.execute(stmt.execution_options(yield_per=256)) as rows:
            for template in rows:
                active += 1
                if (
                    template.embedding_ciphertext is None
                    or template.encryption_key_id is None
                    or template.embedding_dimension is None
                ):
                    unreadable += 1
                    continue
                try:
                    keyring.decrypt(
                        template.embedding_ciphertext,
                        dimension=template.embedding_dimension,
                        key_id=template.encryption_key_id,
                        template_id=template.id,
                        student_id=template.student_id,
                        model_name=template.model_name,
                        model_version=template.model_version,
                    )
                except BiometricCryptographyError:
                    unreadable += 1

    return RestoreResult(
        expected_active_templates=expected_active_templates,
        active_templates=active,
        decryptable_templates=active - unreadable,
        unreadable_templates=unreadable,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-db", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument(
        "--expected-app-role",
        help="Require the actual, limited application login for acceptance.",
    )
    parser.add_argument("--expected-active-templates", required=True, type=int)
    args = parser.parse_args()
    try:
        keyring = FaceTemplateKeyring.from_environment()
        engine = create_engine(get_database_url(), hide_parameters=True)
        try:
            result = verify(
                engine,
                keyring,
                expected_database=args.expected_db,
                expected_revision=args.expected_revision,
                expected_active_templates=args.expected_active_templates,
                expected_app_role=args.expected_app_role,
            )
        finally:
            engine.dispose()
    except (BiometricCryptographyError, RestoreVerificationError) as exc:
        print(json.dumps({"verified": False, "error": str(exc)}))
        return 2
    except (DatabaseConfigurationError, SQLAlchemyError, ValueError):
        print(json.dumps({"verified": False, "error": "Restore database unavailable."}))
        return 2

    print(json.dumps({"verified": result.verified, **asdict(result)}))
    return 0 if result.verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
