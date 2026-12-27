from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, text

from app.ai import provider_factory
from app.ai.config import get_context_window, get_model_config
from app.db.models import AIFunction, AIProvider, User, UserAIFunction, UserAIKey, UserEmbeddingIndex
from app.db.session import system_session, user_session
from app.services import ai_settings, instance_settings
from app.services.ai_settings import DefaultConnectionTester
from tests.conftest import FakeConnectionTester
from tests.helpers import PASSWORD, register


async def test_openrouter_speech_connection_test_uses_published_voice() -> None:
    calls = []

    class Client:
        async def get(self, path, *, cast_to):
            calls.append(("get", path))
            return {"output_modalities": [{
                "type": "speech",
                "supported_parameters": {"voice": {"type": "enum", "values": ["Zephyr"]}},
            }]}

        class Speech:
            async def create(self, **kwargs):
                calls.append(("speech", kwargs))

        audio = SimpleNamespace(speech=Speech())

    await ai_settings.DefaultConnectionTester().test(
        AIProvider.OPENROUTER, AIFunction.SPEECH, "google/gemini-3.8-flash-lite-tts", Client()
    )
    assert calls == [
        ("get", "/audio/speech/models/google/gemini-3.8-flash-lite-tts"),
        ("speech", {
            "model": "google/gemini-3.8-flash-lite-tts",
            "input": "OK.",
            "voice": "Zephyr",
            "response_format": "pcm",
        }),
    ]


@pytest.mark.parametrize("function", [AIFunction.CHAT, AIFunction.SUMMARY])
async def test_openai_connection_test_uses_responses_api(function: AIFunction) -> None:
    calls: list[dict[str, object]] = []

    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)

    client = SimpleNamespace(responses=Responses())
    await DefaultConnectionTester().test(AIProvider.OPENAI, function, "gpt-6-luna", client)
    assert calls == [{"model": "gpt-6-luna", "input": "Reply with OK.", "max_output_tokens": 16}]


async def test_openai_vision_connection_test_uses_responses_image_input() -> None:
    calls: list[dict[str, object]] = []

    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)

    client = SimpleNamespace(responses=Responses())
    await DefaultConnectionTester().test(AIProvider.OPENAI, AIFunction.VISION, "vision-model", client)
    call = calls[0]
    assert call["model"] == "vision-model" and call["max_output_tokens"] == 16
    assert call["input"][0]["content"][0] == {"type": "input_text", "text": "Describe this image in one word."}
    assert call["input"][0]["content"][1]["type"] == "input_image"


async def test_openrouter_chat_connection_test_uses_sixteen_output_tokens() -> None:
    calls: list[dict[str, object]] = []

    class Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    await DefaultConnectionTester().test(AIProvider.OPENROUTER, AIFunction.CHAT, "router/model", client)
    assert calls[0]["model"] == "router/model" and calls[0]["max_tokens"] == 16


async def test_transcription_connection_test_requests_json() -> None:
    calls: list[dict[str, object]] = []

    class Transcriptions:
        async def create(self, **kwargs):
            calls.append(kwargs)

    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=Transcriptions()))
    await DefaultConnectionTester().test(AIProvider.OPENAI, AIFunction.TRANSCRIPTION, "gpt-transcribe", client)
    assert calls[0]["response_format"] == "json"


@pytest.mark.parametrize("status", ["failed", "incomplete", "cancelled"])
async def test_realtime_connection_test_rejects_non_completed_status(status: str) -> None:
    class Connection:
        session = SimpleNamespace(update=_return_none)
        conversation = SimpleNamespace(item=SimpleNamespace(create=_return_none))
        response = SimpleNamespace(create=_return_none)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def __aiter__(self):
            async def events():
                yield SimpleNamespace(type="response.done", response=SimpleNamespace(status=status))

            return events()

    def connect(model: str) -> Connection:
        return Connection()

    with pytest.raises(RuntimeError, match="Connection failed"):
        client = SimpleNamespace(realtime=SimpleNamespace(connect=connect))
        await DefaultConnectionTester().test(
            AIProvider.OPENAI, AIFunction.SPEECH, "realtime-model", client
        )


