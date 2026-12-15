import httpx
import pytest
from sqlalchemy import select, text

from app.db.models import AIFunction, AIProvider, User, UserAIKey
from app.db.session import system_session, user_session
from app.services import ai_settings, instance_settings
from tests.conftest import FakeConnectionTester
from tests.helpers import PASSWORD, register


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
    await _login(client, "ai-settings-defaults@example.com")
    defaults = (await client.get("/api/v1/ai-settings")).json()
    assert set(defaults["functions"]) == {item.value for item in AIFunction}
    assert defaults["functions"]["chat"]["model"] == "gpt-6-luna"
    assert defaults["functions"]["summary"]["default_model"] == defaults["functions"]["chat"]["default_model"]
    assert defaults["functions"]["vision"]["default_model"] == defaults["functions"]["chat"]["default_model"]
    assert defaults["functions"]["web_search"]["enabled"] is True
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
        ("speech", "openrouter", "openai/model", None),
        ("web_search", "openrouter", "openai/model", True),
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
    assert connection_tester.calls == [("openai", "chat", "gpt-6-luna", key)]
    limited = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert limited.status_code == 429 and limited.json()["detail"] == "RATE_LIMITED"
    assert key not in tested.text and key not in limited.text

    client.cookies.clear()
    await _login(client, "ai-settings-connection-other@example.com")
    other_user = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert other_user.status_code == 200 and other_user.json()["error"] == "KEY_NOT_CONFIGURED"


async def test_connection_without_key_returns_typed_error(client: httpx.AsyncClient) -> None:
    await _login(client, "ai-settings-no-key@example.com")
    result = await client.post("/api/v1/ai-settings/test-connection/chat")
    assert result.status_code == 200
    assert result.json() == {"ok": False, "error": "KEY_NOT_CONFIGURED"}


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
    assert connection_tester.calls == [("openai", "chat", "gpt-6-luna", personal_key)]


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
    assert connection_tester.calls == [
        ("openai", "chat", "gpt-6-luna", "sk-server-private-value-123456")
    ]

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
