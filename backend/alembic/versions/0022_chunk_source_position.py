"""Store source positions for searchable chunks."""

import sqlalchemy as sa

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chunks", sa.Column("source_position", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("chunks", "source_position")
