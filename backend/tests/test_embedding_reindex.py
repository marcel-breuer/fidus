import httpx
import pytest

from app.ai import provider_factory
from app.ai.config import get_model_config
from app.db.models import (
    AIFunction,
    AIProvider,
    Chunk,
    Document,
    User,
    UserEmbeddingIndex,
)
from app.db.session import user_session
from app.services import ai_settings
from app.worker import tasks
from tests.helpers import PASSWORD, register


async def _login(client: httpx.AsyncClient, email: str) -> str:
    response = await register(client, email)
    assert response.status_code == 201
    user_id = response.json()["id"]
    logged_in = await client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
    assert logged_in.status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""
    return user_id


async def _add_chunk(user_id: str, content: str, value: float) -> str:
    async with user_session(user_id) as session:
        document = Document(
            user_id=user_id, source="agent", title="Knowledge page", content=content,
            status="ready", chunk_count=1,
        )
        session.add(document)
        await session.flush()
        chunk = Chunk(
            user_id=user_id, document_id=document.id, position=0,
            content=content, embedding=[value] * 1536,
        )
        session.add(chunk)
        await session.flush()
        return chunk.id


async def _queue_reindex(user_id: str, target_model: str) -> None:
    async with user_session(user_id) as session:
        session.add(UserEmbeddingIndex(
            user_id=user_id,
            active_provider=AIProvider.OPENAI,
            active_model="old-model",
            target_provider=AIProvider.OPENAI,
            target_model=target_model,
            status="queued",
        ))


async def test_reindex_stages_before_switch_and_never_touches_another_user(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "embedding-reindex-owner@example.com")
    client.cookies.clear()
    other_id = await _login(client, "embedding-reindex-other@example.com")
    owner_chunk_id = await _add_chunk(owner_id, "Owner document text", 1.0)
    other_chunk_id = await _add_chunk(other_id, "Other user's private text", 3.0)
    await _queue_reindex(owner_id, "new-model")
    await _queue_reindex(other_id, "other-new-model")
    rate_limited: list[str] = []

    async def allow_reindex(user: User, _scope: str, _store) -> None:  # type: ignore[no-untyped-def]
        rate_limited.append(user.id)

    class Embedder:
        model = "new-model"
        provider = AIProvider.OPENAI
        uses_server_key = False
        last_input_tokens = 2
        client = None

        async def embed(self, texts: list[str]) -> list[list[float]]:
            assert texts == ["Owner document text"]
            async with user_session(owner_id) as session:
                original = await session.get(Chunk, owner_chunk_id)
                assert original is not None and original.embedding[0] == 1.0
            return [[2.0] * 1536 for _ in texts]

    async def resolve(_session, _user, function, *, embedding_override=None):  # type: ignore[no-untyped-def]
        assert function is AIFunction.EMBEDDING
        assert embedding_override == (AIProvider.OPENAI, "new-model")
        return Embedder()

    from app.auth import rate_limit

    monkeypatch.setattr(tasks, "resolve_provider", resolve)
    monkeypatch.setattr(rate_limit, "enforce_user_rate_limit_for", allow_reindex)

    await tasks.process_embedding_reindex(owner_id)

    async with user_session(owner_id) as session:
        owner_chunk = await session.get(Chunk, owner_chunk_id)
        owner_state = await session.get(UserEmbeddingIndex, owner_id)
        assert owner_chunk is not None and owner_chunk.embedding[0] == 2.0
        assert owner_state is not None
        assert (owner_state.status, owner_state.active_model, owner_state.processed_chunks) == (
            "completed", "new-model", 1,
        )
    async with user_session(other_id) as session:
        other_chunk = await session.get(Chunk, other_chunk_id)
        other_state = await session.get(UserEmbeddingIndex, other_id)
        assert other_chunk is not None and other_chunk.embedding[0] == 3.0
        assert other_state is not None and other_state.status == "queued"
    assert rate_limited == [owner_id]


