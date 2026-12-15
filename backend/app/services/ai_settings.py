"""Owner-scoped AI preferences and encrypted provider credentials."""

import base64
import io
import re
import wave
from dataclasses import dataclass
from typing import Protocol

from openai import AsyncOpenAI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.config import get_model_config
from app.config import get_settings
from app.db.models import AIFunction, AIProvider, User, UserAIFunction, UserAIKey
from app.services import audit, instance_settings, secrets

MAX_API_KEY_LENGTH = 4096
MAX_MODEL_LENGTH = 128
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# Keep this allowlist in one place so provider support can be updated after #129.
ALLOWED_PROVIDERS: dict[AIFunction, frozenset[AIProvider]] = {
    AIFunction.CHAT: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.VISION: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.SUMMARY: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.EMBEDDING: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.TRANSCRIPTION: frozenset({AIProvider.OPENAI}),
    AIFunction.SPEECH: frozenset({AIProvider.OPENAI}),
    AIFunction.WEB_SEARCH: frozenset({AIProvider.OPENAI}),
}


class InvalidAISetting(ValueError):
    """A provider, model or key value is outside the supported settings contract."""


class ConnectionTester(Protocol):
    async def test(self, provider: AIProvider, function: AIFunction, model: str, api_key: str) -> None: ...


class DefaultConnectionTester:
    """Make one minimal provider request without exposing SDK error details."""

    async def test(self, provider: AIProvider, function: AIFunction, model: str, api_key: str) -> None:
        client = AsyncOpenAI(
            api_key=api_key,
            **({"base_url": OPENROUTER_BASE_URL} if provider is AIProvider.OPENROUTER else {}),
        )
        try:
            if function in {AIFunction.CHAT, AIFunction.SUMMARY}:
                await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    max_tokens=1,
                )
            elif function is AIFunction.VISION:
                pixel = "data:image/png;base64," + base64.b64encode(
                    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
                    b"\x00\x00\x00\x0bIDAT\x08\xd7c\xf8\x0f\x00\x01\x01\x01\x00\x18\xdd\x8d\xb1\x00\x00\x00\x00IEND\xaeB`\x82"
                ).decode("ascii")
                await client.chat.completions.create(
                    model=model,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Describe this image in one word."},
                            {"type": "image_url", "image_url": {"url": pixel}},
                        ],
                    }],
                    max_tokens=1,
                )
            elif function is AIFunction.EMBEDDING:
                await client.embeddings.create(model=model, input=["test"])
            elif function is AIFunction.TRANSCRIPTION:
                audio = io.BytesIO()
                with wave.open(audio, "wb") as sample:
                    sample.setnchannels(1)
                    sample.setsampwidth(2)
                    sample.setframerate(16000)
                    sample.writeframes(b"\x00\x00" * 1600)
                await client.audio.transcriptions.create(
                    model=model,
                    file=("connection-test.wav", audio.getvalue()),
                    response_format="text",
                )
            elif function is AIFunction.SPEECH:
                async with client.realtime.connect(model=model) as connection:
                    await connection.session.update(session={
                        "type": "realtime", "output_modalities": ["audio"],
                        "instructions": "Read the user's text exactly.",
                    })
                    await connection.conversation.item.create(item={
                        "type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": "OK."}],
                    })
                    await connection.response.create()
                    async for event in connection:
                        if event.type in {"response.done", "error"}:
                            if event.type == "error":
                                raise RuntimeError("Connection failed")
                            break
            elif function is AIFunction.WEB_SEARCH:
                await client.responses.create(
                    model=model, input="Reply with OK.", tools=[{"type": "web_search"}]
                )
        finally:
            await client.close()


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    error: str | None = None


def _function_defaults() -> dict[AIFunction, tuple[str, bool | None]]:
    config = get_model_config()
    return {
        AIFunction.CHAT: (config.chat, None),
        AIFunction.VISION: (config.vision, None),
        AIFunction.SUMMARY: (config.summary, None),
        AIFunction.EMBEDDING: (config.embedding, None),
        AIFunction.TRANSCRIPTION: (config.transcription, None),
        AIFunction.SPEECH: (config.speech, None),
        AIFunction.WEB_SEARCH: (config.chat, config.web_search),
    }


def _validate_model(provider: AIProvider, model: str | None) -> None:
    if model is None:
        return
    if len(model) > MAX_MODEL_LENGTH or not MODEL_PATTERN.fullmatch(model):
        raise InvalidAISetting("INVALID_MODEL")
    if provider is AIProvider.OPENROUTER and "/" not in model:
        raise InvalidAISetting("INVALID_MODEL")


async def get_settings_for_user(session: AsyncSession, user: User) -> dict[str, object]:
    """Return defaults and safe user overrides, exposing key presence only."""
    key_rows = (
        await session.scalars(select(UserAIKey).where(UserAIKey.user_id == user.id))
    ).all()
    function_rows = (
        await session.scalars(select(UserAIFunction).where(UserAIFunction.user_id == user.id))
    ).all()
    keys = {row.provider.value: True for row in key_rows}
    saved = {row.function: row for row in function_rows}
    functions: dict[str, dict[str, object]] = {}
    for function, (default_model, default_enabled) in _function_defaults().items():
        row = saved.get(function)
        provider = row.provider if row is not None else AIProvider.OPENAI
        model = row.model if row is not None and row.model is not None else default_model
        enabled = row.web_search_enabled if function is AIFunction.WEB_SEARCH and row else default_enabled
        functions[function.value] = {
            "provider": provider.value,
            "model": model,
            "default_provider": AIProvider.OPENAI.value,
            "default_model": default_model,
            "enabled": enabled,
        }
    key_settings = await instance_settings.get_ai_key_settings(session)
    return {
        "functions": functions,
        "providers": {
            provider.value: {"has_key": keys.get(provider.value, False)}
            for provider in AIProvider
        },
        "allow_user_ai_keys": key_settings.allow_user_ai_keys,
        "allow_server_key_fallback": key_settings.allow_server_key_fallback,
    }


