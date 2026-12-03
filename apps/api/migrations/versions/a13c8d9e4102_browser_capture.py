"""Add logical browser stations, scoped leases and bounded attempt receipts.

Revision ID: a13c8d9e4102
Revises: f6e4c8b2a712
"""

import sqlalchemy as sa
from alembic import op

revision = "a13c8d9e4102"
down_revision = "f6e4c8b2a712"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        for name in (
            "device_type",
            "deployment_profile",
            "deployment_profile_matches_type",
        ):
            batch.drop_constraint(op.f("ck_devices_" + name), type_="check")
        batch.create_check_constraint(
            op.f("ck_devices_device_type"),
            "device_type IN ('edge_pc', 'camera_gateway', 'browser_camera')",
        )
        batch.create_check_constraint(
            op.f("ck_devices_deployment_profile"),
            "deployment_profile IN ('AI_EDGE', 'STB_GATEWAY', 'WEB_CAPTURE')",
        )
        batch.create_check_constraint(
            op.f("ck_devices_deployment_profile_matches_type"),
            "(device_type = 'edge_pc' AND deployment_profile = 'AI_EDGE') OR "
            "(device_type = 'camera_gateway' AND "
            "deployment_profile = 'STB_GATEWAY') OR "
            "(device_type = 'browser_camera' AND deployment_profile = 'WEB_CAPTURE')",
        )
    op.create_table(
        "browser_capture_leases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Uuid(),
            sa.ForeignKey("devices.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "actor_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("attendance_sessions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("active_attempt_id", sa.Uuid()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_browser_capture_leases_device_id", "browser_capture_leases", ["device_id"]
    )
    op.create_index(
        "ix_browser_capture_leases_actor_id", "browser_capture_leases", ["actor_id"]
    )
    op.create_table(
        "browser_capture_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Uuid(),
            sa.ForeignKey("browser_capture_leases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64)),
        sa.CheckConstraint(
            "state IN ('processing', 'finished', 'failed')",
            name=op.f("ck_browser_capture_attempts_state"),
        ),
    )
    op.create_index(
        "ix_browser_capture_attempts_lease_id", "browser_capture_attempts", ["lease_id"]
    )


def downgrade() -> None:
    # Never destroy browser attendance history just to downgrade.
    bind = op.get_bind()
    if bind.execute(
        sa.text(
            "SELECT 1 FROM devices WHERE deployment_profile = 'WEB_CAPTURE' LIMIT 1"
        )
    ).first():
        raise RuntimeError(
            "Browser stations exist; restore an approved backup to downgrade."
        )
    op.drop_table("browser_capture_attempts")
    op.drop_table("browser_capture_leases")
    with op.batch_alter_table("devices") as batch:
        for name in (
            "device_type",
            "deployment_profile",
            "deployment_profile_matches_type",
        ):
            batch.drop_constraint(op.f("ck_devices_" + name), type_="check")
        batch.create_check_constraint(
            op.f("ck_devices_device_type"),
            "device_type IN ('edge_pc', 'camera_gateway')",
        )
        batch.create_check_constraint(
            op.f("ck_devices_deployment_profile"),
            "deployment_profile IN ('AI_EDGE', 'STB_GATEWAY')",
        )
        batch.create_check_constraint(
            op.f("ck_devices_deployment_profile_matches_type"),
            "(device_type = 'edge_pc' AND deployment_profile = 'AI_EDGE') OR "
            "(device_type = 'camera_gateway' AND deployment_profile = 'STB_GATEWAY')",
        )
