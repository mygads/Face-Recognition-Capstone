"""Distinguish staff-owned and PIN-grant-owned browser leases.

Revision ID: b24d9e0f5123
Revises: a13c8d9e4102
"""

import sqlalchemy as sa
from alembic import op

revision = "b24d9e0f5123"
down_revision = "a13c8d9e4102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("browser_capture_leases") as batch:
        batch.add_column(sa.Column("kiosk_grant_id", sa.Uuid(), nullable=True))
        batch.alter_column("actor_id", existing_type=sa.Uuid(), nullable=True)
        batch.create_check_constraint(
            op.f("ck_browser_capture_leases_credential_owner"),
            "(actor_id IS NOT NULL AND kiosk_grant_id IS NULL) OR "
            "(actor_id IS NULL AND kiosk_grant_id IS NOT NULL)",
        )
        batch.create_index(
            "ix_browser_capture_leases_kiosk_grant_id", ["kiosk_grant_id"]
        )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM browser_capture_leases "
                "WHERE kiosk_grant_id IS NOT NULL LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError(
            "PIN capture history exists; use the reviewed recovery procedure."
        )
    with op.batch_alter_table("browser_capture_leases") as batch:
        batch.drop_index("ix_browser_capture_leases_kiosk_grant_id")
        batch.drop_constraint(
            op.f("ck_browser_capture_leases_credential_owner"), type_="check"
        )
        batch.alter_column("actor_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_column("kiosk_grant_id")
