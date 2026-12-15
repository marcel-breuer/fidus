"""Chat adapters over shared audio providers and storage."""

import logging
from collections.abc import AsyncIterator
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.providers import SpeechProvider, TranscriptionProvider
from app.db.base import new_id
from app.db.models import Dictation, Message, User
from app.services import usage
from app.services.extraction import chunk_text
from app.services.speech import MAX_SPEECH_CHARS, SPEECH_CHUNK_CHARS, join_wav
from app.services.transcription import Segmenter, TranscriptionError, transcribe_short_clip
from app.storage.base import Storage

logger = logging.getLogger(__name__)
MAX_DICTATION_BYTES = 100 * 1024 * 1024
MAX_DICTATION_SECONDS = 60


class ChatAudioError(Exception):
    def __init__(self, code: str, retry_after: int | None = None) -> None:
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


class SpeechDownload(NamedTuple):
    message: Message
    stream: AsyncIterator[bytes]


async def get_message_speech(
    session: AsyncSession,
    storage: Storage,
    user: User,
    conversation_id: str,
    message_id: str,
    speech: SpeechProvider,
) -> SpeechDownload | None:
    message = await session.scalar(
        select(Message).where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.user_id == user.id,
            Message.role == "assistant",
            Message.deleted_at.is_(None),
        )
    )
    if message is None:
        return None
    if message.speech_key and await storage.exists(message.speech_key):
        return SpeechDownload(message, storage.open(message.speech_key))
    if not message.content:
        raise ChatAudioError("NO_MESSAGE_CONTENT")
    if len(message.content) > MAX_SPEECH_CHARS:
        raise ChatAudioError("TEXT_TOO_LONG")
    try:
        pieces = chunk_text(message.content, SPEECH_CHUNK_CHARS, 0)
        output = join_wav([await speech.synthesize(piece) for piece in pieces])
    except Exception as exc:
        logger.warning("Chat speech synthesis failed", extra={"user_id": user.id, "message_id": message.id})
        raise ChatAudioError("SPEECH_FAILED") from exc

    async def once() -> AsyncIterator[bytes]:
        yield output

    key = f"{user.id}/{new_id()}"
    try:
        await storage.put(key, once())
    except Exception as exc:
        raise ChatAudioError("SPEECH_FAILED") from exc
    session.info.setdefault("file_storage_cleanup", []).append((storage, key))
    old_key = message.speech_key
    message.speech_key = key
    await session.flush()
    if old_key:
        session.info.setdefault("after_commit", []).append(lambda: storage.delete(old_key))
    return SpeechDownload(message, storage.open(key))


async def transcribe_dictation(
    user_id: str,
    data: bytes,
    filename: str,
    transcriber: TranscriptionProvider,
    language: str | None = None,
    *, quota_required: bool = True,
) -> str:
    if not data:
        raise ChatAudioError("EMPTY_FILE")
    if len(data) > MAX_DICTATION_BYTES:
        raise ChatAudioError("FILE_TOO_LARGE")
    if language is not None and not (language.isalpha() and 2 <= len(language) <= 3):
        raise ChatAudioError("INVALID_LANGUAGE")
    try:
        await usage.enforce_user_quota(user_id, "transcription", quota_required=quota_required)
        result = await transcribe_short_clip(
            data, filename, transcriber, MAX_DICTATION_SECONDS, language.lower() if language else None
        )
        await usage.record(user_id, **{usage.TRANSCRIPTION_SECONDS: result.seconds})
        return result.text
    except TranscriptionError as exc:
        raise ChatAudioError(exc.code) from exc
    except usage.QuotaExceeded as exc:
        raise ChatAudioError("QUOTA_EXCEEDED", exc.retry_after) from exc


async def queue_dictation(
    session: AsyncSession,
    user_id: str,
    conversation_id: str,
    data: bytes,
    filename: str,
    language: str | None,
    storage: Storage,
    *, quota_required: bool = True,
) -> Dictation:
    """Store and enqueue a long dictation after checking the user's quota."""
    if not data:
        raise ChatAudioError("EMPTY_FILE")
    if len(data) > MAX_DICTATION_BYTES:
        raise ChatAudioError("FILE_TOO_LARGE")
    if language is not None and not (language.isalpha() and 2 <= len(language) <= 3):
        raise ChatAudioError("INVALID_LANGUAGE")
    try:
        await usage.enforce_quota(session, user_id, "transcription", quota_required=quota_required)
    except usage.QuotaExceeded as exc:
        raise ChatAudioError("QUOTA_EXCEEDED", exc.retry_after) from exc
    name = filename.replace("\\", "/").rsplit("/", 1)[-1][:255]
    from app.db.base import new_id

    dictation_id = new_id()
    key = f"{user_id}/{dictation_id}"

    async def content() -> AsyncIterator[bytes]:
        yield data

    try:
        await storage.put(key, content())
    except Exception as exc:
        raise ChatAudioError("FILE_TOO_LARGE") from exc
    item = Dictation(
        id=dictation_id,
        user_id=user_id,
        conversation_id=conversation_id,
        audio_key=key,
        filename=name,
        language=language.lower() if language else None,
    )
    session.add(item)
    session.info.setdefault("file_storage_cleanup", []).append((storage, key))
    session.info.setdefault("after_commit", []).append(lambda: enqueue_dictation(user_id, dictation_id))
    return item