async def test_reindex_failure_keeps_previous_vectors_and_is_visible(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "embedding-reindex-failure@example.com")
    chunk_id = await _add_chunk(owner_id, "Text stays searchable", 5.0)
    await _queue_reindex(owner_id, "unavailable-model")

    class FailingEmbedder:
        model = "unavailable-model"
        provider = AIProvider.OPENAI
        uses_server_key = False
        client = None

        async def embed(self, _texts: list[str]) -> list[list[float]]:
            raise RuntimeError("provider unavailable")

    async def allow_reindex(_user: User, _scope: str, _store) -> None:
        return None

    async def resolve(_session, _user, _function, *, embedding_override=None):  # type: ignore[no-untyped-def]
        return FailingEmbedder()

    from app.auth import rate_limit

    monkeypatch.setattr(tasks, "resolve_provider", resolve)
    monkeypatch.setattr(provider_factory, "resolve_provider", resolve)
    monkeypatch.setattr(rate_limit, "enforce_user_rate_limit_for", allow_reindex)

    await tasks.process_embedding_reindex(owner_id)

    async with user_session(owner_id) as session:
        chunk = await session.get(Chunk, chunk_id)
        state = await session.get(UserEmbeddingIndex, owner_id)
        assert chunk is not None and chunk.embedding[0] == 5.0
        assert state is not None and state.status == "failed"
        assert state.active_model == "old-model"
        assert state.error_code == "REINDEX_FAILED"


async def test_switching_back_to_previous_embedding_model_reindexes(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = await _login(client, "embedding-reindex-switch-back@example.com")
    model_a = get_model_config().embedding
    model_b = "text-embedding-3-large"
    chunk_id = await _add_chunk(owner_id, "The vector follows its active model", 1.0)
    async with user_session(owner_id) as session:
        session.add(UserEmbeddingIndex(
            user_id=owner_id,
            active_provider=AIProvider.OPENAI,
            active_model=model_a,
            target_provider=AIProvider.OPENAI,
            target_model=model_b,
            status="queued",
        ))

    class ModelEmbedder:
        provider = AIProvider.OPENAI
        uses_server_key = False
        client = None
        last_input_tokens = 1

        def __init__(self, model: str) -> None:
            self.model = model

        async def embed(self, texts: list[str]) -> list[list[float]]:
            value = 2.0 if self.model == model_b else 1.0
            return [[value] * 1536 for _ in texts]

    async def resolve(_session, _user, _function, *, embedding_override=None):  # type: ignore[no-untyped-def]
        assert embedding_override is not None
        return ModelEmbedder(embedding_override[1])

    async def allow_reindex(_user: User, _scope: str, _store) -> None:  # type: ignore[no-untyped-def]
        return None

    class CorrectDimensions:
        async def test(self, _provider, _function, _model, _client) -> int:  # type: ignore[no-untyped-def]
            return 1536

    from app.auth import rate_limit

    monkeypatch.setattr(tasks, "resolve_provider", resolve)
    monkeypatch.setattr(rate_limit, "enforce_user_rate_limit_for", allow_reindex)
    await tasks.process_embedding_reindex(owner_id)

    async with user_session(owner_id) as session:
        chunk = await session.get(Chunk, chunk_id)
        state = await session.get(UserEmbeddingIndex, owner_id)
        assert chunk is not None and chunk.embedding[0] == 2.0
        assert state is not None and state.active_model == model_b
        user = await session.get(User, owner_id)
        assert user is not None
        await session.refresh(state)
        await ai_settings.update_embedding_function(
            session, user, AIProvider.OPENAI, model_a, CorrectDimensions()
        )

    async with user_session(owner_id) as session:
        state = await session.get(UserEmbeddingIndex, owner_id)
        assert state is not None
        assert (state.status, state.active_model, state.target_model) == ("queued", model_b, model_a)

    await tasks.process_embedding_reindex(owner_id)

    async with user_session(owner_id) as session:
        chunk = await session.get(Chunk, chunk_id)
        state = await session.get(UserEmbeddingIndex, owner_id)
        assert chunk is not None and chunk.embedding[0] == 1.0
        assert state is not None
        assert (state.status, state.active_model, state.target_model) == ("completed", model_a, None)
