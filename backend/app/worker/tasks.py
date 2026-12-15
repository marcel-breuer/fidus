import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.ai.provider_factory import ProviderUnavailable, close_provider, resolve_provider
from app.ai.providers import ChatProvider, EmbeddingProvider, WebSearchProvider
from app.auth.rate_limit import RateLimitStore
from app.config import get_settings
from app.db.base import new_id
from app.db.models import (
    AIFunction,
    Chunk,
    EmbeddingReindexChunk,
    Memo,
    Task,
    User,
    UserEmbeddingIndex,
)
from app.db.session import get_sessionmaker, system_session, user_session
from app.services.audio import enqueue_memo
from app.services.indexing import index_document, mark_document_failed
from app.services.reminders import materialize_due_reminders
from app.services.sessions import purge_expired_sessions
from app.storage.base import Storage
from app.storage.deps import build_storage
from app.worker.broker import broker

logger = logging.getLogger(__name__)


class RedisPublisher(Protocol):
    async def publish(self, channel: str, message: str) -> int: ...


@broker.task(task_name="tasks.count_open")
async def count_open_tasks(user_id: str) -> int:
    """Example job. Jobs carry the owning user id and run in that user's RLS context."""
    async with user_session(user_id) as session:
        result = await session.scalar(
            select(func.count()).select_from(Task).where(Task.done_at.is_(None))
        )
    return int(result or 0)


@broker.task(task_name="files.index_document")
async def index_document_job(user_id: str, document_id: str) -> None:
    await process_index_document(user_id, document_id)


async def process_index_document(
    user_id: str,
    document_id: str,
    storage: Storage | None = None,
    embedder: EmbeddingProvider | None = None,
) -> None:
    from app.worker.module_guard import ensure_module_enabled

    try:
        await ensure_module_enabled("files")
    except RuntimeError as exc:
        if str(exc) != "MODULE_DISABLED":
            raise
        return
    chat_provider = None
    resolved: list[object] = []
    try:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            if user is None:
                return
            if embedder is None:
                embedder = await resolve_provider(session, user, AIFunction.EMBEDDING)
                resolved.append(embedder)
            from app.db.models import Document, FileVersion

            document = await session.scalar(
                select(Document).where(Document.id == document_id, Document.user_id == user_id)
            )
            if document is not None and document.version_id is not None:
                version = await session.scalar(select(FileVersion).where(
                    FileVersion.id == document.version_id, FileVersion.user_id == user_id
                ))
                if version is not None and version.mime_type.lower().split(";")[0] in {
                    "image/png", "image/jpeg", "image/webp"
                }:
                    chat_provider = await resolve_provider(session, user, AIFunction.VISION)
                    resolved.append(chat_provider)
    except ProviderUnavailable as exc:
        await mark_document_failed(user_id, document_id, exc.code)
        return
    try:
        await index_document(user_id, document_id, storage or build_storage(), embedder, chat_provider)
    finally:
        for provider in resolved:
            await close_provider(provider)


@broker.task(task_name="embeddings.reindex_user")
async def reindex_user_embeddings(user_id: str) -> None:
    await process_embedding_reindex(user_id)


