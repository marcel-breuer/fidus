"""Owner-scoped embedding model state and atomic vector replacement."""

import logging

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.config import get_model_config
from app.db.models import (
    AIFunction,
    AIProvider,
    Chunk,
    EmbeddingReindexChunk,
    User,
    UserAIFunction,
    UserEmbeddingIndex,
)

logger = logging.getLogger(__name__)
MAX_REINDEX_ATTEMPTS = 3


def default_embedding_model(provider: AIProvider) -> str:
    config = get_model_config()
    return config.openrouter.embedding if provider is AIProvider.OPENROUTER else config.embedding


async def effective_saved_model(session: AsyncSession, user: User) -> tuple[AIProvider, str]:
    setting = await session.scalar(
        select(UserAIFunction).where(
            UserAIFunction.user_id == user.id,
            UserAIFunction.function == AIFunction.EMBEDDING,
        )
    )
    provider = setting.provider if setting is not None else AIProvider.OPENAI
    model = setting.model if setting is not None and setting.model else default_embedding_model(provider)
    return provider, model


async def get_index_state(session: AsyncSession, user: User) -> UserEmbeddingIndex | None:
    return await session.get(UserEmbeddingIndex, user.id)


async def schedule_reindex(
    session: AsyncSession,
    user: User,
    provider: AIProvider,
    model: str,
) -> UserEmbeddingIndex:
    state = await session.scalar(
        select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user.id).with_for_update()
    )
    if state is None:
        active_provider, active_model = await effective_saved_model(session, user)
        state = UserEmbeddingIndex(
            user_id=user.id,
            active_provider=active_provider,
            active_model=active_model,
            status="completed",
        )
        session.add(state)
        await session.flush()

    if (state.active_provider, state.active_model) == (provider, model):
        state.status = "completed"
        state.target_provider = None
        state.target_model = None
        state.error_code = None
        await session.execute(
            delete(EmbeddingReindexChunk).where(EmbeddingReindexChunk.user_id == user.id)
        )
        return state

    state.target_provider = provider
    state.target_model = model
    state.status = "queued"
    state.processed_chunks = 0
    state.total_chunks = 0
    state.retry_count = 0
    state.error_code = None
    await session.execute(delete(EmbeddingReindexChunk).where(EmbeddingReindexChunk.user_id == user.id))
    session.info.setdefault("after_commit", []).append(lambda: enqueue_reindex(user.id))
    return state


async def enqueue_reindex(user_id: str) -> None:
    try:
        from app.worker.tasks import reindex_user_embeddings

        await reindex_user_embeddings.kiq(user_id)
    except Exception:
        logger.warning("Could not enqueue embedding reindex", extra={"user_id": user_id})


async def progress(session: AsyncSession, user: User) -> dict[str, object] | None:
    state = await get_index_state(session, user)
    if state is None:
        return None
    return {
        "status": state.status,
        "processed_chunks": state.processed_chunks,
        "total_chunks": state.total_chunks,
        "error_code": state.error_code,
    }


async def lock_active_model(
    session: AsyncSession, user_id: str, provider: AIProvider | None, model: str | None
) -> bool:
    """Serialize document writes with the final model switch and reject stale providers."""
    state = await session.scalar(
        select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user_id).with_for_update()
    )
    return (
        state is None
        or provider is None
        or model is None
        or (state.active_provider, state.active_model) == (provider, model)
    )


async def switch_staged_embeddings(
    session: AsyncSession, user_id: str, provider: AIProvider, model: str
) -> bool:
    """Replace every vector and the active marker in one user-scoped transaction."""
    state = await session.scalar(
        select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user_id).with_for_update()
    )
    if (
        state is None
        or state.status != "running"
        or (state.target_provider, state.target_model) != (provider, model)
    ):
        return False
    chunk_count = int(await session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.user_id == user_id)
    ) or 0)
    staged_count = int(await session.scalar(
        select(func.count()).select_from(EmbeddingReindexChunk).where(EmbeddingReindexChunk.user_id == user_id)
    ) or 0)
    missing_count = int(await session.scalar(
        select(func.count()).select_from(Chunk).where(
            Chunk.user_id == user_id,
            ~select(EmbeddingReindexChunk.chunk_id).where(
                EmbeddingReindexChunk.user_id == user_id,
                EmbeddingReindexChunk.chunk_id == Chunk.id,
            ).exists(),
        )
    ) or 0)
    if staged_count != chunk_count or missing_count:
        state.status = "queued"
        state.processed_chunks = 0
        state.total_chunks = chunk_count
        state.retry_count = max(0, state.retry_count - 1)
        await session.execute(
            delete(EmbeddingReindexChunk).where(EmbeddingReindexChunk.user_id == user_id)
        )
        session.info.setdefault("after_commit", []).append(lambda: enqueue_reindex(user_id))
        return False

    await session.execute(
        update(Chunk)
        .where(Chunk.user_id == user_id, Chunk.id == EmbeddingReindexChunk.chunk_id)
        .values(embedding=EmbeddingReindexChunk.embedding)
    )
    state.active_provider = provider
    state.active_model = model
    state.target_provider = None
    state.target_model = None
    state.status = "completed"
    state.processed_chunks = chunk_count
    state.total_chunks = chunk_count
    state.error_code = None
    await session.execute(
        delete(EmbeddingReindexChunk).where(EmbeddingReindexChunk.user_id == user_id)
    )
    return True
