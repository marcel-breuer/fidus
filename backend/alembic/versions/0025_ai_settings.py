"""Store owner-scoped AI function preferences and encrypted provider keys."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.config import get_settings

revision = "0025"
down_revision = "0024"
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
    provider = postgresql.ENUM("openai", "openrouter", name="ai_provider", create_type=False)
    function = postgresql.ENUM(
        "chat", "vision", "summary", "embedding", "transcription", "speech", "web_search",
        name="ai_function", create_type=False,
    )
    provider.create(op.get_bind(), checkfirst=True)
    function.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "user_ai_keys",
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("provider", provider, primary_key=True),
        sa.Column("api_key_encrypted", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "user_ai_functions",
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("function", function, primary_key=True),
        sa.Column("provider", provider, nullable=False),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("web_search_enabled", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(function = 'web_search' AND web_search_enabled IS NOT NULL) OR "
            "(function <> 'web_search' AND web_search_enabled IS NULL)",
            name="ck_user_ai_functions_web_search_enabled_only",
        ),
    )
    op.create_index("ix_user_ai_functions_user_id", "user_ai_functions", ["user_id"])
    _protect_table("user_ai_keys")
    _protect_table("user_ai_functions")
    role = _app_role()
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON user_ai_keys TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON user_ai_functions TO "{role}"')


def downgrade() -> None:
    op.drop_table("user_ai_functions")
    op.drop_table("user_ai_keys")
    postgresql.ENUM(name="ai_function").drop(op.get_bind(), checkfirst=True)
    postgresql.ENUM(name="ai_provider").drop(op.get_bind(), checkfirst=True)
