"""Resolve one owner's configured AI function to a short-lived provider client."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.config import get_model_config
from app.ai.openai_provider import (
    OpenRouterSpeechProvider,
    OpenRouterWebSearch,
    create_openai_chat_provider,
    create_openai_embedding_provider,
    create_openai_speech_provider,
    create_openai_transcription_provider,
    create_openai_web_search,
    create_openrouter_chat_provider,
)
from app.ai.providers import ProviderUnavailable, UserKeyRequired
from app.config import get_settings
from app.db.models import AIFunction, AIProvider, User, UserAIFunction, UserAIKey, UserEmbeddingIndex
from app.services import ai_settings, instance_settings, secrets


def _defaults(provider: AIProvider) -> dict[AIFunction, str]:
    config = get_model_config()
    defaults = config.openrouter if provider is AIProvider.OPENROUTER else config
    return {
        AIFunction.CHAT: defaults.chat,
        AIFunction.VISION: defaults.vision,
        AIFunction.SUMMARY: defaults.summary,
        AIFunction.EMBEDDING: defaults.embedding,
        AIFunction.TRANSCRIPTION: defaults.transcription,
        AIFunction.SPEECH: defaults.speech,
        AIFunction.WEB_SEARCH: defaults.chat,
    }


async def resolve_provider(
    session: AsyncSession,
    user: User,
    function: AIFunction,
    *,
    embedding_override: tuple[AIProvider, str] | None = None,
) -> Any:
    """Build a provider from owner-scoped settings; plaintext exists only in this factory."""
    setting = await session.scalar(select(UserAIFunction).where(
        UserAIFunction.user_id == user.id,
        UserAIFunction.function == function,
    ))
    if function is AIFunction.WEB_SEARCH:
        enabled = setting.web_search_enabled if setting is not None else get_model_config().web_search
        if not enabled:
            raise ProviderUnavailable
    provider = setting.provider if setting is not None else AIProvider.OPENAI
    active_embedding_model: str | None = None
    if function is AIFunction.EMBEDDING:
        if embedding_override is not None:
            provider, active_embedding_model = embedding_override
        else:
            embedding_index = await session.get(UserEmbeddingIndex, user.id)
            if embedding_index is not None:
                provider = embedding_index.active_provider
                active_embedding_model = embedding_index.active_model
    if provider not in ai_settings.ALLOWED_PROVIDERS[function]:
        raise ProviderUnavailable
    model = active_embedding_model or (
        setting.model if setting is not None and setting.model else _defaults(provider)[function]
    )

    keys_allowed = await instance_settings.user_keys_allowed(session)
    key_row = None
    if keys_allowed:
        key_row = await session.scalar(select(UserAIKey).where(
            UserAIKey.user_id == user.id,
            UserAIKey.provider == provider,
        ))
    uses_server_key = False
    if key_row is not None:
        api_key = secrets.decrypt(key_row.api_key_encrypted)
    else:
        fallback_allowed = await instance_settings.server_key_fallback_allowed(session)
        if not fallback_allowed:
            raise UserKeyRequired
        if provider is AIProvider.OPENAI:
            api_key = get_settings().openai_api_key
            uses_server_key = bool(api_key)
        else:
            api_key = ""
    if not api_key:
        raise ProviderUnavailable

    if provider is AIProvider.OPENROUTER:
        if function in {AIFunction.CHAT, AIFunction.VISION, AIFunction.SUMMARY}:
            resolved = create_openrouter_chat_provider(api_key, model)
        elif function is AIFunction.EMBEDDING:
            resolved = create_openai_embedding_provider(
                api_key, model, ai_settings.OPENROUTER_BASE_URL, include_dimensions=False
            )
        elif function is AIFunction.TRANSCRIPTION:
            resolved = create_openai_transcription_provider(api_key, model, ai_settings.OPENROUTER_BASE_URL)
        elif function is AIFunction.SPEECH:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=api_key, base_url=ai_settings.OPENROUTER_BASE_URL)
            resolved = OpenRouterSpeechProvider(client, model)
        elif function is AIFunction.WEB_SEARCH:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=api_key, base_url=ai_settings.OPENROUTER_BASE_URL)
            resolved = OpenRouterWebSearch(client, model)
        else:
            raise ProviderUnavailable
    else:
        if function in {AIFunction.CHAT, AIFunction.VISION, AIFunction.SUMMARY}:
            resolved = create_openai_chat_provider(api_key, model)
        elif function is AIFunction.EMBEDDING:
            resolved = create_openai_embedding_provider(api_key, model)
        elif function is AIFunction.TRANSCRIPTION:
            resolved = create_openai_transcription_provider(api_key, model)
        elif function is AIFunction.SPEECH:
            resolved = create_openai_speech_provider(api_key, model)
        elif function is AIFunction.WEB_SEARCH:
            resolved = create_openai_web_search(api_key, model)
        else:
            raise ProviderUnavailable

    # The SDK client necessarily retains its credential for this request/job. Avoid any
    # additional factory-owned reference after construction.
    del api_key, key_row
    resolved.model = model
    resolved.provider = provider
    resolved.uses_server_key = uses_server_key
    return resolved


async def close_provider(provider: Any) -> None:
    client = getattr(provider, "client", None)
    if client is not None:
        await client.close()
