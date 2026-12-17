"""The schema as first released (2026-12-17): jobs, events, runs.

Databases created before migrations existed have exactly this schema; Store stamps them at 0001.

Revision ID: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("key", sa.String(16), primary_key=True),
        sa.Column("company", sa.String(300), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("url_key", sa.Text),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("score", sa.Float),
        sa.Column("remote", sa.Boolean, nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
        sa.Column("first_seen", sa.Date, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_jobs_url_key", "jobs", ["url_key"])
    op.create_table(
        "events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("job_key", sa.String(16), sa.ForeignKey("jobs.key"), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("note", sa.Text, nullable=False),
    )
    op.create_index("ix_events_job_key", "events", ["job_key"])
    op.create_table(
        "runs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched", sa.Integer, nullable=False),
        sa.Column("relevant", sa.Integer, nullable=False),
        sa.Column("tailored", sa.Integer, nullable=False),
        sa.Column("sources", sa.Text, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("runs")
    op.drop_index("ix_events_job_key", "events")
    op.drop_table("events")
    op.drop_index("ix_jobs_url_key", "jobs")
    op.drop_table("jobs")
