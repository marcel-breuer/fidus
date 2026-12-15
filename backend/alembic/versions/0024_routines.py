"""Add owner-scoped assistant routines and execution history."""

import sqlalchemy as sa

from alembic import op
from app.config import get_settings

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def _app_role() -> str:
    role = get_settings().app_db_user
    if not role.replace("_", "").isalnum():
        raise ValueError("APP_DB_USER may only contain letters, digits and underscores")
    return role


def _protect_table(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} "
        "USING (user_id = current_setting('app.user_id', true)) "
        "WITH CHECK (user_id = current_setting('app.user_id', true))"
    )


def upgrade() -> None:
    op.create_table(
        "routines",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("schedule_type", sa.String(16), nullable=False),
        sa.Column("schedule_time", sa.Time(), nullable=True),
        sa.Column("weekday", sa.Integer(), nullable=True),
        sa.Column("cron_expression", sa.String(100), nullable=True),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("web_search", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("schedule_type IN ('daily', 'weekly', 'weekdays', 'cron')", name="schedule_type"),
        sa.CheckConstraint("weekday IS NULL OR weekday BETWEEN 0 AND 6", name="weekday"),
        sa.CheckConstraint(
            "last_status IS NULL OR last_status IN ('queued', 'running', 'completed', 'skipped', 'failed')",
            name="last_status",
        ),
        sa.CheckConstraint(
            "(schedule_type = 'daily' AND schedule_time IS NOT NULL AND weekday IS NULL "
            "AND cron_expression IS NULL) OR "
            "(schedule_type = 'weekly' AND schedule_time IS NOT NULL AND weekday BETWEEN 0 AND 6 "
            "AND cron_expression IS NULL) OR "
            "(schedule_type = 'weekdays' AND schedule_time IS NOT NULL AND weekday IS NULL "
            "AND cron_expression IS NULL) OR "
            "(schedule_type = 'cron' AND schedule_time IS NULL AND weekday IS NULL AND cron_expression IS NOT NULL)",
            name="schedule_fields",
        ),
    )
    op.create_index("ix_routines_user_id", "routines", ["user_id"])
    op.create_index("ix_routines_due", "routines", ["enabled", "next_run_at"])
    _protect_table("routines")

    op.create_table(
        "routine_runs",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("routine_id", sa.String(26), sa.ForeignKey("routines.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "conversation_id", sa.String(26), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("run_kind", sa.String(16), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), server_default="queued", nullable=False),
        sa.Column("skip_reason", sa.String(40), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("run_kind IN ('scheduled', 'manual')", name="run_kind"),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'skipped', 'failed')", name="status"),
    )
    op.create_index("ix_routine_runs_user_id", "routine_runs", ["user_id"])
    op.create_index("ix_routine_runs_routine_id", "routine_runs", ["routine_id"])
    op.create_index("ix_routine_runs_conversation_id", "routine_runs", ["conversation_id"])
    op.create_index("ix_routine_runs_user_created", "routine_runs", ["user_id", "created_at", "id"])
    op.create_index(
        "uq_routine_runs_scheduled_for",
        "routine_runs",
        ["routine_id", "scheduled_for"],
        unique=True,
        postgresql_where=sa.text("run_kind = 'scheduled'"),
    )
    _protect_table("routine_runs")
    role = _app_role()
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON routines TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON routine_runs TO "{role}"')


def downgrade() -> None:
    op.drop_table("routine_runs")
    op.drop_table("routines")