async def _return_none(**kwargs):
    return None


async def _login(client: httpx.AsyncClient, email: str) -> str:
    response = await register(client, email)
    assert response.status_code == 201
    user_id = response.json()["id"]
    logged_in = await client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
    assert logged_in.status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""
    return user_id


async def test_defaults_updates_and_reset_are_available_without_returning_keys(
    client: httpx.AsyncClient,
) -> None:
    router_defaults = get_model_config().openrouter
    assert router_defaults.chat == "openai/gpt-6-luna"
    assert router_defaults.vision == "openai/gpt-6-luna"
    assert router_defaults.summary == "openai/gpt-6-luna"
    assert router_defaults.speech == "google/gemini-3.8-flash-lite-tts"
    assert get_context_window("openai/gpt-6-luna") == get_context_window("gpt-6-luna")
    await _login(client, "ai-settings-defaults@example.com")
    defaults = (await client.get("/api/v1/ai-settings")).json()
    assert set(defaults["functions"]) == {item.value for item in AIFunction}
    assert defaults["functions"]["chat"]["model"] == "gpt-6-luna"
    assert defaults["functions"]["summary"]["default_model"] == defaults["functions"]["chat"]["default_model"]
    assert defaults["functions"]["vision"]["default_model"] == defaults["functions"]["chat"]["default_model"]
    assert defaults["functions"]["web_search"]["enabled"] is True
    assert defaults["functions"]["transcription"]["allowed_providers"] == ["openai", "openrouter"]
    assert defaults["functions"]["speech"]["allowed_providers"] == ["openai", "openrouter"]
    assert defaults["functions"]["web_search"]["allowed_providers"] == ["openai", "openrouter"]
    assert defaults["providers"] == {"openai": {"has_key": False}, "openrouter": {"has_key": False}}
    assert defaults["allow_user_ai_keys"] is True
    assert defaults["allow_server_key_fallback"] is True

    changed = await client.put(
        "/api/v1/ai-settings/functions/chat",
        json={"provider": "openrouter", "model": "openai/gpt-4o-mini"},
    )
    assert changed.status_code == 200
    assert changed.json()["provider"] == "openrouter"
    assert changed.json()["model"] == "openai/gpt-4o-mini"
    reset = await client.delete("/api/v1/ai-settings/functions/chat")
    assert reset.status_code == 200
    assert reset.json()["provider"] == "openai"
    assert reset.json()["model"] == "gpt-6-luna"


@pytest.mark.parametrize(
    "function,provider,model,enabled",
    [
        ("chat", "openrouter", "invalid-no-vendor", None),
        ("chat", "openai", "bad model", None),
        ("chat", "openai", "x" * (ai_settings.MAX_MODEL_LENGTH + 1), None),
    ],
)
async def test_function_settings_reject_unsupported_provider_or_model(
    client: httpx.AsyncClient, function: str, provider: str, model: str, enabled: bool | None,
) -> None:
    await _login(client, "ai-settings-invalid@example.com")
    response = await client.put(
        f"/api/v1/ai-settings/functions/{function}",
        json={"provider": provider, "model": model, "enabled": enabled},
    )
    assert response.status_code == 422


async def test_embedding_model_dimension_validation_happens_before_persisting(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "ai-embedding-invalid-dimensions@example.com")

    async def resolve_candidate(_session, _user, _function, *, embedding_override):  # type: ignore[no-untyped-def]
        assert embedding_override == (AIProvider.OPENAI, "vendor/short-vector")
        return SimpleNamespace(client=None, model=embedding_override[1], uses_server_key=False)

    class WrongDimensions:
        async def test(self, _provider, _function, _model, _client):  # type: ignore[no-untyped-def]
            return 1535

    monkeypatch.setattr(provider_factory, "resolve_provider", resolve_candidate)
    async with user_session(owner_id) as session:
        user = await session.get(User, owner_id)
        assert user is not None
        with pytest.raises(ai_settings.InvalidAISetting, match="INVALID_EMBEDDING_DIMENSIONS"):
            await ai_settings.update_embedding_function(
                session, user, AIProvider.OPENAI, "vendor/short-vector", WrongDimensions()
            )

    async with user_session(owner_id) as session:
        assert await session.scalar(select(UserAIFunction).where(
            UserAIFunction.user_id == owner_id, UserAIFunction.function == AIFunction.EMBEDDING
        )) is None
        assert await session.get(UserEmbeddingIndex, owner_id) is None


