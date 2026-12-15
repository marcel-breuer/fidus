"""Track active embedding models and stage replacement vectors per owner."""

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op
from app.config import get_settings

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def _protect_table(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} "
        "USING (user_id = current_setting('app.user_id', true)) "
        "WITH CHECK (user_id = current_setting('app.user_id', true))"
    )


def _app_role() -> str:
    role = get_settings().app_db_user
    if not role.replace("_", "").isalnum():
        raise ValueError("APP_DB_USER may only contain letters, digits and underscores")
    return role


def upgrade() -> None:
    provider = postgresql.ENUM("openai", "openrouter", name="ai_provider", create_type=False)
    op.create_unique_constraint("uq_chunks_user_id_id", "chunks", ["user_id", "id"])
    op.create_table(
        "user_embedding_indexes",
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("active_provider", provider, nullable=False),
        sa.Column("active_model", sa.String(128), nullable=False),
        sa.Column("target_provider", provider, nullable=True),
        sa.Column("target_model", sa.String(128), nullable=True),
        sa.Column("status", sa.String(20), server_default="completed", nullable=False),
        sa.Column("processed_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="ck_user_embedding_indexes_status",
        ),
        sa.CheckConstraint(
            "processed_chunks >= 0 AND total_chunks >= 0 AND retry_count >= 0",
            name="ck_user_embedding_indexes_progress",
        ),
    )
    op.create_table(
        "embedding_reindex_chunks",
        sa.Column("user_id", sa.String(26), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("chunk_id", sa.String(26), primary_key=True),
        sa.Column("embedding", Vector(1536), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "chunk_id"], ["chunks.user_id", "chunks.id"], ondelete="CASCADE",
            name="fk_embedding_reindex_chunks_owner_chunk",
        ),
    )
    _protect_table("user_embedding_indexes")
    _protect_table("embedding_reindex_chunks")
    role = _app_role()
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON user_embedding_indexes TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON embedding_reindex_chunks TO "{role}"')


def downgrade() -> None:
    op.drop_table("embedding_reindex_chunks")
    op.drop_table("user_embedding_indexes")
    op.drop_constraint("uq_chunks_user_id_id", "chunks", type_="unique")