async def update_function(
    session: AsyncSession,
    user: User,
    function: AIFunction,
    provider: AIProvider,
    model: str | None,
    web_search_enabled: bool | None = None,
) -> None:
    if provider not in ALLOWED_PROVIDERS[function]:
        raise InvalidAISetting("PROVIDER_NOT_ALLOWED")
    _validate_model(provider, model)
    if (function is AIFunction.WEB_SEARCH) != (web_search_enabled is not None):
        raise InvalidAISetting("INVALID_FUNCTION_SETTINGS")
    row = await session.scalar(
        select(UserAIFunction).where(
            UserAIFunction.user_id == user.id,
            UserAIFunction.function == function,
        )
    )
    if row is None:
        row = UserAIFunction(
            user_id=user.id,
            function=function,
            provider=provider,
            model=model,
            web_search_enabled=web_search_enabled,
        )
        session.add(row)
    else:
        row.provider = provider
        row.model = model
        row.web_search_enabled = web_search_enabled
    await audit.record(
        session, user, "ai_settings.function_update", "ai_function", function.value,
        details={"function": function.value}, actor="user",
    )
    await session.flush()


async def reset_function(session: AsyncSession, user: User, function: AIFunction) -> None:
    row = await session.scalar(
        select(UserAIFunction).where(
            UserAIFunction.user_id == user.id,
            UserAIFunction.function == function,
        )
    )
    if row is None:
        return
    await session.execute(
        delete(UserAIFunction).where(
            UserAIFunction.user_id == user.id,
            UserAIFunction.function == function,
        )
    )
    await audit.record(
        session, user, "ai_settings.function_update", "ai_function", function.value,
        details={"function": function.value, "reset": True}, actor="user",
    )
    await session.flush()


async def set_key(session: AsyncSession, user: User, provider: AIProvider, api_key: str) -> None:
    if not await instance_settings.user_keys_allowed(session):
        raise InvalidAISetting("USER_KEYS_DISABLED")
    if not api_key.strip() or len(api_key) > MAX_API_KEY_LENGTH:
        raise InvalidAISetting("INVALID_API_KEY")
    encrypted = secrets.encrypt(api_key)
    row = await session.scalar(
        select(UserAIKey).where(UserAIKey.user_id == user.id, UserAIKey.provider == provider)
    )
    if row is None:
        session.add(UserAIKey(user_id=user.id, provider=provider, api_key_encrypted=encrypted))
    else:
        row.api_key_encrypted = encrypted
    await audit.record(session, user, "ai_settings.key_set", "ai_provider", provider.value, actor="user")
    await session.flush()


async def clear_key(session: AsyncSession, user: User, provider: AIProvider) -> None:
    if not await instance_settings.user_keys_allowed(session):
        raise InvalidAISetting("USER_KEYS_DISABLED")
    row = await session.scalar(
        select(UserAIKey).where(UserAIKey.user_id == user.id, UserAIKey.provider == provider)
    )
    if row is None:
        return
    await session.execute(
        delete(UserAIKey).where(UserAIKey.user_id == user.id, UserAIKey.provider == provider)
    )
    await audit.record(session, user, "ai_settings.key_clear", "ai_provider", provider.value, actor="user")
    await session.flush()


async def test_connection(
    session: AsyncSession,
    user: User,
    function: AIFunction,
    tester: ConnectionTester,
) -> ConnectionTestResult:
    keys_allowed = await instance_settings.user_keys_allowed(session)
    rows = await get_settings_for_user(session, user)
    function_settings = rows["functions"][function.value]  # type: ignore[index]
    provider = AIProvider(function_settings["provider"])  # type: ignore[index]
    if provider not in ALLOWED_PROVIDERS[function]:
        return ConnectionTestResult(False, "PROVIDER_NOT_ALLOWED")
    key_row = None
    if keys_allowed:
        key_row = await session.scalar(
            select(UserAIKey).where(UserAIKey.user_id == user.id, UserAIKey.provider == provider)
        )
    api_key: str | None
    if key_row is not None:
        api_key = secrets.decrypt(key_row.api_key_encrypted)
    elif provider is AIProvider.OPENAI:
        if not await instance_settings.server_key_fallback_allowed(session):
            return ConnectionTestResult(False, "USER_KEY_REQUIRED")
        api_key = get_settings().openai_api_key or None
    else:
        api_key = None
    if not api_key:
        return ConnectionTestResult(False, "KEY_NOT_CONFIGURED")
    try:
        await tester.test(provider, function, function_settings["model"], api_key)  # type: ignore[index,arg-type]
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status in {401, 403}:
            error = "INVALID_API_KEY"
        elif status == 404:
            error = "MODEL_UNAVAILABLE"
        else:
            error = "CONNECTION_FAILED"
        return ConnectionTestResult(False, error)
    return ConnectionTestResult(True)