async def process_embedding_reindex(user_id: str) -> None:
    """Build replacement vectors in private staging rows, then switch them atomically."""
    from app.auth.rate_limit import enforce_user_rate_limit_for
    from app.services import embedding_reindex, usage

    async with user_session(user_id) as session:
        state = await session.scalar(
            select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user_id).with_for_update()
        )
        if state is None or state.status != "queued" or state.target_provider is None or not state.target_model:
            return
        user = await session.get(User, user_id)
        if user is None:
            return
        target_provider, target_model = state.target_provider, state.target_model
        state.status = "running"
        state.retry_count += 1
        state.error_code = None
        state.total_chunks = int(await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.user_id == user_id)
        ) or 0)
        state.processed_chunks = int(await session.scalar(
            select(func.count()).select_from(EmbeddingReindexChunk).where(
                EmbeddingReindexChunk.user_id == user_id
            )
        ) or 0)

    provider = None
    redis = Redis.from_url(get_settings().redis_url)
    try:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            if user is None:
                return
            provider = await resolve_provider(
                session, user, AIFunction.EMBEDDING,
                embedding_override=(target_provider, target_model),
            )

        while True:
            async with user_session(user_id) as session:
                state = await session.get(UserEmbeddingIndex, user_id)
                if (
                    state is None or state.status != "running"
                    or (state.target_provider, state.target_model) != (target_provider, target_model)
                ):
                    return
                batch = list((await session.execute(
                    select(Chunk.id, Chunk.content)
                    .where(
                        Chunk.user_id == user_id,
                        ~exists(select(EmbeddingReindexChunk.chunk_id).where(
                            EmbeddingReindexChunk.user_id == user_id,
                            EmbeddingReindexChunk.chunk_id == Chunk.id,
                        )),
                    )
                    .order_by(Chunk.id)
                    .limit(64)
                )).all())
                user = await session.get(User, user_id)
            if not batch:
                break
            assert user is not None
            await enforce_user_rate_limit_for(user, "embedding_reindex", redis)
            async with user_session(user_id) as session:
                await usage.enforce_quota(
                    session, user_id, "tokens",
                    quota_required=getattr(provider, "uses_server_key", True),
                )
            vectors = await provider.embed([content for _, content in batch])
            if len(vectors) != len(batch) or any(len(vector) != 1536 for vector in vectors):
                raise ValueError("INVALID_EMBEDDING_DIMENSIONS")
            statement = insert(EmbeddingReindexChunk).values([
                {"user_id": user_id, "chunk_id": chunk_id, "embedding": vector}
                for (chunk_id, _), vector in zip(batch, vectors, strict=True)
            ])
            async with user_session(user_id) as session:
                state = await session.scalar(
                    select(UserEmbeddingIndex).where(
                        UserEmbeddingIndex.user_id == user_id
                    ).with_for_update()
                )
                if (
                    state is None or state.status != "running"
                    or (state.target_provider, state.target_model) != (target_provider, target_model)
                ):
                    return
                await session.execute(statement.on_conflict_do_update(
                    index_elements=["user_id", "chunk_id"],
                    set_={"embedding": statement.excluded.embedding},
                ))
                state = await session.get(UserEmbeddingIndex, user_id)
                if state is not None:
                    state.processed_chunks = int(await session.scalar(
                        select(func.count()).select_from(EmbeddingReindexChunk).where(
                            EmbeddingReindexChunk.user_id == user_id
                        )
                    ) or 0)
                await usage.add(session, user_id, {
                    usage.EMBEDDING_CHUNKS: len(batch),
                    usage.INPUT_TOKENS: int(getattr(provider, "last_input_tokens", 0) or 0),
                })

        retry = False
        async with user_session(user_id) as session:
            switched = await embedding_reindex.switch_staged_embeddings(
                session, user_id, target_provider, target_model
            )
            state = await session.get(UserEmbeddingIndex, user_id)
            retry = not switched and state is not None and state.status == "queued"
        if retry:
            await embedding_reindex.enqueue_reindex(user_id)
    except Exception as exc:
        if isinstance(exc, usage.QuotaExceeded):
            error_code = "QUOTA_EXCEEDED"
        elif isinstance(exc, ProviderUnavailable):
            error_code = (
                "USER_KEY_REQUIRED"
                if getattr(exc, "code", "") == "USER_KEY_REQUIRED"
                else "KEY_NOT_CONFIGURED"
            )
        elif isinstance(exc, ValueError) and str(exc) == "INVALID_EMBEDDING_DIMENSIONS":
            error_code = "INVALID_EMBEDDING_DIMENSIONS"
        else:
            error_code = "REINDEX_FAILED"
        logger.warning("Embedding reindex attempt failed", extra={"user_id": user_id, "error_code": error_code})
        async with user_session(user_id) as session:
            state = await session.scalar(
                select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user_id).with_for_update()
            )
            if state is not None and state.status == "running":
                state.status = "failed"
                state.error_code = error_code
    finally:
        if provider is not None:
            await close_provider(provider)
        await redis.aclose()


