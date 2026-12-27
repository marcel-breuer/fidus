"""Owner-scoped AI preferences and encrypted provider credentials."""

import base64
import io
import re
import wave
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.config import get_model_config
from app.ai.openai_provider import openrouter_speech_voice
from app.ai.providers import ProviderUnavailable, UserKeyRequired
from app.db.models import AIFunction, AIProvider, User, UserAIFunction, UserAIKey
from app.services import audit, instance_settings, secrets

MAX_API_KEY_LENGTH = 4096
MAX_MODEL_LENGTH = 128
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# OpenRouter's documented chat, image, embeddings, audio and web-search endpoints
# cover these functions; the factory fixes its base URL and adapts each response.
ALLOWED_PROVIDERS: dict[AIFunction, frozenset[AIProvider]] = {
    AIFunction.CHAT: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.VISION: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.SUMMARY: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.EMBEDDING: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.TRANSCRIPTION: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.SPEECH: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
    AIFunction.WEB_SEARCH: frozenset({AIProvider.OPENAI, AIProvider.OPENROUTER}),
}


class InvalidAISetting(ValueError):
    """A provider, model or key value is outside the supported settings contract."""


class ConnectionTester(Protocol):
    async def test(self, provider: AIProvider, function: AIFunction, model: str, client: Any) -> int | None: ...


class DefaultConnectionTester:
    """Make one minimal provider request without exposing SDK error details."""

    async def test(self, provider: AIProvider, function: AIFunction, model: str, client: Any) -> None:
        if function in {AIFunction.CHAT, AIFunction.SUMMARY}:
            if provider is AIProvider.OPENROUTER:
                await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    max_tokens=16,
                )
            else:
                await client.responses.create(
                    model=model, input="Reply with OK.", max_output_tokens=16
                )
        elif function is AIFunction.VISION:
            pixel = "data:image/png;base64," + base64.b64encode(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
                b"\x00\x00\x00\x0bIDAT\x08\xd7c\xf8\x0f\x00\x01\x01\x01\x00\x18\xdd\x8d\xb1\x00\x00\x00\x00IEND\xaeB`\x82"
            ).decode("ascii")
            if provider is AIProvider.OPENROUTER:
                await client.chat.completions.create(
                    model=model,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Describe this image in one word."},
                            {"type": "image_url", "image_url": {"url": pixel}},
                        ],
                    }],
                    max_tokens=16,
                )
            else:
                await client.responses.create(
                    model=model,
                    input=[{
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "Describe this image in one word."},
                            {"type": "input_image", "image_url": pixel},
                        ],
                    }],
                    max_output_tokens=16,
                )
        elif function is AIFunction.EMBEDDING:
            arguments: dict[str, Any] = {"model": model, "input": ["test"]}
            if provider is AIProvider.OPENAI:
                arguments["dimensions"] = get_model_config().embedding_dimensions
            response = await client.embeddings.create(**arguments)
            if len(response.data) != 1 or len(response.data[0].embedding) != 1536:
                raise InvalidAISetting("INVALID_EMBEDDING_DIMENSIONS")
            return len(response.data[0].embedding)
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
                response_format="json",
            )
        elif function is AIFunction.SPEECH:
            if provider is AIProvider.OPENROUTER:
                voice = await openrouter_speech_voice(client, model)
                arguments: dict[str, Any] = {"model": model, "input": "OK.", "response_format": "pcm"}
                if voice is not None:
                    arguments["voice"] = voice
                await client.audio.speech.create(**arguments)
            else:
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
                            if event.type == "error" or event.response.status != "completed":
                                raise RuntimeError("Connection failed")
                            break
        elif function is AIFunction.WEB_SEARCH:
            if provider is AIProvider.OPENROUTER:
                await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    plugins=[{"id": "web"}],
                )
            else:
                await client.responses.create(
                    model=model, input="Reply with OK.", tools=[{"type": "web_search"}]
                )


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    error: str | None = None


