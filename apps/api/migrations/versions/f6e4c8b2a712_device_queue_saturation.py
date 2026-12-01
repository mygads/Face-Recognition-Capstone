"""Store the explicit saturation state supplied by the device queue.

Revision ID: f6e4c8b2a712
Revises: c7d2e5a9b1f4
"""

import sqlalchemy as sa
from alembic import op

revision = "f6e4c8b2a712"
down_revision = "c7d2e5a9b1f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "devices", sa.Column("queue_is_saturated", sa.Boolean(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("devices", "queue_is_saturated")