@broker.task(task_name="embeddings.recover_reindexes", schedule=[{"cron": "*/5 * * * *"}])
async def recover_embedding_reindexes(now: datetime | None = None) -> int:
    from app.services.embedding_reindex import MAX_REINDEX_ATTEMPTS, enqueue_reindex

    current = now or datetime.now(UTC)
    cutoff = current - timedelta(minutes=5)
    async with system_session() as session:
        user_ids = list(await session.scalars(select(User.id)))
    requeued: list[str] = []
    for user_id in user_ids:
        async with user_session(user_id) as session:
            state = await session.scalar(
                select(UserEmbeddingIndex).where(UserEmbeddingIndex.user_id == user_id).with_for_update()
            )
            if state is None or state.updated_at >= cutoff:
                continue
            recoverable = state.status == "queued" or (
                state.status in {"running", "failed"} and state.retry_count < MAX_REINDEX_ATTEMPTS
            )
            if recoverable:
                state.status = "queued"
                state.error_code = None
                state.updated_at = current
                requeued.append(user_id)
            elif state.status == "running":
                state.status = "failed"
                state.error_code = "REINDEX_FAILED"
                state.updated_at = current
    for user_id in requeued:
        await enqueue_reindex(user_id)
    return len(requeued)


@broker.task(task_name="audio.transcribe_memo")
async def transcribe_memo_job(user_id: str, memo_id: str) -> None:
    from app.services.transcription import process_memo_job

    await process_memo_job(user_id, memo_id)


@broker.task(task_name="chat.transcribe_dictation")
async def transcribe_dictation_job(user_id: str, dictation_id: str) -> None:
    from app.ai.provider_factory import ProviderUnavailable, close_provider, resolve_provider
    from app.services.chat_audio import process_dictation_job
    from app.storage.deps import build_storage

    try:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            if user is None:
                return
            provider = await resolve_provider(session, user, AIFunction.TRANSCRIPTION)
    except ProviderUnavailable as exc:
        from app.services.chat_audio import fail_dictation

        await fail_dictation(user_id, dictation_id, exc.code, build_storage())
        return
    try:
        await process_dictation_job(user_id, dictation_id, build_storage(), provider)
    finally:
        await close_provider(provider)


@broker.task(task_name="sessions.purge_expired", schedule=[{"cron": "15 3 * * *"}])
async def purge_expired_auth_sessions() -> int:
    """Remove expired sessions once per day at 03:15 UTC."""
    async with get_sessionmaker()() as session, session.begin():
        return await purge_expired_sessions(session)


async def recover_stuck_memos(now: datetime, timeout_seconds: int) -> int:
    """Return stale transcription claims to pending and enqueue them once."""
    from app.worker.module_guard import ensure_module_enabled

    try:
        await ensure_module_enabled("audio")
    except RuntimeError as exc:
        if str(exc) == "MODULE_DISABLED":
            return 0
        raise

    async with system_session() as session:
        user_ids = list(await session.scalars(select(User.id)))
    cutoff = now - timedelta(seconds=timeout_seconds)
    recovered: list[tuple[str, str]] = []
    for user_id in user_ids:
        async with user_session(user_id) as session:
            memos = list(
                await session.scalars(
                    select(Memo)
                    .where(
                        Memo.status.in_(("pending", "transcribing")),
                        Memo.updated_at < cutoff,
                    )
                    .order_by(Memo.updated_at, Memo.id)
                    .with_for_update(skip_locked=True)
                )
            )
            for memo in memos:
                if memo.status == "transcribing":
                    memo.status = "pending"
                    memo.error_code = None
                # Restart the timeout so a memo is requeued at most once per timeout window.
                memo.updated_at = now
                recovered.append((user_id, memo.id))
    for user_id, memo_id in recovered:
        await enqueue_memo(user_id, memo_id)
    return len(recovered)


@broker.task(task_name="audio.recover_stuck_memos", schedule=[{"cron": "*/5 * * * *"}])
async def recover_stuck_memo_jobs() -> int:
    settings = get_settings()
    return await recover_stuck_memos(datetime.now(UTC), settings.memo_transcription_timeout_seconds)


