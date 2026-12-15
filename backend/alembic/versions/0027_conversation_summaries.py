"""Store owner-scoped rolling conversation summaries."""

import sqlalchemy as sa

from alembic import op
from app.config import get_settings

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def _app_role() -> str:
    role = get_settings().app_db_user
    if not role.replace("_", "").isalnum():
        raise ValueError("APP_DB_USER may only contain letters, digits and underscores")
    return role


def upgrade() -> None:
    op.create_table(
        "conversation_summaries",
        sa.Column(
            "conversation_id", sa.String(26),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column(
            "user_id", sa.String(26),
            sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "summary", sa.Text(), nullable=False,
        ),
        sa.Column(
            "last_message_id", sa.String(26),
            sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True),
            server_default=sa.func.now(), nullable=False,
        ),
    )
    op.create_index(
        "ix_conversation_summaries_user_id", "conversation_summaries", ["user_id"]
    )
    op.execute("ALTER TABLE conversation_summaries ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE conversation_summaries FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY conversation_summaries_owner ON conversation_summaries "
        "USING (user_id = current_setting('app.user_id', true)) "
        "WITH CHECK (user_id = current_setting('app.user_id', true))"
    )
    op.execute(
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON conversation_summaries TO "{_app_role()}"'
    )


def downgrade() -> None:
    op.drop_table("conversation_summaries")
