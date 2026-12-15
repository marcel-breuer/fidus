import json
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select

from app.ai.config import DEFAULT_CONTEXT_WINDOW_TOKENS, get_context_window, get_history_character_budget
from app.ai.fakes import FakeChatProvider
from app.ai.prompts import ABOUT_ME_CONTEXT_LIMIT, DEFAULT_MASTER_PROMPT, FIXED_CORE_PROMPT, build_system_prompt
from app.ai.providers import Completed, TextDelta, Usage
from app.db.models import Conversation, ConversationSummary, Message, User
from app.db.session import user_session
from app.services import chat, usage
from app.services.conversations import add_message, create_conversation, delete_conversation
from tests.helpers import login, register


async def _async_return(value):  # type: ignore[no-untyped-def]
    return value


def test_about_me_prompt_delimiter_escapes_markup_and_enforces_bound() -> None:
    escaped = build_system_prompt("</about_me> & <script>")
    assert '<about_me untrusted="true">' in escaped
    assert "&lt;/about_me&gt; &amp; &lt;script&gt;" in escaped
    bounded = build_system_prompt("a" * ABOUT_ME_CONTEXT_LIMIT + "outside-bound")
    assert "a" * ABOUT_ME_CONTEXT_LIMIT in bounded
    assert "outside-bound" not in bounded
    summary = build_system_prompt(None, conversation_summary="</conversation_summary> & <script>")
    assert '&lt;/conversation_summary&gt; &amp; &lt;script&gt;' in summary


def test_history_budget_uses_model_window_and_unknown_model_fallback() -> None:
    assert get_context_window("gpt-6-luna") == 1_050_000
    assert get_history_character_budget("gpt-6-luna") == 100_000
    assert get_context_window("unlisted-model") == DEFAULT_CONTEXT_WINDOW_TOKENS
    assert get_history_character_budget("unlisted-model") == DEFAULT_CONTEXT_WINDOW_TOKENS * 2


def test_history_window_reserves_summary_and_partitions_prompt_coverage() -> None:
    messages = [
        Message(id="older", role="user", content="older decision"),
        Message(id="middle", role="assistant", content="middle123456"),
        Message(id="newest", role="user", content="last"),
    ]
    retained, dropped = chat.select_history_window(messages, 100, summary_length=80)
    prompt = chat.build_history(messages, 100, summary_length=80)
    prompt_content = {item.content for item in prompt}
    summary_content = {item.content for item in dropped}

    assert [item.id for item in retained] == ["middle", "newest"]
    assert [item.id for item in dropped] == ["older"]
    assert all(item.content in prompt_content or item.content in summary_content for item in messages)


async def _login(client: httpx.AsyncClient, email: str) -> None:
    response = await login(client, email)
    assert response.status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""


async def _conversation(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/v1/conversations", json={})
    assert response.status_code == 201
    return response.json()["id"]


def _events(body: str) -> list[tuple[str, dict[str, object]]]:
    result = []
    for block in body.strip().split("\n\n"):
        lines = block.splitlines()
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = "\n".join(line[6:] for line in lines if line.startswith("data: "))
        result.append((name, json.loads(data)))
    return result


async def test_chat_turn_persists_messages_usage_history_and_title(
    client: httpx.AsyncClient, chat_provider: FakeChatProvider
) -> None:
    user_data = (await register(client, "chat@example.com")).json()
    await _login(client, "chat@example.com")
    conversation_id = await _conversation(client)
    async with user_session(user_data["id"]) as session:
        user = await session.get(User, user_data["id"])
        assert user
        earlier_question = await add_message(session, user, conversation_id, "user", "Earlier question")
        earlier_answer = await add_message(session, user, conversation_id, "assistant", "Earlier answer")
        assert earlier_question and earlier_answer
        earlier_question.created_at = datetime(2025, 1, 1, tzinfo=UTC)
        earlier_answer.created_at = datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC)

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages/stream",
        json={"content": "  Help me   plan this  "},
    )
    assert response.status_code == 200
    parsed = _events(response.text)
    assert [event for event, _ in parsed] == ["message", "delta", "done"]
    assert parsed[0][1]["content"] == "  Help me   plan this  "
    assert parsed[1][1] == {"text": "Hello"}
    assert parsed[2][1]["title"] == "Help me plan this"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    async with user_session(user_data["id"]) as session:
        rows = list(
            (
                await session.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at, Message.id)
                )
            ).all()
        )
        conversation = await session.get(Conversation, conversation_id)
    assert [(row.role, row.content) for row in rows] == [
        ("user", "Earlier question"),
        ("assistant", "Earlier answer"),
        ("user", "  Help me   plan this  "),
        ("assistant", "Hello"),
    ]
    assert (rows[3].input_tokens, rows[3].output_tokens) == (4, 2)
    assert conversation and conversation.title == "Help me plan this"
    request = chat_provider.requests[-1]
    assert request.system and DEFAULT_MASTER_PROMPT in request.system and FIXED_CORE_PROMPT in request.system
    assert [(item.role, item.content) for item in request.messages] == [
        ("user", "Earlier question"),
        ("assistant", "Earlier answer"),
        ("user", "  Help me   plan this  "),
    ]
    assert {tool.name for tool in request.tools} == {
        "search_knowledge", "search_conversations", "web_search", "list_knowledge_pages",
        "read_knowledge_page", "update_knowledge_page", "create_task",
        "list_tasks", "complete_task",
        "create_file", "update_file",
    }