@broker.task(task_name="chat.recover_dictations", schedule=[{"cron": "*/5 * * * *"}])
async def recover_stuck_dictation_jobs() -> int:
    from app.services.chat_audio import recover_stuck_dictations
    from app.storage.deps import build_storage

    settings = get_settings()
    return await recover_stuck_dictations(
        datetime.now(UTC), settings.memo_transcription_timeout_seconds, build_storage()
    )


async def process_due_reminders(redis: RedisPublisher, now: datetime) -> dict[str, list[str]]:
    """Materialize due reminders under owner RLS contexts and publish per-user events."""
    from app.worker.module_guard import ensure_module_enabled

    await ensure_module_enabled("tasks")
    async with system_session() as session:
        users = list(
            await session.scalars(
                text("SELECT users_with_due_tasks(:now)"), {"now": now}
            )
        )
    published: dict[str, list[str]] = {}
    for user_id in users:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            if user is None:
                continue
            reminder_ids = await materialize_due_reminders(session, user, now)
        if reminder_ids:
            await redis.publish(
                f"reminders:{user_id}",
                json.dumps({"reminder_ids": reminder_ids}),
            )
            published[user_id] = reminder_ids
    return published


async def process_due_routines(
    now: datetime,
    *,
    enqueue: Callable[[str, str, str], Awaitable[None]] | None = None,
) -> int:
    """Claim each due schedule once, persist its run, then enqueue after commit."""
    from sqlalchemy.dialects.postgresql import insert

    from app.db.models import Routine, RoutineRun
    from app.services import routines
    from app.services.module_settings import enabled_module_keys

    async with system_session() as session:
        if "routines" not in await enabled_module_keys(session):
            return 0
        user_ids = list(await session.scalars(select(User.id)))

    enqueue_run = enqueue or routines.enqueue_routine_run
    queued: list[tuple[str, str, str]] = []
    for user_id in user_ids:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            due_routines = list(await session.scalars(
                select(Routine)
                .where(
                    Routine.user_id == user_id,
                    Routine.enabled.is_(True),
                    Routine.next_run_at.is_not(None),
                    Routine.next_run_at <= now,
                )
                .order_by(Routine.next_run_at, Routine.id)
                .with_for_update(skip_locked=True)
            ))
            for routine in due_routines:
                due_at = routine.next_run_at
                if due_at is None:
                    continue
                run_id = new_id()
                inserted = await session.execute(
                    insert(RoutineRun)
                    .values(
                        id=run_id,
                        user_id=user_id,
                        routine_id=routine.id,
                        run_kind="scheduled",
                        scheduled_for=due_at,
                        status="queued" if user is not None and user.is_active else "skipped",
                        skip_reason=None if user is not None and user.is_active else "USER_INACTIVE",
                        started_at=None,
                        finished_at=None if user is not None and user.is_active else now,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[RoutineRun.routine_id, RoutineRun.scheduled_for],
                        index_where=text("run_kind = 'scheduled'"),
                    )
                    .returning(RoutineRun.id)
                )
                created_id = inserted.scalar_one_or_none()
                if created_id is None:
                    continue
                routine.next_run_at = routines.next_run_at(routine, now)
                routine.last_status = "queued" if user is not None and user.is_active else "skipped"
                routine.last_run_at = None if user is not None and user.is_active else now
                routine.updated_at = now
                if user is not None and user.is_active:
                    queued.append((user_id, routine.id, str(created_id)))

    for user_id, routine_id, run_id in queued:
        await enqueue_run(user_id, routine_id, run_id)

    await recover_queued_routine_runs(now, enqueue=enqueue_run)
    return len(queued)