async def test_embedding_settings_keep_active_model_until_reindex_finishes(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "ai-embedding-pending-switch@example.com")

    async def resolve_candidate(_session, _user, _function, *, embedding_override):  # type: ignore[no-untyped-def]
        return SimpleNamespace(client=None, model=embedding_override[1], uses_server_key=False)

    class CorrectDimensions:
        async def test(self, _provider, _function, _model, _client):  # type: ignore[no-untyped-def]
            return 1536

    monkeypatch.setattr(provider_factory, "resolve_provider", resolve_candidate)
    async with user_session(owner_id) as session:
        user = await session.get(User, owner_id)
        assert user is not None
        await ai_settings.update_embedding_function(
            session, user, AIProvider.OPENAI, "text-embedding-3-large", CorrectDimensions()
        )

    async with user_session(owner_id) as session:
        setting = await session.scalar(select(UserAIFunction).where(
            UserAIFunction.user_id == owner_id, UserAIFunction.function == AIFunction.EMBEDDING
        ))
        state = await session.get(UserEmbeddingIndex, owner_id)
        assert setting is not None and setting.model == "text-embedding-3-large"
        assert state is not None and state.status == "queued"
        assert state.active_model == get_model_config().embedding
        assert state.target_model == "text-embedding-3-large"


async def test_get_settings_reports_reindex_only_for_embedding_function(
    client: httpx.AsyncClient,
) -> None:
    owner_id = await _login(client, "ai-embedding-progress@example.com")
    async with user_session(owner_id) as session:
        session.add(UserEmbeddingIndex(
            user_id=owner_id,
            active_provider=AIProvider.OPENAI,
            active_model=get_model_config().embedding,
            target_provider=AIProvider.OPENAI,
            target_model="text-embedding-3-large",
            status="running",
            processed_chunks=3,
            total_chunks=5,
        ))

    response = await client.get("/api/v1/ai-settings")
    assert response.status_code == 200
    functions = response.json()["functions"]
    assert functions["embedding"]["reindex"] == {
        "status": "running",
        "processed_chunks": 3,
        "total_chunks": 5,
        "error_code": None,
    }
    assert all(
        row["reindex"] is None for name, row in functions.items() if name != "embedding"
    )


async def test_web_search_switch_is_stored_and_validated(client: httpx.AsyncClient) -> None:
    await _login(client, "ai-settings-web-search@example.com")
    result = await client.put(
        "/api/v1/ai-settings/functions/web_search",
        json={"provider": "openai", "model": None, "enabled": False},
    )
    assert result.status_code == 200 and result.json()["enabled"] is False
    invalid = await client.put(
        "/api/v1/ai-settings/functions/chat",
        json={"provider": "openai", "model": None, "enabled": True},
    )
    assert invalid.status_code == 422