def _function_defaults(provider: AIProvider = AIProvider.OPENAI) -> dict[AIFunction, tuple[str, bool | None]]:
    config = get_model_config()
    defaults = config.openrouter if provider is AIProvider.OPENROUTER else config
    return {
        AIFunction.CHAT: (defaults.chat, None),
        AIFunction.VISION: (defaults.vision, None),
        AIFunction.SUMMARY: (defaults.summary, None),
        AIFunction.EMBEDDING: (defaults.embedding, None),
        AIFunction.TRANSCRIPTION: (defaults.transcription, None),
        AIFunction.SPEECH: (defaults.speech, None),
        AIFunction.WEB_SEARCH: (defaults.chat, config.web_search),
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
    for function, (_, default_enabled) in _function_defaults().items():
        row = saved.get(function)
        provider = row.provider if row is not None else AIProvider.OPENAI
        default_model = _function_defaults(provider)[function][0]
        model = row.model if row is not None and row.model is not None else default_model
        enabled = row.web_search_enabled if function is AIFunction.WEB_SEARCH and row else default_enabled
        functions[function.value] = {
            "provider": provider.value,
            "model": model,
            "default_provider": AIProvider.OPENAI.value,
            "default_model": default_model,
            "enabled": enabled,
            "allowed_providers": [provider.value for provider in sorted(
                ALLOWED_PROVIDERS[function], key=lambda item: item.value
            )],
        }
    from app.services.embedding_reindex import progress as embedding_progress

    functions[AIFunction.EMBEDDING.value]["reindex"] = await embedding_progress(session, user)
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


async def update_embedding_function(
    session: AsyncSession,
    user: User,
    provider: AIProvider,
    model: str | None,
    tester: ConnectionTester,
) -> None:
    """Validate a candidate before persisting it, then queue an owner-only reindex."""
    if provider not in ALLOWED_PROVIDERS[AIFunction.EMBEDDING]:
        raise InvalidAISetting("PROVIDER_NOT_ALLOWED")
    _validate_model(provider, model)
    from app.ai.provider_factory import close_provider, resolve_provider
    from app.services import embedding_reindex, usage

    target_model = model or embedding_reindex.default_embedding_model(provider)
    try:
        candidate = await resolve_provider(
            session, user, AIFunction.EMBEDDING, embedding_override=(provider, target_model)
        )
    except ProviderUnavailable as exc:
        raise InvalidAISetting(
            "USER_KEY_REQUIRED" if isinstance(exc, UserKeyRequired) else "KEY_NOT_CONFIGURED"
        ) from exc
    try:
        await usage.enforce_quota(
            session, user.id, "tokens", quota_required=getattr(candidate, "uses_server_key", True)
        )
        dimensions = await tester.test(provider, AIFunction.EMBEDDING, target_model, candidate.client)
        if dimensions is not None and dimensions != 1536:
            raise InvalidAISetting("INVALID_EMBEDDING_DIMENSIONS")
        await usage.add(session, user.id, {usage.INPUT_TOKENS: int(getattr(candidate, "last_input_tokens", 0) or 0)})
    except InvalidAISetting:
        raise
    except usage.QuotaExceeded as exc:
        raise InvalidAISetting("QUOTA_EXCEEDED") from exc
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        code = "INVALID_API_KEY" if status in {401, 403} else (
            "MODEL_UNAVAILABLE" if status == 404 else "CONNECTION_FAILED"
        )
        raise InvalidAISetting(code) from None
    finally:
        await close_provider(candidate)

    state = await embedding_reindex.get_index_state(session, user)
    if state is None:
        active_provider, active_model = await embedding_reindex.effective_saved_model(session, user)
        active_target = (active_provider, active_model)
    else:
        active_target = (state.active_provider, state.active_model)
    if active_target != (provider, target_model) or state is not None:
        await embedding_reindex.schedule_reindex(session, user, provider, target_model)
    await update_function(session, user, AIFunction.EMBEDDING, provider, model)


async def reset_embedding_function(
    session: AsyncSession, user: User, tester: ConnectionTester
) -> None:
    """Reset to the configured default and reindex if that changes the active model."""
    from app.services import embedding_reindex

    provider = AIProvider.OPENAI
    model = embedding_reindex.default_embedding_model(provider)
    await update_embedding_function(session, user, provider, model, tester)
    await session.execute(
        delete(UserAIFunction).where(
            UserAIFunction.user_id == user.id,
            UserAIFunction.function == AIFunction.EMBEDDING,
        )
    )
    await audit.record(
        session, user, "ai_settings.function_update", "ai_function", AIFunction.EMBEDDING.value,
        details={"function": AIFunction.EMBEDDING.value, "reset": True}, actor="user",
    )
    await session.flush()


async def reset_function(session: AsyncSession, user: User, function: AIFunction) -> None:
    if function is AIFunction.EMBEDDING:
        raise InvalidAISetting("EMBEDDING_RESET_REQUIRES_VALIDATION")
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
    rows = await get_settings_for_user(session, user)
    function_settings = rows["functions"][function.value]  # type: ignore[index]
    provider = AIProvider(function_settings["provider"])  # type: ignore[index]
    if provider not in ALLOWED_PROVIDERS[function]:
        return ConnectionTestResult(False, "PROVIDER_NOT_ALLOWED")
    from app.ai.provider_factory import close_provider, resolve_provider

    try:
        resolved = await resolve_provider(session, user, function)
    except ProviderUnavailable as exc:
        return ConnectionTestResult(
            False,
            "USER_KEY_REQUIRED" if isinstance(exc, UserKeyRequired) else "KEY_NOT_CONFIGURED",
        )
    try:
        dimensions = await tester.test(provider, function, resolved.model, resolved.client)
        if function is AIFunction.EMBEDDING and dimensions is not None and dimensions != 1536:
            return ConnectionTestResult(False, "INVALID_EMBEDDING_DIMENSIONS")
    except InvalidAISetting as exc:
        return ConnectionTestResult(False, str(exc))
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status in {401, 403}:
            error = "INVALID_API_KEY"
        elif status == 404:
            error = "MODEL_UNAVAILABLE"
        else:
            error = "CONNECTION_FAILED"
        return ConnectionTestResult(False, error)
    finally:
        await close_provider(resolved)
    return ConnectionTestResult(True)
