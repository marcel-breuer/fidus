"""Owner-scoped search for the authenticated user's command palette."""

import logging

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.ai.providers import EmbeddingProvider
from app.db.models import Conversation, Node, Task, User
from app.services import usage
from app.services.module_settings import enabled_module_keys
from app.services.retrieval import search_knowledge

logger = logging.getLogger(__name__)


class _EmbeddingUnavailable(Exception):
    """An embedding provider failed without exposing its input in logs."""


class _UsageCountingEmbedder:
    def __init__(self, embedder: EmbeddingProvider, user_id: str) -> None:
        self._embedder = embedder
        self._user_id = user_id

    async def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = await self._embedder.embed(texts)
            if len(vectors) != len(texts) or any(len(vector) != 1536 for vector in vectors):
                raise ValueError("Invalid embedding response")
        except Exception as exc:
            raise _EmbeddingUnavailable from exc
        await usage.record(self._user_id, **{usage.EMBEDDING_CHUNKS: len(texts)})
        return vectors


def _ilike_pattern(phrase: str) -> str:
    escaped = phrase.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def global_search(
    session: AsyncSession,
    user: User,
    query: str,
    embedder: EmbeddingProvider | None,
    *,
    limit: int = 8,
) -> list[dict[str, str]]:
    phrase = query.strip()
    if len(phrase) < 3:
        return []
    enabled = await enabled_module_keys(session)
    results: list[dict[str, str]] = []
    pattern = _ilike_pattern(phrase)

    if "files" in enabled:
        parent = aliased(Node)
        grandparent = aliased(Node)
        nodes = await session.execute(
            select(
                Node.id, Node.name, Node.parent_id, parent.name.label("parent_name"),
                grandparent.name.label("grandparent_name"),
            )
            .outerjoin(parent, parent.id == Node.parent_id)
            .outerjoin(grandparent, grandparent.id == parent.parent_id)
            .where(
                Node.user_id == user.id,
                Node.kind == "file",
                Node.deleted_at.is_(None),
                Node.name.ilike(pattern, escape="\\"),
            )
            .order_by(Node.updated_at.desc(), Node.id)
            .limit(limit)
        )
        for row in nodes:
            is_knowledge = (
                row.parent_name == "Knowledge"
                or row.grandparent_name == "Knowledge"
                or row.name == "About me.md"
            )
            results.append({
                "id": str(row.id),
                "type": "knowledge" if is_knowledge else "file",
                "title": str(row.name),
                "snippet": str(row.name),
                "href": (
                    f"/files?node={row.id}"
                    if row.name.lower().endswith((".txt", ".md", ".markdown"))
                    else f"/files?folder={row.parent_id or ''}#file-{row.id}"
                ),
            })

        if embedder is not None:
            try:
                citations = await search_knowledge(
                    session,
                    user,
                    phrase,
                    _UsageCountingEmbedder(embedder, user.id),
                    top_k=limit,
                    include_memos=False,
                )
            except _EmbeddingUnavailable as exc:
                logger.warning(
                    "Command palette semantic search unavailable",
                    extra={"user_id": user.id, "error_type": type(exc.__cause__).__name__},
                )
                citations = []

            citation_node_ids = {citation.node_id for citation in citations if citation.node_id}
            knowledge_node_ids: set[str] = set()
            if citation_node_ids:
                knowledge_node_ids = set(await session.scalars(
                    select(Node.id)
                    .join(parent, parent.id == Node.parent_id)
                    .outerjoin(grandparent, grandparent.id == parent.parent_id)
                    .where(
                        Node.user_id == user.id,
                        Node.id.in_(citation_node_ids),
                        Node.deleted_at.is_(None),
                        (parent.name == "Knowledge") | (grandparent.name == "Knowledge"),
                    )
                ))
            for citation in citations:
                if citation.node_id and not citation.memo_id:
                    result_type = "knowledge" if citation.node_id in knowledge_node_ids else "file"
                    if citation.file_name.lower().endswith((".txt", ".md", ".markdown")):
                        href = f"/files?node={citation.node_id}"
                    else:
                        folder = f"?folder={citation.folder_id}" if citation.folder_id else ""
                        href = f"/files{folder}#file-{citation.node_id}"
                else:
                    continue
                results.append({
                    "id": citation.memo_id or citation.node_id or citation.document_id,
                    "type": result_type,
                    "title": citation.file_name,
                    "snippet": citation.snippet[:240],
                    "href": href,
                })


    if "chat" in enabled:
        rows = await session.execute(
            text("""
                SELECT c.id, c.title, left(m.content, 240) AS snippet
                FROM messages AS m
                JOIN conversations AS c ON c.id = m.conversation_id
                WHERE m.user_id = :user_id AND c.user_id = :user_id
                  AND m.deleted_at IS NULL AND c.deleted_at IS NULL
                  AND m.role IN ('user', 'assistant')
                  AND m.search @@ plainto_tsquery('simple', :query)
                ORDER BY ts_rank(m.search, plainto_tsquery('simple', :query)) DESC,
                         m.created_at DESC, m.id DESC
                LIMIT :limit
            """),
            {"user_id": user.id, "query": phrase, "limit": limit},
        )
        seen_conversations: set[str] = set()
        for row in rows.mappings():
            conversation_id = str(row["id"])
            if conversation_id in seen_conversations:
                continue
            seen_conversations.add(conversation_id)
            results.append({
                "id": conversation_id,
                "type": "conversation",
                "title": str(row["title"]),
                "snippet": str(row["snippet"] or "")[:240],
                "href": f"/chat/{conversation_id}",
            })
        if len(seen_conversations) < limit:
            titles = await session.scalars(
                select(Conversation)
                .where(
                    Conversation.user_id == user.id,
                    Conversation.deleted_at.is_(None),
                    Conversation.title.ilike(pattern, escape="\\"),
                    Conversation.id.not_in(seen_conversations) if seen_conversations else True,
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id)
                .limit(limit - len(seen_conversations))
            )
            results.extend({
                "id": item.id,
                "type": "conversation",
                "title": item.title,
                "snippet": item.title,
                "href": f"/chat/{item.id}",
            } for item in titles)

    if "tasks" in enabled:
        tasks = await session.scalars(
            select(Task)
            .where(
                Task.user_id == user.id,
                Task.deleted_at.is_(None),
                Task.title.ilike(pattern, escape="\\"),
            )
            .order_by(Task.updated_at.desc(), Task.id)
            .limit(limit)
        )
        results.extend({
            "id": item.id,
            "type": "task",
            "title": item.title,
            "snippet": item.title,
            "href": f"/tasks?task={item.id}",
        } for item in tasks)

    deduplicated: dict[tuple[str, str], dict[str, str]] = {}
    for result in results:
        key = (result["type"], result["id"])
        previous = deduplicated.get(key)
        if previous is None or previous["snippet"] == previous["title"]:
            deduplicated[key] = result
    return list(deduplicated.values())[: limit * 4]
