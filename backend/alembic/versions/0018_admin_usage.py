"""Add the reviewed admin-only aggregate usage view."""

from alembic import op
from app.config import get_settings

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def _app_role() -> str:
    role = get_settings().app_db_user
    if not role.replace("_", "").isalnum():
        raise ValueError("APP_DB_USER may only contain letters, digits and underscores")
    return role


def upgrade() -> None:
    op.execute(
        """CREATE FUNCTION admin_list_usage(
            p_days integer, p_after_email text, p_row_limit integer
        ) RETURNS TABLE(
            email text, chat_requests bigint, input_tokens bigint, output_tokens bigint,
            transcription_seconds bigint, embedding_chunks bigint, mcp_calls bigint
        ) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT u.email,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'chat_requests'), 0)::bigint,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'input_tokens'), 0)::bigint,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'output_tokens'), 0)::bigint,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'transcription_seconds'), 0)::bigint,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'embedding_chunks'), 0)::bigint,
                COALESCE(sum(r.quantity) FILTER (WHERE r.metric = 'mcp_calls'), 0)::bigint
            FROM public.users AS u
            LEFT JOIN public.usage_records AS r
              ON r.user_id = u.id
             AND r.day BETWEEN (now() AT TIME ZONE 'UTC')::date - (LEAST(GREATEST(p_days, 1), 90) - 1)
                            AND (now() AT TIME ZONE 'UTC')::date
            WHERE EXISTS (
                SELECT 1 FROM public.users AS admin
                WHERE admin.id = current_setting('app.user_id', true)
                  AND admin.is_superuser AND admin.is_active
            )
              AND (p_after_email IS NULL OR u.email > p_after_email)
            GROUP BY u.id, u.email
            ORDER BY u.email
            LIMIT LEAST(GREATEST(p_row_limit, 1), 101)
        $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION admin_list_usage(integer, text, integer) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION admin_list_usage(integer, text, integer) TO "{_app_role()}"')


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS admin_list_usage(integer, text, integer)")
