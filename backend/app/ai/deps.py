"""Request-scoped AI provider dependencies for authenticated API calls."""

from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.provider_factory import ProviderUnavailable, close_provider, resolve_provider
from app.ai.providers import (
    ChatProvider,
    EmbeddingProvider,
    SpeechProvider,
    TranscriptionProvider,
    WebSearchProvider,
)
from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.db.models import AIFunction, User


async def _provider(
    function: AIFunction, user: User, session: AsyncSession,
) -> AsyncIterator[object]:
    try:
        provider = await resolve_provider(session, user, function)
    except ProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail=exc.code) from exc
    try:
        yield provider
    finally:
        await close_provider(provider)


async def get_chat_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[ChatProvider]:
    async for provider in _provider(AIFunction.CHAT, user, session):
        yield provider  # type: ignore[misc]


async def get_optional_vision_provider(
    request: Request,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[ChatProvider | None]:
    try:
        provider = await resolve_provider(session, user, AIFunction.VISION)
    except ProviderUnavailable as exc:
        request.state.vision_provider_error = exc.code
        yield None
        return
    try:
        yield provider
    finally:
        await close_provider(provider)


async def get_summary_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[ChatProvider]:
    async for provider in _provider(AIFunction.SUMMARY, user, session):
        yield provider  # type: ignore[misc]


async def get_embedding_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[EmbeddingProvider]:
    async for provider in _provider(AIFunction.EMBEDDING, user, session):
        yield provider  # type: ignore[misc]


async def get_optional_embedding_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[EmbeddingProvider | None]:
    try:
        async for provider in _provider(AIFunction.EMBEDDING, user, session):
            yield provider  # type: ignore[misc]
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        yield None


async def get_transcription_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[TranscriptionProvider]:
    async for provider in _provider(AIFunction.TRANSCRIPTION, user, session):
        yield provider  # type: ignore[misc]


async def get_speech_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[SpeechProvider]:
    async for provider in _provider(AIFunction.SPEECH, user, session):
        yield provider  # type: ignore[misc]


async def get_web_search_provider(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AsyncIterator[WebSearchProvider | None]:
    try:
        async for provider in _provider(AIFunction.WEB_SEARCH, user, session):
            yield provider  # type: ignore[misc]
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        yield None
