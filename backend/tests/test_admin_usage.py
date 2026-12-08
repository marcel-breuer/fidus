from datetime import date, timedelta

import httpx
from sqlalchemy import text

from app.db.session import user_session
from app.services import usage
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

    today = date.today()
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
        "/api/v1/admin/usage", params={"days": 7, "cursor": "admin@example.com"}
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


async def test_admin_usage_function_returns_no_rows_without_admin_context(owner_engine) -> None:
    async with owner_engine.connect() as connection:
        count = await connection.scalar(text(
            "SELECT count(*) FROM admin_list_usage(30, NULL, 101)"
        ))
    assert count == 0