async def recover_queued_routine_runs(
    now: datetime, *, enqueue: Callable[[str, str, str], Awaitable[None]] | None = None
) -> int:
    """Requeue old unclaimed rows after a scheduler or broker restart."""
    from app.services import routines
    from app.services.module_settings import enabled_module_keys

    async with system_session() as session:
        if "routines" not in await enabled_module_keys(session):
            return 0
        user_ids = list(await session.scalars(select(User.id)))
    enqueue_run = enqueue or routines.enqueue_routine_run
    cutoff = now - timedelta(minutes=1)
    queued: list[tuple[str, str, str]] = []
    for user_id in user_ids:
        async with user_session(user_id) as session:
            user = await session.get(User, user_id)
            if user is None or not user.is_active:
                continue
            runs = await routines.queued_runs(session, user, before=cutoff)
            for run in runs:
                run.updated_at = now
                queued.append((user_id, run.routine_id, run.id))
    for user_id, routine_id, run_id in queued:
        await enqueue_run(user_id, routine_id, run_id)
    return len(queued)


async def process_routine_run(
    user_id: str,
    routine_id: str,
    run_id: str,
    *,
    now: datetime | None = None,
    provider: ChatProvider | None = None,
    embedder: EmbeddingProvider | None = None,
    web_search: WebSearchProvider | None = None,
    storage: Storage | None = None,
    rate_limit_store: RateLimitStore | None = None,
    redis: RedisPublisher | None = None,
) -> None:
    """Claim and execute one routine through the shared chat service."""
    from sqlalchemy import update

    from app.auth.rate_limit import enforce_user_rate_limit_for
    from app.db.models import Routine, RoutineRun
    from app.services import chat, routines, usage
    from app.services.module_settings import enabled_module_keys

    current_time = now or datetime.now(UTC)
    reason: str | None = None
    routine_snapshot = None
    user = None
    async with user_session(user_id) as session:
        run = await session.scalar(
            select(RoutineRun)
            .where(
                RoutineRun.id == run_id,
                RoutineRun.user_id == user_id,
                RoutineRun.routine_id == routine_id,
            )
            .with_for_update()
        )
        if run is None or run.status != "queued":
            return
        routine = await session.scalar(
            select(Routine).where(Routine.id == routine_id, Routine.user_id == user_id)
        )
        user = await session.get(User, user_id)
        enabled = await enabled_module_keys(session)
        if "routines" not in enabled:
            reason = "MODULE_DISABLED"
        elif user is None or not user.is_active:
            reason = "USER_INACTIVE"
        elif routine is None:
            reason = "ROUTINE_NOT_FOUND"
        elif run.run_kind == "scheduled" and not routine.enabled:
            reason = "ROUTINE_PAUSED"
        elif "chat" not in enabled:
            reason = "CHAT_MODULE_DISABLED"
        if reason is None and routine is not None and user is not None:
            run.status = "running"
            run.started_at = current_time
            run.updated_at = current_time
            routine.last_status = "running"
            routine.last_run_at = current_time
            routine.updated_at = current_time
            routine_snapshot = {
                "id": routine.id,
                "name": routine.name,
                "prompt": routine.prompt,
                "web_search": routine.web_search,
            }
        else:
            run.status = "skipped"
            run.skip_reason = reason
            run.finished_at = current_time
            run.updated_at = current_time
            if routine is not None:
                routine.last_status = "skipped"
                routine.last_run_at = current_time
                routine.updated_at = current_time

    if reason is not None:
        return
    assert user is not None and routine_snapshot is not None

    resolved: list[object] = []
    try:
        from app.ai.provider_factory import ProviderUnavailable

        async with user_session(user_id) as session:
            if provider is None:
                provider = await resolve_provider(session, user, AIFunction.CHAT)
                resolved.append(provider)
            if embedder is None:
                embedder = await resolve_provider(session, user, AIFunction.EMBEDDING)
                resolved.append(embedder)
            if routine_snapshot["web_search"] and web_search is None:
                try:
                    web_search = await resolve_provider(session, user, AIFunction.WEB_SEARCH)
                    resolved.append(web_search)
                except ProviderUnavailable:
                    web_search = None
            elif not routine_snapshot["web_search"]:
                web_search = None
            await usage.enforce_quota(
                session, user_id, "tokens", current_time,
                quota_required=getattr(provider, "uses_server_key", True),
            )
        if rate_limit_store is not None:
            await enforce_user_rate_limit_for(user, "chat", rate_limit_store)
    except ProviderUnavailable as exc:
        for resolved_provider in resolved:
            await close_provider(resolved_provider)
        await routines.finish_run(
            user_id, routine_id, run_id, "failed", now=current_time,
            skip_reason=exc.code,
        )
        return
    except usage.QuotaExceeded:
        await routines.finish_run(
            user_id, routine_id, run_id, "skipped", now=current_time, skip_reason="QUOTA_EXCEEDED"
        )
        reason = "QUOTA_EXCEEDED"
    except HTTPException as exc:
        status = "skipped" if exc.status_code == 429 else "failed"
        reason = "RATE_LIMITED" if exc.status_code == 429 else "CHAT_UNAVAILABLE"
        await routines.finish_run(
            user_id, routine_id, run_id, status, now=current_time, skip_reason=reason
        )
    if reason is not None:
        for resolved_provider in resolved:
            await close_provider(resolved_provider)
        if redis is not None:
            try:
                await redis.publish(f"routines:{user_id}", "updated")
            except Exception:
                logger.warning("Could not publish routine update", extra={"user_id": user_id})
        return

    try:
        from app.services import conversations

        async with user_session(user_id) as session:
            conversation = await conversations.create_conversation(
                session, user, title=f"{routine_snapshot['name']} · {current_time.astimezone(UTC).date().isoformat()}"
            )
            await session.execute(
                update(RoutineRun)
                .where(RoutineRun.id == run_id, RoutineRun.user_id == user_id, RoutineRun.status == "running")
                .values(conversation_id=conversation.id, updated_at=current_time)
            )
            conversation_id = conversation.id
    except Exception:
        for resolved_provider in resolved:
            await close_provider(resolved_provider)
        logger.warning("Could not create routine conversation", extra={"user_id": user_id})
        await routines.finish_run(
            user_id, routine_id, run_id, "failed", now=current_time, skip_reason="CONVERSATION_FAILED"
        )
        return

    storage = storage or build_storage()

    completed = False
    failed = False
    quota_skipped = False
    try:
        async for event in chat.run_chat_turn(
            user,
            conversation_id,
            routine_snapshot["prompt"],
            provider,
            now=current_time,
            embedder=embedder,
            web_search=web_search,
            storage=storage,
        ):
            if isinstance(event, chat.Done):
                completed = True
            elif isinstance(event, chat.Error):
                failed = True
    except usage.QuotaExceeded:
        await routines.finish_run(
            user_id,
            routine_id,
            run_id,
            "skipped",
            now=current_time,
            skip_reason="QUOTA_EXCEEDED",
            conversation_id=conversation_id,
        )
        failed = True
        quota_skipped = True
    except Exception:
        logger.warning("Routine chat turn failed", extra={"user_id": user_id, "routine_id": routine_id})
        failed = True

    if not quota_skipped:
        await routines.finish_run(
            user_id,
            routine_id,
            run_id,
            "completed" if completed and not failed else "failed",
            now=current_time,
            skip_reason=None if completed and not failed else "PROVIDER_ERROR",
            conversation_id=conversation_id,
        )
    if redis is not None:
        try:
            await redis.publish(f"routines:{user_id}", "updated")
        except Exception:
            logger.warning("Could not publish routine update", extra={"user_id": user_id})
    for resolved_provider in resolved:
        await close_provider(resolved_provider)


@broker.task(task_name="routines.schedule_due", schedule=[{"cron": "* * * * *"}])
async def schedule_due_routines() -> int:
    return await process_due_routines(datetime.now(UTC))


@broker.task(task_name="routines.run")
async def run_routine_job(user_id: str, routine_id: str, run_id: str) -> None:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        await process_routine_run(user_id, routine_id, run_id, rate_limit_store=redis, redis=redis)
    finally:
        await redis.aclose()


@broker.task(task_name="reminders.mark_due", schedule=[{"cron": "* * * * *"}])
async def mark_due_reminders() -> None:
    redis = Redis.from_url(get_settings().redis_url)
    try:
        await process_due_reminders(redis, datetime.now(UTC))
    finally:
        await redis.aclose()
