from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text

from app.db.models import User
from app.db.session import user_session
from app.services import pagination, usage
from tests.helpers import PASSWORD, register


async def _login(client: httpx.AsyncClient, email: str) -> None:
    response = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": PASSWORD}
    )
    assert response.status_code == 204


async def test_admin_usage_aggregates_only_requested_days_and_paginates(
    client: httpx.AsyncClient,
) -> None:
    admin = await register(client, "admin@example.com")
    member = await register(client, "member@example.com")
    await register(client, "zero@example.com")
    await _login(client, "admin@example.com")

    today = datetime.now(UTC).date()
    async with user_session(admin.json()["id"]) as session:
        await usage.add(session, admin.json()["id"], {usage.CHAT_REQUESTS: 2}, today)
    async with user_session(member.json()["id"]) as session:
        await usage.add(
            session,
            member.json()["id"],
            {
                usage.CHAT_REQUESTS: 3,
                usage.INPUT_TOKENS: 120,
                usage.OUTPUT_TOKENS: 80,
                usage.TRANSCRIPTION_SECONDS: 61,
                usage.EMBEDDING_CHUNKS: 4,
                usage.MCP_CALLS: 5,
            },
            today,
        )
        await usage.add(session, member.json()["id"], {usage.CHAT_REQUESTS: 99}, today - timedelta(days=7))

    first = await client.get("/api/v1/admin/usage", params={"days": 7})
    assert first.status_code == 200
    assert first.json()["items"][0] == {
        "email": "admin@example.com",
        "chat_requests": 2,
        "input_tokens": 0,
        "output_tokens": 0,
        "transcription_seconds": 0,
        "embedding_chunks": 0,
        "mcp_calls": 0,
    }
    assert first.json()["next_cursor"] is None

    second = await client.get(
        "/api/v1/admin/usage",
        params={"days": 7, "cursor": pagination.encode_value_cursor("admin@example.com")},
    )
    assert second.json()["items"][0] == {
        "email": "member@example.com",
        "chat_requests": 3,
        "input_tokens": 120,
        "output_tokens": 80,
        "transcription_seconds": 61,
        "embedding_chunks": 4,
        "mcp_calls": 5,
    }
    assert second.json()["items"][1] == {
        "email": "zero@example.com",
        "chat_requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "transcription_seconds": 0,
        "embedding_chunks": 0,
        "mcp_calls": 0,
    }
    assert second.json()["next_cursor"] is None
    assert set(first.json()["items"][0]) == {
        "email", "chat_requests", "input_tokens", "output_tokens",
        "transcription_seconds", "embedding_chunks", "mcp_calls",
    }


async def test_admin_usage_rejects_anonymous_and_non_admin(client: httpx.AsyncClient) -> None:
    await register(client, "admin@example.com")
    await register(client, "member@example.com")
    anonymous = httpx.AsyncClient(transport=client._transport, base_url="http://test")
    assert (await anonymous.get("/api/v1/admin/usage")).status_code == 401
    await _login(client, "member@example.com")
    assert (await client.get("/api/v1/admin/usage")).status_code == 403


async def test_admin_usage_days_are_bounded(client: httpx.AsyncClient) -> None:
    await register(client, "admin@example.com")
    await _login(client, "admin@example.com")
    assert (await client.get("/api/v1/admin/usage", params={"days": 0})).status_code == 422
    assert (await client.get("/api/v1/admin/usage", params={"days": 91})).status_code == 422


async def test_admin_usage_rejects_invalid_cursor(client: httpx.AsyncClient) -> None:
    await register(client, "admin@example.com")
    await _login(client, "admin@example.com")
    response = await client.get("/api/v1/admin/usage", params={"cursor": "invalid"})
    assert response.status_code == 400
    assert response.json()["detail"] == "INVALID_CURSOR"


async def test_admin_usage_returns_opaque_next_cursor(client: httpx.AsyncClient, monkeypatch) -> None:
    await register(client, "admin@example.com")
    await _login(client, "admin@example.com")
    received_cursors = []

    async def summaries(session, admin_user, *, days, after_email, limit):
        received_cursors.append(after_email)
        return [] if after_email else [
            {
                "email": f"user{index:03}@example.com",
                "chat_requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "transcription_seconds": 0,
                "embedding_chunks": 0,
                "mcp_calls": 0,
            }
            for index in range(101)
        ]

    monkeypatch.setattr(usage, "admin_summary", summaries)
    response = await client.get("/api/v1/admin/usage")
    cursor = response.json()["next_cursor"]
    assert response.status_code == 200
    assert cursor == pagination.encode_value_cursor("user100@example.com")
    assert "user100@example.com" not in cursor
    long_email = "a@" + "x" * 252
    response = await client.get(
        "/api/v1/admin/usage", params={"cursor": pagination.encode_value_cursor(long_email)}
    )
    assert response.status_code == 200
    assert received_cursors == [None, long_email]


async def test_admin_usage_uses_utc_day_in_non_utc_session(client: httpx.AsyncClient) -> None:
    admin = await register(client, "admin@example.com")
    async with user_session(admin.json()["id"]) as session:
        await session.execute(text("""
            SELECT set_config(
                'TimeZone',
                CASE WHEN EXTRACT(HOUR FROM now() AT TIME ZONE 'UTC') >= 10
                    THEN 'Pacific/Kiritimati' ELSE 'Pacific/Pago_Pago' END,
                true
            )
        """))
        today = await session.scalar(text("SELECT (now() AT TIME ZONE 'UTC')::date"))
        await usage.add(session, admin.json()["id"], {usage.CHAT_REQUESTS: 7}, today)
        admin_user = await session.get(User, admin.json()["id"])
        assert admin_user is not None
        rows = await usage.admin_summary(
            session, admin_user, days=1,
            after_email=None, limit=101,
        )
    assert rows[0]["chat_requests"] == 7


async def test_admin_usage_function_returns_no_rows_without_admin_context(owner_engine) -> None:
    async with owner_engine.connect() as connection:
        count = await connection.scalar(text(
            "SELECT count(*) FROM admin_list_usage(30, NULL, 101)"
        ))
    assert count == 0