async def test_key_is_encrypted_and_never_appears_in_response_logs_or_audit(
    client: httpx.AsyncClient, owner_engine, caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = await _login(client, "ai-settings-key@example.com")
    api_key = "sk-provider-private-credential-123456"
    response = await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": api_key})
    assert response.status_code == 200
    assert api_key not in response.text
    assert response.json() == {"provider": "openai", "has_key": True}

    async with owner_engine.connect() as connection:
        stored = await connection.execute(
            text("SELECT api_key_encrypted FROM user_ai_keys WHERE user_id = :user_id"),
            {"user_id": user_id},
        )
        ciphertext = stored.scalar_one()
    assert ciphertext != api_key
    assert api_key not in ciphertext
    assert ai_settings.secrets.decrypt(ciphertext) == api_key

    settings_response = await client.get("/api/v1/ai-settings")
    audit_response = await client.get("/api/v1/agent/audit")
    assert api_key not in settings_response.text
    assert api_key not in audit_response.text
    assert api_key not in caplog.text
    assert [entry["action"] for entry in audit_response.json()] == ["ai_settings.key_set"]


async def test_user_a_cannot_read_or_change_user_b_keys_through_service_or_rest(
    client: httpx.AsyncClient,
) -> None:
    owner_id = await _login(client, "ai-settings-owner@example.com")
    owner_key = "sk-owner-private-credential-123"
    assert (await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": owner_key})).status_code == 200

    client.cookies.clear()
    other_id = await _login(client, "ai-settings-other@example.com")
    assert (await client.get("/api/v1/ai-settings")).json()["providers"]["openai"]["has_key"] is False
    assert (await client.delete("/api/v1/ai-settings/keys/openai")).status_code == 204

    async with user_session(other_id) as session:
        other_user = await session.get(User, other_id)
        assert other_user is not None
        settings = await ai_settings.get_settings_for_user(session, other_user)
        assert settings["providers"]["openai"]["has_key"] is False
        await ai_settings.clear_key(session, other_user, AIProvider.OPENAI)

    async with user_session(owner_id) as session:
        row = await session.scalar(
            select(UserAIKey).where(UserAIKey.user_id == owner_id, UserAIKey.provider == AIProvider.OPENAI)
        )
        assert row is not None and ai_settings.secrets.decrypt(row.api_key_encrypted) == owner_key


async def test_connection_uses_fake_tester_and_rate_limits_per_user(
    client: httpx.AsyncClient, settings, connection_tester: FakeConnectionTester,
) -> None:
    await _login(client, "ai-settings-connection@example.com")
    key = "sk-connection-private-value-123456"
    await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": key})
    settings.ai_settings_test_connection_rate_limit_requests = 1

    tested = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert tested.status_code == 200 and tested.json() == {"ok": True, "error": None}
    assert connection_tester.calls == [("openai", "chat", "gpt-6-luna")]
    limited = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert limited.status_code == 429 and limited.json()["detail"] == "RATE_LIMITED"
    assert key not in tested.text and key not in limited.text

    client.cookies.clear()
    await _login(client, "ai-settings-connection-other@example.com")
    other_user = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert other_user.status_code == 200 and other_user.json()["error"] == "KEY_NOT_CONFIGURED"


async def test_connection_reports_profile_key_required_when_server_fallback_is_disabled(
    client: httpx.AsyncClient, settings, connection_tester: FakeConnectionTester,
) -> None:
    await _login(client, "ai-settings-fallback-disabled@example.com")
    settings.openai_api_key = "sk-server-private-value-123456"
    disabled = await client.put(
        "/api/v1/admin/ai-settings",
        json={"allow_user_ai_keys": True, "allow_server_key_fallback": False},
    )
    assert disabled.status_code == 200

    result = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert result.status_code == 200
    assert result.json() == {"ok": False, "error": "USER_KEY_REQUIRED"}
    assert connection_tester.calls == []
    assert "allow_server_key_fallback" in (await client.get("/api/v1/ai-settings")).json()

    personal_key = "sk-personal-private-value-123456"
    assert (await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": personal_key})).status_code == 200
    result = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert result.json() == {"ok": True, "error": None}
    assert connection_tester.calls == [("openai", "chat", "gpt-6-luna")]


async def test_disabling_user_keys_blocks_setting_and_clearing_keys(
    client: httpx.AsyncClient, settings, connection_tester: FakeConnectionTester,
) -> None:
    await _login(client, "ai-settings-keys-disabled@example.com")
    assert (
        await client.put(
            "/api/v1/ai-settings/keys/openai", json={"api_key": "sk-private-value-123456"}
        )
    ).status_code == 200
    disabled = await client.put(
        "/api/v1/admin/ai-settings",
        json={"allow_user_ai_keys": False, "allow_server_key_fallback": True},
    )
    assert disabled.status_code == 200
    settings.openai_api_key = "sk-server-private-value-123456"
    settings_response = await client.get("/api/v1/ai-settings")
    assert settings_response.json()["allow_user_ai_keys"] is False
    assert settings_response.json()["providers"]["openai"]["has_key"] is True

    written = await client.put(
        "/api/v1/ai-settings/keys/openrouter", json={"api_key": "sk-private-value-abcdef"}
    )
    cleared = await client.delete("/api/v1/ai-settings/keys/openai")
    assert written.status_code == 422 and written.json()["detail"] == "USER_KEYS_DISABLED"
    assert cleared.status_code == 422 and cleared.json()["detail"] == "USER_KEYS_DISABLED"
    connection = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert connection.json() == {"ok": True, "error": None}
    assert connection_tester.calls == [("openai", "chat", "gpt-6-luna")]

    async with user_session(user_id := (await client.get("/api/v1/users/me")).json()["id"]) as session:
        user = await session.get(User, user_id)
        assert user is not None
        assert await instance_settings.user_keys_allowed(session) is False


async def test_settings_rows_require_the_owner_context(client: httpx.AsyncClient) -> None:
    user_id = await _login(client, "ai-settings-rls@example.com")
    await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": "sk-rls-private-value-123456"})
    async with system_session() as session:
        assert (await session.scalars(select(UserAIKey))).all() == []

    async with user_session(user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        assert (await ai_settings.get_settings_for_user(session, user))["providers"]["openai"]["has_key"] is True


async def test_key_limits_and_invalid_values(client: httpx.AsyncClient) -> None:
    await _login(client, "ai-settings-key-validation@example.com")
    assert (await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": "  "})).status_code == 422
    assert (
        await client.put(
            "/api/v1/ai-settings/keys/openrouter",
            json={"api_key": "k" * (ai_settings.MAX_API_KEY_LENGTH + 1)},
        )
    ).status_code == 422


async def test_key_clear_removes_presence_and_audits_without_value(client: httpx.AsyncClient) -> None:
    await _login(client, "ai-settings-clear@example.com")
    key = "sk-clear-private-value-123456"
    await client.put("/api/v1/ai-settings/keys/openrouter", json={"api_key": key})
    cleared = await client.delete("/api/v1/ai-settings/keys/openrouter")
    assert cleared.status_code == 204 and key not in cleared.text
    result = await client.get("/api/v1/ai-settings")
    assert result.json()["providers"]["openrouter"]["has_key"] is False
    entries = await client.get("/api/v1/agent/audit")
    assert {entry["action"] for entry in entries.json()} == {"ai_settings.key_set", "ai_settings.key_clear"}
    assert key not in entries.text


async def test_provider_resolution_is_per_user_and_per_function(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = await _login(client, "ai-provider-first@example.com")
    await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": "first-openai-key-private"})
    await client.put("/api/v1/ai-settings/keys/openrouter", json={"api_key": "first-router-key-private"})
    await client.put("/api/v1/ai-settings/functions/chat", json={
        "provider": "openrouter", "model": "vendor/first-chat",
    })
    await client.put("/api/v1/ai-settings/functions/embedding", json={
        "provider": "openai", "model": "text-embedding-3-small",
    })

    client.cookies.clear()
    second_id = await _login(client, "ai-provider-second@example.com")
    await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": "second-openai-key-private"})
    await client.put("/api/v1/ai-settings/functions/chat", json={
        "provider": "openai", "model": "second-chat-model",
    })

    captures: list[tuple[str, str, str]] = []

    def fake_openai(key: str, model: str):
        captures.append(("openai", key, model))
        return SimpleNamespace(client=None, model=model)

    def fake_router(key: str, model: str):
        captures.append(("openrouter", key, model))
        return SimpleNamespace(client=None, model=model)

    monkeypatch.setattr(provider_factory, "create_openai_chat_provider", fake_openai)
    monkeypatch.setattr(provider_factory, "create_openrouter_chat_provider", fake_router)
    monkeypatch.setattr(provider_factory, "create_openai_embedding_provider", fake_openai)

    async with user_session(first_id) as session:
        first = await session.get(User, first_id)
        assert first is not None
        chat_provider = await provider_factory.resolve_provider(session, first, AIFunction.CHAT)
        embedding_provider = await provider_factory.resolve_provider(session, first, AIFunction.EMBEDDING)
        assert (chat_provider.provider.value, chat_provider.model) == ("openrouter", "vendor/first-chat")
        assert (embedding_provider.provider.value, embedding_provider.model) == (
            "openai", "text-embedding-3-small"
        )

    async with user_session(second_id) as session:
        second = await session.get(User, second_id)
        assert second is not None
        second_provider = await provider_factory.resolve_provider(session, second, AIFunction.CHAT)
        assert (second_provider.provider.value, second_provider.model) == ("openai", "second-chat-model")

    assert captures == [
        ("openrouter", "first-router-key-private", "vendor/first-chat"),
        ("openai", "first-openai-key-private", "text-embedding-3-small"),
        ("openai", "second-openai-key-private", "second-chat-model"),
    ]
    monkeypatch.setattr(provider_factory, "get_settings", lambda: SimpleNamespace(openai_api_key=""))
    async with user_session(first_id) as session:
        second = await session.get(User, second_id)
        assert second is not None
        with pytest.raises(provider_factory.ProviderUnavailable):
            await provider_factory.resolve_provider(session, second, AIFunction.CHAT)


async def test_provider_resolution_uses_server_key_when_user_keys_are_disabled(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "ai-provider-server-fallback@example.com")
    await client.put("/api/v1/ai-settings/keys/openai", json={"api_key": "stored-user-key-private"})
    captured: list[str] = []

    async def user_keys_allowed(_session) -> bool:  # type: ignore[no-untyped-def]
        return False

    async def server_key_fallback_allowed(_session) -> bool:  # type: ignore[no-untyped-def]
        return True

    def fake_openai(key: str, model: str):
        captured.append(key)
        return SimpleNamespace(client=None, model=model)

    monkeypatch.setattr(provider_factory.instance_settings, "user_keys_allowed", user_keys_allowed)
    monkeypatch.setattr(provider_factory.instance_settings, "server_key_fallback_allowed", server_key_fallback_allowed)
    monkeypatch.setattr(provider_factory, "get_settings", lambda: SimpleNamespace(openai_api_key="server-key"))
    monkeypatch.setattr(provider_factory, "create_openai_chat_provider", fake_openai)

    async with user_session(owner_id) as session:
        owner = await session.get(User, owner_id)
        assert owner is not None
        resolved = await provider_factory.resolve_provider(session, owner, AIFunction.CHAT)
        assert resolved.uses_server_key is True
    assert captured == ["server-key"]


async def test_provider_resolution_requires_profile_key_when_server_fallback_is_disabled(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "ai-provider-no-fallback@example.com")

    async def user_keys_allowed(_session) -> bool:  # type: ignore[no-untyped-def]
        return True

    async def server_key_fallback_allowed(_session) -> bool:  # type: ignore[no-untyped-def]
        return False

    monkeypatch.setattr(provider_factory.instance_settings, "user_keys_allowed", user_keys_allowed)
    monkeypatch.setattr(provider_factory.instance_settings, "server_key_fallback_allowed", server_key_fallback_allowed)

    async with user_session(owner_id) as session:
        owner = await session.get(User, owner_id)
        assert owner is not None
        with pytest.raises(provider_factory.UserKeyRequired) as exc_info:
            await provider_factory.resolve_provider(session, owner, AIFunction.CHAT)
    assert exc_info.value.code == "USER_KEY_REQUIRED"
