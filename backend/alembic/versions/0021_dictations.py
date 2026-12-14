"""Add temporary asynchronous chat dictations."""

import sqlalchemy as sa

from alembic import op
from app.config import get_settings

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def _app_role() -> str:
    role = get_settings().app_db_user
    if not role.replace("_", "").isalnum():
        raise ValueError("APP_DB_USER may only contain letters, digits and underscores")
    return role


def upgrade() -> None:
    op.create_table(
        "dictations",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "conversation_id", sa.String(26), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("audio_key", sa.String(255), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("language", sa.String(10)),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_segments", sa.Integer(), server_default="0", nullable=False),
        sa.Column("transcript", sa.Text()),
        sa.Column("error_code", sa.String(50)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'transcribing', 'ready', 'failed')", name="dictation_status"),
    )
    op.create_index("ix_dictations_user_id", "dictations", ["user_id"])
    op.create_index("ix_dictations_conversation_id", "dictations", ["conversation_id"])
    op.create_index("ix_dictations_created_at", "dictations", ["created_at"])
    role = _app_role()
    op.execute("ALTER TABLE dictations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE dictations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY dictations_owner ON dictations "
        "USING (user_id = current_setting('app.user_id', true)) "
        "WITH CHECK (user_id = current_setting('app.user_id', true))"
    )
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON dictations TO "{role}"')


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS dictations_owner ON dictations")
    op.drop_table("dictations")
