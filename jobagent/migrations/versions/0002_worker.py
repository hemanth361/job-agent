"""Scheduled worker: run outcome + trigger on each run, and a lease so two workers never run at once.

Existing runs were all successful manual runs (failures were never recorded before), hence the defaults.

Revision ID: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("runs") as batch:
        batch.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="ok"))
        batch.add_column(sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"))
        batch.add_column(sa.Column("error", sa.Text, nullable=False, server_default=""))
    op.create_table(
        "leases",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("holder", sa.String(200), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("leases")
    with op.batch_alter_table("runs") as batch:
        batch.drop_column("error")
        batch.drop_column("trigger")
        batch.drop_column("status")