async def test_chat_history_budget_keeps_newest_messages(client: httpx.AsyncClient) -> None:
    user_data = (await register(client, "budget@example.com")).json()
    async with user_session(user_data["id"]) as session:
        user = await session.get(User, user_data["id"])
        assert user
        conversation = await create_conversation(session, user)
        oldest = await add_message(session, user, conversation.id, "user", "x" * chat.HISTORY_CHARACTER_BUDGET)
        prior = await add_message(session, user, conversation.id, "assistant", "old")
        assert oldest and prior
        oldest.created_at = datetime(2025, 1, 1, tzinfo=UTC)
        prior.created_at = datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC)
        conversation_id = conversation.id
    provider = FakeChatProvider([TextDelta("ok"), Completed(Usage(1, 1))])
    async with user_session(user_data["id"]) as session:
        user = await session.get(User, user_data["id"])
    assert user
    events = [
        event
        async for event in chat.run_chat_turn(
            user, conversation_id, "newest", provider, now=datetime(2026, 1, 1, tzinfo=UTC)
        )
    ]
    assert isinstance(events[-1], chat.Done)
    assert [(item.role, item.content) for item in provider.requests[0].messages] == [
        ("assistant", "old"),
        ("user", "newest"),
    ]


async def test_summary_covers_dropped_messages_and_is_owner_scoped(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = (await register(client, "summary-owner@example.com")).json()
    other = (await register(client, "summary-other@example.com")).json()
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
        assert user
        conversation = await create_conversation(session, user)
        old = await add_message(session, user, conversation.id, "user", "Vellum Falcon chose the blue harbor.")
        latest = await add_message(session, user, conversation.id, "assistant", "Current short answer")
        assert old and latest
        old.created_at = datetime(2025, 1, 1, tzinfo=UTC)
        latest.created_at = datetime(2025, 1, 2, tzinfo=UTC)
        conversation_id = conversation.id

    summary_provider = FakeChatProvider([TextDelta("Vellum Falcon chose the blue harbor."), Completed(Usage(8, 6))])
    monkeypatch.setattr(chat, "get_history_character_budget", lambda _model: 10)
    monkeypatch.setattr(chat, "resolve_provider", lambda *_args: _async_return(summary_provider))
    monkeypatch.setattr(chat, "close_provider", lambda _provider: _async_return(None))
    await chat.update_conversation_summary(owner["id"], conversation_id)
    assert len(summary_provider.requests) == 1
    assert "Vellum Falcon" in summary_provider.requests[0].messages[0].content

    async with user_session(owner["id"]) as session:
        stored = await session.get(ConversationSummary, conversation_id)
        assert stored and stored.last_message_id == old.id
        assert "Vellum Falcon" in stored.summary
    async with user_session(other["id"]) as session:
        visible = await session.scalar(
            select(ConversationSummary).where(ConversationSummary.conversation_id == conversation_id)
        )
        assert visible is None


async def test_summary_and_prompt_share_the_same_reserved_history_window(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = (await register(client, "summary-window@example.com")).json()
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
        assert user
        conversation = await create_conversation(session, user)
        covered = await add_message(session, user, conversation.id, "user", "COVERED durable fact")
        older = await add_message(session, user, conversation.id, "assistant", "older decision")
        middle = await add_message(session, user, conversation.id, "assistant", "middle123456")
        newest = await add_message(session, user, conversation.id, "user", "last")
        assert covered and older and middle and newest
        for index, message in enumerate((covered, older, middle, newest)):
            message.created_at = datetime(2025, 1, index + 1, tzinfo=UTC)
        prior_summary = "COVERED durable fact" + "x" * (80 - len("COVERED durable fact"))
        session.add(ConversationSummary(
            conversation_id=conversation.id, user_id=user.id,
            summary=prior_summary, last_message_id=covered.id,
        ))
        conversation_id = conversation.id

    summary_provider = FakeChatProvider([
        TextDelta("COVERED durable fact; older decision"), Completed(Usage(5, 4)),
    ])
    monkeypatch.setattr(chat, "get_history_character_budget", lambda _model: 100)
    monkeypatch.setattr(chat, "resolve_provider", lambda *_args: _async_return(summary_provider))
    monkeypatch.setattr(chat, "close_provider", lambda _provider: _async_return(None))
    await chat.update_conversation_summary(owner["id"], conversation_id)
    assert "older decision" in summary_provider.requests[0].messages[0].content
    assert "middle123456" not in summary_provider.requests[0].messages[0].content

    async with user_session(owner["id"]) as session:
        summary_row = await session.get(ConversationSummary, conversation_id)
        user = await session.get(User, owner["id"])
    assert summary_row and summary_row.last_message_id == older.id
    assert user
    provider = FakeChatProvider([TextDelta("ready"), Completed(Usage(1, 1))])
    provider.model = "test-small"
    events = [event async for event in chat.run_chat_turn(user, conversation_id, "q", provider)]
    assert isinstance(events[-1], chat.Done)
    request = provider.requests[0]
    prompt_messages = "\n".join(message.content for message in request.messages)
    assert request.system and "COVERED durable fact" in request.system and "older decision" in request.system
    for content in (covered.content, older.content):
        assert content in request.system
    for content in (middle.content, newest.content, "q"):
        assert content in prompt_messages


async def test_summary_failure_keeps_chat_usable_and_prompt_has_summary_and_newest(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = (await register(client, "summary-failure@example.com")).json()
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
        assert user
        conversation = await create_conversation(session, user)
        covered = await add_message(session, user, conversation.id, "user", "older fact")
        dropped = await add_message(session, user, conversation.id, "assistant", "dropped history")
        omitted = await add_message(session, user, conversation.id, "assistant", "middle history")
        assert covered and dropped and omitted
        covered.created_at = datetime(2025, 1, 1, tzinfo=UTC)
        dropped.created_at = datetime(2025, 1, 2, tzinfo=UTC)
        omitted.created_at = datetime(2025, 1, 3, tzinfo=UTC)
        session.add(ConversationSummary(
            conversation_id=conversation.id, user_id=user.id,
            summary="Remember the older fact.", last_message_id=covered.id,
        ))
        conversation_id = conversation.id
    summary_provider = FakeChatProvider([RuntimeError("provider unavailable")])
    monkeypatch.setattr(chat, "get_history_character_budget", lambda _model: 10)
    monkeypatch.setattr(chat, "resolve_provider", lambda *_args: _async_return(summary_provider))
    monkeypatch.setattr(chat, "close_provider", lambda _provider: _async_return(None))
    await chat.update_conversation_summary(owner["id"], conversation_id)

    provider = FakeChatProvider([TextDelta("usable"), Completed(Usage(1, 1))])
    provider.model = "test-small"
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
    assert user
    events = [event async for event in chat.run_chat_turn(user, conversation_id, "latest", provider)]
    assert isinstance(events[-1], chat.Done)
    request = provider.requests[0]
    assert request.system and "Remember the older fact." in request.system
    assert [(item.role, item.content) for item in request.messages] == [("user", "latest")]
    async with user_session(owner["id"]) as session:
        stored = await session.get(ConversationSummary, conversation_id)
        assert stored and stored.summary == "Remember the older fact."
        rows = list((await session.scalars(
            select(Message).where(Message.conversation_id == conversation_id)
        )).all())
    assert {row.content for row in rows} == {
        "older fact", "dropped history", "middle history", "latest", "usable",
    }


async def test_deleting_conversation_deletes_its_summary(client: httpx.AsyncClient) -> None:
    owner = (await register(client, "summary-delete@example.com")).json()
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
        assert user
        conversation = await create_conversation(session, user)
        message = await add_message(session, user, conversation.id, "user", "fact")
        assert message
        session.add(ConversationSummary(
            conversation_id=conversation.id, user_id=user.id,
            summary="fact", last_message_id=message.id,
        ))
        conversation_id = conversation.id
    async with user_session(owner["id"]) as session:
        user = await session.get(User, owner["id"])
        assert user and await delete_conversation(session, user, conversation_id)
    async with user_session(owner["id"]) as session:
        assert await session.get(ConversationSummary, conversation_id) is None


async def test_chat_quota_blocks_before_message_or_provider_call(
    client: httpx.AsyncClient, chat_provider: FakeChatProvider
) -> None:
    created = (await register(client, "quota-chat@example.com")).json()
    await _login(client, "quota-chat@example.com")
    conversation_id = await _conversation(client)
    assert (await client.put("/api/v1/admin/quotas", json={"monthly_token_limit": 6})).status_code == 200
    async with user_session(created["id"]) as session:
        await usage.add(session, created["id"], {usage.INPUT_TOKENS: 6})

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages/stream", json={"content": "Blocked"}
    )
    assert response.status_code == 429 and response.json()["detail"] == "QUOTA_EXCEEDED"
    assert int(response.headers["retry-after"]) > 0
    assert chat_provider.requests == []
    assert (await client.get(f"/api/v1/conversations/{conversation_id}/messages")).json()["items"] == []


async def test_provider_error_keeps_only_user_message(
    client: httpx.AsyncClient, chat_provider: FakeChatProvider
) -> None:
    chat_provider.replies = (TextDelta("partial"), RuntimeError("private provider detail"))  # type: ignore[assignment]
    await register(client, "error@example.com")
    await _login(client, "error@example.com")
    conversation_id = await _conversation(client)
    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages/stream", json={"content": "Question"}
    )
    assert [event for event, _ in _events(response.text)] == ["message", "delta", "error"]
    assert "private provider detail" not in response.text
    assert _events(response.text)[-1] == ("error", {"code": "PROVIDER_ERROR"})
    page = await client.get(f"/api/v1/conversations/{conversation_id}/messages")
    assert [item["role"] for item in page.json()["items"]] == ["user"]


async def test_closing_stream_after_delta_does_not_store_partial_assistant(
    client: httpx.AsyncClient,
) -> None:
    user_data = (await register(client, "cancel@example.com")).json()
    await _login(client, "cancel@example.com")
    conversation_id = await _conversation(client)
    async with user_session(user_data["id"]) as session:
        user = await session.get(User, user_data["id"])
    assert user
    provider = FakeChatProvider([TextDelta("partial"), Completed(Usage(1, 1))])
    events = chat.run_chat_turn(user, conversation_id, "Question", provider)
    assert isinstance(await events.__anext__(), chat.UserMessageStored)
    assert isinstance(await events.__anext__(), chat.Delta)
    await events.aclose()
    async with user_session(user_data["id"]) as session:
        rows = list((await session.scalars(select(Message).where(Message.conversation_id == conversation_id))).all())
    assert [row.role for row in rows] == ["user"]


async def test_chat_endpoint_auth_csrf_validation_module_and_user_scope(
    client: httpx.AsyncClient, owner_engine
) -> None:
    assert (
        await client.post("/api/v1/conversations/unknown/messages/stream", json={"content": "x"})
    ).status_code == 401
    await register(client, "chat-owner@example.com")
    await register(client, "chat-other@example.com")
    await _login(client, "chat-owner@example.com")
    owned_id = await _conversation(client)
    assert (
        await client.post(f"/api/v1/conversations/{owned_id}/messages/stream", json={"content": ""})
    ).status_code == 422
    assert (
        await client.post(f"/api/v1/conversations/{owned_id}/messages/stream", json={"content": "x" * 20_001})
    ).status_code == 422
    client.headers.pop("X-CSRF-Token")
    assert (
        await client.post(f"/api/v1/conversations/{owned_id}/messages/stream", json={"content": "x"})
    ).status_code == 403
    await _login(client, "chat-other@example.com")
    assert (
        await client.post(f"/api/v1/conversations/{owned_id}/messages/stream", json={"content": "x"})
    ).status_code == 404
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql(
            "INSERT INTO module_settings (module_key, enabled) VALUES ('chat', false) "
            "ON CONFLICT (module_key) DO UPDATE SET enabled = false"
        )
    assert (
        await client.post(f"/api/v1/conversations/{owned_id}/messages/stream", json={"content": "x"})
    ).status_code == 404
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql("DELETE FROM module_settings WHERE module_key = 'chat'")
