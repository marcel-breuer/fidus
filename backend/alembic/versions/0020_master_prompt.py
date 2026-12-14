"""Add the editable per-user master prompt."""

import sqlalchemy as sa

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_settings", sa.Column("master_prompt", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_agent_settings_master_prompt_length",
        "agent_settings",
        "master_prompt IS NULL OR length(btrim(master_prompt)) BETWEEN 1 AND 5000",
    )


def downgrade() -> None:
    op.drop_constraint("ck_agent_settings_master_prompt_length", "agent_settings", type_="check")
    op.drop_column("agent_settings", "master_prompt")