async def enqueue_dictation(user_id: str, dictation_id: str) -> None:
    from app.worker.tasks import transcribe_dictation_job

    try:
        await transcribe_dictation_job.kiq(user_id, dictation_id)
    except Exception:
        logger.warning("Could not enqueue chat dictation", extra={"user_id": user_id})


async def fail_dictation(
    user_id: str, dictation_id: str, code: str, storage: Storage | None = None
) -> None:
    from app.db.session import user_session

    async with user_session(user_id) as session:
        item = await session.scalar(
            select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
        )
        if item is not None:
            item.status = "failed"
            item.error_code = code
            audio_key = item.audio_key
        else:
            audio_key = None
    if storage is not None and audio_key is not None:
        await storage.delete(audio_key)


async def process_dictation_job(
    user_id: str,
    dictation_id: str,
    storage: Storage,
    transcriber: TranscriptionProvider,
    segmenter: Segmenter | None = None,
) -> None:
    """Transcribe a queued clip, retain only its transcript, and discard the audio."""
    from app.db.session import user_session
    from app.services.transcription import audio_seconds, split_with_ffmpeg

    segmenter = segmenter or split_with_ffmpeg
    async with user_session(user_id) as session:
        item = await session.scalar(
            select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id).with_for_update()
        )
        if item is None or item.status != "pending":
            return
        audio_key, filename, language = item.audio_key, item.filename, item.language
        try:
            await usage.enforce_quota(
                session, user_id, "transcription",
                quota_required=getattr(transcriber, "uses_server_key", True),
            )
        except usage.QuotaExceeded:
            item.status = "failed"
            item.error_code = "QUOTA_EXCEEDED"
            quota_exceeded = True
        else:
            item.status = "transcribing"
            item.progress = 0
            item.error_code = None
            quota_exceeded = False
    if quota_exceeded:
        await storage.delete(audio_key)
        return
    try:
        data = bytearray()
        async for block in storage.open(audio_key):
            data.extend(block)
        extension = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        segments = await segmenter(bytes(data), extension)
        if not segments:
            raise TranscriptionError("CORRUPT_AUDIO")
        async with user_session(user_id) as session:
            item = await session.scalar(
                select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
            )
            if item is None:
                return
            item.total_segments = len(segments)
        parts: list[str] = []
        for index, segment in enumerate(segments):
            try:
                parts.append(await transcriber.transcribe(segment, f"segment-{index:05d}.mp3", language))
            except Exception as exc:
                raise TranscriptionError("TRANSCRIPTION_FAILED") from exc
            async with user_session(user_id) as session:
                item = await session.scalar(
                    select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
                )
                if item is None:
                    return
                item.progress = index + 1
        transcript = " ".join(part for part in parts if part).strip()
        if not transcript:
            raise TranscriptionError("EMPTY_TRANSCRIPT")
        await usage.record(user_id, **{usage.TRANSCRIPTION_SECONDS: audio_seconds(segments)})
        async with user_session(user_id) as session:
            item = await session.scalar(
                select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
            )
            if item is not None:
                item.transcript = transcript
                item.status = "ready"
                item.error_code = None
    except TranscriptionError as exc:
        async with user_session(user_id) as session:
            item = await session.scalar(
                select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
            )
            if item is not None:
                item.status = "failed"
                item.error_code = exc.code
    except Exception:
        logger.warning("Chat dictation transcription failed", extra={"user_id": user_id})
        async with user_session(user_id) as session:
            item = await session.scalar(
                select(Dictation).where(Dictation.id == dictation_id, Dictation.user_id == user_id)
            )
            if item is not None:
                item.status = "failed"
                item.error_code = "TRANSCRIPTION_FAILED"
    finally:
        await storage.delete(audio_key)


async def recover_stuck_dictations(now: datetime, timeout_seconds: int, storage: Storage) -> int:
    """Requeue pending or interrupted jobs and discard abandoned result rows."""
    from datetime import timedelta

    from app.db.models import User
    from app.db.session import system_session, user_session

    cutoff = now - timedelta(seconds=timeout_seconds)
    retention_cutoff = now - timedelta(hours=24)
    async with system_session() as session:
        users = list(await session.scalars(select(User.id)))
    recovered: list[tuple[str, str]] = []
    expired_keys: list[str] = []
    for user_id in users:
        async with user_session(user_id) as session:
            expired = list(await session.scalars(
                select(Dictation).where(
                    Dictation.status.in_(("ready", "failed")), Dictation.created_at < retention_cutoff
                ).with_for_update(skip_locked=True)
            ))
            for item in expired:
                expired_keys.append(item.audio_key)
                await session.delete(item)
            rows = list(await session.scalars(
                select(Dictation).where(
                    Dictation.status.in_(("pending", "transcribing")), Dictation.updated_at < cutoff
                ).with_for_update(skip_locked=True)
            ))
            for item in rows:
                item.status = "pending"
                item.updated_at = now
                recovered.append((user_id, item.id))
    for user_id, dictation_id in recovered:
        await enqueue_dictation(user_id, dictation_id)
    for key in expired_keys:
        await storage.delete(key)
    return len(recovered)


async def ensure_conversation_access(
    session: AsyncSession, user: User, conversation_id: str
) -> bool:
    from app.db.models import Conversation

    return await session.scalar(
        select(Conversation.id).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
            Conversation.deleted_at.is_(None),
        )
    ) is not None
